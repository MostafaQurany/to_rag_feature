"""Answer counts, sums, extremes, filters and lists with exact SQL over committed entities.

Retrieval sees only the top-k chunks, so it cannot answer "how many", "highest" or "all rows
where ...". This module lets the LLM do the one thing it is good at here, translating a question
into a small JSON spec, and then validates that spec against the tenant's schemas and runs it as
a parameterised query. The numbers in the answer come from the database, never from the model.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import BigInteger, Boolean, Date, Numeric, and_, cast, func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.core.gemini_client import GeminiQuotaError
from src.core.llm_provider import BaseLLMProvider, get_llm_provider
from src.finance.normalize import CANONICAL, canonical_value
from src.storage.models import Entity, MappingMemory, SchemaDefinition

MAX_LIST_ROWS = 20
MAX_CITATIONS = 10

# Cheap pre-gate: only questions that look analytical pay for a planner LLM call.
_ANALYTIC_RE = re.compile(
    r"\b(how many|count|total|sum|average|avg|mean|max|min|maximum|minimum|highest|lowest|largest|"
    r"smallest|biggest|most|least|above|below|greater|less than|more than|over|under|at least|"
    r"at most|between|list|all|every|each|top|bottom|oldest|newest|latest|earliest)\b"
    r"|كم|عدد|إجمالي|اجمالي|مجموع|متوسط|أعلى|اعلى|أكبر|اكبر|أقل|اقل|أصغر|اصغر|أكثر|اكثر|فوق|تحت|"
    r"كل |قائمة|اعرض|أظهر|اظهر|أحدث|احدث|أقدم|اقدم",
    re.IGNORECASE,
)
_ARABIC_RE = re.compile(r"[؀-ۿ]")

NUMERIC_TYPES = {"NUMERIC", "INTEGER"}
ORDERED_TYPES = NUMERIC_TYPES | {"DATE"}


class Filter(BaseModel):
    field: str
    op: Literal["=", "!=", ">", ">=", "<", "<=", "contains"]
    value: str


OPS = ["count", "count_distinct", "sum", "avg", "min", "max", "list"]
MAX_GROUPS = 60


class QuerySpec(BaseModel):
    structured: bool
    schema_name: str = ""
    op: Literal["count", "count_distinct", "sum", "avg", "min", "max", "list"] = "count"
    field: str | None = None
    filters: list[Filter] = Field(default_factory=list)
    order_by: str | None = None
    order: Literal["asc", "desc"] = "desc"
    limit: int = MAX_LIST_ROWS
    # "total amount per customer", "top 10 customers", "monthly totals": one row per group
    group_by: str | None = None
    group_period: Literal["month", "year"] | None = None  # only with a DATE group_by


class StructuredAnswer(BaseModel):
    answer: str
    citations: list[dict[str, str | int]]
    note: str | None = None


# schema name -> {"ids": [schema ids of every version], "fields": {field_name: data_type},
#                 "semantic_types": {field_name: semantic_type}}
Catalog = dict[str, dict[str, Any]]

def _planner_schema(catalog: Catalog) -> dict[str, Any]:
    """JSON schema for the planner, with enums built from this tenant's real names."""
    schema_names = sorted(catalog)
    field_names = sorted({f for entry in catalog.values() for f in entry["fields"]})
    nullable_field: dict[str, Any] = {"anyOf": [{"type": "string", "enum": field_names}, {"type": "null"}]}
    return {
        "type": "object",
        "properties": {
            "structured": {"type": "boolean"},
            "schema_name": {"type": "string", "enum": schema_names},
            "op": {"type": "string", "enum": OPS},
            "field": nullable_field,
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {"type": "string", "enum": field_names},
                        "op": {"type": "string", "enum": ["=", "!=", ">", ">=", "<", "<=", "contains"]},
                        "value": {"type": "string"},
                    },
                    "required": ["field", "op", "value"],
                },
            },
            "order_by": nullable_field,
            "order": {"type": "string", "enum": ["asc", "desc"]},
            "limit": {"type": "integer"},
            "group_by": nullable_field,
            "group_period": {"anyOf": [{"type": "string", "enum": ["month", "year"]}, {"type": "null"}]},
        },
        "required": [
            "structured", "schema_name", "op", "field", "filters", "order_by", "order", "limit",
            "group_by", "group_period",
        ],
    }


def looks_analytical(question: str) -> bool:
    return bool(_ANALYTIC_RE.search(question))


def mentions_catalog(question: str, catalog: Catalog) -> bool:
    """True when the question names one of the tenant's schemas or fields ("amount for any client").

    Such a question is about the tenant's table data even without a word like "total" or "how many",
    so it goes to the planner, which can still decline and let retrieval handle it.
    """
    low = question.casefold()
    for schema_name, entry in catalog.items():
        if schema_name.casefold() in low:
            return True
        for field_name in entry["fields"]:
            if len(field_name) >= 4 and re.search(
                rf"(?<![a-z0-9_]){re.escape(field_name.casefold())}(?![a-z0-9_])", low
            ):
                return True
        # the original spreadsheet headers ("المبلغ", "Amount (EGP)") name the field just as well
        for labels in entry.get("labels", {}).values():
            if any(len(lb) >= 3 and lb.casefold() in low for lb in labels):
                return True
    return False


def is_arabic(text: str) -> bool:
    return bool(_ARABIC_RE.search(text))


async def load_catalog(db: AsyncSession, tenant_id: str) -> Catalog:
    rows = (
        (
            await db.execute(
                select(SchemaDefinition)
                .options(selectinload(SchemaDefinition.fields))
                .where(
                    SchemaDefinition.tenant_id == uuid.UUID(tenant_id),
                    SchemaDefinition.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    catalog: Catalog = {}
    by_id: dict[uuid.UUID, str] = {}
    for sd in sorted(rows, key=lambda s: s.version):
        entry = catalog.setdefault(sd.name, {"ids": [], "fields": {}, "semantic_types": {}, "labels": {}})
        entry["ids"].append(sd.id)
        by_id[sd.id] = sd.name
        # the newest version wins for a field's type and semantic type
        for f in sd.fields:
            entry["fields"][f.field_name] = f.data_type.upper()
            entry["semantic_types"][f.field_name] = f.semantic_type
    # labels: the spreadsheet headers confirmed for each field (mapping memory), e.g. amount <- "المبلغ"
    memories = (
        await db.execute(
            select(MappingMemory.schema_id, MappingMemory.mapping).where(
                MappingMemory.tenant_id == uuid.UUID(tenant_id)
            )
        )
    ).all()
    for schema_id, mapping in memories:
        name = by_id.get(schema_id)
        if name is None:
            continue
        labels = catalog[name]["labels"]
        for header, field in (mapping or {}).items():
            if field and field in catalog[name]["fields"] and header != field:
                bucket = labels.setdefault(field, [])
                if header not in bucket and len(bucket) < 6:
                    bucket.append(header)
    return catalog


def _catalog_text(catalog: Catalog) -> str:
    lines = []
    for name, entry in catalog.items():
        labels = entry.get("labels", {})
        cols = ", ".join(
            f"{f} ({t}{'; headers: ' + ' / '.join(labels[f]) if labels.get(f) else ''})"
            for f, t in entry["fields"].items()
        )
        lines.append(f"- {name}: {cols}")
    return "\n".join(lines)


async def plan_query(
    question: str, catalog: Catalog, llm: BaseLLMProvider | None = None
) -> QuerySpec | None:
    """Ask the LLM for a query spec. Returns None when it declines or the output is unusable."""
    if not catalog:
        return None
    provider = llm or get_llm_provider()
    prompt = f"""Translate the user's question into a database query spec over the tables below.
Set structured=true ONLY when the question asks for a count, sum, average, minimum, maximum,
a filtered set of records, or a list of records. Set structured=false for questions about the
text of documents, policies or contracts, or when no table fits.

Tables and fields:
{_catalog_text(catalog)}

Rules:
- Use only the table and field names listed above, spelled exactly.
- op is one of count, count_distinct, sum, avg, min, max, list. sum/avg need a numeric field; min/max a
  numeric or date field; count_distinct counts different values of field ("how many customers paid").
- A field's "headers" are the column names people use for it in their spreadsheets; match questions to them.
- "per / by / for each / لكل / حسب" means group_by that field; "monthly / per month / شهري" means group_by a
  date field with group_period=month ("yearly" -> year). With group_by, "top N" sets limit=N and order=desc,
  "bottom N" order=asc. Without grouping leave group_by and group_period null.
- For "list" you may set order_by (a field) and order (asc/desc). Leave limit at {MAX_LIST_ROWS}.
- Put every condition in filters as {{field, op, value}}; value is always a string. Dates are YYYY-MM-DD.
- "highest/largest/most expensive" means op=max on that field, "lowest/smallest" means op=min.
- "above / over / more than / greater than" is op ">"; "at least / minimum of" is ">="; "below / under / less than" is "<"; "at most" is "<=".
- Never invent values. Copy filter values from the question.

Question: {question}"""
    resp = await provider.generate(
        prompt=prompt,
        system_prompt="You output only a JSON object matching the schema.",
        json_schema=_planner_schema(catalog),
        temperature=0.0,
    )
    try:
        spec = QuerySpec.model_validate(json.loads(resp.content))
    except (ValueError, ValidationError):
        return None
    if not spec.structured:
        return None
    return _repair(spec, catalog)


def _repair(spec: QuerySpec, catalog: Catalog) -> QuerySpec:
    """Fix harmless planner slips: an empty schema name, or 'amount DESC' in order_by."""
    if spec.order_by:
        parts = spec.order_by.split()
        if len(parts) == 2 and parts[1].lower() in {"asc", "desc"}:
            spec.order_by, spec.order = parts[0], parts[1].lower()  # type: ignore[assignment]
    if spec.schema_name not in catalog:
        used = {f.field for f in spec.filters} | {x for x in (spec.field, spec.order_by) if x}
        owners = [n for n, e in catalog.items() if used and used <= set(e["fields"])]
        if len(owners) == 1:
            spec.schema_name = owners[0]
    return spec


def validate_spec(spec: QuerySpec, catalog: Catalog) -> dict[str, str]:
    """Check the spec against the catalog; returns the field-type map of the chosen schema."""
    entry = catalog.get(spec.schema_name)
    if entry is None:
        raise ValueError(f"unknown schema '{spec.schema_name}'")
    fields: dict[str, str] = entry["fields"]

    if spec.op in {"sum", "avg"}:
        if spec.field not in fields or fields[spec.field] not in NUMERIC_TYPES:
            raise ValueError("sum/avg need a numeric field")
    if spec.op in {"min", "max"}:
        if spec.field not in fields or fields[spec.field] not in ORDERED_TYPES:
            raise ValueError("min/max need a numeric or date field")
    if spec.op == "count_distinct" and spec.field not in fields:
        raise ValueError("count_distinct needs a field")
    if spec.group_by is not None:
        if spec.group_by not in fields:
            raise ValueError(f"unknown group_by '{spec.group_by}'")
        if spec.op == "list":
            raise ValueError("list cannot be grouped")
        if spec.group_period and fields[spec.group_by] != "DATE":
            raise ValueError("group_period needs a date field")
    elif spec.group_period:
        raise ValueError("group_period needs group_by")
    if spec.order_by is not None and spec.order_by not in fields:
        raise ValueError(f"unknown order_by '{spec.order_by}'")
    for flt in spec.filters:
        if flt.field not in fields:
            raise ValueError(f"unknown filter field '{flt.field}'")
        ftype = fields[flt.field]
        if flt.op in {">", ">=", "<", "<="} and ftype not in ORDERED_TYPES:
            raise ValueError(f"operator {flt.op} not allowed on {ftype}")
        if flt.op == "contains" and ftype != "STRING":
            raise ValueError("contains only works on text fields")
        _coerce(flt.value, ftype)
    return fields


def _coerce(value: str, data_type: str) -> Any:
    text = value.strip()
    try:
        if data_type in NUMERIC_TYPES:
            number = Decimal(text.replace(",", ""))
            if not number.is_finite():
                raise ValueError("non-finite number")
            return int(number) if data_type == "INTEGER" and number == number.to_integral() else number
        if data_type == "DATE":
            return date.fromisoformat(text)
        if data_type == "BOOLEAN":
            lowered = text.lower()
            if lowered in {"true", "yes", "1"}:
                return True
            if lowered in {"false", "no", "0"}:
                return False
            raise ValueError("not a boolean")
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"value '{value}' is not a valid {data_type}") from exc
    return text


def _column(field: str, data_type: str) -> Any:
    raw = Entity.attributes[field].astext
    if data_type == "NUMERIC":
        return cast(raw, Numeric)
    if data_type == "INTEGER":
        return cast(raw, BigInteger)
    if data_type == "DATE":
        return cast(raw, Date)
    if data_type == "BOOLEAN":
        return cast(raw, Boolean)
    return raw


def _conditions(
    tenant_id: str, spec: QuerySpec, entry: dict[str, Any], job_ids: list[uuid.UUID] | None = None
) -> list[Any]:
    fields: dict[str, str] = entry["fields"]
    conds: list[Any] = [
        Entity.tenant_id == uuid.UUID(tenant_id),
        Entity.schema_id.in_(entry["ids"]),
        Entity.is_current.is_(True),
    ]
    if job_ids is not None:
        conds.append(Entity.import_job_id.in_(job_ids))  # the files / imports the question is scoped to
    for flt in spec.filters:
        col = _column(flt.field, fields[flt.field])
        semantic_type = entry.get("semantic_types", {}).get(flt.field)
        raw_value = canonical_value(semantic_type, flt.value) if semantic_type in CANONICAL else None
        value = _coerce(raw_value if raw_value is not None else flt.value, fields[flt.field])
        if flt.op == "=":
            conds.append(col == value)
        elif flt.op == "!=":
            conds.append(col != value)
        elif flt.op == ">":
            conds.append(col > value)
        elif flt.op == ">=":
            conds.append(col >= value)
        elif flt.op == "<":
            conds.append(col < value)
        elif flt.op == "<=":
            conds.append(col <= value)
        elif raw_value is not None:
            conds.append(col == value)
        else:
            escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conds.append(col.ilike(f"%{escaped}%", escape="\\"))
    return conds


def _fmt(value: Any) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _citation(entity: Entity) -> dict[str, str | int]:
    prov = entity.provenance_summary or {}
    citation: dict[str, str | int] = {"file_name": str(prov.get("file_name", "Unknown File"))}
    if isinstance(prov.get("sheet"), str):
        citation["sheet"] = prov["sheet"]
    if isinstance(prov.get("row"), int):
        citation["row"] = prov["row"]
    if isinstance(prov.get("page_no"), int):
        citation["page_no"] = prov["page_no"]
    return citation


def _describe_filters(spec: QuerySpec, ar: bool) -> str:
    if not spec.filters:
        return ""
    parts = [f"{f.field} {f.op} {f.value}" for f in spec.filters]
    return (" حيث " if ar else " where ") + " and ".join(parts)


async def execute_spec(
    db: AsyncSession,
    tenant_id: str,
    spec: QuerySpec,
    catalog: Catalog,
    *,
    arabic: bool = False,
    job_ids: list[uuid.UUID] | None = None,
) -> StructuredAnswer:
    answer = await _execute(db, tenant_id, spec, catalog, arabic, job_ids)
    if job_ids is None and spec.op in {"count", "sum"} and not spec.group_by:
        # the same question over many imports: say how much each file contributes
        answer.answer += await _per_file(db, tenant_id, spec, catalog, arabic)
    return answer


async def _per_file(db: AsyncSession, tenant_id: str, spec: QuerySpec, catalog: Catalog, arabic: bool) -> str:
    entry = catalog[spec.schema_name]
    fields: dict[str, str] = entry["fields"]
    where = and_(*_conditions(tenant_id, spec, entry))
    value = func.count() if spec.op == "count" else func.sum(_column(spec.field or "", fields.get(spec.field or "", "")))
    file_name = Entity.provenance_summary["file_name"].astext
    rows = (
        await db.execute(
            select(file_name.label("f"), value.label("v")).where(where).group_by(file_name).order_by(value.desc().nulls_last())
        )
    ).all()
    if len(rows) < 2:
        return ""
    shown = rows[:5]
    lines = [f"- {r.f or '?'}: {_fmt(r.v) if r.v is not None else '—'}" for r in shown]
    if len(rows) > len(shown):
        rest = [r.v for r in rows[len(shown):] if r.v is not None]
        total = sum(rest, Decimal(0)) if rest else 0
        lines.append(
            f"- {len(rows) - len(shown)} {'ملفات أخرى' if arabic else 'other files'}: {_fmt(total)}"
        )
    head = "حسب الملف:" if arabic else "By file:"
    return "\n\n" + head + "\n" + "\n".join(lines)


async def _execute(
    db: AsyncSession,
    tenant_id: str,
    spec: QuerySpec,
    catalog: Catalog,
    arabic: bool,
    job_ids: list[uuid.UUID] | None,
) -> StructuredAnswer:
    fields = validate_spec(spec, catalog)
    entry = catalog[spec.schema_name]
    conds = _conditions(tenant_id, spec, entry, job_ids)
    where = and_(*conds)
    scope = _describe_filters(spec, arabic)
    name = spec.schema_name

    total = (await db.execute(select(func.count()).select_from(Entity).where(where))).scalar_one()

    if spec.group_by:
        return await _grouped(db, spec, fields, where, total, scope, arabic)

    if spec.op == "count_distinct":
        assert spec.field is not None
        distinct = (
            await db.execute(select(func.count(func.distinct(Entity.attributes[spec.field].astext))).where(where))
        ).scalar_one()
        text = (
            f"عدد القيم المختلفة لـ {spec.field} في {name}{scope}: {distinct} (من {total} سجل)."
            if arabic
            else f"{distinct} different {spec.field} values across {total} {name} records{scope}."
        )
        return StructuredAnswer(answer=text, citations=[], note=_method_note(arabic))

    if spec.op == "count":
        text = (
            f"عدد سجلات {name}{scope}: {total}."
            if arabic
            else f"There are {total} {name} records{scope}."
        )
        return StructuredAnswer(answer=text, citations=[], note=_method_note(arabic))

    if spec.op in {"sum", "avg", "min", "max"}:
        assert spec.field is not None
        col = _column(spec.field, fields[spec.field])
        agg_fns: dict[str, Any] = {"sum": func.sum, "avg": func.avg, "min": func.min, "max": func.max}
        agg = agg_fns[spec.op](col)
        value = (await db.execute(select(agg).where(where))).scalar_one()
        if value is None and total > 0:
            text = (
                f"يوجد {total} سجل في {name}{scope}، لكن لا توجد قيمة في الحقل {spec.field} لأي منها."
                if arabic
                else f"There are {total} {name} records{scope}, but none has a value in '{spec.field}'."
            )
            return StructuredAnswer(answer=text, citations=[], note=_method_note(arabic))
        if value is None or total == 0:
            text = (
                f"لا توجد سجلات {name}{scope} لحساب النتيجة."
                if arabic
                else f"No {name} records{scope} to compute this from."
            )
            return StructuredAnswer(answer=text, citations=[], note=_method_note(arabic))
        shown = value
        if spec.op == "avg" and isinstance(value, Decimal):
            shown = value.quantize(Decimal("0.0001"))
        label = {"sum": "sum", "avg": "average", "min": "minimum", "max": "maximum"}[spec.op]
        extra = ""
        citations: list[dict[str, str | int]] = []
        if spec.op in {"min", "max"}:
            holders = (
                (await db.execute(select(Entity).where(where, col == value).limit(5))).scalars().all()
            )
            ids = ", ".join(
                str(h.attributes.get(k)) for h in holders for k in _key_fields(fields)[:1]
            )
            matched = (
                await db.execute(select(func.count()).select_from(Entity).where(where, col == value))
            ).scalar_one()
            extra = (
                f" ({'السجلات' if arabic else 'records'}: {ids}"
                + (f" {'و' if arabic else 'and'} {matched - len(holders)} {'آخرين' if arabic else 'more'}" if matched > len(holders) else "")
                + ")"
            )
            citations = [_citation(h) for h in holders][:MAX_CITATIONS]
        text = (
            f"{label_ar(label)} {spec.field} في {name}{scope}: {_fmt(shown)}{extra}. (من {total} سجل)"
            if arabic
            else f"The {label} of {spec.field} across {total} {name} records{scope} is {_fmt(shown)}{extra}."
        )
        note = _method_note(arabic) + (
            (" المتوسط مقرّب لـ 4 خانات عشرية." if arabic else " Average rounded to 4 decimals.")
            if spec.op == "avg"
            else ""
        )
        return StructuredAnswer(answer=text, citations=citations, note=note)

    # list
    limit = max(1, min(spec.limit, MAX_LIST_ROWS))
    stmt = select(Entity).where(where)
    if spec.order_by:
        order_col = _column(spec.order_by, fields[spec.order_by])
        stmt = stmt.order_by(order_col.desc() if spec.order == "desc" else order_col.asc(), Entity.id)
    else:
        stmt = stmt.order_by(Entity.created_at, Entity.id)
    rows = (await db.execute(stmt.limit(limit))).scalars().all()
    if not rows:
        text = (
            f"لا توجد سجلات {name}{scope}."
            if arabic
            else f"No {name} records{scope}."
        )
        return StructuredAnswer(answer=text, citations=[], note=_method_note(arabic))
    lines = [
        "; ".join(f"{k}={_fmt(r.attributes[k])}" for k in fields if r.attributes.get(k) is not None)
        for r in rows
    ]
    head = (
        f"{len(rows)} من أصل {total} سجل {name}{scope}:"
        if arabic
        else f"Showing {len(rows)} of {total} {name} records{scope}:"
    )
    text = head + "\n" + "\n".join(f"{i}. {ln}" for i, ln in enumerate(lines, 1))
    note = _method_note(arabic)
    if total > len(rows):
        note += (
            f" القائمة جزئية: {total - len(rows)} سجل إضافي غير معروض."
            if arabic
            else f" This list is partial: {total - len(rows)} more matching records are not shown."
        )
    return StructuredAnswer(
        answer=text, citations=[_citation(r) for r in rows][:MAX_CITATIONS], note=note
    )


async def _grouped(
    db: AsyncSession,
    spec: QuerySpec,
    fields: dict[str, str],
    where: Any,
    total: int,
    scope: str,
    arabic: bool,
) -> StructuredAnswer:
    """One aggregate per group ("total amount per customer", "monthly count"), top-N or chronological."""
    assert spec.group_by is not None
    name = spec.schema_name
    raw = Entity.attributes[spec.group_by].astext
    if spec.group_period:
        fmt = "YYYY-MM" if spec.group_period == "month" else "YYYY"
        group: Any = func.to_char(cast(raw, Date), fmt)
    else:
        group = raw
    if spec.op == "count":
        agg: Any = func.count()
    elif spec.op == "count_distinct":
        assert spec.field is not None
        agg = func.count(func.distinct(Entity.attributes[spec.field].astext))
    else:
        assert spec.field is not None
        agg_fns: dict[str, Any] = {"sum": func.sum, "avg": func.avg, "min": func.min, "max": func.max}
        agg = agg_fns[spec.op](_column(spec.field, fields[spec.field]))
    g, v = group.label("g"), agg.label("v")
    groups = (
        await db.execute(select(func.count(func.distinct(group))).where(where))
    ).scalar_one()
    stmt = select(g, v).where(where).group_by(group)
    if spec.group_period:
        limit = MAX_GROUPS  # a time series reads in date order
        stmt = stmt.order_by(group.asc().nulls_last())
    else:
        limit = max(1, min(spec.limit or MAX_LIST_ROWS, MAX_GROUPS))
        stmt = stmt.order_by(v.desc().nulls_last() if spec.order == "desc" else v.asc().nulls_last(), group)
    rows = (await db.execute(stmt.limit(limit))).all()
    if not rows:
        text = f"لا توجد سجلات {name}{scope}." if arabic else f"No {name} records{scope}."
        return StructuredAnswer(answer=text, citations=[], note=_method_note(arabic))

    def shown(value: Any) -> str:
        if isinstance(value, Decimal) and spec.op == "avg":
            value = value.quantize(Decimal("0.0001"))
        return "—" if value is None else _fmt(value)

    what = spec.op if spec.op in {"count", "count_distinct"} else f"{spec.op} of {spec.field}"
    per = spec.group_by + (f" ({spec.group_period})" if spec.group_period else "")
    empty = "(بدون قيمة)" if arabic else "(no value)"
    lines = [f"- {r.g if r.g is not None else empty}: {shown(r.v)}" for r in rows]
    if arabic:
        what_ar = {"count": "العدد", "count_distinct": "عدد القيم المختلفة"}.get(
            spec.op, f"{label_ar({'sum': 'sum', 'avg': 'average', 'min': 'minimum', 'max': 'maximum'}[spec.op])} {spec.field}"
        )
        head = f"{what_ar} لكل {per} في {name}{scope} ({len(rows)} من {groups} مجموعة، {total} سجل):"
    else:
        head = f"{what} per {per} in {name}{scope} ({len(rows)} of {groups} groups, {total} records):"
    note = _method_note(arabic)
    if groups > len(rows):
        note += (
            f" معروض {len(rows)} مجموعة فقط من {groups}."
            if arabic
            else f" Only {len(rows)} of {groups} groups are shown."
        )
    return StructuredAnswer(answer=head + "\n" + "\n".join(lines), citations=[], note=note)


def label_ar(label: str) -> str:
    return {"sum": "مجموع", "average": "متوسط", "minimum": "أقل قيمة لـ", "maximum": "أعلى قيمة لـ"}.get(
        label, label
    )


def _key_fields(fields: dict[str, str]) -> list[str]:
    """First string field, used to name the records holding an extreme value."""
    return [f for f, t in fields.items() if t == "STRING"] or list(fields)


def _method_note(arabic: bool) -> str:
    return (
        "تم الحساب بالاستعلام المباشر على قاعدة البيانات (دقيق)، وليس بالتقدير."
        if arabic
        else "Computed by an exact database query over the committed records, not estimated."
    )


async def try_structured_answer(
    db: AsyncSession,
    tenant_id: str,
    question: str,
    llm: BaseLLMProvider | None = None,
    job_ids: list[uuid.UUID] | None = None,
    before_model_call: Callable[[], Awaitable[None]] | None = None,
) -> StructuredAnswer | None:
    """Return an exact answer, or None so the caller falls back to document retrieval."""
    catalog = await load_catalog(db, tenant_id)
    if not catalog or not (looks_analytical(question) or mentions_catalog(question, catalog)):
        return None
    try:
        if before_model_call is not None:
            await before_model_call()
        spec = await plan_query(question, catalog, llm)
    except GeminiQuotaError:
        raise
    except (RuntimeError, httpx.HTTPError):
        return None  # planner model busy / unreachable: the question goes on to lookup and search
    if spec is None:
        return None
    try:
        return await execute_spec(db, tenant_id, spec, catalog, arabic=is_arabic(question), job_ids=job_ids)
    except (ValueError, DBAPIError):
        await db.rollback()
        return None
