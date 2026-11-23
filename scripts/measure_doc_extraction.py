"""Measure how many known facts survive PDF/DOCX parsing + chunking (digital text, OCR, tables).

Usage:  python scripts/measure_doc_extraction.py <test_pack_dir>

It parses the A07-A10 documents of the synthetic test pack with the production parsers and chunker,
then checks whether each reference fact (from Expected_Results) appears in the chunk text. Whitespace
and case are ignored; nothing is normalised beyond that, so a reordered Arabic name or a reformatted
date counts as a miss. Output is per-file recall plus the missing facts, never an average hidden
behind a single number.
"""

import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.knowledge.chunker import chunker  # noqa: E402
from src.parsers import get_parser_for_file  # noqa: E402

FACTS: dict[str, list[str]] = {
    "A07_company_policy_bilingual.docx": ["POL-A-2026-02", "خمسة", "إثبات الدخل", "proof of income"],
    "A08_contract_digital_ar_en.pdf": [
        "CN-A-2026-014", "CUST-001", "ليلى حسن", "120,000.00", "EGP", "2026-03-01", "12",
    ],
    "A09_contract_scanned_image_only.pdf": [
        "CN-A-2026-015", "CUST-002", "أحمد نادر", "240,000.00", "EGP", "2026-04-15", "24",
    ],
    "A10_fees_table_digital.pdf": ["75.00", "25.50", "250.50"],
}


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


async def main(pack: Path) -> int:
    total = found = 0
    for name, facts in FACTS.items():
        path = pack / "Tenant_A" / name
        parsed = await get_parser_for_file(name).parse(str(path), "measure", name)
        body = _squash(" ".join(c.content for c in chunker.chunk_document(parsed)))
        missing = [f for f in facts if _squash(f) not in body]
        total += len(facts)
        found += len(facts) - len(missing)
        print(f"{name}: {len(facts) - len(missing)}/{len(facts)} missing={missing}")
    print(f"TOTAL {found}/{total}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    raise SystemExit(asyncio.run(main(Path(sys.argv[1]))))
