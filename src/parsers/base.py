"""Abstract base interfaces and standard Document AST models for document parsers."""

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field


class ParsedCell(BaseModel):
    row_idx: int
    col_idx: int
    col_name: str
    value: Any
    data_type: str


class ParsedTable(BaseModel):
    sheet_name: str | None = None
    page_number: int | None = None
    headers: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    total_rows: int = 0
    total_cols: int = 0
    region: dict[str, Any] | None = None  # spreadsheets: where the table sits and why (sheet_profiler)
    column_samples: dict[str, list[str]] = Field(default_factory=dict)  # values sampled over the whole table


class ParsedSection(BaseModel):
    title: str
    level: int = 1
    page_number: int | None = None  # None = the source format carries no page info (e.g. DOCX)
    content: str
    bounding_box: dict[str, float] | None = None


class ParsedDocument(BaseModel):
    file_id: str
    file_name: str
    mime_type: str
    total_pages: int = 1
    detected_language: str = "ar/en"
    sections: list[ParsedSection] = Field(default_factory=list)
    tables: list[ParsedTable] = Field(default_factory=list)
    raw_text: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class BaseDocumentParser(ABC):
    @abstractmethod
    async def parse(self, file_path: str, file_id: str, file_name: str) -> ParsedDocument:
        """Parse raw file into standardized Document AST representation."""
        pass
