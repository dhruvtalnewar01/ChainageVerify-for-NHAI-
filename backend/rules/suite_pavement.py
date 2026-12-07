"""Suite D: Deterministic Traffic Survey -> Pavement Design -> TCS -> BOQ chain checks."""

from __future__ import annotations

import re
from typing import Any

from backend.rules.models import (
    AuditFindingCandidate,
    PavementDesignRecord,
    TrafficSurveyRecord,
    VerificationBundle,
    format_doc_role,
    format_irc_short,
    load_irc_catalog,
)

_BOQ_LAYER_KEYWORDS: dict[str, tuple[re.Pattern[str], ...]] = {
    "gsb_mm": (
        re.compile(r"\bgranular\s+sub[\s\-]?base\b", re.I),
        re.compile(r"\bgsb\b", re.I),
    ),
    "wmm_mm": (
        re.compile(r"\bwet\s+mix\s+macadam\b", re.I),
        re.compile(r"\bwmm\b", re.I),
    ),
    "dbm_mm": (
        re.compile(r"\bdense\s+(?:graded\s+)?bituminous\s+macadam\b", re.I),
        re.compile(r"\bdbm\b", re.I),
    ),
    "bc_mm": (
        re.compile(r"\bbituminous\s+concrete\b", re.I),
        re.compile(r"\bbc\b", re.I),
    ),
    "pqc_mm": (
        re.compile(r"\bpavement\s+quality\s+concrete\b", re.I),
        re.compile(r"\b(?:plain\s+)?cement\s+concrete\s+pavement\b", re.I),
        re.compile(r"\bpqc\b", re.I),
    ),
    "dlc_mm": (
        re.compile(r"\bdry\s+lean\s+(?:cement\s+)?concrete\b", re.I),
        re.compile(r"\bdlc\b", re.I),
    ),
}

_LAYER_LABELS: dict[str, str] = {
    "gsb_mm": "Granular Sub Base (GSB)",
    "wmm_mm": "Wet Mix Macadam (WMM)",
    "dbm_mm": "Dense Bituminous Macadam (DBM)",
    "bc_mm": "Bituminous Concrete (BC)",
    "pqc_mm": "Pavement Quality Concrete (PQC)",
    "dlc_mm": "Dry Lean Concrete (DLC)",
}


def _pavement_completeness(d: PavementDesignRecord) -> tuple[int, int, int]:
    layers = sum(
        1
        for attr in ("bc_mm", "dbm_mm", "wmm_mm", "gsb_mm", "pqc_mm", "dlc_mm")
        if getattr(d, attr) is not None
    )
    meta = (1 if d.design_msa is not None else 0) + (1 if d.design_life_years is not None else 0)
    flex_bonus = 1 if d.pavement_type.upper() == "FLEXIBLE" else 0
    return (layers, meta, flex_bonus)


def _matches_pavement_type(d: PavementDesignRecord, target_type: str) -> bool:
    up = d.pavement_type.upper()
    if target_type == "FLEXIBLE":
        if "FLEXIBLE" in up:
            return True
        return d.bc_mm is not None or d.dbm_mm is not None or d.wmm_mm is not None
    if target_type == "RIGID":
        if "RIGID" in up:
            return True
        return d.pqc_mm is not None or d.dlc_mm is not None
    return True


def _best_pavement_for_role(
    designs: tuple[PavementDesignRecord, ...],
    role: str,
    *,
    pavement_type: str | None = None,
    roadway_element: str | None = "MCW",
) -> PavementDesignRecord | None:
    role_rows = [
        d
        for d in designs
        if d.source_role == role
        and (
            roadway_element is None
            or d.roadway_element.upper() == roadway_element.upper()
        )
    ]
    if pavement_type is not None:
        role_rows = [d for d in role_rows if _matches_pavement_type(d, pavement_type)]
    if not role_rows:
        return None
    best = max(role_rows, key=_pavement_completeness)
    all_role_mcw = [
        d
        for d in designs
        if d.source_role == role
        and (roadway_element is None or d.roadway_element.upper() == roadway_element.upper())
    ]
    # Enrich missing design_life_years / design_msa from sibling rows in the same role
    life = best.design_life_years or next(
        (d.design_life_years for d in all_role_mcw if d.design_life_years is not None), None
    )
    msa = best.design_msa or next(
        (d.design_msa for d in all_role_mcw if d.design_msa is not None), None
    )
    if life != best.design_life_years or msa != best.design_msa:
        return PavementDesignRecord(
            id=best.id,
            source_role=best.source_role,
            pavement_type=best.pavement_type,
            chainage_system=best.chainage_system,
            start_ch_m=best.start_ch_m,
            end_ch_m=best.end_ch_m,
            design_life_years=life,
            design_msa=msa,
            bc_mm=best.bc_mm,
            dbm_mm=best.dbm_mm,
            wmm_mm=best.wmm_mm,
            gsb_mm=best.gsb_mm,
            pqc_mm=best.pqc_mm,
            dlc_mm=best.dlc_mm,
            provenance_id=best.provenance_id,
            roadway_element=best.roadway_element,
        )
    return best


def _select_primary_pavement(
    designs: tuple[PavementDesignRecord, ...],
) -> PavementDesignRecord | None:
    mcw = tuple(d for d in designs if d.roadway_element.upper() != "SLIP_SERVICE_ROAD")
    pool = mcw or designs
    for role in ("PAVEMENT_DESIGN", "DRAFT_DPR", "TCS_SCHEDULE", "TCS_DRAWING", "SCHEDULE_B"):
        picked = _best_pavement_for_role(pool, role)
        if picked is not None:
            return picked
    return pool[0] if pool else None


def _select_primary_traffic(
    surveys: tuple[TrafficSurveyRecord, ...],
) -> TrafficSurveyRecord | None:
    if not surveys:
        return None
    return max(
        surveys,
        key=lambda t: (
            1 if (t.design_msa is not None or t.projected_msa is not None) else 0,
            1 if t.design_life_years is not None else 0,
            float(t.design_msa if t.design_msa is not None else (t.projected_msa or 0.0)),
        ),
    )


def _lookup_min_flexible_crust(pav_cfg: dict[str, Any], design_msa: float) -> dict[str, float]:
    brackets = pav_cfg["min_crust_by_msa"]
    chosen = brackets[-1]
    for br in brackets:
        if design_msa <= float(br["max_msa"]) + 1e-6:
            chosen = br
            break
    return {
        "gsb_mm": float(chosen["gsb_mm"]),
        "wmm_mm": float(chosen["wmm_mm"]),
        "dbm_mm": float(chosen["dbm_mm"]),
        "bc_mm": float(chosen["bc_mm"]),
    }


def run_pavement_suite(bundle: VerificationBundle) -> list[AuditFindingCandidate]:
    """Execute Suite D deterministic Traffic -> Pavement -> TCS -> BOQ validation."""
    findings: list[AuditFindingCandidate] = []
    catalog: dict[str, Any] = load_irc_catalog(bundle.irc_standard)
    pav_cfg = catalog["pavement"]
    pav_clause = str(pav_cfg["clause"])
    flex_min_life = float(pav_cfg["flexible_min_design_life_years"])
    rigid_min_life = float(pav_cfg["rigid_min_design_life_years"])
    min_msa_nh = float(pav_cfg["min_design_msa_nh"])
    tol_mm = float(pav_cfg["layer_tolerance_mm"])

    mcw_designs = tuple(
        d
        for d in bundle.pavement_designs
        if d.roadway_element.upper() != "SLIP_SERVICE_ROAD"
        and not (
            ("service road" in d.pavement_type.lower() or "slip road" in d.pavement_type.lower())
            and "main" not in d.pavement_type.lower()
        )
    )
    irc_label = format_irc_short(bundle.irc_standard)
    primary_pav = _select_primary_pavement(mcw_designs)
    traffic = _select_primary_traffic(bundle.traffic_surveys)

    # 1. Traffic Survey MSA vs Pavement Design MSA
    traffic_msa: float | None = None
    if traffic is not None:
        traffic_msa = (
            traffic.design_msa if traffic.design_msa is not None else traffic.projected_msa
        )

    if (
        traffic is not None
        and primary_pav is not None
        and traffic_msa is not None
        and primary_pav.design_msa is not None
    ):
        if primary_pav.design_msa < traffic_msa - 0.5:
            findings.append(
                AuditFindingCandidate(
                    rule_id="PAV-001",
                    suite="PAVEMENT",
                    severity="CRITICAL",
                    title="Pavement Design MSA Below Traffic Survey Projection",
                    chainage_m=None,
                    extracted_value_summary=(
                        f"Pavement Design={primary_pav.design_msa:.1f} MSA vs "
                        f"Traffic Survey={traffic_msa:.1f} MSA"
                    ),
                    expected_rule_summary=(
                        "Pavement design MSA must be >= Traffic Survey projected/design MSA"
                    ),
                    irc_clause_ref=pav_clause,
                    default_observation_text=(
                        f"Pavement Design Report adopts {primary_pav.design_msa:.1f} MSA, "
                        f"under-designing against Traffic Survey loading of {traffic_msa:.1f} MSA."
                    ),
                    default_suggested_action=(
                        f"Redesign pavement crust for >= {traffic_msa:.1f} MSA per {pav_clause}."
                    ),
                    provenance_ids=(traffic.provenance_id, primary_pav.provenance_id),
                    expected_span_tokens=(f"{primary_pav.design_msa:g}",),
                )
            )
        elif abs(primary_pav.design_msa - traffic_msa) > 5.0:
            findings.append(
                AuditFindingCandidate(
                    rule_id="PAV-001",
                    suite="PAVEMENT",
                    severity="MAJOR",
                    title="Traffic Survey vs Pavement Design MSA Divergence",
                    chainage_m=None,
                    extracted_value_summary=(
                        f"Pavement Design={primary_pav.design_msa:.1f} MSA vs "
                        f"Traffic Survey={traffic_msa:.1f} MSA"
                    ),
                    expected_rule_summary=(
                        "Traffic Survey and Pavement Design MSA must match within +/-5.0 MSA"
                    ),
                    irc_clause_ref=pav_clause,
                    default_observation_text=(
                        f"Pavement Design ({primary_pav.design_msa:.1f} MSA) diverges from "
                        f"Traffic Survey ({traffic_msa:.1f} MSA)."
                    ),
                    default_suggested_action=(
                        "Align design traffic MSA between Traffic Survey and Pavement Design."
                    ),
                    provenance_ids=(traffic.provenance_id, primary_pav.provenance_id),
                )
            )

    # Check minimum NH MSA threshold
    governing_msa = (
        primary_pav.design_msa
        if primary_pav is not None and primary_pav.design_msa is not None
        else traffic_msa
    )
    msa_prov = (
        primary_pav.provenance_id
        if primary_pav is not None and primary_pav.design_msa is not None
        else (traffic.provenance_id if traffic is not None else None)
    )
    if governing_msa is not None and msa_prov is not None and governing_msa < (min_msa_nh - 0.1):
        findings.append(
            AuditFindingCandidate(
                rule_id="PAV-001",
                suite="PAVEMENT",
                severity="MAJOR",
                title="Design Traffic Loading Below IRC Minimum MSA",
                chainage_m=None,
                extracted_value_summary=f"Design traffic={governing_msa:.1f} MSA",
                    expected_rule_summary=(
                        f"Minimum design traffic >= {min_msa_nh:.0f} MSA under {irc_label}"
                    ),
                    irc_clause_ref=pav_clause,
                    default_observation_text=(
                        f"Adopted design traffic ({governing_msa:.1f} MSA) is below the "
                        f"{irc_label} minimum of {min_msa_nh:.0f} MSA."
                    ),
                default_suggested_action=f"Adopt minimum design traffic of {min_msa_nh:.0f} MSA.",
                provenance_ids=(msa_prov,),
            )
        )

    # 2. Design life validation
    if primary_pav is not None and primary_pav.design_life_years is not None:
        is_rigid = primary_pav.pavement_type.upper() == "RIGID" or (
            primary_pav.pqc_mm is not None and primary_pav.dbm_mm is None
        )
        req_life = rigid_min_life if is_rigid else flex_min_life
        if primary_pav.design_life_years < (req_life - 0.5):
            findings.append(
                AuditFindingCandidate(
                    rule_id="PAV-002",
                    suite="PAVEMENT",
                    severity="CRITICAL",
                    title="Pavement Design Life Below IRC Standard",
                    chainage_m=None,
                    extracted_value_summary=(
                        f"Design life={primary_pav.design_life_years:.0f} years "
                        f"({primary_pav.pavement_type})"
                    ),
                    expected_rule_summary=(
                        f"Minimum design life >= {req_life:.0f} years ({irc_label})"
                    ),
                    irc_clause_ref=pav_clause,
                    default_observation_text=(
                        f"Pavement design adopts {primary_pav.design_life_years:.0f}-year life, "
                        f"below the {irc_label} minimum of {req_life:.0f} years."
                    ),
                    default_suggested_action=(
                        f"Revise pavement thickness design for a {req_life:.0f}-year design life."
                    ),
                    provenance_ids=(primary_pav.provenance_id,),
                    expected_span_tokens=(f"{primary_pav.design_life_years:g}",),
                )
            )

    # 3. Minimum crust thickness check against IRC MSA requirements
    if primary_pav is not None:
        is_rigid = primary_pav.pavement_type.upper() == "RIGID" or (
            primary_pav.pqc_mm is not None and primary_pav.dbm_mm is None
        )
        if is_rigid:
            rigid_min = pav_cfg["rigid_min_layers"]
            for layer_attr in ("dlc_mm", "pqc_mm"):
                actual = getattr(primary_pav, layer_attr)
                req_mm = float(rigid_min[layer_attr])
                if actual is not None and actual < (req_mm - tol_mm):
                    deficit = req_mm - actual
                    findings.append(
                        AuditFindingCandidate(
                            rule_id="PAV-003",
                            suite="PAVEMENT",
                            severity="CRITICAL" if deficit >= 10.0 else "MAJOR",
                            title=f"{_LAYER_LABELS[layer_attr]} Thickness Below IRC Minimum",
                            chainage_m=primary_pav.start_ch_m,
                            extracted_value_summary=f"{_LAYER_LABELS[layer_attr]}={actual:.0f} mm",
                            expected_rule_summary=(
                                f"Minimum {_LAYER_LABELS[layer_attr]} >= {req_mm:.0f} mm"
                            ),
                            irc_clause_ref=pav_clause,
                            default_observation_text=(
                                f"Rigid pavement {_LAYER_LABELS[layer_attr]} ({actual:.0f} mm) "
                                f"is below {irc_label} minimum ({req_mm:.0f} mm)."
                            ),
                            default_suggested_action=(
                                f"Increase {_LAYER_LABELS[layer_attr]} to >= {req_mm:.0f} mm."
                            ),
                            provenance_ids=(primary_pav.provenance_id,),
                            expected_span_tokens=(f"{actual:g}",),
                        )
                    )
        else:
            msa_for_crust = max(
                governing_msa if governing_msa is not None else min_msa_nh,
                traffic_msa if traffic_msa is not None else 0.0,
            )
            min_crust = _lookup_min_flexible_crust(pav_cfg, msa_for_crust)
            sched_b_flex = _best_pavement_for_role(
                mcw_designs, "SCHEDULE_B", pavement_type="FLEXIBLE"
            )
            for layer_attr, req_mm in min_crust.items():
                actual = getattr(primary_pav, layer_attr)
                if actual is not None and actual < (req_mm - tol_mm):
                    deficit = req_mm - actual
                    wmm_val = primary_pav.wmm_mm or (
                        sched_b_flex.wmm_mm if sched_b_flex is not None else None
                    )
                    if layer_attr == "dbm_mm" and wmm_val is not None and wmm_val >= 250.0:
                        action_text = (
                            f"Verify mechanistic-empirical (IITPAVE / IRC:SP:59) design "
                            f"justification for adopting {actual:.0f} mm DBM over "
                            f"{wmm_val:.0f} mm geogrid-reinforced WMM against Schedule B "
                            f"Clause 5.3.1, or revise DBM thickness to meet IRC:37-2018 "
                            f"(>= {req_mm:.0f} mm)."
                        )
                    else:
                        action_text = (
                            f"Increase {_LAYER_LABELS[layer_attr]} to >= {req_mm:.0f} mm."
                        )
                    findings.append(
                        AuditFindingCandidate(
                            rule_id="PAV-003",
                            suite="PAVEMENT",
                            severity="CRITICAL" if deficit >= 10.0 else "MAJOR",
                            title=(
                                f"{_LAYER_LABELS[layer_attr]} Below IRC Minimum "
                                f"({msa_for_crust:.0f} MSA)"
                            ),
                            chainage_m=primary_pav.start_ch_m,
                            extracted_value_summary=f"{_LAYER_LABELS[layer_attr]}={actual:.0f} mm",
                            expected_rule_summary=(
                                f"Min {_LAYER_LABELS[layer_attr]} >= {req_mm:.0f} mm "
                                f"for {msa_for_crust:.0f} MSA"
                            ),
                            irc_clause_ref=pav_clause,
                            default_observation_text=(
                                f"Designed {_LAYER_LABELS[layer_attr]} ({actual:.0f} mm) is below "
                                f"the {req_mm:.0f} mm minimum for {msa_for_crust:.0f} MSA."
                            ),
                            default_suggested_action=action_text,
                            provenance_ids=(primary_pav.provenance_id,),
                            expected_span_tokens=(f"{actual:g}",),
                        )
                    )

    # 4. Pavement Design vs TCS cross-section layer thickness match (±5 mm)
    # Compare Main Carriageway (MCW) layers strictly against MCW layers of the same pavement type
    # (never compare Main Carriageway Rigid PQC=300 mm against Slip/Service Road PQC=230 mm).
    rep_pairs: list[tuple[str, PavementDesignRecord]] = []
    for ptype in ("FLEXIBLE", "RIGID"):
        typed_rep = _best_pavement_for_role(mcw_designs, "PAVEMENT_DESIGN", pavement_type=ptype)
        if typed_rep is not None:
            rep_pairs.append((ptype, typed_rep))
    if not rep_pairs:
        fallback_rep = _best_pavement_for_role(mcw_designs, "PAVEMENT_DESIGN")
        if fallback_rep is not None:
            rep_pairs.append((fallback_rep.pavement_type.upper(), fallback_rep))

    tcs_designs = [
        d for d in mcw_designs if d.source_role in ("TCS_SCHEDULE", "TCS_DRAWING")
    ]
    if rep_pairs and tcs_designs:
        seen_tcs_crusts: set[tuple[Any, ...]] = set()
        for rep_ptype, rep in rep_pairs:
            allowed_attrs: tuple[str, ...]
            if rep_ptype == "FLEXIBLE":
                allowed_attrs = ("bc_mm", "dbm_mm", "wmm_mm", "gsb_mm")
            elif rep_ptype == "RIGID":
                allowed_attrs = ("pqc_mm", "dlc_mm", "gsb_mm")
            else:
                allowed_attrs = tuple(_LAYER_LABELS.keys())

            for tcs_pav in tcs_designs:
                tcs_up = tcs_pav.pavement_type.upper()
                if rep_ptype == "FLEXIBLE" and tcs_up == "RIGID":
                    continue
                if rep_ptype == "RIGID" and tcs_up == "FLEXIBLE":
                    continue

                crust_sig = (
                    rep_ptype,
                    tcs_pav.source_role,
                    tcs_pav.bc_mm,
                    tcs_pav.dbm_mm,
                    tcs_pav.wmm_mm,
                    tcs_pav.gsb_mm,
                    tcs_pav.pqc_mm,
                    tcs_pav.dlc_mm,
                )
                if crust_sig in seen_tcs_crusts:
                    continue
                seen_tcs_crusts.add(crust_sig)
                tcs_label = format_doc_role(tcs_pav.source_role)
                for layer_attr in allowed_attrs:
                    label = _LAYER_LABELS[layer_attr]
                    rep_mm = getattr(rep, layer_attr)
                    tcs_mm = getattr(tcs_pav, layer_attr)
                    if rep_mm is None or tcs_mm is None:
                        continue
                    diff = abs(tcs_mm - rep_mm)
                    if diff > tol_mm:
                        findings.append(
                            AuditFindingCandidate(
                                rule_id="PAV-004",
                                suite="PAVEMENT",
                                severity="CRITICAL" if diff > 15.0 else "MAJOR",
                                title=f"Pavement Design vs TCS Thickness Mismatch ({label})",
                                chainage_m=tcs_pav.start_ch_m,
                                extracted_value_summary=(
                                    f"Pavement Report {label}={rep_mm:.0f} mm vs "
                                    f"{tcs_label}={tcs_mm:.0f} mm"
                                ),
                                expected_rule_summary=(
                                    "TCS and Pavement thickness must match within "
                                    f"+/-{tol_mm:.0f} mm"
                                ),
                                irc_clause_ref=f"{pav_clause} / TCS Schedule",
                                default_observation_text=(
                                    f"{label} thickness differs by {diff:.0f} mm between Pavement "
                                    f"Design Report ({rep_mm:.0f} mm) and {tcs_label} "
                                    f"({tcs_mm:.0f} mm)."
                                ),
                                default_suggested_action=(
                                    f"Synchronize {label} thickness across Pavement Report and TCS."
                                ),
                                provenance_ids=(rep.provenance_id, tcs_pav.provenance_id),
                            )
                        )

    # 5. Designed pavement layers present in Cost Estimate BOQ
    leaf_boq = [item for item in bundle.boq_items if item.is_subtotal == 0]
    if primary_pav is not None and leaf_boq:
        all_boq_text = "\n".join(item.description for item in leaf_boq)
        sample_boq_prov = leaf_boq[0].provenance_id
        for layer_attr, patterns in _BOQ_LAYER_KEYWORDS.items():
            designed_mm = getattr(primary_pav, layer_attr)
            if designed_mm is None or designed_mm <= 0:
                continue
            has_match = any(pat.search(all_boq_text) for pat in patterns)
            if not has_match:
                findings.append(
                    AuditFindingCandidate(
                        rule_id="PAV-005",
                        suite="PAVEMENT",
                        severity="CRITICAL",
                        title=(
                            f"Pavement Layer Missing from BOQ ({_LAYER_LABELS[layer_attr]})"
                        ),
                        chainage_m=primary_pav.start_ch_m,
                        extracted_value_summary=(
                            f"Designed {_LAYER_LABELS[layer_attr]}={designed_mm:.0f} mm "
                            "has 0 matching items in BOQ"
                        ),
                        expected_rule_summary=(
                            f"Every designed layer ({_LAYER_LABELS[layer_attr]}) "
                            "must have a matching BOQ item"
                        ),
                        irc_clause_ref=f"{pav_clause} / MoRTH Specifications",
                        default_observation_text=(
                            f"Pavement design specifies {_LAYER_LABELS[layer_attr]} "
                            f"({designed_mm:.0f} mm), but no matching item exists in BOQ."
                        ),
                        default_suggested_action=(
                            f"Add the missing {_LAYER_LABELS[layer_attr]} item to Cost Estimate."
                        ),
                        provenance_ids=(primary_pav.provenance_id, sample_boq_prov),
                        expected_span_tokens=(f"{designed_mm:g}",),
                    )
                )

    # 6. Schedule B Contractual Pavement Mandate vs DPR / Pavement Design / TCS (PAV-002)
    sb_designs = [d for d in mcw_designs if d.source_role == "SCHEDULE_B"]
    if sb_designs:
        sb_msa_rows = [d for d in sb_designs if d.design_msa is not None]
        if sb_msa_rows:
            sb_msa_ref = max(sb_msa_rows, key=lambda d: float(d.design_msa or 0.0))
            assert sb_msa_ref.design_msa is not None
            if (
                primary_pav is not None
                and primary_pav.source_role != "SCHEDULE_B"
                and primary_pav.design_msa is not None
                and primary_pav.design_msa < (sb_msa_ref.design_msa - 0.5)
            ):
                prim_role_label = format_doc_role(primary_pav.source_role)
                findings.append(
                    AuditFindingCandidate(
                        rule_id="PAV-002",
                        suite="PAVEMENT",
                        severity="CRITICAL",
                        title="Pavement Design MSA Below Contractual Schedule B Mandate",
                        chainage_m=None,
                        extracted_value_summary=(
                            f"{prim_role_label}={primary_pav.design_msa:.1f} MSA vs "
                            f"Schedule B minimum={sb_msa_ref.design_msa:.1f} MSA"
                        ),
                        expected_rule_summary=(
                            f"Design traffic >= {sb_msa_ref.design_msa:.0f} MSA "
                            "per Schedule B Clause 5.2.2"
                        ),
                        irc_clause_ref=f"{irc_label} / Schedule B Clause 5.2.2",
                        default_observation_text=(
                            f"{prim_role_label} specifies design traffic of "
                            f"{primary_pav.design_msa:.1f} MSA, below the Schedule B Clause 5.2.2 "
                            f"minimum mandate of {sb_msa_ref.design_msa:.0f} MSA."
                        ),
                        default_suggested_action=(
                            f"Re-evaluate pavement crust for >= {sb_msa_ref.design_msa:.0f} MSA "
                            "to comply with Schedule B Clause 5.2.2."
                        ),
                        provenance_ids=(sb_msa_ref.provenance_id, primary_pav.provenance_id),
                        expected_span_tokens=(f"{sb_msa_ref.design_msa:g}",),
                    )
                )

        # Compare Schedule B MCW minimum crust against MCW Pavement Design / DPR / TCS
        # strictly separated into Flexible MCW vs Rigid MCW (PQC/DLC/GSB>=300).
        seen_sb_breach: set[tuple[str, str, str]] = set()
        for sb_row in sb_designs:
            sb_up = sb_row.pavement_type.upper()
            sb_is_rigid = "RIGID" in sb_up and "FLEXIBLE" not in sb_up
            sb_is_flex = "FLEXIBLE" in sb_up and "RIGID" not in sb_up
            sb_kind = "RIGID" if sb_is_rigid else "FLEXIBLE"
            check_attrs = (
                ("pqc_mm", "dlc_mm", "gsb_mm")
                if sb_is_rigid
                else ("bc_mm", "dbm_mm", "wmm_mm", "gsb_mm")
            )
            for other in mcw_designs:
                if other.source_role == "SCHEDULE_B":
                    continue
                other_up = other.pavement_type.upper()
                other_is_flex = "FLEXIBLE" in other_up or (
                    (other.bc_mm is not None or other.dbm_mm is not None)
                    and "RIGID" not in other_up
                )
                other_is_rigid = "RIGID" in other_up or (
                    (other.pqc_mm is not None or other.dlc_mm is not None)
                    and "FLEXIBLE" not in other_up
                )
                if sb_is_flex and not other_is_flex:
                    continue
                if sb_is_rigid and not other_is_rigid:
                    continue
                other_role_label = format_doc_role(other.source_role)
                for layer_attr in check_attrs:
                    sb_req = getattr(sb_row, layer_attr)
                    act_val = getattr(other, layer_attr)
                    if sb_req is None or act_val is None:
                        continue
                    if act_val < (sb_req - 0.5):
                        breach_key = (other.source_role, sb_kind, layer_attr)
                        if breach_key in seen_sb_breach:
                            continue
                        seen_sb_breach.add(breach_key)
                        deficit = sb_req - act_val
                        elem_tag = "Rigid MCW" if sb_is_rigid else "Flexible MCW"
                        findings.append(
                            AuditFindingCandidate(
                                rule_id="PAV-002",
                                suite="PAVEMENT",
                                severity="CRITICAL" if deficit >= 10.0 else "MAJOR",
                                title=(
                                    f"Contractual Crust Deficit ({_LAYER_LABELS[layer_attr]}, "
                                    f"{elem_tag} in {other_role_label})"
                                ),
                                chainage_m=other.start_ch_m,
                                extracted_value_summary=(
                                    f"{other_role_label} ({elem_tag}) {layer_attr}="
                                    f"{act_val:.0f} mm vs Schedule B min={sb_req:.0f} mm"
                                ),
                                expected_rule_summary=(
                                    f"Schedule B Clause 5.3 minimum {elem_tag} "
                                    f"{_LAYER_LABELS[layer_attr]} >= {sb_req:.0f} mm"
                                ),
                                irc_clause_ref=f"{irc_label} / Schedule B Clause 5.3",
                                default_observation_text=(
                                    f"{other_role_label} ({elem_tag}) provides "
                                    f"{_LAYER_LABELS[layer_attr]} thickness of {act_val:.0f} mm, "
                                    f"falling below Schedule B Clause 5.3 contractual minimum of "
                                    f"{sb_req:.0f} mm."
                                ),
                                default_suggested_action=(
                                    f"Upgrade {_LAYER_LABELS[layer_attr]} to >= {sb_req:.0f} mm "
                                    "across design and drawings per Schedule B Clause 5.3."
                                ),
                                provenance_ids=tuple(
                                    dict.fromkeys((sb_row.provenance_id, other.provenance_id))
                                ),
                                expected_span_tokens=(f"{sb_req:g}",),
                            )
                        )

    return findings
