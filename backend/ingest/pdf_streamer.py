"""Streaming PyMuPDF / pdfplumber PDF extractor and size-bounded on-demand PNG cropper."""

from __future__ import annotations

import hashlib
import io
import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pdfplumber
import pymupdf as fitz
from PIL import Image

from backend.config import get_settings

MAX_PNG_CROP_BYTES: int = 20 * 1024 * 1024  # Strictly < 20 MB
MIN_RENDER_DPI: int = 36
MAX_VECTOR_DRAWINGS_FOR_TABLES: int = 2500
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


@dataclass(frozen=True, slots=True)
class PdfPageContent:
    """Extracted text, density flag, and tables for a single streamed PDF page."""

    page_num: int
    text: str
    char_count: int
    needs_vision: bool
    tables: list[list[list[str]]]


@dataclass(frozen=True, slots=True)
class CropResult:
    """Metadata for a persisted on-demand PNG crop stored under ``data_dir/crops/project_id``."""

    file_path: Path
    page_num: int
    width_px: int
    height_px: int
    dpi: int
    size_bytes: int


def _clean_pdfplumber_table(raw_table: list[list[str | None]]) -> list[list[str]]:
    cleaned_rows: list[list[str]] = []
    for row in raw_table:
        cleaned_row = [re.sub(r"\s+", " ", (cell or "").strip()) for cell in row]
        if any(cleaned_row):
            cleaned_rows.append(cleaned_row)
    return cleaned_rows


def _extract_single_page_tables(doc: Any, page_idx: int) -> list[list[list[str]]]:
    # Guard against O(N^2) pdfplumber stalls on dense vector CAD drawing plates
    if len(doc.load_page(page_idx).get_drawings()) > MAX_VECTOR_DRAWINGS_FOR_TABLES:
        return []

    single_doc: Any = fitz.open()  # type: ignore[no-untyped-call]
    try:
        single_doc.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
        pdf_bytes = single_doc.tobytes()
    finally:
        single_doc.close()

    tables: list[list[list[str]]] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdoc:
        if not pdoc.pages:
            return tables
        raw_tables = pdoc.pages[0].extract_tables() or []
        for raw_table in raw_tables:
            cleaned = _clean_pdfplumber_table(raw_table)
            if cleaned:
                tables.append(cleaned)
    return tables


def stream_pdf_pages(
    pdf_path: Path,
    page_numbers: Sequence[int] | None = None,
    extract_tables: bool = True,
    min_text_chars_per_page: int | None = None,
) -> Iterator[PdfPageContent]:
    """Stream vector text and per-page tables one page at a time without loading whole PDFs."""
    threshold = (
        min_text_chars_per_page
        if min_text_chars_per_page is not None
        else get_settings().pdf_min_text_chars_per_page
    )

    doc: Any
    with fitz.open(str(pdf_path)) as doc:  # type: ignore[no-untyped-call]
        total_pages = len(doc)
        target_indices: Sequence[int]
        if page_numbers is None:
            target_indices = range(total_pages)
        else:
            target_indices = [p - 1 for p in page_numbers if 1 <= p <= total_pages]

        for page_idx in target_indices:
            page = doc.load_page(page_idx)
            text = page.get_text("text")
            char_count = len(text.strip())
            needs_vision = char_count < threshold

            tables: list[list[list[str]]] = []
            if extract_tables and char_count > 0:
                tables = _extract_single_page_tables(doc, page_idx)

            yield PdfPageContent(
                page_num=page_idx + 1,
                text=text,
                char_count=char_count,
                needs_vision=needs_vision,
                tables=tables,
            )


def search_pdf_pages_for_terms(
    pdf_path: Path,
    query_terms: Sequence[str],
    max_matches: int = 10,
) -> list[int]:
    """Stream-search a PDF and return 1-based page numbers matching any query term."""
    normalized_terms = [t.strip().lower() for t in query_terms if t and t.strip()]
    if not normalized_terms or max_matches <= 0:
        return []

    matched_pages: list[int] = []
    doc: Any
    with fitz.open(str(pdf_path)) as doc:  # type: ignore[no-untyped-call]
        for page_idx in range(len(doc)):
            text_low = doc.load_page(page_idx).get_text("text").lower()
            if any(term in text_low for term in normalized_terms):
                matched_pages.append(page_idx + 1)
                if len(matched_pages) >= max_matches:
                    break
    return matched_pages


def _resolve_crop_output_path(
    data_dir: Path,
    project_id: str,
    pdf_path: Path,
    page_num: int,
    bbox: tuple[float, float, float, float] | None,
    file_tag: str | None,
) -> Path:
    if not _SAFE_ID_RE.match(project_id):
        raise ValueError(f"Unsafe project_id for crop directory: {project_id!r}")

    crops_root = (data_dir / "crops").resolve()
    project_dir = (crops_root / project_id).resolve()
    if not project_dir.is_relative_to(crops_root) or project_dir == crops_root:
        raise ValueError(f"Invalid crop directory traversal for project_id: {project_id!r}")

    project_dir.mkdir(parents=True, exist_ok=True)

    raw_stem = file_tag or pdf_path.stem
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_stem).strip("._-") or "document"
    suffix = ""
    if bbox is not None:
        bbox_sig = ",".join(f"{coord:.2f}" for coord in bbox)
        suffix = "_" + hashlib.sha256(bbox_sig.encode("utf-8")).hexdigest()[:10]

    out_path = (project_dir / f"{safe_stem}_p{page_num}{suffix}.png").resolve()
    if not out_path.is_relative_to(project_dir):
        raise ValueError("Crop output path escapes project crop directory")
    return out_path


def render_page_crop(
    pdf_path: Path,
    page_num: int,
    project_id: str,
    data_dir: Path | None = None,
    dpi: int = 200,
    bbox: tuple[float, float, float, float] | None = None,
    max_bytes: int = MAX_PNG_CROP_BYTES,
    file_tag: str | None = None,
) -> CropResult:
    """Render a PDF page or clip region to PNG (< 20 MB) inside ``data_dir/crops/project_id``."""
    if page_num < 1:
        raise ValueError(f"page_num must be >= 1, got {page_num}")
    if max_bytes <= 0 or max_bytes > MAX_PNG_CROP_BYTES:
        raise ValueError(f"max_bytes must be between 1 and {MAX_PNG_CROP_BYTES}, got {max_bytes}")

    cfg = get_settings()
    base_dir = data_dir if data_dir is not None else cfg.resolve_path(cfg.data_dir)
    resolved_data_dir = base_dir.resolve()
    out_path = _resolve_crop_output_path(
        resolved_data_dir,
        project_id,
        pdf_path,
        page_num,
        bbox,
        file_tag,
    )

    doc: Any
    with fitz.open(str(pdf_path)) as doc:  # type: ignore[no-untyped-call]
        if page_num > len(doc):
            raise IndexError(f"Requested page {page_num} exceeds document length {len(doc)}")
        page = doc.load_page(page_num - 1)
        clip = fitz.Rect(bbox) if bbox is not None else None  # type: ignore[no-untyped-call]

        current_dpi = max(MIN_RENDER_DPI, dpi)
        pix = page.get_pixmap(dpi=current_dpi, clip=clip, alpha=False)
        png_bytes = pix.tobytes("png")
        width_px = int(pix.width)
        height_px = int(pix.height)

        while len(png_bytes) >= max_bytes and current_dpi > MIN_RENDER_DPI:
            scale = math.sqrt((max_bytes * 0.80) / len(png_bytes))
            next_dpi = max(MIN_RENDER_DPI, min(current_dpi - 10, int(current_dpi * scale)))
            if next_dpi == current_dpi:
                next_dpi = max(MIN_RENDER_DPI, current_dpi - 10)
            current_dpi = next_dpi
            pix = page.get_pixmap(dpi=current_dpi, clip=clip, alpha=False)
            png_bytes = pix.tobytes("png")
            width_px = int(pix.width)
            height_px = int(pix.height)

    if len(png_bytes) >= max_bytes:
        with Image.open(io.BytesIO(png_bytes)) as img:
            current_img = img.copy()
            while (
                len(png_bytes) >= max_bytes
                and current_img.width > 64
                and current_img.height > 64
            ):
                new_size = (
                    max(64, int(current_img.width * 0.75)),
                    max(64, int(current_img.height * 0.75)),
                )
                current_img = current_img.resize(new_size, Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                current_img.save(buf, format="PNG", optimize=True)
                png_bytes = buf.getvalue()
                width_px, height_px = current_img.size

    if len(png_bytes) >= max_bytes:
        raise RuntimeError(f"Unable to compress PNG crop below {max_bytes} bytes")

    out_path.write_bytes(png_bytes)
    return CropResult(
        file_path=out_path,
        page_num=page_num,
        width_px=width_px,
        height_px=height_px,
        dpi=current_dpi,
        size_bytes=len(png_bytes),
    )
