"""Real-model check: PDF -> Docling -> Qwen embeddings -> pgvector -> hybrid search -> Qwen answer.

    python scripts/verify_real_pdf_rag.py

Needs the docker stack, Ollama with the models below, and downloaded Docling weights. Runs the
API in-process. Exits non-zero if a citation points at the wrong page or an answer is missing.
"""

import asyncio
import os
import sys
import time
import uuid

os.environ.setdefault("EMBEDDING_PROVIDER", "ollama")
os.environ.setdefault("EMBEDDING_MODEL", "qwen3-embedding:0.6b")
os.environ.setdefault("EMBEDDING_DIMENSION", "1024")
os.environ.setdefault("LLM_PROVIDER", "ollama")
os.environ.setdefault("LLM_MODEL", "qwen3.5:4b-q4_K_M")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from httpx import ASGITransport, AsyncClient  # noqa: E402

from src.main import app  # noqa: E402
from tests.pdf_factory import POLICY_PAGES, make_pdf  # noqa: E402

# (question, expected page of the evidence, expected fragment in the answer)
QUESTIONS = [
    ("What is the early settlement fee?", 2, "2"),
    ("What is the approved declining interest rate?", 3, "14.5"),
    ("What is the maximum financing limit for individuals?", 3, "500000"),
]


def check(ok: bool, message: str) -> None:
    print(("  OK   " if ok else "  FAIL ") + message)
    if not ok:
        sys.exit(1)


async def main() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t", timeout=600) as c:
        slug = f"real-{uuid.uuid4().hex[:6]}"
        reg = await c.post(
            "/api/v1/auth/register-tenant",
            json={
                "company_name": slug,
                "slug": slug,
                "admin_name": "Real",
                "admin_email": f"a@{slug}.com",
                "admin_password": uuid.uuid4().hex + "Aa1!",
            },
        )
        h = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        job = (await c.post("/api/v1/projects/jobs", json={"title": "policy"}, headers=h)).json()
        up = await c.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("credit_policy.pdf", make_pdf(POLICY_PAGES), "application/pdf")},
            headers=h,
        )
        check(up.status_code == 201, "PDF uploaded")
        file_id = up.json()["id"]

        started = time.time()
        idx = await c.post(f"/api/v1/knowledge/files/{file_id}/index", headers=h)
        check(idx.status_code == 201, f"Docling parsed + embedded {idx.json().get('chunks')} chunks "
                                      f"in {time.time() - started:.0f}s")
        pub = await c.post(f"/api/v1/knowledge/files/{file_id}/publish", headers=h)
        check(pub.status_code == 200, "chunks published")

        hits = 0
        for question, page, fragment in QUESTIONS:
            t = time.time()
            res = (await c.post("/api/v1/knowledge/query", json={"query": question, "top_k": 3}, headers=h)).json()
            pages = [x.get("page_no") for x in res["citations"]]
            print(f"       Q: {question}\n       A: {res['answer'][:140]!r} pages={pages} ({time.time() - t:.1f}s)")
            check(page in pages, f"evidence page {page} is cited")
            check(fragment in res["answer"].replace(",", ""), f"answer contains '{fragment}'")
            check(res["is_grounded"], "answer is grounded")
            hits += 1
        unrelated = (await c.post("/api/v1/knowledge/query", json={"query": "weather satellite orbit"}, headers=h)).json()
        check(not unrelated["is_grounded"], "unrelated question is not grounded")
        print(f"\nAll checks passed ({hits}/{len(QUESTIONS)} questions with correct page citations).")


if __name__ == "__main__":
    asyncio.run(main())
