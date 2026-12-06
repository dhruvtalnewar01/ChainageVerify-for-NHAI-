"""Strict Pydantic v2 schemas for OpenAI Responses API structured extraction and drafting."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ChainageAxisLiteral = Literal["existing", "design", "unspecified"]
IrcStandardLiteral = Literal["IRC_SP_73_2018", "IRC_SP_84_2019"]
TerrainClassLiteral = Literal["PLAIN_ROLLING", "MOUNTAINOUS_STEEP", "UNKNOWN"]
RoadwayElementLiteral = Literal["MCW", "SLIP_SERVICE_ROAD"]


class StrictExtractionModel(BaseModel):
    """Base strict model disallowing extra fields for OpenAI structured outputs."""

    model_config = ConfigDict(extra="forbid")


class TcsSegmentItem(StrictExtractionModel):
    """Single Typical Cross Section (TCS) segment extracted from schedules or drawings."""

    chainage_system: ChainageAxisLiteral = Field(default_factory=lambda: "unspecified")
    start_chainage_raw: str
    end_chainage_raw: str
    start_ch_m: float | None = None
    end_ch_m: float | None = None
    tcs_type: str
    carriageway_width_m: float | None = None
    paved_shoulder_m: float | None = None
    earthen_shoulder_m: float | None = None
    bc_mm: float | None = None
    dbm_mm: float | None = None
    wmm_mm: float | None = None
    gsb_mm: float | None = None
    pqc_mm: float | None = None
    dlc_mm: float | None = None
    source_location: str
    raw_text: str


class TcsScheduleExtraction(StrictExtractionModel):
    """Structured extraction payload for a TCS Schedule page or table."""

    segments: list[TcsSegmentItem] = Field(default_factory=list)
    total_length_km: float | None = None


class StructureItem(StrictExtractionModel):
    """Single highway structure inventory item (culvert, bridge, VUP, ROB, junction, etc.)."""

    structure_type: str
    chainage_system: ChainageAxisLiteral = Field(default_factory=lambda: "unspecified")
    chainage_raw: str
    chainage_m: float | None = None
    span_arrangement: str | None = None
    vertical_clearance_m: float | None = None
    width_m: float | None = None
    proposed_action: str | None = None
    source_location: str
    raw_text: str


class StructureScheduleExtraction(StrictExtractionModel):
    """Structured extraction payload for Schedule A/B/C or Draft DPR structure pages."""

    structures: list[StructureItem] = Field(default_factory=list)
    total_length_km: float | None = None
    culvert_count_stated: int | None = None
    minor_bridge_count_stated: int | None = None
    major_bridge_count_stated: int | None = None
    vup_count_stated: int | None = None
    lvup_count_stated: int | None = None
    rob_count_stated: int | None = None
    junction_count_stated: int | None = None
    bus_bay_count_stated: int | None = None


class ChainageOffsetItem(StrictExtractionModel):
    """Single tie-point mapping existing highway chainage to design chainage."""

    existing_ch_raw: str
    existing_ch_m: float | None = None
    design_ch_raw: str
    design_ch_m: float | None = None
    source_location: str
    raw_text: str


class ChainageMappingExtraction(StrictExtractionModel):
    """Collection of existing-to-design chainage tie points."""

    mappings: list[ChainageOffsetItem] = Field(default_factory=list)


class PavementDesignExtraction(StrictExtractionModel):
    """Structured extraction payload for Pavement Design Report parameters & crust thicknesses."""

    pavement_type: str = Field(default_factory=lambda: "UNSPECIFIED")
    roadway_element: RoadwayElementLiteral = Field(default_factory=lambda: "MCW")
    design_life_years: float | None = None
    design_msa: float | None = None
    cbr_pct: float | None = None
    bc_mm: float | None = None
    dbm_mm: float | None = None
    wmm_mm: float | None = None
    gsb_mm: float | None = None
    pqc_mm: float | None = None
    dlc_mm: float | None = None
    source_location: str
    raw_text: str


class TrafficSurveyExtraction(StrictExtractionModel):
    """Structured extraction payload for Traffic Survey Report parameters."""

    design_life_years: float | None = None
    cbr_pct: float | None = None
    projected_msa: float | None = None
    design_msa: float | None = None
    growth_rate_pct: float | None = None
    traffic_lane_config: str | None = None
    source_location: str
    raw_text: str


class SpeedDeviationZoneItem(StrictExtractionModel):
    """Single Schedule D Annexure-II speed deviation stretch."""

    start_chainage_raw: str
    end_chainage_raw: str
    start_ch_m: float | None = None
    end_ch_m: float | None = None
    length_m: float | None = None
    speed_kmph: float
    zone_label: str | None = None
    source_location: str
    raw_text: str


class ScheduleDParamsExtraction(StrictExtractionModel):
    """Structured extraction payload for Schedule D governing manual, terrain & design speed."""

    detected_irc_standard: IrcStandardLiteral | None = None
    terrain_class: TerrainClassLiteral = Field(default_factory=lambda: "UNKNOWN")
    design_speed_kmph: float | None = None
    total_length_km: float | None = None
    speed_deviation_zones: list[SpeedDeviationZoneItem] = Field(default_factory=list)
    source_location: str
    raw_text: str


class TcsPlateDimensionExtraction(StrictExtractionModel):
    """Structured dimension extraction for cropped CAD TCS drawing plates & scanned sheets."""

    tcs_type: str | None = None
    chainage_range_raw: str | None = None
    chainage_system: ChainageAxisLiteral = Field(default_factory=lambda: "unspecified")
    start_ch_m: float | None = None
    end_ch_m: float | None = None
    carriageway_width_m: float | None = None
    paved_shoulder_m: float | None = None
    earthen_shoulder_m: float | None = None
    median_width_m: float | None = None
    roadway_element: RoadwayElementLiteral = Field(default_factory=lambda: "MCW")
    bc_mm: float | None = None
    dbm_mm: float | None = None
    wmm_mm: float | None = None
    gsb_mm: float | None = None
    pqc_mm: float | None = None
    dlc_mm: float | None = None
    segments: list[TcsSegmentItem] = Field(default_factory=list)
    structures: list[StructureItem] = Field(default_factory=list)
    source_location: str
    raw_text: str


class DraftedObservation(StrictExtractionModel):
    """Formal scrutiny observation formatted strictly from verified deterministic findings."""

    observation_summary: str
    suggested_compliance_action: str
    cited_file_names: list[str] = Field(default_factory=list)
    cited_locations: list[str] = Field(default_factory=list)
    cited_numeric_values: list[str] = Field(default_factory=list)
