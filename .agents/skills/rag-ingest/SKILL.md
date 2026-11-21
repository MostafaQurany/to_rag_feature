---
name: rag-ingest
description: Parse raw documents, extract clean text and metadata, and produce overlapping semantic chunks.
---

# RAG Ingestion Skill

## Responsibilities
1. Load multiple file formats (.pdf, .md, .txt, .docx).
2. Clean boilerplate, normalize whitespace, handle encoding.
3. Split text into semantic chunks with sliding window overlap.
4. Attach unique hashes, source pointers, and chunk offsets.

## Expected Output
JSON payload of chunks:
```json
[
  {
    "id": "chunk_001",
    "doc_id": "manual_v1",
    "content": "Cleaned chunk text...",
    "metadata": {
      "source": "manual.pdf",
      "page": 1,
      "tokens": 480
    }
  }
]
```
