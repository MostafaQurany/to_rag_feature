"""Drive the real API with a large spreadsheet and report what each stage costs.

Needs the API and (with TASK_EXECUTOR=celery) the Celery worker running, and `xlsxwriter` (dev extra).
Usage:  python scripts/bench_import_scale.py 100000 [--base-url http://127.0.0.1:8000]

It registers a throw-away company, writes an N-row LoanContract workbook (30% invalid rows, written the
way Excel writes files: shared strings and a declared sheet dimension), then times upload, analysis,
import to staging, summary and page reads, bulk exclude of the blocking rows, approve (commit), an
identifier lookup, and rollback. Numbers are printed, never asserted: compare them with the targets in
the README on your own hardware.
"""

import argparse
import os
import sys
import tempfile
import time

import httpx
import xlsxwriter

HEADERS = ["contract_number", "customer_name", "finance_amount", "currency", "duration_months", "start_date"]


def write_workbook(path: str, n: int) -> None:
    wb = xlsxwriter.Workbook(path, {"constant_memory": n > 300_000})
    ws = wb.add_worksheet("Loans")
    ws.write_row(0, 0, HEADERS)
    for i in range(1, n + 1):
        ws.write_row(i, 0, _row(i))
    wb.close()


def _row(i: int) -> list[object]:
    bad = i % 10 < 3
    return [
        f"LN-{i:08d}",
        f"Customer {i}",
        "not a number" if bad else f"{1000 + i % 500}.00",
        "EGP",
        -1 if i % 17 == 0 else 12,
        "2026-01-15",
    ]


def write_csv(path: str, n: int) -> None:
    import csv

    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(HEADERS)
        for i in range(1, n + 1):
            w.writerow(_row(i))


class PeakRss:
    """Peak resident memory of a process (the Celery worker), sampled every 0.5 s while a stage runs."""

    def __init__(self, pid: int | None) -> None:
        self.pid, self.peak, self._stop = pid, 0, False
        self._thread = None
        if pid:
            import threading

            import psutil

            proc = psutil.Process(pid)

            def run() -> None:
                while not self._stop:
                    try:
                        rss = proc.memory_info().rss + sum(c.memory_info().rss for c in proc.children(recursive=True))
                        self.peak = max(self.peak, rss)
                    except psutil.Error:
                        return
                    time.sleep(0.5)

            self._thread = threading.Thread(target=run, daemon=True)
            self._thread.start()

    def report(self) -> str:
        self._stop = True
        return f" | worker peak RSS {self.peak / 1e6:,.0f} MB" if self.pid else ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("rows", type=int)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--format", choices=["xlsx", "csv"], default="xlsx")
    parser.add_argument("--worker-pid", type=int, default=None, help="Celery worker pid, to report peak memory")
    args = parser.parse_args()
    api = args.base_url.rstrip("/") + "/api/v1"
    client = httpx.Client(timeout=1800)

    slug = "bench" + str(int(time.time()))[-7:]
    reg = client.post(
        api + "/auth/register-tenant",
        json={"company_name": slug, "slug": slug, "admin_name": "Bench", "admin_email": f"b@{slug}.com",
                  "admin_password": "SecurePassword123!"},
    )
    reg.raise_for_status()
    headers = {"Authorization": "Bearer " + reg.json()["access_token"]}

    path = os.path.join(tempfile.gettempdir(), f"bench_{args.rows}.{args.format}")
    t0 = time.time()
    if not os.path.exists(path):  # reuse a generated file between runs
        (write_csv if args.format == "csv" else write_workbook)(path, args.rows)
    print(f"generated {args.rows:,} rows in {time.time() - t0:.1f}s ({os.path.getsize(path) / 1e6:.1f} MB)")

    loan = next(s for s in client.get(api + "/schemas", headers=headers).json() if s["name"] == "LoanContract")
    job = client.post(api + "/projects/jobs", json={"title": "bench", "import_mode": "DELTA"}, headers=headers).json()
    jid = job["id"]

    def timed(label: str, fn):
        start = time.time()
        res = fn()
        print(f"{label}: {time.time() - start:.1f}s")
        return res

    with open(path, "rb") as fh:
        timed("upload", lambda: client.post(f"{api}/projects/jobs/{jid}/upload", headers=headers,
              files={"file": (os.path.basename(path), fh, "application/octet-stream")}).raise_for_status())
    timed("analysis", lambda: client.get(f"{api}/projects/jobs/{jid}/analysis", headers=headers).raise_for_status())

    start = time.time()
    rss = PeakRss(args.worker_pid)
    client.post(f"{api}/projects/jobs/{jid}/process", headers=headers,
                json={"schema_id": loan["id"], "mapping": {h: h for h in HEADERS}, "sheet_name": "Loans"}).raise_for_status()
    while True:
        state = client.get(f"{api}/projects/jobs/{jid}", headers=headers).json()
        if state["status"] in ("STAGING", "FAILED"):
            break
        time.sleep(1)
    took = time.time() - start
    print(f"import to staging: {state['status']} in {took:.1f}s = {args.rows / took:,.0f} rows/s{rss.report()}")
    if state["status"] != "STAGING":
        print(state.get("error_message"))
        return 1

    def ms(label: str, url: str):
        start = time.time()
        body = client.get(api + url, headers=headers).json()
        print(f"{label}: {1000 * (time.time() - start):.0f} ms")
        return body

    summary = ms("summary", f"/staging/{jid}/summary")
    print("  counts:", {k: summary[k] for k in ("total", "valid", "warning", "critical", "excluded")})
    ms("first page of blocking rows", f"/staging/{jid}/records?status=CRITICAL_ERROR&limit=50")
    ms("deep page (after_row)", f"/staging/{jid}/records?status=CRITICAL_ERROR&limit=50&after_row={args.rows // 2}")

    start = time.time()
    done = client.post(f"{api}/staging/{jid}/bulk-exclude", headers=headers,
                       json={"status": "CRITICAL_ERROR", "reason": "benchmark"}).json()
    print(f"bulk exclude {done['affected']:,} blocking rows: {time.time() - start:.1f}s")

    start = time.time()
    rss = PeakRss(args.worker_pid)
    first = client.post(f"{api}/staging/{jid}/approve", headers=headers)
    first.raise_for_status()
    while True:
        state = client.get(f"{api}/projects/jobs/{jid}", headers=headers).json()
        if state["status"] == "COMMITTED" or (state["status"] == "COMMITTING" and state.get("error_message")):
            break
        time.sleep(1)
    took = time.time() - start
    committed = (state.get("commit") or {}).get("created", 0)
    print(
        f"approve + commit: {state['status']} in {took:.1f}s = {committed / max(took, 0.001):,.0f} rows/s{rss.report()}",
        state.get("commit"),
    )

    start = time.time()
    hit = client.post(api + "/knowledge/query", json={"query": "show contract_number LN-00000007"}, headers=headers).json()
    print(f"identifier lookup: {1000 * (time.time() - start):.0f} ms ({hit.get('method')})")

    start = time.time()
    back = client.post(f"{api}/staging/{jid}/rollback", headers=headers).json()
    print(f"rollback: {back.get('removed'):,} removed in {time.time() - start:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
