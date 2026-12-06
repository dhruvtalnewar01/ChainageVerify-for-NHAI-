"""Application configuration loaded via pydantic-settings from workspace .env."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

WORKSPACE_ROOT: Path = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH: Path = WORKSPACE_ROOT / ".env"
SERVERLESS_TMP_ROOT: Path = Path("/tmp/chainageverify_data")


def is_serverless_env() -> bool:
    """Return True when running inside Vercel Functions or AWS Lambda."""
    return bool(
        os.environ.get("VERCEL")
        or os.environ.get("VERCEL_ENV")
        or os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
    )


def _strip_wrapping_quotes(raw: str) -> str:
    cleaned = raw.strip()
    while (
        len(cleaned) >= 2
        and ((cleaned.startswith('"') and cleaned.endswith('"'))
             or (cleaned.startswith("'") and cleaned.endswith("'")))
    ):
        cleaned = cleaned[1:-1].strip()
    return cleaned


class Settings(BaseSettings):
    """Typed runtime settings for ChainageVerify backend."""

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    openai_api_key: SecretStr = Field(default=SecretStr(""))
    openai_base_url: str | None = Field(default=None)
    openai_timeout_seconds: float = 45.0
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

    @field_validator("openai_api_key", mode="before")
    @classmethod
    def _clean_openai_api_key(cls, value: Any) -> Any:
        if isinstance(value, SecretStr):
            return SecretStr(_strip_wrapping_quotes(value.get_secret_value()))
        if isinstance(value, str):
            return _strip_wrapping_quotes(value)
        return value

    @field_validator("openai_base_url", mode="before")
    @classmethod
    def _clean_openai_base_url(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = _strip_wrapping_quotes(str(value))
        return cleaned or None

    @field_validator(
        "openai_model_extract",
        "openai_model_vision",
        "openai_model_draft",
        mode="before",
    )
    @classmethod
    def _clean_model_name(cls, value: Any) -> str:
        return _strip_wrapping_quotes(str(value or ""))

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
    def is_serverless(self) -> bool:
        """Return True when deployed in an ephemeral serverless runtime."""
        return is_serverless_env()

    @property
    def openai_key_configured(self) -> bool:
        """Return True when a non-placeholder OpenAI API key is configured."""
        secret = _strip_wrapping_quotes(self.openai_api_key.get_secret_value())
        return bool(secret) and secret != "your_openai_api_key_here"

    def resolve_path(self, path: Path) -> Path:
        """Resolve storage paths cleanly (redirecting relative paths to /tmp on Vercel)."""
        if path.is_absolute():
            return path
        if self.is_serverless:
            parts = path.parts
            if parts and parts[0] in (".", "data"):
                trimmed = Path(*parts[1:]) if len(parts) > 1 else Path()
                if parts[0] == "data":
                    return (SERVERLESS_TMP_ROOT / trimmed).resolve()
                # e.g. ./data/chainageverify.db -> /tmp/chainageverify_data/chainageverify.db
                sub_parts = trimmed.parts
                if sub_parts and sub_parts[0] == "data":
                    trimmed = Path(*sub_parts[1:])
                return (SERVERLESS_TMP_ROOT / trimmed).resolve()
            return (SERVERLESS_TMP_ROOT / path).resolve()
        return (WORKSPACE_ROOT / path).resolve()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
