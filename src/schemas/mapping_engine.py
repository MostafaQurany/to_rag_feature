"""Schema Mapping Engine: Matches source file headers to target schema fields."""

import asyncio
import json
import re

from pydantic import BaseModel, Field

from src.core.llm_provider import BaseLLMProvider, get_llm_provider
from src.schemas.inference import infer_type


class ColumnMappingCandidate(BaseModel):
    source_column: str
    target_field: str | None
    confidence: float = Field(ge=0.0, le=1.0)
    is_ambiguous: bool = False
    ambiguity_options: list[str] = Field(default_factory=list)
    reasoning: str
    # set when the column's values all exist as a key in another schema (a foreign key)
    references_schema: str | None = None
    references_field: str | None = None


class MappingSuggestionPayload(BaseModel):
    schema_id: str
    schema_name: str
    mappings: list[ColumnMappingCandidate]
    overall_confidence: float
    requires_user_disambiguation: bool


_IDENTIFIER_TOKENS = {"id", "key", "number", "no", "code", "ssn", "nid"}

# The wizard must not wait on a slow model: past this the dictionary result is used as is.
AI_MAPPING_TIMEOUT_SECONDS = 25.0

# Canonical normalization map for Arabic & English business terms
CANONICAL_SYNONYMS: dict[str, list[str]] = {
    "customer_name": ["اسم العميل", "اسم المقترض", "العميل", "client name", "customer name", "client full name", "borrower name", "اسم المستفيد"],
    "full_name": ["الاسم بالكامل", "اسم العميل", "full name", "client name", "customer full name"],
    "contract_number": ["رقم العقد", "كود العقد", "معرف العقد", "contract no", "contract number", "loan number", "contract id", "رقم التمويل"],
    "finance_amount": ["قيمة التمويل", "مبلغ التمويل", "مبلغ القرض", "قيمة القرض", "finance value", "loan amount", "finance amount", "credit limit", "المبلغ"],
    "phone": ["رقم التليفون", "تليفون", "موبايل", "الهاتف", "رقم الموبايل", "phone", "mobile", "phone number", "customer mobile"],
    "national_id": ["الرقم القومي", "رقم الهوية", "بطاقة الرقم القومي", "national id", "id number", "ssn", "civil id"],
    "duration_months": ["مدة السداد", "المدة بالشهور", "عدد الشهور", "duration months", "tenor", "loan duration", "months"],
    "start_date": ["تاريخ بداية العقد", "تاريخ البداية", "تاريخ التعاقد", "start date", "issue date", "contract date", "تاريخ المنح", "تاريخ الصرف", "disbursement date", "disbursement_date"],
    "interest_rate": ["سعر الفائدة", "نسبة الفائدة", "الفائدة", "interest rate", "profit rate", "rate", "نسبة العائد", "العائد"],
    # finance pack (lending, collections, cheques)
    "customer_id": ["رقم العميل", "كود العميل", "معرف العميل", "customer id", "customer no", "customer code", "client id", "client no", "cif"],
    "mobile": ["رقم الموبايل", "الموبايل", "موبايل", "رقم المحمول", "المحمول", "تليفون", "رقم التليفون", "الهاتف", "mobile", "mobile no", "phone", "phone number", "cell"],
    "address": ["العنوان", "عنوان العميل", "address"],
    "branch": ["الفرع", "فرع", "branch", "branch name"],
    "principal": ["أصل المبلغ", "اصل المبلغ", "أصل التمويل", "اصل التمويل", "قيمة التمويل", "مبلغ التمويل", "مبلغ القرض", "principal", "loan amount", "finance amount", "financed amount"],
    "tenor_months": ["مدة التمويل", "المدة", "مدة السداد", "عدد الأشهر", "عدد الشهور", "عدد الاقساط", "عدد الأقساط", "tenor", "tenure", "term months", "duration"],
    "end_date": ["تاريخ النهاية", "تاريخ الانتهاء", "تاريخ انتهاء العقد", "end date", "maturity date", "maturity"],
    "product": ["المنتج", "نوع التمويل", "نوع المنتج", "product", "product type", "loan type"],
    "officer": ["المسؤول", "مسؤول الائتمان", "الموظف", "مندوب", "officer", "loan officer", "credit officer", "sales rep"],
    "guarantee_id": ["رقم الضمان", "كود الضامن", "رقم الضامن", "guarantee id", "guarantor id"],
    "relation": ["صلة القرابة", "العلاقة", "relation", "relationship"],
    "installment_id": ["كود القسط", "معرف القسط", "installment id", "schedule id"],
    "installment_no": ["رقم القسط", "القسط رقم", "ترتيب القسط", "installment no", "installment number", "inst no", "seq"],
    "due_date": ["تاريخ الاستحقاق", "تاريخ استحقاق", "الاستحقاق", "تاريخ القسط", "due date", "maturity date of cheque"],
    "principal_part": ["أصل القسط", "اصل القسط", "جزء الأصل", "principal part", "principal portion"],
    "interest_part": ["فائدة القسط", "عائد القسط", "جزء الفائدة", "interest part", "interest portion", "profit part"],
    "fees_part": ["المصاريف", "مصاريف إدارية", "الرسوم", "fees", "fees part", "admin fees"],
    "amount_due": ["قيمة القسط", "مبلغ القسط", "المستحق", "المبلغ المستحق", "installment amount", "amount due", "due amount", "emi"],
    "receipt_number": ["رقم الإيصال", "رقم الايصال", "رقم السند", "إيصال", "ايصال", "receipt no", "receipt number", "voucher no", "payment id"],
    "payment_date": ["تاريخ السداد", "تاريخ الدفع", "تاريخ التحصيل", "payment date", "paid on", "collection date"],
    "amount": ["المبلغ", "المبلغ المسدد", "المسدد", "قيمة السداد", "المدفوع", "قيمة الشيك", "amount", "paid amount", "amount paid", "cheque amount", "value"],
    "method": ["طريقة السداد", "طريقة الدفع", "وسيلة الدفع", "payment method", "method", "pay mode", "mode"],
    "cheque_number": ["رقم الشيك", "رقم الشيكات", "cheque no", "cheque number", "check no", "check number"],
    "bank": ["البنك", "اسم البنك", "بنك", "bank", "bank name", "drawee bank"],
    "bank_branch": ["فرع البنك", "bank branch"],
    "account_number": ["رقم الحساب", "الحساب", "account no", "account number", "iban"],
    "drawer_name": ["الساحب", "اسم الساحب", "صاحب الشيك", "drawer", "drawer name", "issuer"],
    "status": ["الحالة", "حالة الشيك", "حالة العقد", "status", "cheque status", "contract status"],
    "currency": ["العملة", "عملة", "currency", "ccy"],
}

AMBIGUOUS_COLUMNS: dict[str, list[str]] = {
    "balance": ["outstanding_balance", "account_balance", "original_balance"],
    "value": ["finance_amount", "outstanding_balance", "transaction_value"],
    "القيمة": ["finance_amount", "outstanding_balance", "transaction_value"],
    "قيمة": ["finance_amount", "outstanding_balance", "transaction_value"],
    "رصيد": ["outstanding_balance", "account_balance", "original_balance"],
    "date": ["start_date", "end_date", "payment_date"],
    "تاريخ": ["start_date", "end_date", "payment_date"],
    "status": ["loan_status", "customer_status", "payment_status"],
    "الحالة": ["loan_status", "customer_status", "payment_status"],
}


class SchemaMappingEngine:
    def __init__(self, llm_provider: BaseLLMProvider | None = None):
        self.llm = llm_provider or get_llm_provider()

    def _clean_header(self, h: str) -> str:
        return re.sub(r"[_\-\s]+", " ", h.strip().lower())

    def _variants(self, header: str) -> list[str]:
        """The header itself plus each part of a bilingual/annotated header.

        "Full Name / الاسم" -> ["full name / الاسم", "full name", "الاسم"];
        "Amount (EGP)" -> ["amount (egp)", "amount", "egp"].
        """
        out = [self._clean_header(header)]
        for part in re.split(r"[/|()\[\]،,;:]+", header):
            cleaned = self._clean_header(part)
            if cleaned and cleaned not in out:
                out.append(cleaned)
        return out

    def match_columns_heuristic(
        self, source_headers: list[str], target_fields: list[str]
    ) -> list[ColumnMappingCandidate]:
        """High-speed heuristic matching using normalized business dictionaries."""
        results: list[ColumnMappingCandidate] = []
        cleaned_targets = {tf: self._clean_header(tf) for tf in target_fields}

        for src_h in source_headers:
            variants = self._variants(src_h)

            matched_field: str | None = None
            highest_conf = 0.0
            reasoning = "No automatic match found."

            # 1. A header that names a field of THIS schema is not ambiguous for this schema.
            for tf, cleaned_tf in cleaned_targets.items():
                if cleaned_tf in variants:
                    matched_field, highest_conf = tf, 1.0
                    reasoning = "Exact normalized name match."
                    break

            # 2. Known business synonyms.
            if matched_field is None:
                for tf in target_fields:
                    synonyms = {self._clean_header(s) for s in CANONICAL_SYNONYMS.get(tf, [])}
                    if synonyms & set(variants):
                        matched_field, highest_conf = tf, 0.95
                        reasoning = f"Matched known business synonym for '{tf}'."
                        break

            # 3. Genuinely ambiguous headers, but only options that exist in this schema are offered.
            if matched_field is None:
                for variant in variants:
                    options = [o for o in AMBIGUOUS_COLUMNS.get(variant, []) if o in target_fields]
                    if options:
                        results.append(
                            ColumnMappingCandidate(
                                source_column=src_h,
                                target_field=None,
                                confidence=0.5,
                                is_ambiguous=True,
                                ambiguity_options=options,
                                reasoning=f"Header '{src_h}' is ambiguous and can represent multiple fields.",
                            )
                        )
                        break
                else:
                    options = []
                if options:
                    continue

            results.append(
                ColumnMappingCandidate(
                    source_column=src_h,
                    target_field=matched_field,
                    confidence=highest_conf,
                    is_ambiguous=False,
                    reasoning=reasoning,
                )
            )

        return results

    @staticmethod
    def _plausible(target: str, info: str, values: list[str]) -> bool:
        """Deterministic guard on an AI pick: the sample values must be able to live in that field."""
        vals = [v for v in values if v and v.strip()]
        if not vals:
            return True
        dtype = info.split(",")[0].strip()
        kind = infer_type(vals)[0]
        if dtype in {"NUMERIC", "INTEGER"} and kind not in {"NUMERIC", "INTEGER"}:
            return False
        if dtype == "DATE" and kind != "DATE":
            return False
        if dtype == "BOOLEAN" and kind != "BOOLEAN":
            return False
        tokens = {t for t in target.lower().split("_") if t}
        if tokens & _IDENTIFIER_TOKENS and not any(ch.isdigit() for v in vals for ch in v):
            return False  # an identifier/number field is not filled with words (e.g. a city)
        return True

    async def _ai_fill(
        self,
        candidates: list[ColumnMappingCandidate],
        target_fields: list[str],
        field_info: dict[str, str],
        samples: dict[str, list[str]],
    ) -> None:
        """Let the LLM propose a target for headers the dictionary could not place.

        The model only chooses among this schema's real field names (enforced by a JSON-schema enum and
        re-checked here), never reuses a field another column already took, and its picks are marked
        with lower confidence so the reviewer still sees them as suggestions, not facts.
        """
        open_cols = [c for c in candidates if c.target_field is None and not c.is_ambiguous]
        taken = {c.target_field for c in candidates if c.target_field}
        free = [f for f in target_fields if f not in taken]
        if not open_cols or not free:
            return
        listing = "\n".join(
            f"- {c.source_column}: sample values {samples.get(c.source_column, [])[:3]}" for c in open_cols
        )
        fields = "\n".join(f"- {f} ({field_info.get(f, '')})" for f in free)
        prompt = f"""Match spreadsheet columns to the fields of a target schema. Headers may be English, Arabic or abbreviations.

Target fields (use these exact names):
{fields}

Spreadsheet columns with example values:
{listing}

Rules:
- Pick a target field only when the header and the example values clearly mean that field. Otherwise answer "none".
- Each target field can be used for at most one column.
- An identifier column (id, key, ref, code, number) is not a person or company name, and a name is not an identifier. Look at the example values.
- Never invent field names."""
        schema = {
            "type": "object",
            "properties": {
                "mappings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "source_column": {"type": "string", "enum": [c.source_column for c in open_cols]},
                            "target_field": {"type": "string", "enum": [*free, "none"]},
                        },
                        "required": ["source_column", "target_field"],
                    },
                }
            },
            "required": ["mappings"],
        }
        try:
            resp = await asyncio.wait_for(
                self.llm.generate(
                    prompt=prompt,
                    system_prompt="You output only a JSON object matching the schema.",
                    json_schema=schema,
                    temperature=0.0,
                ),
                timeout=AI_MAPPING_TIMEOUT_SECONDS,
            )
            picks = json.loads(resp.content).get("mappings", [])
        except Exception:  # LLM slow, unavailable or malformed: keep the dictionary result
            return
        by_col = {c.source_column: c for c in open_cols}
        used: set[str] = set()
        for pick in picks if isinstance(picks, list) else []:
            col = by_col.get(pick.get("source_column", "")) if isinstance(pick, dict) else None
            target = pick.get("target_field") if isinstance(pick, dict) else None
            if col is None or col.target_field or target not in free or target in used:
                continue
            if not self._plausible(target, field_info.get(target, ""), samples.get(col.source_column, [])):
                continue
            col.target_field = target
            col.confidence = 0.7
            col.reasoning = "AI suggestion from header and sample values; please review."
            used.add(target)

    async def suggest_mappings(
        self,
        schema_id: str,
        schema_name: str,
        source_headers: list[str],
        target_fields: list[str],
        field_info: dict[str, str] | None = None,
        samples: dict[str, list[str]] | None = None,
    ) -> MappingSuggestionPayload:
        """Produce mapping suggestions with confidence scores and ambiguity alerts."""
        candidates = self.match_columns_heuristic(source_headers, target_fields)
        await self._ai_fill(candidates, target_fields, field_info or {}, samples or {})
        ambiguous_found = any(c.is_ambiguous or c.confidence < 0.7 for c in candidates)
        avg_conf = (
            sum(c.confidence for c in candidates) / len(candidates) if candidates else 0.0
        )

        return MappingSuggestionPayload(
            schema_id=schema_id,
            schema_name=schema_name,
            mappings=candidates,
            overall_confidence=round(avg_conf, 2),
            requires_user_disambiguation=ambiguous_found,
        )


mapping_engine = SchemaMappingEngine()
