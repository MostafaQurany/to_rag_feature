"""Application configuration using Pydantic Settings."""

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

DEFAULT_JWT_SECRET = "dev-secret-key-change-in-production-for-jwt-signing"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Data Intelligence Platform"
    app_env: str = Field(default="development", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # Database
    # Application runtime connects as the non-superuser `app_user` so PostgreSQL
    # Row-Level Security cannot be bypassed.
    database_url: str = Field(
        default="postgresql+asyncpg://app_user:app_secure_password@127.0.0.1:5434/rag_platform_db",
        alias="DATABASE_URL",
    )
    # Owner/superuser connection: schema creation and pre-auth flows (register/login) only.
    migration_database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgrespassword@127.0.0.1:5434/rag_platform_db",
        alias="MIGRATION_DATABASE_URL",
    )
    db_pool_size: int = Field(default=10, gt=0, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=20, ge=0, alias="DB_MAX_OVERFLOW")

    # Security
    jwt_secret_key: str = Field(default=DEFAULT_JWT_SECRET, alias="JWT_SECRET_KEY")
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    jwt_expire_minutes: int = Field(default=60 * 24, alias="JWT_EXPIRE_MINUTES")
    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000", alias="CORS_ORIGINS"
    )
    allow_registration: bool | None = Field(default=None, alias="ALLOW_REGISTRATION")
    enable_docs: bool = Field(default=False, alias="ENABLE_DOCS")
    trust_proxy_headers: bool = Field(default=False, alias="TRUST_PROXY_HEADERS")

    # Storage
    storage_backend: str = Field(default="local", alias="STORAGE_BACKEND")
    storage_local_dir: str = Field(default="data/raw", alias="STORAGE_LOCAL_DIR")
    # Large imports (a spreadsheet with ~1M rows is 50-150 MB zipped and several GB of XML once unzipped)
    max_upload_mb: int = Field(default=1024, alias="MAX_UPLOAD_MB")
    max_uncompressed_mb: int = Field(default=8192, alias="MAX_UNCOMPRESSED_MB")
    task_time_limit_seconds: int = Field(default=6 * 3600, alias="TASK_TIME_LIMIT_SECONDS")
    # Spreadsheet rows are embedded for semantic search only for small imports; larger ones are answered
    # by exact SQL and identifier lookup (embedding 1M rows is hours of model time).
    auto_index_max_rows: int = Field(default=5000, alias="AUTO_INDEX_MAX_ROWS")
    # Imports with more included rows than this are committed in the background (progress is polled)
    inline_commit_max_rows: int = Field(default=20000, alias="INLINE_COMMIT_MAX_ROWS")
    minio_endpoint: str = Field(default="127.0.0.1:9002", alias="MINIO_ENDPOINT")
    minio_access_key: str = Field(default="minioadmin", alias="MINIO_ACCESS_KEY")
    minio_secret_key: str = Field(default="minioadminpassword", alias="MINIO_SECRET_KEY")
    minio_bucket_name: str = Field(default="company-files", alias="MINIO_BUCKET_NAME")
    minio_secure: bool = Field(default=False, alias="MINIO_SECURE")
    pdf_parser: Literal["docling", "pypdf"] = Field(default="docling", alias="PDF_PARSER")
    pdf_max_pages: int = Field(default=200, alias="PDF_MAX_PAGES")
    ocr_service_url: str = Field(default="", alias="OCR_SERVICE_URL")
    ocr_max_pages: int = Field(default=10, gt=0, alias="OCR_MAX_PAGES")
    ocr_timeout_s: float = Field(default=180, gt=0, alias="OCR_TIMEOUT_S")
    ocr_min_chars: int = Field(default=20, gt=0, alias="OCR_MIN_CHARS")

    # Redis & Tasks
    redis_url: str = Field(default="redis://127.0.0.1:6380/0", alias="REDIS_URL")
    rate_limit_window_seconds: int = Field(default=60, alias="RATE_LIMIT_WINDOW_SECONDS")
    login_rate_limit: int = Field(default=10, alias="LOGIN_RATE_LIMIT")
    login_ip_rate_limit: int = Field(default=60, alias="LOGIN_IP_RATE_LIMIT")
    knowledge_rate_limit: int = Field(default=30, alias="KNOWLEDGE_RATE_LIMIT")
    rate_limit_redis_timeout_s: float = Field(default=0.2, alias="RATE_LIMIT_REDIS_TIMEOUT_S")
    task_executor: str = Field(default="fastapi_background", alias="TASK_EXECUTOR")  # or "celery"
    db_null_pool: bool = Field(default=False, alias="DB_NULL_POOL")

    # AI Models
    llm_provider: str = Field(default="ollama", alias="LLM_PROVIDER")
    llm_model: str = Field(default="qwen2.5:3b", alias="LLM_MODEL")
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", alias="OLLAMA_BASE_URL")
    openai_api_key: str | None = Field(default=None, alias="OPENAI_API_KEY")
    # Google Gemini API (LLM_PROVIDER=gemini and/or EMBEDDING_PROVIDER=gemini): no GPU needed on the server
    gemini_api_key: str | None = Field(default=None, alias="GEMINI_API_KEY")
    gemini_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta", alias="GEMINI_BASE_URL"
    )
    gemini_read_timeout_s: float = Field(default=60.0, alias="GEMINI_READ_TIMEOUT_S")
    gemini_max_attempts: int = Field(default=4, alias="GEMINI_MAX_ATTEMPTS")
    gemini_max_request_seconds: float = Field(default=45.0, alias="GEMINI_MAX_REQUEST_SECONDS")
    gemini_model_cooldown_s: float = Field(default=3600.0, alias="GEMINI_MODEL_COOLDOWN_S")
    gemini_embed_batch: int = Field(default=100, alias="GEMINI_EMBED_BATCH")  # API limit per request
    # tried in order when LLM_MODEL stays overloaded (503) or out of quota (429) after its retries
    gemini_fallback_models: str = Field(default="", alias="GEMINI_FALLBACK_MODELS")
    ocr_engine: str = Field(default="easyocr", alias="OCR_ENGINE")  # easyocr | rapidocr
    ocr_languages: str = Field(default="ar,en", alias="OCR_LANGUAGES")
    docling_images_scale: float = Field(default=3.0, alias="DOCLING_IMAGES_SCALE")  # OCR render scale
    ollama_think: bool = Field(default=False, alias="OLLAMA_THINK")  # reasoning models: off = faster, deterministic
    ollama_num_ctx: int = Field(default=4096, alias="OLLAMA_NUM_CTX")
    ollama_read_timeout_s: float = Field(default=60.0, alias="OLLAMA_READ_TIMEOUT_S")
    ollama_max_attempts: int = Field(default=3, alias="OLLAMA_MAX_ATTEMPTS")
    # Keep only one Ollama model resident at a time (needed for a 6 GB GPU)
    ollama_sequential_models: bool = Field(default=True, alias="OLLAMA_SEQUENTIAL_MODELS")

    embedding_provider: str = Field(default="mock", alias="EMBEDDING_PROVIDER")
    embedding_model: str = Field(default="mock-embedding-1024", alias="EMBEDDING_MODEL")
    embedding_dimension: int = Field(default=1024, alias="EMBEDDING_DIMENSION")
    # Chunks below this cosine similarity (and without a keyword hit) are not returned
    retrieval_min_similarity: float = Field(default=0.15, alias="RETRIEVAL_MIN_SIMILARITY")
    retrieval_max_top_k: int = Field(default=20, alias="RETRIEVAL_MAX_TOP_K")

    # Cost tracking
    enable_cost_tracking: bool = Field(default=True, alias="ENABLE_COST_TRACKING")
    ai_daily_question_limit: int = Field(default=100, alias="AI_DAILY_QUESTION_LIMIT")

    @model_validator(mode="after")
    def apply_environment_defaults(self) -> "Settings":
        if self.allow_registration is None:
            self.allow_registration = self.app_env in ("development", "test")
        return self


    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def validate_for_runtime(self) -> None:
        """Refuse unsafe configuration outside development/test."""
        if self.app_env in ("development", "test"):
            return
        problems: list[str] = []
        if self.jwt_secret_key == DEFAULT_JWT_SECRET or len(self.jwt_secret_key) < 32:
            problems.append("JWT_SECRET_KEY must be set to a unique value of 32+ characters")
        app_user = make_url(self.database_url).username
        if app_user in (None, "postgres"):
            problems.append("DATABASE_URL must use the non-superuser app role, not 'postgres'")
        if self.embedding_provider == "mock":
            problems.append("EMBEDDING_PROVIDER=mock is not allowed outside development/test")
        if make_url(self.database_url).password == "app_secure_password":
            problems.append("default service credentials are not allowed for DATABASE_URL")
        if make_url(self.migration_database_url).password == "postgrespassword":
            problems.append("default service credentials are not allowed for MIGRATION_DATABASE_URL")
        if self.storage_backend == "minio" and (
            self.minio_access_key == "minioadmin" or self.minio_secret_key == "minioadminpassword"
        ):
            problems.append("default service credentials are not allowed for MinIO")
        if "gemini" in (self.llm_provider, self.embedding_provider) and not self.gemini_api_key:
            problems.append("GEMINI_API_KEY must be set when LLM_PROVIDER or EMBEDDING_PROVIDER is gemini")
        if "*" in self.cors_origin_list:
            problems.append("CORS_ORIGINS must list explicit origins, not '*'")
        if problems:
            raise RuntimeError("Unsafe configuration: " + "; ".join(problems))


settings = Settings()
