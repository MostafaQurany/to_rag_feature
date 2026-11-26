import os

# Tests never call a real model: a developer's .env (Gemini key, Ollama) must not turn the suite into paid,
# slow, flaky network calls. Environment variables win over the .env file, so these apply before settings load.
os.environ["LLM_PROVIDER"] = "mock"
os.environ["EMBEDDING_PROVIDER"] = "mock"
os.environ["EMBEDDING_MODEL"] = "mock-embedding-1024"
os.environ["GEMINI_API_KEY"] = ""

import pytest  # noqa: E402

from src.core.database import admin_engine, engine  # noqa: E402


@pytest.fixture(autouse=True)
async def dispose_engine_after_test():
    yield
    await engine.dispose()
    await admin_engine.dispose()
