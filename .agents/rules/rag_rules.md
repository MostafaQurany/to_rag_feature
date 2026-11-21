# RAG System Rules & Constraints

## 1. Chunking Rules
- Chunk size: Default 512 tokens with 50 tokens overlap.
- Preservation: Never split mid-sentence or mid-code-block.
- Metadata: Every chunk must contain: `doc_id`, `chunk_id`, `source`, `page_number`, `created_at`.

## 2. Embedding Rules
- Dimension matching: Vectors must strictly match the target vectorstore index dimension.
- Batching: Process embeddings in batches (e.g., 64 chunks per batch) with backoff retries.

## 3. Retrieval Rules
- Hybrid strategy: Combine Dense similarity score (cosine) with Sparse BM25 score using Reciprocal Rank Fusion (RRF).
- Re-ranking: Top 25 retrieved candidates must pass through cross-encoder reranker before selecting top K (typically top 3-5).

## 4. Generation & Grounding Rules
- Temperature: Keep temperature low (0.0 to 0.2) to prevent creativity/hallucination.
- Strict system prompt: "Answer solely based on the provided context. If unknown, state clearly that information is not available."
- Source attribution: Embed citations `[Source: <doc_id>#<chunk_id>]` for every substantive assertion.
