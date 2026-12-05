"""Application configuration loaded via pydantic-settings from workspace .env."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

WORKSPACE_ROOT: Path = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH: Path = WORKSPACE_ROOT / ".env"


class Settings(BaseSettings):
    """Typed runtime settings for ChainageVerify backend."""

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    openai_api_key: SecretStr = Field(default=SecretStr(""))
    data_dir: Path = Path("./data")
    sqlite_db_path: Path = Path("./data/chainageverify.db")
    openai_max_concurrency: int = 5
    openai_model_extract: str = "gpt-6-luna"
    openai_model_vision: str = "gpt-6.1-terra"
    openai_model_draft: str = "gpt-6.2-sol"
    pdf_min_text_chars_per_page: int = 40
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )
    cors_origin_regex: str | None = Field(
        default=r"^https://([a-z0-9-]+\.)?vercel\.app$"
    )

    @field_validator("cors_origin_regex", mode="before")
    @classmethod
    def _parse_cors_regex(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError("cors_origins must be a list of strings or comma-separated string")

    @property
    def openai_key_configured(self) -> bool:
        """Return True when a non-placeholder OpenAI API key is configured."""
        secret = self.openai_api_key.get_secret_value().strip()
        return bool(secret) and secret != "your_openai_api_key_here"

    def resolve_path(self, path: Path) -> Path:
        """Resolve relative paths against workspace root while preserving absolute paths."""
        return path if path.is_absolute() else (WORKSPACE_ROOT / path).resolve()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
