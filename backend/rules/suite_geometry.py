"""Suite B: Deterministic IRC geometric validation for horizontal alignment curves."""

from __future__ import annotations

import math
from typing import Any

from backend.ingest.chainage import format_chainage
from backend.rules.models import (
    AuditFindingCandidate,
    CurveRecord,
    SeverityLiteral,
    SpeedDeviationZoneRecord,
    VerificationBundle,
    format_irc_short,
    format_terrain_display,
    load_irc_catalog,
)


def _match_speed_deviation_zone(
    curve: CurveRecord,
    zones: tuple[SpeedDeviationZoneRecord, ...],
) -> SpeedDeviationZoneRecord | None:
    """Return Schedule D Annexure-II deviation zone covering the curve within +/-25 m."""
    if not zones:
        return None
    ref_ch = curve.hip_chainage_m
    if ref_ch is None:
        if curve.start_ch_m is not None and curve.end_ch_m is not None:
            ref_ch = 0.5 * (curve.start_ch_m + curve.end_ch_m)
        else:
            ref_ch = curve.start_ch_m if curve.start_ch_m is not None else curve.end_ch_m
    if ref_ch is None:
        return None
    for zone in zones:
        if (zone.start_ch_m - 25.0) <= ref_ch <= (zone.end_ch_m + 25.0):
            return zone
    return None


def _lookup_speed_thresholds(
    radii_map: dict[str, dict[str, Any]],
    design_speed_kmph: float,
) -> tuple[float, float, int]:
    available = sorted(int(k) for k in radii_map)
    target = available[-1]
    for spd in available:
        if spd >= design_speed_kmph - 1e-6:
            target = spd
            break
    entry = radii_map[str(target)]
    return float(entry["ruling_min_m"]), float(entry["absolute_min_m"]), target


def _ceil_1dp(value: float) -> float:
    """Round minimum engineering thresholds conservatively upward to 1 decimal place."""
    return math.ceil(value * 10.0 - 1e-9) / 10.0


def _ceil_2dp(value: float) -> float:
    """Round small engineering minimum widths conservatively upward to 2 decimal places."""
    return math.ceil(value * 100.0 - 1e-9) / 100.0


def _compute_required_transition_m(
    trans_cfg: dict[str, Any],
    design_speed_kmph: float,
    radius_m: float,
    terrain_class: str,
) -> float:
    c_num = float(trans_cfg["c_numerator"])
    c_off = float(trans_cfg["c_offset"])
    c_min = float(trans_cfg["c_min"])
    c_max = float(trans_cfg["c_max"])
    comfort_c = float(trans_cfg["comfort_coeff"])

    c_val = max(c_min, min(c_max, c_num / (c_off + design_speed_kmph)))
    ls_comfort = comfort_c * (design_speed_kmph**3) / (c_val * radius_m)

    emp_coeff = float(
        trans_cfg["empirical_coeff_mountainous"]
        if terrain_class == "MOUNTAINOUS_STEEP"
        else trans_cfg["empirical_coeff_plain_rolling"]
    )
    ls_emp = emp_coeff * (design_speed_kmph**2) / radius_m
    return _ceil_1dp(max(ls_comfort, ls_emp))


def _compute_required_extra_widening_m(
    ew_cfg: dict[str, Any],
    design_speed_kmph: float,
    radius_m: float,
) -> float:
    lanes = float(ew_cfg["lanes_per_carriageway"])
    wheelbase = float(ew_cfg["wheelbase_m"])
    mechanical = lanes * (wheelbase**2) / (2.0 * radius_m)
    psychological = design_speed_kmph / (9.5 * math.sqrt(radius_m))
    return _ceil_2dp(mechanical + psychological)


def _curve_label(curve: CurveRecord) -> str:
    ch = curve.hip_chainage_m if curve.hip_chainage_m is not None else curve.start_ch_m
    ch_str = format_chainage(ch) if ch is not None else "Unknown Ch"
    return f"{curve.curve_no} ({ch_str})" if curve.curve_no else ch_str


def run_geometry_suite(bundle: VerificationBundle) -> list[AuditFindingCandidate]:
    """Execute Suite B deterministic IRC geometric validation across all parsed curves."""
    if not bundle.curves:
        return []

    catalog: dict[str, Any] = load_irc_catalog(bundle.irc_standard)
    speed_table = catalog["design_speed_kmph"]
    terrain_speeds = speed_table.get(bundle.terrain_class, speed_table["UNKNOWN"])
    ruling_speed = float(terrain_speeds["ruling"])
    min_terrain_speed = float(terrain_speeds["minimum"])
    speed_clause = str(speed_table["clause"])

    horiz = catalog["horizontal_alignment"]
    max_e_pct = float(horiz["max_superelevation_pct"])
    e_clause = str(horiz["superelevation_clause"])
    r_clause = str(horiz["radius_clause"])
    radii_map: dict[str, dict[str, Any]] = horiz["radii_by_speed_kmph"]
    trans_cfg: dict[str, Any] = horiz["transition_curve"]
    trans_clause = str(trans_cfg["clause"])
    trans_threshold_r = float(trans_cfg["min_transition_threshold_radius_m"])
    ew_cfg: dict[str, Any] = horiz["extra_widening"]
    ew_clause = str(ew_cfg["clause"])
    ew_max_r = float(ew_cfg["max_radius_requiring_widening_m"])

    findings: list[AuditFindingCandidate] = []

    for curve in bundle.curves:
        label = _curve_label(curve)
        ch_m = curve.hip_chainage_m if curve.hip_chainage_m is not None else curve.start_ch_m
        matched_zone = _match_speed_deviation_zone(curve, bundle.speed_deviation_zones)
        if curve.design_speed_kmph is not None:
            eff_speed = curve.design_speed_kmph
        elif matched_zone is not None:
            eff_speed = matched_zone.speed_kmph
        else:
            eff_speed = ruling_speed
        tokens: tuple[str, ...] = (curve.curve_no,) if curve.curve_no else ()

        # 1. Design speed drop check (honoring sanctioned Schedule D Annexure-II stretches)
        if curve.design_speed_kmph is not None:
            if matched_zone is not None:
                if curve.design_speed_kmph < matched_zone.speed_kmph - 0.5:
                    sev_spd: SeverityLiteral = (
                        "CRITICAL" if curve.design_speed_kmph < min_terrain_speed - 0.5 else "MAJOR"
                    )
                    findings.append(
                        AuditFindingCandidate(
                            rule_id="GEO-005",
                            suite="GEOMETRY",
                            severity=sev_spd,
                            title=f"Curve Speed Below Sanctioned Deviation Zone: Curve {label}",
                            chainage_m=ch_m,
                            extracted_value_summary=(
                                f"Design speed={curve.design_speed_kmph:.0f} kmph"
                            ),
                            expected_rule_summary=(
                                f"Schedule D deviation speed = {matched_zone.speed_kmph:.0f} kmph "
                                f"({format_chainage(matched_zone.start_ch_m)}-"
                                f"{format_chainage(matched_zone.end_ch_m)})"
                            ),
                            irc_clause_ref=speed_clause,
                            default_observation_text=(
                                f"Curve {label} adopts {curve.design_speed_kmph:.0f} kmph, below "
                                f"Schedule D Annexure-II sanctioned deviation speed "
                                f"{matched_zone.speed_kmph:.0f} kmph."
                            ),
                            default_suggested_action=(
                                f"Upgrade geometry to >= {matched_zone.speed_kmph:.0f} kmph "
                                "or obtain Authority approval."
                            ),
                            provenance_ids=tuple(
                                dict.fromkeys((curve.provenance_id, matched_zone.provenance_id))
                            ),
                            expected_span_tokens=tokens,
                        )
                    )
            elif curve.design_speed_kmph < min_terrain_speed - 0.5:
                findings.append(
                    AuditFindingCandidate(
                        rule_id="GEO-005",
                        suite="GEOMETRY",
                        severity="CRITICAL",
                        title=f"Curve Design Speed Below IRC Minimum: Curve {label}",
                        chainage_m=ch_m,
                        extracted_value_summary=f"Design speed={curve.design_speed_kmph:.0f} kmph",
                        expected_rule_summary=(
                            f"Minimum design speed >= {min_terrain_speed:.0f} kmph "
                            f"(ruling {ruling_speed:.0f} kmph) for "
                            f"{format_terrain_display(bundle.terrain_class)}"
                        ),
                        irc_clause_ref=speed_clause,
                        default_observation_text=(
                            f"Curve {label} adopts design speed {curve.design_speed_kmph:.0f} "
                            f"kmph, falling below the {format_irc_short(bundle.irc_standard)} "
                            f"minimum of {min_terrain_speed:.0f} kmph for "
                            f"{format_terrain_display(bundle.terrain_class)} terrain."
                        ),
                        default_suggested_action=(
                            "Realign horizontal geometry to restore compliant design speed "
                            "or obtain formal IRC relaxation."
                        ),
                        provenance_ids=(curve.provenance_id,),
                        expected_span_tokens=tokens,
                    )
                )
            elif curve.design_speed_kmph < ruling_speed - 0.5:
                findings.append(
                    AuditFindingCandidate(
                        rule_id="GEO-005",
                        suite="GEOMETRY",
                        severity="ADVISORY",
                        title=f"Curve Design Speed Below Ruling Speed: Curve {label}",
                        chainage_m=ch_m,
                        extracted_value_summary=f"Design speed={curve.design_speed_kmph:.0f} kmph",
                        expected_rule_summary=f"Ruling design speed = {ruling_speed:.0f} kmph",
                        irc_clause_ref=speed_clause,
                        default_observation_text=(
                            f"Curve {label} uses design speed {curve.design_speed_kmph:.0f} "
                            f"kmph instead of ruling speed {ruling_speed:.0f} kmph; "
                            "verify advisory speed signage."
                        ),
                        default_suggested_action=(
                            "Verify speed-zone transition signage and justification in Schedule D."
                        ),
                        provenance_ids=(curve.provenance_id,),
                        expected_span_tokens=tokens,
                    )
                )

        # 2. Horizontal curve radius check
        if curve.radius_m is not None:
            ruling_r, abs_r, spd_bracket = _lookup_speed_thresholds(radii_map, eff_speed)
            if curve.radius_m < abs_r - 0.1:
                findings.append(
                    AuditFindingCandidate(
                        rule_id="GEO-001",
                        suite="GEOMETRY",
                        severity="CRITICAL",
                        title=f"Horizontal Radius Below Absolute Minimum: Curve {label}",
                        chainage_m=ch_m,
                        extracted_value_summary=(
                            f"Radius R={curve.radius_m:.1f} m at V={eff_speed:.0f} kmph"
                        ),
                        expected_rule_summary=(
                            f"Absolute minimum R >= {abs_r:.0f} m (ruling {ruling_r:.0f} m) "
                            f"for {spd_bracket} kmph"
                        ),
                        irc_clause_ref=r_clause,
                        default_observation_text=(
                            f"Horizontal curve {label} specifies radius {curve.radius_m:.1f} m "
                            f"at {eff_speed:.0f} kmph, violating the "
                            f"{format_irc_short(bundle.irc_standard)} "
                            f"absolute minimum radius of {abs_r:.0f} m."
                        ),
                        default_suggested_action=(
                            f"Increase curve radius to at least {ruling_r:.0f} m "
                            f"(absolute minimum {abs_r:.0f} m) or realign the horizontal IP."
                        ),
                        provenance_ids=(curve.provenance_id,),
                        expected_span_tokens=(*tokens, f"{curve.radius_m:g}"),
                    )
                )
            elif curve.radius_m < ruling_r - 0.1:
                findings.append(
                    AuditFindingCandidate(
                        rule_id="GEO-001",
                        suite="GEOMETRY",
                        severity="MAJOR",
                        title=f"Horizontal Radius Below Ruling Minimum: Curve {label}",
                        chainage_m=ch_m,
                        extracted_value_summary=(
                            f"Radius R={curve.radius_m:.1f} m at V={eff_speed:.0f} kmph"
                        ),
                        expected_rule_summary=(
                            f"Ruling minimum R >= {ruling_r:.0f} m for {spd_bracket} kmph"
                        ),
                        irc_clause_ref=r_clause,
                        default_observation_text=(
                            f"Horizontal curve {label} has radius {curve.radius_m:.1f} m "
                            f"(< ruling minimum {ruling_r:.0f} m at {eff_speed:.0f} kmph)."
                        ),
                        default_suggested_action=(
                            "Submit justification for below-ruling radius or flatten curve."
                        ),
                        provenance_ids=(curve.provenance_id,),
                        expected_span_tokens=(*tokens, f"{curve.radius_m:g}"),
                    )
                )

        # 3. Superelevation cap check
        if curve.superelevation_pct is not None:
            if curve.superelevation_pct > max_e_pct + 0.01 or curve.superelevation_pct < 0.0:
                findings.append(
                    AuditFindingCandidate(
                        rule_id="GEO-002",
                        suite="GEOMETRY",
                        severity="CRITICAL",
                        title=f"Superelevation Exceeds IRC Maximum: Curve {label}",
                        chainage_m=ch_m,
                        extracted_value_summary=f"Superelevation e={curve.superelevation_pct:.2f}%",
                        expected_rule_summary=(
                            f"0% <= superelevation <= {max_e_pct:.1f}% (5.0% in built-up)"
                        ),
                        irc_clause_ref=e_clause,
                        default_observation_text=(
                            f"Curve {label} uses superelevation {curve.superelevation_pct:.2f}%, "
                            f"exceeding the {format_irc_short(bundle.irc_standard)} ceiling of "
                            f"{max_e_pct:.1f}%."
                        ),
                        default_suggested_action=(
                            f"Cap superelevation at {max_e_pct:.1f}% (or 5.0% in built-up zones) "
                            "and flatten curve radius."
                        ),
                        provenance_ids=(curve.provenance_id,),
                        expected_span_tokens=tokens,
                    )
                )

        # 4. Spiral transition length check
        if curve.radius_m is not None and curve.radius_m > 0:
            ls_req = _compute_required_transition_m(
                trans_cfg, eff_speed, curve.radius_m, bundle.terrain_class
            )
            if curve.transition_len_m is not None:
                if curve.transition_len_m < ls_req - 1.0:
                    sev: SeverityLiteral = (
                        "CRITICAL" if curve.transition_len_m < (0.7 * ls_req) else "MAJOR"
                    )
                    findings.append(
                        AuditFindingCandidate(
                            rule_id="GEO-003",
                            suite="GEOMETRY",
                            severity=sev,
                            title=f"Insufficient Spiral Transition Length: Curve {label}",
                            chainage_m=ch_m,
                            extracted_value_summary=(
                                f"Transition Ls={curve.transition_len_m:.1f} m "
                                f"(R={curve.radius_m:.1f} m, V={eff_speed:.0f} kmph)"
                            ),
                            expected_rule_summary=(
                                f"Minimum spiral transition length Ls >= {ls_req:.1f} m"
                            ),
                            irc_clause_ref=trans_clause,
                            default_observation_text=(
                                f"Curve {label} transition is {curve.transition_len_m:.1f} m, "
                                f"below the IRC required length {ls_req:.1f} m for "
                                f"R={curve.radius_m:.1f} m and V={eff_speed:.0f} kmph."
                            ),
                            default_suggested_action=(
                                f"Increase spiral transition length to >= {ls_req:.1f} m "
                                "at both curve ends."
                            ),
                            provenance_ids=(curve.provenance_id,),
                            expected_span_tokens=tokens,
                        )
                    )
            elif curve.radius_m < trans_threshold_r and ls_req >= 15.0:
                findings.append(
                    AuditFindingCandidate(
                        rule_id="GEO-003",
                        suite="GEOMETRY",
                        severity="MAJOR",
                        title=f"Missing Spiral Transition Length on Curve {label}",
                        chainage_m=ch_m,
                        extracted_value_summary=(
                            f"Transition Ls not provided (R={curve.radius_m:.1f} m)"
                        ),
                        expected_rule_summary=(
                            f"Spiral transition Ls >= {ls_req:.1f} m required "
                            f"for R < {trans_threshold_r:.0f} m"
                        ),
                        irc_clause_ref=trans_clause,
                        default_observation_text=(
                            f"Curve {label} (R={curve.radius_m:.1f} m) omits transition length; "
                            f"IRC mandates Ls >= {ls_req:.1f} m."
                        ),
                        default_suggested_action=(
                            f"Specify and verify spiral transition length >= {ls_req:.1f} m."
                        ),
                        provenance_ids=(curve.provenance_id,),
                        expected_span_tokens=tokens,
                    )
                )

        # 5. Extra widening check when R <= 300 m
        if curve.radius_m is not None and 0.0 < curve.radius_m <= ew_max_r:
            we_req = _compute_required_extra_widening_m(ew_cfg, eff_speed, curve.radius_m)
            if curve.extra_widening_m is None or curve.extra_widening_m < (we_req - 0.10):
                provided = (
                    f"{curve.extra_widening_m:.2f} m"
                    if curve.extra_widening_m is not None
                    else "Not provided (0.0 m)"
                )
                findings.append(
                    AuditFindingCandidate(
                        rule_id="GEO-004",
                        suite="GEOMETRY",
                        severity="MAJOR",
                        title=f"Extra Widening Deficit on Tight Curve {label}",
                        chainage_m=ch_m,
                        extracted_value_summary=(
                            f"Extra widening={provided} at R={curve.radius_m:.1f} m"
                        ),
                        expected_rule_summary=(
                            f"Extra widening We >= {we_req:.2f} m required "
                            f"for R <= {ew_max_r:.0f} m"
                        ),
                        irc_clause_ref=ew_clause,
                        default_observation_text=(
                            f"Curve {label} (R={curve.radius_m:.1f} m <= {ew_max_r:.0f} m) "
                            f"provides extra widening {provided}, below IRC requirement "
                            f"{we_req:.2f} m."
                        ),
                        default_suggested_action=(
                            f"Provide extra carriageway widening >= {we_req:.2f} m "
                            "across the curve."
                        ),
                        provenance_ids=(curve.provenance_id,),
                        expected_span_tokens=tokens,
                    )
                )

    return findings
