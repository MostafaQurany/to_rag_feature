"""Local HTTP load test for the development compose stack.

The script never prints credentials or response bodies. It uses mock providers
configured by ``scripts/loadtest.compose.yml`` and records only request metadata.
"""

from __future__ import annotations

import argparse
import csv
import io
import ipaddress
import json
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

MEMORY_LIMIT_BYTES = int(2.5 * 1024**3)
CONNECTION_ERROR_TYPES = frozenset(
    {
        "ConnectError",
        "ConnectTimeout",
        "NetworkError",
        "PoolTimeout",
        "ReadError",
        "ReadTimeout",
        "WriteError",
        "WriteTimeout",
    }
)
DEFAULT_LEVELS = [1, 5, 10, 25]


@dataclass(frozen=True)
class RequestSample:
    operation: str
    elapsed_s: float
    status_code: int | None = None
    exception_type: str | None = None
    model: bool = False


def percentile(values: Iterable[float], percentile_value: float) -> float:
    """Return a linearly interpolated percentile in the inclusive 0..100 range."""
    if not 0 <= percentile_value <= 100:
        raise ValueError("percentile must be between 0 and 100")
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * percentile_value / 100
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _latency_summary(samples: list[RequestSample]) -> dict[str, float | int]:
    latencies = [sample.elapsed_s for sample in samples]
    return {
        "requests": len(samples),
        "p50": round(percentile(latencies, 50), 6),
        "p95": round(percentile(latencies, 95), 6),
    }


def summarize_samples(samples: Iterable[RequestSample], duration_s: float) -> dict[str, Any]:
    """Aggregate request samples without I/O, clocks, or external state."""
    sample_list = list(samples)
    by_operation: dict[str, list[RequestSample]] = defaultdict(list)
    non_model: list[RequestSample] = []
    errors_by_status: Counter[str] = Counter()
    errors_by_exception: Counter[str] = Counter()
    rate_limited = 0

    for sample in sample_list:
        by_operation[sample.operation].append(sample)
        if not sample.model:
            non_model.append(sample)
        if sample.status_code == 429:
            rate_limited += 1
        elif sample.status_code is not None and sample.status_code >= 400:
            errors_by_status[str(sample.status_code)] += 1
        if sample.exception_type:
            errors_by_exception[sample.exception_type] += 1

    safe_duration = max(duration_s, 0.000001)
    all_summary = _latency_summary(sample_list)
    all_summary["requests_per_second"] = round(len(sample_list) / safe_duration, 6)
    non_model_summary = _latency_summary(non_model)
    non_model_summary["requests_per_second"] = round(len(non_model) / safe_duration, 6)
    return {
        **all_summary,
        "operations": {name: _latency_summary(group) for name, group in sorted(by_operation.items())},
        "non_model": non_model_summary,
        "errors_by_status": dict(sorted(errors_by_status.items())),
        "errors_by_exception": dict(sorted(errors_by_exception.items())),
        "rate_limited": rate_limited,
    }


def _has_connection_error(report: dict[str, Any]) -> bool:
    return any(
        name in CONNECTION_ERROR_TYPES or "Connect" in name or "Timeout" in name
        for name in report["errors_by_exception"]
    )


def _level_passes(report: dict[str, Any]) -> bool:
    status_errors = report["request_summary"]["errors_by_status"]
    has_5xx = any(int(status) >= 500 for status in status_errors)
    telemetry = report["telemetry"]
    return bool(
        report["request_summary"]["non_model"]["p95"] <= 2.0
        and not has_5xx
        and not _has_connection_error(report["request_summary"])
        and telemetry["restart_counts"]
        and not any(count > 0 for count in telemetry["restart_counts"].values())
        and not any(telemetry["oom_killed"].values())
        and telemetry["total_peak_memory_bytes"] > 0
        and telemetry["total_peak_memory_bytes"] <= MEMORY_LIMIT_BYTES
        and not telemetry.get("import_failure")
    )


def build_level_report(
    level: int,
    duration_s: float,
    samples: Iterable[RequestSample],
    peak_memory_bytes: dict[str, int],
    restart_counts: dict[str, int],
    oom_killed: dict[str, bool],
    peak_db_connections: int,
    import_failure: str | None = None,
) -> dict[str, Any]:
    """Build a JSON-safe level report and apply the Task 8 pass rules."""
    request_summary = summarize_samples(samples, duration_s)
    telemetry = {
        "peak_memory_bytes": dict(sorted(peak_memory_bytes.items())),
        "total_peak_memory_bytes": sum(peak_memory_bytes.values()),
        "restart_counts": dict(sorted(restart_counts.items())),
        "oom_killed": dict(sorted(oom_killed.items())),
        "peak_db_connections": peak_db_connections,
        "import_failure": import_failure,
    }
    report = {
        "users": level,
        "duration_s": round(duration_s, 6),
        "request_summary": request_summary,
        "telemetry": telemetry,
    }
    report["passed"] = _level_passes(report)
    return report


def highest_passing_level(reports: Iterable[dict[str, Any]]) -> int | None:
    passing = [int(report["users"]) for report in reports if report.get("passed") is True]
    return max(passing) if passing else None


def loopback_base_url(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("--base-url must be an HTTP(S) loopback URL without credentials")
    hostname = parsed.hostname.rstrip(".").lower()
    try:
        is_loopback = ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        is_loopback = hostname == "localhost"
    if not is_loopback:
        raise ValueError("--base-url must use localhost, 127.0.0.1, or ::1")
    return raw_url.rstrip("/")


def _request(
    client: httpx.Client,
    method: str,
    path: str,
    samples: list[RequestSample] | None,
    operation: str,
    *,
    model: bool = False,
    **kwargs: Any,
) -> httpx.Response | None:
    started = time.perf_counter()
    try:
        response = client.request(method, path, **kwargs)
    except Exception as exc:  # request failure is part of the report
        if samples is not None:
            samples.append(
                RequestSample(operation, time.perf_counter() - started, exception_type=type(exc).__name__, model=model)
            )
        return None
    if samples is not None:
        samples.append(RequestSample(operation, time.perf_counter() - started, response.status_code, model=model))
    return response


def _require(response: httpx.Response | None, expected: set[int], operation: str) -> dict[str, Any]:
    if response is None:
        raise RuntimeError(f"{operation} failed with a connection error")
    if response.status_code not in expected:
        raise RuntimeError(f"{operation} returned HTTP {response.status_code}")
    return response.json()


def _register(client: httpx.Client) -> dict[str, str]:
    suffix = uuid.uuid4().hex[:10]
    password = secrets.token_urlsafe(24)
    slug = f"load-{suffix}"
    email = f"load-{suffix}@example.com"
    response = _request(
        client,
        "POST",
        "/api/v1/auth/register-tenant",
        None,
        "setup_register",
        json={
            "company_name": slug,
            "slug": slug,
            "admin_name": "Load Test",
            "admin_email": email,
            "admin_password": password,
        },
    )
    data = _require(response, {201}, "registration")
    return {"slug": slug, "email": email, "password": password, "token": str(data["access_token"])}


def _csv_payload(prefix: str) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["contract_number", "customer_name", "finance_amount", "currency"])
    writer.writerow([f"{prefix}-1", "Load Customer One", "1000", "EGP"])
    writer.writerow([f"{prefix}-2", "Load Customer Two", "2000", "EGP"])
    return output.getvalue().encode("utf-8")


def _import_csv(
    client: httpx.Client,
    token: str,
    schema_id: str,
    samples: list[RequestSample] | None,
    prefix: str,
) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    job = _require(
        _request(
            client,
            "POST",
            "/api/v1/projects/jobs",
            samples,
            "import_create_job",
            json={"title": f"Load {prefix}"},
            headers=headers,
        ),
        {201},
        "create import job",
    )
    job_id = str(job["id"])
    upload = _request(
        client,
        "POST",
        f"/api/v1/projects/jobs/{job_id}/upload",
        samples,
        "import_upload",
        files={"file": (f"{prefix}.csv", _csv_payload(prefix), "text/csv")},
        headers=headers,
    )
    _require(upload, {201}, "upload CSV")
    mapping = {name: name for name in ("contract_number", "customer_name", "finance_amount", "currency")}
    process = _request(
        client,
        "POST",
        f"/api/v1/projects/jobs/{job_id}/process",
        samples,
        "import_process",
        json={"schema_id": schema_id, "mapping": mapping},
        headers=headers,
    )
    _require(process, {202}, "process CSV")
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        status_response = _request(
            client,
            "GET",
            f"/api/v1/projects/jobs/{job_id}",
            samples,
            "import_poll",
            headers=headers,
        )
        status = _require(status_response, {200}, "poll import")
        if status.get("status") == "STAGING":
            break
        if status.get("status") == "FAILED":
            raise RuntimeError("CSV import entered FAILED state")
        time.sleep(0.5)
    else:
        raise RuntimeError("CSV import did not reach STAGING within 300 seconds")
    approved = _request(
        client,
        "POST",
        f"/api/v1/staging/{job_id}/approve",
        samples,
        "import_approve",
        headers=headers,
    )
    approval = _require(approved, {200, 202}, "approve CSV")
    if approval.get("status") == "FAILED":
        raise RuntimeError("CSV import approval entered FAILED state")
    if approval.get("status") == "COMMITTED":
        return
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        status_response = _request(
            client,
            "GET",
            f"/api/v1/projects/jobs/{job_id}",
            samples,
            "import_poll_commit",
            headers=headers,
        )
        status = _require(status_response, {200}, "poll committed import")
        if status.get("status") == "COMMITTED":
            return
        if status.get("status") == "FAILED":
            raise RuntimeError("CSV import approval entered FAILED state")
        time.sleep(0.5)
    raise RuntimeError("CSV import did not reach COMMITTED within 300 seconds")


def _pdf_payload() -> bytes:
    text = "Madar load test policy: early repayment is allowed without a fee."
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    body = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(body))
        body.extend(f"{index} 0 obj\n".encode("ascii"))
        body.extend(obj)
        body.extend(b"\nendobj\n")
    xref_offset = len(body)
    body.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        body.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    body.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(body)


def _setup(base_url: str) -> dict[str, str]:
    with httpx.Client(base_url=base_url, timeout=60) as client:
        ready = _request(client, "GET", "/readyz", None, "setup_ready")
        _require(ready, {200}, "ready check")
        tenant = _register(client)
        headers = {"Authorization": f"Bearer {tenant['token']}"}
        schemas = _require(
            _request(client, "GET", "/api/v1/schemas", None, "setup_schemas", headers=headers),
            {200},
            "list schemas",
        )
        schema = next((item for item in schemas if item.get("name") == "LoanContract"), None)
        if not schema:
            raise RuntimeError("LoanContract schema is unavailable")
        schema_id = str(schema["id"])
        _import_csv(client, tenant["token"], schema_id, None, f"setup-{uuid.uuid4().hex[:8]}")

        job = _require(
            _request(
                client,
                "POST",
                "/api/v1/projects/jobs",
                None,
                "setup_pdf_job",
                json={"title": "Load policy"},
                headers=headers,
            ),
            {201},
            "create PDF job",
        )
        job_id = str(job["id"])
        upload = _require(
            _request(
                client,
                "POST",
                f"/api/v1/projects/jobs/{job_id}/upload",
                None,
                "setup_pdf_upload",
                files={"file": ("load-policy.pdf", _pdf_payload(), "application/pdf")},
                headers=headers,
            ),
            {201},
            "upload PDF",
        )
        file_id = str(upload["id"])
        _require(
            _request(
                client,
                "POST",
                f"/api/v1/knowledge/files/{file_id}/index",
                None,
                "setup_pdf_index",
                headers=headers,
            ),
            {201},
            "index PDF",
        )
        _require(
            _request(
                client,
                "POST",
                f"/api/v1/knowledge/files/{file_id}/publish",
                None,
                "setup_pdf_publish",
                headers=headers,
            ),
            {200},
            "publish PDF",
        )
        tenant["schema_id"] = schema_id
        return tenant


def _login_and_token(
    client: httpx.Client, tenant: dict[str, str], samples: list[RequestSample]
) -> str | None:
    response = _request(
        client,
        "POST",
        "/api/v1/auth/login",
        samples,
        "login",
        json={"tenant_slug": tenant["slug"], "email": tenant["email"], "password": tenant["password"]},
    )
    if response is None or response.status_code != 200:
        return None
    try:
        return str(response.json()["access_token"])
    except (KeyError, TypeError, ValueError):
        return None


def workload_name(login_once: bool) -> str:
    return "login_once" if login_once else "login_every_iteration"


def _virtual_user(
    base_url: str,
    tenant: dict[str, str],
    deadline: float,
    samples: list[RequestSample],
    user_index: int,
    login_once: bool,
) -> None:
    with httpx.Client(base_url=base_url, timeout=60) as client:
        if login_once:
            time.sleep(0.5 * user_index)
            token = _login_and_token(client, tenant, samples)
            if token is None:
                return
        while time.monotonic() < deadline:
            if not login_once:
                token = _login_and_token(client, tenant, samples)
                if token is None:
                    time.sleep(1)
                    continue
            headers = {"Authorization": f"Bearer {token}"}
            time.sleep(1)
            actions = (
                ("GET", "/api/v1/knowledge/files", "list_files", False, None),
                (
                    "POST",
                    "/api/v1/knowledge/query",
                    "structured_question",
                    False,
                    {"query": "How many LoanContract records are there?", "top_k": 3},
                ),
                (
                    "POST",
                    "/api/v1/knowledge/query",
                    "document_question",
                    True,
                    {"query": "What does the policy say about early repayment?", "top_k": 3},
                ),
            )
            for method, path, operation, model, payload in actions:
                kwargs: dict[str, Any] = {"headers": headers}
                if payload is not None:
                    kwargs["json"] = payload
                response = _request(client, method, path, samples, operation, model=model, **kwargs)
                if login_once and response is not None and response.status_code == 401:
                    refreshed_token = _login_and_token(client, tenant, samples)
                    if refreshed_token is None:
                        return
                    token = refreshed_token
                    headers = {"Authorization": f"Bearer {token}"}
                time.sleep(1)


class ContainerSampler:
    """Best-effort Docker telemetry collector. It emits no command output."""

    def __init__(self, project: str) -> None:
        self.project = project
        self.peak_memory_bytes: dict[str, int] = {}
        self.restart_counts: dict[str, int] = {}
        self.oom_killed: dict[str, bool] = {}
        self.peak_db_connections = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def _run(args: list[str], timeout: float = 10) -> str:
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return result.stdout if result.returncode == 0 else ""

    def _containers(self) -> dict[str, str]:
        output = self._run(
            [
                "docker",
                "ps",
                "--all",
                "--filter",
                f"label=com.docker.compose.project={self.project}",
                "--format",
                "{{.ID}}\t{{.Names}}",
            ]
        )
        containers: dict[str, str] = {}
        for line in output.splitlines():
            parts = line.split("\t", 1)
            if len(parts) == 2:
                containers[parts[1]] = parts[0]
        return containers

    @staticmethod
    def _bytes(value: str) -> int:
        match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([kmgtpe]?i?b)", value, re.IGNORECASE)
        if not match:
            return 0
        units = {
            "b": 1,
            "kb": 1000,
            "mb": 1000**2,
            "gb": 1000**3,
            "tb": 1000**4,
            "kib": 1024,
            "mib": 1024**2,
            "gib": 1024**3,
            "tib": 1024**4,
        }
        unit = match.group(2).lower()
        return int(float(match.group(1)) * units.get(unit, 1))

    def _sample_memory(self, containers: dict[str, str]) -> None:
        if not containers:
            return
        output = self._run(
            [
                "docker",
                "stats",
                "--no-stream",
                "--format",
                "{{.Name}}\t{{.MemUsage}}",
                *containers.values(),
            ]
        )
        for line in output.splitlines():
            parts = line.split("\t", 1)
            if len(parts) != 2:
                continue
            current = self._bytes(parts[1].split("/", 1)[0])
            self.peak_memory_bytes[parts[0]] = max(current, self.peak_memory_bytes.get(parts[0], 0))

    def _sample_state(self, containers: dict[str, str]) -> None:
        for name, container_id in containers.items():
            output = self._run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{.RestartCount}}\t{{.State.OOMKilled}}",
                    container_id,
                ]
            ).strip()
            parts = output.split("\t", 1)
            if len(parts) == 2:
                try:
                    self.restart_counts[name] = max(self.restart_counts.get(name, 0), int(parts[0]))
                except ValueError:
                    pass
                self.oom_killed[name] = self.oom_killed.get(name, False) or parts[1].lower() == "true"

    def _sample_db(self, containers: dict[str, str]) -> None:
        postgres = next((container_id for name, container_id in containers.items() if "postgres" in name), None)
        if not postgres:
            return
        output = self._run(
            [
                "docker",
                "exec",
                postgres,
                "psql",
                "-U",
                "postgres",
                "-d",
                "rag_platform_db",
                "-Atc",
                "SELECT count(*) FROM pg_stat_activity",
            ]
        ).strip()
        try:
            self.peak_db_connections = max(self.peak_db_connections, int(output))
        except ValueError:
            pass

    def sample_once(self) -> None:
        containers = self._containers()
        self._sample_memory(containers)
        self._sample_state(containers)
        self._sample_db(containers)

    def _run_sampler(self) -> None:
        while not self._stop.is_set():
            self.sample_once()
            self._stop.wait(1)

    def start(self) -> None:
        self.sample_once()
        self._thread = threading.Thread(target=self._run_sampler, name="docker-stats", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=12)
        self.sample_once()


def _run_level(
    base_url: str,
    project: str,
    tenant: dict[str, str],
    level: int,
    duration_s: float,
    login_once: bool,
) -> dict[str, Any]:
    samples: list[RequestSample] = []
    sampler = ContainerSampler(project)
    import_failure: str | None = None
    started = time.perf_counter()
    sampler.start()
    deadline = time.monotonic() + duration_s
    try:
        with ThreadPoolExecutor(max_workers=level + 1, thread_name_prefix="load-user") as executor:
            futures: list[Future[None]] = [
                executor.submit(_virtual_user, base_url, tenant, deadline, samples, user_index, login_once)
                for user_index in range(level)
            ]
            with httpx.Client(base_url=base_url, timeout=60) as import_client:
                import_future = executor.submit(
                    _import_csv,
                    import_client,
                    tenant["token"],
                    tenant["schema_id"],
                    samples,
                    f"level-{level}-{uuid.uuid4().hex[:8]}",
                )
                try:
                    import_future.result()
                except Exception as exc:  # import failure belongs in this level report
                    import_failure = f"{type(exc).__name__}: {exc}"
            for future in futures:
                future.result()
    finally:
        elapsed = time.perf_counter() - started
        sampler.stop()
    return build_level_report(
        level,
        elapsed,
        samples,
        sampler.peak_memory_bytes,
        sampler.restart_counts,
        sampler.oom_killed,
        sampler.peak_db_connections,
        import_failure,
    )


def _print_table(reports: list[dict[str, Any]], workload: str) -> None:
    print(f"workload={workload} | level  req/s  non-model p95  5xx  conn  peak GiB  restarts  OOM  verdict")
    for report in reports:
        summary = report["request_summary"]
        telemetry = report["telemetry"]
        five_xx = sum(int(count) for status, count in summary["errors_by_status"].items() if int(status) >= 500)
        connection_errors = sum(
            count
            for name, count in summary["errors_by_exception"].items()
            if name in CONNECTION_ERROR_TYPES or "Connect" in name or "Timeout" in name
        )
        print(
            f"{report['users']:>5}  {summary['requests_per_second']:>5.1f}  "
            f"{summary['non_model']['p95']:>14.3f}  {five_xx:>3}  {connection_errors:>4}  "
            f"{telemetry['total_peak_memory_bytes'] / 1024**3:>9.2f}  "
            f"{sum(telemetry['restart_counts'].values()):>8}  "
            f"{str(any(telemetry['oom_killed'].values())):>3}  "
            f"{'PASS' if report['passed'] else 'FAIL'}"
        )


def _parse_levels(raw: str) -> list[int]:
    levels = [int(part.strip()) for part in raw.split(",") if part.strip()]
    if not levels or any(level <= 0 for level in levels):
        raise ValueError("--levels must contain positive integers")
    return levels


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local loopback load test using mock providers")
    parser.add_argument("--base-url", default="http://127.0.0.1:8010")
    parser.add_argument("--levels", default=",".join(str(level) for level in DEFAULT_LEVELS))
    parser.add_argument("--duration", type=float, default=180)
    parser.add_argument("--project", default="madar_load")
    parser.add_argument("--out", type=Path, default=Path("load-test-report.json"))
    parser.add_argument("--login-once", action="store_true")
    args = parser.parse_args(argv)
    try:
        base_url = loopback_base_url(args.base_url)
        levels = _parse_levels(args.levels)
        if args.duration <= 0:
            raise ValueError("--duration must be positive")
        tenant = _setup(base_url)
        reports = [
            _run_level(base_url, args.project, tenant, level, args.duration, args.login_once) for level in levels
        ]
    except (ValueError, RuntimeError, httpx.HTTPError) as exc:
        print(f"load test failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    report = {
        "base_url": base_url,
        "project": args.project,
        "workload": workload_name(args.login_once),
        "levels": reports,
        "highest_passing_level": highest_passing_level(reports),
    }
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _print_table(reports, report["workload"])
    highest = report["highest_passing_level"]
    print(f"highest passing level: {highest if highest is not None else 'none'}")
    level_10 = next((item for item in reports if item["users"] == 10), None)
    print(f"verdict: {'PASS' if level_10 and level_10['passed'] else 'FAIL'}")
    return 0 if level_10 and level_10["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
