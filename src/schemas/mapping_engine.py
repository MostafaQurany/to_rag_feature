"""Schema Mapping Engine: Matches source file headers to target schema fields."""

import re

from pydantic import BaseModel, Field

from src.core.llm_provider import BaseLLMProvider, get_llm_provider


class ColumnMappingCandidate(BaseModel):
    source_column: str
    target_field: str | None
    confidence: float = Field(ge=0.0, le=1.0)
    is_ambiguous: bool = False
    ambiguity_options: list[str] = Field(default_factory=list)
    reasoning: str


class MappingSuggestionPayload(BaseModel):
    schema_id: str
    schema_name: str
    mappings: list[ColumnMappingCandidate]
    overall_confidence: float
    requires_user_disambiguation: bool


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
    "interest_rate": ["سعر الفائدة", "نسبة الفائدة", "الفائدة", "interest rate", "profit rate", "rate"],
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

    async def suggest_mappings(
        self,
        schema_id: str,
        schema_name: str,
        source_headers: list[str],
        target_fields: list[str],
    ) -> MappingSuggestionPayload:
        """Produce mapping suggestions with confidence scores and ambiguity alerts."""
        candidates = self.match_columns_heuristic(source_headers, target_fields)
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
