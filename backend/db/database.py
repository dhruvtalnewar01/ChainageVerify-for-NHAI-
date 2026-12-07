"""Async SQLite connection manager with WAL mode and canonical schema initialization."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

from backend.config import get_settings

SCHEMA_PATH: Path = Path(__file__).resolve().parent / "schema.sql"


async def configure_connection(conn: aiosqlite.Connection) -> aiosqlite.Connection:
    """Apply canonical SQLite pragmas and row factory to a connection."""
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA foreign_keys = ON;")
    try:
        await conn.execute("PRAGMA journal_mode = WAL;")
    except Exception:
        await conn.execute("PRAGMA journal_mode = DELETE;")
    await conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


class Database:
    """Async SQLite database wrapper enforcing WAL mode and schema readiness."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._schema_ready = False

    async def _apply_additive_migrations(self, conn: aiosqlite.Connection) -> None:
        """Apply safe additive column/table migrations to pre-existing SQLite databases."""
        async with conn.execute("PRAGMA table_info(eval_runs)") as cur:
            cols = {str(row["name"]) for row in await cur.fetchall()}
        if "baseline_comparison_json" not in cols:
            await conn.execute(
                "ALTER TABLE eval_runs ADD COLUMN baseline_comparison_json TEXT"
            )

        async with conn.execute("PRAGMA table_info(summary_kpis)") as cur:
            kpi_cols = {str(row["name"]) for row in await cur.fetchall()}
        if kpi_cols and "kpi_provenance_json" not in kpi_cols:
            await conn.execute(
                "ALTER TABLE summary_kpis ADD COLUMN kpi_provenance_json TEXT"
            )

        async with conn.execute("PRAGMA table_info(pavement_designs)") as cur:
            pav_cols = {str(row["name"]) for row in await cur.fetchall()}
        if pav_cols and "roadway_element" not in pav_cols:
            await conn.execute(
                "ALTER TABLE pavement_designs ADD COLUMN "
                "roadway_element TEXT NOT NULL DEFAULT 'MCW'"
            )

        async with conn.execute("PRAGMA table_info(findings)") as cur:
            f_cols = {str(row["name"]) for row in await cur.fetchall()}
        if f_cols and "quarantine_reason" not in f_cols:
            await conn.execute(
                "ALTER TABLE findings ADD COLUMN quarantine_reason TEXT"
            )

        await conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS schedule_d_speed_zones (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                start_ch_m REAL NOT NULL,
                end_ch_m REAL NOT NULL,
                length_m REAL NOT NULL,
                speed_kmph REAL NOT NULL,
                zone_label TEXT,
                provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
            );
            CREATE INDEX IF NOT EXISTS idx_speed_zones_project
                ON schedule_d_speed_zones(project_id, start_ch_m, end_ch_m);

            CREATE TABLE IF NOT EXISTS schedule_d_conflicts (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                source_role TEXT NOT NULL,
                conflict_type TEXT NOT NULL,
                primary_manual TEXT NOT NULL,
                conflicting_manual TEXT NOT NULL,
                primary_provenance_id TEXT NOT NULL REFERENCES provenance_spans(id),
                conflicting_provenance_id TEXT NOT NULL REFERENCES provenance_spans(id),
                summary TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sched_d_conflicts_project
                ON schedule_d_conflicts(project_id);
            """
        )

    async def initialize(self) -> None:
        """Create parent directories if needed and apply canonical DDL schema."""
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        async with aiosqlite.connect(self.db_path) as conn:
            await configure_connection(conn)
            await conn.executescript(schema_sql)
            await self._apply_additive_migrations(conn)
            await conn.commit()
        self._schema_ready = True

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[aiosqlite.Connection]:
        """Yield a configured WAL-mode async SQLite connection."""
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            if not self._schema_ready and (
                not self.db_path.exists() or self.db_path.stat().st_size == 0
            ):
                await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            await configure_connection(conn)
            self._schema_ready = True
            yield conn


def get_database(db_path: Path | None = None) -> Database:
    """Create a Database manager for an explicit path or configured settings path."""
    if db_path is not None:
        return Database(db_path)
    settings = get_settings()
    return Database(settings.resolve_path(settings.sqlite_db_path))


async def init_db(db_path: Path | None = None) -> Database:
    """Initialize SQLite schema and return the Database manager."""
    db = get_database(db_path)
    await db.initialize()
    return db


@asynccontextmanager
async def get_db_connection(db_path: Path | None = None) -> AsyncIterator[aiosqlite.Connection]:
    """Context manager yielding an initialized WAL-mode SQLite connection."""
    db = get_database(db_path)
    async with db.connection() as conn:
        yield conn


async def db_session() -> AsyncIterator[aiosqlite.Connection]:
    """FastAPI dependency yielding a configured WAL-mode SQLite connection."""
    db = get_database()
    async with db.connection() as conn:
        yield conn
