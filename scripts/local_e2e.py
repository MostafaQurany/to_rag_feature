"""Local live HTTP checks for document RAG and fictional spreadsheet import.

Run from a reviewer-owned local stack. This file never starts services and never
prints credentials or bearer tokens.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import secrets
import string
import sys
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from pypdf import PdfReader, PdfWriter

API_PREFIX = "/api/v1"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def reject_sensitive_path(path: Path) -> None:
    """Reject destinations that could be an env file or a data directory."""
    parts = {part.casefold() for part in path.resolve().parts}
    if path.name.casefold().startswith(".env") or ".env" in parts or "data" in parts:
        raise ValueError("output path must not be an env file or data directory")


def require_loopback(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError("--api must be an http loopback URL")
    if parsed.username or parsed.password:
        raise ValueError("--api must not contain credentials")
    return url.rstrip("/")


def pdf_literal(value: str) -> bytes:
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode("latin-1")


def digital_pdf(text: str) -> bytes:
    """Build one simple, selectable-text PDF without another PDF dependency."""
    content = b"BT /F1 18 Tf 72 720 Td (" + pdf_literal(text) + b") Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode("ascii"))
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)


def mixed_pdf(first: bytes, second: bytes) -> bytes:
    writer = PdfWriter()
    for source in (first, second):
        reader = PdfReader(io.BytesIO(source))
        for page in reader.pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def normalized(value: str) -> str:
    digits = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
    return " ".join(unicodedata.normalize("NFKC", value or "").translate(digits).split()).casefold()


def json_or_empty(response: httpx.Response) -> dict:
    try:
        value = response.json()
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def wait_retry_after(response: httpx.Response) -> None:
    value = response.headers.get("Retry-After", "1")
    try:
        seconds = max(0, int(float(value)))
    except ValueError:
        seconds = 1
    time.sleep(seconds)


def query_with_retries(
    client: httpx.Client, headers: dict[str, str], payload: dict
) -> httpx.Response:
    for attempt in range(4):
        response = client.post(f"{API_PREFIX}/knowledge/query", json=payload, headers=headers)
        if response.status_code != 429 or attempt == 3:
            return response
        wait_retry_after(response)
    raise AssertionError("unreachable")


def poll_job_status(
    client: httpx.Client,
    headers: dict[str, str],
    job_id: str,
    stage: str,
    terminal_status: str,
    timeout_seconds: int = 300,
) -> dict:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        response = client.get(f"{API_PREFIX}/projects/jobs/{job_id}", headers=headers)
        data = json_or_empty(response)
        if response.status_code != 200:
            raise RuntimeError(f"{stage} status returned HTTP {response.status_code}")
        current = data.get("status")
        if current == terminal_status:
            return data
        if current == "FAILED":
            raise RuntimeError(f"{stage} entered FAILED state")
        time.sleep(0.5)
    raise TimeoutError(f"{stage} did not reach {terminal_status} within {timeout_seconds} seconds")


def safe_exception_message(exc: Exception, secrets_to_redact: list[str]) -> str:
    message = str(exc).splitlines()[0].strip()[:240]
    for secret in secrets_to_redact:
        if secret:
            message = message.replace(secret, "[redacted]")
    message = re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", message)
    message = re.sub(r"(?i)\b(?:password|passwd|token|secret|authorization)\s*[=:]\s*\S+", "credential=[redacted]", message)
    message = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[redacted-email]", message)
    return message or exc.__class__.__name__


def make_csv() -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["contract_number", "customer_name", "finance_amount", "currency"])
    writer.writerow(["FICTIONAL-001", "Demo Customer A", "1200.25", "EGP"])
    writer.writerow(["FICTIONAL-002", "Demo Customer B", "2300.75", "EGP"])
    return out.getvalue().encode("utf-8")


def record_case(report: dict, name: str, passed: bool, **details: object) -> bool:
    report["cases"].append({"name": name, "passed": passed, **details})
    print(f"{name} {'PASS' if passed else 'FAIL'}")
    return passed


def main() -> int:
    parser = argparse.ArgumentParser(description="Run local live RAG API checks.")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--ocr-samples",
        default=str(Path(__file__).resolve().parents[2] / "PaddleOCR" / "madar" / "samples"),
    )
    parser.add_argument("--out", default="report.json")
    parser.add_argument("--creds-out", required=True)
    args = parser.parse_args()

    report_path = Path(args.out)
    creds_path = Path(args.creds_out)
    reject_sensitive_path(report_path)
    reject_sensitive_path(creds_path)
    api = require_loopback(args.api)
    samples = Path(args.ocr_samples).resolve()
    reject_sensitive_path(samples)
    if not samples.is_dir():
        raise ValueError("--ocr-samples must be an existing directory")

    report: dict = {"api": api, "cases": [], "documents": [], "finance": {}}
    all_passed = True
    timeout = httpx.Timeout(300.0, connect=15.0)
    slug = f"local-e2e-{secrets.token_hex(6)}"
    email = f"reviewer-{secrets.token_hex(6)}@example.com"
    password = "".join(secrets.choice(string.ascii_letters + string.digits + "!@#") for _ in range(28))

    stage = "startup"
    try:
        with httpx.Client(base_url=api, timeout=timeout) as client:
            stage = "register-tenant"
            registration = client.post(
                f"{API_PREFIX}/auth/register-tenant",
                json={
                    "company_name": "Fictional Local E2E Tenant",
                    "slug": slug,
                    "admin_name": "Fictional E2E Admin",
                    "admin_email": email,
                    "admin_password": password,
                },
            )
            registration_data = json_or_empty(registration)
            passed = registration.status_code == 201 and bool(registration_data.get("access_token"))
            all_passed &= record_case(report, "register-tenant", passed, status=registration.status_code)
            if not passed:
                raise RuntimeError("registration failed")

            creds_path.parent.mkdir(parents=True, exist_ok=True)
            creds_path.write_text(
                json.dumps({"slug": slug, "email": email, "password": password}, indent=2) + "\n",
                encoding="utf-8",
            )
            headers = {"Authorization": f"Bearer {registration_data['access_token']}"}

            stage = "load-fixtures"
            fixture_path = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "arabic_policy.pdf"
            scan_path = samples / "scan1.pdf"
            scan_text_path = samples / "scan1.txt"
            if not fixture_path.is_file() or not scan_path.is_file() or not scan_text_path.is_file():
                raise FileNotFoundError("required PDF or OCR ground-truth sample is missing")

            digital_fee = "1234.56"
            mixed_fee = "8765.43"
            digital = digital_pdf(f"Fictional digital policy. Early settlement fee: {digital_fee} EGP.")
            mixed_digital = digital_pdf(f"Fictional mixed policy page one. Processing fee: {mixed_fee} EGP.")
            scan = scan_path.read_bytes()
            fixture = fixture_path.read_bytes()
            mixed = mixed_pdf(mixed_digital, scan)

            # Keep document metadata explicit so the report stores no fixture contents.
            documents = [
                {
                    "name": "digital_policy.pdf",
                    "bytes": digital,
                    "questions": [
                        {
                            "question": "What is the early settlement fee in digital_policy.pdf?",
                            "expected": [digital_fee],
                            "page": 1,
                        }
                    ],
                },
                {
                    "name": "arabic_policy.pdf",
                    "bytes": fixture,
                    "questions": [
                        {
                            "question": "ما قيمة غرامة التأخير عن كل قسط متأخر؟",
                            "expected": ["150"],
                            "page": 1,
                        }
                    ],
                },
                {
                    "name": "scan1.pdf",
                    "bytes": scan,
                    "questions": [
                        {
                            "question": "هل يحتوي المستند الممسوح ضوئياً على بيانات حقيقية؟",
                            "expected": ["حقيقية"],
                            "page": 1,
                        }
                    ],
                },
                {
                    "name": "mixed_policy.pdf",
                    "bytes": mixed,
                    "questions": [
                        {
                            "question": "What is the processing fee on the digital page one of mixed_policy.pdf?",
                            "expected": [mixed_fee],
                            "page": 1,
                        },
                        {
                            "question": "ماذا تقول الصفحة الممسوحة ضوئياً عن البيانات الحقيقية؟",
                            "expected": ["حقيقية"],
                            "page": 2,
                        },
                    ],
                },
            ]

            file_ids: dict[str, str] = {}
            for document in documents:
                stage = f"document-lifecycle:{document['name']}"
                job = client.post(
                    f"{API_PREFIX}/projects/jobs",
                    json={"title": f"Local E2E {document['name']}"},
                    headers=headers,
                )
                job_data = json_or_empty(job)
                upload = client.post(
                    f"{API_PREFIX}/projects/jobs/{job_data.get('id', '')}/upload",
                    files={"file": (document["name"], document["bytes"], "application/pdf")},
                    headers=headers,
                )
                upload_data = json_or_empty(upload)
                file_id = str(upload_data.get("id", ""))
                indexed = client.post(f"{API_PREFIX}/knowledge/files/{file_id}/index", headers=headers)
                published = client.post(f"{API_PREFIX}/knowledge/files/{file_id}/publish", headers=headers)
                life_ok = job.status_code == 201 and upload.status_code == 201 and indexed.status_code == 201 and published.status_code == 200
                all_passed &= record_case(
                    report,
                    f"document-lifecycle:{document['name']}",
                    life_ok,
                    statuses=[job.status_code, upload.status_code, indexed.status_code, published.status_code],
                )
                if not life_ok:
                    continue
                file_ids[document["name"]] = file_id
                for question_number, question_case in enumerate(document["questions"], start=1):
                    stage = f"knowledge:{document['name']}:{question_number}"
                    response = query_with_retries(
                        client,
                        headers,
                        {
                            "query": question_case["question"],
                            "top_k": 5,
                            "scope": {"file_ids": [file_id]},
                        },
                    )
                    answer_data = json_or_empty(response)
                    answer = str(answer_data.get("answer", ""))
                    citations = answer_data.get("citations", [])
                    page_numbers = [c.get("page_no") for c in citations if isinstance(c, dict)]
                    answer_norm = normalized(answer)
                    expected_found = [normalized(fragment) in answer_norm for fragment in question_case["expected"]]
                    query_ok = (
                        response.status_code == 200
                        and bool(answer)
                        and bool(answer_data.get("is_grounded"))
                        and question_case["page"] in page_numbers
                        and bool(expected_found)
                        and all(expected_found)
                    )
                    suffix = f":{question_number}" if len(document["questions"]) > 1 else ""
                    all_passed &= record_case(
                        report,
                        f"knowledge:{document['name']}{suffix}",
                        query_ok,
                        status=response.status_code,
                        answer=answer,
                        citations=citations,
                        expected_page=question_case["page"],
                        expected_substrings=question_case["expected"],
                        expected_substrings_found=expected_found,
                        expected_page_cited=question_case["page"] in page_numbers,
                    )

            stage = "finance-import-setup"
            csv_name = "fictional-loans.csv"
            job = client.post(
                f"{API_PREFIX}/projects/jobs", json={"title": "Fictional CSV finance check"}, headers=headers
            )
            job_data = json_or_empty(job)
            upload = client.post(
                f"{API_PREFIX}/projects/jobs/{job_data.get('id', '')}/upload",
                files={"file": (csv_name, make_csv(), "text/csv")},
                headers=headers,
            )
            upload_data = json_or_empty(upload)
            csv_file_id = str(upload_data.get("id", ""))
            schemas = client.get(f"{API_PREFIX}/schemas", headers=headers)
            schema = next((item for item in schemas.json() if item.get("name") == "LoanContract"), {}) if schemas.status_code == 200 else {}
            mapping = {name: name for name in ("contract_number", "customer_name", "finance_amount", "currency")}
            process = client.post(
                f"{API_PREFIX}/projects/jobs/{job_data.get('id', '')}/process",
                json={"schema_id": schema.get("id", ""), "mapping": mapping},
                headers=headers,
            )
            status_data: dict = {}
            for _ in range(180):
                status_response = client.get(f"{API_PREFIX}/projects/jobs/{job_data.get('id', '')}", headers=headers)
                status_data = json_or_empty(status_response)
                if status_data.get("status") in {"STAGING", "FAILED"}:
                    break
                time.sleep(0.5)
            staging = client.get(
                f"{API_PREFIX}/staging/{job_data.get('id', '')}/records?limit=200", headers=headers
            )
            staging_data = json_or_empty(staging)
            items = staging_data.get("items", []) if isinstance(staging_data.get("items"), list) else []
            stage = "finance-import-approve"
            approval = client.post(f"{API_PREFIX}/staging/{job_data.get('id', '')}/approve", headers=headers)
            approval_data = json_or_empty(approval)
            approval_status_ok = approval.status_code in {200, 202}
            committed_data = (
                poll_job_status(client, headers, str(job_data.get("id", "")), "finance approval", "COMMITTED")
                if approval_status_ok
                else {}
            )
            import_ok = (
                job.status_code == 201
                and upload.status_code == 201
                and schemas.status_code == 200
                and bool(schema.get("id"))
                and process.status_code == 202
                and status_data.get("status") == "STAGING"
                and staging.status_code == 200
                and len(items) == 2
                and all(item.get("validation_status") != "CRITICAL_ERROR" for item in items)
                and approval_status_ok
                and committed_data.get("status") == "COMMITTED"
            )
            all_passed &= record_case(
                report,
                "finance-import-approve",
                import_ok,
                statuses=[job.status_code, upload.status_code, schemas.status_code, process.status_code, approval.status_code],
                rows=len(items),
                approval_status=approval_data.get("status"),
                committed_status=committed_data.get("status"),
            )
            if import_ok:
                stage = "finance-queries"
                finance_scope = {"job_ids": [str(job_data["id"])]}
                finance_questions = [
                    ("finance-total", "What is the total finance_amount in fictional-loans.csv?", "3501.00"),
                    ("finance-count", "How many loan contracts are in fictional-loans.csv?", "2"),
                ]
                for name, question, expected in finance_questions:
                    response = query_with_retries(
                        client,
                        headers,
                        {"query": question, "top_k": 5, "scope": finance_scope},
                    )
                    data = json_or_empty(response)
                    answer = str(data.get("answer", ""))
                    answer_norm = normalized(answer).replace(",", "")
                    expected_norm = normalized(expected).replace(",", "")
                    number_match = re.search(rf"(?<!\d){re.escape(expected_norm)}(?:\.0+)?(?!\d)", answer_norm)
                    passed = response.status_code == 200 and number_match is not None
                    all_passed &= record_case(
                        report,
                        name,
                        passed,
                        status=response.status_code,
                        answer=answer,
                        expected=expected,
                        citations=data.get("citations", []),
                    )
    except Exception as exc:
        all_passed = False
        redacted = [slug, email, password, str(registration_data.get("access_token", "")) if "registration_data" in locals() else ""]
        details = {
            "stage": stage,
            "exception_class": exc.__class__.__name__,
            "message": safe_exception_message(exc, redacted),
        }
        record_case(report, "runner", False, **details)
    finally:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
