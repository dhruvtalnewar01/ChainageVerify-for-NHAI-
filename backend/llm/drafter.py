"""Formal scrutiny observation drafter (gpt-6.2-sol) and Deterministic Provenance Gate."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass

import aiosqlite

from backend.config import Settings, get_settings
from backend.ingest.chainage import format_chainage
from backend.llm.cache import compute_cache_key, get_cached_response, upsert_cached_response
from backend.llm.client import LlmClient
from backend.models.extraction import DraftedObservation
from backend.rules.models import (
    AuditFindingCandidate,
    SeverityLiteral,
    SuiteLiteral,
    clean_export_text,
)

logger = logging.getLogger(__name__)
_NUM_EXTRACT_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+(?:,\d+)*(?:\.\d+)?)(?![A-Za-z0-9_])")
_KM_SPLIT_RE = re.compile(r"\b(\d+)\+(\d+(?:\.\d+)?)\b")
_FILE_EXT_RE = re.compile(r"([A-Za-z0-9_\-. ]+\.(?:pdf|xlsx?|xlsm|kmz|kml|pptx))\b", re.I)
_CONTRADICTION_PHRASE_RE = re.compile(
    r"\b(?:"
    r"is\s+not\s+verified|"
    r"not\s+verified|"
    r"do(?:es)?\s+not\s+(?:independently\s+)?verify|"
    r"not\s+substantiated|"
    r"does\s+not\s+substantiate|"
    r"unsubstantiated|"
    r"do(?:es)?\s+not\s+(?:independently\s+)?establish|"
    r"unverified|"
    r"cannot\s+be\s+verified|"
    r"not\s+supported\s+by\s+the\s+cited|"
    r"insufficient\s+evidence"
    r")\b",
    re.IGNORECASE,
)
MAX_LLM_DRAFT_CANDIDATES: int = 24
_SEVERITY_PRIORITY: dict[str, int] = {
    "CRITICAL": 0,
    "MAJOR": 1,
    "MINOR": 2,
    "ADVISORY": 3,
}


def _select_stratified_job_subset(
    pending_jobs: list[tuple[int, str, str]],
    candidates: list[AuditFindingCandidate],
    limit: int = MAX_LLM_DRAFT_CANDIDATES,
) -> list[tuple[int, str, str]]:
    """Select up to ``limit`` representative uncached jobs by severity and rule."""
    if len(pending_jobs) <= limit:
        return pending_jobs

    grouped: dict[str, list[tuple[int, str, str]]] = {}
    for job in pending_jobs:
        rule_id = candidates[job[0]].rule_id
        grouped.setdefault(rule_id, []).append(job)

    for jobs in grouped.values():
        jobs.sort(
            key=lambda j: (
                _SEVERITY_PRIORITY.get(candidates[j[0]].severity, 9),
                j[0],
            )
        )

    rule_order = sorted(
        grouped.keys(),
        key=lambda rid: (
            _SEVERITY_PRIORITY.get(candidates[grouped[rid][0][0]].severity, 9),
            rid,
        ),
    )

    selected: list[tuple[int, str, str]] = []
    while len(selected) < limit and grouped:
        for rid in list(rule_order):
            if rid not in grouped:
                continue
            job_list = grouped[rid]
            selected.append(job_list.pop(0))
            if not job_list:
                grouped.pop(rid, None)
            if len(selected) >= limit:
                break
    return selected


@dataclass(frozen=True, slots=True)
class ProvenanceSpanRow:
    """Loaded provenance span metadata for Provenance Gate checks."""

    id: str
    project_id: str
    file_id: str
    file_name: str | None
    location_ref: str
    page_num: int | None
    sheet_name: str | None
    cell_ref: str | None
    raw_text: str
    numeric_value: float | None


@dataclass(frozen=True, slots=True)
class ProvenanceGateResult:
    """Result of Deterministic Provenance Gate evaluation on a finding and optional LLM draft."""

    provenance_verified: bool
    llm_draft_accepted: bool
    final_observation_text: str
    final_suggested_action: str
    rejection_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DraftedFindingRecord:
    """Final finding record ready for SQLite insertion into ``findings``."""

    id: str
    audit_run_id: str
    project_id: str
    rule_id: str
    suite: SuiteLiteral
    severity: SeverityLiteral
    title: str
    chainage_m: float | None
    extracted_value_summary: str
    expected_rule_summary: str
    irc_clause_ref: str
    observation_text: str
    suggested_action: str
    provenance_ids: tuple[str, ...]
    provenance_verified: int
    quarantine_reason: str | None = None


def _extract_numeric_tokens(text: str) -> set[float]:
    values: set[float] = set()
    for match in _NUM_EXTRACT_RE.finditer(text):
        cleaned = match.group(1).replace(",", "")
        try:
            values.add(round(float(cleaned), 4))
        except ValueError:
            continue
    for km_match in _KM_SPLIT_RE.finditer(text):
        km_val = float(km_match.group(1))
        m_val = float(km_match.group(2))
        values.add(round(km_val, 4))
        values.add(round(m_val, 4))
        values.add(round(km_val * 1000.0 + m_val, 4))
        values.add(round((km_val * 1000.0 + m_val) / 1000.0, 4))
    return values


def _number_in_allowed(val: float, allowed: set[float]) -> bool:
    for ref in allowed:
        if abs(val - ref) <= max(0.015, 1e-4 * max(abs(ref), 1.0)):
            return True
    return False


def _span_evidence_blob(span: ProvenanceSpanRow) -> str:
    parts = [span.raw_text]
    if span.numeric_value is not None:
        parts.append(f"{span.numeric_value:g}")
        parts.append(f"{span.numeric_value:.2f}")
        parts.append(f"{span.numeric_value:.3f}")
    return " | ".join(parts)


def evaluate_provenance_gate(
    candidate: AuditFindingCandidate,
    project_id: str,
    spans_by_id: dict[str, ProvenanceSpanRow],
    drafted_obs: DraftedObservation | None = None,
) -> ProvenanceGateResult:
    """Verify source span existence, span containment, and strict LLM grounding."""
    reasons: list[str] = []

    if not candidate.provenance_ids:
        reasons.append("Missing provenance_ids on finding candidate")
        return ProvenanceGateResult(
            provenance_verified=False,
            llm_draft_accepted=False,
            final_observation_text=candidate.default_observation_text,
            final_suggested_action=candidate.default_suggested_action,
            rejection_reasons=tuple(reasons),
        )

    linked_spans: list[ProvenanceSpanRow] = []
    for pid in candidate.provenance_ids:
        span = spans_by_id.get(pid)
        if span is None:
            reasons.append(f"Provenance ID {pid} does not exist in project provenance_spans")
            continue
        if span.project_id != project_id:
            reasons.append(f"Provenance ID {pid} belongs to another project")
            continue
        if not span.raw_text.strip():
            reasons.append(f"Provenance ID {pid} has empty raw_text")
            continue
        linked_spans.append(span)

    if reasons or not linked_spans:
        return ProvenanceGateResult(
            provenance_verified=False,
            llm_draft_accepted=False,
            final_observation_text=candidate.default_observation_text,
            final_suggested_action=candidate.default_suggested_action,
            rejection_reasons=tuple(reasons or ["No valid provenance spans linked"]),
        )

    # Check 2: Span containment for expected raw tokens
    if candidate.expected_span_tokens:
        combined_blob = " || ".join(_span_evidence_blob(sp) for sp in linked_spans)
        blob_nocomma = combined_blob.replace(",", "").lower()
        for tok in candidate.expected_span_tokens:
            clean_tok = tok.strip().replace(",", "").lower()
            if clean_tok and clean_tok not in blob_nocomma:
                reasons.append(
                    f"Span containment failed: token '{tok}' not found in provenance_spans"
                )
        if reasons:
            return ProvenanceGateResult(
                provenance_verified=False,
                llm_draft_accepted=False,
                final_observation_text=candidate.default_observation_text,
                final_suggested_action=candidate.default_suggested_action,
                rejection_reasons=tuple(reasons),
            )

    # Default grounded observation text (citations live strictly in Provenance spans)
    base_observation = clean_export_text(candidate.default_observation_text)
    base_action = clean_export_text(candidate.default_suggested_action)

    if drafted_obs is None:
        return ProvenanceGateResult(
            provenance_verified=True,
            llm_draft_accepted=True,
            final_observation_text=base_observation,
            final_suggested_action=base_action,
            rejection_reasons=(),
        )

    # Check 2B: Anti-Contradiction Gate — quarantine finding if LLM challenges its own evidence
    draft_blob = f"{drafted_obs.observation_summary} {drafted_obs.suggested_compliance_action}"
    contradiction_hit = _CONTRADICTION_PHRASE_RE.search(draft_blob)
    if contradiction_hit:
        reason = (
            f"Anti-contradiction gate triggered: LLM draft contains "
            f"'{contradiction_hit.group(0)}'"
        )
        logger.warning(
            "Quarantining finding %s (%s): %s",
            candidate.rule_id,
            candidate.title,
            reason,
        )
        return ProvenanceGateResult(
            provenance_verified=False,
            llm_draft_accepted=False,
            final_observation_text=base_observation,
            final_suggested_action=base_action,
            rejection_reasons=(reason,),
        )

    # Check 3: Grounding of LLM-drafted prose & citations against allowed source evidence
    draft_errors: list[str] = []
    allowed_file_names = {
        (sp.file_name or "").strip().lower() for sp in linked_spans if sp.file_name
    }
    allowed_locs: list[str] = []
    for sp in linked_spans:
        allowed_locs.append(sp.location_ref.lower())
        if sp.sheet_name:
            allowed_locs.append(sp.sheet_name.lower())
        if sp.cell_ref:
            allowed_locs.append(sp.cell_ref.lower())
        if sp.page_num is not None:
            allowed_locs.append(f"page {sp.page_num}")
            allowed_locs.append(f"p.{sp.page_num}")

    for cited_file in drafted_obs.cited_file_names:
        norm_f = cited_file.strip().lower()
        if norm_f and norm_f not in allowed_file_names:
            draft_errors.append(f"Uncited external file referenced by LLM: '{cited_file}'")

    for match in _FILE_EXT_RE.finditer(
        f"{drafted_obs.observation_summary} {drafted_obs.suggested_compliance_action}"
    ):
        mentioned_file = match.group(1).strip().lower()
        if mentioned_file not in allowed_file_names and not any(
            af and (af in mentioned_file or mentioned_file in af) for af in allowed_file_names
        ):
            draft_errors.append(f"Unlinked file mentioned in prose: '{match.group(1)}'")

    for cited_loc in drafted_obs.cited_locations:
        norm_loc = cited_loc.strip().lower()
        if norm_loc and not any(al in norm_loc or norm_loc in al for al in allowed_locs if al):
            draft_errors.append(f"Uncited location referenced by LLM: '{cited_loc}'")

    allowed_numbers: set[float] = set()
    for text_src in (
        candidate.extracted_value_summary,
        candidate.expected_rule_summary,
        candidate.irc_clause_ref,
        candidate.default_observation_text,
        candidate.default_suggested_action,
        *(sp.raw_text for sp in linked_spans),
    ):
        allowed_numbers.update(_extract_numeric_tokens(text_src))

    for sp in linked_spans:
        if sp.numeric_value is not None:
            allowed_numbers.add(round(sp.numeric_value, 4))
    if candidate.chainage_m is not None:
        allowed_numbers.update(_extract_numeric_tokens(format_chainage(candidate.chainage_m)))
        allowed_numbers.add(round(candidate.chainage_m, 4))

    for cited_num_str in drafted_obs.cited_numeric_values:
        for num_val in _extract_numeric_tokens(cited_num_str):
            if not _number_in_allowed(num_val, allowed_numbers):
                draft_errors.append(f"Hallucinated cited_numeric_value: {cited_num_str}")

    for prose_num in _extract_numeric_tokens(
        f"{drafted_obs.observation_summary} {drafted_obs.suggested_compliance_action}"
    ):
        if not _number_in_allowed(prose_num, allowed_numbers):
            draft_errors.append(f"Hallucinated numeric value in LLM prose: {prose_num:g}")

    if draft_errors:
        # Reject hallucinated LLM draft and revert safely to deterministic grounded observation
        return ProvenanceGateResult(
            provenance_verified=True,
            llm_draft_accepted=False,
            final_observation_text=base_observation,
            final_suggested_action=base_action,
            rejection_reasons=tuple(draft_errors),
        )

    obs_text = clean_export_text(drafted_obs.observation_summary.strip() or base_observation)
    act_text = clean_export_text(drafted_obs.suggested_compliance_action.strip() or base_action)
    return ProvenanceGateResult(
        provenance_verified=True,
        llm_draft_accepted=True,
        final_observation_text=obs_text,
        final_suggested_action=act_text,
        rejection_reasons=(),
    )


async def load_project_provenance_map(
    conn: aiosqlite.Connection,
    project_id: str,
) -> dict[str, ProvenanceSpanRow]:
    """Load all ``provenance_spans`` joined with ``manifest_files.file_name`` for ``project_id``."""
    async with conn.execute(
        """
        SELECT p.id, p.project_id, p.file_id, m.file_name, p.location_ref,
               p.page_num, p.sheet_name, p.cell_ref, p.raw_text, p.numeric_value
        FROM provenance_spans p
        LEFT JOIN manifest_files m ON p.file_id = m.id
        WHERE p.project_id = ?
        """,
        (project_id,),
    ) as cur:
        rows = await cur.fetchall()

    return {
        str(r["id"]): ProvenanceSpanRow(
            id=str(r["id"]),
            project_id=str(r["project_id"]),
            file_id=str(r["file_id"]),
            file_name=str(r["file_name"]) if r["file_name"] is not None else None,
            location_ref=str(r["location_ref"]),
            page_num=int(r["page_num"]) if r["page_num"] is not None else None,
            sheet_name=str(r["sheet_name"]) if r["sheet_name"] is not None else None,
            cell_ref=str(r["cell_ref"]) if r["cell_ref"] is not None else None,
            raw_text=str(r["raw_text"]),
            numeric_value=float(r["numeric_value"]) if r["numeric_value"] is not None else None,
        )
        for r in rows
    }


def _build_draft_prompt(
    candidate: AuditFindingCandidate,
    linked_spans: list[ProvenanceSpanRow],
) -> str:
    evidence_lines = [
        (
            f"- file={sp.file_name or sp.file_id} | "
            f"location={sp.location_ref} | raw={sp.raw_text[:700]}"
        )
        for sp in linked_spans
    ]
    ch_text = (
        format_chainage(candidate.chainage_m)
        if candidate.chainage_m is not None
        else "Project-wide"
    )
    return (
        f"Rule ID: {candidate.rule_id}\n"
        f"Suite: {candidate.suite}\n"
        f"Severity: {candidate.severity}\n"
        f"Title: {candidate.title}\n"
        f"Chainage: {ch_text}\n"
        f"IRC Clause: {candidate.irc_clause_ref}\n"
        f"Extracted Summary: {candidate.extracted_value_summary}\n"
        f"Expected Rule: {candidate.expected_rule_summary}\n"
        f"Baseline Observation: {candidate.default_observation_text}\n"
        f"Baseline Action: {candidate.default_suggested_action}\n"
        f"Verified Source Evidence:\n" + "\n".join(evidence_lines)
    )


async def draft_and_gate_findings(
    conn: aiosqlite.Connection,
    project_id: str,
    audit_run_id: str,
    candidates: list[AuditFindingCandidate],
    llm_client: LlmClient | None = None,
    settings: Settings | None = None,
    enable_llm_drafting: bool = True,
) -> list[DraftedFindingRecord]:
    """Format findings via gpt-6.2-sol (when configured) and run Provenance Gate."""
    cfg = settings or get_settings()
    spans_by_id = await load_project_provenance_map(conn, project_id)

    drafted_list: list[DraftedObservation | None] = [None] * len(candidates)

    if enable_llm_drafting and llm_client is not None and llm_client.is_configured and candidates:
        instructions = (
            "You are a Senior NHAI Highway Technical Scrutiny Officer. Rewrite the verified "
            "finding into concise, formal scrutiny prose. STRICT RULES: (1) Do NOT invent or "
            "modify ANY number, chainage, thickness, count, cost, or file name. (2) Always write "
            "speed units as 'kmph' (never 'km/h'). (3) Never append inline '[Source: ...]' tags "
            "in observation prose. (4) Use plain ASCII hyphens (never em/en dashes) and avoid "
            "nested double parentheses. Cite exact provided file names, locations, and numbers."
        )

        pending_jobs: list[tuple[int, str, str]] = []
        for idx, cand in enumerate(candidates):
            linked = [spans_by_id[pid] for pid in cand.provenance_ids if pid in spans_by_id]
            if not linked:
                continue
            prompt = _build_draft_prompt(cand, linked)
            cache_key = compute_cache_key(
                model=cfg.openai_model_draft,
                schema_name=DraftedObservation.__name__,
                prompt_version="v2",
                payload=f"{instructions}\n---\n{prompt}",
            )
            cached = await get_cached_response(conn, cache_key)
            if cached is not None:
                try:
                    drafted_list[idx] = DraftedObservation.model_validate_json(cached.response_json)
                    llm_client.tracker.record_usage(
                        model=cfg.openai_model_draft,
                        tokens_in=cached.tokens_in,
                        tokens_out=cached.tokens_out,
                        from_cache=True,
                    )
                    continue
                except Exception:
                    pass
            pending_jobs.append((idx, prompt, cache_key))

        new_cache_entries: list[tuple[str, DraftedObservation]] = []

        async def _draft_one(idx: int, prompt: str, cache_key: str) -> None:
            res = await llm_client.parse_text_structured(
                model=cfg.openai_model_draft,
                instructions=instructions,
                prompt=prompt,
                text_format=DraftedObservation,
                conn=None,
            )
            if res is not None:
                drafted_list[idx] = res
                new_cache_entries.append((cache_key, res))

        if pending_jobs:
            selected_jobs = _select_stratified_job_subset(pending_jobs, candidates)
            await asyncio.gather(*(_draft_one(i, p, k) for i, p, k in selected_jobs))
            for cache_key, obs in new_cache_entries:
                await upsert_cached_response(
                    conn=conn,
                    cache_key=cache_key,
                    model=cfg.openai_model_draft,
                    response_json=obs.model_dump_json(),
                    tokens_in=0,
                    tokens_out=0,
                )

    final_records: list[DraftedFindingRecord] = []
    for cand, llm_obs in zip(candidates, drafted_list, strict=True):
        gate = evaluate_provenance_gate(
            candidate=cand,
            project_id=project_id,
            spans_by_id=spans_by_id,
            drafted_obs=llm_obs,
        )
        final_records.append(
            DraftedFindingRecord(
                id=str(uuid.uuid4()),
                audit_run_id=audit_run_id,
                project_id=project_id,
                rule_id=cand.rule_id,
                suite=cand.suite,
                severity=cand.severity,
                title=clean_export_text(cand.title),
                chainage_m=cand.chainage_m,
                extracted_value_summary=clean_export_text(cand.extracted_value_summary),
                expected_rule_summary=clean_export_text(cand.expected_rule_summary),
                irc_clause_ref=clean_export_text(cand.irc_clause_ref),
                observation_text=gate.final_observation_text,
                suggested_action=gate.final_suggested_action,
                provenance_ids=cand.provenance_ids,
                provenance_verified=1 if gate.provenance_verified else 0,
                quarantine_reason=(
                    "; ".join(gate.rejection_reasons)
                    if not gate.provenance_verified and gate.rejection_reasons
                    else None
                ),
            )
        )

    return final_records


async def persist_findings(
    conn: aiosqlite.Connection,
    findings: list[DraftedFindingRecord],
) -> None:
    """Persist gated finding records into SQLite ``findings``."""
    for f in findings:
        await conn.execute(
            """
            INSERT INTO findings (
                id, audit_run_id, project_id, rule_id, suite, severity, title,
                chainage_m, extracted_value_summary, expected_rule_summary,
                irc_clause_ref, observation_text, suggested_action,
                provenance_ids_json, provenance_verified, quarantine_reason, review_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')
            """,
            (
                f.id,
                f.audit_run_id,
                f.project_id,
                f.rule_id,
                f.suite,
                f.severity,
                f.title,
                f.chainage_m,
                f.extracted_value_summary,
                f.expected_rule_summary,
                f.irc_clause_ref,
                f.observation_text,
                f.suggested_action,
                json.dumps(list(f.provenance_ids)),
                f.provenance_verified,
                f.quarantine_reason,
            ),
        )
    await conn.commit()
