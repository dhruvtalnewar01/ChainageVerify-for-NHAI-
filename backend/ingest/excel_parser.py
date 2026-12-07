"""Dual-mode Excel parser for NHAI Curve Reports and BOQ / Cost Estimates."""

from __future__ import annotations

import itertools
import math
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import openpyxl  # type: ignore[import-untyped]
from openpyxl.utils import get_column_letter  # type: ignore[import-untyped]

from backend.ingest.chainage import (
    ChainageSystem,
    UnitHint,
    detect_chainage_system,
    parse_chainage,
)

_CURRENCY_PREFIX_RE = re.compile(r"(?i)\b(?:rs\b\.?|inr\b)|₹")
_INDIAN_NUM_RE = re.compile(r"^[+-]?(?:[\d,]*\.\d+|[\d,]+(?:\.\d+)?)$")
_DMS_RE = re.compile(
    r"^\s*(?P<deg>-?\d+(?:\.\d+)?)\s*[°d]\s*"
    r"(?:(?P<min>\d+(?:\.\d+)?)\s*['′m]\s*)?"
    r"(?:(?P<sec>\d+(?:\.\d+)?)\s*[\"″s]?\s*)?$",
    re.IGNORECASE,
)
_SUBTOTAL_FORMULA_RE = re.compile(
    r"^=\s*(?:SUM|SUBTOTAL|AGGREGATE|SUMIF|SUMIFS)\b",
    re.IGNORECASE,
)
_SUBTOTAL_TEXT_PATTERNS = (
    re.compile(r"\bsub[\s\-_]*total\b", re.IGNORECASE),
    re.compile(r"\bcarried\s*(?:over|forward)\b", re.IGNORECASE),
    re.compile(r"\bbrought\s*forward\b", re.IGNORECASE),
    re.compile(r"\b(?:c\s*/\s*[of]|b\s*/\s*f)\b", re.IGNORECASE),
    re.compile(r"\b(?:grand|bill|section|page|net|gross|abstract)\s+total\b", re.IGNORECASE),
    re.compile(r"^total\b(?:\s*(?:of|amount|cost|rs\.?|inr|\(|:|-|$))", re.IGNORECASE),
    re.compile(r"\btotal\s*(?:\([^)]*\))?\s*$", re.IGNORECASE),
)
_DESIGN_SPEED_IN_TEXT_RE = re.compile(
    r"(?:design\s*speed|speed)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*(?:kmph|km/h|kph)?",
    re.IGNORECASE,
)
_EMPTY_STRINGS = {"", "-", "--", "---", "n/a", "na", "nil", "null", "none"}
_EXCEL_ERROR_TOKENS = frozenset(
    {"#REF!", "#N/A", "#VALUE!", "#DIV/0!", "#NAME?", "#NUM!", "#NULL!", "#GETTING_DATA"}
)
_DIMENSION_UNIT_SUFFIX_RE = re.compile(
    r"\s*(?:km\s*/\s*h|kmph|kph|mtrs|mtr|mm|cm|m|%|deg|\(d\)|°)\s*$",
    re.IGNORECASE,
)
_CHAINAGE_TOKEN_IN_HDR_RE = re.compile(r"\d+\s*\+\s*\d+")


@dataclass(frozen=True, slots=True)
class ParsedProvenanceSpan:
    """Source-document coordinate span persisted into ``provenance_spans``."""

    id: str
    project_id: str
    file_id: str
    location_ref: str
    page_num: int | None
    sheet_name: str | None
    cell_ref: str | None
    bbox_json: str | None
    raw_text: str
    numeric_value: float | None


@dataclass(frozen=True, slots=True)
class ParsedCurve:
    """Normalized curve record matching the canonical ``curves`` schema."""

    id: str
    project_id: str
    curve_no: str | None
    chainage_system: ChainageSystem
    hip_chainage_m: float | None
    start_ch_m: float | None
    end_ch_m: float | None
    radius_m: float | None
    deflection_deg: float | None
    transition_len_m: float | None
    superelevation_pct: float | None
    extra_widening_m: float | None
    design_speed_kmph: float | None
    provenance_id: str


@dataclass(frozen=True, slots=True)
class ParsedBoqItem:
    """Normalized BOQ row matching the canonical ``boq_items`` schema."""

    id: str
    project_id: str
    sheet_name: str
    row_num: int
    item_code: str | None
    description: str
    normalized_desc: str
    unit: str | None
    quantity: float | None
    rate: float | None
    cached_amount: float | None
    formula_str: str | None
    is_subtotal: Literal[0, 1]
    provenance_id: str


@dataclass(frozen=True, slots=True)
class CurveParseResult:
    """Return payload for ``parse_curve_report``."""

    curves: list[ParsedCurve]
    provenance_spans: list[ParsedProvenanceSpan]


@dataclass(frozen=True, slots=True)
class BoqParseResult:
    """Return payload for ``parse_cost_estimate``."""

    boq_items: list[ParsedBoqItem]
    provenance_spans: list[ParsedProvenanceSpan]


def parse_indian_number(value: Any) -> float | None:
    """Parse Indian/international numeric & currency strings into a float.

    Handles:
        ``1,25,000.00``, ``12,34,567.89``, ``(1,250.00)``, ``Rs. 1,25,000/-``,
        ``₹ 45,000``, and Python numeric ints/floats. Rejects Excel error tokens.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None

    text = str(value).strip()
    if (
        text.lower() in _EMPTY_STRINGS
        or text.upper() in _EXCEL_ERROR_TOKENS
        or text.startswith("#")
    ):
        return None

    is_negative = False
    if text.startswith("(") and text.endswith(")"):
        is_negative = True
        text = text[1:-1].strip()

    text = _CURRENCY_PREFIX_RE.sub("", text)
    text = text.replace("/-", "").replace(" ", "")

    if text.startswith("(") and text.endswith(")"):
        is_negative = True
        text = text[1:-1].strip()

    if not text or not _INDIAN_NUM_RE.match(text):
        return None

    cleaned = text.replace(",", "")
    try:
        parsed = float(cleaned)
    except ValueError:
        return None

    if not math.isfinite(parsed):
        return None
    return -abs(parsed) if is_negative else parsed


def _parse_dimension_number(value: Any) -> float | None:
    """Parse engineering numeric strings with trailing units (e.g. '8696.348m', '100 km/h')."""
    direct = parse_indian_number(value)
    if direct is not None:
        return direct
    if value is None or isinstance(value, bool):
        return None
    text = _cell_to_text(value)
    if not text or text.upper() in _EXCEL_ERROR_TOKENS or text.startswith("#"):
        return None
    stripped = _DIMENSION_UNIT_SUFFIX_RE.sub("", text).strip()
    if stripped == text:
        return None
    return parse_indian_number(stripped)


def _normalize_description(description: str) -> str:
    lowered = re.sub(r"[^a-z0-9\s]", " ", description.lower())
    return " ".join(lowered.split())


def _parse_angle_deg(value: Any) -> float | None:
    num = _parse_dimension_number(value)
    if num is not None:
        return num
    if value is None:
        return None
    text = _cell_to_text(value)
    match = _DMS_RE.match(text)
    if not match:
        return None
    deg = float(match.group("deg"))
    minutes = float(match.group("min") or 0.0)
    seconds = float(match.group("sec") or 0.0)
    sign = -1.0 if deg < 0 else 1.0
    return sign * (abs(deg) + minutes / 60.0 + seconds / 3600.0)


def _parse_superelevation_pct(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    return _parse_dimension_number(value)


def _infer_unit_hint(header_text: str) -> UnitHint:
    low = header_text.lower()
    if re.search(r"\b(?:km|kms)\b|\(km\)", low):
        return "km"
    if re.search(r"\b(?:m|mtr|mtrs|meter|metre|meters|metres)\b|\(m\)", low):
        return "m"
    return "auto"


def _cell_to_text(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "text"):
        return str(getattr(value, "text", "") or "").strip()
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:g}"
    return str(value).strip()


def _extract_formula_str(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped.startswith("=") else None
    if hasattr(value, "text"):
        txt = str(getattr(value, "text", "") or "").strip()
        return txt if txt.startswith("=") else None
    return None


def _iter_sheet_rows_bounded(
    ws: Any,
    max_empty_streak: int = 100,
    max_rows: int = 20000,
) -> list[tuple[Any, ...]]:
    """Read worksheet rows with early termination on trailing formatted empty rows."""
    rows: list[tuple[Any, ...]] = []
    empty_streak = 0
    last_non_empty = 0
    for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if idx > max_rows:
            break
        rows.append(row)
        if any(_cell_to_text(c) != "" for c in row):
            empty_streak = 0
            last_non_empty = len(rows)
        else:
            empty_streak += 1
            if empty_streak >= max_empty_streak:
                break
    return rows[:last_non_empty]


def _is_subheader_candidate(row: tuple[Any, ...]) -> bool:
    has_text = False
    for cell in row:
        if cell is None:
            continue
        if isinstance(cell, (int, float)) and not isinstance(cell, bool):
            return False
        if _extract_formula_str(cell) is not None:
            return False
        txt = _cell_to_text(cell)
        if not txt:
            continue
        if _CHAINAGE_TOKEN_IN_HDR_RE.search(txt):
            return False
        has_text = True
    return has_text


def _flatten_header_pair(row_a: tuple[Any, ...], row_b: tuple[Any, ...]) -> list[str]:
    width = max(len(row_a), len(row_b))
    flattened: list[str] = []
    last_group = ""
    for col_i in range(width):
        a_txt = _cell_to_text(row_a[col_i]) if col_i < len(row_a) else ""
        b_txt = _cell_to_text(row_b[col_i]) if col_i < len(row_b) else ""
        if a_txt:
            last_group = a_txt
        elif b_txt and last_group:
            a_txt = last_group
        else:
            last_group = ""
        if a_txt and b_txt:
            flattened.append(f"{a_txt} {b_txt}")
        else:
            flattened.append(a_txt or b_txt)
    return flattened


def _cell_at(row: tuple[Any, ...], col_map: dict[str, int], field: str) -> Any:
    idx = col_map.get(field)
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def _map_curve_header_cells(
    cells: list[str],
) -> tuple[dict[str, int], dict[str, str]]:
    col_map: dict[str, int] = {}
    header_texts: dict[str, str] = {}
    for col_idx, text in enumerate(cells):
        if not text:
            continue
        low = re.sub(r"\s+", " ", text.lower())
        field: str | None = None
        if any(
            k in low
            for k in (
                "curve no",
                "curve id",
                "pi no",
                "sl. no",
                "sl no",
                "sr. no",
                "sr no",
            )
        ) or low in {"curve", "no.", "number"}:
            field = "curve_no"
        elif any(
            k in low
            for k in ("start ch", "start station", "from ch", "chainage from", "tc ch", "ts ch")
        ):
            field = "start_ch"
        elif any(
            k in low
            for k in ("end ch", "end station", "to ch", "chainage to", "ct ch", "st ch")
        ):
            field = "end_ch"
        elif any(k in low for k in ("hip", "apex", "pi chainage", "ip chainage", "chainage")):
            field = "hip_chainage"
        elif "hand of arc" in low or low == "hand":
            field = "hand_of_arc"
        elif (
            low in {"type", "curve type", "element type", "geometry type"}
            or low.endswith(" type")
        ):
            field = "curve_type"
        elif (
            "radius" in low and "minimum" not in low and "min " not in low and "table" not in low
        ) or low in {"r", "r (m)", "r(m)"}:
            field = "radius"
        elif any(k in low for k in ("deflection", "delta", "intersection angle")):
            field = "deflection"
        elif (
            any(k in low for k in ("transition", "spiral", "ls (", "ls("))
            and "minimum" not in low
            and "table" not in low
        ) or low == "ls":
            field = "transition_len"
        elif any(
            k in low
            for k in ("superelevation", "super elevation", "e (%)", "e(%)", "se (%)")
        ):
            field = "superelevation"
        elif "widening" in low or low in {"we", "we (m)", "we(m)"}:
            field = "extra_widening"
        elif "speed" in low:
            field = "design_speed"

        if field is not None and field not in col_map:
            col_map[field] = col_idx
            header_texts[field] = text
    return col_map, header_texts


def _detect_curve_headers(
    rows: list[tuple[Any, ...]],
) -> tuple[int, dict[str, int], dict[str, str]]:
    best_idx = -1
    best_map: dict[str, int] = {}
    best_headers: dict[str, str] = {}
    best_score = 0

    scan_rows = rows[:25]
    for row_idx, row in enumerate(scan_rows):
        single_cells = [_cell_to_text(c) for c in row]
        col_map, header_texts = _map_curve_header_cells(single_cells)
        score = len(col_map)
        has_core = "radius" in col_map and any(
            k in col_map for k in ("hip_chainage", "start_ch", "end_ch")
        )
        if has_core and score > best_score:
            best_score = score
            best_idx = row_idx
            best_map = col_map
            best_headers = header_texts

        if row_idx + 1 < len(scan_rows) and _is_subheader_candidate(scan_rows[row_idx + 1]):
            flat_cells = _flatten_header_pair(row, scan_rows[row_idx + 1])
            p_map, p_headers = _map_curve_header_cells(flat_cells)
            p_score = len(p_map)
            p_has_core = "radius" in p_map and any(
                k in p_map for k in ("hip_chainage", "start_ch", "end_ch")
            )
            if p_has_core and p_score > best_score:
                best_score = p_score
                best_idx = row_idx + 1
                best_map = p_map
                best_headers = p_headers

    return best_idx, best_map, best_headers


@dataclass(frozen=True, slots=True)
class _RawCurveRow:
    row_num: int
    curve_no: str | None
    curve_type: str | None
    hip_m: float | None
    start_m: float | None
    end_m: float | None
    radius_m: float | None
    deflection_deg: float | None
    transition_len_m: float | None
    superelevation_pct: float | None
    extra_widening_m: float | None
    design_speed_kmph: float | None
    raw_text: str


def _parse_curve_sheet(
    sheet_name: str,
    rows: list[tuple[Any, ...]],
    project_id: str,
    file_id: str,
) -> tuple[list[ParsedCurve], list[ParsedProvenanceSpan]]:
    header_idx, col_map, header_texts = _detect_curve_headers(rows)
    if header_idx < 0:
        return [], []

    preamble_text = " ".join(
        _cell_to_text(cell)
        for r in rows[: header_idx + 1]
        for cell in r
        if cell is not None
    )
    default_speed: float | None = None
    speed_match = _DESIGN_SPEED_IN_TEXT_RE.search(preamble_text)
    if speed_match:
        default_speed = float(speed_match.group(1))

    ch_header_context = " ".join(
        header_texts[k]
        for k in ("hip_chainage", "start_ch", "end_ch")
        if k in header_texts
    )
    chainage_system = detect_chainage_system(ch_header_context)
    if chainage_system == "unspecified":
        chainage_system = detect_chainage_system(preamble_text)

    hip_hint = _infer_unit_hint(header_texts.get("hip_chainage", ""))
    start_hint = _infer_unit_hint(header_texts.get("start_ch", ""))
    end_hint = _infer_unit_hint(header_texts.get("end_ch", ""))

    raw_rows: list[_RawCurveRow] = []
    for offset, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        non_empty = [_cell_to_text(c) for c in row if _cell_to_text(c)]
        if not non_empty:
            continue

        curve_no_raw = _cell_at(row, col_map, "curve_no")
        curve_no = _cell_to_text(curve_no_raw) or None
        if curve_no and any(
            tok in curve_no.lower() for tok in ("total", "note", "remarks", "legend")
        ):
            continue

        curve_type_raw = _cell_at(row, col_map, "curve_type")
        curve_type = _cell_to_text(curve_type_raw) or None
        if curve_type and curve_type.strip().lower() == "line":
            continue

        hip_m = parse_chainage(_cell_at(row, col_map, "hip_chainage"), unit_hint=hip_hint)
        start_m = parse_chainage(_cell_at(row, col_map, "start_ch"), unit_hint=start_hint)
        end_m = parse_chainage(_cell_at(row, col_map, "end_ch"), unit_hint=end_hint)
        radius_m = _parse_dimension_number(_cell_at(row, col_map, "radius"))
        transition_len_m = _parse_dimension_number(_cell_at(row, col_map, "transition_len"))

        if (
            hip_m is None
            and start_m is None
            and end_m is None
            and radius_m is None
            and transition_len_m is None
        ):
            continue

        deflection_deg = _parse_angle_deg(_cell_at(row, col_map, "deflection"))
        superelevation_pct = _parse_superelevation_pct(_cell_at(row, col_map, "superelevation"))
        extra_widening_m = _parse_dimension_number(_cell_at(row, col_map, "extra_widening"))
        speed_val = _parse_dimension_number(_cell_at(row, col_map, "design_speed"))
        design_speed_kmph = speed_val if speed_val is not None else default_speed

        raw_rows.append(
            _RawCurveRow(
                row_num=offset,
                curve_no=curve_no,
                curve_type=curve_type,
                hip_m=hip_m,
                start_m=start_m,
                end_m=end_m,
                radius_m=radius_m,
                deflection_deg=deflection_deg,
                transition_len_m=transition_len_m,
                superelevation_pct=superelevation_pct,
                extra_widening_m=extra_widening_m,
                design_speed_kmph=design_speed_kmph,
                raw_text=" | ".join(non_empty),
            )
        )

    clean_sheet = sheet_name.strip() or sheet_name
    sheet_curves: list[ParsedCurve] = []
    sheet_spans: list[ParsedProvenanceSpan] = []
    max_col = max(col_map.values()) + 1
    end_col_letter = get_column_letter(max_col)

    def _is_spiral_row(r: _RawCurveRow) -> bool:
        return bool(r.curve_type and "spiral" in r.curve_type.lower())

    idx = 0
    while idx < len(raw_rows):
        if idx + 2 < len(raw_rows):
            r0, r1, r2 = raw_rows[idx], raw_rows[idx + 1], raw_rows[idx + 2]
            if (
                _is_spiral_row(r0)
                and _is_spiral_row(r1)
                and _is_spiral_row(r2)
                and r0.radius_m is None
                and r1.radius_m is not None
                and r2.radius_m is None
            ):
                ls_candidates = [
                    x for x in (r0.transition_len_m, r2.transition_len_m) if x is not None
                ]
                combined_ls = min(ls_candidates) if ls_candidates else r1.transition_len_m
                deltas = [
                    d
                    for d in (r0.deflection_deg, r1.deflection_deg, r2.deflection_deg)
                    if d is not None
                ]
                combined_delta = round(sum(deltas), 4) if deltas else None
                combined_se = next(
                    (
                        x
                        for x in (
                            r1.superelevation_pct,
                            r0.superelevation_pct,
                            r2.superelevation_pct,
                        )
                        if x is not None
                    ),
                    None,
                )
                combined_ew = next(
                    (
                        x
                        for x in (r1.extra_widening_m, r0.extra_widening_m, r2.extra_widening_m)
                        if x is not None
                    ),
                    None,
                )
                combined_spd = next(
                    (
                        x
                        for x in (r1.design_speed_kmph, r0.design_speed_kmph, r2.design_speed_kmph)
                        if x is not None
                    ),
                    default_speed,
                )
                combined_curve_no = r1.curve_no or r0.curve_no or r2.curve_no
                # When r0/r1/r2 share the same Curve No (grouped multi-row block), span full
                # transition-to-transition limits. When rows have distinct Sr. No. entries
                # (e.g. 228=Entry Spiral, 229=Circular Arc, 230=Exit Spiral), bind strictly to r1's
                # own chainage with zero adjacent-row spillover.
                same_curve_id = bool(
                    r1.curve_no
                    and r0.curve_no
                    and r1.curve_no.strip().lower() == r0.curve_no.strip().lower()
                )
                if same_curve_id:
                    own_start = r0.start_m if r0.start_m is not None else r1.start_m
                    own_end = r2.end_m if r2.end_m is not None else r1.end_m
                else:
                    own_start = r1.start_m if r1.start_m is not None else r1.hip_m
                    own_end = r1.end_m if r1.end_m is not None else r1.hip_m
                prov_id = str(uuid.uuid4())
                combined_raw = (
                    f"{r1.raw_text} || Entry ({clean_sheet}!{r0.row_num}): {r0.raw_text} "
                    f"|| Exit ({clean_sheet}!{r2.row_num}): {r2.raw_text}"
                )
                sheet_spans.append(
                    ParsedProvenanceSpan(
                        id=prov_id,
                        project_id=project_id,
                        file_id=file_id,
                        location_ref=f"{clean_sheet}!{r1.row_num}",
                        page_num=None,
                        sheet_name=clean_sheet,
                        cell_ref=f"A{r0.row_num}:{end_col_letter}{r2.row_num}",
                        bbox_json=None,
                        raw_text=combined_raw,
                        numeric_value=r1.radius_m,
                    )
                )
                sheet_curves.append(
                    ParsedCurve(
                        id=str(uuid.uuid4()),
                        project_id=project_id,
                        curve_no=combined_curve_no,
                        chainage_system=chainage_system,
                        hip_chainage_m=r1.hip_m,
                        start_ch_m=own_start,
                        end_ch_m=own_end,
                        radius_m=r1.radius_m,
                        deflection_deg=combined_delta,
                        transition_len_m=combined_ls,
                        superelevation_pct=combined_se,
                        extra_widening_m=combined_ew,
                        design_speed_kmph=combined_spd,
                        provenance_id=prov_id,
                    )
                )
                idx += 3
                continue

        r = raw_rows[idx]
        idx += 1
        if r.hip_m is None and r.start_m is None and r.end_m is None and r.radius_m is None:
            continue

        prov_id = str(uuid.uuid4())
        sheet_spans.append(
            ParsedProvenanceSpan(
                id=prov_id,
                project_id=project_id,
                file_id=file_id,
                location_ref=f"{clean_sheet}!{r.row_num}",
                page_num=None,
                sheet_name=clean_sheet,
                cell_ref=f"A{r.row_num}:{end_col_letter}{r.row_num}",
                bbox_json=None,
                raw_text=r.raw_text,
                numeric_value=r.radius_m if r.radius_m is not None else r.hip_m,
            )
        )
        sheet_curves.append(
            ParsedCurve(
                id=str(uuid.uuid4()),
                project_id=project_id,
                curve_no=r.curve_no,
                chainage_system=chainage_system,
                hip_chainage_m=r.hip_m,
                start_ch_m=r.start_m,
                end_ch_m=r.end_m,
                radius_m=r.radius_m,
                deflection_deg=r.deflection_deg,
                transition_len_m=r.transition_len_m,
                superelevation_pct=r.superelevation_pct,
                extra_widening_m=r.extra_widening_m,
                design_speed_kmph=r.design_speed_kmph,
                provenance_id=prov_id,
            )
        )

    return sheet_curves, sheet_spans


def parse_curve_report(
    xlsx_path: Path,
    project_id: str,
    file_id: str,
) -> CurveParseResult:
    """Parse horizontal curve geometry rows and provenance spans from an Excel workbook."""
    curves: list[ParsedCurve] = []
    spans: list[ParsedProvenanceSpan] = []

    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        # Prefer primary horizontal report tabs (e.g. 'HCR ') before raw export / reference tabs
        ordered_names = sorted(
            wb.sheetnames,
            key=lambda name: (
                1 if ("data" in name.lower() or name.strip().lower().startswith("ref")) else 0
            ),
        )
        hcr_yielded = False
        seen_sigs: set[tuple[float | None, float | None, float | None, float | None]] = set()

        for sheet_name in ordered_names:
            norm_sheet = sheet_name.strip().lower()
            if hcr_yielded and (norm_sheet == "hcr data" or norm_sheet.startswith("ref")):
                continue

            ws = wb[sheet_name]
            rows = _iter_sheet_rows_bounded(ws, max_empty_streak=100, max_rows=20000)
            if not rows:
                continue

            sheet_curves, sheet_spans = _parse_curve_sheet(
                sheet_name, rows, project_id, file_id
            )
            if not sheet_curves:
                continue

            if norm_sheet == "hcr" or (
                "hcr" in norm_sheet and "data" not in norm_sheet
            ):
                hcr_yielded = True

            span_by_id = {sp.id: sp for sp in sheet_spans}
            for c in sheet_curves:
                sig = (
                    round(c.start_ch_m, 1) if c.start_ch_m is not None else None,
                    round(c.end_ch_m, 1) if c.end_ch_m is not None else None,
                    round(c.hip_chainage_m, 1) if c.hip_chainage_m is not None else None,
                    round(c.radius_m, 1) if c.radius_m is not None else None,
                )
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                curves.append(c)
                spans.append(span_by_id[c.provenance_id])
    finally:
        wb.close()

    return CurveParseResult(curves=curves, provenance_spans=spans)


def _amount_col_priority(low: str) -> int:
    has_cr = bool(re.search(r"\b(?:cr\.?|crore|crores)\b", low))
    has_lakh = bool(re.search(r"\b(?:lakh|lakhs|lac|lacs)\b", low))
    is_secondary = any(k in low for k in ("old", "diff", "difference", "per unit", "/unit"))
    if not is_secondary and not has_cr and not has_lakh and "amount" in low:
        return 0
    if not is_secondary and not has_cr and not has_lakh:
        return 1
    if not is_secondary and has_lakh:
        return 2
    if not is_secondary and has_cr:
        return 3
    return 4


def _map_boq_header_cells(
    cells: list[str],
) -> tuple[dict[str, int], dict[str, str]]:
    col_map: dict[str, int] = {}
    header_texts: dict[str, str] = {}
    amount_candidates: list[tuple[int, int, str]] = []
    has_authoritative_ref = False

    for col_idx, text in enumerate(cells):
        if not text:
            continue
        low = re.sub(r"\s+", " ", text.lower()).strip()
        field: str | None = None
        is_sor_ref = any(
            k in low
            for k in (
                "reference",
                "sor ref",
                "sor code",
                "item code",
                "boq ref",
                "morth ref",
                "spec ref",
            )
        ) or low.rstrip(".") in {"ref", "sor"}
        is_serial_col = any(
            k in low
            for k in (
                "item no",
                "sl. no",
                "sl no",
                "sr. no",
                "sr no",
                "morth",
            )
        ) or low in {"item", "sl.", "sr.", "no."}

        if is_sor_ref:
            # Prefer explicit SoR / Reference column over plain Sr. No. serial numbers
            col_map["item_code"] = col_idx
            header_texts["item_code"] = text
            has_authoritative_ref = True
            continue
        if is_serial_col:
            if not has_authoritative_ref and "item_code" not in col_map:
                col_map["item_code"] = col_idx
                header_texts["item_code"] = text
            continue
        elif any(
            k in low
            for k in (
                "description",
                "particulars",
                "item of work",
                "work item",
                "specification",
            )
        ):
            field = "description"
        elif low.rstrip(".") in {"unit", "uom", "units"} or low.startswith("unit "):
            field = "unit"
        elif any(k in low for k in ("qty", "quantity")):
            field = "quantity"
        elif "rate" in low and "in words" not in low:
            field = "rate"
        elif any(k in low for k in ("amount", "cost", "total")) and "in words" not in low:
            amount_candidates.append((_amount_col_priority(low), col_idx, text))
            continue

        if field is not None and field not in col_map:
            col_map[field] = col_idx
            header_texts[field] = text

    if amount_candidates:
        amount_candidates.sort(key=lambda item: (item[0], item[1]))
        _, best_amt_col, best_amt_text = amount_candidates[0]
        col_map["amount"] = best_amt_col
        header_texts["amount"] = best_amt_text

    return col_map, header_texts


def _detect_boq_headers(
    rows: list[tuple[Any, ...]],
) -> tuple[int, dict[str, int], dict[str, str]]:
    best_idx = -1
    best_map: dict[str, int] = {}
    best_headers: dict[str, str] = {}
    best_score = 0

    scan_rows = rows[:25]
    for row_idx, row in enumerate(scan_rows):
        single_cells = [_cell_to_text(c) for c in row]
        col_map, header_texts = _map_boq_header_cells(single_cells)
        has_desc = "description" in col_map
        has_measure = any(k in col_map for k in ("amount", "rate"))
        score = len(col_map)
        if has_desc and has_measure and score > best_score:
            best_score = score
            best_idx = row_idx
            best_map = col_map
            best_headers = header_texts

        if row_idx + 1 < len(scan_rows) and _is_subheader_candidate(scan_rows[row_idx + 1]):
            flat_cells = _flatten_header_pair(row, scan_rows[row_idx + 1])
            p_map, p_headers = _map_boq_header_cells(flat_cells)
            p_has_desc = "description" in p_map
            p_has_measure = any(k in p_map for k in ("amount", "rate"))
            p_score = len(p_map)
            if p_has_desc and p_has_measure and p_score > best_score:
                best_score = p_score
                best_idx = row_idx + 1
                best_map = p_map
                best_headers = p_headers

    return best_idx, best_map, best_headers


def _detect_currency_scale(col_header: str, preamble_text: str) -> float:
    low_h = re.sub(r"\s+", " ", col_header.lower())
    if low_h:
        if re.search(
            r"\b(?:rs\.?\s*(?:in\s*)?cr(?:ore)?s?|crores?|in\s+cr\.?)\b|\(\s*(?:rs\.?\s*)?cr\.?\s*\)",
            low_h,
        ):
            return 1e7
        if re.search(
            r"\b(?:rs\.?\s*(?:in\s*)?lakhs?|lakhs?|lacs?)\b|\(\s*(?:rs\.?\s*)?lakhs?\s*\)",
            low_h,
        ):
            return 1e5
        if re.search(r"\brs\.?\b|\binr\b|₹", low_h):
            return 1.0

    low_p = re.sub(r"\s+", " ", preamble_text.lower())
    if re.search(
        r"\b(?:rs\.?\s*(?:in\s*)?cr(?:ore)?s?|amount\s+(?:in\s+)?cr(?:ore)?s?|in\s+crores?)\b",
        low_p,
    ):
        return 1e7
    if re.search(
        r"\b(?:rs\.?\s*(?:in\s*)?lakhs?|amount\s+(?:in\s+)?lakhs?|in\s+lakhs?)\b",
        low_p,
    ):
        return 1e5
    return 1.0


def _is_column_index_guide_row(row: tuple[Any, ...]) -> bool:
    nums: list[int] = []
    for cell in row:
        if cell is None or _cell_to_text(cell) == "":
            continue
        if isinstance(cell, bool) or not isinstance(cell, (int, float)):
            return False
        if not float(cell).is_integer() or not (1 <= int(cell) <= 25):
            return False
        nums.append(int(cell))
    return len(nums) >= 4 and nums == sorted(nums)


def _is_subtotal_row(formula_str: str | None, row_texts: list[str]) -> Literal[0, 1]:
    if formula_str and _SUBTOTAL_FORMULA_RE.match(formula_str.strip()):
        return 1
    for text in row_texts:
        cleaned = re.sub(r"\s+", " ", text.strip())
        if not cleaned:
            continue
        if any(pattern.search(cleaned) for pattern in _SUBTOTAL_TEXT_PATTERNS):
            return 1
    return 0


_CELL_REF_FORMULA_RE = re.compile(
    r"^=\s*\+?\s*(?:'(?P<quoted_sheet>[^']+)'|(?P<sheet>[A-Za-z0-9_().\- ]+))!"
    r"\$?(?P<col>[A-Z]{1,3})\$?(?P<row>\d+)\s*$|^=\s*\+?\s*\$?(?P<local_col>[A-Z]{1,3})\$?(?P<local_row>\d+)\s*$",
    re.IGNORECASE,
)


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _resolve_cell_ref_text(
    raw_formula: str,
    current_sheet: str,
    wb_values: Any,
    value_rows_cache: dict[str, list[tuple[Any, ...]]],
    depth: int = 0,
) -> str | None:
    """Safely resolve simple ``='Sheet'!A1`` text formulas against cached values."""
    if depth > 2:
        return None
    m = _CELL_REF_FORMULA_RE.match(raw_formula.strip())
    if not m:
        return None
    target_sheet = (m.group("quoted_sheet") or m.group("sheet") or current_sheet).strip()
    col_str = m.group("col") or m.group("local_col")
    row_str = m.group("row") or m.group("local_row")
    if not col_str or not row_str or target_sheet not in wb_values.sheetnames:
        return None
    row_idx = int(row_str) - 1
    col_idx = _col_letters_to_index(col_str)
    if row_idx < 0 or col_idx < 0:
        return None
    if target_sheet not in value_rows_cache:
        value_rows_cache[target_sheet] = _iter_sheet_rows_bounded(
            wb_values[target_sheet], max_empty_streak=100, max_rows=20000
        )
    rows = value_rows_cache[target_sheet]
    if row_idx >= len(rows) or col_idx >= len(rows[row_idx]):
        return None
    resolved_val = rows[row_idx][col_idx]
    txt = _cell_to_text(resolved_val)
    if not txt or txt == "0" or txt.upper() in _EXCEL_ERROR_TOKENS or txt.startswith("#"):
        return None
    if txt.startswith("="):
        return _resolve_cell_ref_text(txt, target_sheet, wb_values, value_rows_cache, depth + 1)
    return txt


def parse_cost_estimate(
    xlsx_path: Path,
    project_id: str,
    file_id: str,
) -> BoqParseResult:
    """Parse BOQ / Cost Estimate Excel sheets in dual mode (formulas + cached values)."""
    boq_items: list[ParsedBoqItem] = []
    spans: list[ParsedProvenanceSpan] = []

    wb_formulas = openpyxl.load_workbook(xlsx_path, data_only=False, read_only=True)
    wb_values = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    value_rows_cache: dict[str, list[tuple[Any, ...]]] = {}
    try:
        for sheet_name in wb_formulas.sheetnames:
            ws_f = wb_formulas[sheet_name]
            ws_v = wb_values[sheet_name]

            formula_rows = _iter_sheet_rows_bounded(ws_f, max_empty_streak=100, max_rows=20000)
            value_rows = value_rows_cache.get(sheet_name)
            if value_rows is None:
                value_rows = _iter_sheet_rows_bounded(ws_v, max_empty_streak=100, max_rows=20000)
                value_rows_cache[sheet_name] = value_rows
            if not formula_rows:
                continue

            header_idx, col_map, header_texts = _detect_boq_headers(formula_rows)
            if header_idx < 0:
                continue

            preamble_text = " ".join(
                _cell_to_text(cell)
                for r in value_rows[: header_idx + 1]
                for cell in r
                if cell is not None
            )
            amount_scale = _detect_currency_scale(header_texts.get("amount", ""), preamble_text)
            rate_scale = (
                _detect_currency_scale(header_texts.get("rate", ""), preamble_text)
                if "rate" in col_map
                else 1.0
            )
            sheet_low = sheet_name.strip().lower()
            is_summary_sheet = (
                "recap" in sheet_low or "normative" in sheet_low
            ) and ("rate" not in col_map)

            paired_rows = list(
                itertools.zip_longest(
                    formula_rows[header_idx + 1 :],
                    value_rows[header_idx + 1 :],
                    fillvalue=(),
                )
            )

            for row_num, (f_row, v_row) in enumerate(paired_rows, start=header_idx + 2):
                f_texts = [_cell_to_text(c) for c in f_row]
                v_texts = [_cell_to_text(c) for c in v_row]
                if not any(f_texts) and not any(v_texts):
                    continue
                if _is_column_index_guide_row(v_row) or _is_column_index_guide_row(f_row):
                    continue

                raw_amt_formula = _cell_at(f_row, col_map, "amount")
                formula_str = _extract_formula_str(raw_amt_formula)

                raw_amt_cached = _cell_at(v_row, col_map, "amount")
                cached_amount = parse_indian_number(raw_amt_cached)
                if cached_amount is None and formula_str is None:
                    cached_amount = parse_indian_number(raw_amt_formula)
                if cached_amount is not None and amount_scale != 1.0:
                    cached_amount = round(cached_amount * amount_scale, 2)

                qty = parse_indian_number(_cell_at(v_row, col_map, "quantity"))
                if qty is None:
                    f_qty = _cell_at(f_row, col_map, "quantity")
                    if _extract_formula_str(f_qty) is None:
                        qty = parse_indian_number(f_qty)

                rate = parse_indian_number(_cell_at(v_row, col_map, "rate"))
                if rate is None:
                    f_rate = _cell_at(f_row, col_map, "rate")
                    if _extract_formula_str(f_rate) is None:
                        rate = parse_indian_number(f_rate)
                if rate is not None and rate_scale != 1.0:
                    rate = round(rate * rate_scale, 2)

                item_code_v = _cell_at(v_row, col_map, "item_code")
                item_code_f = _cell_at(f_row, col_map, "item_code")
                item_code_txt = _cell_to_text(item_code_v)
                if not item_code_txt and item_code_f is not None:
                    raw_code_f = _cell_to_text(item_code_f)
                    if raw_code_f.startswith("="):
                        item_code_txt = (
                            _resolve_cell_ref_text(
                                raw_code_f, sheet_name, wb_values, value_rows_cache
                            )
                            or ""
                        )
                    else:
                        item_code_txt = raw_code_f
                item_code = (
                    None
                    if not item_code_txt
                    or item_code_txt.startswith("=")
                    or item_code_txt.upper() in _EXCEL_ERROR_TOKENS
                    or item_code_txt.startswith("#")
                    else item_code_txt
                )

                desc_v = _cell_at(v_row, col_map, "description")
                desc_f = _cell_at(f_row, col_map, "description")
                description = _cell_to_text(desc_v)
                if not description and desc_f is not None:
                    raw_desc_f = _cell_to_text(desc_f)
                    if raw_desc_f.startswith("="):
                        description = (
                            _resolve_cell_ref_text(
                                raw_desc_f, sheet_name, wb_values, value_rows_cache
                            )
                            or ""
                        )
                    else:
                        description = raw_desc_f
                if description.startswith("="):
                    description = ""

                unit_v = _cell_at(v_row, col_map, "unit")
                unit_f = _cell_at(f_row, col_map, "unit")
                unit_txt = _cell_to_text(unit_v)
                if (not unit_txt or unit_txt == "0") and unit_f is not None:
                    raw_unit_f = _cell_to_text(unit_f)
                    if raw_unit_f.startswith("="):
                        unit_txt = (
                            _resolve_cell_ref_text(
                                raw_unit_f, sheet_name, wb_values, value_rows_cache
                            )
                            or ""
                        )
                    else:
                        unit_txt = raw_unit_f
                unit = (
                    None
                    if not unit_txt
                    or unit_txt == "0"
                    or unit_txt.startswith("=")
                    or unit_txt.upper() in _EXCEL_ERROR_TOKENS
                    or unit_txt.startswith("#")
                    else unit_txt
                )

                if qty is None and rate is None and cached_amount is None and formula_str is None:
                    continue

                row_text_candidates = [
                    t for t in (item_code or "", description, *(v_texts or f_texts)) if t
                ]
                is_subtotal: Literal[0, 1] = (
                    1 if is_summary_sheet else _is_subtotal_row(formula_str, row_text_candidates)
                )

                if not description:
                    if is_subtotal == 1 and (cached_amount is not None or formula_str is not None):
                        description = item_code or "Subtotal"
                    else:
                        continue

                target_col_idx = col_map.get("amount", col_map["description"]) + 1
                cell_ref = f"{get_column_letter(target_col_idx)}{row_num}"
                location_ref = f"{sheet_name}!{cell_ref}"

                merged_cells = [
                    v_texts[i] if i < len(v_texts) and v_texts[i] else f_texts[i]
                    for i in range(max(len(v_texts), len(f_texts)))
                ]
                span_parts = [part for part in merged_cells if part]
                if formula_str:
                    span_parts.append(f"formula={formula_str}")
                raw_text = " | ".join(span_parts) if span_parts else description

                prov_id = str(uuid.uuid4())
                spans.append(
                    ParsedProvenanceSpan(
                        id=prov_id,
                        project_id=project_id,
                        file_id=file_id,
                        location_ref=location_ref,
                        page_num=None,
                        sheet_name=sheet_name,
                        cell_ref=cell_ref,
                        bbox_json=None,
                        raw_text=raw_text,
                        numeric_value=cached_amount,
                    )
                )
                boq_items.append(
                    ParsedBoqItem(
                        id=str(uuid.uuid4()),
                        project_id=project_id,
                        sheet_name=sheet_name,
                        row_num=row_num,
                        item_code=item_code,
                        description=description,
                        normalized_desc=_normalize_description(description),
                        unit=unit,
                        quantity=qty,
                        rate=rate,
                        cached_amount=cached_amount,
                        formula_str=formula_str,
                        is_subtotal=is_subtotal,
                        provenance_id=prov_id,
                    )
                )
    finally:
        wb_formulas.close()
        wb_values.close()

    return BoqParseResult(boq_items=boq_items, provenance_spans=spans)


def extract_excel_context_rows(
    xlsx_path: Path,
    sheet_name: str,
    row_num: int,
    radius: int = 3,
) -> list[list[str]]:
    """Extract a contextual window of rows around ``row_num`` for Evidence Drawer display."""
    if row_num < 1 or radius < 0:
        raise ValueError("row_num must be >= 1 and radius must be >= 0")

    wb_values = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    wb_formulas = openpyxl.load_workbook(xlsx_path, data_only=False, read_only=True)
    try:
        target_sheet: str | None = None
        if sheet_name in wb_values.sheetnames:
            target_sheet = sheet_name
        else:
            req_clean = sheet_name.strip().lower()
            target_sheet = next(
                (s for s in wb_values.sheetnames if s.strip().lower() == req_clean),
                None,
            )
        if target_sheet is None:
            return []

        ws_v = wb_values[target_sheet]
        ws_f = wb_formulas[target_sheet]

        start_row = max(1, row_num - radius)
        end_row = row_num + radius

        v_slice = list(ws_v.iter_rows(min_row=start_row, max_row=end_row, values_only=True))
        f_slice = list(ws_f.iter_rows(min_row=start_row, max_row=end_row, values_only=True))

        rendered_rows: list[list[str]] = []
        max_non_empty_col = 0
        for v_row, f_row in itertools.zip_longest(v_slice, f_slice, fillvalue=()):
            row_strs: list[str] = []
            width = max(len(v_row), len(f_row))
            for col_i in range(width):
                v_val = v_row[col_i] if col_i < len(v_row) else None
                f_val = f_row[col_i] if col_i < len(f_row) else None
                text = _cell_to_text(v_val) if v_val is not None else _cell_to_text(f_val)
                row_strs.append(text)
                if text:
                    max_non_empty_col = max(max_non_empty_col, col_i + 1)
            rendered_rows.append(row_strs)

        return [row[:max_non_empty_col] for row in rendered_rows]
    finally:
        wb_values.close()
        wb_formulas.close()
