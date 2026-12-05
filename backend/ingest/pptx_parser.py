"""PPTX Appraisal Deck parser extracting slide text, tables, KPI candidates, and provenance."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from backend.ingest.excel_parser import ParsedProvenanceSpan, parse_indian_number

_LENGTH_LABEL_RE = re.compile(
    r"\b(?:total\s+project\s+length|project\s+length|total\s+length|design\s+length|"
    r"corridor\s+length|alignment\s+length|road\s+length|length\s+of\s+(?:the\s+)?project)\b",
    re.IGNORECASE,
)
_COST_LABEL_RE = re.compile(
    r"\b(?:total\s+project\s+cost|total\s+cost|estimated\s+(?:project\s+)?cost|"
    r"civil\s+(?:construction\s+)?cost|capital\s+cost|project\s+cost)\b",
    re.IGNORECASE,
)
_CULVERT_TOTAL_RE = re.compile(r"\b(?:total\s+)?culverts?\b", re.IGNORECASE)
_CULVERT_SUB_RE = re.compile(r"\b(?:box|pipe|slab|arch|hpc)\s*culverts?\b", re.IGNORECASE)
_MINOR_BRIDGE_RE = re.compile(r"\b(?:minor\s*bridges?|mnbs?)\b", re.IGNORECASE)
_MAJOR_BRIDGE_RE = re.compile(r"\b(?:major\s*bridges?|mjbs?)\b", re.IGNORECASE)
_LVUP_RE = re.compile(r"\b(?:lvups?|svups?|light\s+vehicular\s+under\s*pass(?:es)?)\b", re.I)
_VUP_RE = re.compile(r"(?<!l)(?<!s)\b(?:vups?|vehicular\s+under\s*pass(?:es)?)\b", re.I)
_ROB_RE = re.compile(r"\b(?:robs?|rail(?:way)?\s+over\s+bridge(?:s)?)\b", re.IGNORECASE)
_JUNCTION_TOTAL_RE = re.compile(r"\b(?:total\s+)?(?:junctions?|intersections?)\b", re.IGNORECASE)
_JUNCTION_SUB_RE = re.compile(
    r"\b(?:major|minor|at[\s\-]?grade|grade[\s\-]?separated)\s*(?:junctions?|intersections?)\b",
    re.IGNORECASE,
)
_BUS_BAY_RE = re.compile(r"\b(?:bus[\s\-]*bays?|bus[\s\-]*shelters?)\b", re.IGNORECASE)

_NUMBER_TOKEN_RE = re.compile(
    r"(?:rs\.?|inr|₹)?\s*[\d,]+(?:\.\d+)?(?:\s*(?:km|kms|m|mtr|cr|crore|crores|lakh|lakhs|lac|nos\.?|no\.?))?",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ParsedSlideTable:
    """Extracted table from a PPTX slide."""

    slide_num: int
    table_index: int
    rows: list[list[str]]


@dataclass(frozen=True, slots=True)
class ParsedSlideContent:
    """Extracted text lines and tables for a single slide."""

    slide_num: int
    text_lines: list[str]
    tables: list[ParsedSlideTable]


@dataclass(frozen=True, slots=True)
class ParsedKpiCandidate:
    """Individual KPI measurement matched from a PPTX slide or table with provenance."""

    kpi_name: str
    value: float
    unit: str | None
    raw_text: str
    provenance_id: str


@dataclass(frozen=True, slots=True)
class ParsedSummaryKpi:
    """Aggregated project KPIs matching the canonical ``summary_kpis`` schema."""

    id: str
    project_id: str
    source_role: str
    total_length_m: float | None
    total_cost_cr: float | None
    culvert_count: int | None
    minor_bridge_count: int | None
    major_bridge_count: int | None
    vup_count: int | None
    lvup_count: int | None
    rob_count: int | None
    junction_count: int | None
    bus_bay_count: int | None
    provenance_id: str
    kpi_provenance_ids: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PptxParseResult:
    """Return payload for ``parse_appraisal_pptx``."""

    slides: list[ParsedSlideContent]
    kpi_candidates: list[ParsedKpiCandidate]
    summary_kpi: ParsedSummaryKpi | None
    provenance_spans: list[ParsedProvenanceSpan]


def _iter_shapes_recursive(shapes: Any) -> Iterator[Any]:
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_shapes_recursive(shape.shapes)
        else:
            yield shape


def _extract_numeric_and_unit(text: str) -> tuple[float | None, str | None]:
    cleaned = text.strip()
    if not cleaned:
        return None, None

    unit_match = re.search(
        r"\b(kms?|m|mtrs?|cr|crores?|lakhs?|lac|nos?\.?)\b",
        cleaned,
        re.IGNORECASE,
    )
    unit = unit_match.group(1).lower() if unit_match else None

    num_str = re.sub(r"(?i)\b(?:kms?|m|mtrs?|cr|crores?|lakhs?|lac|nos?\.?)\b", "", cleaned)
    num_str = num_str.replace(":", "").strip()
    num = parse_indian_number(num_str)
    if num is not None:
        return num, unit

    for match in _NUMBER_TOKEN_RE.finditer(cleaned):
        token = match.group(0).strip()
        sub_unit_m = re.search(
            r"\b(kms?|m|mtrs?|cr|crores?|lakhs?|lac|nos?\.?)\b",
            token,
            re.IGNORECASE,
        )
        sub_unit = sub_unit_m.group(1).lower() if sub_unit_m else unit
        sub_num_str = re.sub(
            r"(?i)\b(?:kms?|m|mtrs?|cr|crores?|lakhs?|lac|nos?\.?)\b",
            "",
            token,
        ).strip()
        sub_num = parse_indian_number(sub_num_str)
        if sub_num is not None:
            return sub_num, sub_unit

    return None, unit


def _to_length_meters(val: float, context: str, unit: str | None) -> float:
    ctx_low = context.lower()
    if unit in {"m", "mtr", "mtrs"} or re.search(r"\(\s*m\s*\)|\bin\s+m\b", ctx_low):
        return val
    if unit in {"km", "kms"} or re.search(r"\bkm\b|\(\s*km\s*\)", ctx_low):
        return val * 1000.0
    return val * 1000.0 if val < 1000.0 else val


def _to_cost_crores(val: float, context: str, unit: str | None) -> float:
    ctx_low = context.lower()
    if unit in {"lakh", "lakhs", "lac"} or re.search(r"\b(?:lakh|lakhs|lac)\b", ctx_low):
        return val / 100.0
    if unit in {"cr", "crore", "crores"} or re.search(r"\b(?:cr|crore|crores)\b", ctx_low):
        return val
    if val >= 1e7:
        return val / 1e7
    return val


def _match_kpi_from_pair(
    label: str,
    value_text: str,
    prov_id: str,
    raw_text: str,
) -> ParsedKpiCandidate | None:
    val, unit = _extract_numeric_and_unit(value_text)
    if val is None:
        return None

    combined = f"{label} {value_text}"

    if _LENGTH_LABEL_RE.search(label):
        return ParsedKpiCandidate(
            kpi_name="total_length_m",
            value=round(_to_length_meters(val, combined, unit), 3),
            unit="m",
            raw_text=raw_text,
            provenance_id=prov_id,
        )
    if _COST_LABEL_RE.search(label):
        return ParsedKpiCandidate(
            kpi_name="total_cost_cr",
            value=round(_to_cost_crores(val, combined, unit), 4),
            unit="Cr",
            raw_text=raw_text,
            provenance_id=prov_id,
        )
    if _CULVERT_SUB_RE.search(label):
        return ParsedKpiCandidate(
            "culvert_sub_count", float(int(round(val))), "nos", raw_text, prov_id
        )
    if _CULVERT_TOTAL_RE.search(label):
        return ParsedKpiCandidate(
            "culvert_count", float(int(round(val))), "nos", raw_text, prov_id
        )
    if _MINOR_BRIDGE_RE.search(label):
        return ParsedKpiCandidate(
            "minor_bridge_count", float(int(round(val))), "nos", raw_text, prov_id
        )
    if _MAJOR_BRIDGE_RE.search(label):
        return ParsedKpiCandidate(
            "major_bridge_count", float(int(round(val))), "nos", raw_text, prov_id
        )
    if _LVUP_RE.search(label):
        return ParsedKpiCandidate("lvup_count", float(int(round(val))), "nos", raw_text, prov_id)
    if _VUP_RE.search(label):
        return ParsedKpiCandidate("vup_count", float(int(round(val))), "nos", raw_text, prov_id)
    if _ROB_RE.search(label):
        return ParsedKpiCandidate("rob_count", float(int(round(val))), "nos", raw_text, prov_id)
    if _JUNCTION_SUB_RE.search(label):
        return ParsedKpiCandidate(
            "junction_sub_count", float(int(round(val))), "nos", raw_text, prov_id
        )
    if _JUNCTION_TOTAL_RE.search(label):
        return ParsedKpiCandidate(
            "junction_count", float(int(round(val))), "nos", raw_text, prov_id
        )
    if _BUS_BAY_RE.search(label):
        return ParsedKpiCandidate(
            "bus_bay_count", float(int(round(val))), "nos", raw_text, prov_id
        )

    return None


_COST_TABLE_HEADER_RE = re.compile(
    r"\b(?:amount\s*\(\s*cr|est\.?\s*cost|normative\s*cost|estimated\s*\(rs|"
    r"civil\s*cost|diff\s+in\s+unit\s+cost)\b",
    re.IGNORECASE,
)
_EXISTING_SLIDE_RE = re.compile(
    r"\b(?:existing\s+features|existing\s+length|structures\s+along\s+the\s+project\s+stretch\s*\(\s*existing\s*\)|"
    r"existing\s+toll\s+infrastructure)\b",
    re.IGNORECASE,
)
_ITEMIZED_STRUCT_HEADER_RE = re.compile(
    r"\b(?:design\s+chainage|proposed\s+span\s+arrangement|vertical\s+clearance|skew\s+angle)\b",
    re.IGNORECASE,
)


def _extract_rich_cell_kpis(
    row_cells: list[str],
    prov_id: str,
    raw_row: str,
) -> list[ParsedKpiCandidate]:
    """Parse multi-metric summary rows such as PPTX Proposed Features tables."""
    found: list[ParsedKpiCandidate] = []
    non_empty = [c.strip() for c in row_cells if c and c.strip()]
    if len(non_empty) < 2:
        return found

    row_joined = " | ".join(non_empty)
    label = next(
        (c for c in non_empty if not re.fullmatch(r"\d+\.?", c)),
        non_empty[0],
    )
    body = " | ".join(non_empty)

    if _LENGTH_LABEL_RE.search(row_joined):
        m_len = re.search(
            r"(?:total\s+length|project\s+length|design\s+length)\s*[-–—:=]?\s*"
            r"(\d+(?:,\d+)*(?:\.\d+)?)\s*(kms?|m|mtrs?)?",
            body,
            re.IGNORECASE,
        )
        if m_len:
            num = parse_indian_number(m_len.group(1))
            if num is not None:
                unit = (m_len.group(2) or "km").lower()
                found.append(
                    ParsedKpiCandidate(
                        "total_length_m",
                        round(_to_length_meters(num, m_len.group(0), unit), 3),
                        "m",
                        raw_row,
                        prov_id,
                    )
                )
        return found

    if _CULVERT_TOTAL_RE.search(label):
        for pat in (
            r"\bbox\s*culverts?\s*(?:total\s*)?[=:\-–—]?\s*(\d+)\s*nos?\b",
            r"\b(?:pipe|hpc|slab)\s*culverts?\s*(?:total\s*)?[=:\-–—]?\s*(\d+)\s*nos?\b",
        ):
            for m in re.finditer(pat, body, re.IGNORECASE):
                found.append(
                    ParsedKpiCandidate(
                        "culvert_sub_count", float(int(m.group(1))), "nos", raw_row, prov_id
                    )
                )
        if not found:
            m_tot = re.search(r"\btotal\s*[=:\-–—]?\s*(\d+)\s*nos?\b", body, re.IGNORECASE)
            if m_tot:
                found.append(
                    ParsedKpiCandidate(
                        "culvert_count", float(int(m_tot.group(1))), "nos", raw_row, prov_id
                    )
                )
        return found

    if _MAJOR_BRIDGE_RE.search(label):
        m_tot = re.search(r"(?:total\s*[=:\-–—]?\s*)?(\d+)\s*nos?\b", body, re.IGNORECASE)
        if m_tot:
            found.append(
                ParsedKpiCandidate(
                    "major_bridge_count", float(int(m_tot.group(1))), "nos", raw_row, prov_id
                )
            )
        return found

    if _MINOR_BRIDGE_RE.search(label):
        m_tot = re.search(r"(?:total\s*[=:\-–—]?\s*)?(\d+)\s*nos?\b", body, re.IGNORECASE)
        if m_tot:
            found.append(
                ParsedKpiCandidate(
                    "minor_bridge_count", float(int(m_tot.group(1))), "nos", raw_row, prov_id
                )
            )
        return found

    if _VUP_RE.search(row_joined) or _LVUP_RE.search(row_joined):
        m_vup = re.search(r"(?<!l)(?<!s)\bvups?\s*[-–—:=]?\s*(\d+)\s*nos?\b", body, re.IGNORECASE)
        if m_vup:
            found.append(
                ParsedKpiCandidate(
                    "vup_count", float(int(m_vup.group(1))), "nos", raw_row, prov_id
                )
            )
        m_lvup = re.search(r"\b(?:lvups?|svups?)\s*[-–—:=]?\s*(\d+)\s*nos?\b", body, re.IGNORECASE)
        if m_lvup:
            found.append(
                ParsedKpiCandidate(
                    "lvup_count", float(int(m_lvup.group(1))), "nos", raw_row, prov_id
                )
            )
        return found

    if _ROB_RE.search(label):
        m_rob = re.search(r"(\d+)\s*nos?\b", body, re.IGNORECASE)
        if m_rob:
            found.append(
                ParsedKpiCandidate(
                    "rob_count", float(int(m_rob.group(1))), "nos", raw_row, prov_id
                )
            )
        return found

    if _JUNCTION_SUB_RE.search(label):
        m_j = re.search(r"(\d+)\s*nos?\b", body, re.IGNORECASE)
        if m_j:
            found.append(
                ParsedKpiCandidate(
                    "junction_sub_count", float(int(m_j.group(1))), "nos", raw_row, prov_id
                )
            )
        return found

    if _BUS_BAY_RE.search(label):
        m_bb = re.search(r"\bbus\s*bays?\s*[:=\-–—]?\s*(\d+)\s*nos?\b", body, re.IGNORECASE)
        if m_bb:
            found.append(
                ParsedKpiCandidate(
                    "bus_bay_count", float(int(m_bb.group(1))), "nos", raw_row, prov_id
                )
            )
        return found

    return found


def _aggregate_summary_kpi(
    project_id: str,
    source_role: str,
    candidates: list[ParsedKpiCandidate],
    fallback_prov_id: str | None,
) -> ParsedSummaryKpi | None:
    if not candidates and fallback_prov_id is None:
        return None

    def _first_cand(name: str) -> ParsedKpiCandidate | None:
        for c in candidates:
            if c.kpi_name == name:
                return c
        return None

    def _first(name: str) -> float | None:
        c = _first_cand(name)
        return c.value if c is not None else None

    def _sum_or_explicit(explicit_name: str, sub_name: str) -> tuple[int | None, str | None]:
        explicit_cands = [c for c in candidates if c.kpi_name == explicit_name]
        if explicit_cands:
            return int(explicit_cands[0].value), explicit_cands[0].provenance_id
        sub_cands = [c for c in candidates if c.kpi_name == sub_name]
        if sub_cands:
            return sum(int(c.value) for c in sub_cands), sub_cands[0].provenance_id
        return None, None

    def _int_first(name: str) -> tuple[int | None, str | None]:
        c = _first_cand(name)
        if c is None:
            return None, None
        return int(c.value), c.provenance_id

    kpi_prov_ids: dict[str, str] = {}
    len_c = _first_cand("total_length_m")
    if len_c is not None:
        kpi_prov_ids["total_length_m"] = len_c.provenance_id
    cost_c = next(
        (
            c
            for c in candidates
            if c.kpi_name == "total_cost_cr"
            and re.search(r"\btotal\s+project\s+cost\b", c.raw_text, re.I)
        ),
        _first_cand("total_cost_cr"),
    )
    if cost_c is not None:
        kpi_prov_ids["total_cost_cr"] = cost_c.provenance_id

    cul_cnt, cul_prov = _sum_or_explicit("culvert_count", "culvert_sub_count")
    if cul_prov:
        kpi_prov_ids["culvert_count"] = cul_prov
    mnb_cnt, mnb_prov = _int_first("minor_bridge_count")
    if mnb_prov:
        kpi_prov_ids["minor_bridge_count"] = mnb_prov
    mjb_cnt, mjb_prov = _int_first("major_bridge_count")
    if mjb_prov:
        kpi_prov_ids["major_bridge_count"] = mjb_prov
    vup_cnt, vup_prov = _int_first("vup_count")
    if vup_prov:
        kpi_prov_ids["vup_count"] = vup_prov
    lvup_cnt, lvup_prov = _int_first("lvup_count")
    if lvup_prov:
        kpi_prov_ids["lvup_count"] = lvup_prov
    rob_cnt, rob_prov = _int_first("rob_count")
    if rob_prov:
        kpi_prov_ids["rob_count"] = rob_prov
    jnc_cnt, jnc_prov = _sum_or_explicit("junction_count", "junction_sub_count")
    if jnc_prov:
        kpi_prov_ids["junction_count"] = jnc_prov
    bb_cnt, bb_prov = _int_first("bus_bay_count")
    if bb_prov:
        kpi_prov_ids["bus_bay_count"] = bb_prov

    prov_id = (
        kpi_prov_ids.get("total_length_m")
        or (candidates[0].provenance_id if candidates else fallback_prov_id)
    )
    if prov_id is None:
        return None

    return ParsedSummaryKpi(
        id=str(uuid.uuid4()),
        project_id=project_id,
        source_role=source_role,
        total_length_m=_first("total_length_m"),
        total_cost_cr=cost_c.value if cost_c is not None else None,
        culvert_count=cul_cnt,
        minor_bridge_count=mnb_cnt,
        major_bridge_count=mjb_cnt,
        vup_count=vup_cnt,
        lvup_count=lvup_cnt,
        rob_count=rob_cnt,
        junction_count=jnc_cnt,
        bus_bay_count=bb_cnt,
        provenance_id=prov_id,
        kpi_provenance_ids=kpi_prov_ids,
    )


def parse_appraisal_pptx(
    pptx_path: Path,
    project_id: str,
    file_id: str,
    source_role: str = "APPRAISAL_PPT",
) -> PptxParseResult:
    """Parse PPTX slide text frames and tables into structured KPIs and provenance spans."""
    prs = Presentation(str(pptx_path))
    slides: list[ParsedSlideContent] = []
    spans: list[ParsedProvenanceSpan] = []
    candidates: list[ParsedKpiCandidate] = []

    for slide_idx, slide in enumerate(prs.slides, start=1):
        text_lines: list[str] = []
        slide_tables: list[ParsedSlideTable] = []
        table_idx = 0

        for shape in _iter_shapes_recursive(slide.shapes):
            if shape.has_text_frame:
                lines = [
                    p.text.strip()
                    for p in shape.text_frame.paragraphs
                    if p.text and p.text.strip()
                ]
                for line in lines:
                    text_lines.append(line)

        slide_context = " ".join(text_lines)
        is_existing_slide = bool(
            _EXISTING_SLIDE_RE.search(slide_context)
            and "proposed features" not in slide_context.lower()
        )
        is_cost_slide = bool(
            re.search(
                r"\b(?:abstract\s+of\s+civil\s+cost|normative\s+costs?)\b",
                slide_context,
                re.I,
            )
        )

        # Re-walk shapes cleanly now that slide-level context flags are known
        for shape in _iter_shapes_recursive(slide.shapes):
            if shape.has_text_frame:
                lines = [
                    p.text.strip()
                    for p in shape.text_frame.paragraphs
                    if p.text and p.text.strip()
                ]
                for line in lines:
                    prov_id = str(uuid.uuid4())
                    cand: ParsedKpiCandidate | None = None
                    if not is_existing_slide:
                        if ":" in line or "-" in line or "=" in line:
                            parts = re.split(r"[:=]", line, maxsplit=1)
                            if len(parts) == 2:
                                cand = _match_kpi_from_pair(parts[0], parts[1], prov_id, line)
                        else:
                            cand = _match_kpi_from_pair(line, line, prov_id, line)
                        if is_cost_slide and cand is not None and cand.kpi_name != "total_cost_cr":
                            cand = None

                    spans.append(
                        ParsedProvenanceSpan(
                            id=prov_id,
                            project_id=project_id,
                            file_id=file_id,
                            location_ref=f"Slide {slide_idx}",
                            page_num=slide_idx,
                            sheet_name=f"Slide {slide_idx}",
                            cell_ref="Text",
                            bbox_json=None,
                            raw_text=line,
                            numeric_value=cand.value if cand is not None else None,
                        )
                    )
                    if cand is not None:
                        candidates.append(cand)

            if shape.has_table:
                table_idx += 1
                rows: list[list[str]] = []
                for row in shape.table.rows:
                    row_cells = [re.sub(r"\s+", " ", c.text.strip()) for c in row.cells]
                    rows.append(row_cells)

                slide_tables.append(
                    ParsedSlideTable(slide_num=slide_idx, table_index=table_idx, rows=rows)
                )

                header_text = " ".join(rows[0]) if rows else ""
                is_cost_table = is_cost_slide or bool(_COST_TABLE_HEADER_RE.search(header_text))
                is_existing_table = is_existing_slide or bool(
                    _EXISTING_SLIDE_RE.search(header_text)
                )
                is_itemized_struct_table = bool(_ITEMIZED_STRUCT_HEADER_RE.search(header_text))

                for r_idx, row_cells in enumerate(rows, start=1):
                    non_empty = [c for c in row_cells if c]
                    if not non_empty:
                        continue
                    raw_row = " | ".join(non_empty)
                    prov_id = str(uuid.uuid4())
                    row_cands: list[ParsedKpiCandidate] = []

                    if not is_existing_table and not is_itemized_struct_table:
                        if is_cost_table:
                            if len(non_empty) >= 2:
                                for c_i in range(len(non_empty) - 1):
                                    c_cost = _match_kpi_from_pair(
                                        non_empty[c_i],
                                        non_empty[c_i + 1],
                                        prov_id,
                                        raw_row,
                                    )
                                    if c_cost is not None and c_cost.kpi_name == "total_cost_cr":
                                        row_cands.append(c_cost)
                                        break
                        else:
                            row_cands = _extract_rich_cell_kpis(row_cells, prov_id, raw_row)
                            if not row_cands and len(non_empty) >= 2:
                                for c_i in range(len(non_empty) - 1):
                                    cand = _match_kpi_from_pair(
                                        non_empty[c_i],
                                        non_empty[c_i + 1],
                                        prov_id,
                                        raw_row,
                                    )
                                    if cand is not None:
                                        row_cands.append(cand)
                                        break

                    spans.append(
                        ParsedProvenanceSpan(
                            id=prov_id,
                            project_id=project_id,
                            file_id=file_id,
                            location_ref=f"Slide {slide_idx}!T{table_idx}!R{r_idx}",
                            page_num=slide_idx,
                            sheet_name=f"Slide {slide_idx}",
                            cell_ref=f"T{table_idx}!R{r_idx}",
                            bbox_json=None,
                            raw_text=raw_row,
                            numeric_value=row_cands[0].value if row_cands else None,
                        )
                    )
                    candidates.extend(row_cands)

        slides.append(
            ParsedSlideContent(slide_num=slide_idx, text_lines=text_lines, tables=slide_tables)
        )

    fallback_prov_id = spans[0].id if spans else None
    summary_kpi = _aggregate_summary_kpi(project_id, source_role, candidates, fallback_prov_id)
    return PptxParseResult(
        slides=slides,
        kpi_candidates=candidates,
        summary_kpi=summary_kpi,
        provenance_spans=spans,
    )
