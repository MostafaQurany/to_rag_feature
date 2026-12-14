import os
import subprocess
import sys
import threading
from io import BytesIO
from pathlib import Path

import pytest
from pydantic import ValidationError
from pypdf import PdfReader, PdfWriter

from src.core.config import Settings, settings
from src.parsers import ExcelStreamParser, get_parser_for_file
from src.parsers.pypdf_parser import PypdfParser
from tests.pdf_factory import make_pdf


def _write_pdf(path: Path, pages: list[list[str]]) -> str:
    path.write_bytes(make_pdf(pages))
    return str(path)


@pytest.mark.asyncio
async def test_two_pages_keep_numbers_and_numbers_in_text(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path / "two.pdf", [["first page 123"], ["second page 456"]])

    document = await PypdfParser().parse(path, "file-1", "two.pdf")

    assert document.total_pages == 2
    assert [(s.title, s.page_number) for s in document.sections] == [
        ("Page 1", 1),
        ("Page 2", 2),
    ]
    assert "123" in document.raw_text and "456" in document.raw_text


@pytest.mark.asyncio
async def test_blank_page_is_skipped_without_changing_page_number(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path / "blank-middle.pdf", [["first"], [], ["third"]])

    document = await PypdfParser().parse(path, "file-1", "blank-middle.pdf")

    assert document.total_pages == 3
    assert [section.page_number for section in document.sections] == [1, 3]


@pytest.mark.asyncio
async def test_all_blank_pages_produce_no_sections(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path / "blank.pdf", [[], []])

    document = await PypdfParser().parse(path, "file-1", "blank.pdf")

    assert document.total_pages == 2
    assert document.sections == []
    assert document.raw_text == ""


@pytest.mark.asyncio
async def test_arabic_fixture_contains_required_policy_words_and_alef_maqsura() -> None:
    path = Path(__file__).parents[1] / "fixtures" / "arabic_policy.pdf"

    document = await PypdfParser().parse(str(path), "policy", "arabic_policy.pdf")

    for word in (
        "سياسة",
        "غرامة",
        "التأخير",
        "تحسب",
        "بعد",
        "خمسة",
        "أيام",
        "تاريخ",
        "الاستحقاق",
        "قيمة",
        "الغرامة",
        "جنيه",
        "عن",
        "كل",
        "قسط",
        "متأخر",
        "150",
        "Late",
        "EGP",
    ):
        assert word in document.raw_text


@pytest.mark.asyncio
async def test_persian_text_without_presentation_forms_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "persian.pdf"
    path.write_bytes(b"placeholder")

    class Page:
        def extract_text(self) -> str:
            return "ی ک گ ه"

    class Reader:
        is_encrypted = False
        pages = [Page()]

    monkeypatch.setattr("src.parsers.pypdf_parser.PdfReader", lambda _path, strict=False: Reader())

    document = await PypdfParser().parse(path, "file-1", "persian.pdf")

    assert document.sections[0].content == "ی ک گ ه"


@pytest.mark.asyncio
async def test_rejects_non_pdf_file_name(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path / "document.txt", [["text"]])

    with pytest.raises(ValueError, match="PDF"):
        await PypdfParser().parse(path, "file-1", "document.txt")


@pytest.mark.asyncio
async def test_encrypted_corrupt_and_empty_files_raise(tmp_path: Path) -> None:
    encrypted_path = tmp_path / "encrypted.pdf"
    reader = PdfReader(BytesIO(make_pdf([["secret"]])))
    writer = PdfWriter()
    writer.append_pages_from_reader(reader)
    writer.encrypt("secret")
    with encrypted_path.open("wb") as stream:
        writer.write(stream)

    corrupt_path = tmp_path / "corrupt.pdf"
    corrupt_path.write_bytes(b"not a PDF")
    empty_path = tmp_path / "empty.pdf"
    empty_path.write_bytes(b"")

    parser = PypdfParser()
    for path in (encrypted_path, corrupt_path, empty_path):
        with pytest.raises(ValueError):
            await parser.parse(path, "file-1", path.name)


@pytest.mark.asyncio
async def test_page_limit_is_checked_before_extract_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "too-many.pdf"
    path.write_bytes(b"placeholder")
    extracted = False

    class Page:
        def extract_text(self) -> str:
            nonlocal extracted
            extracted = True
            raise AssertionError("extract_text must not run")

    class Reader:
        is_encrypted = False
        pages = [Page(), Page(), Page()]

    monkeypatch.setattr("src.parsers.pypdf_parser.PdfReader", lambda _path, strict=False: Reader())
    monkeypatch.setattr(settings, "pdf_max_pages", 2)

    with pytest.raises(ValueError, match="page limit"):
        await PypdfParser().parse(path, "file-1", "too-many.pdf")
    assert extracted is False


@pytest.mark.asyncio
async def test_extraction_runs_in_executor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write_pdf(tmp_path / "threaded.pdf", [["text"]])
    parser = PypdfParser()
    caller_thread = threading.get_ident()
    worker_threads: list[int] = []
    original = parser._extract_sync

    def wrapped(file_path: str, file_id: str, file_name: str):
        worker_threads.append(threading.get_ident())
        return original(file_path, file_id, file_name)

    monkeypatch.setattr(parser, "_extract_sync", wrapped)
    await parser.parse(path, "file-1", "threaded.pdf")

    assert worker_threads and worker_threads[0] != caller_thread


def test_default_pdf_parser_is_docling() -> None:
    assert Settings().pdf_parser == "docling"
    assert Settings().pdf_max_pages == 200


def test_pdf_parser_config_aliases() -> None:
    configured = Settings(PDF_PARSER="pypdf", PDF_MAX_PAGES=7)

    assert configured.pdf_parser == "pypdf"
    assert configured.pdf_max_pages == 7


def test_invalid_pdf_parser_value_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(PDF_PARSER="invalid")


def test_pypdf_factory_keeps_spreadsheets_on_excel_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "pdf_parser", "pypdf")

    assert isinstance(get_parser_for_file("ledger.xlsx"), ExcelStreamParser)


@pytest.mark.asyncio
async def test_pypdf_factory_rejects_docx(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "pdf_parser", "pypdf")
    parser = get_parser_for_file("policy.docx")

    with pytest.raises(ValueError, match="PDF"):
        await parser.parse(str(tmp_path / "policy.docx"), "file-1", "policy.docx")


def test_pypdf_selection_does_not_import_docling() -> None:
    script = """
import sys
from src.core.config import settings
from src.parsers import get_parser_for_file
settings.pdf_parser = "pypdf"
parser = get_parser_for_file("policy.pdf")
assert parser.__class__.__name__ == "PypdfParser"
assert "docling" not in sys.modules
"""
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).parents[2],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
async def test_route_parse_failures_return_422_with_existing_integration_helpers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from httpx import ASGITransport, AsyncClient

    from src.main import app
    from tests.integration.test_knowledge_rag import _register, _upload_pdf

    monkeypatch.setattr(settings, "pdf_parser", "pypdf")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client, "pypdf-failure")
        file_id = await _upload_pdf(client, tenant, "broken.pdf")

        response = await client.post(
            f"/api/v1/knowledge/files/{file_id}/index", headers=tenant["headers"]
        )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_route_blank_pdf_returns_422_no_text_found_with_existing_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from httpx import ASGITransport, AsyncClient

    from src.main import app
    from tests.integration.test_knowledge_rag import _register

    monkeypatch.setattr(settings, "pdf_parser", "pypdf")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant = await _register(client, "pypdf-blank")
        job = (await client.post("/api/v1/projects/jobs", json={"title": "Blank"}, headers=tenant["headers"])).json()
        response = await client.post(
            f"/api/v1/projects/jobs/{job['id']}/upload",
            files={"file": ("blank.pdf", make_pdf([[]]), "application/pdf")},
            headers=tenant["headers"],
        )
        file_id = response.json()["id"]
        response = await client.post(
            f"/api/v1/knowledge/files/{file_id}/index", headers=tenant["headers"]
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "No text found in document."
