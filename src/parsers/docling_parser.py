"""Docling 2.x Document Layout and Table Extraction Engine."""

import asyncio
from collections.abc import Iterable
from typing import Any

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption

from src.core.config import settings
from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedSection, ParsedTable


def _provenance(item: Any) -> tuple[int | None, dict[str, float] | None]:
    """Real page number and bounding box from Docling's ``prov`` list (None if absent)."""
    prov = getattr(item, "prov", None) or []
    if not prov:
        return None, None
    first = prov[0]
    page = getattr(first, "page_no", None)
    bbox = getattr(first, "bbox", None)
    box: dict[str, float] | None = None
    if bbox is not None:
        try:
            box = {"l": float(bbox.l), "t": float(bbox.t), "r": float(bbox.r), "b": float(bbox.b)}
        except (AttributeError, TypeError, ValueError):
            box = None
    return (int(page) if page is not None else None), box


def _ocr_options() -> Any:
    """OCR engine for scanned pages. EasyOCR reads Arabic; RapidOCR (Docling's default) does not."""
    languages = [x.strip() for x in settings.ocr_languages.split(",") if x.strip()]
    if settings.ocr_engine == "easyocr":
        try:
            import easyocr  # noqa: F401
            from docling.datamodel.pipeline_options import EasyOcrOptions

            return EasyOcrOptions(lang=languages)
        except ImportError:
            pass  # EasyOCR not installed: fall back to the default engine
    from docling.datamodel.pipeline_options import RapidOcrOptions

    return RapidOcrOptions()


def _plain(value: Any) -> Any:
    """Native, JSON-safe cell value (no numpy scalars, NaN becomes None)."""
    if value is None or (isinstance(value, float) and value != value):
        return None
    item = getattr(value, "item", None)
    return item() if callable(item) else value


HEADING_LABELS = {"title", "heading", "section_header"}


def build_sections(
    items: Iterable[tuple[str, str, int | None, dict[str, float] | None]],
) -> list[ParsedSection]:
    """Group (label, text, page, bbox) items into sections without mixing pages.

    A heading starts a section. Body text joins the current section only while it stays on the
    same page; when the page changes a continuation section (same title) is started so every
    chunk keeps the page its text really came from.
    """
    sections: list[ParsedSection] = []
    for label, text, page_no, bbox in items:
        if not text:
            continue
        if label in HEADING_LABELS:
            sections.append(
                ParsedSection(
                    title=text,
                    level=1 if label == "title" else 2,
                    page_number=page_no,
                    content="",
                    bounding_box=bbox,
                )
            )
            continue
        current = sections[-1] if sections else None
        if current is None:
            sections.append(
                ParsedSection(
                    title="Introduction", level=1, page_number=page_no, content=text, bounding_box=bbox
                )
            )
        elif page_no is not None and current.page_number is not None and page_no != current.page_number:
            sections.append(
                ParsedSection(
                    title=current.title,
                    level=current.level,
                    page_number=page_no,
                    content=text,
                    bounding_box=bbox,
                )
            )
        else:
            current.content += "\n" + text
    return sections


class DoclingParser(BaseDocumentParser):
    def __init__(self) -> None:
        # Lazy initialization of converter
        self._converter: DocumentConverter | None = None

    def _get_converter(self) -> DocumentConverter:
        if self._converter is None:
            pdf_options = PdfPipelineOptions()
            pdf_options.do_ocr = True
            pdf_options.images_scale = settings.docling_images_scale  # sharper pages -> better OCR
            pdf_options.ocr_options = _ocr_options()
            self._converter = DocumentConverter(
                allowed_formats=[
                    InputFormat.PDF,
                    InputFormat.DOCX,
                    InputFormat.XLSX,
                    InputFormat.MD,
                    InputFormat.HTML,
                ],
                format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pdf_options)},
            )
        return self._converter

    async def parse(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Execute layout analysis, OCR, and table extraction via Docling in a worker thread."""
        loop = asyncio.get_running_loop()
        converter = self._get_converter()

        # Run CPU/GPU bound conversion in thread pool to prevent blocking event loop
        conv_res = await loop.run_in_executor(None, converter.convert, file_path)
        doc = conv_res.document

        tables: list[ParsedTable] = []

        # 1. Extract markdown text representation
        raw_markdown = doc.export_to_markdown()

        # 2. Extract structured tables
        for idx, table in enumerate(doc.tables):
            df = table.export_to_dataframe()
            headers = [str(c) for c in df.columns]
            rows: list[dict[str, Any]] = [
                {str(k): _plain(v) for k, v in record.items()}
                for record in df.to_dict(orient="records")
            ]

            tables.append(
                ParsedTable(
                    sheet_name=f"Table_{idx + 1}",
                    page_number=_provenance(table)[0],
                    headers=headers,
                    rows=rows,
                    total_rows=len(rows),
                    total_cols=len(headers),
                )
            )

        # 3. Extract text sections with hierarchy (page-accurate)
        sections = build_sections(
            (
                str(getattr(item, "label", "paragraph")),
                str(getattr(item, "text", "")).strip(),
                *_provenance(item),
            )
            for item, _level in doc.iterate_items()
        )

        ext = file_name.split(".")[-1].lower()
        mime_type = "application/pdf" if ext == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

        return ParsedDocument(
            file_id=file_id,
            file_name=file_name,
            mime_type=mime_type,
            total_pages=len(doc.pages) if hasattr(doc, "pages") and doc.pages else 1,
            sections=sections,
            tables=tables,
            raw_text=raw_markdown,
            metadata={"num_tables": len(tables), "num_sections": len(sections)},
        )
