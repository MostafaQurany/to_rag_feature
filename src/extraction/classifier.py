"""Document Classification Service: Identifies business document types and schemas."""

import json
from typing import Any
from pydantic import BaseModel, Field

from src.core.llm_provider import BaseLLMProvider, get_llm_provider
from src.parsers.base import ParsedDocument


class ClassificationResult(BaseModel):
    document_type: str  # SPREADSHEET, CONTRACT, POLICY, INVOICE, UNKNOWN
    suggested_schema: str  # CustomerLedger, LoanContract, CompanyPolicy, GeneralData
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str
    requires_human_confirmation: bool = False


class DocumentClassifier:
    def __init__(self, llm_provider: BaseLLMProvider | None = None):
        self.llm = llm_provider or get_llm_provider()

    def _rule_based_classify(self, doc: ParsedDocument) -> ClassificationResult | None:
        """Fast, free deterministic categorization for clear-cut document types."""
        # Check spreadsheet
        if doc.mime_type in ["application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "text/csv"] or doc.file_name.endswith((".xlsx", ".xls", ".csv")):
            return ClassificationResult(
                document_type="SPREADSHEET",
                suggested_schema="CustomerLedger",
                confidence=0.99,
                reasoning="Determined by file structure and spreadsheet MIME format.",
                requires_human_confirmation=False,
            )

        # Keyword heuristics for Arabic & English contracts and policies
        text_sample = (doc.raw_text[:2000] + " ".join(s.title for s in doc.sections[:5])).lower()

        contract_keywords = ["عقد", "اتفاقية", "قرض", "تمويل", "contract", "agreement", "borrower", "loan"]
        policy_keywords = ["سياسة", "شروط", "لائحة", "إجراءات", "policy", "terms", "guideline", "regulations"]

        has_contract_kw = any(k in text_sample for k in contract_keywords)
        has_policy_kw = any(k in text_sample for k in policy_keywords)

        if has_contract_kw and not has_policy_kw:
            return ClassificationResult(
                document_type="CONTRACT",
                suggested_schema="LoanContract",
                confidence=0.92,
                reasoning="Matched contract terminology in header and opening clauses.",
                requires_human_confirmation=False,
            )
        if has_policy_kw and not has_contract_kw:
            return ClassificationResult(
                document_type="POLICY",
                suggested_schema="CompanyPolicy",
                confidence=0.92,
                reasoning="Matched company regulatory and terms terminology.",
                requires_human_confirmation=False,
            )
        return None

    async def classify(self, doc: ParsedDocument) -> ClassificationResult:
        """Classify document using fast heuristics first, falling back to LLM."""
        fast_res = self._rule_based_classify(doc)
        if fast_res:
            return fast_res

        # LLM fallback for ambiguous text
        prompt = f"""Analyze the opening content of this document and classify its type and schema.
Return JSON with keys:
- "document_type": string ('CONTRACT', 'POLICY', 'INVOICE', 'SPREADSHEET', 'UNKNOWN')
- "suggested_schema": string
- "confidence": float between 0.0 and 1.0
- "reasoning": short explanation

Document snippet:
{doc.raw_text[:1500]}
"""
        json_schema = {
            "type": "object",
            "properties": {
                "document_type": {"type": "string"},
                "suggested_schema": {"type": "string"},
                "confidence": {"type": "number"},
                "reasoning": {"type": "string"},
            },
            "required": ["document_type", "suggested_schema", "confidence", "reasoning"],
        }

        try:
            resp = await self.llm.generate(prompt=prompt, json_schema=json_schema, temperature=0.0)
            data = json.loads(resp.content)
            confidence = float(data.get("confidence", 0.7))
            return ClassificationResult(
                document_type=data.get("document_type", "UNKNOWN"),
                suggested_schema=data.get("suggested_schema", "GeneralData"),
                confidence=confidence,
                reasoning=data.get("reasoning", "Classified by LLM."),
                requires_human_confirmation=confidence < 0.85,
            )
        except Exception as e:
            return ClassificationResult(
                document_type="UNKNOWN",
                suggested_schema="GeneralData",
                confidence=0.5,
                reasoning=f"LLM classification fallback failed: {str(e)}",
                requires_human_confirmation=True,
            )
