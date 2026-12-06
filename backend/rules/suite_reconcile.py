"""Suite C: Cross-schedule structure reconciliation and clearance checks."""

from __future__ import annotations

from collections import defaultdict

from backend.ingest.chainage import ChainageControlPoint, PiecewiseChainageMapper, format_chainage
from backend.rules.models import (
    AuditFindingCandidate,
    SeverityLiteral,
    StructureRecord,
    VerificationBundle,
    format_doc_role,
    format_irc_short,
    load_irc_catalog,
)

_COUNT_FAMILY_LABELS: dict[str, str] = {
    "CULVERT": "Culverts",
    "MINOR_BRIDGE": "Minor Bridges",
    "MAJOR_BRIDGE": "Major Bridges",
    "VUP": "VUPs",
    "LVUP": "LVUPs",
    "ROB": "ROBs",
    "JUNCTION": "Junctions",
    "BUS_BAY": "Bus Bays",
}

_KPI_ATTR_BY_FAMILY: dict[str, str] = {
    "CULVERT": "culvert_count",
    "MINOR_BRIDGE": "minor_bridge_count",
    "MAJOR_BRIDGE": "major_bridge_count",
    "VUP": "vup_count",
    "LVUP": "lvup_count",
    "ROB": "rob_count",
    "JUNCTION": "junction_count",
    "BUS_BAY": "bus_bay_count",
}


def canonical_structure_family(raw_type: str) -> str:
    """Normalize structure subtypes into reconciliation families."""
    up = raw_type.strip().upper()
    if "CULVERT" in up:
        return "CULVERT"
    if "MINOR_BRIDGE" in up or "MNB" in up:
        return "MINOR_BRIDGE"
    if "MAJOR_BRIDGE" in up or "MJB" in up:
        return "MAJOR_BRIDGE"
    if "LVUP" in up or "SVUP" in up:
        return "LVUP"
    if "VUP" in up:
        return "VUP"
    if "ROB" in up or "RUB" in up:
        return "ROB"
    if "JUNCTION" in up or "INTERSECTION" in up:
        return "JUNCTION"
    if "BUS_BAY" in up:
        return "BUS_BAY"
    return up


def _role_display(role: str) -> str:
    return format_doc_role(role)


_ACRONYM_FAMILY_LABELS = frozenset({"VUPs", "LVUPs", "SVUPs", "ROBs", "PUPs"})


def _format_family_label_prose(label: str) -> str:
    """Keep uppercase acronyms intact while lowercasing generic nouns for prose."""
    return label if label in _ACRONYM_FAMILY_LABELS else label.lower()


def run_reconcile_suite(bundle: VerificationBundle) -> list[AuditFindingCandidate]:
    """Execute Suite C cross-schedule structure count, chainage, and clearance checks."""
    findings: list[AuditFindingCandidate] = []
    irc_label = format_irc_short(bundle.irc_standard)
    catalog = load_irc_catalog(bundle.irc_standard)
    struct_cfg = catalog["structures"]
    vup_min_vc = float(struct_cfg["vup_min_clearance_m"])
    lvup_min_vc = float(struct_cfg["lvup_min_clearance_m"])
    vc_clause = str(struct_cfg["clearance_clause"])

    # 0. Internal Schedule D conflicting standard check (REC-004)
    for conflict in bundle.schedule_d_conflicts:
        findings.append(
            AuditFindingCandidate(
                rule_id="REC-004",
                suite="RECONCILIATION",
                severity="MAJOR",
                title="Conflicting IRC Design Standards Within Schedule D",
                chainage_m=None,
                extracted_value_summary=(
                    f"{conflict.conflicting_manual} vs {conflict.primary_manual} "
                    f"({conflict.source_role})"
                ),
                expected_rule_summary=(
                    "Schedule D must specify one consistent governing IRC manual throughout"
                ),
                irc_clause_ref="Schedule D Clause 2(a) / Annexure-I",
                default_observation_text=conflict.summary,
                default_suggested_action=(
                    "Issue a contract erratum deleting the 2-Lane IRC:SP:73 reference and "
                    "aligning Schedule D Clause 2(a) with 4-Lane IRC:SP:84-2019."
                ),
                provenance_ids=tuple(
                    dict.fromkeys(
                        (conflict.conflicting_provenance_id, conflict.primary_provenance_id)
                    )
                ),
            )
        )

    # 1. Vertical clearance checks on individual structures
    for st in bundle.structures:
        fam = canonical_structure_family(st.structure_type)
        if st.vertical_clearance_m is not None:
            min_vc: float | None = None
            if fam == "VUP":
                min_vc = vup_min_vc
            elif fam == "LVUP":
                min_vc = lvup_min_vc
            if min_vc is not None and st.vertical_clearance_m < (min_vc - 0.05):
                ch_str = (
                    format_chainage(st.chainage_m) if st.chainage_m is not None else "Unknown Ch"
                )
                findings.append(
                    AuditFindingCandidate(
                        rule_id="REC-003",
                        suite="RECONCILIATION",
                        severity="CRITICAL",
                        title=f"Insufficient Vertical Clearance at {fam} ({ch_str})",
                        chainage_m=st.chainage_m,
                        extracted_value_summary=(
                            f"{fam} vertical clearance={st.vertical_clearance_m:.2f} m "
                            f"({format_doc_role(st.source_role)})"
                        ),
                        expected_rule_summary=(
                            f"Minimum vertical clearance >= {min_vc:.2f} m for {fam}"
                        ),
                        irc_clause_ref=vc_clause,
                        default_observation_text=(
                            f"{fam} at {ch_str} in {format_doc_role(st.source_role)} provides "
                            f"vertical clearance of {st.vertical_clearance_m:.2f} m, below IRC "
                            f"minimum {min_vc:.2f} m."
                        ),
                        default_suggested_action=(
                            f"Increase vertical clearance to >= {min_vc:.2f} m per {vc_clause}."
                        ),
                        provenance_ids=(st.provenance_id,),
                        expected_span_tokens=(f"{st.vertical_clearance_m:g}",),
                    )
                )

    # 2. Aggregate count reconciliation across proposed deliverables
    #    (Schedule B, Schedule C, Draft DPR, Appraisal PPT)
    counts_by_family_role: dict[str, dict[str, tuple[int, tuple[str, ...]]]] = defaultdict(dict)

    structs_by_role: dict[str, list[StructureRecord]] = defaultdict(list)
    for st in bundle.structures:
        structs_by_role[st.source_role].append(st)

    # Pre-index summary KPIs per (source_role, fam) so summary-only docs (Draft DPR / Schedule C)
    # don't treat 1-2 narrative mentions as complete itemized structure counts.
    kpi_counts_by_role_fam: dict[str, dict[str, int]] = defaultdict(dict)
    for kpi in bundle.summary_kpis:
        if kpi.source_role == "SCHEDULE_A":
            continue
        for fam, attr_name in _KPI_ATTR_BY_FAMILY.items():
            val = getattr(kpi, attr_name)
            if val is not None:
                kpi_counts_by_role_fam[kpi.source_role][fam] = int(val)

    for role, rows in structs_by_role.items():
        if role == "SCHEDULE_A":
            # Schedule A inventories existing structures (reconciled separately below)
            continue
        fam_groups: dict[str, list[StructureRecord]] = defaultdict(list)
        for r in rows:
            # Skip summary-only rows without chainages when counting itemized structures
            if r.chainage_m is None and (
                "AGGREGATE" in r.structure_type.upper()
                or "SUMMARY" in r.structure_type.upper()
                or "LOCATIONS_NOT_STATED" in r.structure_type.upper()
            ):
                continue
            fam = canonical_structure_family(r.structure_type)
            if fam in _COUNT_FAMILY_LABELS:
                fam_groups[fam].append(r)
        for fam, group in fam_groups.items():
            itemized_with_ch = sum(1 for item in group if item.chainage_m is not None)
            has_kpi_for_role = fam in kpi_counts_by_role_fam.get(role, {})
            if role in {"DRAFT_DPR", "SCHEDULE_C"} and has_kpi_for_role and itemized_with_ch < 3:
                continue
            provs = tuple(dict.fromkeys(item.provenance_id for item in group[:5]))
            counts_by_family_role[fam][role] = (len(group), provs)

    # For primary inventories (SCHEDULE_B and itemized DRAFT_DPR without KPI override),
    # treat an omitted core structure family as 0.
    primary_inventory_roles = [
        r
        for r in ("SCHEDULE_B", "DRAFT_DPR")
        if structs_by_role.get(r)
        and (r == "SCHEDULE_B" or not kpi_counts_by_role_fam.get(r))
    ]
    core_highway_families = ("CULVERT", "MINOR_BRIDGE", "MAJOR_BRIDGE", "VUP", "LVUP", "ROB")
    if len(primary_inventory_roles) >= 2:
        for fam in core_highway_families:
            if fam not in counts_by_family_role:
                continue
            for role in primary_inventory_roles:
                if role not in counts_by_family_role[fam]:
                    fallback_prov = structs_by_role[role][0].provenance_id
                    counts_by_family_role[fam][role] = (0, (fallback_prov,))

    # Merge / deduplicate summary KPIs per source_role so repeated rows don't emit duplicates
    seen_kpi_roles: dict[str, list[tuple[str, int, str]]] = defaultdict(list)
    for kpi in bundle.summary_kpis:
        if kpi.source_role == "SCHEDULE_A":
            continue
        for fam, attr_name in _KPI_ATTR_BY_FAMILY.items():
            val = getattr(kpi, attr_name)
            if val is None:
                continue
            metric_prov = kpi.kpi_provenance_ids.get(attr_name, kpi.provenance_id)
            seen_kpi_roles[kpi.source_role].append((fam, int(val), metric_prov))

    for source_role, entries in seen_kpi_roles.items():
        latest_by_fam: dict[str, tuple[int, str]] = {}
        for fam, int_val, metric_prov in entries:
            latest_by_fam[fam] = (int_val, metric_prov)
        for fam, (int_val, metric_prov) in latest_by_fam.items():
            existing_entry = counts_by_family_role[fam].get(source_role)
            if existing_entry is None:
                counts_by_family_role[fam][source_role] = (int_val, (metric_prov,))
            elif existing_entry[0] != int_val:
                # Ignore Draft DPR internal discrepancy unless Draft DPR actually itemized >= 3 rows
                # Stated summary inside the same document disagrees with its own itemized table!
                merged_provs = tuple(dict.fromkeys((*existing_entry[1], metric_prov)))
                label = _COUNT_FAMILY_LABELS[fam]
                prose_label = _format_family_label_prose(label)
                findings.append(
                    AuditFindingCandidate(
                        rule_id="REC-001",
                        suite="RECONCILIATION",
                        severity="MAJOR",
                        title=(
                            f"Internal {label} Discrepancy in {_role_display(source_role)}"
                        ),
                        chainage_m=None,
                        extracted_value_summary=(
                            f"Itemized rows={existing_entry[0]} vs Stated summary={int_val} "
                            f"in {_role_display(source_role)}"
                        ),
                        expected_rule_summary=(
                            f"Itemized schedule and summary count must match for {prose_label}"
                        ),
                        irc_clause_ref=f"{irc_label} Schedule B / DPR Consistency",
                        default_observation_text=(
                            f"{_role_display(source_role)} itemizes {existing_entry[0]} "
                            f"{prose_label} but its summary table states {int_val}."
                        ),
                        default_suggested_action=(
                            "Reconcile itemized structure inventory with the summary count table."
                        ),
                        provenance_ids=merged_provs,
                    )
                )

    for fam, role_map in counts_by_family_role.items():
        if len(role_map) < 2:
            continue
        counts = [entry[0] for entry in role_map.values()]
        if min(counts) == max(counts):
            continue

        all_provs = tuple(dict.fromkeys(pid for _, provs in role_map.values() for pid in provs))
        summary_parts = [f"{_role_display(r)}={cnt}" for r, (cnt, _) in sorted(role_map.items())]
        diff = max(counts) - min(counts)
        is_major_struct = fam in {"MINOR_BRIDGE", "MAJOR_BRIDGE", "VUP", "LVUP", "ROB"}
        sev: SeverityLiteral = "CRITICAL" if (diff >= 3 or is_major_struct) else "MAJOR"
        label = _COUNT_FAMILY_LABELS[fam]
        prose_label = _format_family_label_prose(label)

        findings.append(
            AuditFindingCandidate(
                rule_id="REC-001",
                suite="RECONCILIATION",
                severity=sev,
                title=f"Cross-Document {label} Count Mismatch ({diff} nos difference)",
                chainage_m=None,
                extracted_value_summary=", ".join(summary_parts),
                expected_rule_summary=(
                    f"Identical {prose_label} count across Schedule B/C, Draft DPR, and PPT"
                ),
                irc_clause_ref=f"{irc_label} Schedule B & Appraisal Consistency",
                default_observation_text=(
                    f"Cross-document reconciliation detected a mismatch of {diff} "
                    f"{prose_label} across deliverables ({'; '.join(summary_parts)})."
                ),
                default_suggested_action=(
                    f"Reconcile {prose_label} inventory across Schedule B/C, Draft DPR, "
                    "and Appraisal PPT before tender issue."
                ),
                provenance_ids=all_provs,
            )
        )

    # 3. Chainage-level bridge reconciliation between Schedule A and Schedule B
    #    using PiecewiseChainageMapper when tie points are available.
    sched_a_bridges = [
        st
        for st in structs_by_role.get("SCHEDULE_A", [])
        if canonical_structure_family(st.structure_type) in {"MINOR_BRIDGE", "MAJOR_BRIDGE", "ROB"}
        and st.chainage_m is not None
    ]
    sched_b_bridges = [
        st
        for st in structs_by_role.get("SCHEDULE_B", [])
        if canonical_structure_family(st.structure_type) in {"MINOR_BRIDGE", "MAJOR_BRIDGE", "ROB"}
        and st.chainage_m is not None
    ]

    if sched_a_bridges and sched_b_bridges:
        mapper = PiecewiseChainageMapper(
            [ChainageControlPoint(m.existing_ch_m, m.design_ch_m) for m in bundle.chainage_mapping]
        )
        for ex_br in sched_a_bridges:
            assert ex_br.chainage_m is not None
            ex_fam = canonical_structure_family(ex_br.structure_type)
            target_des_ch = ex_br.chainage_m
            if (ex_br.chainage_system == "existing" or not mapper.is_empty) and not mapper.is_empty:
                target_des_ch = mapper.to_design(ex_br.chainage_m)

            matched = any(
                canonical_structure_family(b.structure_type) == ex_fam
                and b.chainage_m is not None
                and abs(b.chainage_m - target_des_ch) <= 250.0
                for b in sched_b_bridges
            )
            if not matched:
                ref_provs = tuple(
                    dict.fromkeys(
                        (ex_br.provenance_id, *(b.provenance_id for b in sched_b_bridges[:2]))
                    )
                )
                findings.append(
                    AuditFindingCandidate(
                        rule_id="REC-002",
                        suite="RECONCILIATION",
                        severity="MAJOR",
                        title=(
                            f"Schedule A {ex_fam} Unaccounted in Schedule B "
                            f"({format_chainage(target_des_ch)})"
                        ),
                        chainage_m=target_des_ch,
                        extracted_value_summary=(
                            f"Schedule A {ex_fam} at {format_chainage(ex_br.chainage_m)} "
                            f"(design {format_chainage(target_des_ch)}) missing in Schedule B"
                        ),
                        expected_rule_summary=(
                            "Every existing bridge in Schedule A must have a corresponding "
                            "proposal in Schedule B within +/-250 m"
                        ),
                        irc_clause_ref=(
                            f"{irc_label} Schedule A / Schedule B Reconciliation"
                        ),
                        default_observation_text=(
                            f"Existing {ex_fam} at {format_chainage(ex_br.chainage_m)} "
                            f"(mapped design {format_chainage(target_des_ch)}) has no matching "
                            "treatment entry in Schedule B."
                        ),
                        default_suggested_action=(
                            "Add widening, reconstruction, or retention scope in Schedule B "
                            "or document bypass omission."
                        ),
                        provenance_ids=ref_provs,
                    )
                )

    return findings
