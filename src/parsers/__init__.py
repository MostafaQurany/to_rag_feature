"""Parser factory and module exports.

Docling (and the torch stack behind it) is imported lazily so processes that only handle
spreadsheets, like import workers, do not pay several hundred MB of memory for it.
"""

from typing import TYPE_CHECKING, Any

from src.core.config import settings
from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedSection, ParsedTable
from src.parsers.excel_streamer import ExcelStreamParser

if TYPE_CHECKING:
    from src.parsers.docling_parser import DoclingParser
    from src.parsers.pypdf_parser import PypdfParser


def get_parser_for_file(file_name: str) -> BaseDocumentParser:
    """Select the optimized parser based on file extension."""
    ext = file_name.split(".")[-1].lower() if "." in file_name else ""
    if ext in ["xlsx", "xls", "csv"]:
        return ExcelStreamParser()
    if settings.pdf_parser == "pypdf":
        from src.parsers.pypdf_parser import PypdfParser

        return PypdfParser()
    from src.parsers.docling_parser import DoclingParser

    return DoclingParser()


def __getattr__(name: str) -> Any:
    if name == "DoclingParser":
        from src.parsers.docling_parser import DoclingParser

        return DoclingParser
    if name == "PypdfParser":
        from src.parsers.pypdf_parser import PypdfParser

        return PypdfParser
    raise AttributeError(name)


__all__ = [
    "BaseDocumentParser",
    "ParsedDocument",
    "ParsedTable",
    "ParsedSection",
    "DoclingParser",
    "PypdfParser",
    "ExcelStreamParser",
    "get_parser_for_file",
]
