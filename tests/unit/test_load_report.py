import re
from pathlib import Path

from scripts.load_test import (
    ContainerSampler,
    RequestSample,
    build_level_report,
    highest_passing_level,
    percentile,
    summarize_samples,
    workload_name,
)


def test_loadtest_override_scopes_db_null_pool_to_api() -> None:
    compose = Path("scripts/loadtest.compose.yml").read_text(encoding="utf-8")
    anchor = re.search(
        r"^x-loadtest-env:\s*&loadtest_env\n(?P<body>.*?)(?=^services:)",
        compose,
        re.MULTILINE | re.DOTALL,
    )
    api = re.search(
        r"^  api:\n(?P<body>.*?)(?=^  worker:)",
        compose,
        re.MULTILINE | re.DOTALL,
    )
    worker = re.search(r"^  worker:\n(?P<body>.*)", compose, re.MULTILINE | re.DOTALL)

    assert anchor is not None
    assert "DB_NULL_POOL" not in anchor.group("body")
    assert api is not None
    assert re.search(r'^      DB_NULL_POOL: "0"$', api.group("body"), re.MULTILINE)
    assert worker is not None
    assert "DB_NULL_POOL" not in worker.group("body")


def test_percentile_uses_linear_interpolation() -> None:
    assert percentile([1.0, 2.0, 3.0, 4.0], 50) == 2.5
    assert percentile([1.0, 2.0, 3.0, 4.0], 95) == 3.85


def test_workload_name_reports_login_strategy() -> None:
    assert workload_name(False) == "login_every_iteration"
    assert workload_name(True) == "login_once"


def test_summarize_samples_groups_operations_and_non_model_requests() -> None:
    samples = [
        RequestSample("login", 0.2, 200),
        RequestSample("login", 0.4, 200),
        RequestSample("structured_question", 0.3, 200),
        RequestSample("document_question", 0.9, 200, model=True),
    ]

    report = summarize_samples(samples, duration_s=2.0)

    assert report["requests"] == 4
    assert report["requests_per_second"] == 2.0
    assert report["operations"]["login"] == {"requests": 2, "p50": 0.3, "p95": 0.39}
    assert report["non_model"]["requests"] == 3
    assert report["non_model"]["p95"] == 0.39
    assert report["rate_limited"] == 0


def test_summarize_samples_separates_429_and_groups_errors() -> None:
    samples = [
        RequestSample("login", 0.1, 429),
        RequestSample("list_files", 0.2, 503),
        RequestSample("list_files", 0.3, exception_type="ConnectError"),
    ]

    report = summarize_samples(samples, duration_s=1.0)

    assert report["rate_limited"] == 1
    assert report["errors_by_status"] == {"503": 1}
    assert report["errors_by_exception"] == {"ConnectError": 1}


def test_build_level_report_and_highest_passing_level() -> None:
    passing = build_level_report(
        level=10,
        duration_s=10.0,
        samples=[RequestSample("login", 1.0, 200)],
        peak_memory_bytes={"api": 100, "worker": 200},
        restart_counts={"api": 0, "worker": 0},
        oom_killed={"api": False, "worker": False},
        peak_db_connections=4,
    )
    failing = build_level_report(
        level=25,
        duration_s=10.0,
        samples=[RequestSample("login", 3.0, 200)],
        peak_memory_bytes={"api": 100, "worker": 200},
        restart_counts={"api": 0, "worker": 0},
        oom_killed={"api": False, "worker": False},
        peak_db_connections=4,
    )

    assert passing["passed"] is True
    assert failing["passed"] is False
    assert highest_passing_level([passing, failing]) == 10


def test_level_fails_when_any_container_restarts() -> None:
    report = build_level_report(
        level=1,
        duration_s=1.0,
        samples=[RequestSample("login", 0.1, 200)],
        peak_memory_bytes={"api": 100},
        restart_counts={"api": 1},
        oom_killed={"api": False},
        peak_db_connections=1,
    )

    assert report["passed"] is False


def test_level_fails_without_container_telemetry() -> None:
    empty = build_level_report(
        level=1,
        duration_s=1.0,
        samples=[RequestSample("login", 0.1, 200)],
        peak_memory_bytes={},
        restart_counts={},
        oom_killed={},
        peak_db_connections=0,
    )
    zero_memory = build_level_report(
        level=1,
        duration_s=1.0,
        samples=[RequestSample("login", 0.1, 200)],
        peak_memory_bytes={"api": 0},
        restart_counts={"api": 0},
        oom_killed={"api": False},
        peak_db_connections=0,
    )

    assert empty["passed"] is False
    assert zero_memory["passed"] is False


def test_binary_and_decimal_memory_units_are_converted_correctly() -> None:
    assert ContainerSampler._bytes("1 KiB") == 1024
    assert ContainerSampler._bytes("1 MiB") == 1024**2
    assert ContainerSampler._bytes("1 GiB") == 1024**3
    assert ContainerSampler._bytes("1 TiB") == 1024**4
    assert ContainerSampler._bytes("1 kB") == 1000
    assert ContainerSampler._bytes("1 MB") == 1000**2
    assert ContainerSampler._bytes("1 GB") == 1000**3


def test_import_failure_is_recorded_and_fails_level() -> None:
    report = build_level_report(
        level=1,
        duration_s=1.0,
        samples=[RequestSample("login", 0.1, 200)],
        peak_memory_bytes={"api": 100},
        restart_counts={"api": 0},
        oom_killed={"api": False},
        peak_db_connections=1,
        import_failure="RuntimeError: import failed",
    )

    assert report["telemetry"]["import_failure"] == "RuntimeError: import failed"
    assert report["passed"] is False
