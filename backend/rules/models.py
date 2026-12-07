"""Shared deterministic verification models and IRC YAML rule catalog loader."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml

SuiteLiteral = Literal["CHAINAGE", "GEOMETRY", "RECONCILIATION", "PAVEMENT", "BOQ"]
SeverityLiteral = Literal["CRITICAL", "MAJOR", "MINOR", "ADVISORY"]
IrcCodeLiteral = Literal["IRC_SP_73_2018", "IRC_SP_84_2019"]
TerrainLiteral = Literal["PLAIN_ROLLING", "MOUNTAINOUS_STEEP", "UNKNOWN"]
ChainageSystemLiteral = Literal["existing", "design", "unspecified"]

CATALOG_DIR: Path = Path(__file__).resolve().parent / "catalog"


@dataclass(frozen=True, slots=True)
class AuditFindingCandidate:
    """Deterministic engineering anomaly produced by Suites A-E before Provenance Gate."""

    rule_id: str
    suite: SuiteLiteral
    severity: SeverityLiteral
    title: str
    chainage_m: float | None
    extracted_value_summary: str
    expected_rule_summary: str
    irc_clause_ref: str
    default_observation_text: str
    default_suggested_action: str
    provenance_ids: tuple[str, ...]
    expected_span_tokens: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TcsSegmentRecord:
    """Normalized TCS segment row from ``tcs_segments``."""

    id: str
    source_role: str
    chainage_system: ChainageSystemLiteral
    start_ch_m: float
    end_ch_m: float
    length_m: float
    tcs_type: str
    carriageway_width_m: float | None
    paved_shoulder_m: float | None
    earthen_shoulder_m: float | None
    provenance_id: str


@dataclass(frozen=True, slots=True)
class CurveRecord:
    """Normalized curve row from ``curves``."""

    id: str
    curve_no: str | None
    chainage_system: ChainageSystemLiteral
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
class StructureRecord:
    """Normalized structure row from ``structures``."""

    id: str
    source_role: str
    structure_type: str
    chainage_system: ChainageSystemLiteral
    chainage_m: float | None
    span_arrangement: str | None
    vertical_clearance_m: float | None
    width_m: float | None
    proposed_action: str | None
    provenance_id: str


@dataclass(frozen=True, slots=True)
class BoqItemRecord:
    """Normalized BOQ row from ``boq_items``."""

    id: str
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
    is_subtotal: int
    provenance_id: str


@dataclass(frozen=True, slots=True)
class ChainageMappingRecord:
    """Tie-point record from ``chainage_mapping``."""

    existing_ch_m: float
    design_ch_m: float
    provenance_id: str | None


@dataclass(frozen=True, slots=True)
class TrafficSurveyRecord:
    """Normalized traffic survey row from ``traffic_surveys``."""

    id: str
    design_life_years: float | None
    cbr_pct: float | None
    projected_msa: float | None
    design_msa: float | None
    growth_rate_pct: float | None
    traffic_lane_config: str | None
    provenance_id: str


@dataclass(frozen=True, slots=True)
class PavementDesignRecord:
    """Normalized pavement design row from ``pavement_designs``."""

    id: str
    source_role: str
    pavement_type: str
    chainage_system: ChainageSystemLiteral
    start_ch_m: float | None
    end_ch_m: float | None
    design_life_years: float | None
    design_msa: float | None
    bc_mm: float | None
    dbm_mm: float | None
    wmm_mm: float | None
    gsb_mm: float | None
    pqc_mm: float | None
    dlc_mm: float | None
    provenance_id: str
    roadway_element: str = "MCW"


@dataclass(frozen=True, slots=True)
class SummaryKpiRecord:
    """Normalized summary KPI row from ``summary_kpis``."""

    id: str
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
class SpeedDeviationZoneRecord:
    """Sanctioned Schedule D Annexure-II design speed deviation stretch."""

    id: str
    start_ch_m: float
    end_ch_m: float
    length_m: float
    speed_kmph: float
    zone_label: str | None
    provenance_id: str


@dataclass(frozen=True, slots=True)
class ScheduleDConflictRecord:
    """Internal IRC manual conflict detected within Schedule D."""

    id: str
    source_role: str
    conflict_type: str
    primary_manual: str
    conflicting_manual: str
    primary_provenance_id: str
    conflicting_provenance_id: str
    summary: str


@dataclass(frozen=True, slots=True)
class VerificationBundle:
    """Complete deterministic snapshot passed into Suites A-E."""

    project_id: str
    irc_standard: IrcCodeLiteral
    terrain_class: TerrainLiteral = "PLAIN_ROLLING"
    tcs_segments: tuple[TcsSegmentRecord, ...] = ()
    curves: tuple[CurveRecord, ...] = ()
    structures: tuple[StructureRecord, ...] = ()
    boq_items: tuple[BoqItemRecord, ...] = ()
    chainage_mapping: tuple[ChainageMappingRecord, ...] = ()
    alignment_geodesic_length_m: float | None = None
    alignment_provenance_id: str | None = None
    traffic_surveys: tuple[TrafficSurveyRecord, ...] = ()
    pavement_designs: tuple[PavementDesignRecord, ...] = ()
    summary_kpis: tuple[SummaryKpiRecord, ...] = ()
    speed_deviation_zones: tuple[SpeedDeviationZoneRecord, ...] = ()
    schedule_d_conflicts: tuple[ScheduleDConflictRecord, ...] = ()
    fallback_provenance_id: str | None = None
    extra_metadata: dict[str, Any] = field(default_factory=dict)


@lru_cache(maxsize=4)
def load_irc_catalog(irc_standard: str) -> dict[str, Any]:
    """Load and cache the YAML IRC parameter pack for ``IRC_SP_73_2018`` or ``IRC_SP_84_2019``."""
    filename = "irc_sp_73_2018.yaml" if irc_standard == "IRC_SP_73_2018" else "irc_sp_84_2019.yaml"
    yaml_path = CATALOG_DIR / filename
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid IRC catalog YAML structure in {yaml_path}")
    return raw


def resolve_governing_irc_standard(
    irc_setting: str,
    detected_irc_standard: str | None,
) -> IrcCodeLiteral:
    """Resolve effective IRC manual from project override or detected Schedule D value."""
    if irc_setting in ("IRC_SP_73_2018", "IRC_SP_84_2019"):
        return irc_setting  # type: ignore[return-value]
    if detected_irc_standard in ("IRC_SP_73_2018", "IRC_SP_84_2019"):
        return detected_irc_standard  # type: ignore[return-value]
    return "IRC_SP_84_2019"


_HUMAN_LABEL_MAP: dict[str, str] = {
    "IRC_SP_84_2019": "IRC:SP:84-2019",
    "IRC_SP_73_2018": "IRC:SP:73-2018",
    "PLAIN_ROLLING": "Plain & Rolling",
    "MOUNTAINOUS_STEEP": "Mountainous & Steep",
    "DRAFT_DPR": "Draft DPR",
    "PAVEMENT_DESIGN": "Pavement Design Report",
    "TCS_DRAWING": "TCS Drawing",
    "TCS_SCHEDULE": "TCS Schedule",
    "SCHEDULE_A": "Schedule A",
    "SCHEDULE_B": "Schedule B",
    "SCHEDULE_C": "Schedule C",
    "SCHEDULE_D": "Schedule D",
    "APPRAISAL_PPT": "Appraisal PPT",
    "TRAFFIC_SURVEY": "Traffic Survey",
    "COST_ESTIMATE": "Cost Estimate",
    "CURVE_REPORT": "Curve Report",
    "ALIGNMENT_KMZ": "Alignment KMZ",
    "CONTRACT_SCHEDULES": "Contract Schedules",
}
_RAW_ENUM_TOKEN_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in _HUMAN_LABEL_MAP) + r")\b"
)


def format_doc_role(role: str) -> str:
    """Convert raw document role or enum token into a human-readable engineering label."""
    key = role.strip()
    if key in _HUMAN_LABEL_MAP:
        return _HUMAN_LABEL_MAP[key]
    return key.replace("_", " ").title()


def format_irc_short(code: str) -> str:
    """Return short human-readable IRC standard code (e.g. ``IRC:SP:84-2019``)."""
    return _HUMAN_LABEL_MAP.get(code.strip(), code)


def format_terrain_display(code: str) -> str:
    """Return clean terrain label (e.g. ``Plain & Rolling``)."""
    key = code.strip()
    if key == "UNKNOWN":
        return "Plain & Rolling (Default)"
    return _HUMAN_LABEL_MAP.get(key, key.replace("_", " & ").title())


_INLINE_SOURCE_TAG_RE = re.compile(r"\s*\[Source:[^\]]*\]")
_KM_PER_H_RE = re.compile(r"\bkm/h\b", re.IGNORECASE)
_SHEET_BANG_SPACE_RE = re.compile(r"([A-Za-z0-9_.\-()])\s+!(\d+)")
_NESTED_CURVE_PAREN_RE = re.compile(r"\b(on\s+)?Curve\s+\(([^()]+?\([^()]+\))\)", re.IGNORECASE)


def clean_export_text(text: str) -> str:
    """Normalize enum tokens, speed units, sheet refs, source tags, and dashes."""
    if not text:
        return ""
    cleaned = _INLINE_SOURCE_TAG_RE.sub("", text)
    cleaned = _RAW_ENUM_TOKEN_RE.sub(lambda m: _HUMAN_LABEL_MAP[m.group(1)], cleaned)
    cleaned = _KM_PER_H_RE.sub("kmph", cleaned)
    cleaned = _SHEET_BANG_SPACE_RE.sub(r"\1!\2", cleaned)
    cleaned = _NESTED_CURVE_PAREN_RE.sub(
        lambda m: f"{m.group(1) or ''}Curve {m.group(2)}", cleaned
    )
    cleaned = cleaned.replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"\s{2,}", " ", cleaned).strip()
