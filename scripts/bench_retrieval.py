"""Retrieval benchmark with the real embedding model on a synthetic policy corpus.

    python scripts/bench_retrieval.py

40 clauses spread over 20 pages, 40 paraphrased questions (one per clause). Reports Recall@1,
Recall@5 and page-citation accuracy of the top hit. Synthetic data: use it to compare
configurations (models, thresholds), not as a claim about production corpora.
"""

import asyncio
import os
import sys
import uuid

os.environ.setdefault("EMBEDDING_PROVIDER", "ollama")
os.environ.setdefault("EMBEDDING_MODEL", "qwen3-embedding:0.6b")
os.environ.setdefault("EMBEDDING_DIMENSION", "1024")
os.environ.setdefault("LLM_PROVIDER", "mock")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from httpx import ASGITransport, AsyncClient  # noqa: E402

from src.core.database import tenant_context  # noqa: E402
from src.knowledge.hybrid_retriever import retriever  # noqa: E402
from src.main import app  # noqa: E402
from tests.pdf_factory import make_pdf  # noqa: E402

TOPICS = [
    ("early settlement fee", "{n} percent of the outstanding balance", "What fee applies if I repay the loan early?"),
    ("grace period", "{n} days after the due date before a penalty applies", "How long can a payment be late without a penalty?"),
    ("maximum financing limit", "{n} thousand EGP for individual borrowers", "What is the highest amount an individual can borrow?"),
    ("minimum down payment", "{n} percent of the purchase price", "How much must the customer pay upfront?"),
    ("late payment penalty", "{n} percent per month on the overdue amount", "What is charged on overdue installments?"),
    ("insurance requirement", "life insurance for loans above {n} thousand EGP", "When is life insurance mandatory?"),
    ("guarantor rule", "a guarantor is required when income is below {n} thousand EGP", "When do I need a guarantor?"),
    ("maximum tenor", "{n} months for personal financing", "What is the longest repayment period?"),
    ("document retention", "records are kept for {n} years after closure", "How long are closed account records stored?"),
    ("complaint response", "complaints are answered within {n} working days", "How fast must a customer complaint be answered?"),
]


def build_clauses() -> list[tuple[str, int, str, str]]:
    clauses = []
    for i in range(40):
        topic, template, question = TOPICS[i % len(TOPICS)]
        variant = i // len(TOPICS)
        scope = ["retail", "corporate", "mortgage", "auto"][variant]
        number = 3 + i
        text = f"For {scope} customers the {topic} is {template.format(n=number)}."
        clauses.append((text, i // 2 + 1, f"{question} (for {scope} customers, value {number})", f"c{i}"))
    return clauses


async def main() -> None:
    clauses = build_clauses()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t", timeout=600) as c:
        slug = f"bench-{uuid.uuid4().hex[:6]}"
        reg = await c.post(
            "/api/v1/auth/register-tenant",
            json={"company_name": slug, "slug": slug, "admin_name": "B", "admin_email": f"a@{slug}.com",
                  "admin_password": uuid.uuid4().hex + "Aa1!"},
        )
        t = reg.json()
        h = {"Authorization": f"Bearer {t['access_token']}"}
        job = (await c.post("/api/v1/projects/jobs", json={"title": "bench"}, headers=h)).json()["id"]
        pages = [[text for text, page, _, _ in clauses if page == p] for p in range(1, 21)]
        up = await c.post(
            f"/api/v1/projects/jobs/{job}/upload",
            files={"file": ("policy.pdf", make_pdf(pages), "application/pdf")},
            headers=h,
        )
        file_id = up.json()["id"]
        for text, page, _, _ in clauses:
            r = await c.post("/api/v1/knowledge/index-text",
                             json={"file_id": file_id, "text_content": text, "page_number": page}, headers=h)
            assert r.status_code == 201, r.text
        await c.post(f"/api/v1/knowledge/files/{file_id}/publish", headers=h)

        r1 = r5 = page_ok = 0
        async with tenant_context(t["tenant_id"]) as db:
            for text, page, question, _ in clauses:
                hits = await retriever.search(question, t["tenant_id"], db, top_k=5)
                contents = [x.content for x in hits]
                r1 += bool(contents[:1] and contents[0] == text)
                r5 += text in contents
                page_ok += bool(hits and hits[0].content == text and hits[0].provenance.get("page_no") == page)
        n = len(clauses)
        print(f"questions={n}  Recall@1={r1 / n:.0%}  Recall@5={r5 / n:.0%}  top-1 page-citation accuracy={page_ok / n:.0%}")


if __name__ == "__main__":
    asyncio.run(main())
