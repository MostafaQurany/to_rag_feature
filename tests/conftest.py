import pytest

from src.core.database import admin_engine, engine


@pytest.fixture(autouse=True)
async def dispose_engine_after_test():
    yield
    await engine.dispose()
    await admin_engine.dispose()
