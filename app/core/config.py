from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIN_API_KEY_LENGTH = 16

LlmProvider = Literal["openai", "groq", "openrouter", "gemini"]
# Sent only to reasoning models; empty = parameter omitted (use it for non-reasoning models).
ReasoningEffort = Literal["", "minimal", "low", "medium", "high"]


class Settings(BaseSettings):
    """Application settings, read from environment variables and the project-root .env file."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Persona Studio"
    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["console", "json"] = "console"
    data_dir: Path = Path("data")
    admin_api_key: SecretStr
    max_upload_mb: int = Field(default=25, ge=1, le=500)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    qdrant_url: str = ""  # empty = embedded on-disk Qdrant in DATA_DIR/qdrant
    qdrant_api_key: SecretStr = SecretStr("")
    qdrant_collection: str = Field(default="document_chunks", min_length=1, max_length=255)
    rag_min_score: float = Field(default=0.5, ge=0.0, le=1.0)  # cosine; weaker chunks dropped

    # LLM providers. A provider without a key is skipped; no key at all = chat returns 503.
    openai_api_key: SecretStr = SecretStr("")
    groq_api_key: SecretStr = SecretStr("")
    openrouter_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    default_chat_provider: LlmProvider = "openai"
    default_chat_model: str = Field(default="gpt-5-mini", min_length=1)
    default_chat_reasoning_effort: ReasoningEffort = "low"
    # Tried in order when the primary fails (chat, auto-draft and interview). Empty = off.
    fallback_provider: LlmProvider | Literal[""] = "groq"
    fallback_model: str = "openai/gpt-oss-120b"
    fallback_reasoning_effort: ReasoningEffort = "low"
    second_fallback_provider: LlmProvider | Literal[""] = ""
    second_fallback_model: str = ""
    second_fallback_reasoning_effort: ReasoningEffort = "low"
    llm_timeout_seconds: float = Field(default=60.0, gt=0, le=600)

    # Auto-draft (persona builder). Falls back to FALLBACK_* like chat does.
    builder_provider: LlmProvider = "openai"
    builder_model: str = Field(default="gpt-5-mini", min_length=1)
    builder_reasoning_effort: ReasoningEffort = "medium"
    builder_timeout_seconds: float = Field(default=300.0, gt=0, le=1800)
    # Reading documents (the map step) can use a faster model of BUILDER_PROVIDER. Empty =
    # BUILDER_MODEL. Its calls use LLM_TIMEOUT_SECONDS; writing falls back to it first.
    builder_map_model: str = ""
    builder_map_reasoning_effort: ReasoningEffort = "low"
    # Interview uses the builder model, at an effort suited to a waiting admin.
    interview_reasoning_effort: ReasoningEffort = "low"
    # Off = auto-draft writes no issues list (faster) and the interview endpoints are refused.
    interview_enabled: bool = True
    # Cost guard: auto-draft refuses document sets larger than this (chars / 4).
    draft_max_input_tokens: int = Field(default=400_000, ge=1_000, le=1_000_000)

    @field_validator("admin_api_key")
    @classmethod
    def _require_strong_api_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_API_KEY_LENGTH:
            raise ValueError(f"ADMIN_API_KEY must be at least {MIN_API_KEY_LENGTH} characters")
        return value

    @field_validator("data_dir")
    @classmethod
    def _resolve_data_dir(cls, value: Path) -> Path:
        # Anchor relative paths to the project root so the app, Alembic and tests
        # all hit the same database regardless of the current working directory.
        return value if value.is_absolute() else (PROJECT_ROOT / value).resolve()

    @property
    def database_url(self) -> str:
        return f"sqlite:///{(self.data_dir / 'app.db').as_posix()}"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def qdrant_path(self) -> Path:
        return self.data_dir / "qdrant"

    @property
    def models_dir(self) -> Path:
        # fastembed's default cache is the OS temp dir, which gets cleaned; keep it with the data.
        return self.data_dir / "models"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
