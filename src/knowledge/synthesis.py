"""Grounded Answer Synthesis with Strict Provenance Citations."""

from pydantic import BaseModel, Field

from src.core.llm_provider import BaseLLMProvider, get_llm_provider
from src.knowledge.hybrid_retriever import RetrievedChunk


class CitedAnswer(BaseModel):
    query: str
    answer: str
    citations: list[dict[str, str | int]] = Field(default_factory=list)
    is_grounded: bool = True


class AnswerSynthesizer:
    def __init__(self, llm_provider: BaseLLMProvider | None = None):
        self.llm = llm_provider or get_llm_provider()

    async def answer_question(
        self, query: str, context_chunks: list[RetrievedChunk]
    ) -> CitedAnswer:
        """Synthesize answers grounded strictly in retrieved chunks with citations."""
        if not context_chunks:
            return CitedAnswer(
                query=query,
                answer="No relevant documents or policy clauses were found to answer this question.",
                citations=[],
                is_grounded=False,
            )

        # Build context block with provenance tags
        formatted_context = ""
        citations: list[dict[str, str | int]] = []
        for idx, c in enumerate(context_chunks, start=1):
            file_name = c.provenance.get("file_name", "Unknown File")
            page_no = c.provenance.get("page_no")
            page_label = f"Page {page_no}" if page_no is not None else "page not available"
            formatted_context += f"--- Source [{idx}]: {file_name} ({page_label}) ---\n{c.content}\n\n"
            citation: dict[str, str | int] = {"file_name": file_name}
            if page_no is not None:
                citation["page_no"] = page_no
            citations.append(citation)

        prompt = f"""You are an enterprise knowledge assistant. Answer the user query based SOLELY on the excerpts below.
RULES:
1. Every factual assertion MUST include an inline citation to its source, e.g. [Document Name: Page X].
2. If the context does not explicitly contain the answer, state clearly: "The provided documents do not contain sufficient information to answer this question."
3. Never guess, assume, or invent facts not stated in the sources.

Context Excerpts:
{formatted_context}

User Query:
{query}
"""
        system_prompt = (
            "You are a factual knowledge synthesizer. Answer strictly using provided documents. "
            "Never invent policy rules, interest rates, or conditions. Include explicit citations."
        )

        resp = await self.llm.generate(prompt=prompt, system_prompt=system_prompt, temperature=0.0)

        return CitedAnswer(
            query=query,
            answer=resp.content,
            citations=citations,
            is_grounded="do not contain sufficient information" not in resp.content.lower(),
        )


synthesizer = AnswerSynthesizer()
