"""Audit pipeline, SSE progress streaming, findings listing, evidence crops, and corridor."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse

from backend.config import Settings
from backend.db.database import Database
from backend.export.pdf_exporter import resolve_pdf_page_num
from backend.ingest.chainage import ChainageControlPoint, PiecewiseChainageMapper
from backend.ingest.excel_parser import extract_excel_context_rows
from backend.ingest.pdf_streamer import render_page_crop
from backend.llm.client import LlmClient
from backend.llm.drafter import draft_and_gate_findings, persist_findings
from backend.llm.extractors import run_package_extraction
from backend.models.api import (
    AuditStageEvent,
    CorridorPinDTO,
    CorridorPointDTO,
    CorridorResponse,
    CorridorTcsSegmentDTO,
    FindingEvidenceResponse,
    FindingsListResponse,
    ProvenanceSpanDTO,
    ReviewStatusType,
    SeverityType,
    SuiteType,
    TriggerAuditRequest,
    TriggerAuditResponse,
)
from backend.routes._helpers import (
    AppError,
    fetch_latest_audit_row,
    get_app_database,
    get_app_settings,
    row_to_finding_dto,
    utc_now_iso,
)
from backend.rules.engine import run_verification_engine

router = APIRouter(tags=["audits"])

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ROW_FROM_CELL_RE = re.compile(r"(\d+)")


class AuditPipelineBroker:
    """In-memory pub/sub broker and task registry for background audit SSE streams."""

    def __init__(self) -> None:
        self.subscribers: dict[str, list[asyncio.Queue[AuditStageEvent | None]]] = defaultdict(list)
        self.history: dict[str, list[AuditStageEvent]] = defaultdict(list)
        self.tasks: set[asyncio.Task[None]] = set()

    def publish(self, run_id: str, event: AuditStageEvent) -> None:
        """Append event to history and push to all active SSE subscribers."""
        self.history[run_id].append(event)
        for q in list(self.subscribers.get(run_id, [])):
            q.put_nowait(event)

    def close_run(self, run_id: str) -> None:
        """Notify all SSE subscribers that the stream has terminated."""
        for q in list(self.subscribers.get(run_id, [])):
            q.put_nowait(None)

    def subscribe(self, run_id: str) -> asyncio.Queue[AuditStageEvent | None]:
        """Register a new subscriber queue replaying prior buffered events."""
        q: asyncio.Queue[AuditStageEvent | None] = asyncio.Queue()
        for past in self.history.get(run_id, []):
            q.put_nowait(past)
        self.subscribers[run_id].append(q)
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue[AuditStageEvent | None]) -> None:
        """Remove subscriber queue cleanly."""
        subs = self.subscribers.get(run_id)
        if subs and q in subs:
            subs.remove(q)


def get_audit_broker(request: Request) -> AuditPipelineBroker:
    """Retrieve or lazily initialize the app-level ``AuditPipelineBroker``."""
    broker = getattr(request.app.state, "audit_broker", None)
    if isinstance(broker, AuditPipelineBroker):
        return broker
    created = AuditPipelineBroker()
    request.app.state.audit_broker = created
    return created


def _build_llm_client(request: Request, settings: Settings) -> LlmClient:
    custom = getattr(request.app.state, "llm_client", None)
    if isinstance(custom, LlmClient):
        return custom
    factory = getattr(request.app.state, "llm_client_factory", None)
    if callable(factory):
        created = factory(settings)
        if isinstance(created, LlmClient):
            return created
    return LlmClient(settings=settings)


async def _update_audit_stage(
    db: Database,
    broker: AuditPipelineBroker,
    run_id: str,
    stage: str,
    progress_pct: int,
    message: str,
    status_val: str = "RUNNING",
    findings_count: int = 0,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: float = 0.0,
    completed_at: str | None = None,
    error_message: str | None = None,
) -> None:
    async with db.connection() as conn:
        await conn.execute(
            """
            UPDATE audit_runs
            SET status = ?, current_stage = ?, progress_pct = ?,
                api_tokens_in = ?, api_tokens_out = ?, estimated_cost_usd = ?,
                completed_at = COALESCE(?, completed_at),
                error_message = COALESCE(?, error_message)
            WHERE id = ?
            """,
            (
                status_val,
                stage,
                progress_pct,
                tokens_in,
                tokens_out,
                cost_usd,
                completed_at,
                error_message,
                run_id,
            ),
        )
        await conn.commit()

    broker.publish(
        run_id,
        AuditStageEvent(
            stage=stage,  # type: ignore[arg-type]
            progress_pct=progress_pct,
            message=message,
            findings_count=findings_count,
        ),
    )


async def _execute_audit_pipeline(
    db: Database,
    broker: AuditPipelineBroker,
    settings: Settings,
    llm_client: LlmClient,
    project_id: str,
    run_id: str,
    force_reextract: bool,
    enable_cad_tile_sniper: bool,
) -> None:
    try:
        await _update_audit_stage(
            db,
            broker,
            run_id,
            "INGEST",
            15,
            "Loading manifest artifacts and Tier-1 structured files...",
        )
        async with db.connection() as conn:
            async with conn.execute(
                "SELECT COUNT(*) AS cnt FROM provenance_spans WHERE project_id = ?",
                (project_id,),
            ) as cur:
                span_row = await cur.fetchone()
            has_existing_spans = (int(span_row["cnt"]) if span_row else 0) > 0

            async with conn.execute(
                "SELECT COUNT(*) AS cnt FROM manifest_files "
                "WHERE project_id = ? AND parse_status = 'PENDING'",
                (project_id,),
            ) as cur:
                pend_row = await cur.fetchone()
            has_pending = (int(pend_row["cnt"]) if pend_row else 0) > 0

            if force_reextract or has_pending or not has_existing_spans:
                await _update_audit_stage(
                    db,
                    broker,
                    run_id,
                    "EXTRACT",
                    40,
                    "Extracting Tier 1-4 tables, schedules, KMZ geometry, and CAD dimensions...",
                )
                await run_package_extraction(
                    conn=conn,
                    project_id=project_id,
                    llm_client=llm_client,
                    settings=settings,
                    enable_cad_tile_sniper=enable_cad_tile_sniper,
                    clear_existing=True,
                )
            else:
                await _update_audit_stage(
                    db,
                    broker,
                    run_id,
                    "EXTRACT",
                    40,
                    "Reusing verified SQLite canonical extraction snapshot...",
                )

            await _update_audit_stage(
                db,
                broker,
                run_id,
                "VERIFY",
                70,
                "Running deterministic verification Suites A-E against IRC/MoRTH standards...",
            )
            candidates = await run_verification_engine(conn, project_id)

            await _update_audit_stage(
                db,
                broker,
                run_id,
                "DRAFT",
                85,
                f"Drafting scrutiny observations for {len(candidates)} candidate findings...",
                findings_count=len(candidates),
            )
            drafted = await draft_and_gate_findings(
                conn=conn,
                project_id=project_id,
                audit_run_id=run_id,
                candidates=candidates,
                llm_client=llm_client,
                settings=settings,
                enable_llm_drafting=True,
            )

            verified_count = sum(1 for f in drafted if f.provenance_verified == 1)
            await _update_audit_stage(
                db,
                broker,
                run_id,
                "GATE",
                95,
                f"Provenance Gate verified {verified_count}/{len(drafted)} findings.",
                findings_count=verified_count,
            )
            await persist_findings(conn, drafted)
            await conn.execute(
                "UPDATE projects SET updated_at = ? WHERE id = ?",
                (utc_now_iso(), project_id),
            )
            await conn.commit()

        await _update_audit_stage(
            db,
            broker,
            run_id,
            "COMPLETE",
            100,
            f"Verification complete: {verified_count} verified finding(s).",
            status_val="COMPLETED",
            findings_count=verified_count,
            tokens_in=llm_client.tracker.tokens_in,
            tokens_out=llm_client.tracker.tokens_out,
            cost_usd=llm_client.tracker.estimated_cost_usd,
            completed_at=utc_now_iso(),
        )
    except Exception as exc:
        safe_msg = f"{type(exc).__name__}: {str(exc)[:240]}"
        await _update_audit_stage(
            db,
            broker,
            run_id,
            "FAILED",
            100,
            "Audit pipeline failed.",
            status_val="FAILED",
            tokens_in=llm_client.tracker.tokens_in,
            tokens_out=llm_client.tracker.tokens_out,
            cost_usd=llm_client.tracker.estimated_cost_usd,
            completed_at=utc_now_iso(),
            error_message=safe_msg,
        )
    finally:
        broker.close_run(run_id)


@router.post(
    "/api/v1/projects/{project_id}/audit",
    response_model=TriggerAuditResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_audit(
    project_id: str,
    payload: TriggerAuditRequest,
    request: Request,
) -> TriggerAuditResponse:
    """Queue and launch background asynchronous verification pipeline for ``project_id``."""
    db = get_app_database(request)
    settings = get_app_settings(request)
    broker = get_audit_broker(request)
    llm_client = _build_llm_client(request, settings)

    async with db.connection() as conn:
        async with conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)) as cur:
            if await cur.fetchone() is None:
                raise AppError(404, "PROJECT_NOT_FOUND", f"Project '{project_id}' was not found.")

        async with conn.execute(
            """
            SELECT id FROM audit_runs
            WHERE project_id = ? AND status IN ('QUEUED', 'RUNNING')
            LIMIT 1
            """,
            (project_id,),
        ) as cur:
            if await cur.fetchone() is not None:
                raise AppError(
                    status_code=409,
                    code="AUDIT_IN_PROGRESS",
                    message="An audit run is already queued or running for this project.",
                )

        run_id = str(uuid.uuid4())
        await conn.execute(
            """
            INSERT INTO audit_runs (
                id, project_id, status, current_stage, progress_pct, started_at
            ) VALUES (?, ?, 'QUEUED', 'INGEST', 0, ?)
            """,
            (run_id, project_id, utc_now_iso()),
        )
        await conn.commit()

    if settings.is_serverless:
        await _execute_audit_pipeline(
            db=db,
            broker=broker,
            settings=settings,
            llm_client=llm_client,
            project_id=project_id,
            run_id=run_id,
            force_reextract=payload.force_reextract,
            enable_cad_tile_sniper=payload.enable_cad_tile_sniper,
        )
        final_status: str = "COMPLETED"
        async with db.connection() as conn:
            async with conn.execute(
                "SELECT status FROM audit_runs WHERE id = ?",
                (run_id,),
            ) as cur:
                st_row = await cur.fetchone()
            if st_row is not None:
                final_status = str(st_row["status"])
        return TriggerAuditResponse(audit_run_id=run_id, status=final_status)  # type: ignore[arg-type]

    task = asyncio.create_task(
        _execute_audit_pipeline(
            db=db,
            broker=broker,
            settings=settings,
            llm_client=llm_client,
            project_id=project_id,
            run_id=run_id,
            force_reextract=payload.force_reextract,
            enable_cad_tile_sniper=payload.enable_cad_tile_sniper,
        )
    )
    broker.tasks.add(task)
    task.add_done_callback(broker.tasks.discard)

    return TriggerAuditResponse(audit_run_id=run_id, status="QUEUED")


@router.get("/api/v1/audits/{run_id}/stream")
async def stream_audit_progress(run_id: str, request: Request) -> EventSourceResponse:
    """Stream live Server-Sent Events (SSE) progress updates for an audit run."""
    db = get_app_database(request)
    broker = get_audit_broker(request)

    async with db.connection() as conn:
        async with conn.execute("SELECT * FROM audit_runs WHERE id = ?", (run_id,)) as cur:
            run_row = await cur.fetchone()
        if run_row is None:
            raise AppError(404, "RUN_NOT_FOUND", f"Audit run '{run_id}' was not found.")

        status_val = str(run_row["status"])
        project_id = str(run_row["project_id"])
        async with conn.execute(
            "SELECT COUNT(*) AS cnt FROM findings "
            "WHERE audit_run_id = ? AND provenance_verified = 1",
            (run_id,),
        ) as cur:
            cnt_row = await cur.fetchone()
        verified_cnt = int(cnt_row["cnt"]) if cnt_row else 0

    async def _event_generator() -> AsyncIterator[dict[str, str]]:
        if status_val == "COMPLETED":
            ev = AuditStageEvent(
                stage="COMPLETE",
                progress_pct=100,
                message=f"Verification complete for project {project_id}.",
                findings_count=verified_cnt,
            )
            yield {"data": ev.model_dump_json()}
            return
        if status_val == "FAILED":
            ev = AuditStageEvent(
                stage="FAILED",
                progress_pct=100,
                message=str(run_row["error_message"] or "Audit pipeline failed."),
                findings_count=0,
            )
            yield {"data": ev.model_dump_json()}
            return

        queue = broker.subscribe(run_id)
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except TimeoutError:
                    # Re-check DB state in case background task finished between checks
                    async with db.connection() as poll_conn:
                        async with poll_conn.execute(
                            "SELECT status, current_stage, progress_pct, error_message "
                            "FROM audit_runs WHERE id = ?",
                            (run_id,),
                        ) as cur:
                            latest = await cur.fetchone()
                    if latest is not None and str(latest["status"]) in ("COMPLETED", "FAILED"):
                        term_stage = (
                            "COMPLETE" if str(latest["status"]) == "COMPLETED" else "FAILED"
                        )
                        term_ev = AuditStageEvent(
                            stage=term_stage,  # type: ignore[arg-type]
                            progress_pct=100,
                            message=str(latest["error_message"] or f"Audit {term_stage.lower()}."),
                            findings_count=verified_cnt,
                        )
                        yield {"data": term_ev.model_dump_json()}
                        break
                    continue

                if event is None:
                    break
                yield {"data": event.model_dump_json()}
                if event.stage in ("COMPLETE", "FAILED"):
                    break
        finally:
            broker.unsubscribe(run_id, queue)

    return EventSourceResponse(_event_generator())


@router.get("/api/v1/projects/{project_id}/findings", response_model=FindingsListResponse)
async def list_project_findings(
    project_id: str,
    request: Request,
    severity: SeverityType | None = None,
    suite: SuiteType | None = None,
    review_status: ReviewStatusType | None = None,
    provenance_verified: bool | None = None,
    q: str | None = None,
    audit_run_id: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
) -> FindingsListResponse:
    """Query filtered, paginated findings for a project's latest (or specified) audit run."""
    db = get_app_database(request)
    async with db.connection() as conn:
        async with conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)) as cur:
            if await cur.fetchone() is None:
                raise AppError(404, "PROJECT_NOT_FOUND", f"Project '{project_id}' was not found.")

        target_run_id = audit_run_id
        if target_run_id is None:
            comp_row = await fetch_latest_audit_row(conn, project_id, completed_only=True)
            if comp_row is not None:
                target_run_id = str(comp_row["id"])
            else:
                any_row = await fetch_latest_audit_row(conn, project_id, completed_only=False)
                target_run_id = str(any_row["id"]) if any_row is not None else None

        if target_run_id is None:
            return FindingsListResponse(total=0, items=[])

        clauses: list[str] = ["project_id = ?", "audit_run_id = ?"]
        params: list[Any] = [project_id, target_run_id]

        if severity is not None:
            clauses.append("severity = ?")
            params.append(severity)
        if suite is not None:
            clauses.append("suite = ?")
            params.append(suite)
        if review_status is not None:
            clauses.append("review_status = ?")
            params.append(review_status)
        if provenance_verified is not None:
            clauses.append("provenance_verified = ?")
            params.append(1 if provenance_verified else 0)
        if q is not None and q.strip():
            like = f"%{q.strip()}%"
            clauses.append(
                "(title LIKE ? OR rule_id LIKE ? "
                "OR observation_text LIKE ? OR irc_clause_ref LIKE ?)"
            )
            params.extend([like, like, like, like])

        where_sql = " AND ".join(clauses)
        async with conn.execute(
            f"SELECT COUNT(*) AS cnt FROM findings WHERE {where_sql}",
            params,
        ) as cur:
            tot_row = await cur.fetchone()
        total = int(tot_row["cnt"]) if tot_row is not None else 0

        offset = (page - 1) * page_size
        query_sql = f"""
            SELECT * FROM findings
            WHERE {where_sql}
            ORDER BY
                CASE severity
                    WHEN 'CRITICAL' THEN 0
                    WHEN 'MAJOR' THEN 1
                    WHEN 'MINOR' THEN 2
                    ELSE 3
                END ASC,
                COALESCE(chainage_m, -1) ASC,
                rule_id ASC
            LIMIT ? OFFSET ?
        """
        async with conn.execute(query_sql, [*params, page_size, offset]) as cur:
            rows = await cur.fetchall()

    return FindingsListResponse(total=total, items=[row_to_finding_dto(r) for r in rows])


def _extract_row_num(location_ref: str, cell_ref: str | None) -> int | None:
    if cell_ref:
        # e.g. "F4" or "A3:I3"
        m = _ROW_FROM_CELL_RE.search(cell_ref)
        if m:
            return int(m.group(1))
    if "!" in location_ref:
        tail = location_ref.rsplit("!", 1)[-1]
        m = _ROW_FROM_CELL_RE.search(tail)
        if m:
            return int(m.group(1))
    return None


@router.get("/api/v1/findings/{finding_id}/evidence", response_model=FindingEvidenceResponse)
async def get_finding_evidence(finding_id: str, request: Request) -> FindingEvidenceResponse:
    """Return linked provenance spans, on-demand PNG PDF crops, and Excel row snippets."""
    db = get_app_database(request)
    settings = get_app_settings(request)
    data_dir = settings.resolve_path(settings.data_dir)

    async with db.connection() as conn:
        async with conn.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)) as cur:
            f_row = await cur.fetchone()
        if f_row is None:
            raise AppError(404, "FINDING_NOT_FOUND", f"Finding '{finding_id}' was not found.")

        finding_dto = row_to_finding_dto(f_row)
        async with conn.execute(
            "SELECT source_dir FROM projects WHERE id = ?",
            (finding_dto.project_id,),
        ) as cur:
            proj_row = await cur.fetchone()
        source_dir = Path(str(proj_row["source_dir"])) if proj_row is not None else Path(".")

        prov_dtos: list[ProvenanceSpanDTO] = []
        crop_urls: list[str] = []
        excel_rows: list[list[str]] = []
        rendered_crops_seen: set[str] = set()

        if finding_dto.provenance_ids:
            placeholders = ",".join("?" for _ in finding_dto.provenance_ids)
            async with conn.execute(
                f"""
                SELECT p.*, m.file_name, m.rel_path, m.file_ext
                FROM provenance_spans p
                JOIN manifest_files m ON p.file_id = m.id
                WHERE p.id IN ({placeholders})
                """,
                finding_dto.provenance_ids,
            ) as cur:
                span_rows = await cur.fetchall()

            for sp in span_rows:
                prov_dtos.append(
                    ProvenanceSpanDTO(
                        id=str(sp["id"]),
                        project_id=str(sp["project_id"]),
                        file_id=str(sp["file_id"]),
                        file_name=str(sp["file_name"]),
                        location_ref=str(sp["location_ref"]),
                        page_num=int(sp["page_num"]) if sp["page_num"] is not None else None,
                        sheet_name=str(sp["sheet_name"]) if sp["sheet_name"] is not None else None,
                        cell_ref=str(sp["cell_ref"]) if sp["cell_ref"] is not None else None,
                        bbox_json=str(sp["bbox_json"]) if sp["bbox_json"] is not None else None,
                        raw_text=str(sp["raw_text"]),
                        numeric_value=(
                            float(sp["numeric_value"]) if sp["numeric_value"] is not None else None
                        ),
                    )
                )

                abs_file = (source_dir / str(sp["rel_path"])).resolve()
                file_ext = str(sp["file_ext"]).lower()

                if file_ext == ".pdf" and abs_file.exists():
                    page_num = resolve_pdf_page_num(sp["page_num"], sp["location_ref"])
                    if page_num is None:
                        continue
                    bbox_tuple: tuple[float, float, float, float] | None = None
                    if sp["bbox_json"]:
                        try:
                            b = json.loads(str(sp["bbox_json"]))
                            if isinstance(b, list) and len(b) == 4:
                                bbox_tuple = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
                        except Exception:
                            bbox_tuple = None
                    try:
                        crop = render_page_crop(
                            abs_file,
                            page_num=page_num,
                            project_id=finding_dto.project_id,
                            data_dir=data_dir,
                            dpi=150,
                            bbox=bbox_tuple,
                            file_tag=str(sp["file_id"]),
                        )
                        crop_url = (
                            f"/api/v1/artifacts/crops/{finding_dto.project_id}/"
                            f"{crop.file_path.name}"
                        )
                        if crop_url not in rendered_crops_seen:
                            rendered_crops_seen.add(crop_url)
                            crop_urls.append(crop_url)
                    except Exception:
                        pass

                elif (
                    file_ext in (".xlsx", ".xlsm")
                    and sp["sheet_name"] is not None
                    and abs_file.exists()
                    and not excel_rows
                ):
                    row_num = _extract_row_num(
                        str(sp["location_ref"]),
                        str(sp["cell_ref"]) if sp["cell_ref"] is not None else None,
                    )
                    if row_num is not None and row_num >= 1:
                        try:
                            excel_rows = extract_excel_context_rows(
                                abs_file,
                                sheet_name=str(sp["sheet_name"]),
                                row_num=row_num,
                                radius=3,
                            )
                        except Exception:
                            pass

    return FindingEvidenceResponse(
        finding=finding_dto,
        provenance=prov_dtos,
        crop_image_urls=crop_urls,
        excel_context_rows=excel_rows,
    )


def _interpolate_corridor_point(
    points: list[CorridorPointDTO],
    target_chainage_m: float,
) -> CorridorPointDTO:
    if target_chainage_m <= points[0].chainage_m:
        return points[0]
    if target_chainage_m >= points[-1].chainage_m:
        return points[-1]
    for idx in range(len(points) - 1):
        p0 = points[idx]
        p1 = points[idx + 1]
        if p0.chainage_m <= target_chainage_m <= p1.chainage_m:
            span = p1.chainage_m - p0.chainage_m
            if span <= 1e-6:
                return p0
            t = (target_chainage_m - p0.chainage_m) / span
            return CorridorPointDTO(
                x=round(p0.x + t * (p1.x - p0.x), 3),
                y=round(p0.y + t * (p1.y - p0.y), 3),
                z=round(p0.z + t * (p1.z - p0.z), 3),
                lat=p0.lat + t * (p1.lat - p0.lat),
                lon=p0.lon + t * (p1.lon - p0.lon),
                ele=p0.ele + t * (p1.ele - p0.ele),
                chainage_m=round(target_chainage_m, 3),
            )
    return points[-1]


@router.get("/api/v1/projects/{project_id}/corridor", response_model=CorridorResponse)
async def get_project_corridor(project_id: str, request: Request) -> CorridorResponse:
    """Return 3D ENU/geographic centerline points, TCS segments, and anomaly pins."""
    db = get_app_database(request)
    async with db.connection() as conn:
        async with conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)) as cur:
            if await cur.fetchone() is None:
                raise AppError(404, "PROJECT_NOT_FOUND", f"Project '{project_id}' was not found.")

        async with conn.execute(
            "SELECT geodesic_length_m, points_json FROM alignment_geometry WHERE project_id = ?",
            (project_id,),
        ) as cur:
            aln_row = await cur.fetchone()

        async with conn.execute(
            """
            SELECT id, tcs_type, start_ch_m, end_ch_m, length_m, carriageway_width_m, source_role
            FROM tcs_segments
            WHERE project_id = ?
            ORDER BY start_ch_m ASC
            """,
            (project_id,),
        ) as cur:
            tcs_rows = await cur.fetchall()

        tcs_dtos = [
            CorridorTcsSegmentDTO(
                id=str(r["id"]),
                tcs_type=str(r["tcs_type"]),
                start_ch_m=float(r["start_ch_m"]),
                end_ch_m=float(r["end_ch_m"]),
                length_m=float(r["length_m"]),
                carriageway_width_m=(
                    float(r["carriageway_width_m"])
                    if r["carriageway_width_m"] is not None
                    else None
                ),
                source_role=str(r["source_role"]),
            )
            for r in tcs_rows
        ]

        if aln_row is None:
            return CorridorResponse(
                has_alignment=False,
                geodesic_length_m=0.0,
                points=[],
                segments=[],
                tcs_segments=tcs_dtos,
                anomaly_pins=[],
            )

        raw_payload = json.loads(str(aln_row["points_json"]))
        if isinstance(raw_payload, dict):
            raw_points = raw_payload.get("points", [])
            raw_segments = raw_payload.get("segments", [])
        else:
            raw_points = raw_payload if isinstance(raw_payload, list) else []
            raw_segments = [raw_points] if raw_points else []

        points = [CorridorPointDTO(**pt) for pt in raw_points]
        segments = [[CorridorPointDTO(**pt) for pt in seg] for seg in raw_segments if seg]
        if not segments and points:
            segments = [points]
        geodesic_len = float(aln_row["geodesic_length_m"])

        async with conn.execute(
            """
            SELECT MIN(COALESCE(start_ch_m, hip_chainage_m)) AS min_ch
            FROM curves
            WHERE project_id = ? AND COALESCE(start_ch_m, hip_chainage_m) IS NOT NULL
            """,
            (project_id,),
        ) as cur:
            curve_min_row = await cur.fetchone()

        station_starts: list[float] = [s.start_ch_m for s in tcs_dtos if s.start_ch_m is not None]
        if curve_min_row is not None and curve_min_row["min_ch"] is not None:
            station_starts.append(float(curve_min_row["min_ch"]))
        min_station = min(station_starts) if station_starts else 0.0
        base_ch_m = (
            min_station if (geodesic_len > 0.0 and min_station > geodesic_len * 0.5) else 0.0
        )

        async with conn.execute(
            "SELECT existing_ch_m, design_ch_m FROM chainage_mapping WHERE project_id = ?",
            (project_id,),
        ) as cur:
            cmap_rows = await cur.fetchall()
        mapper = PiecewiseChainageMapper(
            [
                ChainageControlPoint(float(r["existing_ch_m"]), float(r["design_ch_m"]))
                for r in cmap_rows
            ]
        )

        comp_run = await fetch_latest_audit_row(conn, project_id, completed_only=True)
        pins: list[CorridorPinDTO] = []
        if comp_run is not None and points:
            async with conn.execute(
                """
                SELECT id, chainage_m, severity, suite, rule_id, title, irc_clause_ref
                FROM findings
                WHERE project_id = ? AND audit_run_id = ?
                  AND provenance_verified = 1 AND chainage_m IS NOT NULL
                ORDER BY chainage_m ASC
                """,
                (project_id, str(comp_run["id"])),
            ) as cur:
                f_rows = await cur.fetchall()

            for fr in f_rows:
                ch_m = float(fr["chainage_m"])
                # Project non-zero origin stationing (e.g. 116+670 .. 172+900) onto [0, len]
                plot_ch = ch_m - base_ch_m
                if not mapper.is_empty and (plot_ch < 0.0 or plot_ch > geodesic_len):
                    mapped = mapper.to_design(ch_m) - base_ch_m
                    if 0.0 <= mapped <= geodesic_len:
                        plot_ch = mapped
                pt = _interpolate_corridor_point(points, plot_ch)
                pins.append(
                    CorridorPinDTO(
                        finding_id=str(fr["id"]),
                        chainage_m=ch_m,
                        severity=fr["severity"],
                        suite=fr["suite"],
                        rule_id=str(fr["rule_id"]),
                        title=str(fr["title"]),
                        irc_clause_ref=str(fr["irc_clause_ref"]),
                        x=pt.x,
                        y=pt.y,
                        z=pt.z,
                        lat=pt.lat,
                        lon=pt.lon,
                    )
                )

    return CorridorResponse(
        has_alignment=True,
        geodesic_length_m=geodesic_len,
        start_chainage_m=base_ch_m,
        points=points,
        segments=segments,
        tcs_segments=tcs_dtos,
        anomaly_pins=pins,
    )


@router.get("/api/v1/artifacts/crops/{project_id}/{filename}")
async def serve_crop_artifact(
    project_id: str,
    filename: str,
    request: Request,
) -> FileResponse:
    """Safely serve generated PNG evidence crops for a project."""
    if not _SAFE_SEGMENT_RE.match(project_id) or not _SAFE_SEGMENT_RE.match(filename):
        raise AppError(400, "VALIDATION_ERROR", "Invalid crop path identifier.")
    if not filename.lower().endswith(".png"):
        raise AppError(400, "VALIDATION_ERROR", "Only PNG crop artifacts can be served.")

    settings = get_app_settings(request)
    crops_root = (settings.resolve_path(settings.data_dir) / "crops").resolve()
    target = (crops_root / project_id / filename).resolve()
    if not target.is_relative_to(crops_root) or not target.exists() or not target.is_file():
        raise AppError(404, "NOT_FOUND", "Requested crop artifact was not found.")

    return FileResponse(path=target, media_type="image/png")
