"""Lightweight text-only PDF parser backed by pypdf."""

import asyncio
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from src.core.config import settings
from src.parsers.arabic_text import normalize_pdf_text
from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedSection
from src.parsers.ocr_client import ocr_pdf_pages


@dataclass
class _PageExtraction:
    total_pages: int
    contents: list[str]
    textless_pages: list[int]
    ocr_pdf: bytes | None


class PypdfParser(BaseDocumentParser):
    async def parse(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Extract page text in a worker thread so the event loop stays responsive."""
        loop = asyncio.get_running_loop()
        extraction = await loop.run_in_executor(None, self._extract_sync, file_path, file_id, file_name)

        contents = extraction.contents
        if extraction.ocr_pdf is not None:
            ocr_contents = await ocr_pdf_pages(extraction.ocr_pdf)
            for sent_page, original_page in enumerate(extraction.textless_pages, start=1):
                ocr_text = normalize_pdf_text(ocr_contents.get(sent_page, "")).strip()
                if _non_space_chars(ocr_text) > _non_space_chars(contents[original_page - 1]):
                    contents[original_page - 1] = ocr_text

        sections = [
            ParsedSection(title=f"Page {page_number}", page_number=page_number, content=content)
            for page_number, content in enumerate(contents, start=1)
            if content
        ]
        return ParsedDocument(
            file_id=file_id,
            file_name=file_name,
            mime_type="application/pdf",
            total_pages=extraction.total_pages,
            sections=sections,
            raw_text="\n".join(section.content for section in sections),
            metadata={"num_sections": len(sections)},
        )

    def _extract_sync(self, file_path: str, file_id: str, file_name: str) -> _PageExtraction:
        if Path(file_name).suffix.lower() != ".pdf":
            raise ValueError("PypdfParser accepts PDF files only")

        path = Path(file_path)
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError("Empty PDF file")

        try:
            reader = PdfReader(str(path), strict=False)
            if reader.is_encrypted:
                raise ValueError("Encrypted PDF files are not supported")
            total_pages = len(reader.pages)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("Could not read PDF file") from exc

        if total_pages == 0:
            raise ValueError("Empty PDF file")
        if total_pages > settings.pdf_max_pages:
            raise ValueError(
                f"PDF page limit exceeded: {total_pages} pages > {settings.pdf_max_pages}"
            )

        contents: list[str] = []
        textless_pages: list[int] = []
        for page_number, page in enumerate(reader.pages, start=1):
            try:
                content = normalize_pdf_text(page.extract_text() or "").strip()
            except Exception as exc:
                raise ValueError("Could not extract text from PDF file") from exc
            contents.append(content)

            if _non_space_chars(content) < settings.ocr_min_chars:
                textless_pages.append(page_number)

        if not settings.ocr_service_url:
            return _PageExtraction(total_pages, contents, [], None)
        if not textless_pages:
            return _PageExtraction(total_pages, contents, [], None)
        if len(textless_pages) > settings.ocr_max_pages:
            raise ValueError(
                f"OCR page limit exceeded: {len(textless_pages)} pages > {settings.ocr_max_pages}"
            )

        writer = PdfWriter()
        for page_number in textless_pages:
            writer.add_page(reader.pages[page_number - 1])
        output = BytesIO()
        writer.write(output)
        return _PageExtraction(total_pages, contents, textless_pages, output.getvalue())


def _non_space_chars(text: str) -> int:
    return sum(not char.isspace() for char in text)
