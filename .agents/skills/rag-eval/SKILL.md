---
name: rag-eval
description: Measure and validate RAG performance using Ragas / TruLens metrics.
---

# RAG Evaluation Skill

## Core Metrics
1. **Faithfulness**: Is the answer fully derived from context without hallucination?
2. **Answer Relevancy**: Does the response directly address the question?
3. **Context Precision**: Are the relevant chunks positioned at top ranks?
4. **Context Recall**: Did retrieval include all necessary facts to answer?

## Validation Target
- Faithfulness >= 0.90
- Answer Relevancy >= 0.85
- Context Precision >= 0.85
