"""Streaming DPR directory walker, SHA-256 hasher, artifact classifier, and PDF density scanner."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import openpyxl  # type: ignore[import-untyped]
import pymupdf as fitz
from pptx import Presentation

from backend.config import Settings, get_settings

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {".pdf", ".xlsx", ".xlsm", ".kmz", ".kml", ".pptx"}
)
LARGE_PDF_THRESHOLD_BYTES: int = 30 * 1024 * 1024
LARGE_CAD_SAMPLE_THRESHOLD_BYTES: int = 50 * 1024 * 1024
HASH_CHUNK_BYTES: int = 1048576
_IGNORED_FILENAMES: frozenset[str] = frozenset({".ds_store", "thumbs.db"})

ParseStatus = Literal["PENDING", "PARSED", "PARTIAL", "FAILED"]
TierLevel = Literal[1, 2, 3, 4]

_REVISION_RE = re.compile(
    r"(?:^|[\s_\-.(\[])(?P<tag>rev(?:ision)?\.?\s*[-_.]?\s*\d{1,3}|r\s*[-_.]?\s*\d{1,3})(?=$|[\s_\-.)\]])",
    re.IGNORECASE,
)

_CAD_PLAN_PROFILE_RE = re.compile(
    r"(?:plan\s*(?:&|and)?\s*profile|p\s*&\s*p|plan[_\-\s]+profile|alignment[_\-\s]+drg|alignment[_\-\s]+drawing)",
    re.IGNORECASE,
)
_CAD_ROAD_FURNITURE_RE = re.compile(
    r"(?:road\s*furniture|furniture|signage|road\s*marking)",
    re.IGNORECASE,
)
_TCS_RE = re.compile(r"(?:\btcs\b|typical\s*cross\s*section)", re.IGNORECASE)
_DRAWING_HINT_RE = re.compile(
    r"(?:\bdrg\b|\bdrawing\b|\bdrawings\b|\bplate\b|\bplates\b|\bcad\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ProfiledFile:
    """Metadata and extraction readiness snapshot for a discovered DPR file."""

    abs_path: Path
    rel_path: str
    file_name: str
    file_ext: str
    file_size_bytes: int
    sha256: str
    tier: TierLevel
    artifact_role: str
    revision_tag: str | None
    page_or_sheet_count: int
    scanned_page_count: int
    parse_status: ParseStatus


def clean_directory_path(raw: str) -> str:
    """Strip whitespace and surrounding single/double quotes (e.g. Windows Copy as path)."""
    cleaned = raw.strip()
    while len(cleaned) >= 2 and (
        (cleaned.startswith('"') and cleaned.endswith('"'))
        or (cleaned.startswith("'") and cleaned.endswith("'"))
    ):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def compute_sha256(file_path: Path, chunk_size: int = HASH_CHUNK_BYTES) -> str:
    """Compute SHA-256 hex digest using fixed-size streaming reads."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            hasher.update(chunk)
    return hasher.hexdigest()


def extract_revision_tag(name: str) -> str | None:
    """Extract normalized revision token (e.g. R0, R1, R02, R11, Rev 4) from a filename."""
    stem = Path(name).stem
    matches = list(_REVISION_RE.finditer(stem))
    if not matches:
        return None
    raw_tag = re.sub(r"\s+", " ", matches[-1].group("tag").strip())
    if raw_tag.lower().startswith("r") and not raw_tag.lower().startswith("rev"):
        compact = re.sub(r"[\s\-_.]+", "", raw_tag)
        return "R" + compact[1:]
    return raw_tag[0].upper() + raw_tag[1:]


def _match_pdf_role(text: str) -> str | None:
    normalized = text.replace("_", " ")
    if _CAD_PLAN_PROFILE_RE.search(normalized):
        return "PLAN_PROFILE_CAD"
    if _CAD_ROAD_FURNITURE_RE.search(normalized):
        return "ROAD_FURNITURE_CAD"
    if _TCS_RE.search(normalized):
        return "TCS_DRAWING" if _DRAWING_HINT_RE.search(normalized) else "TCS_SCHEDULE"

    schedule_checks: tuple[tuple[str, str], ...] = (
        (r"(?:^|[\W_])sch(?:edule)?[\W_]*a(?:$|[\W_])", "SCHEDULE_A"),
        (r"(?:^|[\W_])sch(?:edule)?[\W_]*b(?:$|[\W_])", "SCHEDULE_B"),
        (r"(?:^|[\W_])sch(?:edule)?[\W_]*c(?:$|[\W_])", "SCHEDULE_C"),
        (r"(?:^|[\W_])sch(?:edule)?[\W_]*d(?:$|[\W_])", "SCHEDULE_D"),
    )
    for pattern, role in schedule_checks:
        if re.search(pattern, normalized, re.IGNORECASE):
            return role

    if re.search(r"\bschedules\b", normalized, re.IGNORECASE):
        return "CONTRACT_SCHEDULES"
    if re.search(r"\b(?:pavement|crust)\b", normalized, re.IGNORECASE):
        return "PAVEMENT_DESIGN"
    if re.search(r"\b(?:traffic|axle\s*load|tvc|aadt)\b", normalized, re.IGNORECASE):
        return "TRAFFIC_SURVEY"
    if re.search(
        r"(?:draft\s*dpr|\bdpr\b|detailed\s*project\s*report|main\s*report|feasibility)",
        normalized,
        re.IGNORECASE,
    ):
        return "DRAFT_DPR"
    if _DRAWING_HINT_RE.search(normalized):
        return "CAD_DRAWING_OTHER"
    return None


def classify_artifact(
    file_name: str,
    rel_path: str,
    file_ext: str,
    file_size_bytes: int,
) -> tuple[TierLevel, str]:
    """Classify a DPR file into canonical Tier (1-4) and ``artifact_role``."""
    ext = file_ext.lower()
    combined = f"{file_name} {rel_path}".lower()

    if ext in {".xlsx", ".xlsm"}:
        if any(tok in combined for tok in ("curve", "geometry", "horizontal")):
            return (1, "CURVE_REPORT")
        if any(tok in combined for tok in ("cost", "estimate", "boq", "abstract", "bill")):
            return (1, "COST_ESTIMATE")
        return (1, "SPREADSHEET_OTHER")

    if ext in {".kmz", ".kml"}:
        return (1, "ALIGNMENT_KMZ")

    if ext == ".pptx":
        return (1, "APPRAISAL_PPT")

    is_large_pdf = file_size_bytes > LARGE_PDF_THRESHOLD_BYTES
    role = _match_pdf_role(file_name) or _match_pdf_role(rel_path)

    if role is None:
        role = "CAD_DRAWING_OTHER" if is_large_pdf else "TECHNICAL_REPORT_OTHER"

    if role == "TCS_SCHEDULE" and is_large_pdf:
        role = "TCS_DRAWING"

    if role in {"PLAN_PROFILE_CAD", "ROAD_FURNITURE_CAD", "TCS_DRAWING", "CAD_DRAWING_OTHER"} or (
        is_large_pdf
    ):
        return (4, role)

    if role in {
        "SCHEDULE_A",
        "SCHEDULE_B",
        "SCHEDULE_C",
        "SCHEDULE_D",
        "CONTRACT_SCHEDULES",
        "TCS_SCHEDULE",
    }:
        return (2, role)

    return (3, role)


def scan_pdf_density(pdf_path: Path, min_text_chars_per_page: int) -> tuple[int, int]:
    """Stream PDF page-by-page (or 5-page stratified sample >50 MB) to count scanned pages."""
    file_size = pdf_path.stat().st_size
    doc: Any
    with fitz.open(str(pdf_path)) as doc:  # type: ignore[no-untyped-call]
        total_pages = len(doc)
        if total_pages == 0:
            return 0, 0
        if file_size > LARGE_CAD_SAMPLE_THRESHOLD_BYTES:
            indices = sorted(
                {0, total_pages // 4, total_pages // 2, (3 * total_pages) // 4, total_pages - 1}
            )
            sampled_scanned = 0
            for idx in indices:
                page = doc.load_page(idx)
                text = page.get_text("text")
                if len(text.strip()) < min_text_chars_per_page:
                    sampled_scanned += 1
            scanned_pages = round((sampled_scanned / len(indices)) * total_pages)
            return total_pages, scanned_pages

        scanned_pages = 0
        for idx in range(total_pages):
            page = doc.load_page(idx)
            text = page.get_text("text")
            if len(text.strip()) < min_text_chars_per_page:
                scanned_pages += 1
        return total_pages, scanned_pages


def _inspect_structure_counts(
    file_path: Path,
    file_ext: str,
    min_text_chars_per_page: int,
) -> tuple[int, int, ParseStatus]:
    ext = file_ext.lower()
    try:
        if ext == ".pdf":
            total_pages, scanned_pages = scan_pdf_density(file_path, min_text_chars_per_page)
            return total_pages, scanned_pages, "PENDING"

        if ext in {".xlsx", ".xlsm"}:
            with zipfile.ZipFile(file_path, "r") as zf:
                if "xl/workbook.xml" in zf.namelist():
                    root = ET.fromstring(zf.read("xl/workbook.xml"))
                    sheet_count = sum(
                        1 for el in root.iter() if el.tag.endswith("}sheet") or el.tag == "sheet"
                    )
                    if sheet_count > 0:
                        return sheet_count, 0, "PENDING"
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            try:
                return len(wb.sheetnames), 0, "PENDING"
            finally:
                wb.close()

        if ext == ".pptx":
            with zipfile.ZipFile(file_path, "r") as zf:
                slide_count = sum(
                    1
                    for name in zf.namelist()
                    if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
                )
                if slide_count > 0:
                    return slide_count, 0, "PENDING"
            prs = Presentation(str(file_path))
            return len(prs.slides), 0, "PENDING"

        if ext == ".kmz":
            with zipfile.ZipFile(file_path, "r") as zf:
                kml_count = sum(1 for name in zf.namelist() if name.lower().endswith(".kml"))
            return (kml_count or 1), 0, ("PENDING" if kml_count > 0 else "FAILED")

        if ext == ".kml":
            return 1, 0, "PENDING"
    except Exception:
        return 0, 0, "FAILED"

    return 0, 0, "PENDING"


def iter_supported_files(root_dir: Path) -> Iterator[Path]:
    """Yield supported DPR files under ``root_dir`` sorted deterministically by relative path."""
    candidates: list[tuple[str, Path]] = []
    for candidate in root_dir.rglob("*"):
        if not candidate.is_file():
            continue
        rel_path = candidate.relative_to(root_dir)
        if any(part.startswith(".") for part in rel_path.parts):
            continue
        fname = candidate.name
        if fname.startswith("~$") or fname.lower() in _IGNORED_FILENAMES:
            continue
        if candidate.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        candidates.append((rel_path.as_posix(), candidate))
    candidates.sort(key=lambda item: item[0])
    for _, path in candidates:
        yield path


def profile_file(
    file_path: Path,
    root_dir: Path,
    settings: Settings | None = None,
) -> ProfiledFile:
    """Profile a single DPR artifact without loading heavy PDFs into memory."""
    cfg = settings or get_settings()
    resolved_file = file_path.resolve()
    resolved_root = root_dir.resolve()
    try:
        rel_path = resolved_file.relative_to(resolved_root).as_posix()
    except ValueError:
        rel_path = resolved_file.name

    file_name = resolved_file.name
    file_ext = resolved_file.suffix.lower()
    file_size_bytes = resolved_file.stat().st_size
    sha256 = compute_sha256(resolved_file)
    tier, artifact_role = classify_artifact(file_name, rel_path, file_ext, file_size_bytes)
    revision_tag = extract_revision_tag(file_name)
    page_or_sheet_count, scanned_page_count, parse_status = _inspect_structure_counts(
        resolved_file,
        file_ext,
        cfg.pdf_min_text_chars_per_page,
    )

    return ProfiledFile(
        abs_path=resolved_file,
        rel_path=rel_path,
        file_name=file_name,
        file_ext=file_ext,
        file_size_bytes=file_size_bytes,
        sha256=sha256,
        tier=tier,
        artifact_role=artifact_role,
        revision_tag=revision_tag,
        page_or_sheet_count=page_or_sheet_count,
        scanned_page_count=scanned_page_count,
        parse_status=parse_status,
    )


def profile_directory(
    root_dir: Path | str,
    settings: Settings | None = None,
) -> list[ProfiledFile]:
    """Walk ``root_dir`` and profile all supported DPR artifacts."""
    cleaned_root = clean_directory_path(str(root_dir))
    resolved_root = Path(cleaned_root).expanduser()
    if not cleaned_root or not resolved_root.exists() or not resolved_root.is_dir():
        raise ValueError(f"Directory does not exist or is not a directory: {root_dir}")
    cfg = settings or get_settings()
    paths = list(iter_supported_files(resolved_root))
    if not paths:
        return []
    if len(paths) == 1:
        return [profile_file(paths[0], resolved_root, cfg)]
    workers = min(8, len(paths))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda p: profile_file(p, resolved_root, cfg), paths))
