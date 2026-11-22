"""Volume benchmark: 100,000 rows x 50 columns through the streaming parser and the real pipeline.

    python scripts/bench_excel_100k.py [--rows 100000]

Reports peak resident memory of (a) the streaming parser alone and (b) the full import pipeline
(parse -> map -> validate -> write staging rows) plus Decimal exactness of a 50,000-row sum.
The plan's targets: no crash, peak worker memory < 300 MB.
"""

import argparse
import asyncio
import os
import sys
import tempfile
import threading
import time
import uuid
from decimal import Decimal

import openpyxl
import psutil

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from httpx import ASGITransport, AsyncClient  # noqa: E402

from src.main import app  # noqa: E402
from src.parsers.excel_streamer import ExcelStreamParser  # noqa: E402


class PeakRss:
    """Sample this process's RSS in a thread and keep the maximum."""

    def __init__(self) -> None:
        self.proc = psutil.Process()
        self.peak = self.proc.memory_info().rss
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.peak = max(self.peak, self.proc.memory_info().rss)
            time.sleep(0.05)

    def __enter__(self) -> "PeakRss":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()

    @property
    def mb(self) -> float:
        return self.peak / (1024 * 1024)


def make_workbook(path: str, rows: int) -> None:
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("Loans")
    ws.append(["contract_number", "customer_name", "finance_amount", "currency"] + [f"extra_{i}" for i in range(46)])
    for i in range(rows):
        ws.append([f"C-{i:07d}", f"Customer {i}", Decimal(i % 9973) + Decimal("0.25"), "EGP"] + [f"v{i}_{j}" for j in range(46)])
    wb.save(path)


async def main(rows: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "big.xlsx")
        t = time.time()
        make_workbook(path, rows)
        size_mb = os.path.getsize(path) / (1024 * 1024)
        print(f"workbook: {rows} rows x 50 cols, {size_mb:.1f} MB (generated in {time.time() - t:.0f}s)")

        # (a) parser alone, summing the amount column with Decimal
        baseline = psutil.Process().memory_info().rss / (1024 * 1024)
        total = Decimal(0)
        count = 0
        t = time.time()
        with PeakRss() as peak:
            for batch in ExcelStreamParser(batch_size=500).stream_rows(path):
                for row in batch:
                    total += row["finance_amount"]
                    count += 1
        expected = sum((Decimal(i % 9973) + Decimal("0.25") for i in range(rows)), Decimal(0))
        print(f"parser   : {count} rows in {time.time() - t:.0f}s, peak RSS {peak.mb:.0f} MB "
              f"(+{peak.mb - baseline:.0f} MB over baseline {baseline:.0f} MB)")
        print(f"decimal  : sum={total} exact={total == expected}")

        # (b) full pipeline through the API
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t", timeout=3600) as c:
            slug = f"bench-{uuid.uuid4().hex[:6]}"
            reg = await c.post(
                "/api/v1/auth/register-tenant",
                json={"company_name": slug, "slug": slug, "admin_name": "B", "admin_email": f"a@{slug}.com",
                      "admin_password": uuid.uuid4().hex + "Aa1!"},
            )
            h = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            loan = next(s for s in (await c.get("/api/v1/schemas", headers=h)).json() if s["name"] == "LoanContract")
            job = (await c.post("/api/v1/projects/jobs", json={"title": "bench"}, headers=h)).json()["id"]
            with open(path, "rb") as fh:
                up = await c.post(f"/api/v1/projects/jobs/{job}/upload", files={"file": ("big.xlsx", fh, "application/octet-stream")}, headers=h)
            assert up.status_code == 201, up.text
            mapping = {k: k for k in ("contract_number", "customer_name", "finance_amount", "currency")}
            t = time.time()
            with PeakRss() as peak:
                await c.post(f"/api/v1/projects/jobs/{job}/process", json={"schema_id": loan["id"], "mapping": mapping}, headers=h)
                status = "QUEUED"
                while status not in ("STAGING", "FAILED"):
                    await asyncio.sleep(2)
                    status = (await c.get(f"/api/v1/projects/jobs/{job}", headers=h)).json()["status"]
            quality = (await c.get(f"/api/v1/projects/jobs/{job}", headers=h)).json()["quality"]
            print(f"pipeline : status={status} in {time.time() - t:.0f}s, peak RSS {peak.mb:.0f} MB, quality={quality}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=100_000)
    asyncio.run(main(ap.parse_args().rows))
