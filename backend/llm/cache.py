"""SQLite content-addressed SHA-256 response cache for OpenAI structured outputs."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

import aiosqlite


@dataclass(frozen=True, slots=True)
class CachedLlmResponse:
    """Persisted LLM response entry stored in ``llm_cache``."""

    cache_key: str
    model: str
    response_json: str
    tokens_in: int
    tokens_out: int
    created_at: str


def compute_cache_key(
    model: str,
    schema_name: str,
    prompt_version: str,
    payload: bytes | str,
) -> str:
    """Compute deterministic SHA-256 cache key across model, schema, prompt version, and payload."""
    hasher = hashlib.sha256()
    header = f"{model}|{schema_name}|{prompt_version}|".encode()
    hasher.update(header)
    if isinstance(payload, bytes):
        hasher.update(payload)
    else:
        hasher.update(payload.encode("utf-8"))
    return hasher.hexdigest()


async def get_cached_response(
    conn: aiosqlite.Connection,
    cache_key: str,
) -> CachedLlmResponse | None:
    """Fetch a cached structured response by SHA-256 ``cache_key``."""
    async with conn.execute(
        """
        SELECT cache_key, model, response_json, tokens_in, tokens_out, created_at
        FROM llm_cache
        WHERE cache_key = ?
        """,
        (cache_key,),
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        return None
    return CachedLlmResponse(
        cache_key=str(row["cache_key"]),
        model=str(row["model"]),
        response_json=str(row["response_json"]),
        tokens_in=int(row["tokens_in"]),
        tokens_out=int(row["tokens_out"]),
        created_at=str(row["created_at"]),
    )


async def upsert_cached_response(
    conn: aiosqlite.Connection,
    cache_key: str,
    model: str,
    response_json: str,
    tokens_in: int,
    tokens_out: int,
) -> None:
    """Insert or update a cached LLM structured JSON response."""
    now_iso = datetime.now(UTC).isoformat()
    await conn.execute(
        """
        INSERT INTO llm_cache (cache_key, model, response_json, tokens_in, tokens_out, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(cache_key) DO UPDATE SET
            model = excluded.model,
            response_json = excluded.response_json,
            tokens_in = excluded.tokens_in,
            tokens_out = excluded.tokens_out,
            created_at = excluded.created_at
        """,
        (cache_key, model, response_json, tokens_in, tokens_out, now_iso),
    )
    await conn.commit()


async def count_cached_responses(conn: aiosqlite.Connection) -> int:
    """Return total number of entries currently cached in ``llm_cache``."""
    async with conn.execute("SELECT COUNT(*) AS cnt FROM llm_cache") as cur:
        row = await cur.fetchone()
    return int(row["cnt"]) if row is not None else 0
