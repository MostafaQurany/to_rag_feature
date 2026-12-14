"""Gemini provider against a fake HTTP transport: request shape, retries, fallbacks, and the key kept safe."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from src.core import gemini_client
from src.core.config import settings
from src.core.gemini_client import GeminiError, gemini_reachable
from src.core.llm_provider import GeminiProvider
from src.knowledge.embeddings import EmbeddingDimensionError, GeminiEmbeddingProvider

KEY = "test-key-should-never-leak"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Callable[[httpx.Request], httpx.Response]], list[httpx.Request]]]:
    monkeypatch.setattr(settings, "gemini_api_key", KEY)
    monkeypatch.setattr(settings, "gemini_max_attempts", 3)
    monkeypatch.setattr(settings, "gemini_embed_batch", 100)
    monkeypatch.setattr(gemini_client, "wait_exponential", lambda **_: (lambda _state: 0))  # no real sleeping

    def install(handler: Callable[[httpx.Request], httpx.Response]) -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(gemini_client, "transport", httpx.MockTransport(record))
        return seen

    yield install


def _reply(text: str, **extra: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7},
            **extra,
        },
    )


@pytest.mark.asyncio
async def test_generate_text_and_json_schema(fake: Any) -> None:
    seen = fake(lambda req: _reply('{"ok": true}'))
    schema = {"type": "object", "properties": {"ok": {"anyOf": [{"type": "boolean"}, {"type": "null"}]}}}
    out = await GeminiProvider(model="gemini-x", fallbacks=[]).generate("question", system_prompt="be exact", json_schema=schema)
    assert out.content == '{"ok": true}' and (out.prompt_tokens, out.completion_tokens) == (11, 7)
    (req,) = seen
    assert req.url.path.endswith("/models/gemini-x:generateContent")
    assert req.headers["x-goog-api-key"] == KEY and KEY not in str(req.url)
    body = json.loads(req.content)
    assert body["systemInstruction"]["parts"][0]["text"] == "be exact"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseJsonSchema"] == schema


@pytest.mark.asyncio
async def test_schema_rejected_falls_back_to_json_mode(fake: Any) -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(req.content)
        if "responseJsonSchema" in body["generationConfig"]:
            return httpx.Response(400, json={"error": {"message": "unsupported schema"}})
        assert "JSON schema" in body["contents"][0]["parts"][0]["text"]
        return _reply('{"a": 1}')

    fake(handler)
    out = await GeminiProvider(model="m").generate("q", json_schema={"type": "object"})
    assert out.content == '{"a": 1}' and calls["n"] == 2


@pytest.mark.asyncio
async def test_rate_limit_is_retried_and_bad_request_is_not(fake: Any) -> None:
    replies = iter([httpx.Response(429, json={"error": {"message": "slow down"}}), _reply("fine")])
    seen = fake(lambda req: next(replies))
    assert (await GeminiProvider(model="m").generate("q")).content == "fine"
    assert len(seen) == 2

    seen = fake(lambda req: httpx.Response(400, json={"error": {"message": "bad model"}}))
    with pytest.raises(GeminiError) as err:
        await GeminiProvider(model="m").generate("q")
    assert len(seen) == 1 and "bad model" in str(err.value) and KEY not in str(err.value)


@pytest.mark.asyncio
async def test_daily_quota_body_is_not_retried_but_per_minute_is(fake: Any) -> None:
    gemini_client.reset_exhausted_models()
    daily_message = (
        "You exceeded your current quota, please check your plan and billing details. For more information "
        "on this error, head to: https://aistudio.google.com/docs/rate-limits. To monitor your current usage, "
        "head to: https://ai.dev/rate-limit. \n* Quota exceeded for metric: "
        "generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, model: "
        "gemini-3.6-flash, description: Generate content requests per day limit exceeded on Free Tier. See "
        "https://aistudio.google.com/docs/rate-limits.\nPlease retry ..."
    )
    replies = iter(
        [
            httpx.Response(
                429,
                json={
                    "error": {
                        "message": daily_message,
                        "details": [{"quotaId": "GenerateRequestsPerDayPerProject"}],
                    }
                },
            )
        ]
    )
    seen = fake(lambda req: next(replies))
    with pytest.raises(gemini_client.GeminiQuotaError):
        await GeminiProvider(model="daily", fallbacks=[]).generate("q")
    assert len(seen) == 1

    replies = iter(
        [
            httpx.Response(
                429,
                json={"error": {"message": "Quota exceeded for requests per minute limit."}},
            ),
            _reply("fine"),
        ]
    )
    seen = fake(lambda req: next(replies))
    assert (await GeminiProvider(model="minute", fallbacks=[]).generate("q")).content == "fine"
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_overloaded_model_falls_back_to_the_next(fake: Any) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "/models/busy:" in req.url.path:
            return httpx.Response(503, json={"error": {"message": "high demand"}})
        return _reply("from backup")

    seen = fake(handler)
    out = await GeminiProvider(model="busy", fallbacks=["backup"]).generate("q")
    assert out.content == "from backup" and out.model == "backup"
    assert [r.url.path.rsplit("/", 1)[1] for r in seen] == ["busy:generateContent"] * 3 + ["backup:generateContent"]

    fake(lambda req: httpx.Response(503, json={"error": {"message": "high demand"}}))
    with pytest.raises(gemini_client.GeminiTransientError):
        await GeminiProvider(model="busy", fallbacks=["also-busy"]).generate("q")


@pytest.mark.asyncio
async def test_blocked_or_empty_reply_is_empty_content(fake: Any) -> None:
    fake(lambda req: httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}))
    assert (await GeminiProvider(model="m").generate("q")).content == ""


@pytest.mark.asyncio
async def test_embeddings_batch_task_types_and_size(fake: Any) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        dim = body["requests"][0]["outputDimensionality"]
        return httpx.Response(200, json={"embeddings": [{"values": [0.1] * dim} for _ in body["requests"]]})

    seen = fake(handler)
    emb = GeminiEmbeddingProvider(model="gemini-embedding-001", dimension=1024)
    vectors = await emb.embed_checked([f"t{i}" for i in range(250)])
    assert len(vectors) == 250 and all(len(v) == 1024 for v in vectors)
    assert len(seen) == 3  # 100 + 100 + 50
    assert {r["taskType"] for r in json.loads(seen[0].content)["requests"]} == {"RETRIEVAL_DOCUMENT"}

    seen.clear()
    q = await emb.embed_query("what is the fee?")
    assert len(q) == 1024 and json.loads(seen[0].content)["requests"][0]["taskType"] == "RETRIEVAL_QUERY"


@pytest.mark.asyncio
async def test_wrong_dimension_is_refused(fake: Any) -> None:
    fake(lambda req: httpx.Response(200, json={"embeddings": [{"values": [0.1] * 768}]}))
    with pytest.raises(EmbeddingDimensionError):
        await GeminiEmbeddingProvider(model="m", dimension=1024).embed_checked(["x"])


@pytest.mark.asyncio
async def test_reachability(fake: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(lambda req: httpx.Response(200, json={"name": "models/m"}))
    assert await gemini_reachable("m") is True
    fake(lambda req: httpx.Response(403, json={"error": {"message": "key invalid"}}))
    assert await gemini_reachable("m") is False
    monkeypatch.setattr(settings, "gemini_api_key", None)
    assert await gemini_reachable("m") is None


def test_production_refuses_gemini_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", None)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        settings.validate_for_runtime()
