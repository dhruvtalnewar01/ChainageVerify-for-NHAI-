"""Suite A: Deterministic chainage interval algebra, cross-document length, and TCS width checks."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from backend.ingest.chainage import ChainageControlPoint, PiecewiseChainageMapper, format_chainage
from backend.llm.extractors import normalize_tcs_code
from backend.rules.models import (
    AuditFindingCandidate,
    SeverityLiteral,
    TcsSegmentRecord,
    VerificationBundle,
    format_doc_role,
    format_irc_short,
    load_irc_catalog,
)

GAP_TOLERANCE_M: float = 1.0
OVERLAP_TOLERANCE_M: float = 1.0
LENGTH_DIVERGENCE_ABS_M: float = 250.0
LENGTH_DIVERGENCE_PCT: float = 0.005
_SLIP_OR_SERVICE_TCS_RE = re.compile(r"\b(?:service|slip|connecting)\s*roads?\b", re.I)
_SLIP_OR_SERVICE_CODES = frozenset({"TCS-7B", "TCS-8B", "TCS-9B", "TCS-11B", "TCS-13B"})


def _is_slip_or_service_width_row(seg: TcsSegmentRecord) -> bool:
    """Return True when width represents a slip/service road rather than Main Carriageway."""
    if _SLIP_OR_SERVICE_TCS_RE.search(seg.tcs_type):
        return True
    if seg.carriageway_width_m is not None and abs(seg.carriageway_width_m - 5.5) < 0.15:
        if normalize_tcs_code(seg.tcs_type) in _SLIP_OR_SERVICE_CODES:
            return True
    return False


def _merge_interval_length(segments: list[TcsSegmentRecord]) -> float:
    valid = sorted(
        (
            (min(s.start_ch_m, s.end_ch_m), max(s.start_ch_m, s.end_ch_m))
            for s in segments
            if s.end_ch_m > s.start_ch_m
        ),
        key=lambda pair: (pair[0], pair[1]),
    )
    if not valid:
        return 0.0
    merged: list[tuple[float, float]] = [valid[0]]
    for start_m, end_m in valid[1:]:
        prev_s, prev_e = merged[-1]
        if start_m <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end_m))
        else:
            merged.append((start_m, end_m))
    return sum(e - s for s, e in merged)


def _format_len_km(meters: float) -> str:
    return f"{meters / 1000.0:.3f} km ({meters:.1f} m)"


def run_chainage_suite(bundle: VerificationBundle) -> list[AuditFindingCandidate]:
    """Execute Suite A deterministic chainage interval & cross-document length checks."""
    findings: list[AuditFindingCandidate] = []
    irc_label = format_irc_short(bundle.irc_standard)
    catalog: dict[str, Any] = load_irc_catalog(bundle.irc_standard)
    cw_cfg = catalog["carriageway"]
    min_cw_m = float(cw_cfg["min_width_m"])
    min_ps_m = float(cw_cfg["min_paved_shoulder_m"])
    clause_xs = str(cw_cfg["clause_cross_section"])

    # 1. Segment interval validity, gaps, overlaps, and cross-section width checks
    grouped: dict[tuple[str, str], list[TcsSegmentRecord]] = defaultdict(list)
    for seg in bundle.tcs_segments:
        grouped[(seg.source_role, seg.chainage_system)].append(seg)

        if seg.end_ch_m <= seg.start_ch_m or seg.length_m <= 0.0:
            findings.append(
                AuditFindingCandidate(
                    rule_id="CHN-001",
                    suite="CHAINAGE",
                    severity="CRITICAL",
                    title=f"Invalid TCS Chainage Interval ({seg.tcs_type})",
                    chainage_m=seg.start_ch_m,
                    extracted_value_summary=(
                        f"{format_chainage(seg.start_ch_m)} to {format_chainage(seg.end_ch_m)} "
                        f"(length={seg.length_m:.2f} m)"
                    ),
                    expected_rule_summary="end_ch_m > start_ch_m with positive segment length",
                    irc_clause_ref=f"{irc_label} Clause 2.1",
                    default_observation_text=(
                        f"TCS segment '{seg.tcs_type}' in {format_doc_role(seg.source_role)} "
                        f"specifies an invalid interval from {format_chainage(seg.start_ch_m)} to "
                        f"{format_chainage(seg.end_ch_m)} (length {seg.length_m:.2f} m)."
                    ),
                    default_suggested_action=(
                        "Correct start/end chainages or verify reversal of alignment direction."
                    ),
                    provenance_ids=(seg.provenance_id,),
                    expected_span_tokens=(seg.tcs_type,),
                )
            )
        elif abs((seg.end_ch_m - seg.start_ch_m) - seg.length_m) > 2.0:
            computed_len = seg.end_ch_m - seg.start_ch_m
            findings.append(
                AuditFindingCandidate(
                    rule_id="CHN-001",
                    suite="CHAINAGE",
                    severity="MAJOR",
                    title=f"TCS Segment Length Arithmetic Mismatch ({seg.tcs_type})",
                    chainage_m=seg.start_ch_m,
                    extracted_value_summary=(
                        f"Stated length={seg.length_m:.2f} m vs interval={computed_len:.2f} m"
                    ),
                    expected_rule_summary=(
                        "Segment length must equal (end_ch_m - start_ch_m) within 2.0 m"
                    ),
                    irc_clause_ref=f"{irc_label} Clause 2.1",
                    default_observation_text=(
                        f"TCS segment '{seg.tcs_type}' ({format_chainage(seg.start_ch_m)} to "
                        f"{format_chainage(seg.end_ch_m)}) states length {seg.length_m:.2f} m "
                        f"against interval span {computed_len:.2f} m."
                    ),
                    default_suggested_action=(
                        "Reconcile stated segment length with start and end chainage limits."
                    ),
                    provenance_ids=(seg.provenance_id,),
                    expected_span_tokens=(seg.tcs_type,),
                )
            )

        if (
            seg.carriageway_width_m is not None
            and seg.carriageway_width_m < (min_cw_m - 0.05)
            and not _is_slip_or_service_width_row(seg)
        ):
            findings.append(
                AuditFindingCandidate(
                    rule_id="CHN-005",
                    suite="CHAINAGE",
                    severity="CRITICAL",
                    title=f"Carriageway Width Below IRC Minimum ({seg.tcs_type})",
                    chainage_m=seg.start_ch_m,
                    extracted_value_summary=f"Carriageway width={seg.carriageway_width_m:.2f} m",
                    expected_rule_summary=(
                        f"Minimum carriageway width >= {min_cw_m:.2f} m ({irc_label})"
                    ),
                    irc_clause_ref=clause_xs,
                    default_observation_text=(
                        f"At {format_chainage(seg.start_ch_m)}-{format_chainage(seg.end_ch_m)}, "
                        f"{seg.tcs_type} has carriageway width {seg.carriageway_width_m:.2f} m,"
                        f" below the IRC minimum of {min_cw_m:.2f} m."
                    ),
                    default_suggested_action=(
                        f"Revise TCS cross-section to provide >= {min_cw_m:.2f} m carriageway "
                        "width or document IRC relaxation."
                    ),
                    provenance_ids=(seg.provenance_id,),
                    expected_span_tokens=(f"{seg.carriageway_width_m:g}",),
                )
            )

        if seg.paved_shoulder_m is not None and seg.paved_shoulder_m < (min_ps_m - 0.05):
            findings.append(
                AuditFindingCandidate(
                    rule_id="CHN-005",
                    suite="CHAINAGE",
                    severity="MAJOR",
                    title=f"Paved Shoulder Width Below IRC Minimum ({seg.tcs_type})",
                    chainage_m=seg.start_ch_m,
                    extracted_value_summary=f"Paved shoulder={seg.paved_shoulder_m:.2f} m",
                    expected_rule_summary=(
                        f"Minimum paved shoulder >= {min_ps_m:.2f} m ({irc_label})"
                    ),
                    irc_clause_ref=clause_xs,
                    default_observation_text=(
                        f"At {format_chainage(seg.start_ch_m)}-{format_chainage(seg.end_ch_m)}, "
                        f"{seg.tcs_type} specifies paved shoulder width "
                        f"{seg.paved_shoulder_m:.2f} m (< {min_ps_m:.2f} m minimum)."
                    ),
                    default_suggested_action=(
                        f"Widen paved shoulder to at least {min_ps_m:.2f} m per {clause_xs}."
                    ),
                    provenance_ids=(seg.provenance_id,),
                    expected_span_tokens=(f"{seg.paved_shoulder_m:g}",),
                )
            )

    for (source_role, axis), segs in grouped.items():
        sorted_raw = sorted(
            [s for s in segs if s.end_ch_m > s.start_ch_m],
            key=lambda s: (s.start_ch_m, s.end_ch_m),
        )
        valid_segs = []
        seen_seg_intervals: set[tuple[float, float, str]] = set()
        for seg_item in sorted_raw:
            seg_sig = (
                round(seg_item.start_ch_m, 1),
                round(seg_item.end_ch_m, 1),
                normalize_tcs_code(seg_item.tcs_type),
            )
            if seg_sig in seen_seg_intervals:
                continue
            seen_seg_intervals.add(seg_sig)
            valid_segs.append(seg_item)
        if len(valid_segs) < 2:
            continue
        prev = valid_segs[0]
        max_end = prev.end_ch_m
        max_end_seg = prev
        for cur in valid_segs[1:]:
            if cur.start_ch_m - max_end > GAP_TOLERANCE_M:
                gap_m = cur.start_ch_m - max_end
                sev: SeverityLiteral = "CRITICAL" if gap_m > 100.0 else "MAJOR"
                findings.append(
                    AuditFindingCandidate(
                        rule_id="CHN-002",
                        suite="CHAINAGE",
                        severity=sev,
                        title=f"TCS Chainage Coverage Gap ({gap_m:.1f} m)",
                        chainage_m=max_end,
                        extracted_value_summary=(
                            f"Gap from {format_chainage(max_end)} to "
                            f"{format_chainage(cur.start_ch_m)} "
                            f"({gap_m:.1f} m) in {format_doc_role(source_role)} [{axis}]"
                        ),
                        expected_rule_summary="Continuous chainage coverage with gap <= 1.0 m",
                        irc_clause_ref=f"{irc_label} Clause 2.1 / Schedule B",
                        default_observation_text=(
                            f"Unassigned chainage gap of {gap_m:.1f} m detected between "
                            f"{max_end_seg.tcs_type} (ending {format_chainage(max_end)}) and "
                            f"{cur.tcs_type} (starting {format_chainage(cur.start_ch_m)}) "
                            f"in {format_doc_role(source_role)}."
                        ),
                        default_suggested_action=(
                            "Assign an explicit TCS cross-section type to close the gap."
                        ),
                        provenance_ids=(max_end_seg.provenance_id, cur.provenance_id),
                    )
                )
            elif max_end - cur.start_ch_m > OVERLAP_TOLERANCE_M:
                overlap_m = max_end - cur.start_ch_m
                sev_ov: SeverityLiteral = "CRITICAL" if overlap_m > 100.0 else "MAJOR"
                findings.append(
                    AuditFindingCandidate(
                        rule_id="CHN-003",
                        suite="CHAINAGE",
                        severity=sev_ov,
                        title=f"Overlapping TCS Chainage Intervals ({overlap_m:.1f} m)",
                        chainage_m=cur.start_ch_m,
                        extracted_value_summary=(
                            f"Overlap between {max_end_seg.tcs_type} "
                            f"(to {format_chainage(max_end)}) and {cur.tcs_type} "
                            f"(from {format_chainage(cur.start_ch_m)}): {overlap_m:.1f} m"
                        ),
                        expected_rule_summary="Mutually exclusive TCS intervals (overlap <= 1.0 m)",
                        irc_clause_ref=f"{irc_label} Clause 2.1 / Schedule B",
                        default_observation_text=(
                            f"Chainage overlap of {overlap_m:.1f} m detected between "
                            f"{max_end_seg.tcs_type} and {cur.tcs_type} at "
                            f"{format_chainage(cur.start_ch_m)} in {format_doc_role(source_role)}."
                        ),
                        default_suggested_action=(
                            "Resolve conflicting TCS boundaries so each meter maps to one TCS."
                        ),
                        provenance_ids=(max_end_seg.provenance_id, cur.provenance_id),
                    )
                )
            if cur.end_ch_m > max_end:
                max_end = cur.end_ch_m
                max_end_seg = cur

    # 2. Cross-document total length reconciliation
    length_sources: list[tuple[str, float, tuple[str, ...]]] = []

    if bundle.alignment_geodesic_length_m is not None and bundle.alignment_geodesic_length_m > 0:
        kmz_prov = (
            (bundle.alignment_provenance_id,)
            if bundle.alignment_provenance_id
            else ((bundle.fallback_provenance_id,) if bundle.fallback_provenance_id else ())
        )
        if kmz_prov:
            length_sources.append(("Alignment KMZ", bundle.alignment_geodesic_length_m, kmz_prov))

    tcs_by_role: dict[str, list[TcsSegmentRecord]] = defaultdict(list)
    for seg in bundle.tcs_segments:
        tcs_by_role[seg.source_role].append(seg)

    mapper = PiecewiseChainageMapper(
        [ChainageControlPoint(m.existing_ch_m, m.design_ch_m) for m in bundle.chainage_mapping]
    )

    for role_name in ("TCS_SCHEDULE", "TCS_DRAWING", "SCHEDULE_B"):
        role_segs = tcs_by_role.get(role_name)
        if not role_segs:
            continue
        merged_len = _merge_interval_length(role_segs)
        if merged_len <= 0:
            continue
        # Project merged intervals to design length when tie points exist
        if not mapper.is_empty and all(s.chainage_system == "existing" for s in role_segs):
            valid_ex = sorted(
                (
                    (min(s.start_ch_m, s.end_ch_m), max(s.start_ch_m, s.end_ch_m))
                    for s in role_segs
                    if s.end_ch_m > s.start_ch_m
                ),
                key=lambda pair: (pair[0], pair[1]),
            )
            merged_ex: list[tuple[float, float]] = []
            for st_m, en_m in valid_ex:
                if merged_ex and st_m <= merged_ex[-1][1]:
                    merged_ex[-1] = (merged_ex[-1][0], max(merged_ex[-1][1], en_m))
                else:
                    merged_ex.append((st_m, en_m))
            merged_len = sum(
                abs(mapper.to_design(en_m) - mapper.to_design(st_m)) for st_m, en_m in merged_ex
            )
        prov_ids = tuple(dict.fromkeys(s.provenance_id for s in role_segs[:5]))
        label = format_doc_role(role_name)
        length_sources.append((label, merged_len, prov_ids))

    seen_roles = {lbl for lbl, _, _ in length_sources}
    for kpi in bundle.summary_kpis:
        if kpi.total_length_m is None or kpi.total_length_m <= 0:
            continue
        label = format_doc_role(kpi.source_role)
        if label in seen_roles and kpi.source_role == "TCS_SCHEDULE":
            continue
        len_prov = kpi.kpi_provenance_ids.get("total_length_m", kpi.provenance_id)
        length_sources.append((label, kpi.total_length_m, (len_prov,)))

    # 3. Cross-file TCS Reconciliation: TCS_SCHEDULE vs SCHEDULE_B
    sched_tcs = sorted(
        (s for s in tcs_by_role.get("TCS_SCHEDULE", []) if s.end_ch_m > s.start_ch_m),
        key=lambda s: (s.start_ch_m, s.end_ch_m, normalize_tcs_code(s.tcs_type)),
    )
    sb_tcs = sorted(
        (s for s in tcs_by_role.get("SCHEDULE_B", []) if s.end_ch_m > s.start_ch_m),
        key=lambda s: (s.start_ch_m, s.end_ch_m, normalize_tcs_code(s.tcs_type)),
    )
    if sched_tcs and sb_tcs:
        matched_sb_idx: set[int] = set()
        for seg_a in sched_tcs:
            norm_a = normalize_tcs_code(seg_a.tcs_type)
            exact_idx = next(
                (
                    i
                    for i, seg_b in enumerate(sb_tcs)
                    if i not in matched_sb_idx
                    and abs(seg_b.start_ch_m - seg_a.start_ch_m) <= 2.0
                    and abs(seg_b.end_ch_m - seg_a.end_ch_m) <= 2.0
                ),
                None,
            )
            if exact_idx is not None:
                matched_sb_idx.add(exact_idx)
                seg_b = sb_tcs[exact_idx]
                norm_b = normalize_tcs_code(seg_b.tcs_type)
                if norm_a != norm_b:
                    findings.append(
                        AuditFindingCandidate(
                            rule_id="CHN-006",
                            suite="CHAINAGE",
                            severity="MAJOR",
                            title=(
                                f"Cross-File TCS Type Divergence at "
                                f"{format_chainage(seg_a.start_ch_m)}"
                            ),
                            chainage_m=seg_a.start_ch_m,
                            extracted_value_summary=(
                                f"TCS Schedule={norm_a} vs Schedule B={norm_b} for "
                                f"{format_chainage(seg_a.start_ch_m)}-{format_chainage(seg_a.end_ch_m)}"
                            ),
                            expected_rule_summary=(
                                "Identical normalized TCS type across TCS Schedule and Schedule B"
                            ),
                            irc_clause_ref=f"{irc_label} Schedule B Section 2.10 / TCS",
                            default_observation_text=(
                                f"For {format_chainage(seg_a.start_ch_m)} to "
                                f"{format_chainage(seg_a.end_ch_m)}, TCS Schedule specifies "
                                f"{norm_a} whereas Schedule B states {norm_b}."
                            ),
                            default_suggested_action=(
                                "Harmonize TCS designation between Schedule B Section 2.10 "
                                "and standalone TCS Schedule."
                            ),
                            provenance_ids=(seg_a.provenance_id, seg_b.provenance_id),
                        )
                    )
            else:
                overlapping_b = next(
                    (
                        (i, seg_b)
                        for i, seg_b in enumerate(sb_tcs)
                        if i not in matched_sb_idx
                        and max(seg_a.start_ch_m, seg_b.start_ch_m)
                        < min(seg_a.end_ch_m, seg_b.end_ch_m) - 2.0
                    ),
                    None,
                )
                if overlapping_b is not None:
                    matched_sb_idx.add(overlapping_b[0])
                    seg_b = overlapping_b[1]
                    norm_b = normalize_tcs_code(seg_b.tcs_type)
                    findings.append(
                        AuditFindingCandidate(
                            rule_id="CHN-006",
                            suite="CHAINAGE",
                            severity="MAJOR",
                            title=(
                                f"Cross-File TCS Boundary Drift near "
                                f"{format_chainage(seg_a.start_ch_m)}"
                            ),
                            chainage_m=seg_a.start_ch_m,
                            extracted_value_summary=(
                                f"TCS Schedule {norm_a} ({format_chainage(seg_a.start_ch_m)}-"
                                f"{format_chainage(seg_a.end_ch_m)}) vs Schedule B {norm_b} "
                                f"({format_chainage(seg_b.start_ch_m)}-{format_chainage(seg_b.end_ch_m)})"
                            ),
                            expected_rule_summary=(
                                "Matching chainage boundaries between TCS Schedule and Schedule B"
                            ),
                            irc_clause_ref=f"{irc_label} Schedule B Section 2.10 / TCS",
                            default_observation_text=(
                                f"TCS boundary/type mismatch between TCS Schedule ({norm_a}: "
                                f"{format_chainage(seg_a.start_ch_m)}-"
                                f"{format_chainage(seg_a.end_ch_m)}) and Schedule B ({norm_b}: "
                                f"{format_chainage(seg_b.start_ch_m)}-"
                                f"{format_chainage(seg_b.end_ch_m)})."
                            ),
                            default_suggested_action=(
                                "Align chainage limits between TCS Schedule and "
                                "Schedule B Section 2.10."
                            ),
                            provenance_ids=(seg_a.provenance_id, seg_b.provenance_id),
                        )
                    )

    if len(length_sources) >= 2:
        ref_label, ref_len, ref_provs = length_sources[0]
        for other_label, other_len, other_provs in length_sources[1:]:
            diff_m = abs(other_len - ref_len)
            threshold_m = max(
                LENGTH_DIVERGENCE_ABS_M, LENGTH_DIVERGENCE_PCT * max(ref_len, other_len)
            )
            if diff_m > threshold_m:
                pct = (diff_m / max(ref_len, 1.0)) * 100.0
                sev_len: SeverityLiteral = "CRITICAL" if (diff_m > 1000.0 or pct > 2.0) else "MAJOR"
                merged_provs = tuple(dict.fromkeys((*ref_provs, *other_provs)))
                findings.append(
                    AuditFindingCandidate(
                        rule_id="CHN-004",
                        suite="CHAINAGE",
                        severity=sev_len,
                        title=(
                            f"Cross-Document Total Length Divergence ({ref_label} vs {other_label})"
                        ),
                        chainage_m=None,
                        extracted_value_summary=(
                            f"{ref_label}={_format_len_km(ref_len)} vs "
                            f"{other_label}={_format_len_km(other_len)} "
                            f"(delta={diff_m:.1f} m / {pct:.2f}%)"
                        ),
                        expected_rule_summary=(
                            f"Project length across deliverables must agree within "
                            f"+/-{LENGTH_DIVERGENCE_ABS_M:.0f} m or "
                            f"{LENGTH_DIVERGENCE_PCT * 100:.1f}%"
                        ),
                        irc_clause_ref=f"{irc_label} Clause 1.2 / Schedule B",
                        default_observation_text=(
                            f"Total project length diverges by {diff_m:.1f} m ({pct:.2f}%) "
                            f"between {ref_label} ({_format_len_km(ref_len)}) and "
                            f"{other_label} ({_format_len_km(other_len)})."
                        ),
                        default_suggested_action=(
                            "Reconcile project length across alignment KMZ, TCS Schedule, "
                            "Schedule B, Draft DPR, and Appraisal Deck."
                        ),
                        provenance_ids=merged_provs,
                    )
                )

    return findings
