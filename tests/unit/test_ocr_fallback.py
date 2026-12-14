from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from pypdf import PdfReader

from src.core.config import Settings, settings
from src.parsers import ocr_client
from src.parsers.pypdf_parser import PypdfParser
from tests.pdf_factory import make_pdf


def _write_pdf(path: Path, pages: list[list[str]]) -> str:
    path.write_bytes(make_pdf(pages))
    return str(path)


def _set_ocr(monkeypatch: pytest.MonkeyPatch, *, url: str = "http://ocr.test") -> None:
    monkeypatch.setattr(settings, "ocr_service_url", url)
    monkeypatch.setattr(settings, "ocr_max_pages", 10)
    monkeypatch.setattr(settings, "ocr_min_chars", 20)
    monkeypatch.setattr(settings, "ocr_timeout_s", 180.0)


def _response(lines: list[dict[str, Any]], *, pages: int = 1) -> httpx.Response:
    return httpx.Response(200, json={"status": "success", "pages": pages, "lines": lines})


@pytest.mark.asyncio
async def test_digital_pdf_no_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    called = False

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        raise AssertionError("OCR must not be called")

    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(handler))
    path = _write_pdf(tmp_path / "digital.pdf", [["This digital page has enough text."]])

    document = await PypdfParser().parse(path, "file-1", "digital.pdf")

    assert called is False
    assert document.sections[0].content == "This digital page has enough text."


@pytest.mark.asyncio
async def test_only_textless_pages_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    seen_counts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_counts.append(len(PdfReader(BytesIO(request.content), strict=False).pages))
        return _response([{"text": "ocr page", "score": 0.9, "page": 1, "row": 0, "box": []}])

    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(handler))
    path = _write_pdf(tmp_path / "mixed.pdf", [["This digital page has enough text."], [], ["x"]])

    document = await PypdfParser().parse(path, "file-1", "mixed.pdf")

    assert seen_counts == [2]
    assert [section.page_number for section in document.sections] == [1, 2, 3]


@pytest.mark.asyncio
async def test_page_numbers_mapped_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)

    def handler(_: httpx.Request) -> httpx.Response:
        return _response(
            [
                {"text": "scanned two", "score": 0.9, "page": 1, "row": 0, "box": []},
                {"text": "scanned four", "score": 0.9, "page": 2, "row": 0, "box": []},
            ],
            pages=2,
        )

    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(handler))
    path = _write_pdf(
        tmp_path / "mapped.pdf",
        [["Digital page one has enough text."], [], ["Digital page three has enough text."], []],
    )

    document = await PypdfParser().parse(path, "file-1", "mapped.pdf")

    assert [section.page_number for section in document.sections] == [1, 2, 3, 4]
    assert [section.content for section in document.sections] == [
        "Digital page one has enough text.",
        "scanned two",
        "Digital page three has enough text.",
        "scanned four",
    ]


@pytest.mark.asyncio
async def test_page_with_only_page_number_sent_to_ocr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    seen_counts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_counts.append(len(PdfReader(BytesIO(request.content), strict=False).pages))
        return _response([])

    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(handler))
    path = _write_pdf(tmp_path / "number.pdf", [["7"]])

    document = await PypdfParser().parse(path, "file-1", "number.pdf")

    assert seen_counts == [1]
    assert document.sections[0].content == "7"


@pytest.mark.asyncio
async def test_over_limit_no_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    monkeypatch.setattr(settings, "ocr_max_pages", 10)
    called = False

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        raise AssertionError("OCR must not be called")

    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(handler))
    path = _write_pdf(tmp_path / "over-limit.pdf", [[] for _ in range(11)])

    with pytest.raises(ValueError, match="OCR page limit"):
        await PypdfParser().parse(path, "file-1", "over-limit.pdf")
    assert called is False


@pytest.mark.asyncio
async def test_disabled_digital_pages_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ocr_service_url", "")
    monkeypatch.setattr(settings, "ocr_min_chars", 20)
    path = _write_pdf(tmp_path / "disabled.pdf", [["x"], []])

    document = await PypdfParser().parse(path, "file-1", "disabled.pdf")

    assert [section.page_number for section in document.sections] == [1]
    assert document.sections[0].content == "x"


@pytest.mark.asyncio
async def test_timeout_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)

    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(handler))

    with pytest.raises(ValueError, match="timed out"):
        await ocr_client.ocr_pdf_pages(make_pdf([[]]))


@pytest.mark.asyncio
async def test_500_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(lambda _: httpx.Response(500, text="secret")))

    with pytest.raises(ValueError, match="HTTP 500") as exc_info:
        await ocr_client.ocr_pdf_pages(make_pdf([[]]))
    assert "secret" not in str(exc_info.value)
    assert "ocr.test" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_429_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(lambda _: httpx.Response(429)))

    with pytest.raises(ValueError, match="HTTP 429"):
        await ocr_client.ocr_pdf_pages(make_pdf([[]]))


@pytest.mark.asyncio
async def test_bad_json_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(lambda _: httpx.Response(200, text="nope")))

    with pytest.raises(ValueError, match="not JSON"):
        await ocr_client.ocr_pdf_pages(make_pdf([[]]))


@pytest.mark.asyncio
async def test_missing_lines_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    monkeypatch.setattr(
        ocr_client,
        "transport",
        httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "success", "pages": 1})),
    )

    with pytest.raises(ValueError, match="lines"):
        await ocr_client.ocr_pdf_pages(make_pdf([[]]))


@pytest.mark.asyncio
async def test_ocr_failure_route_returns_422_and_saves_no_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    from httpx import ASGITransport, AsyncClient

    from src.main import app
    from tests.integration.test_knowledge_rag import _register

    _set_ocr(monkeypatch)
    monkeypatch.setattr(settings, "pdf_parser", "pypdf")
    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(lambda _: httpx.Response(500)))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client, "ocr-failure")
        job = (await client.post("/api/v1/projects/jobs", json={"title": "OCR"}, headers=tenant["headers"])).json()
        uploaded = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("scan.pdf", make_pdf([[]]), "application/pdf")},
            headers=tenant["headers"],
        )
        file_id = uploaded.json()["id"]
        indexed = await client.post(f"/api/v1/knowledge/files/{file_id}/index", headers=tenant["headers"])
        published = await client.post(f"/api/v1/knowledge/files/{file_id}/publish", headers=tenant["headers"])

    assert indexed.status_code == 422
    assert published.status_code == 409


@pytest.mark.asyncio
async def test_empty_ocr_result_keeps_blank_pages_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(lambda _: _response([])))

    path = Path("empty-ocr.pdf")
    path.write_bytes(make_pdf([[]]))
    try:
        document = await PypdfParser().parse(str(path), "file-1", path.name)
    finally:
        path.unlink()

    assert document.sections == []


@pytest.mark.asyncio
async def test_line_without_page_is_assigned_for_one_page(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    monkeypatch.setattr(
        ocr_client,
        "transport",
        httpx.MockTransport(lambda _: _response([{"text": "word", "score": 1.0, "row": 0, "box": []}])),
    )

    assert await ocr_client.ocr_pdf_pages(make_pdf([[]])) == {1: "word"}


@pytest.mark.asyncio
async def test_line_without_page_rejected_for_multiple_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    monkeypatch.setattr(
        ocr_client,
        "transport",
        httpx.MockTransport(lambda _: _response([{"text": "word", "score": 1.0, "row": 0, "box": []}], pages=2)),
    )

    with pytest.raises(ValueError, match="page"):
        await ocr_client.ocr_pdf_pages(make_pdf([[], []]))


@pytest.mark.asyncio
async def test_rows_joined_in_received_order(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ocr(monkeypatch)
    lines = [
        {"text": "one", "score": 1.0, "page": 1, "row": 0, "box": []},
        {"text": "two", "score": 1.0, "page": 1, "row": 0, "box": []},
        {"text": "three", "score": 1.0, "page": 1, "row": 1, "box": []},
    ]
    monkeypatch.setattr(ocr_client, "transport", httpx.MockTransport(lambda _: _response(lines)))

    assert await ocr_client.ocr_pdf_pages(make_pdf([[]])) == {1: "one two\nthree"}


def test_config_defaults_and_positive_ocr_settings() -> None:
    configured = Settings(_env_file=None)

    assert configured.ocr_service_url == ""
    assert configured.ocr_max_pages == 10
    assert configured.ocr_timeout_s == 180
    assert configured.ocr_min_chars == 20
    with pytest.raises(ValidationError):
        Settings(_env_file=None, OCR_MAX_PAGES=0)
