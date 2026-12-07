"""PDF & CAD plate extractors combining OpenAI Responses API and deterministic fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import aiosqlite
import pymupdf as fitz

from backend.config import Settings, get_settings
from backend.ingest.chainage import (
    ChainageSystem,
    detect_chainage_system,
    parse_chainage,
    parse_chainage_interval,
)
from backend.ingest.excel_parser import (
    ParsedProvenanceSpan,
    parse_cost_estimate,
    parse_curve_report,
    parse_indian_number,
)
from backend.ingest.kmz_parser import parse_kmz_alignment
from backend.ingest.pdf_streamer import PdfPageContent, render_page_crop, stream_pdf_pages
from backend.ingest.pptx_parser import parse_appraisal_pptx
from backend.llm.client import LlmClient
from backend.models.extraction import (
    ChainageMappingExtraction,
    ChainageOffsetItem,
    PavementDesignExtraction,
    ScheduleDParamsExtraction,
    SpeedDeviationZoneItem,
    StructureItem,
    StructureScheduleExtraction,
    TcsPlateDimensionExtraction,
    TcsScheduleExtraction,
    TcsSegmentItem,
    TrafficSurveyExtraction,
)

MAX_CAD_PLATES_PER_FILE: int = 10
MAX_VISION_PAGES_PER_PDF: int = 12
MAX_DPR_PAGES_TO_EXTRACT: int = 36
MAX_PAGES_PER_LLM_CHUNK: int = 12
MAX_CHARS_PER_LLM_CHUNK: int = 28000

logger = logging.getLogger(__name__)
_TOC_DOT_LEADER_RE = re.compile(r"\.{4,}")
_NON_TCS_TABLE_CUE_RE = re.compile(
    r"\b(?:pavement\s+composition|overlay|median\s+drain|rcc\s+drain|lined\s+drain|"
    r"unlined\s+drain|crash\s+barrier|thrie[\s\-]?beam|junction|intersection|culvert|"
    r"minor\s+bridge|major\s+bridge|work\s+zone|retaining\s+wall|toe\s+wall|"
    r"breast\s+wall|deck\s+slab|service\s+road|slip\s+road|connecting\s+road|"
    r"separator\s+width|paved\s+carriageway\s+width|barricading)\b",
    re.I,
)
_NON_TCS_ROW_RE = re.compile(
    r"\b(?:median\s+drain|rcc\s+drain|lined\s+drain|unlined\s+drain|"
    r"crash\s+barrier|thrie[\s\-]?beam|retaining\s+wall|toe\s+wall|"
    r"breast\s+wall|barricading)\b",
    re.I,
)
_NON_TCS_SECTION_HEADING_RE = re.compile(
    r"(?:^|\n)\s*(?:"
    r"2\.(?:8|9)(?:\.\d+)?\b[^\n]*|"
    r"(?:3|4|6|7|8|9|10)(?:\.\d+)*\b[^\n]*|"
    r"5\.(?:4|5)(?:\.\d+)?\b[^\n]*|"
    r"(?:roadside\s+drainage|lined/?unlined|work\s+zone\s+traffic\s+management|"
    r"crash\s+barriers?|median\s+barriers?|realignment|bypass)"
    r")",
    re.I,
)
_TCS_SECTION_2_10_RE = re.compile(
    r"\b2\.10\b[^\n]{0,80}(?:typical\s+cross\s+section|tcs)|"
    r"\btypical\s+cross\s+section\s*\(\s*tcs\s*\)\s+of\s+the\s+project\s+highway",
    re.I,
)
_TCS_CODE_NORMALIZE_RE = re.compile(
    r"^\s*tcs[\s\-_]*0*(\d+)\s*(?:\(\s*([a-z]{1,2})\s*\)|([a-z]))?(?=$|[\s\-\(:;,./])",
    re.I,
)
_UNICODE_DASH_SPACED_RE = re.compile(r"[ \t]*[\u2013\u2014][ \t]*")
_TIER2_SCHEDULES = frozenset(
    {
        "SCHEDULE_A",
        "SCHEDULE_B",
        "SCHEDULE_C",
        "SCHEDULE_D",
        "CONTRACT_SCHEDULES",
        "TCS_SCHEDULE",
    }
)
_AUTHORITATIVE_TCS_ROLES = frozenset(
    {"TCS_SCHEDULE", "SCHEDULE_B", "CONTRACT_SCHEDULES", "TCS_DRAWING"}
)

_STRUCTURE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("BOX_CULVERT", re.compile(r"\bbox\s*culverts?\b", re.I)),
    ("PIPE_CULVERT", re.compile(r"\b(?:pipe|hpc)\s*culverts?\b", re.I)),
    ("SLAB_CULVERT", re.compile(r"\bslab\s*culverts?\b", re.I)),
    ("CULVERT", re.compile(r"\bculverts?\b", re.I)),
    ("MAJOR_BRIDGE", re.compile(r"\b(?:major\s*bridges?|mjbs?)\b", re.I)),
    ("MINOR_BRIDGE", re.compile(r"\b(?:minor\s*bridges?|mnbs?)\b", re.I)),
    ("LVUP", re.compile(r"\b(?:lvups?|svups?|light\s+vehicular\s+under\s*pass(?:es)?)\b", re.I)),
    ("VUP", re.compile(r"(?<!l)(?<!s)\b(?:vups?|vehicular\s+under\s*pass(?:es)?)\b", re.I)),
    ("ROB", re.compile(r"\b(?:robs?|rail(?:way)?\s+over\s+bridges?)\b", re.I)),
    ("RUB", re.compile(r"\b(?:rubs?|rail(?:way)?\s+under\s+bridges?)\b", re.I)),
    ("JUNCTION", re.compile(r"\b(?:junctions?|intersections?|interchanges?)\b", re.I)),
    ("BUS_SHELTER", re.compile(r"\bbus\s*shelters?\b", re.I)),
    ("BUS_BAY", re.compile(r"\bbus\s*bays?\b", re.I)),
    ("TRUCK_LAY_BYE", re.compile(r"\btruck\s*lay[\s\-]?byes?\b", re.I)),
    ("TOLL_PLAZA", re.compile(r"\btoll\s*plazas?\b", re.I)),
    ("DRAIN", re.compile(r"\b(?:lined\s+)?drains?\b", re.I)),
)

_CHAINAGE_TOKEN_RE = re.compile(
    r"(?:(?:km|ch(?:ainage)?)\.?\s*)?\d+\s*\+\s*\d+(?:\.\d+)?|"
    r"(?:km|ch(?:ainage)?)\.?\s*\d+(?:\.\d+)?",
    re.I,
)
_LENGTH_KM_RE = re.compile(
    r"(?:total\s+(?:project\s+|design\s+|highway\s+)?length|length\s+of\s+project)"
    r"\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*(km|kms|m|mtrs?)?",
    re.I,
)
_SPAN_RE = re.compile(r"(\d+\s*[xX×]\s*\d+(?:\.\d+)?\s*(?:m|mtr)?)", re.I)
_CLEARANCE_RE = re.compile(
    r"(?:vertical\s*clearance|clearance|v\.?\s*c\.?)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*m?",
    re.I,
)
_WIDTH_RE = re.compile(r"(?:width|overall\s*width)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*m", re.I)
_ACTION_RE = re.compile(
    r"\b(new\s*construction|reconstruction|reconstruct|widening|widen|retained|retain|repair|rehabilitation)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class ManifestFileRow:
    """Minimal manifest file record required during extraction."""

    id: str
    project_id: str
    rel_path: str
    file_name: str
    file_ext: str
    tier: int
    artifact_role: str
    abs_path: Path


@dataclass(slots=True)
class ExtractionStats:
    """Summary counters produced by full-package extraction."""

    parsed_files: int = 0
    partial_files: int = 0
    failed_files: int = 0
    spans_inserted: int = 0
    tcs_inserted: int = 0
    curves_inserted: int = 0
    structures_inserted: int = 0
    boq_inserted: int = 0


def sanitize_pdf_text(text: str) -> str:
    """Replace Unicode em/en dashes with ASCII ``' - '`` and strip surrounding whitespace."""
    if not text:
        return ""
    return _UNICODE_DASH_SPACED_RE.sub(" - ", text).strip()


def normalize_tcs_code(raw: str) -> str:
    """Normalize heterogeneous TCS labels (e.g. ``'TCS - 01'``, ``'TCS-07A'`` -> ``'TCS-1'``)."""
    cleaned = sanitize_pdf_text(raw)
    if not cleaned:
        return "TCS-Standard"
    m = _TCS_CODE_NORMALIZE_RE.match(cleaned)
    if m:
        num = int(m.group(1))
        suffix = (m.group(2) or m.group(3) or "").upper()
        return f"TCS-{num}{suffix}"
    if re.match(r"^tcs\b", cleaned, re.I):
        normalized = re.sub(r"^tcs[\s\-_]+", "TCS-", cleaned, flags=re.I)
        normalized = re.sub(r"\bTCS-0+(\d)", r"TCS-\1", normalized)
        return normalized
    return cleaned


def _sanitize_tcs_carriageway_width(
    tcs_type: str,
    cw_m: float | None,
    raw_text: str,
) -> float | None:
    """Prevent slip/service/connecting road widths (e.g. 5.5 m) from polluting main CW width."""
    if cw_m is None:
        return None
    if cw_m < 7.0:
        combined = f"{tcs_type} {raw_text}"
        if re.search(r"\b(?:service|slip|connecting)\s*roads?\b", combined, re.I) and not re.search(
            r"\bmain\s+carriageway\s*(?:width)?\s*[:=\-]?\s*\d",
            raw_text,
            re.I,
        ):
            return None
    return cw_m


def canonicalize_structure_type(raw_type: str) -> str:
    """Map heterogeneous structure labels into canonical NHAI engineering categories."""
    cleaned = raw_type.strip()
    for canonical, pattern in _STRUCTURE_PATTERNS:
        if pattern.search(cleaned):
            return canonical
    upper = re.sub(r"[^A-Z0-9]+", "_", cleaned.upper()).strip("_")
    return upper or "OTHER_STRUCTURE"


def _anchor_raw_text(candidate_raw: str, page_text: str) -> str:
    """Anchor an extracted snippet to a verbatim substring/line of ``page_text`` when available."""
    candidate = candidate_raw.strip()
    if not page_text.strip():
        return candidate or "[Vision Extracted Plate]"
    if candidate and candidate in page_text:
        return candidate

    norm_page = re.sub(r"\s+", " ", page_text)
    norm_cand = re.sub(r"\s+", " ", candidate)
    if norm_cand and norm_cand.lower() in norm_page.lower():
        idx = norm_page.lower().find(norm_cand.lower())
        return norm_page[idx : idx + len(norm_cand)]

    # Match the best line containing numbers/tokens from candidate
    tokens = [t for t in re.findall(r"[A-Za-z0-9+.\-]+", candidate) if len(t) >= 2]
    lines = [re.sub(r"\s+", " ", ln.strip()) for ln in page_text.splitlines() if ln.strip()]
    best_line = ""
    best_hits = 0
    for line in lines:
        low_line = line.lower()
        hits = sum(1 for tok in tokens if tok.lower() in low_line)
        if hits > best_hits:
            best_hits = hits
            best_line = line
    if best_line and best_hits >= 1:
        return best_line
    return candidate or (lines[0] if lines else page_text[:200].strip())


def _extract_metric_value(text: str, patterns: tuple[str, ...]) -> float | None:
    for pat in patterns:
        match = re.search(pat, text, re.I)
        if match:
            val = parse_indian_number(match.group(1))
            if val is not None:
                return val
    return None


def _detect_irc_mentions(text: str) -> tuple[bool, bool, bool]:
    """Return ``(mentions_84_or_4lane, mentions_73_or_2lane, is_4lane_upgradation)``."""
    flat = re.sub(r"\s+", " ", text or "")
    has_sp84 = bool(re.search(r"IRC\s*[:\-\s]*SP\s*[:\-\s]*84", flat, re.I))
    has_4lane = bool(
        re.search(
            r"\b(?:four[\s\-]?lan(?:e|ing)|4[\s\-]?lan(?:e|ing)|6[\s\-]?lan(?:e|ing))\b",
            flat,
            re.I,
        )
    )
    is_upgradation_to_4 = bool(
        re.search(
            r"(?:upgradation|widening|converting|conversion)[^.]{0,60}\b(?:to|into)\s*(?:four|4)[\s\-]?lan",
            flat,
            re.I,
        )
    )
    has_sp73 = bool(re.search(r"IRC\s*[:\-\s]*SP\s*[:\-\s]*73", flat, re.I))
    has_2lane = bool(re.search(r"\b(?:two[\s\-]?lan(?:e|ing)|2[\s\-]?lan(?:e|ing))\b", flat, re.I))
    return (
        (has_sp84 or has_4lane),
        (has_sp73 or (has_2lane and not is_upgradation_to_4)),
        is_upgradation_to_4,
    )


_CORRIDOR_SPAN_RE = re.compile(
    r"(?:design\s+)?ch(?:ainage)?\.?\s*(\d+\s*\+\s*\d+(?:\.\d+)?)\s*(?:to|[-–—])\s*"
    r"(?:design\s+)?ch(?:ainage)?\.?\s*(\d+\s*\+\s*\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_SPEED_DEV_LINE_RE = re.compile(
    r"^\s*\d+\s+(\d+\s*\+\s*\d+(?:\.\d+)?)\s+(\d+\s*\+\s*\d+(?:\.\d+)?)\s+"
    r"(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s*(?:km/h|kmph|kph)\b",
    re.IGNORECASE,
)
_DEVIATION_SECTION_RE = re.compile(
    r"\b(?:deviation\s+in\s+design\s+speed|annexure\s*[-–—]*\s*ii\b[^\n]{0,40}schedule[\s\-]*d)\b",
    re.IGNORECASE,
)


def _extract_speed_deviation_zones(page: PdfPageContent) -> list[SpeedDeviationZoneItem]:
    """Parse Schedule D Annexure-II speed deviation stretches from tables or lines."""
    text_flat = re.sub(r"\s+", " ", page.text or "")
    if not (
        _DEVIATION_SECTION_RE.search(text_flat)
        or ("speed (kmph)" in text_flat.lower() and "from (km)" in text_flat.lower())
    ):
        return []

    zones: list[SpeedDeviationZoneItem] = []
    seen: set[tuple[float, float, float]] = set()

    for t_idx, table in enumerate(page.tables, start=1):
        if len(table) < 2:
            continue
        hdr_rows, flat_headers, raw_hdr = _flatten_pdf_table_header(table, max_header_rows=2)
        hdr_low = raw_hdr.lower()
        if "speed" not in hdr_low and not any("km/h" in " ".join(r).lower() for r in table):
            continue
        col_map = _map_tcs_header_cells(flat_headers) if hdr_rows > 0 else {}
        from_col = col_map.get("from", 1)
        to_col = col_map.get("to", 2)
        len_col = next((i for i, h in enumerate(flat_headers) if "length" in h.lower()), 3)
        spd_col = next((i for i, h in enumerate(flat_headers) if "speed" in h.lower()), 4)

        for r_idx, row in enumerate(table[hdr_rows:], start=hdr_rows + 1):
            row_txt = sanitize_pdf_text(" | ".join(c for c in row if c))
            if not row_txt or "total" in row_txt.lower():
                continue
            if max(from_col, to_col, spd_col) >= len(row):
                continue
            s_raw = row[from_col].strip()
            e_raw = row[to_col].strip()
            s_m = parse_chainage(s_raw)
            e_m = parse_chainage(e_raw)
            spd_m = re.search(r"(\d+(?:\.\d+)?)", row[spd_col] or "")
            if s_m is None or e_m is None or e_m <= s_m or not spd_m:
                continue
            spd = float(spd_m.group(1))
            len_val = parse_indian_number(row[len_col]) if len_col < len(row) else None
            len_m = float(len_val) if len_val is not None else round(e_m - s_m, 3)
            sig = (round(s_m, 1), round(e_m, 1), round(spd, 1))
            if sig in seen:
                continue
            seen.add(sig)
            zones.append(
                SpeedDeviationZoneItem(
                    start_chainage_raw=s_raw,
                    end_chainage_raw=e_raw,
                    start_ch_m=s_m,
                    end_ch_m=e_m,
                    length_m=len_m,
                    speed_kmph=spd,
                    zone_label="Annexure-II Deviation in Design Speed",
                    source_location=f"Page {page.page_num} Table {t_idx} Row {r_idx}",
                    raw_text=row_txt,
                )
            )

    if not zones:
        for line in (page.text or "").splitlines():
            m = _SPEED_DEV_LINE_RE.match(line.strip())
            if not m:
                continue
            s_raw, e_raw = m.group(1).strip(), m.group(2).strip()
            s_m = parse_chainage(s_raw)
            e_m = parse_chainage(e_raw)
            if s_m is None or e_m is None or e_m <= s_m:
                continue
            len_m = float(m.group(3))
            spd = float(m.group(4))
            sig = (round(s_m, 1), round(e_m, 1), round(spd, 1))
            if sig not in seen:
                seen.add(sig)
                zones.append(
                    SpeedDeviationZoneItem(
                        start_chainage_raw=s_raw,
                        end_chainage_raw=e_raw,
                        start_ch_m=s_m,
                        end_ch_m=e_m,
                        length_m=len_m,
                        speed_kmph=spd,
                        zone_label="Annexure-II Deviation in Design Speed",
                        source_location=f"Page {page.page_num}",
                        raw_text=sanitize_pdf_text(line),
                    )
                )

    return zones


def extract_schedule_d_deterministic(page: PdfPageContent) -> ScheduleDParamsExtraction:
    """Deterministic extractor for Schedule D standards, terrain, speed, length & deviation."""
    text = page.text or ""
    flat = re.sub(r"\s+", " ", text)
    zones = _extract_speed_deviation_zones(page)

    mentions_84, mentions_73, is_4lane_upg = _detect_irc_mentions(flat)
    irc: Literal["IRC_SP_73_2018", "IRC_SP_84_2019"] | None = None
    if mentions_84 and mentions_73:
        # Four-laning Annexure / 4-lane upgradation overrides legacy 2-lane SP:73 typo
        irc = "IRC_SP_84_2019"
    elif mentions_84 or is_4lane_upg:
        irc = "IRC_SP_84_2019"
    elif mentions_73:
        irc = "IRC_SP_73_2018"

    terrain: Literal["PLAIN_ROLLING", "MOUNTAINOUS_STEEP", "UNKNOWN"] = "UNKNOWN"
    if re.search(r"\b(?:mountainous|steep|hilly)\b", flat, re.I):
        terrain = "MOUNTAINOUS_STEEP"
    elif re.search(r"\b(?:plain|rolling)\b", flat, re.I):
        terrain = "PLAIN_ROLLING"

    design_speed = _extract_metric_value(
        flat,
        (
            r"design\s*speed\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*(?:kmph|km/h|kph)?",
            r"ruling\s*speed\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*(?:kmph|km/h|kph)?",
        ),
    )

    length_km: float | None = None
    # Strip deviation table lines before matching project length so 24760 m is never misread
    non_dev_lines = [
        ln
        for ln in text.splitlines()
        if not re.search(r"total\s+length\s*\(\s*m\s*\)|deviation\s+in\s+design\s+speed", ln, re.I)
    ]
    non_dev_flat = re.sub(r"\s+", " ", "\n".join(non_dev_lines))
    if not zones:
        len_m = _LENGTH_KM_RE.search(non_dev_flat) or re.search(
            r"\blength\s*[:=\-]\s*(\d+(?:\.\d+)?)\s*(km|kms|m|mtrs?)\b",
            non_dev_flat,
            re.I,
        )
        if len_m:
            raw_val = float(len_m.group(1))
            unit = (len_m.group(2) or "km").lower()
            length_km = raw_val / 1000.0 if unit.startswith("m") else raw_val

    if length_km is None:
        span_m = _CORRIDOR_SPAN_RE.search(flat)
        if span_m:
            s_ch = parse_chainage(span_m.group(1))
            e_ch = parse_chainage(span_m.group(2))
            if s_ch is not None and e_ch is not None and e_ch > s_ch:
                length_km = round((e_ch - s_ch) / 1000.0, 3)

    return ScheduleDParamsExtraction(
        detected_irc_standard=irc,
        terrain_class=terrain,
        design_speed_kmph=design_speed,
        total_length_km=length_km,
        speed_deviation_zones=zones,
        source_location=f"Page {page.page_num}",
        raw_text=sanitize_pdf_text(flat[:400]),
    )


def _extract_pavement_from_single_table(
    table: list[list[str]],
) -> tuple[dict[str, float | None], str | None]:
    """Extract pavement metrics from either horizontal or vertical key-value PDF tables."""
    found: dict[str, float | None] = {
        "cbr_pct": None,
        "design_msa": None,
        "bc_mm": None,
        "dbm_mm": None,
        "wmm_mm": None,
        "gsb_mm": None,
        "pqc_mm": None,
        "dlc_mm": None,
    }
    if len(table) < 2:
        return found, None

    # 1. Check horizontal header format
    col_map: dict[str, int] = {}
    data_start = 1
    for h_idx in range(min(3, len(table) - 1)):
        for col_i, cell in enumerate(table[h_idx]):
            low = re.sub(r"\s+", " ", (cell or "").lower()).strip()
            if not low:
                continue
            if "cbr" in low and "cbr_pct" not in col_map:
                col_map["cbr_pct"] = col_i
                data_start = max(data_start, h_idx + 1)
            elif ("msa" in low or "design traffic" in low) and "design_msa" not in col_map:
                col_map["design_msa"] = col_i
                data_start = max(data_start, h_idx + 1)
            elif re.search(r"\bbc\b", low) and "bc_mm" not in col_map:
                col_map["bc_mm"] = col_i
                data_start = max(data_start, h_idx + 1)
            elif re.search(r"\bdbm\b", low) and "dbm_mm" not in col_map:
                col_map["dbm_mm"] = col_i
                data_start = max(data_start, h_idx + 1)
            elif re.search(r"\bwmm\b", low) and "wmm_mm" not in col_map:
                col_map["wmm_mm"] = col_i
                data_start = max(data_start, h_idx + 1)
            elif re.search(r"\bgsb\b", low) and "gsb_mm" not in col_map:
                col_map["gsb_mm"] = col_i
                data_start = max(data_start, h_idx + 1)
            elif re.search(r"\bpqc\b", low) and "pqc_mm" not in col_map:
                col_map["pqc_mm"] = col_i
                data_start = max(data_start, h_idx + 1)
            elif re.search(r"\bdlc\b", low) and "dlc_mm" not in col_map:
                col_map["dlc_mm"] = col_i
                data_start = max(data_start, h_idx + 1)

    layer_keys = ("bc_mm", "dbm_mm", "wmm_mm", "gsb_mm", "pqc_mm", "dlc_mm")
    if any(k in col_map for k in layer_keys):
        for row in table[data_start:]:
            row_vals: dict[str, float] = {}
            for key, col_i in col_map.items():
                if col_i < len(row):
                    raw_cell = (row[col_i] or "").strip().rstrip("%")
                    num = parse_indian_number(raw_cell)
                    if num is not None:
                        row_vals[key] = num
            if any(k in row_vals for k in layer_keys):
                for k, v in row_vals.items():
                    if found[k] is None:
                        found[k] = v
                break
        if any(found[k] is not None for k in layer_keys):
            p_type = (
                "RIGID"
                if (found["pqc_mm"] is not None or found["dlc_mm"] is not None)
                and found["dbm_mm"] is None
                and found["bc_mm"] is None
                else "FLEXIBLE"
            )
            return found, p_type

    # 2. Check vertical key-value format (e.g., Schedule B 5.3.1: Pavement Composition | Thickness)
    for row in table:
        non_empty = [c.strip() for c in row if c and c.strip()]
        if len(non_empty) < 2:
            continue
        label_low = non_empty[0].lower()
        val_m = re.search(r"(\d+(?:\.\d+)?)", non_empty[1])
        if not val_m:
            continue
        val = float(val_m.group(1))
        if re.search(r"\bbc\b|bituminous\s+concrete", label_low):
            found["bc_mm"] = val
        elif re.search(r"\bdbm\b|dense\s+bituminous", label_low):
            found["dbm_mm"] = val
        elif re.search(r"\bwmm\b|wet\s+mix", label_low):
            found["wmm_mm"] = val
        elif re.search(r"\bgsb\b|granular\s+sub", label_low):
            found["gsb_mm"] = val
        elif re.search(r"\bpqc\b|pavement\s+quality\s+concrete", label_low):
            found["pqc_mm"] = val
        elif re.search(r"\bdlc\b|dry\s+lean\s+concrete", label_low):
            found["dlc_mm"] = val

    if any(found[k] is not None for k in layer_keys):
        p_type = (
            "RIGID"
            if (found["pqc_mm"] is not None or found["dlc_mm"] is not None)
            and found["dbm_mm"] is None
            and found["bc_mm"] is None
            else "FLEXIBLE"
        )
        return found, p_type
    return found, None


def _extract_pavement_from_tables(
    tables: list[list[list[str]]],
) -> dict[str, float | None]:
    found: dict[str, float | None] = {
        "cbr_pct": None,
        "design_msa": None,
        "bc_mm": None,
        "dbm_mm": None,
        "wmm_mm": None,
        "gsb_mm": None,
        "pqc_mm": None,
        "dlc_mm": None,
    }
    for table in tables:
        t_vals, _ = _extract_pavement_from_single_table(table)
        for k, v in t_vals.items():
            if found[k] is None and v is not None:
                found[k] = v
    return found


def _extract_crust_layers_from_text(flat: str) -> dict[str, float | None]:
    """Match both ``40 mm BC`` CAD plates and ``BC: 40 mm`` specification tables cleanly."""
    return {
        "bc_mm": _extract_metric_value(
            flat,
            (
                r"\b(\d+(?:\.\d+)?)\s*mm\s+(?:thick\s+)?(?:reinforced\s+)?"
                r"(?:\bbc\b|bituminous\s*concrete)\b",
                r"(?:\bbc\b|bituminous\s*concrete)\s*[:=\-]\s*(\d+(?:\.\d+)?)\s*mm\b",
            ),
        ),
        "dbm_mm": _extract_metric_value(
            flat,
            (
                r"\b(\d+(?:\.\d+)?)\s*mm\s+(?:thick\s+)?(?:reinforced\s+)?"
                r"(?:\bdbm\b|dense\s*bituminous\s*macadam)\b",
                r"(?:\bdbm\b|dense\s*bituminous\s*macadam)\s*[:=\-]\s*(\d+(?:\.\d+)?)\s*mm\b",
            ),
        ),
        "wmm_mm": _extract_metric_value(
            flat,
            (
                r"\b(\d+(?:\.\d+)?)\s*mm\s+(?:thick\s+)?(?:reinforced\s+)?"
                r"(?:\bwmm\b|wet\s*mix\s*macadam)\b",
                r"(?:\bwmm\b|wet\s*mix\s*macadam)\s*[:=\-]\s*(\d+(?:\.\d+)?)\s*mm\b",
            ),
        ),
        "gsb_mm": _extract_metric_value(
            flat,
            (
                r"\b(\d+(?:\.\d+)?)\s*mm\s+(?:thick\s+)?(?:\bgsb\b|granular\s*sub[\s\-]*base)\b",
                r"(?:\bgsb\b|granular\s*sub[\s\-]*base)\s*[:=\-]\s*(\d+(?:\.\d+)?)\s*mm\b",
            ),
        ),
        "pqc_mm": _extract_metric_value(
            flat,
            (
                r"\b(\d+(?:\.\d+)?)\s*mm\s+(?:thick\s+)?(?:\bpqc\b|pavement\s*quality\s*concrete)\b",
                r"(?:\bpqc\b|pavement\s*quality\s*concrete)\s*[:=\-]\s*(\d+(?:\.\d+)?)\s*mm\b",
            ),
        ),
        "dlc_mm": _extract_metric_value(
            flat,
            (
                r"\b(\d+(?:\.\d+)?)\s*mm\s+(?:thick\s+)?(?:\bdlc\b|dry\s*lean\s*concrete)\b",
                r"(?:\bdlc\b|dry\s*lean\s*concrete)\s*[:=\-]\s*(\d+(?:\.\d+)?)\s*mm\b",
            ),
        ),
    }


def _match_pavement_table_caption(page_text: str, table: list[list[str]]) -> str:
    """Find the nearest preceding ``Table X-Y`` / clause caption in ``page_text`` for ``table``."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (page_text or "").splitlines() if ln.strip()]
    if not lines:
        return ""

    # Gather distinctive numeric cells from data rows (last rows first) + specific header tokens
    data_cells: list[str] = []
    for row in reversed(table[1:]):
        for c in row:
            tok = re.sub(r"\s+", " ", (c or "")).strip()
            if tok and re.search(r"\d", tok) and tok not in {"1.", "1", "2.", "2", "10.00%"}:
                if tok not in data_cells:
                    data_cells.append(tok)
    hdr_cells = [
        re.sub(r"\s+", " ", c).strip()
        for row in table[:4]
        for c in row
        if c and re.search(r"\b(?:PQC|DLC|DBM|WMM|CVPD|Reinforced)\b", c, re.I)
    ]
    probe_tokens = (data_cells[:3] + hdr_cells[:2]) or [
        re.sub(r"\s+", " ", c).strip()
        for row in table[:4]
        for c in row
        if c and len(c.strip()) >= 3
    ][:4]

    hit_idx: int | None = None
    for idx, ln in enumerate(lines):
        if any(re.search(rf"\b{re.escape(tok)}\b", ln, re.I) for tok in probe_tokens):
            hit_idx = idx
            break
    if hit_idx is None:
        return ""

    heading_re = re.compile(
        r"^(?:Table\s*\d+[\-\.]\d+|\d+\.\d+(?:\.\d+)?)\b",
        re.I,
    )
    fallback_re = re.compile(
        r"\b(?:Table\s*\d+[\-\.]\d+|5\.3\.\d|Main\s+Carriageway|"
        r"Service\s+Road|Slip\s+Road|Toll\s+Plaza)\b",
        re.I,
    )
    for back in range(hit_idx - 1, max(-1, hit_idx - 18), -1):
        cand = lines[back]
        if heading_re.search(cand):
            return cand
    for back in range(hit_idx - 1, max(-1, hit_idx - 10), -1):
        cand = lines[back]
        if fallback_re.search(cand):
            return cand
    return ""


def _infer_pavement_roadway_element(
    text: str,
    pqc_mm: float | None = None,
    *,
    is_flexible: bool = False,
) -> Literal["MCW", "SLIP_SERVICE_ROAD"]:
    """Classify pavement crust record as Main Carriageway (``MCW``) or ``SLIP_SERVICE_ROAD``."""
    low = (text or "").lower()
    if re.search(r"composition\s+for\s+service\s+road|\b5\.3\.4\b", low):
        return "SLIP_SERVICE_ROAD"
    if not is_flexible and re.search(r"table\s*9[\-\.]\s*4\b", low):
        return "SLIP_SERVICE_ROAD"
    if is_flexible and re.search(r"table\s*9[\-\.]\s*3\b", low) and "table 9-1" not in low:
        return "SLIP_SERVICE_ROAD"

    has_mcw = bool(re.search(r"\b(?:main\s+carriageway|mcw|tcs[\-\s]*13)\b", low))
    has_service = bool(re.search(r"\b(?:service\s+roads?|cross[\s\-]*roads?)\b", low))
    has_slip = bool(re.search(r"\bslip\s+roads?\b", low))

    if is_flexible:
        if has_service and not has_mcw and not has_slip:
            return "SLIP_SERVICE_ROAD"
        return "MCW"

    if (has_service or has_slip) and not has_mcw:
        return "SLIP_SERVICE_ROAD"
    if (has_service or has_slip) and pqc_mm is not None and 200.0 <= pqc_mm <= 255.0:
        return "SLIP_SERVICE_ROAD"
    return "MCW"


def _is_soil_cbr_lab_page(text: str) -> bool:
    """Return True when page is an existing OGL soil lab test table (not pavement crust)."""
    low = (text or "").lower()
    return (
        ("existing soil test results" in low or "sample id" in low)
        and "fsi" in low
        and "mdd" in low
        and "omc" in low
        and "table 9-" not in low
        and "crust composition" not in low
    )


def _is_service_road_pavement_page(text: str) -> bool:
    low = text.lower()
    if re.search(r"for\s+(?:the\s+)?service\s+road", low) and "main carriageway" not in low:
        return True
    if re.search(r"composition\s+for\s+service\s+road", low) and "main carriageway" not in low:
        return True
    return False


def extract_pavement_designs_deterministic(page: PdfPageContent) -> list[PavementDesignExtraction]:
    """Extract PavementDesignExtraction rows separated by type (Flexible/Rigid) & element."""
    raw_page_text = page.text or ""
    page_elem_default: Literal["MCW", "SLIP_SERVICE_ROAD"] = (
        "SLIP_SERVICE_ROAD" if _is_service_road_pavement_page(raw_page_text) else "MCW"
    )

    chunks = [raw_page_text]
    for table in page.tables:
        for row in table:
            chunks.append(" | ".join(c for c in row if c))
    flat = re.sub(r"\s+", " ", "\n".join(chunks))

    if not re.search(r"\b(?:pavement|crust|msa|cbr|dbm|wmm|gsb|pqc|dlc|bc)\b", flat, re.I):
        return []
    if _is_soil_cbr_lab_page(raw_page_text) and not page.tables:
        return []

    design_life = _extract_metric_value(
        flat,
        (
            r"design\s*(?:life|period)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*(?:years?|yrs?)?",
            r"(\d+(?:\.\d+)?)\s*(?:years?|yrs?)\s+design\s*(?:life|period)",
        ),
    )
    design_msa = _extract_metric_value(
        flat,
        (
            r"(?:design\s*(?:traffic|msa)|projected\s*msa|cumulative\s*msa)"
            r"\s*(?:is\s+considered\s+as|of\s+minimum|[:=\-])?\s*(\d+(?:\.\d+)?)\s*(?:msa)?",
            r"(\d+(?:\.\d+)?)\s*msa\b",
        ),
    )
    cbr_pct = _extract_metric_value(
        flat,
        (
            r"(?:subgrade\s*|design\s*)?cbr\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*%",
            r"design\s*cbr[^0-9]{0,40}?(\d+(?:\.\d+)?)\s*%",
        ),
    )

    results: list[PavementDesignExtraction] = []
    for table in page.tables:
        t_vals, t_type = _extract_pavement_from_single_table(table)
        if t_type is None:
            continue
        t_flat = " ".join(" ".join(c for c in r if c) for r in table).lower()
        caption = _match_pavement_table_caption(raw_page_text, table)
        ctx = f"{caption} {t_flat}".lower()
        # Skip Toll Plaza Weigh-Bridge or partial cross-page Toll Plaza GSB-only sub-tables
        if "toll plaza" in ctx or "5.3.3" in ctx or (
            t_vals["pqc_mm"] == 230.0 and "toll" in flat.lower() and "slip" not in flat.lower()
        ):
            continue
        if (
            t_vals["bc_mm"] is None
            and t_vals["dbm_mm"] is None
            and t_vals["wmm_mm"] is None
            and t_vals["pqc_mm"] is None
            and t_vals["dlc_mm"] is None
        ):
            continue

        row_elem = _infer_pavement_roadway_element(
            f"{caption} {t_flat}",
            pqc_mm=t_vals["pqc_mm"],
            is_flexible=(t_type == "FLEXIBLE"),
        )
        if page_elem_default == "SLIP_SERVICE_ROAD" and "main carriageway" not in ctx:
            row_elem = "SLIP_SERVICE_ROAD"

        t_raw = " ; ".join(
            " | ".join(c.strip() for c in r if c and c.strip())
            for r in table
            if any(c and c.strip() for c in r)
        )
        full_t_raw = f"{caption} | {t_raw}" if caption else (t_raw or flat)
        results.append(
            PavementDesignExtraction(
                pavement_type=t_type,
                roadway_element=row_elem,
                design_life_years=design_life,
                design_msa=t_vals["design_msa"] if t_vals["design_msa"] is not None else design_msa,
                cbr_pct=t_vals["cbr_pct"] if t_vals["cbr_pct"] is not None else cbr_pct,
                bc_mm=t_vals["bc_mm"],
                dbm_mm=t_vals["dbm_mm"],
                wmm_mm=t_vals["wmm_mm"],
                gsb_mm=t_vals["gsb_mm"],
                pqc_mm=t_vals["pqc_mm"],
                dlc_mm=t_vals["dlc_mm"],
                source_location=f"Page {page.page_num}",
                raw_text=sanitize_pdf_text(full_t_raw[:500]),
            )
        )

    if results:
        return results

    # Text fallback (handles CAD cross-section plates like TCS-1, TCS-7(B), TCS-13(A)/(B))
    txt_layers = _extract_crust_layers_from_text(flat)
    pqc_matches = [
        float(m_val)
        for m in re.finditer(
            r"\b(\d+(?:\.\d+)?)\s*mm\s+(?:thick\s+)?(?:\bpqc\b|pavement\s*quality\s*concrete)\b"
            r"|(?:\bpqc\b|pavement\s*quality\s*concrete)\s*[:=\-]\s*(\d+(?:\.\d+)?)\s*mm\b",
            flat,
            re.I,
        )
        for m_val in (m.group(1) or m.group(2),)
        if m_val and parse_indian_number(m_val) is not None
    ]
    unique_pqcs: list[float] = []
    for pv in pqc_matches:
        if pv not in unique_pqcs:
            unique_pqcs.append(pv)

    has_flex = txt_layers["dbm_mm"] is not None or txt_layers["bc_mm"] is not None
    has_rigid = bool(unique_pqcs) or txt_layers["dlc_mm"] is not None
    emitted: list[PavementDesignExtraction] = []

    if has_flex:
        flex_lines = [
            sanitize_pdf_text(ln)
            for ln in raw_page_text.splitlines()
            if re.search(r"\b(?:bc|dbm|wmm|gsb|subgrade|carriageway|tcs)\b", ln, re.I)
        ]
        flex_raw = " ; ".join(flex_lines[:8]) if flex_lines else flat[:400]
        emitted.append(
            PavementDesignExtraction(
                pavement_type="FLEXIBLE",
                roadway_element=page_elem_default,
                design_life_years=design_life,
                design_msa=design_msa,
                cbr_pct=cbr_pct,
                bc_mm=txt_layers["bc_mm"],
                dbm_mm=txt_layers["dbm_mm"],
                wmm_mm=txt_layers["wmm_mm"],
                gsb_mm=txt_layers["gsb_mm"],
                pqc_mm=None,
                dlc_mm=None,
                source_location=f"Page {page.page_num}",
                raw_text=sanitize_pdf_text(flex_raw[:500]),
            )
        )

    if has_rigid:
        pqc_iter: list[float | None] = (
            [float(v) for v in unique_pqcs] if unique_pqcs else [txt_layers["pqc_mm"]]
        )
        rigid_lines = [
            sanitize_pdf_text(ln)
            for ln in raw_page_text.splitlines()
            if re.search(
                r"\b(?:pqc|dlc|gsb|slip\s+road|service\s+road|carriageway|tcs)\b", ln, re.I
            )
        ]
        rigid_raw = " ; ".join(rigid_lines[:10]) if rigid_lines else flat[:400]
        for pqc_val in pqc_iter:
            elem = _infer_pavement_roadway_element(flat, pqc_mm=pqc_val)
            if page_elem_default == "SLIP_SERVICE_ROAD":
                elem = "SLIP_SERVICE_ROAD"
            emitted.append(
                PavementDesignExtraction(
                    pavement_type="RIGID",
                    roadway_element=elem,
                    design_life_years=design_life,
                    design_msa=design_msa,
                    cbr_pct=cbr_pct,
                    bc_mm=None,
                    dbm_mm=None,
                    wmm_mm=None,
                    gsb_mm=txt_layers["gsb_mm"],
                    pqc_mm=pqc_val,
                    dlc_mm=txt_layers["dlc_mm"],
                    source_location=f"Page {page.page_num}",
                    raw_text=sanitize_pdf_text(rigid_raw[:500]),
                )
            )

    if emitted:
        return emitted

    pavement_type = "UNSPECIFIED"
    if re.search(r"\bflexible\b", flat, re.I):
        pavement_type = "FLEXIBLE"
    elif re.search(r"\brigid\b", flat, re.I):
        pavement_type = "RIGID"

    if all(
        v is None
        for v in (
            design_life,
            design_msa,
            cbr_pct,
            txt_layers["bc_mm"],
            txt_layers["dbm_mm"],
            txt_layers["wmm_mm"],
            txt_layers["gsb_mm"],
            txt_layers["pqc_mm"],
            txt_layers["dlc_mm"],
        )
    ):
        return []

    return [
        PavementDesignExtraction(
            pavement_type=pavement_type,
            roadway_element=page_elem_default,
            design_life_years=design_life,
            design_msa=design_msa,
            cbr_pct=cbr_pct,
            bc_mm=txt_layers["bc_mm"],
            dbm_mm=txt_layers["dbm_mm"],
            wmm_mm=txt_layers["wmm_mm"],
            gsb_mm=txt_layers["gsb_mm"],
            pqc_mm=txt_layers["pqc_mm"],
            dlc_mm=txt_layers["dlc_mm"],
            source_location=f"Page {page.page_num}",
            raw_text=sanitize_pdf_text(flat[:400]),
        )
    ]


def extract_pavement_deterministic(page: PdfPageContent) -> PavementDesignExtraction | None:
    """Deterministic regex/table extractor for Pavement Design Report pages."""
    items = extract_pavement_designs_deterministic(page)
    return items[0] if items else None


def extract_schedule_b_pavement_deterministic(
    page: PdfPageContent,
) -> list[PavementDesignExtraction]:
    """Extract Schedule B Clause 5.2.2 (MSA) and 5.3.1 (crust thickness) mandates."""
    text = page.text or ""
    low = text.lower()
    if not any(
        cue in low
        for cue in ("5.2.2", "5.3", "minimum crust thickness", "design traffic of minimum")
    ):
        return []

    flat = re.sub(r"\s+", " ", text)
    msa_m = re.search(
        r"design\s+traffic\s+of\s+(?:minimum\s+)?(\d+(?:\.\d+)?)\s*msa",
        flat,
        re.I,
    )
    sb_msa = float(msa_m.group(1)) if msa_m else None

    extracted = extract_pavement_designs_deterministic(page)
    if sb_msa is not None:
        updated: list[PavementDesignExtraction] = []
        has_flex = False
        for item in extracted:
            if item.pavement_type == "FLEXIBLE":
                has_flex = True
                updated.append(
                    item.model_copy(
                        update={
                            "design_msa": (
                                item.design_msa if item.design_msa is not None else sb_msa
                            )
                        }
                    )
                )
            else:
                updated.append(item)
        if not has_flex and not updated:
            updated.append(
                PavementDesignExtraction(
                    pavement_type="FLEXIBLE",
                    design_msa=sb_msa,
                    source_location=f"Page {page.page_num}",
                    raw_text=sanitize_pdf_text(flat[:400]),
                )
            )
        return updated
    return extracted


def extract_traffic_deterministic(page: PdfPageContent) -> TrafficSurveyExtraction | None:
    """Deterministic regex/table extractor for Traffic Survey Report pages."""
    chunks = [page.text or ""]
    for table in page.tables:
        for row in table:
            chunks.append(" | ".join(row))
    flat = re.sub(r"\s+", " ", "\n".join(chunks))

    if not re.search(r"\b(?:traffic|msa|aadt|growth\s*rate|cbr|lane)\b", flat, re.I):
        return None

    design_life = _extract_metric_value(
        flat,
        (
            r"design\s*(?:life|period)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*(?:years?|yrs?)?",
            r"(\d+(?:\.\d+)?)\s*(?:years?|yrs?)\s+design\s*(?:life|period)",
        ),
    )
    cbr_pct = _extract_metric_value(
        flat,
        (r"(?:subgrade\s*|design\s*)?cbr\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*%?",),
    )
    projected_msa = _extract_metric_value(
        flat,
        (
            r"projected\s*(?:traffic|msa)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*(?:msa)?",
            r"(\d+(?:\.\d+)?)\s*msa\b(?!\s+(?:calculation|projection|table))",
        ),
    )
    design_msa = _extract_metric_value(
        flat,
        (r"design\s*(?:traffic|msa)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*(?:msa)?",),
    )

    # Check Cumulative MSA tables (e.g. Table 8-1 Year ... Total MSA | Cumulative MSA)
    if "cumulative msa" in flat.lower():
        year_cum_pairs: list[tuple[int, float]] = []
        for table in page.tables:
            for row in table:
                non_empty = [c.strip() for c in row if c and c.strip()]
                if len(non_empty) >= 3 and re.fullmatch(r"20\d{2}", non_empty[0]):
                    yr = int(non_empty[0])
                    cum_val = parse_indian_number(non_empty[-1])
                    if cum_val is not None and cum_val > 0:
                        year_cum_pairs.append((yr, cum_val))
        if year_cum_pairs:
            # Prefer 20-year horizon (~2047/2048) if present; ignore partial early/late sub-tables
            base_yr = year_cum_pairs[0][0]
            last_yr = year_cum_pairs[-1][0]
            target_20 = [val for yr, val in year_cum_pairs if yr - base_yr >= 19]
            if target_20:
                chosen_msa: float | None = target_20[0]
            elif 2046 <= last_yr <= 2050:
                chosen_msa = next(
                    (val for yr, val in year_cum_pairs if yr == 2047),
                    year_cum_pairs[-1][1],
                )
            elif last_yr < 2040 or base_yr >= 2050:
                chosen_msa = None
            else:
                chosen_msa = year_cum_pairs[-1][1]

            if chosen_msa is not None:
                if projected_msa is None:
                    projected_msa = chosen_msa
                if design_msa is None:
                    design_msa = chosen_msa

    if design_msa is None:
        design_msa = projected_msa
    if projected_msa is None:
        projected_msa = design_msa

    growth_rate = _extract_metric_value(
        flat,
        (r"growth\s*rate\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*%?",),
    )
    lane_match = re.search(
        r"\b([2468][\s\-]*lane(?:\s*(?:divided|with\s+paved\s+shoulders?))?)\b",
        flat,
        re.I,
    )
    lane_cfg = lane_match.group(1) if lane_match else None

    if all(v is None for v in (design_life, cbr_pct, projected_msa, design_msa, growth_rate)):
        return None

    return TrafficSurveyExtraction(
        design_life_years=design_life,
        cbr_pct=cbr_pct,
        projected_msa=projected_msa,
        design_msa=design_msa,
        growth_rate_pct=growth_rate,
        traffic_lane_config=lane_cfg,
        source_location=f"Page {page.page_num}",
        raw_text=sanitize_pdf_text(flat[:400]),
    )


def extract_chainage_mapping_deterministic(page: PdfPageContent) -> ChainageMappingExtraction:
    """Deterministic extractor for existing-to-design chainage tie-point tables."""
    items: list[ChainageOffsetItem] = []

    for t_idx, table in enumerate(page.tables, start=1):
        if len(table) < 2:
            continue
        ex_col = -1
        des_col = -1
        for col_i, cell in enumerate(table[0]):
            low = cell.lower()
            if ex_col < 0 and any(k in low for k in ("existing", "ex.", "old")):
                ex_col = col_i
            if des_col < 0 and any(k in low for k in ("design", "proposed", "des.")):
                des_col = col_i
        if ex_col < 0 or des_col < 0:
            continue
        for r_idx, row in enumerate(table[1:], start=2):
            if ex_col >= len(row) or des_col >= len(row):
                continue
            ex_raw = row[ex_col].strip()
            des_raw = row[des_col].strip()
            ex_m = parse_chainage(ex_raw)
            des_m = parse_chainage(des_raw)
            if ex_m is not None and des_m is not None:
                items.append(
                    ChainageOffsetItem(
                        existing_ch_raw=ex_raw,
                        existing_ch_m=ex_m,
                        design_ch_raw=des_raw,
                        design_ch_m=des_m,
                        source_location=f"Page {page.page_num} Table {t_idx} Row {r_idx}",
                        raw_text=" | ".join(c for c in row if c),
                    )
                )

    pair_re = re.compile(
        r"existing\s*(?:ch(?:ainage)?\.?|km)?\s*[:=\-]?\s*(?P<ex>(?:km\s*)?\d+\s*\+\s*\d+(?:\.\d+)?|\d+\.\d+)\s*"
        r"(?:->|to|=|=>|/|;|\|)\s*"
        r"design\s*(?:ch(?:ainage)?\.?|km)?\s*[:=\-]?\s*(?P<des>(?:km\s*)?\d+\s*\+\s*\d+(?:\.\d+)?|\d+\.\d+)",
        re.I,
    )
    seen_pairs = {(round(i.existing_ch_m or 0.0, 2), round(i.design_ch_m or 0.0, 2)) for i in items}
    for line in (page.text or "").splitlines():
        m = pair_re.search(line)
        if not m:
            continue
        ex_raw = m.group("ex").strip()
        des_raw = m.group("des").strip()
        ex_m = parse_chainage(ex_raw)
        des_m = parse_chainage(des_raw)
        if ex_m is not None and des_m is not None:
            sig = (round(ex_m, 2), round(des_m, 2))
            if sig not in seen_pairs:
                seen_pairs.add(sig)
                items.append(
                    ChainageOffsetItem(
                        existing_ch_raw=ex_raw,
                        existing_ch_m=ex_m,
                        design_ch_raw=des_raw,
                        design_ch_m=des_m,
                        source_location=f"Page {page.page_num}",
                        raw_text=line.strip(),
                    )
                )

    return ChainageMappingExtraction(mappings=items)


def _is_tcs_cad_drawing_page(page: PdfPageContent) -> bool:
    """Return True if a page is a CAD cross-section plate without a From/To TCS schedule table."""
    text = page.text or ""
    if len(text) > 50000:
        return True
    flat_low = re.sub(r"\s+", " ", text).lower().strip()
    if flat_low == "typical cross section":
        return True
    for table in page.tables:
        _, flat_h, raw_h = _flatten_pdf_table_header(table)
        col_map = _map_tcs_header_cells(flat_h) if flat_h else {}
        if "from" in col_map and "to" in col_map:
            return False
    has_cad_cues = bool(
        re.search(
            r"\b(?:camber|minimum\s+prow|drawing\s+no\.|checked\s+by|drawn\s+by|toe\s+wall|"
            r"antiglare|utility\s+corridor|nj\s+crash\s+barrier)\b",
            flat_low,
        )
    )
    if has_cad_cues:
        return True
    if not page.tables and "carriageway" in flat_low and not _parse_tcs_line_or_row(
        flat_low, f"Page {page.page_num}", "unspecified", require_tcs_cue=True
    ):
        return True
    return False


def _parse_tcs_line_or_row(
    text: str,
    location: str,
    header_axis: ChainageSystem,
    require_tcs_cue: bool = True,
) -> TcsSegmentItem | None:
    clean_text = sanitize_pdf_text(text)
    m_range = re.search(
        r"(?P<s1>(?:(?:km|ch)\.?\s*)?\d+\s*\+\s*\d+(?:\.\d+)?|(?:km|ch)\.?\s*\d+(?:\.\d+)?)"
        r"\s*(?:to|[-–—~]|\|)\s*"
        r"(?P<s2>(?:(?:km|ch)\.?\s*)?\d+\s*\+\s*\d+(?:\.\d+)?|(?:km|ch)\.?\s*\d+(?:\.\d+)?)",
        clean_text,
        re.I,
    )
    if not m_range:
        return None
    s_raw = m_range.group("s1").strip()
    e_raw = m_range.group("s2").strip()
    interval = parse_chainage_interval(f"{s_raw} to {e_raw}")
    if interval is None:
        return None
    start_m, end_m = interval

    tcs_match = re.search(
        r"\b(TCS[\s\-_]*[A-Za-z0-9]+(?:\s*\([^)]+\))?)\b",
        clean_text,
        re.I,
    )
    cw = _extract_metric_value(
        clean_text,
        (r"(?:cw|carriageway(?:\s*width)?(?!\s*of\s*crossroad))\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*m\b",),
    )
    ps = _extract_metric_value(
        clean_text,
        (r"(?:ps|paved\s*shoulder)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*m\b",),
    )
    es = _extract_metric_value(
        clean_text,
        (r"(?:es|earthen\s*shoulder)\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*m\b",),
    )
    if require_tcs_cue and tcs_match is None and cw is None and ps is None:
        return None
    tcs_type = normalize_tcs_code(tcs_match.group(1).strip()) if tcs_match else "TCS-Standard"
    cw = _sanitize_tcs_carriageway_width(tcs_type, cw, clean_text)

    bc = _extract_metric_value(clean_text, (r"\bbc\b\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*mm\b",))
    dbm = _extract_metric_value(clean_text, (r"\bdbm\b\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*mm\b",))
    wmm = _extract_metric_value(clean_text, (r"\bwmm\b\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*mm\b",))
    gsb = _extract_metric_value(clean_text, (r"\bgsb\b\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*mm\b",))
    pqc = _extract_metric_value(clean_text, (r"\bpqc\b\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*mm\b",))
    dlc = _extract_metric_value(clean_text, (r"\bdlc\b\s*[:=\-]?\s*(\d+(?:\.\d+)?)\s*mm\b",))

    axis = detect_chainage_system(clean_text)
    if axis == "unspecified":
        axis = header_axis

    return TcsSegmentItem(
        chainage_system=axis,
        start_chainage_raw=s_raw,
        end_chainage_raw=e_raw,
        start_ch_m=start_m,
        end_ch_m=end_m,
        tcs_type=tcs_type,
        carriageway_width_m=cw,
        paved_shoulder_m=ps,
        earthen_shoulder_m=es,
        bc_mm=bc,
        dbm_mm=dbm,
        wmm_mm=wmm,
        gsb_mm=gsb,
        pqc_mm=pqc,
        dlc_mm=dlc,
        source_location=location,
        raw_text=clean_text,
    )


def _flatten_pdf_table_header(
    table: list[list[str]],
    max_header_rows: int = 2,
) -> tuple[int, list[str], str]:
    """Combine up to ``max_header_rows`` header rows when multi-row merged headers occur."""
    if not table:
        return 0, [], ""

    def _looks_like_data(row: list[str]) -> bool:
        joined = " | ".join(c for c in row if c)
        if _CHAINAGE_TOKEN_RE.search(joined):
            return True
        if re.search(r"\bTCS[\s\-_]*\d", joined, re.I):
            return True
        first = next((c.strip() for c in row if c and c.strip()), "")
        return bool(first and re.fullmatch(r"\d+(?:\.\d+)?", first))

    if _looks_like_data(table[0]):
        return 0, [], ""

    header_rows = 1
    if (
        max_header_rows >= 2
        and len(table) >= 2
        and not _looks_like_data(table[1])
        and any(c.strip() for c in table[1])
    ):
        header_rows = 2

    if header_rows == 1:
        cells = [c.strip() for c in table[0]]
        return 1, cells, " ".join(c for c in cells if c)

    width = max(len(table[0]), len(table[1]))
    combined: list[str] = []
    last_group = ""
    for col_i in range(width):
        a = table[0][col_i].strip() if col_i < len(table[0]) else ""
        b = table[1][col_i].strip() if col_i < len(table[1]) else ""
        if a:
            last_group = a
        elif b and last_group:
            a = last_group
        else:
            last_group = ""
        combined.append(f"{a} {b}".strip() if (a and b) else (a or b))
    raw_header = " ".join(c for row in table[:2] for c in row if c and c.strip())
    return 2, combined, raw_header


def _map_tcs_header_cells(headers: list[str]) -> dict[str, int]:
    col_map: dict[str, int] = {}
    for idx, raw_h in enumerate(headers):
        h = raw_h.lower()
        if not h:
            continue
        if any(k in h for k in ("from", "start")) and "from" not in col_map:
            col_map["from"] = idx
        elif any(k in h for k in ("to", "end")) and "to" not in col_map:
            col_map["to"] = idx
        elif "tcs" in h or "cross section" in h or "type" in h:
            col_map.setdefault("tcs", idx)
        elif "carriageway" in h or h in {"cw", "cw (m)"}:
            col_map.setdefault("cw", idx)
        elif "paved" in h:
            col_map.setdefault("ps", idx)
        elif "earthen" in h:
            col_map.setdefault("es", idx)
        elif re.search(r"\bbc\b", h):
            col_map.setdefault("bc", idx)
        elif re.search(r"\bdbm\b", h):
            col_map.setdefault("dbm", idx)
        elif re.search(r"\bwmm\b", h):
            col_map.setdefault("wmm", idx)
        elif re.search(r"\bgsb\b", h):
            col_map.setdefault("gsb", idx)
        elif re.search(r"\bpqc\b", h):
            col_map.setdefault("pqc", idx)
        elif re.search(r"\bdlc\b", h):
            col_map.setdefault("dlc", idx)
    return col_map


def extract_tcs_deterministic(
    page: PdfPageContent,
    table_state: dict[str, Any] | None = None,
    source_role: str = "TCS_SCHEDULE",
) -> TcsScheduleExtraction:
    """Deterministic regex/table extractor for authoritative TCS Schedule pages."""
    if _is_tcs_cad_drawing_page(page):
        return TcsScheduleExtraction()

    page_text = page.text or ""
    if source_role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"} and table_state is not None:
        has_210 = bool(_TCS_SECTION_2_10_RE.search(page_text))
        has_non_tcs_sec = bool(_NON_TCS_SECTION_HEADING_RE.search(page_text))
        if has_210:
            table_state["in_section_2_10"] = True
        elif has_non_tcs_sec:
            table_state["in_section_2_10"] = False
            table_state["active_tcs_table"] = False

    segments: list[TcsSegmentItem] = []
    seen: set[tuple[float, float, str]] = set()
    page_axis = detect_chainage_system(page_text)

    for t_idx, table in enumerate(page.tables, start=1):
        if not table:
            continue
        hdr_rows_count, flat_headers, raw_header_text = _flatten_pdf_table_header(table)
        header_low = raw_header_text.lower()
        col_map = _map_tcs_header_cells(flat_headers) if hdr_rows_count > 0 else {}

        has_tcs_header = bool(
            "tcs" in header_low
            or "typical cross" in header_low
            or "cross section" in header_low
            or ("from" in col_map and "to" in col_map and "tcs" in col_map)
        )
        is_non_tcs_table = bool(
            hdr_rows_count > 0
            and _NON_TCS_TABLE_CUE_RE.search(header_low)
            and "tcs no" not in header_low
            and "typical cross" not in header_low
        )
        if is_non_tcs_table:
            if table_state is not None and source_role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"}:
                if not table_state.get("in_section_2_10"):
                    table_state["active_tcs_table"] = False
            continue

        table_axis = detect_chainage_system(raw_header_text) if raw_header_text else "unspecified"
        if hdr_rows_count > 0 and has_tcs_header:
            if (
                source_role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"}
                and table_state is not None
                and not table_state.get("in_section_2_10")
                and "tcs no" not in header_low
                and "typical cross" not in header_low
            ):
                table_state["active_tcs_table"] = False
                continue
            if table_state is not None:
                table_state["col_map"] = dict(col_map)
                table_state["axis"] = table_axis if table_axis != "unspecified" else page_axis
                table_state["active_tcs_table"] = True
        elif (
            hdr_rows_count == 0
            and table_state is not None
            and table_state.get("active_tcs_table")
        ):
            col_map = dict(table_state.get("col_map", {}))
            has_tcs_header = True
            if table_axis == "unspecified":
                table_axis = table_state.get("axis", "unspecified")
        elif hdr_rows_count > 0 and not has_tcs_header and table_state is not None:
            if not ("from" in col_map and "to" in col_map):
                table_state["active_tcs_table"] = False

        if source_role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"} and not (
            has_tcs_header
            and (
                table_state is None
                or table_state.get("in_section_2_10")
                or table_state.get("active_tcs_table")
            )
        ):
            continue

        if table_axis == "unspecified":
            table_axis = page_axis

        if len(table) <= hdr_rows_count:
            continue

        data_start_idx = hdr_rows_count
        for r_offset, row in enumerate(table[data_start_idx:], start=data_start_idx + 1):
            row_text = sanitize_pdf_text(" | ".join(c for c in row if c))
            if not row_text or _NON_TCS_ROW_RE.search(row_text):
                continue

            if "from" in col_map and "to" in col_map and (has_tcs_header or "tcs" in col_map):
                s_raw = row[col_map["from"]].strip() if col_map["from"] < len(row) else ""
                e_raw = row[col_map["to"]].strip() if col_map["to"] < len(row) else ""
                s_m = parse_chainage(s_raw)
                e_m = parse_chainage(e_raw)
                if s_m is not None and e_m is not None:
                    raw_tcs_t = (
                        row[col_map["tcs"]].strip()
                        if "tcs" in col_map
                        and col_map["tcs"] < len(row)
                        and row[col_map["tcs"]].strip()
                        else "TCS-Standard"
                    )
                    tcs_t = normalize_tcs_code(raw_tcs_t)
                    cw_val = _sanitize_tcs_carriageway_width(
                        tcs_t,
                        parse_indian_number(
                            row[col_map["cw"]]
                            if "cw" in col_map and col_map["cw"] < len(row)
                            else None
                        ),
                        row_text,
                    )
                    seg = TcsSegmentItem(
                        chainage_system=table_axis,
                        start_chainage_raw=s_raw,
                        end_chainage_raw=e_raw,
                        start_ch_m=s_m,
                        end_ch_m=e_m,
                        tcs_type=tcs_t,
                        carriageway_width_m=cw_val,
                        paved_shoulder_m=parse_indian_number(
                            row[col_map["ps"]]
                            if "ps" in col_map and col_map["ps"] < len(row)
                            else None
                        ),
                        earthen_shoulder_m=parse_indian_number(
                            row[col_map["es"]]
                            if "es" in col_map and col_map["es"] < len(row)
                            else None
                        ),
                        bc_mm=parse_indian_number(
                            row[col_map["bc"]]
                            if "bc" in col_map and col_map["bc"] < len(row)
                            else None
                        ),
                        dbm_mm=parse_indian_number(
                            row[col_map["dbm"]]
                            if "dbm" in col_map and col_map["dbm"] < len(row)
                            else None
                        ),
                        wmm_mm=parse_indian_number(
                            row[col_map["wmm"]]
                            if "wmm" in col_map and col_map["wmm"] < len(row)
                            else None
                        ),
                        gsb_mm=parse_indian_number(
                            row[col_map["gsb"]]
                            if "gsb" in col_map and col_map["gsb"] < len(row)
                            else None
                        ),
                        pqc_mm=parse_indian_number(
                            row[col_map["pqc"]]
                            if "pqc" in col_map and col_map["pqc"] < len(row)
                            else None
                        ),
                        dlc_mm=parse_indian_number(
                            row[col_map["dlc"]]
                            if "dlc" in col_map and col_map["dlc"] < len(row)
                            else None
                        ),
                        source_location=f"Page {page.page_num} Table {t_idx} Row {r_offset}",
                        raw_text=row_text,
                    )
                    sig = (round(s_m, 1), round(e_m, 1), tcs_t)
                    if sig not in seen:
                        seen.add(sig)
                        segments.append(seg)
                    continue

            parsed_row = _parse_tcs_line_or_row(
                row_text,
                f"Page {page.page_num} Table {t_idx} Row {r_offset}",
                table_axis,
                require_tcs_cue=not has_tcs_header,
            )
            if parsed_row is not None:
                sig = (
                    round(parsed_row.start_ch_m or 0.0, 1),
                    round(parsed_row.end_ch_m or 0.0, 1),
                    normalize_tcs_code(parsed_row.tcs_type),
                )
                if sig not in seen:
                    seen.add(sig)
                    segments.append(parsed_row)

    allow_text_fallback = source_role == "TCS_SCHEDULE" or (
        source_role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"}
        and bool(table_state is not None and table_state.get("in_section_2_10"))
    )
    if allow_text_fallback and not segments:
        for line in page_text.splitlines():
            if not line.strip():
                continue
            parsed_line = _parse_tcs_line_or_row(
                line, f"Page {page.page_num}", page_axis, require_tcs_cue=True
            )
            if parsed_line is not None:
                sig = (
                    round(parsed_line.start_ch_m or 0.0, 1),
                    round(parsed_line.end_ch_m or 0.0, 1),
                    normalize_tcs_code(parsed_line.tcs_type),
                )
                if sig not in seen:
                    seen.add(sig)
                    segments.append(parsed_line)

    len_m = _LENGTH_KM_RE.search(re.sub(r"\s+", " ", page_text))
    total_len_km: float | None = None
    if len_m:
        v = float(len_m.group(1))
        u = (len_m.group(2) or "km").lower()
        total_len_km = v / 1000.0 if u.startswith("m") else v

    return TcsScheduleExtraction(segments=segments, total_length_km=total_len_km)


_SB_EXCLUDED_SECTION_RE = re.compile(
    r"(?:^|\n)\s*(?:"
    r"annexure\s*[-–—]*\s*i\b[^\n]*|"
    r"2\.\d+(?:\.\d+)?\b[^\n]*|"
    r"4(?:\.\d+)*\b[^\n]{0,60}(?:slope|retaining|soil|embankment)|"
    r"5(?:\.\d+)*\b[^\n]{0,60}(?:pavement|design|crust)|"
    r"6(?:\.\d+)*\b[^\n]{0,60}(?:drain|drainage|lined|unlined|median)|"
    r"7\.1(?:\.\d+)?\b[^\n]*|"
    r"(?:8|9|10)(?:\.\d+)*\b[^\n]{0,60}(?:traffic\s+control|road\s+safety|work\s+zone)|"
    r"roadside\s+drainage|work\s+zone\s+traffic\s+management"
    r")",
    re.I,
)
_SB_STRUCTURE_SECTION_RE = re.compile(
    r"(?:^|\n)\s*(?:"
    r"3\.(?:1|2)(?:\.\d+)?\b|"
    r"7\.(?:2|3|4|5|6|7)(?:\.\d+)?\b"
    r")",
    re.I,
)
_EXISTING_INVENTORY_RE = re.compile(
    r"\b(?:existing\s+(?:bridges?|culverts?|structures?|highway|road|features?|inventory)|"
    r"table\s+2[\-\.]\d+|current\s+road\s+inventory)\b",
    re.I,
)
_BUS_BAY_LOC_RE = re.compile(
    r"bus\s*bays?\s+(?:shall\s+be\s+provided\s+(?:at|in)\s+|at\s+)0*(\d+)\s+locations?",
    re.I,
)


def _detect_structure_type(text: str) -> str | None:
    """Return canonical structure type matched in text, ignoring drains and canal syphons."""
    if re.search(
        r"\bcanal\s+syphon\b|\bdrai(?:n|nage)\b|\bretaining\s+wall\b|"
        r"\bbreast\s+wall\b|\btoe\s+wall\b",
        text,
        re.I,
    ):
        return None
    for canonical, pat in _STRUCTURE_PATTERNS:
        if canonical == "DRAIN":
            continue
        if pat.search(text):
            return canonical
    return None


def _parse_int_cell(raw: str | None) -> int | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned in {"", "-", "--", "nil", "Nil", "NIL", "NA", "N/A"}:
        return None
    m = re.search(r"\d+", cleaned)
    return int(m.group(0)) if m else None


def _build_table_col_map(headers: list[str]) -> dict[str, int]:
    col_map: dict[str, int] = {}
    for idx, h in enumerate(headers):
        if (
            any(k in h for k in ("type", "structure", "particulars", "facility"))
            and "type" not in col_map
        ):
            col_map["type"] = idx
        elif any(k in h for k in ("chainage", "ch.", "km", "from")) and "ch" not in col_map:
            col_map["ch"] = idx
        elif "span" in h or "size" in h or "vent" in h:
            col_map.setdefault("span", idx)
        elif "clearance" in h:
            col_map.setdefault("vc", idx)
        elif "width" in h:
            col_map.setdefault("width", idx)
        elif "action" in h or "proposal" in h or "remark" in h:
            col_map.setdefault("action", idx)
    return col_map


def _collect_schedule_d_pavement_hint(_text: str) -> None:
    return None


def extract_structures_deterministic(
    page: PdfPageContent,
    struct_state: dict[str, Any] | None = None,
    source_role: str | None = None,
) -> StructureScheduleExtraction:
    """Section-aware deterministic extractor for Schedule A/B/C and Draft DPR structure pages."""
    state = struct_state if struct_state is not None else {}
    items: list[StructureItem] = []
    seen: set[tuple[str, float | None, str]] = set()
    page_text = page.text or ""
    page_low = page_text.lower()
    page_axis = detect_chainage_system(page_text)

    # Track per-page single-shot stated counts (can also accumulate multi-page state)
    sb_summary_counts: dict[str, int] = state.setdefault("sb_summary_counts", {})
    sb_seen_labels: set[str] = state.setdefault("sb_seen_labels", set())
    dpr_counts: dict[str, int | float] = state.setdefault("dpr_salient_counts", {})
    kpi_metric_spans: dict[str, tuple[int, str]] = state.setdefault("kpi_metric_spans", {})

    def _record_metric(metric: str, snippet: str) -> None:
        if metric not in kpi_metric_spans:
            kpi_metric_spans[metric] = (page.page_num, sanitize_pdf_text(snippet))

    # --- Role gating before parsing tables ---
    is_sb = source_role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"}
    is_sc = source_role == "SCHEDULE_C"
    is_dpr = source_role == "DRAFT_DPR"

    if is_sb:
        if (
            "work zone traffic management" in page_low
            or "traffic management plan" in page_low
            or "barricading type" in page_low
            or "deployment of flagman" in page_low
        ):
            return StructureScheduleExtraction()
        if "structures with footpaths" in page_low or "footpath width" in page_low:
            if "major bridges (main" not in page_low and "minor bridges (main" not in page_low:
                return StructureScheduleExtraction()
        state.setdefault("sb_excluded", False)
        # Clear summary mode when non-structure sections start cleanly (ignore 7.1 specs / 8+)
        if _SB_STRUCTURE_SECTION_RE.search(page_text):
            state["sb_excluded"] = False
            state["sb_tbl_type"] = None
        elif _SB_EXCLUDED_SECTION_RE.search(page_text) and not state.get("sb_in_summary_7_7"):
            state["sb_excluded"] = True
            state["sb_tbl_type"] = None
        if (
            state.get("sb_excluded")
            and not _SB_STRUCTURE_SECTION_RE.search(page_text)
            and not state.get("sb_in_summary_7_7")
        ):
            return StructureScheduleExtraction()

    if is_sc:
        if re.search(r"\b5\.\s*truck\s+lay\s*byes?", page_low):
            state["sc_section"] = "TRUCK_LAY_BYE"
        elif re.search(r"\b6(?:\.1)?\s*bus\s+shelters?", page_low):
            state["sc_section"] = "BUS_SHELTER"
        elif re.search(r"\b2\.1\s*toll\s+plaza\b", page_low):
            state["sc_section"] = "TOLL_PLAZA"
        elif re.search(
            r"\b(?:7|8|9|10)\.\s*(?:rainwater|highway\s+lighting|landscaping|tree|atms|patrol|road\s+signs?)\b",
            page_low,
        ):
            state["sc_section"] = "SC_IGNORE"

        sc_bus_m = _BUS_BAY_LOC_RE.search(re.sub(r"\s+", " ", page_text))
        sc_bus_bays = int(sc_bus_m.group(1)) if sc_bus_m else None
        if sc_bus_bays is not None:
            _record_metric("bus_bay_count", sc_bus_m.group(0))  # type: ignore[union-attr]

        if state.get("sc_section") == "SC_IGNORE" and sc_bus_bays is None:
            return StructureScheduleExtraction()

    for t_idx, table in enumerate(page.tables, start=1):
        if len(table) < 2:
            continue
        t_flat = " ".join(" ".join(c for c in row if c) for row in table)
        t_low = t_flat.lower()

        # Schedule B Section 7.7 multi-page Summary Table ("Name of the Structure")
        # Checked BEFORE generic skips so row "Canal Syphon" inside Summary Table isn't skipped.
        first_two_rows = " ".join(" ".join(r) for r in table[:2]).lower()
        is_sb_summary_tbl = (
            "name of the" in first_two_rows and "total numbers" in first_two_rows
        )
        if is_sb and is_sb_summary_tbl:
            state["sb_in_summary_7_7"] = True
            for row in table:
                non_empty = [c.strip() for c in row if c and c.strip()]
                if len(non_empty) < 3:
                    continue
                name_low = non_empty[1].lower()
                cnt = _parse_int_cell(non_empty[2])
                if cnt is None or name_low in sb_seen_labels:
                    continue
                row_snip = " | ".join(non_empty)
                if any(
                    k in name_low
                    for k in ("box culvert", "pipe culvert", "slab culvert")
                ):
                    sb_seen_labels.add(name_low)
                    sb_summary_counts["culverts"] = sb_summary_counts.get("culverts", 0) + cnt
                    _record_metric("culvert_count", row_snip)
                elif "major bridge" in name_low:
                    sb_seen_labels.add(name_low)
                    sb_summary_counts["major_bridge"] = cnt
                    _record_metric("major_bridge_count", row_snip)
                elif "minor bridge" in name_low:
                    sb_seen_labels.add(name_low)
                    sb_summary_counts["minor_bridge"] = cnt
                    _record_metric("minor_bridge_count", row_snip)
                elif re.search(r"(?<!l)(?<!s)\bvup\b", name_low):
                    sb_seen_labels.add(name_low)
                    sb_summary_counts["vup"] = cnt
                    _record_metric("vup_count", row_snip)
                elif "lvup" in name_low or "svup" in name_low:
                    sb_seen_labels.add(name_low)
                    sb_summary_counts["lvup"] = sb_summary_counts.get("lvup", 0) + cnt
                    _record_metric("lvup_count", row_snip)
                elif re.search(r"\brob\b", name_low):
                    sb_seen_labels.add(name_low)
                    sb_summary_counts["rob"] = cnt
                    _record_metric("rob_count", row_snip)
            continue

        # Skip drains, walls, canal syphons, footpath sub-tables, work-zone, signage/lighting tables
        first_three_low = " ".join(" ".join(c or "" for c in r) for r in table[:3]).lower()
        if (
            "footpath width" in first_three_low
            or "footpath" in first_three_low
            or "structures with footpaths" in page_low
            or "work zone" in t_low
            or "traffic management" in t_low
            or "construction activity" in first_three_low
            or "barricading" in first_three_low
            or "retaining wall" in first_three_low
            or "toe wall" in first_three_low
        ):
            continue
        if re.search(
            r"\b(?:canal\s+syphon|lined\s+drain|unlined\s+drain|median\s+drain|"
            r"road\s+signs?|mandatory/regulatory|cautionary/warning|solar\s+blinkers|"
            r"pedestrian\s+guardrails?|highway\s+lighting|tree\s+plantation)\b",
            t_low,
        ):
            continue
        if (
            is_sb
            and "canal" in t_low
            and "viaduct" not in t_low
            and "stream" not in t_low
            and "major bridge" not in first_three_low
            and "minor bridge" not in first_three_low
        ):
            continue

        # Draft DPR Table 14-1 ("Salient features ... Current road | Proposed")
        has_salient_hdr = any(
            row and "proposed features" in (row[0] or "").lower()
            and any("proposed" in (c or "").lower() for c in row[1:])
            for row in table
        )
        if has_salient_hdr or state.get("dpr_in_table_14_1") or "salient features" in page_low:
            has_salient_rows = any(
                k in t_low
                for k in ("culvert", "bridge", "underpass", "vup", "lvup", "bus bay", "junction")
            )
            has_prop_kw = has_salient_hdr or (
                has_salient_rows and (state.get("dpr_in_table_14_1") or "proposed" in t_low)
            )
            if has_prop_kw and not _EXISTING_INVENTORY_RE.search(t_low):
                state["dpr_in_table_14_1"] = True
                for row in table:
                    if not row or not (row[0] or "").strip():
                        continue
                    label = row[0].strip().lower()
                    # Proposed column is column 2 when columns >= 3, else last non-empty value
                    proposed_cell = ""
                    if len(row) >= 3 and row[2] and row[2].strip():
                        proposed_cell = row[2].strip()
                    elif len(row) >= 2:
                        proposed_cell = row[1].strip()
                    row_snip = " | ".join(c.strip() for c in row if c and c.strip())

                    if "design length" in label:
                        m_len = re.search(r"(\d+(?:\.\d+)?)\s*km", row_snip, re.I)
                        if m_len:
                            dpr_counts["total_length_km"] = float(m_len.group(1))
                            _record_metric("total_length_m", row_snip)
                    elif "major junctions" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["major_junctions"] = v
                            _record_metric("junction_count", row_snip)
                    elif "minor junctions" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["minor_junctions"] = v
                            _record_metric("junction_count", row_snip)
                    elif "major bridges" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["major_bridge"] = v
                            _record_metric("major_bridge_count", row_snip)
                    elif "minor bridges" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["minor_bridge"] = v
                            _record_metric("minor_bridge_count", row_snip)
                    elif "robs" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["rob"] = v
                            _record_metric("rob_count", row_snip)
                    elif "box culverts" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["box_culverts"] = v
                            _record_metric("culvert_count", row_snip)
                    elif "pipe culverts" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["pipe_culverts"] = v
                            _record_metric("culvert_count", row_snip)
                    elif "light vehicular underpass" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["lvup"] = v
                            _record_metric("lvup_count", row_snip)
                    elif "vehicular underpass" in label:
                        v = _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["vup"] = v
                            _record_metric("vup_count", row_snip)
                    elif "bus bays" in label:
                        m_bb = re.search(r"0*(\d+)\s*bays?", proposed_cell, re.I)
                        v = int(m_bb.group(1)) if m_bb else _parse_int_cell(proposed_cell)
                        if v is not None:
                            dpr_counts["bus_bay"] = v
                            _record_metric("bus_bay_count", row_snip)
                continue

        # Skip Existing-highway inventory tables inside Draft DPR / Schedule B/C
        if (is_dpr or is_sb) and _EXISTING_INVENTORY_RE.search(t_low):
            continue
        if is_dpr and "salient features" not in page_low and "proposed" not in t_low:
            if re.search(r"\bexisting\b", page_low) and re.search(r"\btable\s+2[\-\.]", page_low):
                continue

        # Track multi-row headers (up to 3 rows for Schedule B culvert/bridge tables)
        start_r = 1
        max_hdr_r = min(3, len(table))
        merged_hdrs = [
            " ".join((table[r_i][c_i] or "").strip() for r_i in range(max_hdr_r)).lower()
            for c_i in range(max(len(r) for r in table[:max_hdr_r]))
        ]
        if any(
            any(k in h for k in ("chainage", "span", "clearance", "width", "skew", "crossing"))
            for h in merged_hdrs
        ):
            headers = merged_hdrs
            col_map = _build_table_col_map(headers)
            for r_i in range(1, max_hdr_r):
                r_low = " ".join((c or "").lower() for c in table[r_i])
                if not _CHAINAGE_TOKEN_RE.search(r_low) and any(
                    k in r_low
                    for k in ("from", "span", "width", "chainage", "(m)", "(km)", "nos", "angle")
                ):
                    start_r = r_i + 1
        else:
            headers = [h.lower() for h in table[0]]
            col_map = _build_table_col_map(headers)

        # Schedule C Truck Lay Bye / Bus Shelter tables & Schedule B section-level type hints
        sc_default_type: str | None = None
        if is_sc:
            hdr_flat = " ".join(headers)
            sc_sec = state.get("sc_section")
            if "service road" in t_low or "toll lane" in t_low:
                sc_default_type = None
            elif "from" in headers and "side" in headers and "nos." in hdr_flat:
                sc_default_type = "BUS_SHELTER"
            elif "design chainage" in hdr_flat and "side" in headers and sc_sec == "TRUCK_LAY_BYE":
                sc_default_type = "TRUCK_LAY_BYE"
            elif "design chainage" in hdr_flat and "from" in headers and sc_sec == "BUS_SHELTER":
                sc_default_type = "BUS_SHELTER"
            elif sc_sec == "SC_IGNORE":
                continue

        sb_default_type: str | None = None
        if is_sb:
            if "fob type" in t_low or "fob" in t_low or "rob" in t_low or "vup" in t_low:
                state["sb_tbl_type"] = None
            elif "replaced by crash barriers" in page_low or "retained on the project" in page_low:
                if "major bridges (main" not in page_low and "minor bridges (main" not in page_low:
                    state["sb_tbl_type"] = None
            elif "minor bridge" in first_three_low:
                state["sb_tbl_type"] = "MINOR_BRIDGE"
            elif "major bridge" in first_three_low:
                state["sb_tbl_type"] = "MAJOR_BRIDGE"
            elif "culvert" in first_three_low:
                state["sb_tbl_type"] = (
                    "BOX_CULVERT"
                    if "box" in first_three_low or "box culverts" in page_low
                    else ("PIPE_CULVERT" if "pipe" in first_three_low else "CULVERT")
                )
            elif "box culverts" in page_low or "7.2.5" in page_low:
                state["sb_tbl_type"] = "BOX_CULVERT"
            elif "pipe culverts" in page_low:
                state["sb_tbl_type"] = "PIPE_CULVERT"
            elif "7.3.2" in page_low or "major bridges" in page_low:
                state["sb_tbl_type"] = "MAJOR_BRIDGE"
            elif "7.3.1" in page_low or "minor bridges" in page_low:
                state["sb_tbl_type"] = "MINOR_BRIDGE"
            elif "at-grade intersections" in page_low or "major junctions" in page_low:
                state["sb_tbl_type"] = "JUNCTION"
            sb_default_type = state.get("sb_tbl_type")

        table_axis = detect_chainage_system(" ".join(table[0]))
        if table_axis == "unspecified":
            table_axis = page_axis

        for r_idx, row in enumerate(table[start_r:], start=start_r + 1):
            row_text = sanitize_pdf_text(" | ".join(c for c in row if c))
            if not row_text or row_text.strip().lower() in {"nil", "none"}:
                continue
            if is_sc and re.search(
                r"\bservice road\b|\btoll booths?\b|\bweigh bridges?\b",
                row_text,
                re.I,
            ):
                continue

            type_cell = (
                row[col_map["type"]]
                if "type" in col_map and col_map["type"] < len(row)
                else row_text
            )
            stype = _detect_structure_type(type_cell) or _detect_structure_type(row_text)
            if stype is None:
                stype = sc_default_type or sb_default_type
            if stype is None:
                continue
            if is_sc and stype not in {"TOLL_PLAZA", "TRUCK_LAY_BYE", "BUS_SHELTER", "BUS_BAY"}:
                continue

            ch_raw = ""
            ch_m: float | None = None
            if "ch" in col_map and col_map["ch"] < len(row):
                ch_raw = row[col_map["ch"]].strip()
                ch_m = parse_chainage(ch_raw)
            if ch_m is None:
                m_ch = _CHAINAGE_TOKEN_RE.search(row_text)
                if m_ch:
                    ch_raw = m_ch.group(0).strip()
                    ch_m = parse_chainage(ch_raw)

            if ch_m is None:
                continue

            span = (
                row[col_map["span"]].strip()
                if "span" in col_map and col_map["span"] < len(row) and row[col_map["span"]].strip()
                else None
            )
            vc = parse_indian_number(
                row[col_map["vc"]] if "vc" in col_map and col_map["vc"] < len(row) else None
            )
            width = parse_indian_number(
                row[col_map["width"]]
                if "width" in col_map and col_map["width"] < len(row)
                else None
            )
            action = (
                row[col_map["action"]].strip()
                if "action" in col_map
                and col_map["action"] < len(row)
                and row[col_map["action"]].strip()
                else None
            )
            sig = (stype, round(ch_m, 2), row_text)
            if sig not in seen:
                seen.add(sig)
                items.append(
                    StructureItem(
                        structure_type=stype,
                        chainage_system=table_axis,
                        chainage_raw=ch_raw,
                        chainage_m=ch_m,
                        span_arrangement=span,
                        vertical_clearance_m=vc,
                        width_m=width,
                        proposed_action=action,
                        source_location=f"Page {page.page_num} Table {t_idx} Row {r_idx}",
                        raw_text=row_text,
                    )
                )

    # Line-by-line text fallback only for non-DPR / non-Schedule-C / non-footnote SB pages
    allow_line_fallback = (
        not is_dpr
        and not is_sc
        and not (
            is_sb
            and (
                state.get("sb_in_summary_7_7")
                or "structures with footpaths" in page_low
                or "replaced by crash barriers" in page_low
                or "retained on the project" in page_low
            )
        )
    )
    if allow_line_fallback:
        for line in page_text.splitlines():
            stripped = sanitize_pdf_text(line)
            if not stripped:
                continue
            if is_sb and re.match(
                r"^(?:clause|note|the\s+concessionaire|for\s+details)",
                stripped,
                re.I,
            ):
                continue
            stype = _detect_structure_type(stripped)
            if stype is None:
                continue
            m_ch = _CHAINAGE_TOKEN_RE.search(stripped)
            if not m_ch:
                continue
            ch_raw = m_ch.group(0).strip()
            ch_m = parse_chainage(ch_raw)
            if ch_m is None:
                continue

            span_m = _SPAN_RE.search(stripped)
            vc_m = _CLEARANCE_RE.search(stripped)
            w_m = _WIDTH_RE.search(stripped)
            act_m = _ACTION_RE.search(stripped)
            axis = detect_chainage_system(stripped)
            if axis == "unspecified":
                axis = page_axis

            if any(it.structure_type == stype and it.chainage_m == ch_m for it in items):
                continue

            items.append(
                StructureItem(
                    structure_type=stype,
                    chainage_system=axis,
                    chainage_raw=ch_raw,
                    chainage_m=ch_m,
                    span_arrangement=span_m.group(1).strip() if span_m else None,
                    vertical_clearance_m=float(vc_m.group(1)) if vc_m else None,
                    width_m=float(w_m.group(1)) if w_m else None,
                    proposed_action=act_m.group(1).strip() if act_m else None,
                    source_location=f"Page {page.page_num}",
                    raw_text=stripped,
                )
            )

    flat = re.sub(r"\s+", " ", sanitize_pdf_text(page_text))
    len_m = _LENGTH_KM_RE.search(flat)
    total_len_km: float | None = None
    if len_m:
        len_val = float(len_m.group(1))
        len_unit = (len_m.group(2) or "km").lower()
        total_len_km = len_val / 1000.0 if len_unit.startswith("m") else len_val
    elif dpr_counts.get("total_length_km") is not None:
        total_len_km = float(dpr_counts["total_length_km"])

    def _stated_count(pat: str) -> int | None:
        m = re.search(pat, flat, re.I)
        return int(m.group(1)) if m else None

    culvert_stated = _stated_count(r"(?:total\s+)?culverts?\s*[:=\-]\s*(\d+)\b")
    minor_stated = _stated_count(r"minor\s*bridges?\s*[:=\-]\s*(\d+)\b")
    major_stated = _stated_count(r"major\s*bridges?\s*[:=\-]\s*(\d+)\b")
    vup_stated = _stated_count(r"(?<!l)\bvups?\s*[:=\-]\s*(\d+)\b")
    lvup_stated = _stated_count(r"\blvups?\s*[:=\-]\s*(\d+)\b")
    rob_stated = _stated_count(r"\brobs?\s*[:=\-]\s*(\d+)\b")
    junc_stated = _stated_count(r"(?:total\s+)?junctions?\s*[:=\-]\s*(\d+)\b")
    bus_bay_stated = _stated_count(r"bus\s*bays?\s*[:=\-]\s*(\d+)\b")
    if is_sc:
        m_sc_bb = _BUS_BAY_LOC_RE.search(flat)
        if m_sc_bb:
            bus_bay_stated = int(m_sc_bb.group(1))

    # Populate from accumulated Schedule B Section 7.7 or Draft DPR Table 14-1 when parsed
    if is_sb and sb_summary_counts:
        culvert_stated = sb_summary_counts.get("culverts", culvert_stated)
        minor_stated = sb_summary_counts.get("minor_bridge", minor_stated)
        major_stated = sb_summary_counts.get("major_bridge", major_stated)
        vup_stated = sb_summary_counts.get("vup", vup_stated)
        lvup_stated = sb_summary_counts.get("lvup", lvup_stated)
        rob_stated = sb_summary_counts.get("rob", rob_stated)
    elif is_dpr and dpr_counts:
        if "box_culverts" in dpr_counts or "pipe_culverts" in dpr_counts:
            culvert_stated = int(dpr_counts.get("box_culverts", 0)) + int(
                dpr_counts.get("pipe_culverts", 0)
            )
        minor_stated = (
            int(dpr_counts["minor_bridge"]) if "minor_bridge" in dpr_counts else minor_stated
        )
        major_stated = (
            int(dpr_counts["major_bridge"]) if "major_bridge" in dpr_counts else major_stated
        )
        vup_stated = int(dpr_counts["vup"]) if "vup" in dpr_counts else vup_stated
        lvup_stated = int(dpr_counts["lvup"]) if "lvup" in dpr_counts else lvup_stated
        rob_stated = int(dpr_counts["rob"]) if "rob" in dpr_counts else rob_stated
        if "major_junctions" in dpr_counts or "minor_junctions" in dpr_counts:
            junc_stated = int(dpr_counts.get("major_junctions", 0)) + int(
                dpr_counts.get("minor_junctions", 0)
            )
        bus_bay_stated = int(dpr_counts["bus_bay"]) if "bus_bay" in dpr_counts else bus_bay_stated

    return StructureScheduleExtraction(
        structures=items,
        total_length_km=total_len_km,
        culvert_count_stated=culvert_stated,
        minor_bridge_count_stated=minor_stated,
        major_bridge_count_stated=major_stated,
        vup_count_stated=vup_stated,
        lvup_count_stated=lvup_stated,
        rob_count_stated=rob_stated,
        junction_count_stated=junc_stated,
        bus_bay_count_stated=bus_bay_stated,
    )


def _is_toc_page(text: str) -> bool:
    if not text:
        return False
    dot_lines = sum(1 for ln in text.splitlines() if _TOC_DOT_LEADER_RE.search(ln))
    if dot_lines >= 3:
        return True
    low = text.lower()
    if dot_lines >= 2 and any(
        k in low for k in ("table of contents", "list of tables", "list of figures", "contents")
    ):
        return True
    return False


def _score_pdf_page(role: str, text: str) -> int:
    low = text.lower()
    score = 0
    if role == "SCHEDULE_D" or role == "CONTRACT_SCHEDULES":
        for kw, w in (
            ("irc:sp", 5),
            ("irc: sp", 5),
            ("irc sp", 5),
            ("annexure", 3),
            ("four lan", 4),
            ("two lan", 4),
            ("design speed", 4),
            ("terrain", 4),
            ("manual", 2),
        ):
            if kw in low:
                score += w
    if role == "TCS_SCHEDULE":
        score += 1
        if "tcs" in low:
            score += 4
        if _CHAINAGE_TOKEN_RE.search(text):
            score += 3
    if role == "PAVEMENT_DESIGN":
        for kw, w in (
            ("proposed", 3),
            ("crust composition", 6),
            ("recommended", 3),
            ("design traffic", 5),
            ("design life", 5),
            ("design cbr", 5),
            ("msa", 4),
            ("cbr", 3),
            ("dbm", 4),
            ("wmm", 4),
            ("gsb", 4),
            ("pqc", 4),
            ("dlc", 4),
            ("bc", 2),
        ):
            if kw in low:
                score += w
    elif role == "TRAFFIC_SURVEY":
        for kw, w in (
            ("cumulative msa", 8),
            ("msa calculation", 8),
            ("design traffic", 6),
            ("projected msa", 6),
            ("design life", 5),
            ("growth rate", 4),
            ("msa", 4),
            ("aadt", 3),
            ("pcu", 2),
            ("cbr", 3),
        ):
            if kw in low:
                score += w
    elif role in {"SCHEDULE_A", "SCHEDULE_B", "SCHEDULE_C", "CONTRACT_SCHEDULES"}:
        for kw, w in (
            ("tcs", 4),
            ("typical cross", 4),
            ("culvert", 4),
            ("minor bridge", 5),
            ("major bridge", 5),
            ("bridge", 3),
            ("vup", 4),
            ("lvup", 4),
            ("rob", 4),
            ("rub", 3),
            ("junction", 3),
            ("bus bay", 3),
            ("pavement", 3),
            ("crust", 3),
            ("total length", 4),
            ("project length", 4),
        ):
            if kw in low:
                score += w
        if _CHAINAGE_TOKEN_RE.search(text):
            score += 1
    else:
        # DRAFT_DPR / TECHNICAL_REPORT_OTHER
        for kw, w in (
            ("salient features", 6),
            ("project length", 5),
            ("total length", 5),
            ("pavement design", 5),
            ("crust", 4),
            ("design msa", 5),
            ("projected msa", 5),
            ("cbr", 3),
            ("dbm", 4),
            ("gsb", 3),
            ("pqc", 4),
            ("culvert", 3),
            ("minor bridge", 4),
            ("major bridge", 4),
            ("vup", 3),
            ("lvup", 3),
            ("rob", 3),
            ("existing chainage", 4),
            ("design chainage", 3),
            ("tcs", 3),
        ):
            if kw in low:
                score += w
    return score


def _scan_and_select_pdf_pages(
    pdf_path: Path,
    role: str,
    min_text_chars_per_page: int,
) -> tuple[list[int], list[int], tuple[bool, bool, bool]]:
    """Lightweight PyMuPDF full-document scan selecting relevant technical pages & vision pages."""
    vision_pages: list[int] = []
    scored_pages: list[tuple[int, int]] = []
    any_84 = False
    any_73 = False
    any_4lane_upg = False

    doc: Any
    with fitz.open(str(pdf_path)) as doc:  # type: ignore[no-untyped-call]
        total_pages = len(doc)
        for idx in range(total_pages):
            page_num = idx + 1
            text = doc.load_page(idx).get_text("text")
            char_count = len(text.strip())

            if char_count < min_text_chars_per_page:
                if len(vision_pages) < MAX_VISION_PAGES_PER_PDF:
                    vision_pages.append(page_num)
                continue

            if _is_toc_page(text):
                continue

            if role in {"SCHEDULE_D", "CONTRACT_SCHEDULES"}:
                m84, m73, m4upg = _detect_irc_mentions(text)
                any_84 = any_84 or m84
                any_73 = any_73 or m73
                any_4lane_upg = any_4lane_upg or m4upg

            score = _score_pdf_page(role, text)
            scored_pages.append((page_num, score))

    if not scored_pages:
        return [], vision_pages, (any_84, any_73, any_4lane_upg)

    # Tier-2 contract schedules & TCS schedule scan ALL non-TOC vector pages deterministically
    # (~0.5s, $0) so multi-page inventories (e.g. Schedule B Sec 2.10 / Sec 7) are never truncated.
    if role in _TIER2_SCHEDULES:
        selected = [pg for pg, _ in scored_pages]
    else:
        positive = [(pg, sc) for pg, sc in scored_pages if sc > 0]
        pool = positive if positive else scored_pages
        pool.sort(key=lambda item: (-item[1], item[0]))
        selected = sorted(pg for pg, _ in pool[:MAX_DPR_PAGES_TO_EXTRACT])

    return selected, vision_pages, (any_84, any_73, any_4lane_upg)


def _format_page_prompt(file_name: str, artifact_role: str, page: PdfPageContent) -> str:
    tables_json = json.dumps(page.tables, ensure_ascii=False) if page.tables else "[]"
    return (
        f"File: {file_name}\n"
        f"Artifact Role: {artifact_role}\n"
        f"Page Number: {page.page_num}\n"
        f"Extracted Tables JSON:\n{tables_json}\n\n"
        f"Page Text:\n{page.text[:12000]}"
    )


def _format_chunk_prompt(
    file_name: str,
    artifact_role: str,
    chunk: list[PdfPageContent],
    max_chars: int = MAX_CHARS_PER_LLM_CHUNK,
) -> str:
    pg_nums = [p.page_num for p in chunk]
    header = f"File: {file_name}\nArtifact Role: {artifact_role}\nPages: {pg_nums}\n"
    parts = [header]
    used = len(header)
    per_page_budget = max(1500, (max_chars - used) // max(1, len(chunk)))
    for page in chunk:
        tables_json = json.dumps(page.tables, ensure_ascii=False) if page.tables else "[]"
        if len(tables_json) > per_page_budget // 2:
            tables_json = tables_json[: per_page_budget // 2] + "...]"
        text_budget = max(500, per_page_budget - len(tables_json) - 120)
        block = (
            f"\n=== Page {page.page_num} ===\n"
            f"Tables JSON: {tables_json}\n"
            f"Text:\n{page.text[:text_budget]}\n"
        )
        if used + len(block) > max_chars and len(parts) > 1:
            break
        parts.append(block[: max(0, max_chars - used)])
        used += len(parts[-1])
        if used >= max_chars:
            break
    return "".join(parts)


def _chunk_pages_for_llm(
    pages: list[PdfPageContent],
    max_pages: int = MAX_PAGES_PER_LLM_CHUNK,
    max_chars: int = MAX_CHARS_PER_LLM_CHUNK,
) -> list[list[PdfPageContent]]:
    """Group streamed PDF pages into windows of <= 12 pages and <= ~28,000 chars."""
    chunks: list[list[PdfPageContent]] = []
    cur_chunk: list[PdfPageContent] = []
    cur_chars = 0

    for page in pages:
        est_chars = min(len(page.text), 8000) + min(
            len(json.dumps(page.tables, ensure_ascii=False)) if page.tables else 2, 4000
        ) + 160
        if cur_chunk and (len(cur_chunk) >= max_pages or cur_chars + est_chars > max_chars):
            chunks.append(cur_chunk)
            cur_chunk = []
            cur_chars = 0
        cur_chunk.append(page)
        cur_chars += est_chars

    if cur_chunk:
        chunks.append(cur_chunk)
    return chunks


def _resolve_chunk_page(
    source_location: str | None,
    chunk: list[PdfPageContent],
    preferred_tokens: tuple[str, ...] = (),
) -> PdfPageContent:
    """Resolve an exact PDF page inside ``chunk``, preferring PDF page cues and evidence match."""
    by_num = {p.page_num: p for p in chunk}
    if source_location:
        pdf_m = re.search(r"pdf\s+pages?\s*(\d+)", source_location, re.I)
        if pdf_m and int(pdf_m.group(1)) in by_num:
            return by_num[int(pdf_m.group(1))]
        for pm in re.finditer(r"pages?\s+(\d+)", source_location, re.I):
            t = int(pm.group(1))
            if t in by_num:
                return by_num[t]

    if preferred_tokens:
        best_p: PdfPageContent | None = None
        best_hits = 0
        for p in chunk:
            if _is_soil_cbr_lab_page(p.text):
                continue
            low_p = p.text.lower()
            hits = sum(1 for tok in preferred_tokens if tok and tok.lower() in low_p)
            if hits > best_hits:
                best_hits = hits
                best_p = p
        if best_p is not None:
            return best_p

    for p in chunk:
        if not _is_soil_cbr_lab_page(p.text):
            return p
    return chunk[0]


def _resolve_item_page(
    source_location: str | None,
    pages_by_num: dict[int, PdfPageContent] | None,
    default_page: PdfPageContent | None = None,
) -> tuple[int, str]:
    """Resolve an extracted item's own PDF page number & text from ``source_location``."""
    fallback_num = default_page.page_num if default_page is not None else 1
    fallback_text = default_page.text if default_page is not None else ""
    if source_location and pages_by_num:
        m = re.search(r"pages?\s+(\d+)", source_location, re.I)
        if m:
            target = int(m.group(1))
            pg = pages_by_num.get(target)
            if pg is not None:
                return pg.page_num, pg.text
    return fallback_num, fallback_text


async def _insert_provenance_span(
    conn: aiosqlite.Connection,
    span: ParsedProvenanceSpan,
) -> None:
    await conn.execute(
        """
        INSERT INTO provenance_spans (
            id, project_id, file_id, location_ref, page_num, sheet_name,
            cell_ref, bbox_json, raw_text, numeric_value
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            span.id,
            span.project_id,
            span.file_id,
            span.location_ref,
            span.page_num,
            span.sheet_name,
            span.cell_ref,
            span.bbox_json,
            span.raw_text,
            span.numeric_value,
        ),
    )


async def _persist_tcs_extraction(
    conn: aiosqlite.Connection,
    project_id: str,
    file_row: ManifestFileRow,
    page_num: int,
    page_text: str,
    extracted: TcsScheduleExtraction,
    stats: ExtractionStats,
    source_role_override: str | None = None,
    pages_by_num: dict[int, PdfPageContent] | None = None,
    seen_tcs_keys: set[tuple[str, float, float, str]] | None = None,
    reject_inferred: bool = False,
) -> None:
    source_role = source_role_override or file_row.artifact_role
    default_pg = PdfPageContent(
        page_num=page_num,
        text=page_text,
        char_count=len(page_text),
        needs_vision=False,
        tables=[],
    )
    for seg in extracted.segments:
        if reject_inferred and seg.source_location and "inferred" in seg.source_location.lower():
            continue
        start_m = parse_chainage(seg.start_chainage_raw) if seg.start_chainage_raw else None
        if start_m is None:
            start_m = seg.start_ch_m
        end_m = parse_chainage(seg.end_chainage_raw) if seg.end_chainage_raw else None
        if end_m is None:
            end_m = seg.end_ch_m
        if start_m is None or end_m is None:
            continue

        norm_tcs = normalize_tcs_code(seg.tcs_type)
        dedup_key = (source_role, round(start_m, 1), round(end_m, 1), norm_tcs)
        if seen_tcs_keys is not None:
            if dedup_key in seen_tcs_keys:
                continue
            seen_tcs_keys.add(dedup_key)

        item_pg_num, item_pg_text = _resolve_item_page(
            seg.source_location, pages_by_num, default_pg
        )
        length_m = round(end_m - start_m, 3)
        clean_raw = sanitize_pdf_text(seg.raw_text)
        raw_text = _anchor_raw_text(clean_raw, item_pg_text)
        cw_width = _sanitize_tcs_carriageway_width(norm_tcs, seg.carriageway_width_m, raw_text)

        prov_id = str(uuid.uuid4())
        span = ParsedProvenanceSpan(
            id=prov_id,
            project_id=project_id,
            file_id=file_row.id,
            location_ref=seg.source_location or f"Page {item_pg_num}",
            page_num=item_pg_num,
            sheet_name=None,
            cell_ref=None,
            bbox_json=None,
            raw_text=raw_text,
            numeric_value=cw_width if cw_width is not None else length_m,
        )
        await _insert_provenance_span(conn, span)
        stats.spans_inserted += 1

        await conn.execute(
            """
            INSERT INTO tcs_segments (
                id, project_id, source_role, chainage_system, start_ch_m, end_ch_m,
                length_m, tcs_type, carriageway_width_m, paved_shoulder_m,
                earthen_shoulder_m, provenance_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                project_id,
                source_role,
                seg.chainage_system,
                start_m,
                end_m,
                length_m,
                norm_tcs,
                cw_width,
                seg.paved_shoulder_m,
                seg.earthen_shoulder_m,
                prov_id,
            ),
        )
        stats.tcs_inserted += 1

        if any(
            val is not None
            for val in (seg.bc_mm, seg.dbm_mm, seg.wmm_mm, seg.gsb_mm, seg.pqc_mm, seg.dlc_mm)
        ):
            pav_type = "RIGID" if (seg.pqc_mm is not None or seg.dlc_mm is not None) else "FLEXIBLE"
            seg_elem = _infer_pavement_roadway_element(
                f"{seg.tcs_type} {raw_text}", pqc_mm=seg.pqc_mm
            )
            await conn.execute(
                """
                INSERT INTO pavement_designs (
                    id, project_id, source_role, pavement_type, roadway_element, chainage_system,
                    start_ch_m, end_ch_m, design_life_years, design_msa,
                    bc_mm, dbm_mm, wmm_mm, gsb_mm, pqc_mm, dlc_mm, provenance_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    project_id,
                    source_role,
                    pav_type,
                    seg_elem,
                    seg.chainage_system,
                    start_m,
                    end_m,
                    None,
                    None,
                    seg.bc_mm,
                    seg.dbm_mm,
                    seg.wmm_mm,
                    seg.gsb_mm,
                    seg.pqc_mm,
                    seg.dlc_mm,
                    prov_id,
                ),
            )


async def _persist_structures_extraction(
    conn: aiosqlite.Connection,
    project_id: str,
    file_row: ManifestFileRow,
    page_num: int,
    page_text: str,
    extracted: StructureScheduleExtraction,
    stats: ExtractionStats,
    pages_by_num: dict[int, PdfPageContent] | None = None,
    seen_struct_keys: set[tuple[str, str, float | None]] | None = None,
    persist_kpi: bool = True,
) -> None:
    default_pg = PdfPageContent(
        page_num=page_num,
        text=page_text,
        char_count=len(page_text),
        needs_vision=False,
        tables=[],
    )
    for item in extracted.structures:
        ch_m = parse_chainage(item.chainage_raw) if item.chainage_raw else None
        if ch_m is None:
            ch_m = item.chainage_m
        canonical_type = canonicalize_structure_type(item.structure_type)
        # Do not insert aggregate/summary prose rows into the itemized chainage structure table
        if ch_m is None and (
            "AGGREGATE" in canonical_type
            or "SUMMARY" in canonical_type
            or "LOCATIONS_NOT_STATED" in canonical_type
            or re.search(
                r"\b(?:count\s+stated|locations?\s+not\s+stated|provide\s+at\s+\d+|"
                r"stated\s+as\s+\d+|^\d+\s+proposed\b)\b",
                f"{item.proposed_action or ''} {item.source_location or ''}",
                re.I,
            )
        ):
            continue
        item_pg_num, item_pg_text = _resolve_item_page(
            item.source_location, pages_by_num, default_pg
        )
        if file_row.artifact_role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"}:
            pg_low_check = (item_pg_text or "").lower()
            item_meta = (
                f"{item.source_location or ''} {item.proposed_action or ''} {item.raw_text or ''}"
            ).lower()
            if ch_m is None:
                continue
            if (
                "work zone traffic management" in pg_low_check
                or "traffic management plan" in pg_low_check
                or "barricading" in pg_low_check
                or "structures with footpaths" in pg_low_check
                or "footpath width" in pg_low_check
                or "traffic management" in item_meta
                or "footpath" in item_meta
                or "temporary diversion" in item_meta
                or "retaining wall" in item_meta
                or "toe wall" in item_meta
                or "canal syphon" in item_meta
            ):
                continue
        dedup_key = (
            file_row.artifact_role,
            canonical_type,
            round(ch_m, 1) if ch_m is not None else None,
        )
        if seen_struct_keys is not None:
            if dedup_key in seen_struct_keys:
                continue
            seen_struct_keys.add(dedup_key)

        raw_text = _anchor_raw_text(sanitize_pdf_text(item.raw_text), item_pg_text)
        prov_id = str(uuid.uuid4())
        span = ParsedProvenanceSpan(
            id=prov_id,
            project_id=project_id,
            file_id=file_row.id,
            location_ref=item.source_location or f"Page {item_pg_num}",
            page_num=item_pg_num,
            sheet_name=None,
            cell_ref=None,
            bbox_json=None,
            raw_text=raw_text,
            numeric_value=item.vertical_clearance_m
            if item.vertical_clearance_m is not None
            else ch_m,
        )
        await _insert_provenance_span(conn, span)
        stats.spans_inserted += 1

        await conn.execute(
            """
            INSERT INTO structures (
                id, project_id, source_role, structure_type, chainage_system,
                chainage_m, span_arrangement, vertical_clearance_m, width_m,
                proposed_action, provenance_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                project_id,
                file_row.artifact_role,
                canonical_type,
                item.chainage_system,
                ch_m,
                item.span_arrangement,
                item.vertical_clearance_m,
                item.width_m,
                item.proposed_action,
                prov_id,
            ),
        )
        stats.structures_inserted += 1

    has_kpi = persist_kpi and (
        extracted.total_length_km is not None
        or any(
            val is not None
            for val in (
                extracted.culvert_count_stated,
                extracted.minor_bridge_count_stated,
                extracted.major_bridge_count_stated,
                extracted.vup_count_stated,
                extracted.lvup_count_stated,
                extracted.rob_count_stated,
                extracted.junction_count_stated,
                extracted.bus_bay_count_stated,
            )
        )
    )
    if has_kpi:
        prov_id = str(uuid.uuid4())
        total_len_m = (
            round(extracted.total_length_km * 1000.0, 3)
            if extracted.total_length_km is not None
            else None
        )
        raw_summary = _anchor_raw_text(
            f"Total Length: {extracted.total_length_km} km"
            if extracted.total_length_km is not None
            else "Summary Counts",
            page_text,
        )
        await _insert_provenance_span(
            conn,
            ParsedProvenanceSpan(
                id=prov_id,
                project_id=project_id,
                file_id=file_row.id,
                location_ref=f"Page {page_num}",
                page_num=page_num,
                sheet_name=None,
                cell_ref=None,
                bbox_json=None,
                raw_text=raw_summary,
                numeric_value=total_len_m,
            ),
        )
        stats.spans_inserted += 1
        await conn.execute(
            """
            INSERT INTO summary_kpis (
                id, project_id, source_role, total_length_m, total_cost_cr,
                culvert_count, minor_bridge_count, major_bridge_count,
                vup_count, lvup_count, rob_count, junction_count, bus_bay_count,
                provenance_id, kpi_provenance_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}')
            """,
            (
                str(uuid.uuid4()),
                project_id,
                file_row.artifact_role,
                total_len_m,
                None,
                extracted.culvert_count_stated,
                extracted.minor_bridge_count_stated,
                extracted.major_bridge_count_stated,
                extracted.vup_count_stated,
                extracted.lvup_count_stated,
                extracted.rob_count_stated,
                extracted.junction_count_stated,
                extracted.bus_bay_count_stated,
                prov_id,
            ),
        )


async def _persist_chainage_mapping(
    conn: aiosqlite.Connection,
    project_id: str,
    file_row: ManifestFileRow,
    page_num: int,
    page_text: str,
    extracted: ChainageMappingExtraction,
    stats: ExtractionStats,
    pages_by_num: dict[int, PdfPageContent] | None = None,
) -> None:
    default_pg = PdfPageContent(
        page_num=page_num,
        text=page_text,
        char_count=len(page_text),
        needs_vision=False,
        tables=[],
    )
    for item in extracted.mappings:
        ex_m = parse_chainage(item.existing_ch_raw) if item.existing_ch_raw else None
        if ex_m is None:
            ex_m = item.existing_ch_m
        des_m = parse_chainage(item.design_ch_raw) if item.design_ch_raw else None
        if des_m is None:
            des_m = item.design_ch_m
        if ex_m is None or des_m is None:
            continue

        item_pg_num, item_pg_text = _resolve_item_page(
            item.source_location, pages_by_num, default_pg
        )
        prov_id = str(uuid.uuid4())
        await _insert_provenance_span(
            conn,
            ParsedProvenanceSpan(
                id=prov_id,
                project_id=project_id,
                file_id=file_row.id,
                location_ref=item.source_location or f"Page {item_pg_num}",
                page_num=item_pg_num,
                sheet_name=None,
                cell_ref=None,
                bbox_json=None,
                raw_text=_anchor_raw_text(sanitize_pdf_text(item.raw_text), item_pg_text),
                numeric_value=des_m,
            ),
        )
        stats.spans_inserted += 1
        await conn.execute(
            """
            INSERT INTO chainage_mapping (id, project_id, existing_ch_m, design_ch_m, provenance_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (str(uuid.uuid4()), project_id, ex_m, des_m, prov_id),
        )


async def _extract_pdf_file(
    conn: aiosqlite.Connection,
    project_id: str,
    file_row: ManifestFileRow,
    llm_client: LlmClient,
    settings: Settings,
    enable_cad_tile_sniper: bool,
    stats: ExtractionStats,
) -> tuple[str | None, str | None]:
    """Extract structured artifacts from a PDF: deterministic full-scan + bounded Luna/Terra."""
    role = file_row.artifact_role

    # Per PRD Section 2.2 Cut List: never full-rasterize Plan & Profile or Road Furniture CAD PDFs
    if role in {"PLAN_PROFILE_CAD", "ROAD_FURNITURE_CAD", "CAD_DRAWING_OTHER"}:
        return None, None

    detected_irc: str | None = None
    detected_terrain: str | None = None
    vision_pages_used = 0

    seen_pav_keys: set[tuple[Any, ...]] = set()

    async def _persist_pavement_obj(
        pav: PavementDesignExtraction,
        page: PdfPageContent,
        role_override: str | None = None,
    ) -> None:
        if not any(
            getattr(pav, f) is not None
            for f in (
                "design_life_years",
                "design_msa",
                "bc_mm",
                "dbm_mm",
                "wmm_mm",
                "gsb_mm",
                "pqc_mm",
                "dlc_mm",
            )
        ):
            return
        effective_role = role_override or ("PAVEMENT_DESIGN" if role == "PAVEMENT_DESIGN" else role)

        raw_type_low = (pav.pavement_type or "").lower()
        has_flex_vals = pav.bc_mm is not None or pav.dbm_mm is not None or pav.wmm_mm is not None
        has_rigid_vals = pav.pqc_mm is not None or pav.dlc_mm is not None

        # Normalize ambiguous/verbose mixed LLM rows cleanly into separate Flexible vs Rigid rows
        sub_objs: list[tuple[str, PavementDesignExtraction]] = []
        if has_flex_vals and has_rigid_vals:
            flex_sub = pav.model_copy(
                update={
                    "pavement_type": "FLEXIBLE",
                    "roadway_element": _infer_pavement_roadway_element(
                        f"{pav.pavement_type} {pav.source_location} {pav.raw_text}",
                        pqc_mm=None,
                        is_flexible=True,
                    )
                    if pav.roadway_element == "MCW"
                    else pav.roadway_element,
                    "pqc_mm": None,
                    "dlc_mm": None,
                }
            )
            rigid_ctx = (
                f"{pav.pavement_type} {pav.source_location} {pav.raw_text} "
                f"{page.text if (pav.pqc_mm is not None and 200.0 <= pav.pqc_mm <= 255.0) else ''}"
            )
            rigid_elem: Literal["MCW", "SLIP_SERVICE_ROAD"] = (
                "SLIP_SERVICE_ROAD"
                if (
                    pav.roadway_element == "SLIP_SERVICE_ROAD"
                    or _infer_pavement_roadway_element(rigid_ctx, pqc_mm=pav.pqc_mm)
                    == "SLIP_SERVICE_ROAD"
                )
                else "MCW"
            )
            rigid_sub = pav.model_copy(
                update={
                    "pavement_type": "RIGID",
                    "roadway_element": rigid_elem,
                    "bc_mm": None,
                    "dbm_mm": None,
                    "wmm_mm": None,
                }
            )
            sub_objs.extend([("FLEXIBLE", flex_sub), ("RIGID", rigid_sub)])
        else:
            is_flex_text = "flexible" in raw_type_low and "rigid" not in raw_type_low
            is_rigid_text = "rigid" in raw_type_low and "flexible" not in raw_type_low
            norm_type = (
                "RIGID"
                if (has_rigid_vals or is_rigid_text)
                else ("FLEXIBLE" if (has_flex_vals or is_flex_text) else "UNSPECIFIED")
            )
            elem_ctx = f"{pav.pavement_type} {pav.source_location} {pav.raw_text}"
            if (
                norm_type == "RIGID"
                and pav.pqc_mm is not None
                and 200.0 <= pav.pqc_mm <= 255.0
            ):
                elem_ctx = f"{elem_ctx} {page.text}"
            inferred_elem = _infer_pavement_roadway_element(
                elem_ctx,
                pqc_mm=pav.pqc_mm,
                is_flexible=(norm_type == "FLEXIBLE"),
            )
            is_slip = (
                pav.roadway_element == "SLIP_SERVICE_ROAD"
                or inferred_elem == "SLIP_SERVICE_ROAD"
            )
            final_elem: Literal["MCW", "SLIP_SERVICE_ROAD"] = (
                "SLIP_SERVICE_ROAD" if is_slip else "MCW"
            )
            sub_objs.append(
                (
                    norm_type,
                    pav.model_copy(
                        update={"pavement_type": norm_type, "roadway_element": final_elem}
                    ),
                )
            )

        for norm_type, norm_pav in sub_objs:
            pav_key = (
                effective_role,
                norm_pav.pavement_type,
                norm_pav.roadway_element,
                norm_pav.design_life_years,
                norm_pav.design_msa,
                norm_pav.bc_mm,
                norm_pav.dbm_mm,
                norm_pav.wmm_mm,
                norm_pav.gsb_mm,
                norm_pav.pqc_mm,
                norm_pav.dlc_mm,
            )
            if pav_key in seen_pav_keys:
                continue
            seen_pav_keys.add(pav_key)

            clean_cand = sanitize_pdf_text(norm_pav.raw_text)
            req_nums = [
                f"{val:g}"
                for val in (
                    norm_pav.design_msa,
                    norm_pav.bc_mm,
                    norm_pav.dbm_mm,
                    norm_pav.wmm_mm,
                    norm_pav.gsb_mm,
                    norm_pav.pqc_mm,
                    norm_pav.dlc_mm,
                )
                if val is not None
            ]

            # Preserve multi-cell verbatim table extractions directly without single-line shrinking
            if clean_cand and "|" in clean_cand and ";" in clean_cand and (
                not req_nums or all(tok in clean_cand for tok in req_nums)
            ):
                anchored_raw = clean_cand
            else:
                anchored_raw = _anchor_raw_text(clean_cand, page.text)
                if req_nums and any(tok not in anchored_raw for tok in req_nums):
                    matched_lines: list[str] = []
                    # Check structured tables on THIS exact page first (e.g. Table 9-1 / 9-2)
                    for tbl in page.tables:
                        tbl_str = " ; ".join(
                            " | ".join(c.strip() for c in r if c and c.strip())
                            for r in tbl
                            if any(c and c.strip() for c in r)
                        )
                        if tbl_str and all(tok in tbl_str for tok in req_nums):
                            tbl_low = tbl_str.lower()
                            if norm_type == "FLEXIBLE" and "pqc" in tbl_low and "bc" not in tbl_low:
                                continue
                            if norm_type == "RIGID" and "bc" in tbl_low and "pqc" not in tbl_low:
                                continue
                            cap = _match_pavement_table_caption(page.text, tbl)
                            anchored_raw = f"{cap} | {tbl_str}" if cap else tbl_str
                            break
                    if any(tok not in anchored_raw for tok in req_nums):
                        # Only inspect lines on THIS exact page (never cross-page PQC pollution)
                        page_lines = [
                            sanitize_pdf_text(ln) for ln in (page.text or "").splitlines()
                        ]
                        for idx_ln, clean_ln in enumerate(page_lines):
                            if not clean_ln:
                                continue
                            ln_low = clean_ln.lower()
                            if norm_type == "FLEXIBLE" and "pqc" in ln_low and "bc" not in ln_low:
                                continue
                            if any(
                                re.search(rf"\b{re.escape(tok)}\b", clean_ln) for tok in req_nums
                            ):
                                ctx_prev = page_lines[idx_ln - 1] if idx_ln > 0 else ""
                                joined = (
                                    f"{ctx_prev} {clean_ln}".strip()
                                    if ctx_prev and len(ctx_prev) < 60
                                    else clean_ln
                                )
                                if joined not in matched_lines and joined not in anchored_raw:
                                    matched_lines.append(joined)
                                if len(matched_lines) >= 6:
                                    break
                        if matched_lines:
                            anchored_raw = f"{anchored_raw} | {' ; '.join(matched_lines)}"

            prov_id = str(uuid.uuid4())
            await _insert_provenance_span(
                conn,
                ParsedProvenanceSpan(
                    id=prov_id,
                    project_id=project_id,
                    file_id=file_row.id,
                    location_ref=norm_pav.source_location or f"Page {page.page_num}",
                    page_num=page.page_num,
                    sheet_name=None,
                    cell_ref=None,
                    bbox_json=None,
                    raw_text=anchored_raw[:1200],
                    numeric_value=norm_pav.design_msa or norm_pav.dbm_mm or norm_pav.pqc_mm,
                ),
            )
            stats.spans_inserted += 1
            await conn.execute(
                """
                INSERT INTO pavement_designs (
                    id, project_id, source_role, pavement_type, roadway_element, chainage_system,
                    start_ch_m, end_ch_m, design_life_years, design_msa,
                    bc_mm, dbm_mm, wmm_mm, gsb_mm, pqc_mm, dlc_mm, provenance_id
                ) VALUES (?, ?, ?, ?, ?, 'unspecified', NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    project_id,
                    effective_role,
                    norm_pav.pavement_type,
                    norm_pav.roadway_element,
                    norm_pav.design_life_years,
                    norm_pav.design_msa,
                    norm_pav.bc_mm,
                    norm_pav.dbm_mm,
                    norm_pav.wmm_mm,
                    norm_pav.gsb_mm,
                    norm_pav.pqc_mm,
                    norm_pav.dlc_mm,
                    prov_id,
                ),
            )

    if role == "TCS_DRAWING":
        if not enable_cad_tile_sniper:
            return None, None
        seen_tcs_drawing: set[tuple[str, float, float, str]] = set()
        for page in stream_pdf_pages(
            file_row.abs_path,
            extract_tables=False,
            min_text_chars_per_page=settings.pdf_min_text_chars_per_page,
        ):
            if vision_pages_used >= MAX_CAD_PLATES_PER_FILE:
                break
            crop = render_page_crop(
                file_row.abs_path,
                page_num=page.page_num,
                project_id=project_id,
                data_dir=settings.resolve_path(settings.data_dir),
                dpi=200,
                file_tag=file_row.id,
            )
            vision_pages_used += 1
            plate: TcsPlateDimensionExtraction | None = None
            if llm_client.is_configured:
                plate = await llm_client.parse_vision_structured(
                    model=settings.openai_model_vision,
                    instructions=(
                        "Extract Typical Cross Section (TCS) chainage limits, widths (m), "
                        "and pavement crust thicknesses (mm) verbatim from this drawing plate. "
                        "Set roadway_element='SLIP_SERVICE_ROAD' if the crust belongs "
                        "to a service or slip road (such as 230 mm PQC), or 'MCW' if it belongs "
                        "to the Main Carriageway."
                    ),
                    prompt=(
                        f"File: {file_row.file_name}, Page: {page.page_num}. "
                        "Return null for unclear fields."
                    ),
                    image_bytes=crop.file_path.read_bytes(),
                    text_format=TcsPlateDimensionExtraction,
                    conn=conn,
                )
            if plate is not None:
                segs: list[TcsSegmentItem] = []
                for s in plate.segments:
                    s_m = (
                        parse_chainage(s.start_chainage_raw)
                        if s.start_chainage_raw
                        else s.start_ch_m
                    )
                    e_m = parse_chainage(s.end_chainage_raw) if s.end_chainage_raw else s.end_ch_m
                    if s_m is not None and e_m is not None:
                        segs.append(s)
                if not segs and (plate.start_ch_m is not None or plate.chainage_range_raw):
                    s_raw = plate.chainage_range_raw or ""
                    interval = parse_chainage_interval(s_raw) if s_raw else None
                    s_m = interval[0] if interval else plate.start_ch_m
                    e_m = interval[1] if interval else plate.end_ch_m
                    if s_m is not None and e_m is not None:
                        segs.append(
                            TcsSegmentItem(
                                chainage_system=plate.chainage_system,
                                start_chainage_raw=s_raw or f"{s_m}",
                                end_chainage_raw=s_raw or f"{e_m}",
                                start_ch_m=s_m,
                                end_ch_m=e_m,
                                tcs_type=plate.tcs_type or "TCS-Plate",
                                carriageway_width_m=plate.carriageway_width_m,
                                paved_shoulder_m=plate.paved_shoulder_m,
                                earthen_shoulder_m=plate.earthen_shoulder_m,
                                bc_mm=plate.bc_mm,
                                dbm_mm=plate.dbm_mm,
                                wmm_mm=plate.wmm_mm,
                                gsb_mm=plate.gsb_mm,
                                pqc_mm=plate.pqc_mm,
                                dlc_mm=plate.dlc_mm,
                                source_location=plate.source_location or f"Page {page.page_num}",
                                raw_text=plate.raw_text,
                            )
                        )
                if segs:
                    await _persist_tcs_extraction(
                        conn,
                        project_id,
                        file_row,
                        page.page_num,
                        page.text,
                        TcsScheduleExtraction(segments=segs),
                        stats,
                        source_role_override="TCS_DRAWING",
                        seen_tcs_keys=seen_tcs_drawing,
                    )
                elif any(
                    val is not None
                    for val in (
                        plate.bc_mm,
                        plate.dbm_mm,
                        plate.wmm_mm,
                        plate.gsb_mm,
                        plate.pqc_mm,
                        plate.dlc_mm,
                    )
                ):
                    pav_t: Literal["FLEXIBLE", "RIGID", "UNSPECIFIED"] = (
                        "RIGID"
                        if (plate.pqc_mm is not None or plate.dlc_mm is not None)
                        and plate.bc_mm is None
                        and plate.dbm_mm is None
                        else "FLEXIBLE"
                    )
                    await _persist_pavement_obj(
                        PavementDesignExtraction(
                            pavement_type=pav_t,
                            roadway_element=plate.roadway_element,
                            bc_mm=plate.bc_mm,
                            dbm_mm=plate.dbm_mm,
                            wmm_mm=plate.wmm_mm,
                            gsb_mm=plate.gsb_mm,
                            pqc_mm=plate.pqc_mm,
                            dlc_mm=plate.dlc_mm,
                            source_location=plate.source_location or f"Page {page.page_num}",
                            raw_text=plate.raw_text,
                        ),
                        page,
                        role_override="TCS_DRAWING",
                    )
            if page.text.strip():
                det_tcs = extract_tcs_deterministic(page, source_role="TCS_DRAWING")
                if det_tcs.segments:
                    await _persist_tcs_extraction(
                        conn,
                        project_id,
                        file_row,
                        page.page_num,
                        page.text,
                        det_tcs,
                        stats,
                        source_role_override="TCS_DRAWING",
                        seen_tcs_keys=seen_tcs_drawing,
                    )
                for dpav in extract_pavement_designs_deterministic(page):
                    await _persist_pavement_obj(dpav, page, role_override="TCS_DRAWING")
        return None, None

    selected_page_nums, vision_page_nums, (any_84, any_73, any_4lane_upg) = (
        _scan_and_select_pdf_pages(
            file_row.abs_path,
            role=role,
            min_text_chars_per_page=settings.pdf_min_text_chars_per_page,
        )
    )

    schedule_d_override_irc: Literal["IRC_SP_73_2018", "IRC_SP_84_2019"] | None = None
    if role in {"SCHEDULE_D", "CONTRACT_SCHEDULES"}:
        if (any_84 or any_4lane_upg) and any_73:
            logger.warning(
                "Schedule D internal IRC conflict detected in '%s': both IRC:SP:73-2018 and "
                "4-lane upgradation / IRC:SP:84-2019 cues present; selecting IRC_SP_84_2019.",
                file_row.file_name,
            )
            schedule_d_override_irc = "IRC_SP_84_2019"
            detected_irc = "IRC_SP_84_2019"
        elif any_84 or any_4lane_upg:
            schedule_d_override_irc = "IRC_SP_84_2019"
            detected_irc = "IRC_SP_84_2019"
        elif any_73:
            schedule_d_override_irc = "IRC_SP_73_2018"
            detected_irc = "IRC_SP_73_2018"

    seen_tcs_keys: set[tuple[str, float, float, str]] = set()
    seen_struct_keys: set[tuple[str, str, float | None]] = set()
    seen_cmap_keys: set[tuple[float, float]] = set()
    seen_speed_zone_keys: set[tuple[float, float, float]] = set()

    if vision_page_nums:
        for page in stream_pdf_pages(
            file_row.abs_path,
            page_numbers=vision_page_nums[:MAX_VISION_PAGES_PER_PDF],
            extract_tables=False,
            min_text_chars_per_page=settings.pdf_min_text_chars_per_page,
        ):
            crop = render_page_crop(
                file_row.abs_path,
                page_num=page.page_num,
                project_id=project_id,
                data_dir=settings.resolve_path(settings.data_dir),
                dpi=200,
                file_tag=file_row.id,
            )
            vision_pages_used += 1
            if llm_client.is_configured:
                vision_plate = await llm_client.parse_vision_structured(
                    model=settings.openai_model_vision,
                    instructions=(
                        "Extract any TCS segments, structure items, or pavement dimensions "
                        "visible on this scanned engineering schedule/drawing page."
                    ),
                    prompt=f"File: {file_row.file_name}, Role: {role}, Page: {page.page_num}.",
                    image_bytes=crop.file_path.read_bytes(),
                    text_format=TcsPlateDimensionExtraction,
                    conn=conn,
                )
                if vision_plate is not None:
                    if vision_plate.segments and role in _AUTHORITATIVE_TCS_ROLES:
                        await _persist_tcs_extraction(
                            conn,
                            project_id,
                            file_row,
                            page.page_num,
                            vision_plate.raw_text,
                            TcsScheduleExtraction(segments=vision_plate.segments),
                            stats,
                            seen_tcs_keys=seen_tcs_keys,
                        )
                    if vision_plate.structures:
                        await _persist_structures_extraction(
                            conn,
                            project_id,
                            file_row,
                            page.page_num,
                            vision_plate.raw_text,
                            StructureScheduleExtraction(structures=vision_plate.structures),
                            stats,
                            seen_struct_keys=seen_struct_keys,
                        )

    if not selected_page_nums:
        return detected_irc, detected_terrain

    selected_pages = list(
        stream_pdf_pages(
            file_row.abs_path,
            page_numbers=selected_page_nums,
            extract_tables=True,
            min_text_chars_per_page=settings.pdf_min_text_chars_per_page,
        )
    )
    pages_by_num: dict[int, PdfPageContent] = {p.page_num: p for p in selected_pages}

    tcs_table_state: dict[str, Any] = {}
    struct_state: dict[str, Any] = {}
    cad_page_nums: set[int] = set()
    sec2_10_page_nums: set[int] = set()
    det_tcs_pages: set[int] = set()
    sched_d_length_km: float | None = None
    sched_d_length_span_page: PdfPageContent | None = None
    sched_d_length_raw: str = ""
    sp73_citation: tuple[int, str, str] | None = None
    sp84_citation: tuple[int, str, str] | None = None
    sp84_is_exact: bool = False
    file_kpi_agg: StructureScheduleExtraction | None = None
    file_kpi_page: PdfPageContent | None = None

    async def _persist_schedule_d_obj(
        sched_d: ScheduleDParamsExtraction,
        page: PdfPageContent,
        emit_length_kpi: bool = False,
    ) -> None:
        nonlocal detected_irc, detected_terrain
        nonlocal sched_d_length_km, sched_d_length_span_page, sched_d_length_raw
        effective_irc = schedule_d_override_irc or sched_d.detected_irc_standard
        if effective_irc:
            detected_irc = effective_irc
        if sched_d.terrain_class != "UNKNOWN":
            detected_terrain = sched_d.terrain_class

        if (
            any(
                v is not None
                for v in (effective_irc, sched_d.design_speed_kmph, sched_d.total_length_km)
            )
            or sched_d.terrain_class != "UNKNOWN"
        ):
            prov_id = str(uuid.uuid4())
            await _insert_provenance_span(
                conn,
                ParsedProvenanceSpan(
                    id=prov_id,
                    project_id=project_id,
                    file_id=file_row.id,
                    location_ref=sched_d.source_location or f"Page {page.page_num}",
                    page_num=page.page_num,
                    sheet_name=None,
                    cell_ref=None,
                    bbox_json=None,
                    raw_text=_anchor_raw_text(sanitize_pdf_text(sched_d.raw_text), page.text),
                    numeric_value=sched_d.design_speed_kmph or sched_d.total_length_km,
                ),
            )
            stats.spans_inserted += 1
            if sched_d.total_length_km is not None:
                if sched_d_length_km is None:
                    sched_d_length_km = sched_d.total_length_km
                    sched_d_length_span_page = page
                    sched_d_length_raw = sched_d.raw_text
                if emit_length_kpi:
                    await conn.execute(
                        """
                        INSERT INTO summary_kpis (
                            id, project_id, source_role, total_length_m, provenance_id,
                            kpi_provenance_json
                        ) VALUES (?, ?, ?, ?, ?, '{}')
                        """,
                        (
                            str(uuid.uuid4()),
                            project_id,
                            "SCHEDULE_D",
                            round(sched_d.total_length_km * 1000.0, 3),
                            prov_id,
                        ),
                    )

        for zone in sched_d.speed_deviation_zones:
            z_s_m = (
                parse_chainage(zone.start_chainage_raw)
                if zone.start_chainage_raw
                else zone.start_ch_m
            )
            z_e_m = (
                parse_chainage(zone.end_chainage_raw)
                if zone.end_chainage_raw
                else zone.end_ch_m
            )
            if z_s_m is None or z_e_m is None:
                continue
            z_len_m = zone.length_m if zone.length_m is not None else round(z_e_m - z_s_m, 3)
            z_key = (round(z_s_m, 1), round(z_e_m, 1), round(zone.speed_kmph, 1))
            if z_key in seen_speed_zone_keys:
                continue
            seen_speed_zone_keys.add(z_key)
            z_prov_id = str(uuid.uuid4())
            z_pg_num, z_pg_text = _resolve_item_page(zone.source_location, pages_by_num, page)
            await _insert_provenance_span(
                conn,
                ParsedProvenanceSpan(
                    id=z_prov_id,
                    project_id=project_id,
                    file_id=file_row.id,
                    location_ref=zone.source_location or f"Page {z_pg_num}",
                    page_num=z_pg_num,
                    sheet_name=None,
                    cell_ref=None,
                    bbox_json=None,
                    raw_text=_anchor_raw_text(sanitize_pdf_text(zone.raw_text), z_pg_text),
                    numeric_value=zone.speed_kmph,
                ),
            )
            stats.spans_inserted += 1
            await conn.execute(
                """
                INSERT INTO schedule_d_speed_zones (
                    id, project_id, start_ch_m, end_ch_m, length_m,
                    speed_kmph, zone_label, provenance_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    project_id,
                    z_s_m,
                    z_e_m,
                    z_len_m,
                    zone.speed_kmph,
                    zone.zone_label,
                    z_prov_id,
                ),
            )

    async def _persist_traffic_obj(
        traf: TrafficSurveyExtraction,
        page: PdfPageContent,
    ) -> None:
        if not any(
            getattr(traf, f) is not None
            for f in ("design_life_years", "cbr_pct", "projected_msa", "design_msa")
        ):
            return
        prov_id = str(uuid.uuid4())
        await _insert_provenance_span(
            conn,
            ParsedProvenanceSpan(
                id=prov_id,
                project_id=project_id,
                file_id=file_row.id,
                location_ref=traf.source_location or f"Page {page.page_num}",
                page_num=page.page_num,
                sheet_name=None,
                cell_ref=None,
                bbox_json=None,
                raw_text=_anchor_raw_text(sanitize_pdf_text(traf.raw_text), page.text),
                numeric_value=traf.design_msa or traf.projected_msa,
            ),
        )
        stats.spans_inserted += 1
        await conn.execute(
            """
            INSERT INTO traffic_surveys (
                id, project_id, design_life_years, cbr_pct, projected_msa,
                design_msa, growth_rate_pct, traffic_lane_config, provenance_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                project_id,
                traf.design_life_years,
                traf.cbr_pct,
                traf.projected_msa,
                traf.design_msa,
                traf.growth_rate_pct,
                traf.traffic_lane_config,
                prov_id,
            ),
        )

    def _dedup_cmap(ext: ChainageMappingExtraction) -> ChainageMappingExtraction:
        unique: list[ChainageOffsetItem] = []
        for item in ext.mappings:
            ex_m = (
                parse_chainage(item.existing_ch_raw)
                if item.existing_ch_raw
                else item.existing_ch_m
            )
            des_m = (
                parse_chainage(item.design_ch_raw)
                if item.design_ch_raw
                else item.design_ch_m
            )
            if ex_m is None or des_m is None:
                continue
            key = (round(ex_m, 2), round(des_m, 2))
            if key not in seen_cmap_keys:
                seen_cmap_keys.add(key)
                unique.append(item)
        return ChainageMappingExtraction(mappings=unique)

    # 1. Deterministic pass FIRST across ALL selected pages (handles multi-page Tier-2 schedules)
    for page in selected_pages:
        page_low = page.text.lower()

        if role == "SCHEDULE_D" or (
            role == "CONTRACT_SCHEDULES"
            and any(
                k in page_low
                for k in ("irc:sp", "irc sp", "design speed", "terrain", "deviation")
            )
        ):
            m84, m73, m4upg = _detect_irc_mentions(page.text)
            if m73 and sp73_citation is None:
                m_line = re.search(
                    r"[^\n]*(?:IRC\s*[:\-\s]*SP\s*[:\-\s]*73|Two\s+Laning)[^\n]*",
                    page.text,
                    re.I,
                )
                snip73 = sanitize_pdf_text(m_line.group(0) if m_line else page.text[:250])
                p73_id = str(uuid.uuid4())
                await _insert_provenance_span(
                    conn,
                    ParsedProvenanceSpan(
                        id=p73_id,
                        project_id=project_id,
                        file_id=file_row.id,
                        location_ref=f"Page {page.page_num}",
                        page_num=page.page_num,
                        sheet_name=None,
                        cell_ref=None,
                        bbox_json=None,
                        raw_text=_anchor_raw_text(snip73, page.text),
                        numeric_value=73.0,
                    ),
                )
                stats.spans_inserted += 1
                sp73_citation = (page.page_num, snip73, p73_id)
            explicit_sp84 = bool(re.search(r"IRC\s*[:\-\s]*SP\s*[:\-\s]*84", page.text, re.I))
            if explicit_sp84 or (m4upg and sp84_citation is None):
                if explicit_sp84 and sp84_is_exact:
                    pass
                elif explicit_sp84 or sp84_citation is None:
                    m_line = re.search(
                        r"[^\n]*(?:IRC\s*[:\-\s]*SP\s*[:\-\s]*84|Four\s+Laning)[^\n]*",
                        page.text,
                        re.I,
                    )
                    snip84 = sanitize_pdf_text(m_line.group(0) if m_line else page.text[:250])
                    p84_id = str(uuid.uuid4())
                    await _insert_provenance_span(
                        conn,
                        ParsedProvenanceSpan(
                            id=p84_id,
                            project_id=project_id,
                            file_id=file_row.id,
                            location_ref=f"Page {page.page_num}",
                            page_num=page.page_num,
                            sheet_name=None,
                            cell_ref=None,
                            bbox_json=None,
                            raw_text=_anchor_raw_text(snip84, page.text),
                            numeric_value=84.0,
                        ),
                    )
                    stats.spans_inserted += 1
                    sp84_citation = (page.page_num, snip84, p84_id)
                    if explicit_sp84:
                        sp84_is_exact = True

            det_d = extract_schedule_d_deterministic(page)
            await _persist_schedule_d_obj(det_d, page, emit_length_kpi=False)

        if role == "PAVEMENT_DESIGN" or (
            role in {"DRAFT_DPR", "TECHNICAL_REPORT_OTHER"}
            and any(k in page_low for k in ("pavement", "dbm", "gsb", "pqc", "crust"))
        ):
            for dpav in extract_pavement_designs_deterministic(page):
                await _persist_pavement_obj(dpav, page)

        if role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"}:
            for sbpav in extract_schedule_b_pavement_deterministic(page):
                await _persist_pavement_obj(sbpav, page, role_override=role)

        if role == "TRAFFIC_SURVEY" or (
            role in {"DRAFT_DPR", "TECHNICAL_REPORT_OTHER"}
            and any(
                k in page_low
                for k in ("projected msa", "design msa", "traffic survey", "aadt", "cumulative msa")
            )
        ):
            det_traf = extract_traffic_deterministic(page)
            if det_traf is not None:
                await _persist_traffic_obj(det_traf, page)

        # TCS ingestion restricted strictly to authoritative Main CW sources
        if role == "TCS_SCHEDULE":
            if _is_tcs_cad_drawing_page(page):
                cad_page_nums.add(page.page_num)
                for dpav in extract_pavement_designs_deterministic(page):
                    await _persist_pavement_obj(dpav, page, role_override="TCS_DRAWING")
            else:
                det_tcs = extract_tcs_deterministic(
                    page, table_state=tcs_table_state, source_role=role
                )
                if det_tcs.segments:
                    det_tcs_pages.add(page.page_num)
                    await _persist_tcs_extraction(
                        conn,
                        project_id,
                        file_row,
                        page.page_num,
                        page.text,
                        det_tcs,
                        stats,
                        pages_by_num=pages_by_num,
                        seen_tcs_keys=seen_tcs_keys,
                    )
                elif det_tcs.total_length_km is not None:
                    prov_id = str(uuid.uuid4())
                    len_m = round(det_tcs.total_length_km * 1000.0, 3)
                    await _insert_provenance_span(
                        conn,
                        ParsedProvenanceSpan(
                            id=prov_id,
                            project_id=project_id,
                            file_id=file_row.id,
                            location_ref=f"Page {page.page_num}",
                            page_num=page.page_num,
                            sheet_name=None,
                            cell_ref=None,
                            bbox_json=None,
                            raw_text=_anchor_raw_text(
                                f"Total Length {det_tcs.total_length_km}", page.text
                            ),
                            numeric_value=len_m,
                        ),
                    )
                    stats.spans_inserted += 1
                    await conn.execute(
                        """
                        INSERT INTO summary_kpis (
                            id, project_id, source_role, total_length_m, provenance_id,
                            kpi_provenance_json
                        ) VALUES (?, ?, ?, ?, ?, '{}')
                        """,
                        (str(uuid.uuid4()), project_id, role, len_m, prov_id),
                    )
        elif role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"}:
            was_active_2_10 = bool(tcs_table_state.get("active_tcs_table"))
            has_2_10_hdr = bool(_TCS_SECTION_2_10_RE.search(page.text or ""))
            det_tcs = extract_tcs_deterministic(
                page, table_state=tcs_table_state, source_role=role
            )
            still_active = bool(was_active_2_10 and tcs_table_state.get("active_tcs_table"))
            if det_tcs.segments or has_2_10_hdr or still_active:
                sec2_10_page_nums.add(page.page_num)
            if det_tcs.segments:
                det_tcs_pages.add(page.page_num)
                await _persist_tcs_extraction(
                    conn,
                    project_id,
                    file_row,
                    page.page_num,
                    page.text,
                    det_tcs,
                    stats,
                    pages_by_num=pages_by_num,
                    seen_tcs_keys=seen_tcs_keys,
                )

        if (
            "existing" in page_low
            and "design" in page_low
            and ("chainage" in page_low or "offset" in page_low)
        ):
            det_cmap = _dedup_cmap(extract_chainage_mapping_deterministic(page))
            if det_cmap.mappings:
                await _persist_chainage_mapping(
                    conn,
                    project_id,
                    file_row,
                    page.page_num,
                    page.text,
                    det_cmap,
                    stats,
                    pages_by_num=pages_by_num,
                )

        if role in {"SCHEDULE_A", "SCHEDULE_B", "SCHEDULE_C", "CONTRACT_SCHEDULES", "DRAFT_DPR"}:
            if any(
                k in page_low
                for k in (
                    "culvert",
                    "bridge",
                    "vup",
                    "lvup",
                    "rob",
                    "rub",
                    "junction",
                    "intersection",
                    "bus bay",
                    "bus shelter",
                    "truck lay",
                    "toll plaza",
                    "total length",
                    "project length",
                    "summary",
                    "salient features",
                )
            ):
                det_struct = extract_structures_deterministic(
                    page, struct_state=struct_state, source_role=role
                )
                has_any_kpi = det_struct.total_length_km is not None or any(
                    getattr(det_struct, f) is not None
                    for f in (
                        "culvert_count_stated",
                        "minor_bridge_count_stated",
                        "major_bridge_count_stated",
                        "vup_count_stated",
                        "lvup_count_stated",
                        "rob_count_stated",
                        "junction_count_stated",
                        "bus_bay_count_stated",
                    )
                )
                if has_any_kpi:
                    file_kpi_agg = det_struct
                    file_kpi_page = page
                if det_struct.structures:
                    await _persist_structures_extraction(
                        conn,
                        project_id,
                        file_row,
                        page.page_num,
                        page.text,
                        det_struct,
                        stats,
                        pages_by_num=pages_by_num,
                        seen_struct_keys=seen_struct_keys,
                        persist_kpi=False,
                    )

    # Flush consolidated per-file Summary KPI row (preserving exact per-metric span IDs)
    if role in {"SCHEDULE_D", "CONTRACT_SCHEDULES"} and sched_d_length_km is not None:
        len_pg = sched_d_length_span_page or selected_pages[0]
        len_prov_id = str(uuid.uuid4())
        len_m = round(sched_d_length_km * 1000.0, 3)
        await _insert_provenance_span(
            conn,
            ParsedProvenanceSpan(
                id=len_prov_id,
                project_id=project_id,
                file_id=file_row.id,
                location_ref=f"Page {len_pg.page_num}",
                page_num=len_pg.page_num,
                sheet_name=None,
                cell_ref=None,
                bbox_json=None,
                raw_text=_anchor_raw_text(
                    sanitize_pdf_text(sched_d_length_raw or f"Length {sched_d_length_km} km"),
                    len_pg.text,
                ),
                numeric_value=len_m,
            ),
        )
        stats.spans_inserted += 1
        await conn.execute(
            """
            INSERT INTO summary_kpis (
                id, project_id, source_role, total_length_m, provenance_id,
                kpi_provenance_json
            ) VALUES (?, ?, 'SCHEDULE_D', ?, ?, '{}')
            """,
            (str(uuid.uuid4()), project_id, len_m, len_prov_id),
        )

    if role in {"SCHEDULE_D", "CONTRACT_SCHEDULES"} and sp73_citation and sp84_citation:
        p73_num, p73_snip, p73_pid = sp73_citation
        p84_num, p84_snip, p84_pid = sp84_citation
        conflict_summary = (
            f"Schedule D contains an internal IRC standard conflict: Page {p73_num} cites "
            f"IRC:SP:73-2018 ('{p73_snip[:110]}'), whereas Page {p84_num} mandates "
            f"IRC:SP:84-2019 ('{p84_snip[:110]}')."
        )
        await conn.execute(
            """
            INSERT INTO schedule_d_conflicts (
                id, project_id, source_role, conflict_type, primary_manual,
                conflicting_manual, primary_provenance_id,
                conflicting_provenance_id, summary
            ) VALUES (
                ?, ?, ?, 'IRC_STANDARD_MISMATCH', 'IRC:SP:84-2019',
                'IRC:SP:73-2018', ?, ?, ?
            )
            """,
            (
                str(uuid.uuid4()),
                project_id,
                role,
                p84_pid,
                p73_pid,
                conflict_summary,
            ),
        )

    if file_kpi_agg is not None and file_kpi_page is not None:
        metric_spans: dict[str, tuple[int, str]] = struct_state.get("kpi_metric_spans", {})
        kpi_prov_map: dict[str, str] = {}
        for metric_name, (m_pg_num, m_snip) in metric_spans.items():
            m_pg = pages_by_num.get(m_pg_num, file_kpi_page)
            m_prov_id = str(uuid.uuid4())
            await _insert_provenance_span(
                conn,
                ParsedProvenanceSpan(
                    id=m_prov_id,
                    project_id=project_id,
                    file_id=file_row.id,
                    location_ref=f"Page {m_pg.page_num}",
                    page_num=m_pg.page_num,
                    sheet_name=None,
                    cell_ref=None,
                    bbox_json=None,
                    raw_text=_anchor_raw_text(m_snip, m_pg.text),
                    numeric_value=None,
                ),
            )
            stats.spans_inserted += 1
            kpi_prov_map[metric_name] = m_prov_id

        fallback_prov_id = next(iter(kpi_prov_map.values()), "")
        if not fallback_prov_id:
            fallback_prov_id = str(uuid.uuid4())
            await _insert_provenance_span(
                conn,
                ParsedProvenanceSpan(
                    id=fallback_prov_id,
                    project_id=project_id,
                    file_id=file_row.id,
                    location_ref=f"Page {file_kpi_page.page_num}",
                    page_num=file_kpi_page.page_num,
                    sheet_name=None,
                    cell_ref=None,
                    bbox_json=None,
                    raw_text=_anchor_raw_text(
                        f"Total Length: {file_kpi_agg.total_length_km} km"
                        if file_kpi_agg.total_length_km is not None
                        else "Summary Counts",
                        file_kpi_page.text,
                    ),
                    numeric_value=round(file_kpi_agg.total_length_km * 1000.0, 3)
                    if file_kpi_agg.total_length_km is not None
                    else None,
                ),
            )
            stats.spans_inserted += 1

        total_len_m = (
            round(file_kpi_agg.total_length_km * 1000.0, 3)
            if file_kpi_agg.total_length_km is not None
            else None
        )
        await conn.execute(
            """
            INSERT INTO summary_kpis (
                id, project_id, source_role, total_length_m, total_cost_cr,
                culvert_count, minor_bridge_count, major_bridge_count,
                vup_count, lvup_count, rob_count, junction_count, bus_bay_count,
                provenance_id, kpi_provenance_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                project_id,
                file_row.artifact_role,
                total_len_m,
                None,
                file_kpi_agg.culvert_count_stated,
                file_kpi_agg.minor_bridge_count_stated,
                file_kpi_agg.major_bridge_count_stated,
                file_kpi_agg.vup_count_stated,
                file_kpi_agg.lvup_count_stated,
                file_kpi_agg.rob_count_stated,
                file_kpi_agg.junction_count_stated,
                file_kpi_agg.bus_bay_count_stated,
                fallback_prov_id,
                json.dumps(kpi_prov_map),
            ),
        )

    # 2. Bounded chunked gpt-6-luna calls (<= 36 scored pages, <= 12 pages per window)
    if llm_client.is_configured:
        llm_pool = [
            (p, _score_pdf_page(role, p.text))
            for p in selected_pages
            if p.page_num not in cad_page_nums
        ]
        if len(llm_pool) > MAX_DPR_PAGES_TO_EXTRACT:
            llm_pool.sort(key=lambda item: (-item[1], item[0].page_num))
            llm_pages = sorted(
                (item[0] for item in llm_pool[:MAX_DPR_PAGES_TO_EXTRACT]),
                key=lambda p: p.page_num,
            )
        else:
            llm_pages = [item[0] for item in llm_pool]

        for chunk in _chunk_pages_for_llm(llm_pages):
            chunk_low = "\n".join(p.text.lower() for p in chunk)
            chunk_prompt = _format_chunk_prompt(file_row.file_name, role, chunk)

            if role == "SCHEDULE_D" or (
                role == "CONTRACT_SCHEDULES"
                and any(k in chunk_low for k in ("irc:sp", "irc sp", "design speed", "terrain"))
            ):
                sched_d = await llm_client.parse_text_structured(
                    model=settings.openai_model_extract,
                    instructions=(
                        "Extract Schedule D governing IRC manual (IRC_SP_73_2018 or "
                        "IRC_SP_84_2019), terrain class, design speed (kmph), corridor length "
                        "(km, excluding Annexure-II totals), and speed_deviation_zones."
                    ),
                    prompt=chunk_prompt,
                    text_format=ScheduleDParamsExtraction,
                    conn=conn,
                )
                if sched_d is not None:
                    pg = _resolve_chunk_page(sched_d.source_location, chunk)
                    await _persist_schedule_d_obj(
                        sched_d, pg, emit_length_kpi=(sched_d_length_km is None)
                    )

            if role == "PAVEMENT_DESIGN" or (
                role in {"DRAFT_DPR", "TECHNICAL_REPORT_OTHER"}
                and any(k in chunk_low for k in ("pavement", "dbm", "gsb", "pqc", "crust"))
            ):
                pav = await llm_client.parse_text_structured(
                    model=settings.openai_model_extract,
                    instructions=(
                        "Extract pavement design parameters (flexible/rigid, design life years, "
                        "design MSA, subgrade CBR %, and layer thicknesses in mm)."
                    ),
                    prompt=chunk_prompt,
                    text_format=PavementDesignExtraction,
                    conn=conn,
                )
                if pav is not None:
                    pav_tokens = tuple(
                        f"{val:g}"
                        for val in (
                            pav.design_msa,
                            pav.bc_mm,
                            pav.dbm_mm,
                            pav.wmm_mm,
                            pav.gsb_mm,
                            pav.pqc_mm,
                            pav.dlc_mm,
                        )
                        if val is not None
                    )
                    pg = _resolve_chunk_page(
                        pav.source_location, chunk, preferred_tokens=pav_tokens
                    )
                    if not _is_soil_cbr_lab_page(pg.text):
                        layer_nums = [
                            f"{val:g}"
                            for val in (
                                pav.bc_mm,
                                pav.dbm_mm,
                                pav.wmm_mm,
                                pav.gsb_mm,
                                pav.pqc_mm,
                                pav.dlc_mm,
                            )
                            if val is not None
                        ]
                        pg_blob = f"{pg.text} {json.dumps(pg.tables, ensure_ascii=False)}"
                        # Skip LLM duplicate crust rows anchored to narrative intro pages
                        # lacking the actual layer numbers when deterministic rows exist.
                        has_det_for_role = any(
                            k[0] == role and any(v is not None for v in k[5:])
                            for k in seen_pav_keys
                        )
                        all_nums_on_page = all(
                            re.search(rf"\b{re.escape(tok)}\b", pg_blob)
                            for tok in layer_nums
                        )
                        if not (layer_nums and has_det_for_role and not all_nums_on_page):
                            await _persist_pavement_obj(pav, pg)

            if role == "TRAFFIC_SURVEY" or (
                role in {"DRAFT_DPR", "TECHNICAL_REPORT_OTHER"}
                and any(
                    k in chunk_low
                    for k in (
                        "projected msa",
                        "design msa",
                        "traffic survey",
                        "aadt",
                        "cumulative msa",
                    )
                )
            ):
                traf = await llm_client.parse_text_structured(
                    model=settings.openai_model_extract,
                    instructions=(
                        "Extract traffic survey parameters: design life (years), CBR (%), "
                        "projected MSA, design MSA, growth rate (%), and lane configuration."
                    ),
                    prompt=chunk_prompt,
                    text_format=TrafficSurveyExtraction,
                    conn=conn,
                )
                if traf is not None:
                    pg = _resolve_chunk_page(traf.source_location, chunk)
                    await _persist_traffic_obj(traf, pg)

            has_uncovered_tcs_page = any(
                p.page_num not in det_tcs_pages
                and not (role == "TCS_SCHEDULE" and p.page_num in cad_page_nums)
                and (
                    role == "TCS_SCHEDULE"
                    or p.page_num in sec2_10_page_nums
                )
                for p in chunk
            )
            can_llm_tcs = has_uncovered_tcs_page and (
                role == "TCS_SCHEDULE"
                or (
                    role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"}
                    and any(p.page_num in sec2_10_page_nums for p in chunk)
                )
            )
            if can_llm_tcs:
                tcs_ext = await llm_client.parse_text_structured(
                    model=settings.openai_model_extract,
                    instructions=(
                        "Extract Main Carriageway Typical Cross Section (TCS) intervals from "
                        "Section 2.10 or TCS Schedule tables, excluding drains, walls, and "
                        "service/slip road width tables. Cite exact Page / Table / Row only; "
                        "never emit inferred continuity rows."
                    ),
                    prompt=chunk_prompt,
                    text_format=TcsScheduleExtraction,
                    conn=conn,
                )
                if tcs_ext is not None and tcs_ext.segments:
                    filtered_segs = [
                        s
                        for s in tcs_ext.segments
                        if not (s.source_location and "inferred" in s.source_location.lower())
                        and _resolve_item_page(s.source_location, pages_by_num, chunk[0])[0]
                        not in det_tcs_pages
                    ]
                    if role in {"SCHEDULE_B", "CONTRACT_SCHEDULES"} and sec2_10_page_nums:
                        filtered_segs = [
                            s
                            for s in filtered_segs
                            if _resolve_item_page(s.source_location, pages_by_num, chunk[0])[0]
                            in sec2_10_page_nums
                        ]
                    if filtered_segs:
                        pg = _resolve_chunk_page(filtered_segs[0].source_location, chunk)
                        await _persist_tcs_extraction(
                            conn,
                            project_id,
                            file_row,
                            pg.page_num,
                            pg.text,
                            TcsScheduleExtraction(segments=filtered_segs),
                            stats,
                            pages_by_num=pages_by_num,
                            seen_tcs_keys=seen_tcs_keys,
                            reject_inferred=True,
                        )

            if (
                "existing" in chunk_low
                and "design" in chunk_low
                and ("chainage" in chunk_low or "offset" in chunk_low)
            ):
                cmap = await llm_client.parse_text_structured(
                    model=settings.openai_model_extract,
                    instructions=(
                        "Extract pairs mapping existing highway chainages to design chainages."
                    ),
                    prompt=chunk_prompt,
                    text_format=ChainageMappingExtraction,
                    conn=conn,
                )
                if cmap is not None and cmap.mappings:
                    deduped_cm = _dedup_cmap(cmap)
                    if deduped_cm.mappings:
                        pg = _resolve_chunk_page(deduped_cm.mappings[0].source_location, chunk)
                        await _persist_chainage_mapping(
                            conn,
                            project_id,
                            file_row,
                            pg.page_num,
                            pg.text,
                            deduped_cm,
                            stats,
                            pages_by_num=pages_by_num,
                        )

            if role in {
                "SCHEDULE_A",
                "SCHEDULE_B",
                "SCHEDULE_C",
                "CONTRACT_SCHEDULES",
                "DRAFT_DPR",
            }:
                if any(
                    k in chunk_low
                    for k in (
                        "culvert",
                        "bridge",
                        "vup",
                        "lvup",
                        "rob",
                        "rub",
                        "junction",
                        "bus bay",
                        "truck lay",
                        "total length",
                        "project length",
                        "salient features",
                    )
                ):
                    struct_ext = await llm_client.parse_text_structured(
                        model=settings.openai_model_extract,
                        instructions=(
                            "Extract proposed highway structures (culverts, bridges, VUP, LVUP, "
                            "ROB, junctions, bus bays, truck lay-byes) and proposed counts, "
                            "excluding existing counts, Work Zone Traffic Management tables, "
                            "Details of Structures with Footpaths tables, retaining/toe walls, "
                            "drains, signage, and lighting."
                        ),
                        prompt=chunk_prompt,
                        text_format=StructureScheduleExtraction,
                        conn=conn,
                    )
                    if struct_ext is not None and struct_ext.structures:
                        pg = _resolve_chunk_page(
                            struct_ext.structures[0].source_location, chunk
                        )
                        await _persist_structures_extraction(
                            conn,
                            project_id,
                            file_row,
                            pg.page_num,
                            pg.text,
                            struct_ext,
                            stats,
                            pages_by_num=pages_by_num,
                            seen_struct_keys=seen_struct_keys,
                            persist_kpi=(file_kpi_agg is None),
                        )

    return detected_irc, detected_terrain


async def clear_derived_extraction_tables(
    conn: aiosqlite.Connection,
    project_id: str,
) -> None:
    """Clear extracted canonical tables for ``project_id`` prior to clean re-extraction."""
    for table in (
        "findings",
        "tcs_segments",
        "curves",
        "structures",
        "boq_items",
        "chainage_mapping",
        "alignment_geometry",
        "traffic_surveys",
        "pavement_designs",
        "schedule_d_speed_zones",
        "schedule_d_conflicts",
        "summary_kpis",
        "provenance_spans",
    ):
        await conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
    await conn.commit()


async def run_package_extraction(
    conn: aiosqlite.Connection,
    project_id: str,
    llm_client: LlmClient,
    settings: Settings | None = None,
    enable_cad_tile_sniper: bool = True,
    clear_existing: bool = True,
) -> ExtractionStats:
    """Run deterministic Tier-1 parsers + Luna/Terra Tier-2/3/4 extraction for a project."""
    cfg = settings or get_settings()
    stats = ExtractionStats()

    async with conn.execute(
        "SELECT source_dir FROM projects WHERE id = ?",
        (project_id,),
    ) as cur:
        proj_row = await cur.fetchone()
    if proj_row is None:
        raise ValueError(f"Project not found: {project_id}")

    source_dir = Path(str(proj_row["source_dir"]))

    if clear_existing:
        # Clean canonical extraction tables atomically within the extraction transaction
        # so an unexpected error rolls back cleanly instead of leaving partial empty state.
        for table in (
            "tcs_segments",
            "curves",
            "structures",
            "boq_items",
            "chainage_mapping",
            "alignment_geometry",
            "traffic_surveys",
            "pavement_designs",
            "schedule_d_speed_zones",
            "schedule_d_conflicts",
            "summary_kpis",
            "provenance_spans",
        ):
            await conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))

    async with conn.execute(
        """
        SELECT id, project_id, rel_path, file_name, file_ext, tier, artifact_role
        FROM manifest_files
        WHERE project_id = ?
        ORDER BY tier ASC, file_name ASC
        """,
        (project_id,),
    ) as cur:
        rows = await cur.fetchall()

    files = [
        ManifestFileRow(
            id=str(r["id"]),
            project_id=str(r["project_id"]),
            rel_path=str(r["rel_path"]),
            file_name=str(r["file_name"]),
            file_ext=str(r["file_ext"]),
            tier=int(r["tier"]),
            artifact_role=str(r["artifact_role"]),
            abs_path=(source_dir / str(r["rel_path"])).resolve(),
        )
        for r in rows
    ]

    detected_irc: str | None = None
    detected_terrain: str | None = None

    async def _process_tier1(file_row: ManifestFileRow) -> None:
        spans_before = stats.spans_inserted
        try:
            if file_row.artifact_role == "CURVE_REPORT":
                curve_res = parse_curve_report(file_row.abs_path, project_id, file_row.id)
                for span in curve_res.provenance_spans:
                    await _insert_provenance_span(conn, span)
                    stats.spans_inserted += 1
                for c in curve_res.curves:
                    await conn.execute(
                        """
                        INSERT INTO curves (
                            id, project_id, curve_no, chainage_system, hip_chainage_m,
                            start_ch_m, end_ch_m, radius_m, deflection_deg,
                            transition_len_m, superelevation_pct, extra_widening_m,
                            design_speed_kmph, provenance_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            c.id,
                            c.project_id,
                            c.curve_no,
                            c.chainage_system,
                            c.hip_chainage_m,
                            c.start_ch_m,
                            c.end_ch_m,
                            c.radius_m,
                            c.deflection_deg,
                            c.transition_len_m,
                            c.superelevation_pct,
                            c.extra_widening_m,
                            c.design_speed_kmph,
                            c.provenance_id,
                        ),
                    )
                    stats.curves_inserted += 1
            elif file_row.artifact_role == "COST_ESTIMATE":
                boq_res = parse_cost_estimate(file_row.abs_path, project_id, file_row.id)
                for span in boq_res.provenance_spans:
                    await _insert_provenance_span(conn, span)
                    stats.spans_inserted += 1
                for item in boq_res.boq_items:
                    await conn.execute(
                        """
                        INSERT INTO boq_items (
                            id, project_id, sheet_name, row_num, item_code, description,
                            normalized_desc, unit, quantity, rate, cached_amount,
                            formula_str, is_subtotal, provenance_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            item.id,
                            item.project_id,
                            item.sheet_name,
                            item.row_num,
                            item.item_code,
                            item.description,
                            item.normalized_desc,
                            item.unit,
                            item.quantity,
                            item.rate,
                            item.cached_amount,
                            item.formula_str,
                            item.is_subtotal,
                            item.provenance_id,
                        ),
                    )
                    stats.boq_inserted += 1
            elif file_row.artifact_role == "ALIGNMENT_KMZ":
                kmz_res = parse_kmz_alignment(file_row.abs_path, project_id, file_row.id)
                for span in kmz_res.provenance_spans:
                    await _insert_provenance_span(conn, span)
                    stats.spans_inserted += 1
                aln = kmz_res.alignment
                await conn.execute(
                    """
                    INSERT INTO alignment_geometry (
                        project_id, file_id, geodesic_length_m, point_count, points_json
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(project_id) DO UPDATE SET
                        file_id = excluded.file_id,
                        geodesic_length_m = excluded.geodesic_length_m,
                        point_count = excluded.point_count,
                        points_json = excluded.points_json
                    """,
                    (
                        aln.project_id,
                        aln.file_id,
                        aln.geodesic_length_m,
                        aln.point_count,
                        aln.to_points_json(),
                    ),
                )
            elif file_row.artifact_role == "APPRAISAL_PPT":
                ppt_res = parse_appraisal_pptx(file_row.abs_path, project_id, file_row.id)
                for span in ppt_res.provenance_spans:
                    await _insert_provenance_span(conn, span)
                    stats.spans_inserted += 1
                if ppt_res.summary_kpi is not None:
                    kpi = ppt_res.summary_kpi
                    await conn.execute(
                        """
                        INSERT INTO summary_kpis (
                            id, project_id, source_role, total_length_m, total_cost_cr,
                            culvert_count, minor_bridge_count, major_bridge_count,
                            vup_count, lvup_count, rob_count, junction_count,
                            bus_bay_count, provenance_id, kpi_provenance_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            kpi.id,
                            kpi.project_id,
                            kpi.source_role,
                            kpi.total_length_m,
                            kpi.total_cost_cr,
                            kpi.culvert_count,
                            kpi.minor_bridge_count,
                            kpi.major_bridge_count,
                            kpi.vup_count,
                            kpi.lvup_count,
                            kpi.rob_count,
                            kpi.junction_count,
                            kpi.bus_bay_count,
                            kpi.provenance_id,
                            json.dumps(kpi.kpi_provenance_ids),
                        ),
                    )
            if (
                stats.spans_inserted == spans_before
                and file_row.artifact_role != "SPREADSHEET_OTHER"
            ):
                logger.warning(
                    "Extraction yielded 0 records for non-CAD Tier-1 file "
                    "'%s' (role=%s, project=%s)",
                    file_row.file_name,
                    file_row.artifact_role,
                    project_id,
                )
            await conn.execute(
                "UPDATE manifest_files SET parse_status = 'PARSED' WHERE id = ?",
                (file_row.id,),
            )
            stats.parsed_files += 1
        except Exception as exc:
            logger.warning(
                "Tier-1 extraction failed for '%s' (role=%s): %s",
                file_row.file_name,
                file_row.artifact_role,
                type(exc).__name__,
            )
            await conn.execute(
                "UPDATE manifest_files SET parse_status = 'FAILED' WHERE id = ?",
                (file_row.id,),
            )
            stats.failed_files += 1

    for f in files:
        if f.tier == 1:
            await _process_tier1(f)

    # Process Tier 2/3/4 PDFs sequentially on SQLite connection while internal OpenAI calls
    # remain bounded by LlmClient._semaphore
    for f in files:
        if f.tier >= 2 and f.file_ext == ".pdf":
            spans_before = stats.spans_inserted
            is_cad = f.artifact_role in {
                "PLAN_PROFILE_CAD",
                "ROAD_FURNITURE_CAD",
                "CAD_DRAWING_OTHER",
                "TCS_DRAWING",
            }
            try:
                irc, terrain = await _extract_pdf_file(
                    conn=conn,
                    project_id=project_id,
                    file_row=f,
                    llm_client=llm_client,
                    settings=cfg,
                    enable_cad_tile_sniper=enable_cad_tile_sniper,
                    stats=stats,
                )
                if irc and detected_irc is None:
                    detected_irc = irc
                if terrain and detected_terrain is None:
                    detected_terrain = terrain
                if not is_cad and stats.spans_inserted == spans_before:
                    logger.warning(
                        "Extraction yielded 0 records for non-CAD file '%s' (role=%s, project=%s)",
                        f.file_name,
                        f.artifact_role,
                        project_id,
                    )
                status_str = (
                    "PARTIAL"
                    if f.artifact_role
                    in {"PLAN_PROFILE_CAD", "ROAD_FURNITURE_CAD", "CAD_DRAWING_OTHER"}
                    else "PARSED"
                )
                await conn.execute(
                    "UPDATE manifest_files SET parse_status = ? WHERE id = ?",
                    (status_str, f.id),
                )
                if status_str == "PARTIAL":
                    stats.partial_files += 1
                else:
                    stats.parsed_files += 1
            except Exception as exc:
                logger.warning(
                    "PDF extraction failed for '%s' (role=%s): %s",
                    f.file_name,
                    f.artifact_role,
                    type(exc).__name__,
                )
                await conn.execute(
                    "UPDATE manifest_files SET parse_status = 'FAILED' WHERE id = ?",
                    (f.id,),
                )
                stats.failed_files += 1

    if detected_irc is not None or detected_terrain is not None:
        await conn.execute(
            """
            UPDATE projects
            SET detected_irc_standard = COALESCE(?, detected_irc_standard),
                terrain_class = COALESCE(?, terrain_class)
            WHERE id = ?
            """,
            (detected_irc, detected_terrain, project_id),
        )

    await conn.commit()
    return stats


async def batch_gather_bounded(coros: list[Any]) -> list[Any]:
    """Execute extraction coroutines concurrently."""
    return list(await asyncio.gather(*coros))
