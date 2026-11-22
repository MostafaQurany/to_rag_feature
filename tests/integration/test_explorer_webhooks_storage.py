"""Data Explorer, loan export, signed webhooks and object-storage backend."""

import asyncio
import hashlib
import hmac
import io
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from fastapi import UploadFile
from httpx import ASGITransport, AsyncClient

from src.core.config import settings
from src.integrations.dispatcher import notify_event
from src.main import app
from src.storage.file_store import SecureFileStore
from tests.integration.test_approval_flow import _auth, _register, _row, _seed_job


async def _commit(client: AsyncClient, t: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    job_id = await _seed_job(t, rows)
    res = await client.post(f"/api/v1/staging/{job_id}/approve", headers=_auth(t))
    assert res.status_code == 200, res.text
    return job_id


@pytest.mark.asyncio
async def test_explorer_search_csv_export_and_loan_contracts() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        other = await _register(client)
        job_id = await _commit(
            client, t, [_row("LN-1", "1000", "Ahmed"), _row("LN-2", "2000", "=cmd|' /C calc'!A0")]
        )
        await _commit(client, other, [_row("OTHER-1", "5", "Intruder")])
        h = _auth(t)

        page = (await client.get("/api/v1/entities", headers=h)).json()
        assert page["total"] == 2 and {i["schema_name"] for i in page["items"]} == {"LoanContract"}
        hits = (await client.get("/api/v1/entities", params={"q": "Ahmed"}, headers=h)).json()
        assert hits["total"] == 1
        assert (await client.get("/api/v1/entities", params={"q": "Intruder"}, headers=h)).json()["total"] == 0
        # wildcard characters in the search are literal, not patterns
        assert (await client.get("/api/v1/entities", params={"q": "%"}, headers=h)).json()["total"] == 0
        assert (await client.get("/api/v1/entities", params={"limit": 1000}, headers=h)).status_code == 422

        schema_id = page["items"][0]["schema_id"]
        csv_res = await client.get("/api/v1/entities/export.csv", params={"schema_id": schema_id}, headers=h)
        assert csv_res.status_code == 200 and "Intruder" not in csv_res.text
        assert "'=cmd" in csv_res.text  # formula injection neutralised

        loans = (await client.get("/api/v1/entities/loan-contracts", params={"job_id": job_id}, headers=h)).json()
        assert len(loans) == 2 and all(x["error"] is None for x in loans)
        assert loans[0]["contract"]["tenor_months"] is None  # never invented
        assert (
            await client.get("/api/v1/entities/loan-contracts", params={"job_id": job_id}, headers=_auth(other))
        ).status_code == 404


class _Receiver(BaseHTTPRequestHandler):
    received: list[tuple[dict[str, str], bytes]] = []
    fail_first = 0

    def do_POST(self) -> None:  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if _Receiver.fail_first > 0:
            _Receiver.fail_first -= 1
            self.send_response(500)
            self.end_headers()
            return
        _Receiver.received.append((dict(self.headers), body))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


@pytest.mark.asyncio
async def test_signed_webhooks_retry_and_are_idempotent() -> None:
    _Receiver.received = []
    _Receiver.fail_first = 1  # first attempt fails, retry must succeed
    server = HTTPServer(("127.0.0.1", 0), _Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            t = await _register(client)
            h = _auth(t)
            created = await client.post(
                "/api/v1/settings/webhooks",
                json={"url": f"http://127.0.0.1:{server.server_port}/hook", "events": ["import_job.approved"]},
                headers=h,
            )
            assert created.status_code == 201, created.text
            secret = created.json()["secret"]
            assert "secret" not in (await client.get("/api/v1/settings/webhooks", headers=h)).json()[0] or (
                (await client.get("/api/v1/settings/webhooks", headers=h)).json()[0]["secret"] is None
            )

            assert (
                await client.post(
                    "/api/v1/settings/webhooks", json={"url": "ftp://x/y", "events": ["import_job.approved"]}, headers=h
                )
            ).status_code == 422
            assert (
                await client.post(
                    "/api/v1/settings/webhooks", json={"url": "http://x.example/y", "events": ["nope"]}, headers=h
                )
            ).status_code == 422

            job_id = await _commit(client, t, [_row("LN-1")])
            for _ in range(50):  # delivery runs as a background task
                if _Receiver.received:
                    break
                await asyncio.sleep(0.2)
            assert len(_Receiver.received) == 1
            headers, body = _Receiver.received[0]
            expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            assert headers["X-Signature-SHA256"] == expected
            event = json.loads(body)
            assert event["event_name"] == "import_job.approved" and event["data"]["created"] == 1

            # Re-sending the same event is a no-op (already delivered)
            assert await notify_event(t["tenant_id"], "import_job.approved", {}, job_id) == 0
            assert len(_Receiver.received) == 1

            deliveries = (await client.get("/api/v1/settings/webhooks/deliveries", headers=h)).json()
            assert deliveries[0]["status"] == "DELIVERED" and deliveries[0]["attempts"] == 2
    finally:
        server.shutdown()


@pytest.mark.asyncio
async def test_settings_require_admin_role_and_report_status() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        t = await _register(client)
        res = await client.get("/api/v1/settings/system", headers=_auth(t))
        assert res.status_code == 200
        assert res.json()["embedding_dimension"] == 1024 and "secret" not in res.text.lower()
        assert (await client.get("/api/v1/settings/system")).status_code in (401, 403)


@pytest.mark.asyncio
async def test_object_storage_backend_roundtrip(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.setattr(settings, "storage_backend", "minio")
    monkeypatch.setattr(settings, "minio_endpoint", "127.0.0.1:9002")
    store = SecureFileStore(str(tmp_path))
    pdf = b"%PDF-1.4 object storage test"
    upload = UploadFile(file=io.BytesIO(pdf), filename="doc.pdf")

    path, sha, size, _ = await store.save_quarantined_file(str(uuid.uuid4()), upload)
    assert path.startswith("s3://") and size == len(pdf)
    assert sha == hashlib.sha256(pdf).hexdigest()
    assert not list(tmp_path.rglob("*.pdf"))  # scratch copy removed

    local = await store.materialize(path)
    assert open(local, "rb").read() == pdf
    await store.delete(path)
    with pytest.raises(Exception):  # noqa: B017  # object is gone
        store._client().stat_object(*store._split_s3(path))
