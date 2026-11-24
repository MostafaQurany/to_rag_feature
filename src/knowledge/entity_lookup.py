"""Find committed records that a question names by identifier (CUST-001, LN-00042, a long number).

Rows of a large import are not embedded, so "show customer CUST-001" cannot rely on semantic search.
This looks the identifier up as ``{field: value}`` containment on the tenant's key and text fields,
which a GIN ``jsonb_path_ops`` index answers in milliseconds at millions of rows, and answers with the
record's own values and its source row. Exact and deterministic: no model is involved.
"""

import json
import re
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.knowledge.structured_query import StructuredAnswer

_TOKEN = re.compile(r"[A-Za-z]{1,12}[-_/]?\d{2,}[\w-]*|\d{5,}")
MAX_TOKENS = 3
MAX_RECORDS = 5
MAX_FIELDS = 15


def identifiers_in(question: str) -> list[str]:
    seen: list[str] = []
    for m in _TOKEN.findall(question):
        token = m.strip("-_/")
        if token and token not in seen:
            seen.append(token)
    return seen[:MAX_TOKENS]


async def lookup_entities(
    db: AsyncSession, tenant_id: str, question: str, *, arabic: bool, job_ids: list[uuid.UUID] | None = None
) -> StructuredAnswer | None:
    """Records whose key or text fields equal an identifier in the question, or None."""
    tokens = identifiers_in(question)
    if not tokens:
        return None
    tenant = uuid.UUID(tenant_id)
    fields = list(
        (
            await db.execute(
                text(
                    "SELECT f.field_name FROM schema_fields f JOIN schema_definitions d ON d.id = f.schema_id "
                    "WHERE d.tenant_id = :t AND (f.is_key OR f.data_type = 'STRING') "
                    "GROUP BY f.field_name ORDER BY bool_or(f.is_key) DESC, f.field_name LIMIT :n"
                ),
                {"t": tenant, "n": MAX_FIELDS},
            )
        ).scalars()
    )
    if not fields:
        return None

    found: list[tuple[str, dict[str, object], dict[str, object]]] = []
    seen_ids: set[uuid.UUID] = set()
    for token in tokens:
        spellings = list(dict.fromkeys([token, token.upper(), token.lower()]))
        params: dict[str, object] = {"t": tenant}
        in_scope = ""
        if job_ids is not None:
            params["jobs"] = job_ids
            in_scope = "AND e.import_job_id = ANY(:jobs)"
        clauses = []
        for fi, field in enumerate(fields):
            for si, spelling in enumerate(spellings):
                name = f"c{fi}_{si}"
                params[name] = json.dumps({field: spelling})
                clauses.append(f"e.attributes @> CAST(:{name} AS jsonb)")
        rows = (
            await db.execute(
                text(
                    f"""
                    WITH hit AS MATERIALIZED (
                        SELECT e.id, e.schema_id, e.attributes, e.provenance_summary
                        FROM entities e
                        WHERE e.tenant_id = :t AND e.is_current {in_scope} AND ({' OR '.join(clauses)})
                        LIMIT 25
                    )
                    SELECT hit.id, d.name AS schema_name, hit.attributes, hit.provenance_summary
                    FROM hit JOIN schema_definitions d ON d.id = hit.schema_id
                    """
                ),
                params,
            )
        ).all()
        for r in rows:
            if r.id in seen_ids:
                continue
            seen_ids.add(r.id)
            found.append((r.schema_name, r.attributes, r.provenance_summary))
            if len(found) >= MAX_RECORDS:
                break
        if len(found) >= MAX_RECORDS:
            break
    if not found:
        return None

    blocks: list[str] = []
    citations: list[dict[str, str | int]] = []
    for schema_name, attributes, prov in found:
        lines = [f"- {k}: {v}" for k, v in attributes.items() if v not in (None, "")]
        blocks.append(f"### {schema_name}\n\n" + "\n".join(lines))
        cite: dict[str, str | int] = {"file_name": str(prov.get("file_name", ""))}
        if prov.get("sheet"):
            cite["sheet"] = str(prov["sheet"])
        row_no = prov.get("row")
        if isinstance(row_no, int):
            cite["row"] = row_no
        citations.append(cite)
    note = (
        "تم العثور على السجل بمطابقة المعرّف في البيانات المعتمدة (بحث مباشر، وليس تقديراً)."
        if arabic
        else "Found by matching the identifier in the approved data (direct lookup, not an estimate)."
    )
    return StructuredAnswer(answer="\n\n".join(blocks), citations=citations, note=note)
