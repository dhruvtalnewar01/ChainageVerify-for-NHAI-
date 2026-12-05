"""Shared FastAPI route helpers, error envelope exceptions, and SQLite DTO mappers."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast

import aiosqlite
from fastapi import Request

from backend.config import Settings, get_settings
from backend.db.database import Database, get_database
from backend.models.api import (
    AuditRunSummaryDTO,
    AuditStatusType,
    FindingDetailDTO,
    IrcStandardSetting,
    ManifestFileDTO,
    ManifestSummaryDTO,
    ParseStatusType,
    ProjectDetail,
    ProjectSummary,
    ReviewStatusType,
    SeverityTallyDTO,
    SeverityType,
    SuiteType,
    TerrainClassType,
)


class AppError(Exception):
    """Domain exception serialized into the unified ``{"error": ...}`` envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat()


def get_app_settings(request: Request) -> Settings:
    """Return configured Settings from app state or cached defaults."""
    cfg = getattr(request.app.state, "settings", None)
    if isinstance(cfg, Settings):
        return cfg
    return get_settings()


def get_app_database(request: Request) -> Database:
    """Return configured Database manager from app state or settings."""
    db = getattr(request.app.state, "db", None)
    if isinstance(db, Database):
        return db
    settings = get_app_settings(request)
    return get_database(settings.resolve_path(settings.sqlite_db_path))


def _mask_source_dir(raw_source_dir: str) -> str:
    """Return a non-identifying intake label so local filesystem paths are never exposed."""
    normalized = raw_source_dir.replace("\\", "/").lower()
    if "/uploads/" in normalized or normalized.endswith("/uploads"):
        return "Direct Deliverable Upload"
    return "Local DPR Package"


def row_to_manifest_dto(row: aiosqlite.Row) -> ManifestFileDTO:
    """Convert a SQLite ``manifest_files`` row into ``ManifestFileDTO``."""
    return ManifestFileDTO(
        id=str(row["id"]),
        project_id=str(row["project_id"]),
        rel_path=str(row["rel_path"]),
        file_name=str(row["file_name"]),
        file_ext=str(row["file_ext"]),
        file_size_bytes=int(row["file_size_bytes"]),
        sha256=str(row["sha256"]),
        tier=int(row["tier"]),
        artifact_role=str(row["artifact_role"]),
        revision_tag=str(row["revision_tag"]) if row["revision_tag"] is not None else None,
        page_or_sheet_count=int(row["page_or_sheet_count"]),
        scanned_page_count=int(row["scanned_page_count"]),
        parse_status=cast(ParseStatusType, str(row["parse_status"])),
    )


def row_to_audit_dto(row: aiosqlite.Row | None) -> AuditRunSummaryDTO | None:
    """Convert a SQLite ``audit_runs`` row into ``AuditRunSummaryDTO``."""
    if row is None:
        return None
    return AuditRunSummaryDTO(
        id=str(row["id"]),
        project_id=str(row["project_id"]),
        status=cast(AuditStatusType, str(row["status"])),
        current_stage=str(row["current_stage"]) if row["current_stage"] is not None else None,
        progress_pct=int(row["progress_pct"]),
        started_at=str(row["started_at"]),
        completed_at=str(row["completed_at"]) if row["completed_at"] is not None else None,
        api_tokens_in=int(row["api_tokens_in"]),
        api_tokens_out=int(row["api_tokens_out"]),
        estimated_cost_usd=float(row["estimated_cost_usd"]),
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
    )


def row_to_finding_dto(row: aiosqlite.Row) -> FindingDetailDTO:
    """Convert a SQLite ``findings`` row into ``FindingDetailDTO``."""
    try:
        raw_ids = json.loads(str(row["provenance_ids_json"]))
        prov_ids = [str(x) for x in raw_ids] if isinstance(raw_ids, list) else []
    except Exception:
        prov_ids = []

    return FindingDetailDTO(
        id=str(row["id"]),
        audit_run_id=str(row["audit_run_id"]),
        project_id=str(row["project_id"]),
        rule_id=str(row["rule_id"]),
        suite=cast(SuiteType, str(row["suite"])),
        severity=cast(SeverityType, str(row["severity"])),
        title=str(row["title"]),
        chainage_m=float(row["chainage_m"]) if row["chainage_m"] is not None else None,
        extracted_value_summary=str(row["extracted_value_summary"]),
        expected_rule_summary=str(row["expected_rule_summary"]),
        irc_clause_ref=str(row["irc_clause_ref"]),
        observation_text=str(row["observation_text"]),
        suggested_action=str(row["suggested_action"]),
        provenance_ids=prov_ids,
        provenance_verified=bool(int(row["provenance_verified"])),
        review_status=cast(ReviewStatusType, str(row["review_status"])),
        officer_name=str(row["officer_name"]) if row["officer_name"] is not None else None,
        officer_remark=str(row["officer_remark"]) if row["officer_remark"] is not None else None,
        reviewed_at=str(row["reviewed_at"]) if row["reviewed_at"] is not None else None,
    )


async def fetch_manifest_summary(
    conn: aiosqlite.Connection,
    project_id: str,
) -> ManifestSummaryDTO:
    """Compute manifest file counts, byte size, scanned page totals, and tier counts."""
    async with conn.execute(
        """
        SELECT file_size_bytes, tier, scanned_page_count, parse_status
        FROM manifest_files
        WHERE project_id = ?
        """,
        (project_id,),
    ) as cur:
        rows = list(await cur.fetchall())

    tier_counts: dict[str, int] = {"1": 0, "2": 0, "3": 0, "4": 0}
    total_size = 0
    parsed = 0
    partial = 0
    failed = 0
    pending = 0
    scanned_total = 0

    for r in rows:
        total_size += int(r["file_size_bytes"])
        scanned_total += int(r["scanned_page_count"])
        t_key = str(int(r["tier"]))
        tier_counts[t_key] = tier_counts.get(t_key, 0) + 1
        st = str(r["parse_status"])
        if st == "PARSED":
            parsed += 1
        elif st == "PARTIAL":
            partial += 1
        elif st == "FAILED":
            failed += 1
        else:
            pending += 1

    async with conn.execute("SELECT COUNT(*) AS cnt FROM llm_cache") as cur:
        cache_row = await cur.fetchone()
    cached_calls = int(cache_row["cnt"]) if cache_row is not None else 0

    return ManifestSummaryDTO(
        total_files=len(rows),
        total_size_bytes=total_size,
        parsed_files=parsed,
        partial_files=partial,
        failed_files=failed,
        pending_files=pending,
        scanned_pages_total=scanned_total,
        tier_counts=tier_counts,
        cached_api_calls=cached_calls,
    )


async def fetch_severity_tally(
    conn: aiosqlite.Connection,
    project_id: str,
    audit_run_id: str | None,
) -> SeverityTallyDTO:
    """Compute verified severity counts, reviewed count, and quarantined count for an audit run."""
    if audit_run_id is None:
        return SeverityTallyDTO()

    async with conn.execute(
        """
        SELECT severity, provenance_verified, review_status
        FROM findings
        WHERE project_id = ? AND audit_run_id = ?
        """,
        (project_id, audit_run_id),
    ) as cur:
        rows = await cur.fetchall()

    critical = 0
    major = 0
    minor = 0
    advisory = 0
    reviewed = 0
    quarantined = 0
    total_verified = 0

    for r in rows:
        verified = int(r["provenance_verified"]) == 1
        if not verified:
            quarantined += 1
            continue
        total_verified += 1
        sev = str(r["severity"])
        if sev == "CRITICAL":
            critical += 1
        elif sev == "MAJOR":
            major += 1
        elif sev == "MINOR":
            minor += 1
        elif sev == "ADVISORY":
            advisory += 1
        if str(r["review_status"]) != "PENDING":
            reviewed += 1

    return SeverityTallyDTO(
        critical=critical,
        major=major,
        minor=minor,
        advisory=advisory,
        total=total_verified,
        reviewed=reviewed,
        quarantined=quarantined,
    )


async def fetch_latest_audit_row(
    conn: aiosqlite.Connection,
    project_id: str,
    completed_only: bool = False,
) -> aiosqlite.Row | None:
    """Return the most recent ``audit_runs`` row for ``project_id``."""
    where_extra = "AND status = 'COMPLETED'" if completed_only else ""
    async with conn.execute(
        f"""
        SELECT *
        FROM audit_runs
        WHERE project_id = ? {where_extra}
        ORDER BY started_at DESC
        LIMIT 1
        """,
        (project_id,),
    ) as cur:
        return await cur.fetchone()


async def fetch_project_detail(
    conn: aiosqlite.Connection,
    project_id: str,
) -> ProjectDetail:
    """Fetch complete ``ProjectDetail`` DTO or raise ``404 PROJECT_NOT_FOUND``."""
    async with conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)) as cur:
        proj = await cur.fetchone()
    if proj is None:
        raise AppError(404, "PROJECT_NOT_FOUND", f"Project '{project_id}' was not found.")

    manifest_counts = await fetch_manifest_summary(conn, project_id)
    latest_row = await fetch_latest_audit_row(conn, project_id, completed_only=False)
    latest_audit = row_to_audit_dto(latest_row)

    # Prefer latest completed run for severity tally if latest run is still queued/running
    tally_run_id = latest_audit.id if latest_audit else None
    if latest_audit and latest_audit.status in ("QUEUED", "RUNNING"):
        comp_row = await fetch_latest_audit_row(conn, project_id, completed_only=True)
        if comp_row is not None:
            tally_run_id = str(comp_row["id"])

    tally = await fetch_severity_tally(conn, project_id, tally_run_id)
    terrain_val = str(proj["terrain_class"]) if proj["terrain_class"] is not None else None

    return ProjectDetail(
        id=str(proj["id"]),
        name=str(proj["name"]),
        source_dir=_mask_source_dir(str(proj["source_dir"])),
        irc_standard=cast(IrcStandardSetting, str(proj["irc_standard"])),
        detected_irc_standard=(
            str(proj["detected_irc_standard"])
            if proj["detected_irc_standard"] is not None
            else None
        ),
        terrain_class=cast(TerrainClassType, terrain_val) if terrain_val is not None else None,
        created_at=str(proj["created_at"]),
        updated_at=str(proj["updated_at"]),
        manifest_counts=manifest_counts,
        latest_audit=latest_audit,
        severity_tally=tally,
    )


async def fetch_project_summary(
    conn: aiosqlite.Connection,
    proj: aiosqlite.Row,
) -> ProjectSummary:
    """Build ``ProjectSummary`` from a ``projects`` SQLite row."""
    pid = str(proj["id"])
    async with conn.execute(
        "SELECT COUNT(*) AS cnt FROM manifest_files WHERE project_id = ?",
        (pid,),
    ) as cur:
        fc_row = await cur.fetchone()
    file_count = int(fc_row["cnt"]) if fc_row is not None else 0

    latest_row = await fetch_latest_audit_row(conn, pid, completed_only=False)
    latest_audit = row_to_audit_dto(latest_row)
    tally = await fetch_severity_tally(conn, pid, latest_audit.id if latest_audit else None)
    terrain_val = str(proj["terrain_class"]) if proj["terrain_class"] is not None else None

    return ProjectSummary(
        id=pid,
        name=str(proj["name"]),
        source_dir=_mask_source_dir(str(proj["source_dir"])),
        irc_standard=cast(IrcStandardSetting, str(proj["irc_standard"])),
        detected_irc_standard=(
            str(proj["detected_irc_standard"])
            if proj["detected_irc_standard"] is not None
            else None
        ),
        terrain_class=cast(TerrainClassType, terrain_val) if terrain_val is not None else None,
        created_at=str(proj["created_at"]),
        updated_at=str(proj["updated_at"]),
        file_count=file_count,
        latest_audit=latest_audit,
        severity_tally=tally,
    )
