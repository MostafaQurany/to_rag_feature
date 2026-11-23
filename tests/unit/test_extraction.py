"""Unit tests for Phase 3: Classification and Extraction Engine."""

import json

import pytest

from src.core.llm_provider import MockLLMProvider
from src.extraction.classifier import DocumentClassifier
from src.extraction.extractor import StructuredExtractionEngine
from src.parsers.base import ParsedDocument, ParsedSection, ParsedTable


@pytest.fixture
def mock_spreadsheet_doc():
    return ParsedDocument(
        file_id="doc_xlsx_01",
        file_name="customers.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        tables=[ParsedTable(sheet_name="Sheet1", headers=["Name", "Amount"], rows=[])],
    )


@pytest.fixture
def mock_arabic_contract_doc():
    arabic_contract_text = """
    عقد تمويل وتسهيل ائتماني رقم: LN-2026-0045
    اسم المقترض: أحمد محمد إبراهيم
    قيمة التمويل: 100,000 جنيه مصري
    مدة السداد: 24 شهراً
    تاريخ بداية العقد: 10 يناير 2026
    """
    return ParsedDocument(
        file_id="doc_pdf_01",
        file_name="loan_contract.pdf",
        mime_type="application/pdf",
        raw_text=arabic_contract_text,
        sections=[ParsedSection(title="عقد تمويل", level=1, content=arabic_contract_text)],
    )


@pytest.mark.asyncio
async def test_classifier_spreadsheet(mock_spreadsheet_doc):
    classifier = DocumentClassifier()
    result = await classifier.classify(mock_spreadsheet_doc)
    assert result.document_type == "SPREADSHEET"
    assert result.confidence >= 0.95
    assert result.requires_human_confirmation is False


@pytest.mark.asyncio
async def test_classifier_contract_heuristics(mock_arabic_contract_doc):
    classifier = DocumentClassifier()
    result = await classifier.classify(mock_arabic_contract_doc)
    assert result.document_type == "CONTRACT"
    assert result.suggested_schema == "LoanContract"
    assert result.confidence >= 0.90


@pytest.mark.asyncio
async def test_structured_extraction_zero_hallucination(mock_arabic_contract_doc):
    # Simulate LLM extracting explicit fields and returning null for missing interest_rate
    canned_llm_json = json.dumps({
        "customer_name": {"value": "أحمد محمد إبراهيم", "evidence_quote": "اسم المقترض: أحمد محمد إبراهيم", "confidence": 0.98},
        "contract_number": {"value": "LN-2026-0045", "evidence_quote": "عقد تمويل وتسهيل ائتماني رقم: LN-2026-0045", "confidence": 0.99},
        "finance_amount": {"value": 100000, "evidence_quote": "قيمة التمويل: 100,000 جنيه مصري", "confidence": 0.95},
        "interest_rate": {"value": None, "evidence_quote": None, "confidence": 0.0},
    })
    mock_llm = MockLLMProvider(canned_response=canned_llm_json)
    extractor = StructuredExtractionEngine(llm_provider=mock_llm)

    target_fields = ["customer_name", "contract_number", "finance_amount", "interest_rate"]
    batch = await extractor.extract_from_contract_text(mock_arabic_contract_doc, target_fields)

    assert batch.total_fields == 4
    assert batch.missing_fields_count == 1  # interest_rate missing

    record = batch.records[0]
    assert record["customer_name"] == "أحمد محمد إبراهيم"
    assert record["finance_amount"] == 100000
    assert record["interest_rate"] is None  # Strict zero-hallucination

    # Verify field review flag on missing field
    interest_field = next(f for f in batch.fields if f.field_name == "interest_rate")
    assert interest_field.requires_manual_review is True
    assert interest_field.confidence == 0.0


def test_locate_evidence_uses_real_page_not_page_one():
    from src.extraction.extractor import locate_evidence
    from src.parsers.base import ParsedDocument, ParsedSection

    doc = ParsedDocument(
        file_id="f",
        file_name="c.pdf",
        mime_type="application/pdf",
        sections=[
            ParsedSection(title="Intro", page_number=1, content="General text."),
            ParsedSection(
                title="Fees",
                page_number=7,
                content="The   early settlement fee is 2%.",
                bounding_box={"l": 1.0, "t": 2.0, "r": 3.0, "b": 4.0},
            ),
        ],
    )
    hit = locate_evidence(doc, "early settlement fee is 2%")
    assert hit["located"] and hit["page_no"] == 7 and hit["bounding_box"]["r"] == 3.0
    miss = locate_evidence(doc, "a quote the model made up")
    assert miss["located"] is False and miss["page_no"] is None
    assert locate_evidence(doc, None)["located"] is False


def test_docling_provenance_reads_prov_list():
    from types import SimpleNamespace

    from src.parsers.docling_parser import _provenance

    item = SimpleNamespace(
        prov=[SimpleNamespace(page_no=5, bbox=SimpleNamespace(l=1, t=2, r=3, b=4))]
    )
    assert _provenance(item) == (5, {"l": 1.0, "t": 2.0, "r": 3.0, "b": 4.0})
    assert _provenance(SimpleNamespace(prov=[])) == (None, None)
    assert _provenance(SimpleNamespace()) == (None, None)


def test_build_sections_never_mixes_pages():
    from src.parsers.docling_parser import build_sections

    box = {"l": 1.0, "t": 2.0, "r": 3.0, "b": 4.0}
    sections = build_sections(
        [
            ("title", "Policy", 1, box),
            ("text", "intro text", 1, box),
            ("section_header", "Early Settlement", 2, box),
            ("text", "fee is 2 percent", 2, box),
            ("text", "interest is 14.5 percent", 3, box),  # no heading on page 3
            ("text", "limit is 500000", 3, box),
            ("text", "", 3, box),
        ]
    )
    assert [(s.title, s.page_number) for s in sections] == [
        ("Policy", 1),
        ("Early Settlement", 2),
        ("Early Settlement", 3),
    ]
    assert "14.5" not in sections[1].content
    assert "14.5" in sections[2].content and "500000" in sections[2].content


def test_citations_are_limited_to_sources_the_answer_uses():
    from src.knowledge.synthesis import select_cited

    cites = [
        {"file_name": "a.pdf", "page_no": 3},
        {"file_name": "a.pdf", "page_no": 1},
        {"file_name": "a.pdf", "page_no": 2},
    ]
    assert select_cited("rate is 14.5 [Source 1: Page 3]", cites) == [cites[0]]
    assert select_cited("see [a.pdf: Page 2]", cites) == [cites[2]]
    assert select_cited("no citation given", cites) == [cites[0]]  # best-ranked only
    assert select_cited("x", []) == []


def test_caveat_inside_a_sourced_answer_is_not_a_refusal():
    from src.knowledge.synthesis import is_refusal

    refusal = "The provided documents do not contain sufficient information to answer this question."
    caveat = (
        "The loan amount is 240,000.00 [Source [1]: a.pdf (Page 1)]. The provided documents do not "
        "contain sufficient information to confirm other contracts with the same ID."
    )
    assert is_refusal(refusal)
    assert is_refusal("Sorry. " + refusal)
    assert not is_refusal(caveat)
    assert not is_refusal("Rate is 14.5 [Source 1: Page 3]")


def test_small_tables_stay_in_one_chunk_with_their_context():
    from src.knowledge.chunker import chunker
    from src.parsers.base import ParsedDocument, ParsedTable

    small = ParsedTable(
        page_number=1,
        headers=["0", "1"],
        rows=[{"0": "Customer Name", "1": "Layla"}, {"0": "Principal", "1": "120,000.00 EGP"}],
    )
    wide = ParsedTable(
        page_number=2,
        headers=["id", "v"],
        rows=[{"id": str(i), "v": f"value {i}"} for i in range(40)],
    )
    doc = ParsedDocument(file_id="f", file_name="c.pdf", mime_type="application/pdf", tables=[small, wide])
    chunks = chunker.chunk_document(doc)
    first = chunks[0]
    assert "Layla" in first.content and "120,000.00" in first.content  # value keeps its context
    assert first.provenance["source_type"] == "table" and first.page_number == 1
    assert len(chunks) == 1 + 40 and chunks[1].provenance["source_type"] == "table_row"


def test_bilingual_headers_map_and_ambiguity_is_limited_to_the_schema():
    from src.schemas.mapping_engine import mapping_engine

    fields = ["customer_id", "full_name", "phone", "status"]
    by = {
        c.source_column: c
        for c in mapping_engine.match_columns_heuristic(
            ["Customer ID", "Full Name / الاسم", "Phone", "Status", "Balance"], fields
        )
    }
    assert by["Full Name / الاسم"].target_field == "full_name"
    assert by["Status"].target_field == "status" and not by["Status"].is_ambiguous  # field exists here
    # 'Balance' could be several things, but none of them exist in this schema -> no false options
    assert by["Balance"].target_field is None and not by["Balance"].is_ambiguous

    loan = mapping_engine.match_columns_heuristic(
        ["Balance"], ["outstanding_balance", "account_balance", "customer_id"]
    )[0]
    assert loan.is_ambiguous and loan.ambiguity_options == ["outstanding_balance", "account_balance"]


def test_field_inference_from_sample_values():
    from src.schemas.inference import infer_type, slug_field_name

    assert infer_type(["10", "25", "-3"]) == ("INTEGER", None, None)
    assert infer_type(["10.50", "3"]) == ("NUMERIC", 18, 4)
    assert infer_type(["2026-01-05", "2026-02-01"]) == ("DATE", None, None)
    assert infer_type(["yes", "no"]) == ("BOOLEAN", None, None)
    assert infer_type(["0123456789", "0100000001"])[0] == "STRING"  # leading zeros: a code, not a number
    assert infer_type(["10", "abc"])[0] == "STRING"
    assert infer_type([])[0] == "STRING"

    taken = {"amount"}
    assert slug_field_name("Principal (EGP)", taken, 1) == "principal_egp"
    assert slug_field_name("Amount", taken, 2) == "amount_2"
    assert slug_field_name("الاسم", taken, 3) == "column_3"
    assert slug_field_name("1st Payment", set(), 1) == "f_1st_payment"


def test_ai_fills_only_unmatched_columns_with_real_unused_fields():
    import asyncio
    import json

    from src.core.llm_provider import MockLLMProvider
    from src.schemas.mapping_engine import SchemaMappingEngine

    llm = MockLLMProvider(
        json.dumps(
            {
                "mappings": [
                    {"source_column": "Loan Ref", "target_field": "contract_number"},
                    {"source_column": "Principal EGP", "target_field": "contract_number"},  # already used
                    {"source_column": "Tenor Months", "target_field": "made_up_field"},  # not a field
                    {"source_column": "Notes", "target_field": "none"},
                ]
            }
        )
    )
    fields = ["contract_number", "phone", "finance_amount"]
    payload = asyncio.run(
        SchemaMappingEngine(llm).suggest_mappings(
            "sid", "Loans", ["Phone", "Loan Ref", "Principal EGP", "Tenor Months", "Notes"], fields
        )
    )
    by = {m.source_column: m for m in payload.mappings}
    assert by["Phone"].target_field == "phone" and by["Phone"].confidence == 1.0  # dictionary wins
    assert by["Loan Ref"].target_field == "contract_number" and by["Loan Ref"].confidence == 0.7
    assert by["Principal EGP"].target_field is None  # duplicate target rejected
    assert by["Tenor Months"].target_field is None  # invented field rejected
    assert by["Notes"].target_field is None


def test_rule_suggestions_from_field_names_never_override_existing_rules():
    from src.schemas.rules import FieldRuleState, suggest_rules

    others = {"customer_id": ("Customer", "customer_id")}
    months = suggest_rules(FieldRuleState("duration_months", "INTEGER"), others)
    assert months and months.changes == {"min_value": "0"}
    money = suggest_rules(FieldRuleState("finance_amount", "NUMERIC"), others)
    assert money and money.changes == {"min_value": "0", "precision": 18, "scale": 2}
    ref = suggest_rules(FieldRuleState("customer_id", "STRING"), others)
    assert ref and ref.changes == {"references_schema": "Customer", "references_field": "customer_id"}
    # already has its own rules -> nothing proposed; text fields get no numeric rules; keys are not references
    assert suggest_rules(FieldRuleState("finance_amount", "NUMERIC", min_value="-5", precision=12, scale=3), {}) is None
    assert suggest_rules(FieldRuleState("amount_note", "STRING"), {}) is None
    assert suggest_rules(FieldRuleState("customer_id", "STRING", is_key=True), others) is None


def test_ai_pick_is_rejected_when_the_values_cannot_live_in_the_field():
    import asyncio
    import json

    from src.core.llm_provider import MockLLMProvider
    from src.schemas.mapping_engine import SchemaMappingEngine

    picks = {
        "mappings": [
            {"source_column": "City", "target_field": "national_id"},
            {"source_column": "Size", "target_field": "finance_amount"},
        ]
    }
    payload = asyncio.run(
        SchemaMappingEngine(MockLLMProvider(json.dumps(picks))).suggest_mappings(
            "sid",
            "S",
            ["City", "Size"],
            ["national_id", "finance_amount"],
            field_info={"national_id": "STRING", "finance_amount": "NUMERIC"},
            samples={"City": ["Cairo", "Sohag"], "Size": ["large", "small"]},
        )
    )
    assert all(m.target_field is None for m in payload.mappings)  # words in an ID field / a number field
