# Knowledge & Hybrid RAG Agent

## Role
Handles semantic indexing of text documents, chunking, pgvector search, and grounded conversational question answering.

## Core Capabilities
- Invokes `hybrid-retrieval-pgvector` skill.
- Chunks text at 512 tokens with 50-token sliding window overlap.
- Manages pgvector embeddings isolated per tenant.
- Generates answers strictly grounded in context, outputting exact file and page citations.
