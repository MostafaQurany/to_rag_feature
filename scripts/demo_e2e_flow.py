"""Drive the REAL HTTP API end to end (no direct database writes).

    python scripts/demo_e2e_flow.py [--base-url http://127.0.0.1:8000]

Registers a throw-away tenant, uploads a generated XLSX, maps columns, waits for validation,
fixes the invalid row, approves, approves again (must create nothing), searches, and finally
proves a second tenant cannot see the data. Exits non-zero on the first failed expectation.
"""

import argparse
import io
import sys
import time
import uuid

import httpx
import openpyxl


def check(condition: bool, message: str) -> None:
    print(("  OK   " if condition else "  FAIL ") + message)
    if not condition:
        sys.exit(1)


def make_workbook() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Loans"
    ws.append(["contract_number", "customer_name", "finance_amount", "currency"])
    ws.append(["DEMO-1", "Layla Hassan", 1500.5, "EGP"])
    ws.append(["DEMO-2", "Omar Said", "not-a-number", "EGP"])
    ws.append(["DEMO-3", "Sara Adel", 0, "EGP"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def register(client: httpx.Client, tag: str) -> dict[str, str]:
    slug = f"demo-{tag}-{uuid.uuid4().hex[:6]}"
    res = client.post(
        "/api/v1/auth/register-tenant",
        json={
            "company_name": slug,
            "slug": slug,
            "admin_name": "Demo Admin",
            "admin_email": f"admin@{slug}.com",
            "admin_password": uuid.uuid4().hex + "Aa1!",
        },
    )
    check(res.status_code == 201, f"registered tenant {slug}")
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    with httpx.Client(base_url=args.base_url, timeout=60) as client:
        check(client.get("/readyz").status_code == 200, "/readyz reports ready")
        a = register(client, "a")

        schemas = client.get("/api/v1/schemas", headers=a).json()
        loan = next(s for s in schemas if s["name"] == "LoanContract")
        job = client.post("/api/v1/projects/jobs", json={"title": "Demo"}, headers=a).json()
        job_id = job["id"]

        up = client.post(
            f"/api/v1/projects/jobs/{job_id}/upload",
            files={"file": ("loans.xlsx", make_workbook(), "application/octet-stream")},
            headers=a,
        )
        check(up.status_code == 201, "spreadsheet uploaded and verified")

        mapping = {c: c for c in ("contract_number", "customer_name", "finance_amount", "currency")}
        started = client.post(
            f"/api/v1/projects/jobs/{job_id}/process",
            json={"schema_id": loan["id"], "mapping": mapping},
            headers=a,
        )
        check(started.status_code == 202, "processing started")

        status = "QUEUED"
        for _ in range(60):
            status = client.get(f"/api/v1/projects/jobs/{job_id}", headers=a).json()["status"]
            if status in ("STAGING", "FAILED"):
                break
            time.sleep(1)
        check(status == "STAGING", f"job reached STAGING (got {status})")

        records = client.get(f"/api/v1/staging/{job_id}/records", headers=a).json()
        bad = [r for r in records if r["validation_status"] == "CRITICAL_ERROR"]
        check(len(records) == 3 and len(bad) == 1, "3 rows staged, 1 blocked by validation")
        check(
            client.post(f"/api/v1/staging/{job_id}/approve", headers=a).status_code == 409,
            "approval refused while a blocking error exists",
        )

        fix = client.patch(
            f"/api/v1/staging/{job_id}/records/{bad[0]['id']}",
            json={"field_name": "finance_amount", "corrected_value": "2500.75", "reason": "demo"},
            headers=a,
        )
        check(fix.status_code == 200, "invalid row corrected and re-validated")

        first = client.post(f"/api/v1/staging/{job_id}/approve", headers=a)
        check(first.status_code == 200 and first.json()["created"] == 3, "approved: 3 entities created")
        second = client.post(f"/api/v1/staging/{job_id}/approve", headers=a)
        check(second.json()["already_committed"] is True, "second approval created nothing")

        time.sleep(2)  # background indexing
        answer = client.post(
            "/api/v1/knowledge/query", json={"query": "Layla Hassan finance amount"}, headers=a
        ).json()
        check(len(answer["citations"]) >= 1, "approved data is searchable with a citation")

        b = register(client, "b")
        check(
            client.get(f"/api/v1/staging/{job_id}/records", headers=b).json() == [],
            "second tenant sees no staging records",
        )
        check(
            client.get(f"/api/v1/projects/jobs/{job_id}", headers=b).status_code == 404,
            "second tenant cannot open the job",
        )
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
