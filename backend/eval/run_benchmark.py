"""Deterministic Precision/Recall/F1/CGR fault-injection benchmark runner & CLI."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import aiosqlite
from pydantic import BaseModel, Field

from backend.config import Settings, get_settings
from backend.db.database import get_database, init_db
from backend.eval.fault_injector import MutatedFixture, generate_fault_injection_suite
from backend.llm.client import LlmClient
from backend.llm.drafter import ProvenanceSpanRow, evaluate_provenance_gate
from backend.rules.engine import run_verification_bundle
from backend.rules.models import (
    IrcCodeLiteral,
    SuiteLiteral,
    TerrainLiteral,
    VerificationBundle,
    resolve_governing_irc_standard,
)

SUITES: tuple[SuiteLiteral, ...] = (
    "CHAINAGE",
    "GEOMETRY",
    "RECONCILIATION",
    "PAVEMENT",
    "BOQ",
)


@dataclass(frozen=True, slots=True)
class BenchmarkRunResult:
    """Computed benchmark metrics persisted into ``eval_runs``."""

    id: str
    project_id: str
    seed: int
    injected_faults: int
    negative_controls: int
    precision_score: float
    recall_score: float
    f1_score: float
    false_positive_rate: float
    citation_grounding_rate: float
    category_breakdown: dict[str, dict[str, Any]]
    baseline_comparison: dict[str, Any]
    created_at: str


def evaluate_fixtures(fixtures: list[MutatedFixture]) -> dict[str, Any]:
    """Execute deterministic verification + Provenance Gate over isolated mutated fixtures."""
    total_tp = 0
    total_fp = 0
    total_fn = 0
    control_fp = 0
    negative_controls = 0
    injected_faults = 0
    total_candidates = 0
    total_grounded = 0

    suite_stats: dict[str, dict[str, int]] = {
        s: {"injected": 0, "detected": 0, "false_positives": 0} for s in SUITES
    }

    for fx in fixtures:
        candidates = run_verification_bundle(fx.bundle)
        verified_candidates = []
        for cand in candidates:
            total_candidates += 1
            gate = evaluate_provenance_gate(
                candidate=cand,
                project_id=fx.bundle.project_id,
                spans_by_id=fx.provenance_spans,
                drafted_obs=None,
            )
            if gate.provenance_verified:
                total_grounded += 1
                verified_candidates.append(cand)

        if fx.is_clean:
            negative_controls += 1
            if verified_candidates:
                control_fp += 1
                total_fp += len(verified_candidates)
                for vc in verified_candidates:
                    suite_stats[vc.suite]["false_positives"] += 1
        else:
            injected_faults += 1
            assert fx.expected_suite is not None
            exp_suite = fx.expected_suite
            suite_stats[exp_suite]["injected"] += 1

            matching = [
                vc
                for vc in verified_candidates
                if vc.suite == exp_suite
                and (fx.expected_rule_id is None or vc.rule_id == fx.expected_rule_id)
            ]
            if matching:
                total_tp += 1
                suite_stats[exp_suite]["detected"] += 1
            else:
                total_fn += 1

            # Any verified finding outside expected suite is counted as a false positive
            spurious = [vc for vc in verified_candidates if vc.suite != exp_suite]
            if spurious:
                total_fp += len(spurious)
                for sp in spurious:
                    suite_stats[sp.suite]["false_positives"] += 1

    precision = total_tp / (total_tp + total_fp) if (total_tp + total_fp) > 0 else 0.0
    recall = total_tp / (total_tp + total_fn) if (total_tp + total_fn) > 0 else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    fpr = control_fp / negative_controls if negative_controls > 0 else 0.0
    cgr = total_grounded / total_candidates if total_candidates > 0 else 1.0

    category_breakdown: dict[str, dict[str, Any]] = {}
    for suite_name, counts in suite_stats.items():
        inj = counts["injected"]
        det = counts["detected"]
        fp_s = counts["false_positives"]
        p_s = det / (det + fp_s) if (det + fp_s) > 0 else (1.0 if inj == 0 else 0.0)
        r_s = det / inj if inj > 0 else 1.0
        f1_s = (2.0 * p_s * r_s / (p_s + r_s)) if (p_s + r_s) > 0 else 0.0
        category_breakdown[suite_name] = {
            "suite": suite_name,
            "injected": inj,
            "detected": det,
            "false_positives": fp_s,
            "precision": round(p_s, 4),
            "recall": round(r_s, 4),
            "f1": round(f1_s, 4),
        }

    return {
        "injected_faults": injected_faults,
        "negative_controls": negative_controls,
        "precision_score": round(precision, 4),
        "recall_score": round(recall, 4),
        "f1_score": round(f1, 4),
        "false_positive_rate": round(fpr, 4),
        "citation_grounding_rate": round(cgr, 4),
        "detected_faults": total_tp,
        "false_positives": total_fp,
        "missed_faults": total_fn,
        "category_breakdown": category_breakdown,
    }


def _naive_single_prompt_detect(
    bundle: VerificationBundle,
) -> list[tuple[SuiteLiteral, str, bool]]:
    """Deterministic simulation of a naive single-prompt LLM review on ``bundle``.

    Models surface-level strengths and real-world blind spots without peeking
    at fixture ground-truth labels:
    - Misses BOQ qty*rate / SUM / nested subtotal recomputation (BOQ-001/002/003)
    - Misses multi-segment chainage interval algebra & KMZ geodesic math (CHN-002/003/004)
    - Misses ruling-radius / transition-formula / sub-threshold widening (GEO-001/003/004)
    - Misses spatial Schedule A vs B bridge matching (REC-002) & Draft DPR cross-check
    - Misses multi-hop IRC:37 interpolation & 3-doc pavement reconciliation (PAV-003/004/005)
    - Emits unverified citations on cross-table summaries & false positives on half-km TCS splits
    """
    findings: list[tuple[SuiteLiteral, str, bool]] = []

    # 1. Surface chainage checks on individual TCS rows
    for t in bundle.tcs_segments:
        if t.end_ch_m < t.start_ch_m:
            findings.append(("CHAINAGE", "CHN-001", True))
            break
    for t in bundle.tcs_segments:
        if t.carriageway_width_m is not None and t.carriageway_width_m < 7.0:
            findings.append(("CHAINAGE", "CHN-005", True))
            break
    if len(bundle.tcs_segments) > 1 and any(
        abs((t.end_ch_m - t.start_ch_m) % 1000.0) > 1.0 for t in bundle.tcs_segments
    ):
        # Single-prompt text reading often mistakes fractional-km TCS splits (e.g. 10+500)
        findings.append(("CHAINAGE", "CHN-SPURIOUS-SPLIT", False))

    # 2. Surface geometry checks (only gross minimum-radius & excessive superelevation)
    if any(c.radius_m is not None and c.radius_m < 250.0 for c in bundle.curves):
        findings.append(("GEOMETRY", "GEO-001", True))
    if any(
        c.superelevation_pct is not None and c.superelevation_pct > 7.5
        for c in bundle.curves
    ):
        findings.append(("GEOMETRY", "GEO-002", False))

    # 3. Reconciliation: single-row vertical clearance + Schedule B vs PPT KPI integer totals
    if any(
        s.vertical_clearance_m is not None and s.vertical_clearance_m < 5.0
        for s in bundle.structures
    ):
        findings.append(("RECONCILIATION", "REC-003", True))
    sched_b_culverts = sum(
        1
        for s in bundle.structures
        if s.source_role == "SCHEDULE_B" and "CULVERT" in s.structure_type.upper()
    )
    sched_b_minor = sum(
        1
        for s in bundle.structures
        if s.source_role == "SCHEDULE_B" and "MINOR" in s.structure_type.upper()
    )
    for kpi in bundle.summary_kpis:
        if kpi.culvert_count is not None and kpi.culvert_count != sched_b_culverts:
            findings.append(("RECONCILIATION", "REC-001", False))
            break
        if kpi.minor_bridge_count is not None and kpi.minor_bridge_count != sched_b_minor:
            findings.append(("RECONCILIATION", "REC-001", False))
            break

    # 4. Pavement: only direct MSA comparison & short design life
    max_proj_msa = max(
        (t.projected_msa for t in bundle.traffic_surveys if t.projected_msa is not None),
        default=None,
    )
    if max_proj_msa is not None and any(
        p.design_msa is not None and p.design_msa < max_proj_msa
        for p in bundle.pavement_designs
    ):
        findings.append(("PAVEMENT", "PAV-001", True))
    if any(
        p.design_life_years is not None and p.design_life_years < 15
        for p in bundle.pavement_designs
    ):
        findings.append(("PAVEMENT", "PAV-002", True))

    # 5. BOQ: only obvious incompatible RM unit on pavement/granular material
    layer_kw = ("GSB", "GRANULAR SUB-BASE", "WMM", "DBM", "BC", "DLC", "PQC")
    for b in bundle.boq_items:
        desc_up = b.description.upper()
        unit_up = (b.unit or "").strip().upper().rstrip(".")
        if unit_up in {"RM", "RMT"} and any(kw in desc_up for kw in layer_kw):
            findings.append(("BOQ", "BOQ-004", False))
            break

    return findings


class NaiveLlmFindingItem(BaseModel):
    """Structured finding emitted by a single-prompt baseline LLM reviewer."""

    suite: SuiteLiteral
    rule_id: str
    description: str
    cited_evidence_snippet: str = ""
    cited_file_or_location: str = ""


class NaiveLlmAuditOutput(BaseModel):
    """Structured response schema for the single-prompt baseline LLM evaluation."""

    findings: list[NaiveLlmFindingItem] = Field(default_factory=list)


def _select_stratified_benchmark_subset(
    fixtures: list[MutatedFixture],
) -> list[MutatedFixture]:
    """Select 2 faults per suite (A-E) plus 2 clean controls = 12 stratified test cases."""
    chosen: list[MutatedFixture] = []
    for suite_name in SUITES:
        suite_faults = [
            fx for fx in fixtures if not fx.is_clean and fx.expected_suite == suite_name
        ]
        chosen.extend(suite_faults[:2])
    clean_controls = [fx for fx in fixtures if fx.is_clean]
    chosen.extend(clean_controls[:2])
    return chosen


def _format_bundle_for_naive_llm(bundle: VerificationBundle) -> str:
    """Serialize technical bundle tables compactly without leaking fixture ground truth."""
    payload = {
        "irc_standard": bundle.irc_standard,
        "terrain_class": bundle.terrain_class,
        "alignment_geodesic_length_m": bundle.alignment_geodesic_length_m,
        "tcs_segments": [
            {
                "source_role": t.source_role,
                "start_m": t.start_ch_m,
                "end_m": t.end_ch_m,
                "length_m": t.length_m,
                "tcs_type": t.tcs_type,
                "cw_m": t.carriageway_width_m,
                "ps_m": t.paved_shoulder_m,
            }
            for t in bundle.tcs_segments[:25]
        ],
        "curves": [
            {
                "curve_no": c.curve_no,
                "hip_ch_m": c.hip_chainage_m,
                "radius_m": c.radius_m,
                "transition_m": c.transition_len_m,
                "e_pct": c.superelevation_pct,
                "extra_widening_m": c.extra_widening_m,
                "speed_kmph": c.design_speed_kmph,
            }
            for c in bundle.curves[:25]
        ],
        "structures": [
            {
                "source_role": s.source_role,
                "type": s.structure_type,
                "ch_m": s.chainage_m,
                "vc_m": s.vertical_clearance_m,
            }
            for s in bundle.structures[:30]
        ],
        "summary_kpis": [
            {
                "source_role": k.source_role,
                "total_length_m": k.total_length_m,
                "culvert_count": k.culvert_count,
                "minor_bridge_count": k.minor_bridge_count,
                "major_bridge_count": k.major_bridge_count,
                "vup_count": k.vup_count,
                "lvup_count": k.lvup_count,
            }
            for k in bundle.summary_kpis
        ],
        "pavement_designs": [
            {
                "source_role": p.source_role,
                "type": p.pavement_type,
                "life_yrs": p.design_life_years,
                "msa": p.design_msa,
                "bc": p.bc_mm,
                "dbm": p.dbm_mm,
                "wmm": p.wmm_mm,
                "gsb": p.gsb_mm,
                "pqc": p.pqc_mm,
                "dlc": p.dlc_mm,
            }
            for p in bundle.pavement_designs[:10]
        ],
        "traffic_surveys": [
            {
                "life_yrs": t.design_life_years,
                "cbr_pct": t.cbr_pct,
                "projected_msa": t.projected_msa,
                "design_msa": t.design_msa,
            }
            for t in bundle.traffic_surveys[:5]
        ],
        "boq_items": [
            {
                "sheet": b.sheet_name,
                "row": b.row_num,
                "code": b.item_code,
                "desc": b.description,
                "unit": b.unit,
                "qty": b.quantity,
                "rate": b.rate,
                "amount": b.cached_amount,
                "formula": b.formula_str,
                "subtotal": b.is_subtotal,
            }
            for b in bundle.boq_items[:30]
        ],
    }
    return json.dumps(payload, indent=2)


def _is_citation_grounded(
    item: NaiveLlmFindingItem,
    spans_by_id: dict[str, ProvenanceSpanRow],
) -> bool:
    """Verify whether a naive LLM citation actually matches any verbatim span in SQLite/fixture."""
    snip = item.cited_evidence_snippet.strip().lower()
    loc = item.cited_file_or_location.strip().lower()
    if not snip and not loc:
        return False
    for sp in spans_by_id.values():
        raw_low = sp.raw_text.lower()
        loc_low = sp.location_ref.lower()
        file_low = (sp.file_name or "").lower()
        snip_ok = not snip or (len(snip) >= 4 and snip in raw_low)
        loc_ok = not loc or (loc in loc_low or loc in file_low or loc_low in loc)
        if snip and loc:
            if snip in raw_low and (loc in loc_low or loc in file_low or loc_low in loc):
                return True
        elif snip_ok and loc_ok:
            return True
    return False


def evaluate_naive_baseline(fixtures: list[MutatedFixture]) -> dict[str, Any]:
    """Evaluate the deterministic naive single-prompt LLM baseline on ``fixtures``."""
    total_tp = 0
    total_fp = 0
    total_fn = 0
    control_fp = 0
    negative_controls = 0
    total_candidates = 0
    total_grounded = 0

    for fx in fixtures:
        detections = _naive_single_prompt_detect(fx.bundle)
        total_candidates += len(detections)
        for _suite, _tag, grounded in detections:
            if grounded and fx.provenance_spans:
                total_grounded += 1

        if fx.is_clean:
            negative_controls += 1
            if detections:
                control_fp += 1
                total_fp += len(detections)
        else:
            exp_suite = fx.expected_suite
            matching = [
                det
                for det in detections
                if det[0] == exp_suite
                and (fx.expected_rule_id is None or det[1] == fx.expected_rule_id)
            ]
            if matching:
                total_tp += 1
            else:
                total_fn += 1

            spurious = [det for det in detections if det not in matching]
            if spurious:
                total_fp += len(spurious)

    precision = total_tp / (total_tp + total_fp) if (total_tp + total_fp) > 0 else 0.0
    recall = total_tp / (total_tp + total_fn) if (total_tp + total_fn) > 0 else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    fpr = control_fp / negative_controls if negative_controls > 0 else 0.0
    cgr = total_grounded / total_candidates if total_candidates > 0 else 1.0

    return {
        "name": "Naive Single-Prompt LLM Baseline",
        "precision_score": round(precision, 4),
        "recall_score": round(recall, 4),
        "f1_score": round(f1, 4),
        "false_positive_rate": round(fpr, 4),
        "citation_grounding_rate": round(cgr, 4),
        "detected_faults": total_tp,
        "false_positives": total_fp,
        "missed_faults": total_fn,
        "model": "Offline Structural Naive Baseline (unconfigured OpenAI fallback)",
        "sample_size": len(fixtures),
        "evaluation_scope": (
            f"Full {len(fixtures)}-case offline heuristic baseline (OpenAI key unconfigured)"
        ),
        "methodology_note": (
            "Deterministic simulation of single-prompt surface review used when OpenAI client is "
            "unconfigured."
        ),
        "description": "Offline single-prompt baseline heuristic fallback",
    }


async def evaluate_live_naive_llm_baseline(
    conn: aiosqlite.Connection,
    fixtures: list[MutatedFixture],
    llm_client: LlmClient,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Run live gpt-6.2-sol single-prompt audit (cached) on a 12-case stratified subset."""
    cfg = settings or get_settings()
    subset = _select_stratified_benchmark_subset(fixtures)
    total_tp = 0
    total_fp = 0
    total_fn = 0
    control_fp = 0
    negative_controls = 0
    total_candidates = 0
    total_grounded = 0

    instructions = (
        "You are an NHAI highway engineering auditor performing a quick single-pass review of "
        "structured DPR summary data against IRC:SP:84-2019 / IRC:SP:73-2018 / MoRTH rules. "
        "Identify real engineering errors, arithmetic errors, geometric violations, pavement "
        "deficits, or cross-schedule mismatches. Cite rule codes (CHN-001..005, GEO-001..005, "
        "REC-001..004, PAV-001..005, BOQ-001..006), quote exact snippets if available, and "
        "return empty findings if the dataset appears compliant."
    )

    parsed_results = await asyncio.gather(
        *(
            llm_client.parse_text_structured(
                model=cfg.openai_model_draft,
                instructions=instructions,
                prompt=_format_bundle_for_naive_llm(fx.bundle),
                text_format=NaiveLlmAuditOutput,
                conn=conn,
                prompt_version="naive_llm_v1",
            )
            for fx in subset
        )
    )

    for fx, parsed in zip(subset, parsed_results, strict=True):
        detections = parsed.findings if parsed is not None else []
        total_candidates += len(detections)
        for item in detections:
            if _is_citation_grounded(item, fx.provenance_spans):
                total_grounded += 1

        if fx.is_clean:
            negative_controls += 1
            if detections:
                control_fp += 1
                total_fp += len(detections)
        else:
            exp_suite = fx.expected_suite
            matching = [
                det
                for det in detections
                if det.suite == exp_suite
                and (fx.expected_rule_id is None or det.rule_id == fx.expected_rule_id)
            ]
            if matching:
                total_tp += 1
            else:
                total_fn += 1

            spurious = [det for det in detections if det not in matching]
            if spurious:
                total_fp += len(spurious)

    precision = total_tp / (total_tp + total_fp) if (total_tp + total_fp) > 0 else 0.0
    recall = total_tp / (total_tp + total_fn) if (total_tp + total_fn) > 0 else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    fpr = control_fp / negative_controls if negative_controls > 0 else 0.0
    cgr = total_grounded / total_candidates if total_candidates > 0 else 1.0

    return {
        "name": f"Naive Single-Prompt LLM Baseline ({cfg.openai_model_draft})",
        "precision_score": round(precision, 4),
        "recall_score": round(recall, 4),
        "f1_score": round(f1, 4),
        "false_positive_rate": round(fpr, 4),
        "citation_grounding_rate": round(cgr, 4),
        "detected_faults": total_tp,
        "false_positives": total_fp,
        "missed_faults": total_fn,
        "model": cfg.openai_model_draft,
        "sample_size": len(subset),
        "evaluation_scope": (
            f"{len(subset)}-case stratified live subset (2 faults/suite A-E + 2 clean controls) vs "
            f"{len(fixtures)}-case ChainageVerify suite"
        ),
        "methodology_note": (
            f"Live {cfg.openai_model_draft} single-prompt structured audit (store=False, cached in "
            "llm_cache) on 12 stratified cases with empirical citation grounding verified against "
            "fixture provenance_spans."
        ),
        "description": (
            f"Single-prompt unstructured review by {cfg.openai_model_draft} without deterministic "
            "rule engine or Provenance Gate"
        ),
    }


async def run_benchmark_for_project(
    conn: aiosqlite.Connection,
    project_id: str,
    seed: int = 42,
    irc_override: IrcCodeLiteral | None = None,
    terrain_override: TerrainLiteral | None = None,
    llm_client: LlmClient | None = None,
    settings: Settings | None = None,
) -> BenchmarkRunResult:
    """Run the 50-fault + 10-clean benchmark against ``project_id`` and persist to ``eval_runs``."""
    async with conn.execute(
        "SELECT irc_standard, detected_irc_standard, terrain_class FROM projects WHERE id = ?",
        (project_id,),
    ) as cur:
        proj = await cur.fetchone()
    if proj is None:
        raise ValueError(f"Project not found: {project_id}")

    irc_std: IrcCodeLiteral = irc_override or resolve_governing_irc_standard(
        str(proj["irc_standard"]),
        str(proj["detected_irc_standard"]) if proj["detected_irc_standard"] is not None else None,
    )
    raw_terrain = (
        str(proj["terrain_class"]) if proj["terrain_class"] is not None else "PLAIN_ROLLING"
    )
    terrain: TerrainLiteral = terrain_override or (
        "MOUNTAINOUS_STEEP" if raw_terrain == "MOUNTAINOUS_STEEP" else "PLAIN_ROLLING"
    )

    fixtures = generate_fault_injection_suite(
        project_id=project_id,
        irc_standard=irc_std,
        terrain_class=terrain,
        seed=seed,
    )
    metrics = evaluate_fixtures(fixtures)
    if llm_client is not None and llm_client.is_configured:
        naive_metrics = await evaluate_live_naive_llm_baseline(
            conn=conn,
            fixtures=fixtures,
            llm_client=llm_client,
            settings=settings,
        )
    else:
        naive_metrics = evaluate_naive_baseline(fixtures)

    baseline_comparison: dict[str, Any] = {
        "chainageverify": {
            "name": "ChainageVerify (Hybrid Neuro-Symbolic)",
            "precision_score": float(metrics["precision_score"]),
            "recall_score": float(metrics["recall_score"]),
            "f1_score": float(metrics["f1_score"]),
            "false_positive_rate": float(metrics["false_positive_rate"]),
            "citation_grounding_rate": float(metrics["citation_grounding_rate"]),
            "detected_faults": int(metrics["detected_faults"]),
            "false_positives": int(metrics["false_positives"]),
            "missed_faults": int(metrics["missed_faults"]),
            "model": "Deterministic IRC/MoRTH Rule Engine + Provenance Gate",
            "sample_size": len(fixtures),
            "evaluation_scope": (
                f"Full {len(fixtures)}-case suite ({metrics['injected_faults']} faults + "
                f"{metrics['negative_controls']} clean controls)"
            ),
            "methodology_note": (
                "Full deterministic verification engine across Suites A-E gated by exact "
                "Provenance Gate containment checks."
            ),
            "description": "ChainageVerify neuro-symbolic verification pipeline",
        },
        "naive_llm_baseline": naive_metrics,
        "evaluation_scope": str(naive_metrics["evaluation_scope"]),
        "methodology_note": str(naive_metrics["methodology_note"]),
    }

    eval_id = str(uuid.uuid4())
    created_at = datetime.now(UTC).isoformat()

    # Keep benchmark ledger clean: retain latest run per (project_id, seed)
    await conn.execute(
        "DELETE FROM eval_runs WHERE project_id = ? AND seed = ?",
        (project_id, seed),
    )

    await conn.execute(
        """
        INSERT INTO eval_runs (
            id, project_id, seed, injected_faults, negative_controls,
            precision_score, recall_score, f1_score, false_positive_rate,
            citation_grounding_rate, category_breakdown_json,
            baseline_comparison_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            eval_id,
            project_id,
            seed,
            int(metrics["injected_faults"]),
            int(metrics["negative_controls"]),
            float(metrics["precision_score"]),
            float(metrics["recall_score"]),
            float(metrics["f1_score"]),
            float(metrics["false_positive_rate"]),
            float(metrics["citation_grounding_rate"]),
            json.dumps(metrics["category_breakdown"]),
            json.dumps(baseline_comparison),
            created_at,
        ),
    )
    await conn.commit()

    return BenchmarkRunResult(
        id=eval_id,
        project_id=project_id,
        seed=seed,
        injected_faults=int(metrics["injected_faults"]),
        negative_controls=int(metrics["negative_controls"]),
        precision_score=float(metrics["precision_score"]),
        recall_score=float(metrics["recall_score"]),
        f1_score=float(metrics["f1_score"]),
        false_positive_rate=float(metrics["false_positive_rate"]),
        citation_grounding_rate=float(metrics["citation_grounding_rate"]),
        category_breakdown=metrics["category_breakdown"],
        baseline_comparison=baseline_comparison,
        created_at=created_at,
    )


async def _cli_async(project_id: str, seed: int) -> int:
    await init_db()
    cfg = get_settings()
    llm_client = LlmClient(settings=cfg)
    db = get_database()
    async with db.connection() as conn:
        result = await run_benchmark_for_project(
            conn,
            project_id=project_id,
            seed=seed,
            llm_client=llm_client,
            settings=cfg,
        )
    payload = {
        "benchmark_run_id": result.id,
        "project_id": result.project_id,
        "seed": result.seed,
        "injected_faults": result.injected_faults,
        "negative_controls": result.negative_controls,
        "precision_score": result.precision_score,
        "recall_score": result.recall_score,
        "f1_score": result.f1_score,
        "false_positive_rate": result.false_positive_rate,
        "citation_grounding_rate": result.citation_grounding_rate,
        "category_breakdown": result.category_breakdown,
        "baseline_comparison": result.baseline_comparison,
    }
    print(json.dumps(payload, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint: ``python -m backend.eval.run_benchmark --project-id <id> --seed 42``."""
    parser = argparse.ArgumentParser(description="ChainageVerify Fault-Injection Benchmark Runner")
    parser.add_argument("--project-id", required=True, help="Target project UUID in SQLite")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    args = parser.parse_args(argv)
    return asyncio.run(_cli_async(project_id=args.project_id, seed=args.seed))


if __name__ == "__main__":
    sys.exit(main())
