"""Structure-Aware Semantic Chunker for Documents."""

import re
from typing import Any
from pydantic import BaseModel, Field

from src.parsers.base import ParsedDocument


class TextChunk(BaseModel):
    chunk_index: int
    content: str
    token_count: int
    section_title: str
    page_number: int | None
    provenance: dict[str, Any]  # {file_id, file_name, page_no, section_title}


class SemanticChunker:
    def __init__(self, target_chunk_size: int = 512, overlap_tokens: int = 50):
        self.chunk_size = target_chunk_size
        self.overlap = overlap_tokens

    def _estimate_tokens(self, text: str) -> int:
        # Fast approximation: ~4 characters per token for English, ~2-3 for Arabic
        return max(1, len(text.split()))

    def chunk_document(self, doc: ParsedDocument) -> list[TextChunk]:
        """Divide parsed sections into overlapping semantic chunks with full provenance."""
        chunks: list[TextChunk] = []
        chunk_idx = 1

        for sec in doc.sections:
            content = sec.content.strip()
            if not content:
                continue

            words = content.split()
            # If section fits in one chunk
            if len(words) <= self.chunk_size:
                chunks.append(
                    TextChunk(
                        chunk_index=chunk_idx,
                        content=content,
                        token_count=len(words),
                        section_title=sec.title,
                        page_number=sec.page_number,
                        provenance={
                            "file_id": doc.file_id,
                            "file_name": doc.file_name,
                            "page_no": sec.page_number,
                            "section_title": sec.title,
                        },
                    )
                )
                chunk_idx += 1
            else:
                # Sliding window chunking
                step = self.chunk_size - self.overlap
                for i in range(0, len(words), step):
                    window = words[i : i + self.chunk_size]
                    chunk_text = " ".join(window)
                    chunks.append(
                        TextChunk(
                            chunk_index=chunk_idx,
                            content=chunk_text,
                            token_count=len(window),
                            section_title=sec.title,
                            page_number=sec.page_number,
                            provenance={
                                "file_id": doc.file_id,
                                "file_name": doc.file_name,
                                "page_no": sec.page_number,
                                "section_title": sec.title,
                            },
                        )
                    )
                    chunk_idx += 1

        return chunks


chunker = SemanticChunker()
