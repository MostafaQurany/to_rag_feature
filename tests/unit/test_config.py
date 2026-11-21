from src.core.config import Settings


def test_settings_defaults():
    s = Settings()
    assert s.app_env in ["development", "production", "test"]
    assert s.embedding_dimension == 1024
    assert s.enable_cost_tracking is True
    assert s.max_monthly_tenant_budget_usd == 50.0
