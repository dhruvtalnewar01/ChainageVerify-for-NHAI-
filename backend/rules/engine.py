"""Orchestrates all five deterministic verification suites (A-E) over canonical SQLite tables."""

from __future__ import annotations

import json
from typing import Any, cast

import aiosqlite

from backend.rules.models import (
    AuditFindingCandidate,
    BoqItemRecord,
    ChainageMappingRecord,
    ChainageSystemLiteral,
    CurveRecord,
    PavementDesignRecord,
    ScheduleDConflictRecord,
    SpeedDeviationZoneRecord,
    StructureRecord,
    SummaryKpiRecord,
    TcsSegmentRecord,
    TerrainLiteral,
    TrafficSurveyRecord,
    VerificationBundle,
    resolve_governing_irc_standard,
)
from backend.rules.suite_boq import run_boq_suite
from backend.rules.suite_chainage import run_chainage_suite
from backend.rules.suite_geometry import run_geometry_suite
from backend.rules.suite_pavement import run_pavement_suite
from backend.rules.suite_reconcile import run_reconcile_suite


def _as_chainage_system(val: str | None) -> ChainageSystemLiteral:
    if val in ("existing", "design", "unspecified"):
        return cast(ChainageSystemLiteral, val)
    return "unspecified"


def _as_terrain(val: str | None) -> TerrainLiteral:
    if val in ("PLAIN_ROLLING", "MOUNTAINOUS_STEEP", "UNKNOWN"):
        return cast(TerrainLiteral, val)
    return "PLAIN_ROLLING"


async def load_verification_bundle(
    conn: aiosqlite.Connection,
    project_id: str,
) -> VerificationBundle:
    """Load canonical extracted tables for ``project_id`` into a VerificationBundle."""
    async with conn.execute(
        """
        SELECT irc_standard, detected_irc_standard, terrain_class
        FROM projects
        WHERE id = ?
        """,
        (project_id,),
    ) as cur:
        proj = await cur.fetchone()
    if proj is None:
        raise ValueError(f"Project not found: {project_id}")

    governing_irc = resolve_governing_irc_standard(
        str(proj["irc_standard"]),
        str(proj["detected_irc_standard"]) if proj["detected_irc_standard"] is not None else None,
    )
    terrain_raw = (
        str(proj["terrain_class"]) if proj["terrain_class"] is not None else "PLAIN_ROLLING"
    )
    terrain_class = _as_terrain("PLAIN_ROLLING" if terrain_raw == "UNKNOWN" else terrain_raw)

    async with conn.execute(
        """
        SELECT id, source_role, chainage_system, start_ch_m, end_ch_m, length_m,
               tcs_type, carriageway_width_m, paved_shoulder_m, earthen_shoulder_m, provenance_id
        FROM tcs_segments
        WHERE project_id = ?
        ORDER BY start_ch_m ASC
        """,
        (project_id,),
    ) as cur:
        tcs_rows = await cur.fetchall()

    tcs_segments = tuple(
        TcsSegmentRecord(
            id=str(r["id"]),
            source_role=str(r["source_role"]),
            chainage_system=_as_chainage_system(str(r["chainage_system"])),
            start_ch_m=float(r["start_ch_m"]),
            end_ch_m=float(r["end_ch_m"]),
            length_m=float(r["length_m"]),
            tcs_type=str(r["tcs_type"]),
            carriageway_width_m=float(r["carriageway_width_m"])
            if r["carriageway_width_m"] is not None
            else None,
            paved_shoulder_m=float(r["paved_shoulder_m"])
            if r["paved_shoulder_m"] is not None
            else None,
            earthen_shoulder_m=float(r["earthen_shoulder_m"])
            if r["earthen_shoulder_m"] is not None
            else None,
            provenance_id=str(r["provenance_id"]),
        )
        for r in tcs_rows
    )

    async with conn.execute(
        """
        SELECT id, curve_no, chainage_system, hip_chainage_m, start_ch_m, end_ch_m,
               radius_m, deflection_deg, transition_len_m, superelevation_pct,
               extra_widening_m, design_speed_kmph, provenance_id
        FROM curves
        WHERE project_id = ?
        ORDER BY COALESCE(hip_chainage_m, start_ch_m, 0) ASC
        """,
        (project_id,),
    ) as cur:
        curve_rows = await cur.fetchall()

    curves = tuple(
        CurveRecord(
            id=str(r["id"]),
            curve_no=str(r["curve_no"]) if r["curve_no"] is not None else None,
            chainage_system=_as_chainage_system(str(r["chainage_system"])),
            hip_chainage_m=float(r["hip_chainage_m"]) if r["hip_chainage_m"] is not None else None,
            start_ch_m=float(r["start_ch_m"]) if r["start_ch_m"] is not None else None,
            end_ch_m=float(r["end_ch_m"]) if r["end_ch_m"] is not None else None,
            radius_m=float(r["radius_m"]) if r["radius_m"] is not None else None,
            deflection_deg=float(r["deflection_deg"]) if r["deflection_deg"] is not None else None,
            transition_len_m=float(r["transition_len_m"])
            if r["transition_len_m"] is not None
            else None,
            superelevation_pct=float(r["superelevation_pct"])
            if r["superelevation_pct"] is not None
            else None,
            extra_widening_m=float(r["extra_widening_m"])
            if r["extra_widening_m"] is not None
            else None,
            design_speed_kmph=float(r["design_speed_kmph"])
            if r["design_speed_kmph"] is not None
            else None,
            provenance_id=str(r["provenance_id"]),
        )
        for r in curve_rows
    )

    async with conn.execute(
        """
        SELECT id, source_role, structure_type, chainage_system, chainage_m,
               span_arrangement, vertical_clearance_m, width_m, proposed_action, provenance_id
        FROM structures
        WHERE project_id = ?
        ORDER BY COALESCE(chainage_m, 0) ASC
        """,
        (project_id,),
    ) as cur:
        struct_rows = await cur.fetchall()

    structures = tuple(
        StructureRecord(
            id=str(r["id"]),
            source_role=str(r["source_role"]),
            structure_type=str(r["structure_type"]),
            chainage_system=_as_chainage_system(str(r["chainage_system"])),
            chainage_m=float(r["chainage_m"]) if r["chainage_m"] is not None else None,
            span_arrangement=str(r["span_arrangement"])
            if r["span_arrangement"] is not None
            else None,
            vertical_clearance_m=float(r["vertical_clearance_m"])
            if r["vertical_clearance_m"] is not None
            else None,
            width_m=float(r["width_m"]) if r["width_m"] is not None else None,
            proposed_action=str(r["proposed_action"]) if r["proposed_action"] is not None else None,
            provenance_id=str(r["provenance_id"]),
        )
        for r in struct_rows
    )

    async with conn.execute(
        """
        SELECT id, sheet_name, row_num, item_code, description, normalized_desc,
               unit, quantity, rate, cached_amount, formula_str, is_subtotal, provenance_id
        FROM boq_items
        WHERE project_id = ?
        ORDER BY sheet_name ASC, row_num ASC
        """,
        (project_id,),
    ) as cur:
        boq_rows = await cur.fetchall()

    boq_items = tuple(
        BoqItemRecord(
            id=str(r["id"]),
            sheet_name=str(r["sheet_name"]),
            row_num=int(r["row_num"]),
            item_code=str(r["item_code"]) if r["item_code"] is not None else None,
            description=str(r["description"]),
            normalized_desc=str(r["normalized_desc"]),
            unit=str(r["unit"]) if r["unit"] is not None else None,
            quantity=float(r["quantity"]) if r["quantity"] is not None else None,
            rate=float(r["rate"]) if r["rate"] is not None else None,
            cached_amount=float(r["cached_amount"]) if r["cached_amount"] is not None else None,
            formula_str=str(r["formula_str"]) if r["formula_str"] is not None else None,
            is_subtotal=int(r["is_subtotal"]),
            provenance_id=str(r["provenance_id"]),
        )
        for r in boq_rows
    )

    async with conn.execute(
        """
        SELECT existing_ch_m, design_ch_m, provenance_id
        FROM chainage_mapping
        WHERE project_id = ?
        ORDER BY existing_ch_m ASC
        """,
        (project_id,),
    ) as cur:
        ch_rows = await cur.fetchall()

    chainage_mapping = tuple(
        ChainageMappingRecord(
            existing_ch_m=float(r["existing_ch_m"]),
            design_ch_m=float(r["design_ch_m"]),
            provenance_id=str(r["provenance_id"]) if r["provenance_id"] is not None else None,
        )
        for r in ch_rows
    )

    alignment_len_m: float | None = None
    alignment_prov_id: str | None = None
    async with conn.execute(
        "SELECT file_id, geodesic_length_m FROM alignment_geometry WHERE project_id = ?",
        (project_id,),
    ) as cur:
        aln_row = await cur.fetchone()
    if aln_row is not None:
        alignment_len_m = float(aln_row["geodesic_length_m"])
        async with conn.execute(
            """
            SELECT id FROM provenance_spans
            WHERE project_id = ? AND file_id = ?
            LIMIT 1
            """,
            (project_id, str(aln_row["file_id"])),
        ) as cur:
            prov_row = await cur.fetchone()
        if prov_row is not None:
            alignment_prov_id = str(prov_row["id"])

    async with conn.execute(
        """
        SELECT id, design_life_years, cbr_pct, projected_msa, design_msa,
               growth_rate_pct, traffic_lane_config, provenance_id
        FROM traffic_surveys
        WHERE project_id = ?
        """,
        (project_id,),
    ) as cur:
        traf_rows = await cur.fetchall()

    traffic_surveys = tuple(
        TrafficSurveyRecord(
            id=str(r["id"]),
            design_life_years=float(r["design_life_years"])
            if r["design_life_years"] is not None
            else None,
            cbr_pct=float(r["cbr_pct"]) if r["cbr_pct"] is not None else None,
            projected_msa=float(r["projected_msa"]) if r["projected_msa"] is not None else None,
            design_msa=float(r["design_msa"]) if r["design_msa"] is not None else None,
            growth_rate_pct=float(r["growth_rate_pct"])
            if r["growth_rate_pct"] is not None
            else None,
            traffic_lane_config=str(r["traffic_lane_config"])
            if r["traffic_lane_config"] is not None
            else None,
            provenance_id=str(r["provenance_id"]),
        )
        for r in traf_rows
    )

    async with conn.execute(
        """
        SELECT id, source_role, pavement_type, roadway_element, chainage_system,
               start_ch_m, end_ch_m, design_life_years, design_msa, bc_mm, dbm_mm,
               wmm_mm, gsb_mm, pqc_mm, dlc_mm, provenance_id
        FROM pavement_designs
        WHERE project_id = ?
        """,
        (project_id,),
    ) as cur:
        pav_rows = await cur.fetchall()

    pavement_designs = tuple(
        PavementDesignRecord(
            id=str(r["id"]),
            source_role=str(r["source_role"]),
            pavement_type=str(r["pavement_type"]),
            chainage_system=_as_chainage_system(str(r["chainage_system"])),
            start_ch_m=float(r["start_ch_m"]) if r["start_ch_m"] is not None else None,
            end_ch_m=float(r["end_ch_m"]) if r["end_ch_m"] is not None else None,
            design_life_years=float(r["design_life_years"])
            if r["design_life_years"] is not None
            else None,
            design_msa=float(r["design_msa"]) if r["design_msa"] is not None else None,
            bc_mm=float(r["bc_mm"]) if r["bc_mm"] is not None else None,
            dbm_mm=float(r["dbm_mm"]) if r["dbm_mm"] is not None else None,
            wmm_mm=float(r["wmm_mm"]) if r["wmm_mm"] is not None else None,
            gsb_mm=float(r["gsb_mm"]) if r["gsb_mm"] is not None else None,
            pqc_mm=float(r["pqc_mm"]) if r["pqc_mm"] is not None else None,
            dlc_mm=float(r["dlc_mm"]) if r["dlc_mm"] is not None else None,
            provenance_id=str(r["provenance_id"]),
            roadway_element=(
                str(r["roadway_element"])
                if "roadway_element" in r.keys() and r["roadway_element"] is not None
                else "MCW"
            ),
        )
        for r in pav_rows
    )

    async with conn.execute(
        """
        SELECT id, source_role, total_length_m, total_cost_cr, culvert_count,
               minor_bridge_count, major_bridge_count, vup_count, lvup_count,
               rob_count, junction_count, bus_bay_count, kpi_provenance_json, provenance_id
        FROM summary_kpis
        WHERE project_id = ?
        """,
        (project_id,),
    ) as cur:
        kpi_rows = await cur.fetchall()

    def _parse_kpi_prov_json(raw: Any) -> dict[str, str]:
        if not raw:
            return {}
        try:
            loaded = json.loads(str(raw))
            if isinstance(loaded, dict):
                return {str(k): str(v) for k, v in loaded.items() if v}
        except Exception:
            pass
        return {}

    summary_kpis = tuple(
        SummaryKpiRecord(
            id=str(r["id"]),
            source_role=str(r["source_role"]),
            total_length_m=float(r["total_length_m"]) if r["total_length_m"] is not None else None,
            total_cost_cr=float(r["total_cost_cr"]) if r["total_cost_cr"] is not None else None,
            culvert_count=int(r["culvert_count"]) if r["culvert_count"] is not None else None,
            minor_bridge_count=int(r["minor_bridge_count"])
            if r["minor_bridge_count"] is not None
            else None,
            major_bridge_count=int(r["major_bridge_count"])
            if r["major_bridge_count"] is not None
            else None,
            vup_count=int(r["vup_count"]) if r["vup_count"] is not None else None,
            lvup_count=int(r["lvup_count"]) if r["lvup_count"] is not None else None,
            rob_count=int(r["rob_count"]) if r["rob_count"] is not None else None,
            junction_count=int(r["junction_count"]) if r["junction_count"] is not None else None,
            bus_bay_count=int(r["bus_bay_count"]) if r["bus_bay_count"] is not None else None,
            provenance_id=str(r["provenance_id"]),
            kpi_provenance_ids=_parse_kpi_prov_json(r["kpi_provenance_json"]),
        )
        for r in kpi_rows
    )

    async with conn.execute(
        """
        SELECT id, start_ch_m, end_ch_m, length_m, speed_kmph, zone_label, provenance_id
        FROM schedule_d_speed_zones
        WHERE project_id = ?
        ORDER BY start_ch_m ASC
        """,
        (project_id,),
    ) as cur:
        zone_rows = await cur.fetchall()

    speed_deviation_zones = tuple(
        SpeedDeviationZoneRecord(
            id=str(r["id"]),
            start_ch_m=float(r["start_ch_m"]),
            end_ch_m=float(r["end_ch_m"]),
            length_m=float(r["length_m"]),
            speed_kmph=float(r["speed_kmph"]),
            zone_label=str(r["zone_label"]) if r["zone_label"] is not None else None,
            provenance_id=str(r["provenance_id"]),
        )
        for r in zone_rows
    )

    async with conn.execute(
        """
        SELECT id, source_role, conflict_type, primary_manual, conflicting_manual,
               primary_provenance_id, conflicting_provenance_id, summary
        FROM schedule_d_conflicts
        WHERE project_id = ?
        """,
        (project_id,),
    ) as cur:
        conflict_rows = await cur.fetchall()

    schedule_d_conflicts = tuple(
        ScheduleDConflictRecord(
            id=str(r["id"]),
            source_role=str(r["source_role"]),
            conflict_type=str(r["conflict_type"]),
            primary_manual=str(r["primary_manual"]),
            conflicting_manual=str(r["conflicting_manual"]),
            primary_provenance_id=str(r["primary_provenance_id"]),
            conflicting_provenance_id=str(r["conflicting_provenance_id"]),
            summary=str(r["summary"]),
        )
        for r in conflict_rows
    )

    async with conn.execute(
        "SELECT id FROM provenance_spans WHERE project_id = ? LIMIT 1",
        (project_id,),
    ) as cur:
        fb_row = await cur.fetchone()
    fallback_prov_id = str(fb_row["id"]) if fb_row is not None else None

    return VerificationBundle(
        project_id=project_id,
        irc_standard=governing_irc,
        terrain_class=terrain_class,
        tcs_segments=tcs_segments,
        curves=curves,
        structures=structures,
        boq_items=boq_items,
        chainage_mapping=chainage_mapping,
        alignment_geodesic_length_m=alignment_len_m,
        alignment_provenance_id=alignment_prov_id,
        traffic_surveys=traffic_surveys,
        pavement_designs=pavement_designs,
        summary_kpis=summary_kpis,
        speed_deviation_zones=speed_deviation_zones,
        schedule_d_conflicts=schedule_d_conflicts,
        fallback_provenance_id=fallback_prov_id,
    )


def run_verification_bundle(bundle: VerificationBundle) -> list[AuditFindingCandidate]:
    """Execute Suites A-E deterministically against an in-memory ``VerificationBundle``."""
    severity_rank = {"CRITICAL": 0, "MAJOR": 1, "MINOR": 2, "ADVISORY": 3}
    all_findings: list[AuditFindingCandidate] = []
    all_findings.extend(run_chainage_suite(bundle))
    all_findings.extend(run_geometry_suite(bundle))
    all_findings.extend(run_reconcile_suite(bundle))
    all_findings.extend(run_pavement_suite(bundle))
    all_findings.extend(run_boq_suite(bundle))

    all_findings.sort(
        key=lambda f: (
            severity_rank.get(f.severity, 9),
            f.suite,
            f.rule_id,
            f.chainage_m if f.chainage_m is not None else -1.0,
            f.title,
        )
    )
    return all_findings


async def run_verification_engine(
    conn: aiosqlite.Connection,
    project_id: str,
) -> list[AuditFindingCandidate]:
    """Load canonical SQLite tables for ``project_id`` and execute Suites A-E."""
    bundle = await load_verification_bundle(conn, project_id)
    return run_verification_bundle(bundle)
