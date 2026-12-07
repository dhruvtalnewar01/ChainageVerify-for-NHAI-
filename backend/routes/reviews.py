"""Officer disposition review updates and XLSX/PDF Scrutiny Matrix exports."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response

from backend.export.pdf_exporter import export_findings_pdf, resolve_pdf_page_num
from backend.export.xlsx_exporter import export_findings_xlsx
from backend.ingest.pdf_streamer import render_page_crop
from backend.models.api import ExportFormatType, FindingDetailDTO, UpdateReviewRequest
from backend.routes._helpers import (
    AppError,
    fetch_latest_audit_row,
    get_app_database,
    get_app_settings,
    row_to_finding_dto,
    utc_now_iso,
)

router = APIRouter(tags=["reviews"])


@router.patch("/api/v1/findings/{finding_id}/review", response_model=FindingDetailDTO)
async def update_finding_review(
    finding_id: str,
    payload: UpdateReviewRequest,
    request: Request,
) -> FindingDetailDTO:
    """Persist officer review disposition (ACCEPTED/OVERRIDDEN/NOT_APPLICABLE/PENDING)."""
    db = get_app_database(request)
    now_iso = utc_now_iso()
    officer_name = payload.officer_name.strip()
    if not officer_name:
        raise AppError(400, "VALIDATION_ERROR", "officer_name must not be empty.")

    async with db.connection() as conn:
        async with conn.execute("SELECT id FROM findings WHERE id = ?", (finding_id,)) as cur:
            if await cur.fetchone() is None:
                raise AppError(404, "FINDING_NOT_FOUND", f"Finding '{finding_id}' was not found.")

        await conn.execute(
            """
            UPDATE findings
            SET review_status = ?, officer_name = ?, officer_remark = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (
                payload.review_status,
                officer_name,
                payload.officer_remark.strip(),
                now_iso,
                finding_id,
            ),
        )
        await conn.commit()

        async with conn.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)) as cur:
            updated = await cur.fetchone()
        assert updated is not None
        return row_to_finding_dto(updated)


def _build_executive_export_stem(project_name: str | None, project_id: str) -> str:
    """Build a crisp executive export stem such as ``ChainageVerify_NH753B``."""
    raw_name = (project_name or "").strip()
    if raw_name:
        nh_match = re.search(r"\b(NH[-\s]*\d+[A-Za-z]?)\b", raw_name, re.IGNORECASE)
        if nh_match:
            code = re.sub(r"[-\s]+", "", nh_match.group(1)).upper()
            return f"ChainageVerify_{code}"
        slug = re.sub(r"[^A-Za-z0-9]+", "_", raw_name).strip("_")[:36]
        if slug:
            return f"ChainageVerify_{slug}"
    fallback = re.sub(r"[^A-Za-z0-9._-]", "_", project_id) or "project"
    return f"ChainageVerify_{fallback}"


@router.get("/api/v1/projects/{project_id}/export")
async def export_scrutiny_report(
    project_id: str,
    request: Request,
    format: Annotated[ExportFormatType, Query()] = "xlsx",
    include_unverified: Annotated[bool, Query()] = False,
) -> Response:
    """Generate and stream downloadable ``.xlsx`` or ``.pdf`` Technical Scrutiny Report."""
    db = get_app_database(request)
    settings = get_app_settings(request)
    data_dir = settings.resolve_path(settings.data_dir)

    async with db.connection() as conn:
        async with conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)) as cur:
            proj_row = await cur.fetchone()
        if proj_row is None:
            raise AppError(404, "PROJECT_NOT_FOUND", f"Project '{project_id}' was not found.")

        comp_row = await fetch_latest_audit_row(conn, project_id, completed_only=True)
        if comp_row is None:
            raise AppError(
                404,
                "NO_COMPLETED_AUDIT",
                f"No completed audit run exists yet for project '{project_id}'.",
            )

        audit_dict = dict(comp_row)
        proj_dict = dict(proj_row)

        async with conn.execute(
            """
            SELECT * FROM findings
            WHERE project_id = ? AND audit_run_id = ?
            ORDER BY
                CASE severity
                    WHEN 'CRITICAL' THEN 0
                    WHEN 'MAJOR' THEN 1
                    WHEN 'MINOR' THEN 2
                    ELSE 3
                END ASC,
                COALESCE(chainage_m, -1) ASC
            """,
            (project_id, str(comp_row["id"])),
        ) as cur:
            finding_rows = [dict(r) for r in await cur.fetchall()]

        async with conn.execute(
            """
            SELECT p.*, m.file_name, m.rel_path, m.file_ext
            FROM provenance_spans p
            JOIN manifest_files m ON p.file_id = m.id
            WHERE p.project_id = ?
            """,
            (project_id,),
        ) as cur:
            prov_rows = await cur.fetchall()

        async with conn.execute(
            """
            SELECT COALESCE(SUM(api_tokens_in), 0) AS tot_in,
                   COALESCE(SUM(api_tokens_out), 0) AS tot_out,
                   COALESCE(SUM(estimated_cost_usd), 0.0) AS tot_cost
            FROM audit_runs
            WHERE project_id = ? AND status = 'COMPLETED'
            """,
            (project_id,),
        ) as cur:
            tot_row = await cur.fetchone()

    provenance_by_id: dict[str, dict[str, Any]] = {str(r["id"]): dict(r) for r in prov_rows}

    inc_cost = float(audit_dict.get("estimated_cost_usd", 0.0))
    total_pkg_cost = (
        max(inc_cost, float(tot_row["tot_cost"])) if tot_row is not None else inc_cost
    )
    inc_in = int(audit_dict.get("api_tokens_in", 0))
    inc_out = int(audit_dict.get("api_tokens_out", 0))
    total_pkg_tokens = (
        (
            max(inc_in, int(tot_row["tot_in"])),
            max(inc_out, int(tot_row["tot_out"])),
        )
        if tot_row is not None
        else (inc_in, inc_out)
    )

    exec_stem = _build_executive_export_stem(
        str(proj_dict["name"]) if proj_dict.get("name") is not None else None,
        project_id,
    )

    if format == "xlsx":
        xlsx_bytes = export_findings_xlsx(
            project=proj_dict,
            audit_run=audit_dict,
            findings=finding_rows,
            provenance_by_id=provenance_by_id,
            include_unverified=include_unverified,
            total_package_cost_usd=total_pkg_cost,
            total_package_tokens=total_pkg_tokens,
        )
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{exec_stem}_Observation_Matrix.xlsx"'
                )
            },
        )

    # Render PNG crops on-demand (deduplicated per file_id+page_num, capped at top 35 findings)
    max_pdf_crop_findings = 35
    source_dir = Path(str(proj_dict["source_dir"]))
    crop_paths_by_finding: dict[str, list[Path]] = {}
    rendered_crop_cache: dict[tuple[str, int], Path | None] = {}
    cropped_findings_count = 0

    for f in finding_rows:
        if not include_unverified and int(f.get("provenance_verified", 0)) == 0:
            continue
        if cropped_findings_count >= max_pdf_crop_findings:
            break
        cropped_findings_count += 1
        fid = str(f["id"])
        try:
            prov_ids = json.loads(str(f.get("provenance_ids_json", "[]")))
        except Exception:
            prov_ids = []
        paths: list[Path] = []
        for pid in prov_ids:
            sp = provenance_by_id.get(str(pid))
            if sp is None:
                continue
            if str(sp.get("file_ext", "")).lower() == ".pdf":
                pg_num = resolve_pdf_page_num(sp.get("page_num"), sp.get("location_ref"))
                if pg_num is None or pg_num < 1:
                    continue
                file_tag = str(sp["file_id"])
                cache_key = (file_tag, pg_num)
                if cache_key not in rendered_crop_cache:
                    abs_pdf = (source_dir / str(sp["rel_path"])).resolve()
                    rendered_path: Path | None = None
                    if abs_pdf.exists():
                        try:
                            crop = render_page_crop(
                                abs_pdf,
                                page_num=pg_num,
                                project_id=project_id,
                                data_dir=data_dir,
                                dpi=120,
                                file_tag=file_tag,
                            )
                            rendered_path = crop.file_path
                        except Exception:
                            rendered_path = None
                    rendered_crop_cache[cache_key] = rendered_path
                cached_path = rendered_crop_cache[cache_key]
                if cached_path is not None and cached_path not in paths:
                    paths.append(cached_path)
        if paths:
            crop_paths_by_finding[fid] = paths

    pdf_bytes = export_findings_pdf(
        project=proj_dict,
        audit_run=audit_dict,
        findings=finding_rows,
        provenance_by_id=provenance_by_id,
        crop_paths_by_finding=crop_paths_by_finding,
        include_unverified=include_unverified,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{exec_stem}_Scrutiny_Report.pdf"'
            )
        },
    )
