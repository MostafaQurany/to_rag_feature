"""Structured Data Extraction Engine: Extracts typed candidate fields with provenance."""

import json
from decimal import Decimal
from typing import Any
from pydantic import BaseModel, Field

from src.core.llm_provider import BaseLLMProvider, get_llm_provider
from src.parsers.base import ParsedDocument


class ExtractedField(BaseModel):
    field_name: str
    value: Any
    raw_text: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    provenance_pointer: dict[str, Any]  # {file_id, page_no, section_title}
    requires_manual_review: bool = False


class ExtractionBatch(BaseModel):
    file_id: str
    schema_name: str
    records: list[dict[str, Any]] = Field(default_factory=list)
    fields: list[ExtractedField] = Field(default_factory=list)
    total_fields: int = 0
    missing_fields_count: int = 0


def _normalize_ws(text: str) -> str:
    return " ".join(text.split()).lower()


def locate_evidence(doc: ParsedDocument, quote: str | None) -> dict[str, Any]:
    """Find which page/section really contains the evidence quote (None when not found)."""
    if not quote or not quote.strip():
        return {"page_no": None, "bounding_box": None, "section_title": None, "located": False}
    needle = _normalize_ws(quote)
    for sec in doc.sections:
        if needle in _normalize_ws(sec.content) or needle in _normalize_ws(sec.title):
            return {
                "page_no": sec.page_number,
                "bounding_box": sec.bounding_box,
                "section_title": sec.title,
                "located": True,
            }
    return {"page_no": None, "bounding_box": None, "section_title": None, "located": False}


class StructuredExtractionEngine:
    def __init__(self, llm_provider: BaseLLMProvider | None = None):
        self.llm = llm_provider or get_llm_provider()

    async def extract_from_contract_text(
        self, doc: ParsedDocument, schema_fields: list[str]
    ) -> ExtractionBatch:
        """Extract structured business fields from contract text with zero hallucination."""
        sample_text = doc.raw_text[:3500] if doc.raw_text else " ".join(s.content for s in doc.sections[:5])

        prompt = f"""You are a strict data extraction engine.
Extract only the requested fields that are explicitly stated in the document text.
RULES:
1. Do NOT guess, assume, or invent missing values.
2. If a field is not present in the text, its value MUST be null.
3. For monetary amounts, return only the exact number without currency symbol.
4. Extract the exact sentence as 'evidence_quote'.

Fields to extract: {schema_fields}

Document text:
{sample_text}
"""
        json_schema = {
            "type": "object",
            "properties": {
                field: {
                    "type": "object",
                    "properties": {
                        "value": {"type": ["string", "number", "null"]},
                        "evidence_quote": {"type": ["string", "null"]},
                        "confidence": {"type": "number"},
                    },
                    "required": ["value", "confidence"],
                }
                for field in schema_fields
            },
        }

        system_prompt = (
            "You are a structured data extractor. Return valid JSON strictly adhering to schema. "
            "Never invent missing dates, rates, or balances. Use null when not explicitly stated."
        )

        resp = await self.llm.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            json_schema=json_schema,
            temperature=0.0,
        )

        extracted_fields: list[ExtractedField] = []
        record_payload: dict[str, Any] = {}
        missing_count = 0

        try:
            parsed_data = json.loads(resp.content)
            for field in schema_fields:
                field_info = parsed_data.get(field, {})
                val = field_info.get("value")
                quote = field_info.get("evidence_quote")
                conf = float(field_info.get("confidence", 0.9))

                is_missing = val is None or val == ""
                if is_missing:
                    missing_count += 1
                evidence = locate_evidence(doc, quote)
                # A value whose quote cannot be found in the document is unverifiable
                unverified = (not is_missing) and not evidence["located"]

                extracted_fields.append(
                    ExtractedField(
                        field_name=field,
                        value=val,
                        raw_text=quote,
                        confidence=conf if not is_missing else 0.0,
                        provenance_pointer={
                            "file_id": doc.file_id,
                            "file_name": doc.file_name,
                            "page_no": evidence["page_no"],
                            "bounding_box": evidence["bounding_box"],
                            "section_title": evidence["section_title"],
                            "evidence_located": evidence["located"],
                        },
                        requires_manual_review=is_missing or unverified,
                    )
                )
                record_payload[field] = val
        except Exception:
            # Fallback when JSON fails
            for field in schema_fields:
                extracted_fields.append(
                    ExtractedField(
                        field_name=field,
                        value=None,
                        confidence=0.0,
                        provenance_pointer={"file_id": doc.file_id, "page_no": None, "evidence_located": False},
                        requires_manual_review=True,
                    )
                )
                record_payload[field] = None
                missing_count += 1

        return ExtractionBatch(
            file_id=doc.file_id,
            schema_name="ContractSchema",
            records=[record_payload],
            fields=extracted_fields,
            total_fields=len(schema_fields),
            missing_fields_count=missing_count,
        )
