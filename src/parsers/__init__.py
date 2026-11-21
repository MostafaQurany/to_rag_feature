"""Parser factory and module exports."""

from src.parsers.base import BaseDocumentParser, ParsedDocument, ParsedSection, ParsedTable
from src.parsers.docling_parser import DoclingParser
from src.parsers.excel_streamer import ExcelStreamParser


def get_parser_for_file(file_name: str) -> BaseDocumentParser:
    """Select the optimized parser based on file extension."""
    ext = file_name.split(".")[-1].lower() if "." in file_name else ""
    if ext in ["xlsx", "xls", "csv"]:
        return ExcelStreamParser()
    return DoclingParser()


__all__ = [
    "BaseDocumentParser",
    "ParsedDocument",
    "ParsedTable",
    "ParsedSection",
    "DoclingParser",
    "ExcelStreamParser",
    "get_parser_for_file",
]
