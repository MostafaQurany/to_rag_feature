---
name: rag-retrieval
description: Execute hybrid dense-sparse search, reciprocal rank fusion, and cross-encoder re-ranking.
---

# RAG Retrieval Skill

## Responsibilities
1. Receive user queries and execute query normalization / expansion.
2. Query vector store with dense vector embeddings.
3. Query BM25 index with tokenized sparse query.
4. Merge dense & sparse lists with Reciprocal Rank Fusion (RRF).
5. Apply cross-encoder reranker to extract top-K highest relevance chunks.

## Performance Requirements
- Vector query latency < 100ms.
- Reranking latency < 250ms for top 25 candidates.
- Return structured context bundle with relevance scores.
