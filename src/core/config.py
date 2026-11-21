"""Application configuration using Pydantic Settings."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Data Intelligence Platform"
    app_env: str = Field(default="development", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # Database
    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgrespassword@127.0.0.1:5434/rag_platform_db",
        alias="DATABASE_URL"
    )

    # Storage
    storage_backend: str = Field(default="local", alias="STORAGE_BACKEND")
    storage_local_dir: str = Field(default="data/raw", alias="STORAGE_LOCAL_DIR")
    minio_endpoint: str = Field(default="127.0.0.1:9002", alias="MINIO_ENDPOINT")
    minio_access_key: str = Field(default="minioadmin", alias="MINIO_ACCESS_KEY")
    minio_secret_key: str = Field(default="minioadminpassword", alias="MINIO_SECRET_KEY")
    minio_bucket_name: str = Field(default="company-files", alias="MINIO_BUCKET_NAME")

    # Redis & Tasks
    redis_url: str = Field(default="redis://127.0.0.1:6380/0", alias="REDIS_URL")
    task_executor: str = Field(default="fastapi_background", alias="TASK_EXECUTOR")

    # AI Models
    llm_provider: str = Field(default="ollama", alias="LLM_PROVIDER")
    llm_model: str = Field(default="qwen2.5:3b", alias="LLM_MODEL")
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", alias="OLLAMA_BASE_URL")
    openai_api_key: str | None = Field(default=None, alias="OPENAI_API_KEY")

    embedding_provider: str = Field(default="mock", alias="EMBEDDING_PROVIDER")
    embedding_model: str = Field(default="mock-embedding-1024", alias="EMBEDDING_MODEL")
    embedding_dimension: int = Field(default=1024, alias="EMBEDDING_DIMENSION")

    # Cost tracking
    enable_cost_tracking: bool = Field(default=True, alias="ENABLE_COST_TRACKING")
    max_monthly_tenant_budget_usd: float = Field(default=50.0, alias="MAX_MONTHLY_TENANT_BUDGET_USD")


settings = Settings()
