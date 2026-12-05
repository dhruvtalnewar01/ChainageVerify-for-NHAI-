"""Project intake (local folder & file upload), listing, manifest inspection, and deletion."""

from __future__ import annotations

import re
import shutil
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, Response, UploadFile, status

from backend.ingest.profiler import (
    SUPPORTED_EXTENSIONS,
    ProfiledFile,
    clean_directory_path,
    iter_supported_files,
    profile_directory,
)
from backend.models.api import (
    IngestLocalRequest,
    IrcStandardSetting,
    ManifestFileDTO,
    ManifestResponse,
    PathCheckRequest,
    PathCheckResponse,
    ProjectDetail,
    ProjectIngestResponse,
    ProjectsListResponse,
)
from backend.routes._helpers import (
    AppError,
    fetch_manifest_summary,
    fetch_project_detail,
    fetch_project_summary,
    get_app_database,
    get_app_settings,
    row_to_manifest_dto,
    utc_now_iso,
)

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

MAX_UPLOAD_TOTAL_BYTES: int = 2 * 1024 * 1024 * 1024  # 2 GiB local disk safety quota
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-\s]+")


async def _persist_project_and_manifest(
    request: Request,
    project_id: str,
    name: str,
    source_dir: Path,
    irc_standard: IrcStandardSetting,
    profiled: list[ProfiledFile],
) -> ProjectIngestResponse:
    db = get_app_database(request)
    now_iso = utc_now_iso()

    async with db.connection() as conn:
        await conn.execute(
            """
            INSERT INTO projects (
                id, name, source_dir, irc_standard, detected_irc_standard,
                terrain_class, created_at, updated_at
            ) VALUES (?, ?, ?, ?, NULL, 'UNKNOWN', ?, ?)
            """,
            (project_id, name.strip(), str(source_dir.resolve()), irc_standard, now_iso, now_iso),
        )

        file_dtos: list[ManifestFileDTO] = []
        for pf in profiled:
            fid = str(uuid.uuid4())
            await conn.execute(
                """
                INSERT INTO manifest_files (
                    id, project_id, rel_path, file_name, file_ext, file_size_bytes,
                    sha256, tier, artifact_role, revision_tag,
                    page_or_sheet_count, scanned_page_count, parse_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fid,
                    project_id,
                    pf.rel_path,
                    pf.file_name,
                    pf.file_ext,
                    pf.file_size_bytes,
                    pf.sha256,
                    int(pf.tier),
                    pf.artifact_role,
                    pf.revision_tag,
                    pf.page_or_sheet_count,
                    pf.scanned_page_count,
                    pf.parse_status,
                ),
            )
            file_dtos.append(
                ManifestFileDTO(
                    id=fid,
                    project_id=project_id,
                    rel_path=pf.rel_path,
                    file_name=pf.file_name,
                    file_ext=pf.file_ext,
                    file_size_bytes=pf.file_size_bytes,
                    sha256=pf.sha256,
                    tier=int(pf.tier),
                    artifact_role=pf.artifact_role,
                    revision_tag=pf.revision_tag,
                    page_or_sheet_count=pf.page_or_sheet_count,
                    scanned_page_count=pf.scanned_page_count,
                    parse_status=pf.parse_status,
                )
            )
        await conn.commit()
        detail = await fetch_project_detail(conn, project_id)

    return ProjectIngestResponse(project=detail, files=file_dtos)


@router.get("", response_model=ProjectsListResponse)
async def list_projects(request: Request) -> ProjectsListResponse:
    """Return all ingested DPR projects ordered by most recently updated."""
    db = get_app_database(request)
    async with db.connection() as conn:
        async with conn.execute("SELECT * FROM projects ORDER BY updated_at DESC") as cur:
            rows = await cur.fetchall()
        summaries = [await fetch_project_summary(conn, r) for r in rows]
    return ProjectsListResponse(projects=summaries)


@router.post("/check-path", response_model=PathCheckResponse)
async def check_directory_path(payload: PathCheckRequest) -> PathCheckResponse:
    """Fast dry-run directory check (file count, size, extensions; no SHA-256 or PDF parsing)."""
    cleaned = clean_directory_path(payload.directory_path)
    if not cleaned:
        return PathCheckResponse(
            valid=False,
            normalized_path="",
            file_count=0,
            total_size_bytes=0,
            supported_extensions={},
            message="Directory path cannot be empty.",
        )

    dir_path = Path(cleaned).expanduser()
    if not dir_path.exists() or not dir_path.is_dir():
        return PathCheckResponse(
            valid=False,
            normalized_path="",
            file_count=0,
            total_size_bytes=0,
            supported_extensions={},
            message="The specified directory does not exist or is not accessible.",
        )

    resolved = dir_path.resolve()
    ext_counts: dict[str, int] = {}
    total_size = 0
    file_count = 0
    for file_path in iter_supported_files(resolved):
        file_count += 1
        total_size += file_path.stat().st_size
        ext = file_path.suffix.lower()
        ext_counts[ext] = ext_counts.get(ext, 0) + 1

    if file_count == 0:
        return PathCheckResponse(
            valid=False,
            normalized_path="Selected DPR Folder",
            file_count=0,
            total_size_bytes=0,
            supported_extensions={},
            message=(
                "Directory contains no supported DPR files "
                "(.pdf, .xlsx, .xlsm, .kmz, .kml, .pptx)."
            ),
        )

    return PathCheckResponse(
        valid=True,
        normalized_path="Selected DPR Folder",
        file_count=file_count,
        total_size_bytes=total_size,
        supported_extensions=dict(sorted(ext_counts.items())),
        message=f"Found {file_count} supported DPR file(s).",
    )


@router.post(
    "/ingest-local",
    response_model=ProjectIngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_local_directory(
    payload: IngestLocalRequest,
    request: Request,
) -> ProjectIngestResponse:
    """Profile a local DPR directory and persist its project and file manifest."""
    settings = get_app_settings(request)
    cleaned_dir = clean_directory_path(payload.directory_path)
    dir_path = Path(cleaned_dir).expanduser() if cleaned_dir else Path("")
    if not cleaned_dir or not dir_path.exists() or not dir_path.is_dir():
        raise AppError(
            status_code=400,
            code="INVALID_DIRECTORY",
            message="The provided directory does not exist or is not accessible.",
        )

    has_any_files = any(
        p.is_file()
        and not any(part.startswith(".") for part in p.relative_to(dir_path).parts)
        and not p.name.startswith("~$")
        and p.name.lower() not in {".ds_store", "thumbs.db"}
        for p in dir_path.rglob("*")
    )
    if not has_any_files:
        raise AppError(
            status_code=400,
            code="INVALID_DIRECTORY",
            message="The provided DPR directory contains no files.",
        )

    profiled = profile_directory(dir_path, settings=settings)
    if not profiled:
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=(
                "Directory contains no supported DPR files (.pdf, .xlsx, .xlsm, .kmz, .kml, .pptx)."
            ),
        )

    project_id = str(uuid.uuid4())
    return await _persist_project_and_manifest(
        request=request,
        project_id=project_id,
        name=payload.name,
        source_dir=dir_path,
        irc_standard=payload.irc_standard,
        profiled=profiled,
    )


@router.post(
    "/ingest-upload",
    response_model=ProjectIngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_uploaded_files(
    request: Request,
    name: Annotated[str, Form(min_length=1, max_length=200)],
    files: Annotated[list[UploadFile], File()],
    irc_standard: Annotated[IrcStandardSetting, Form()] = "AUTO",
) -> ProjectIngestResponse:
    """Accept multipart DPR files, store under ``data_dir/uploads/{project_id}``, and profile."""
    settings = get_app_settings(request)
    project_id = str(uuid.uuid4())
    data_dir = settings.resolve_path(settings.data_dir)
    upload_dir = (data_dir / "uploads" / project_id).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    total_bytes = 0
    saved_count = 0

    try:
        for upload in files:
            raw_name = Path(upload.filename or "").name.strip()
            if not raw_name or raw_name.startswith(".") or raw_name.startswith("~$"):
                continue
            ext = Path(raw_name).suffix.lower()
            if ext not in SUPPORTED_EXTENSIONS:
                continue

            safe_name = _SAFE_FILENAME_RE.sub("_", raw_name).strip() or f"file_{saved_count}{ext}"
            dest_path = (upload_dir / safe_name).resolve()
            if not dest_path.is_relative_to(upload_dir):
                continue

            with dest_path.open("wb") as out_f:
                while True:
                    chunk = await upload.read(65536)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_UPLOAD_TOTAL_BYTES:
                        raise AppError(
                            status_code=413,
                            code="FILE_TOO_LARGE",
                            message="Uploaded DPR bundle exceeds 2 GiB disk quota.",
                        )
                    out_f.write(chunk)
            saved_count += 1

        if saved_count == 0:
            raise AppError(
                status_code=400,
                code="VALIDATION_ERROR",
                message="Zero valid supported DPR files were included in upload.",
            )

        profiled = profile_directory(upload_dir, settings=settings)
        if not profiled:
            raise AppError(
                status_code=422,
                code="VALIDATION_ERROR",
                message="Uploaded files could not be profiled as supported DPR artifacts.",
            )

        return await _persist_project_and_manifest(
            request=request,
            project_id=project_id,
            name=name,
            source_dir=upload_dir,
            irc_standard=irc_standard,
            profiled=profiled,
        )
    except Exception:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise


@router.get("/{project_id}", response_model=ProjectDetail)
async def get_project(project_id: str, request: Request) -> ProjectDetail:
    """Return full project detail including manifest counts, latest audit, and severity tally."""
    db = get_app_database(request)
    async with db.connection() as conn:
        return await fetch_project_detail(conn, project_id)


@router.get("/{project_id}/manifest", response_model=ManifestResponse)
async def get_project_manifest(project_id: str, request: Request) -> ManifestResponse:
    """Return profiled file manifest rows and summary metrics for ``project_id``."""
    db = get_app_database(request)
    async with db.connection() as conn:
        async with conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)) as cur:
            if await cur.fetchone() is None:
                raise AppError(404, "PROJECT_NOT_FOUND", f"Project '{project_id}' was not found.")

        summary = await fetch_manifest_summary(conn, project_id)
        async with conn.execute(
            """
            SELECT *
            FROM manifest_files
            WHERE project_id = ?
            ORDER BY tier ASC, file_name ASC
            """,
            (project_id,),
        ) as cur:
            rows = await cur.fetchall()
        files = [row_to_manifest_dto(r) for r in rows]

    return ManifestResponse(project_id=project_id, summary=summary, files=files)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: str, request: Request) -> Response:
    """Delete a project and cascade all SQLite artifacts unless an audit is currently running."""
    db = get_app_database(request)
    settings = get_app_settings(request)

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
            active = await cur.fetchone()
        if active is not None:
            raise AppError(
                status_code=409,
                code="AUDIT_IN_PROGRESS",
                message="Cannot delete project while a verification audit is running.",
            )

        await conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        await conn.commit()

    data_dir = settings.resolve_path(settings.data_dir)
    for sub in ("uploads", "crops"):
        target = (data_dir / sub / project_id).resolve()
        if target.exists() and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)

    return Response(status_code=status.HTTP_204_NO_CONTENT)
