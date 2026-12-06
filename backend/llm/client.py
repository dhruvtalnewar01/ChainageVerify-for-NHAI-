"""Async OpenAI Responses API client with store=False, semaphore, backoff, and SQLite cache."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import random
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

import aiosqlite
from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)
from openai.types.responses import (
    EasyInputMessageParam,
    ResponseInputImageParam,
    ResponseInputParam,
    ResponseInputTextParam,
)
from pydantic import BaseModel

from backend.config import Settings, get_settings
from backend.llm.cache import compute_cache_key, get_cached_response, upsert_cached_response

logger = logging.getLogger(__name__)

SchemaT = TypeVar("SchemaT", bound=BaseModel)

# Indicative USD pricing per 1M tokens for cost estimation tracking
_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gpt-6-luna": (0.40, 1.60),
    "gpt-6.1-terra": (1.50, 6.00),
    "gpt-6.2-sol": (2.00, 8.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
}
_DEFAULT_PRICING: tuple[float, float] = (1.50, 6.00)
_FALLBACK_MODELS: tuple[str, ...] = ("gpt-4.1", "gpt-4o", "gpt-4o-mini")
_UNAVAILABLE_MODELS_BY_SCOPE: dict[tuple[str, str], set[str]] = {}


def _model_scope_key(settings: Settings | None) -> tuple[str, str] | None:
    if settings is None:
        return None
    raw_key = settings.openai_api_key.get_secret_value().strip()
    if not raw_key:
        return None
    key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:16]
    return (key_hash, (settings.openai_base_url or "").strip())


def mark_model_unavailable(model: str, settings: Settings | None = None) -> None:
    """Remember an unavailable model ID for this API key/gateway so subsequent calls skip it."""
    scope = _model_scope_key(settings)
    if scope is None:
        return
    _UNAVAILABLE_MODELS_BY_SCOPE.setdefault(scope, set()).add(model.strip())


def build_async_openai_client(settings: Settings) -> AsyncOpenAI:
    """Create a configured ``AsyncOpenAI`` instance honoring optional gateway base URL."""
    kwargs: dict[str, Any] = {
        "api_key": settings.openai_api_key.get_secret_value().strip(),
        "timeout": max(5.0, float(settings.openai_timeout_seconds)),
        "max_retries": 0,
    }
    if settings.openai_base_url:
        kwargs["base_url"] = settings.openai_base_url
    return AsyncOpenAI(**kwargs)


def candidate_models_for(primary_model: str, settings: Settings | None = None) -> list[str]:
    """Return ordered model candidates (configured primary first, then public fallbacks)."""
    ordered: list[str] = []
    for m in (primary_model.strip(), *_FALLBACK_MODELS):
        if m and m not in ordered:
            ordered.append(m)
    scope = _model_scope_key(settings)
    if scope is not None:
        skip = _UNAVAILABLE_MODELS_BY_SCOPE.get(scope)
        if skip:
            filtered = [m for m in ordered if m not in skip]
            if filtered:
                return filtered
    return ordered


def is_model_access_error(exc: Exception) -> bool:
    """Return True when OpenAI rejected a model ID (unavailable / not found on this key)."""
    if isinstance(exc, (NotFoundError, PermissionDeniedError)):
        return True
    if isinstance(exc, BadRequestError):
        msg = str(exc).lower()
        return any(tok in msg for tok in ("model_not_found", "does not exist", "invalid model"))
    return False


class LlmUnavailableError(RuntimeError):
    """Raised when OpenAI structured output is requested without an active client or fails."""


@dataclass(slots=True)
class TokenCostTracker:
    """Accumulates token consumption, cache hits, and estimated USD cost per audit run."""

    tokens_in: int = 0
    tokens_out: int = 0
    estimated_cost_usd: float = 0.0
    api_calls: int = 0
    cache_hits: int = 0

    def record_usage(self, model: str, tokens_in: int, tokens_out: int, from_cache: bool) -> None:
        """Record token metrics and update cumulative USD cost estimate."""
        if from_cache:
            self.cache_hits += 1
            return
        self.api_calls += 1
        self.tokens_in += max(0, tokens_in)
        self.tokens_out += max(0, tokens_out)
        in_rate, out_rate = _MODEL_PRICING_PER_1M.get(model, _DEFAULT_PRICING)
        added_cost = (max(0, tokens_in) / 1_000_000.0) * in_rate + (
            max(0, tokens_out) / 1_000_000.0
        ) * out_rate
        self.estimated_cost_usd = round(self.estimated_cost_usd + added_cost, 6)


class LlmClient:
    """Async wrapper over OpenAI ``responses.parse(..., store=False)``."""

    def __init__(
        self,
        settings: Settings | None = None,
        openai_client: Any | None = None,
        max_retries: int = 4,
        base_backoff_s: float = 0.8,
    ) -> None:
        self.settings = settings or get_settings()
        self._semaphore = asyncio.Semaphore(max(1, self.settings.openai_max_concurrency))
        self._cache_lock = asyncio.Lock()
        self._max_retries = max(1, max_retries)
        self._base_backoff_s = max(0.05, base_backoff_s)
        self.tracker = TokenCostTracker()

        if openai_client is not None:
            self._client: Any | None = openai_client
        elif self.settings.openai_key_configured:
            self._client = build_async_openai_client(self.settings)
        else:
            self._client = None

    @property
    def is_configured(self) -> bool:
        """Return True when an OpenAI client (live or injected) is ready for API calls."""
        return self._client is not None

    async def parse_text_structured(
        self,
        *,
        model: str,
        instructions: str,
        prompt: str,
        text_format: type[SchemaT],
        conn: aiosqlite.Connection | None = None,
        prompt_version: str = "v1",
        bypass_cache: bool = False,
    ) -> SchemaT | None:
        """Parse text/table content via ``responses.parse(..., store=False)`` with SHA-256 cache."""
        cache_key = compute_cache_key(
            model=model,
            schema_name=text_format.__name__,
            prompt_version=prompt_version,
            payload=f"{instructions}\n---\n{prompt}",
        )
        return await self._execute_parse(
            model=model,
            instructions=instructions,
            input_payload=prompt,
            text_format=text_format,
            cache_key=cache_key,
            conn=conn,
            bypass_cache=bypass_cache,
        )

    async def parse_vision_structured(
        self,
        *,
        model: str,
        instructions: str,
        prompt: str,
        image_bytes: bytes,
        text_format: type[SchemaT],
        conn: aiosqlite.Connection | None = None,
        prompt_version: str = "v1",
        bypass_cache: bool = False,
        detail: str = "high",
    ) -> SchemaT | None:
        """Parse a PNG crop (<20 MB) via ``responses.parse(..., store=False)`` with caching."""
        if not image_bytes:
            raise ValueError("image_bytes must not be empty")
        if len(image_bytes) >= 20 * 1024 * 1024:
            raise ValueError("image_bytes must be strictly < 20 MB for Responses API vision input")

        b64_png = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:image/png;base64,{b64_png}"
        detail_mode: Literal["high", "low", "auto", "original"] = (
            detail if detail in ("high", "low", "auto", "original") else "high"  # type: ignore[assignment]
        )
        text_item: ResponseInputTextParam = {"type": "input_text", "text": prompt}
        img_item: ResponseInputImageParam = {
            "type": "input_image",
            "image_url": data_url,
            "detail": detail_mode,
        }
        msg_item: EasyInputMessageParam = {
            "role": "user",
            "content": [text_item, img_item],
        }
        input_payload: ResponseInputParam = [msg_item]
        cache_key = compute_cache_key(
            model=model,
            schema_name=text_format.__name__,
            prompt_version=prompt_version,
            payload=f"{instructions}\n{prompt}\n".encode() + image_bytes,
        )
        return await self._execute_parse(
            model=model,
            instructions=instructions,
            input_payload=input_payload,
            text_format=text_format,
            cache_key=cache_key,
            conn=conn,
            bypass_cache=bypass_cache,
        )

    async def _execute_parse(
        self,
        *,
        model: str,
        instructions: str,
        input_payload: str | ResponseInputParam,
        text_format: type[SchemaT],
        cache_key: str,
        conn: aiosqlite.Connection | None,
        bypass_cache: bool,
    ) -> SchemaT | None:
        if conn is not None and not bypass_cache:
            async with self._cache_lock:
                cached = await get_cached_response(conn, cache_key)
            if cached is not None:
                try:
                    parsed_cached = text_format.model_validate_json(cached.response_json)
                    self.tracker.record_usage(
                        model=model,
                        tokens_in=cached.tokens_in,
                        tokens_out=cached.tokens_out,
                        from_cache=True,
                    )
                    return parsed_cached
                except Exception:
                    logger.warning(
                        "Cached response validation failed for schema %s", text_format.__name__
                    )

        if self._client is None:
            return None

        last_exc: Exception | None = None
        for active_model in candidate_models_for(model, self.settings):
            model_unavailable = False
            for attempt in range(self._max_retries):
                try:
                    async with self._semaphore:
                        response = await self._client.responses.parse(
                            model=active_model,
                            instructions=instructions,
                            input=input_payload,
                            text_format=text_format,
                            store=False,
                        )
                    parsed_obj: SchemaT | None = getattr(response, "output_parsed", None)
                    if parsed_obj is None:
                        return None

                    usage = getattr(response, "usage", None)
                    tokens_in = int(getattr(usage, "input_tokens", 0) or 0)
                    tokens_out = int(getattr(usage, "output_tokens", 0) or 0)
                    self.tracker.record_usage(
                        model=active_model,
                        tokens_in=tokens_in,
                        tokens_out=tokens_out,
                        from_cache=False,
                    )

                    if conn is not None:
                        async with self._cache_lock:
                            await upsert_cached_response(
                                conn=conn,
                                cache_key=cache_key,
                                model=active_model,
                                response_json=parsed_obj.model_dump_json(),
                                tokens_in=tokens_in,
                                tokens_out=tokens_out,
                            )
                    return parsed_obj

                except AuthenticationError:
                    logger.warning(
                        "OpenAI authentication failed on model=%s; verify OPENAI_API_KEY",
                        active_model,
                    )
                    return None
                except (
                    RateLimitError,
                    APITimeoutError,
                    APIConnectionError,
                    InternalServerError,
                ) as exc:
                    last_exc = exc
                    if attempt + 1 >= self._max_retries:
                        break
                    delay = (self._base_backoff_s * (2**attempt)) + random.uniform(0.0, 0.35)
                    logger.warning(
                        "OpenAI transient error (%s) on model=%s attempt=%d/%d; retrying in %.2fs",
                        type(exc).__name__,
                        active_model,
                        attempt + 1,
                        self._max_retries,
                        delay,
                    )
                    await asyncio.sleep(delay)
                except Exception as exc:
                    if is_model_access_error(exc):
                        last_exc = exc
                        model_unavailable = True
                        mark_model_unavailable(active_model, self.settings)
                        logger.info(
                            "OpenAI model=%s unavailable on active key; trying fallback",
                            active_model,
                        )
                        break
                    logger.warning(
                        "OpenAI Responses API call failed for model=%s schema=%s (%s); "
                        "using fallback",
                        active_model,
                        text_format.__name__,
                        type(exc).__name__,
                    )
                    return None

            if not model_unavailable:
                break

        if last_exc is not None:
            logger.warning(
                "Exhausted OpenAI retries for model=%s schema=%s (%s); using fallback",
                model,
                text_format.__name__,
                type(last_exc).__name__,
            )
        return None
