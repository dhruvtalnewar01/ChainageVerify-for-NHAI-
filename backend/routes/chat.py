"""Grounded NHAI DPR verification assistant powered by OpenAI Responses API."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import aiosqlite
from fastapi import APIRouter, Request
from openai import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    InternalServerError,
    RateLimitError,
)
from openai.types.responses import EasyInputMessageParam, ResponseInputParam

from backend.llm.client import (
    build_async_openai_client,
    candidate_models_for,
    is_model_access_error,
    mark_model_unavailable,
)
from backend.models.api import ChatRequest, ChatResponse
from backend.routes._helpers import (
    AppError,
    fetch_latest_audit_row,
    fetch_manifest_summary,
    fetch_severity_tally,
    get_app_database,
    get_app_settings,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])

_RULE_ID_RE = re.compile(r"\b(?:CHN|GEO|REC|PAV|BOQ)-\d{3}\b")
_MODEL_NAME_RE = re.compile(r"\b(?:gpt-[a-z0-9.\-]+|o[134]-[a-z0-9.\-]+)\b", re.IGNORECASE)
_LOCAL_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\[^\s\"'<>|]+|/(?:Users|home)/[^\s\"'<>|]+)",
    re.IGNORECASE,
)

_SYSTEM_INSTRUCTIONS = (
    "You are ChainageVerify Verification Assistant, a senior NHAI highway "
    "Detailed Project Report (DPR) appraisal and IRC technical scrutiny advisor.\n\n"
    "Your responsibilities:\n"
    "1. Answer engineering, IRC standard (IRC:SP:73-2018, IRC:SP:84-2019, IRC:37-2018, "
    "IRC:38, IRC:73), cross-schedule reconciliation, pavement design, horizontal/vertical "
    "geometry, and BOQ arithmetic verification questions directly using ONLY verified DPR "
    "context supplied to you.\n"
    "2. Cite the exact rule_id (e.g., GEO-001, CHN-004, REC-003, PAV-001, BOQ-001), design "
    "chainage, IRC clause, and deliverable filename from the project context.\n"
    "3. Help appraisal officers evaluate severity, understand cross-document divergence, "
    "verify whether an observation should be Accepted / Overridden / Marked N/A, or draft "
    "formal NHAI scrutiny queries to DPR consultants.\n"
    "4. NEVER invent chainages, numeric values, rule IDs, or clauses that do not appear in "
    "the context or standard IRC highway engineering codes. State clearly what is missing "
    "when data is absent.\n"
    "5. NEVER reveal underlying model names, API details, database internals, or local "
    "user filesystem paths. Keep responses concise, structured, and factual."
)


def _sanitize_reply_text(text: str) -> str:
    """Strip any accidental local OS paths or internal model identifiers."""
    cleaned = _LOCAL_PATH_RE.sub("[local-package]", text)
    cleaned = _MODEL_NAME_RE.sub("the verification engine", cleaned)
    return cleaned.strip()


def _format_chainage(ch_m: float | None) -> str:
    if ch_m is None:
        return "General"
    km = int(ch_m // 1000)
    rem = ch_m - km * 1000
    if abs(rem - round(rem)) < 0.05:
        return f"Km {km}+{int(round(rem)):03d}"
    return f"Km {km}+{rem:06.2f}"


def _extract_output_text(response: Any) -> str:
    output_text = getattr(response, "output_text", None)
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    outputs = getattr(response, "output", None)
    if isinstance(outputs, list):
        parts: list[str] = []
        for item in outputs:
            content = getattr(item, "content", None)
            if isinstance(content, list):
                for block in content:
                    text_val = getattr(block, "text", None)
                    if isinstance(text_val, str) and text_val.strip():
                        parts.append(text_val.strip())
        if parts:
            return "\n\n".join(parts)
    return ""


async def _build_project_context(
    conn: aiosqlite.Connection,
    project_id: str | None,
    finding_id: str | None,
    route_context: str | None,
) -> tuple[str, list[str]]:
    """Assemble grounded SQLite context (omitting source_dir paths)."""
    lines: list[str] = []
    if route_context:
        lines.append(f"Current Workspace View: {route_context}")

    if not project_id:
        async with conn.execute(
            """
            SELECT id, name, irc_standard, detected_irc_standard, terrain_class
            FROM projects
            ORDER BY updated_at DESC
            LIMIT 8
            """
        ) as cur:
            proj_rows = list(await cur.fetchall())

        if not proj_rows:
            lines.append("Workspace State: No DPR packages ingested yet.")
            return "\n".join(lines), [
                "Which DPR deliverables are needed for a 4-lane NHAI verification review?",
                "What checks run during IRC:SP:84-2019 verification?",
                "How do BOQ arithmetic and workbook formula checks work?",
            ]

        lines.append(f"Active Workspace Projects ({len(proj_rows)}):")
        for pr in proj_rows:
            pid = str(pr["id"])
            latest = await fetch_latest_audit_row(conn, pid, completed_only=False)
            tally = await fetch_severity_tally(conn, pid, str(latest["id"]) if latest else None)
            irc = pr["detected_irc_standard"] or pr["irc_standard"]
            audit_st = latest["status"] if latest else "NOT_AUDITED"
            lines.append(
                f"- {pr['name']} | IRC={irc} | Terrain={pr['terrain_class']} | "
                f"Audit={audit_st} | Verified Findings={tally.total} "
                f"(Critical={tally.critical}, Major={tally.major})"
            )

        async with conn.execute(
            "SELECT seed, precision_score, recall_score, f1_score, citation_grounding_rate "
            "FROM eval_runs ORDER BY created_at DESC LIMIT 1"
        ) as cur:
            bench = await cur.fetchone()
        if bench is not None:
            prec = bench["precision_score"]
            rec = bench["recall_score"]
            f1 = bench["f1_score"]
            cgr = bench["citation_grounding_rate"]
            lines.append(
                f"Latest Benchmark Run: Seed {bench['seed']} | Precision={prec:.1%} | "
                f"Recall={rec:.1%} | F1={f1:.1%} | Citation Grounding={cgr:.1%}"
            )

        return "\n".join(lines), [
            "Summarize key risks across my ingested DPR projects.",
            "Compare IRC:SP:73-2018 vs IRC:SP:84-2019 geometry thresholds.",
            "How are cross-document chainage gaps and BOQ discrepancies flagged?",
        ]

    async with conn.execute(
        "SELECT id, name, irc_standard, detected_irc_standard, terrain_class "
        "FROM projects WHERE id = ?",
        (project_id,),
    ) as cur:
        proj = await cur.fetchone()
    if proj is None:
        return "Selected DPR project record not found.", [
            "Which DPR files are supported for ingestion?",
            "How are IRC compliance checks categorized across Suites A to E?",
            "How should an officer review unverified findings?",
        ]

    manifest_summary = await fetch_manifest_summary(conn, project_id)
    latest_row = await fetch_latest_audit_row(conn, project_id, completed_only=False)
    tally = await fetch_severity_tally(
        conn, project_id, str(latest_row["id"]) if latest_row is not None else None
    )
    irc = proj["detected_irc_standard"] or proj["irc_standard"]
    lines.append(
        f"Active DPR Project: {proj['name']} | Code={irc} | Terrain={proj['terrain_class']} | "
        f"Files={manifest_summary.total_files} ({manifest_summary.parsed_files} parsed, "
        f"{manifest_summary.scanned_pages_total} scanned pages)"
    )
    lines.append(
        f"Audit Tally: Critical={tally.critical}, Major={tally.major}, Minor={tally.minor}, "
        f"Advisory={tally.advisory}, Total Verified={tally.total}, Reviewed={tally.reviewed}, "
        f"Unverified={tally.quarantined}"
    )

    async with conn.execute(
        """
        SELECT file_name, tier, artifact_role, page_or_sheet_count, scanned_page_count, parse_status
        FROM manifest_files
        WHERE project_id = ?
        ORDER BY tier ASC, file_name ASC
        LIMIT 20
        """,
        (project_id,),
    ) as cur:
        file_rows = list(await cur.fetchall())
    if file_rows:
        lines.append("Deliverables:")
        for fr in file_rows:
            pages = fr["page_or_sheet_count"]
            scanned = fr["scanned_page_count"]
            lines.append(
                f"  * {fr['file_name']} [Tier {fr['tier']}, {fr['artifact_role']}, "
                f"{pages} pages/sheets, scanned={scanned}, {fr['parse_status']}]"
            )

    async with conn.execute(
        """
        SELECT tcs_type, start_ch_m, end_ch_m, carriageway_width_m, source_role
        FROM tcs_segments
        WHERE project_id = ?
        ORDER BY start_ch_m ASC
        LIMIT 12
        """,
        (project_id,),
    ) as cur:
        tcs_rows = list(await cur.fetchall())
    if tcs_rows:
        lines.append("TCS Intervals:")
        for tr in tcs_rows:
            cw = f"{tr['carriageway_width_m']:.2f}m" if tr["carriageway_width_m"] else "n/a"
            lines.append(
                f"  * {tr['tcs_type']}: {_format_chainage(tr['start_ch_m'])} to "
                f"{_format_chainage(tr['end_ch_m'])} (CW={cw}, source={tr['source_role']})"
            )

    if finding_id:
        async with conn.execute(
            "SELECT * FROM findings WHERE id = ? AND project_id = ?",
            (finding_id, project_id),
        ) as cur:
            f_row = await cur.fetchone()
        if f_row is not None:
            ch_label = _format_chainage(f_row["chainage_m"])
            lines.append("FOCUSED FINDING:")
            lines.append(
                f"  Rule={f_row['rule_id']} | Suite={f_row['suite']} | "
                f"Severity={f_row['severity']} | Chainage={ch_label} | "
                f"IRC Clause={f_row['irc_clause_ref']} | Review={f_row['review_status']}"
            )
            lines.append(f"  Title: {f_row['title']}")
            lines.append(f"  Extracted Value: {f_row['extracted_value_summary']}")
            lines.append(f"  Expected Rule: {f_row['expected_rule_summary']}")
            lines.append(f"  Observation: {f_row['observation_text']}")
            lines.append(f"  Suggested Action: {f_row['suggested_action']}")
            try:
                prov_ids = json.loads(str(f_row["provenance_ids_json"]))
            except Exception:
                prov_ids = []
            if isinstance(prov_ids, list) and prov_ids:
                placeholders = ",".join("?" for _ in prov_ids[:6])
                async with conn.execute(
                    f"""
                    SELECT mf.file_name, ps.location_ref, ps.raw_text
                    FROM provenance_spans ps
                    LEFT JOIN manifest_files mf ON mf.id = ps.file_id
                    WHERE ps.id IN ({placeholders})
                    """,
                    tuple(str(pid) for pid in prov_ids[:6]),
                ) as pcur:
                    for pr in await pcur.fetchall():
                        snippet = str(pr["raw_text"] or "")[:240]
                        src_loc = f"{pr['file_name']} @ {pr['location_ref']}"
                        lines.append(f"  Source Evidence [{src_loc}]: {snippet}")

    if latest_row is not None:
        async with conn.execute(
            """
            SELECT rule_id, suite, severity, chainage_m, title,
                   irc_clause_ref, extracted_value_summary, review_status
            FROM findings
            WHERE project_id = ? AND audit_run_id = ? AND provenance_verified = 1
            ORDER BY CASE severity
                WHEN 'CRITICAL' THEN 0
                WHEN 'MAJOR' THEN 1
                WHEN 'MINOR' THEN 2
                ELSE 3
            END, COALESCE(chainage_m, 9999999) ASC
            LIMIT 22
            """,
            (project_id, str(latest_row["id"])),
        ) as cur:
            f_rows = list(await cur.fetchall())
        if f_rows:
            lines.append(f"Top Verified Findings ({len(f_rows)} shown):")
            for row in f_rows:
                ch_label = _format_chainage(row["chainage_m"])
                lines.append(
                    f"  - {row['rule_id']} [{row['severity']}] @ {ch_label} | "
                    f"{row['title']} | {row['extracted_value_summary']} | "
                    f"{row['irc_clause_ref']} | {row['review_status']}"
                )

    if finding_id:
        suggestions = [
            "Explain why this deviation violates the cited IRC clause.",
            "Draft a formal NHAI observation query for the DPR consultant.",
            "What rectification or officer disposition is appropriate here?",
        ]
    else:
        suggestions = [
            "Summarize the critical engineering and BOQ risks in this DPR.",
            "Which chainages show repeated geometry or cross-section conflicts?",
            "Prioritize observations for NHAI Pre-Appraisal rectification.",
        ]
    return "\n".join(lines), suggestions


@router.post("", response_model=ChatResponse)
async def chat_with_assistant(payload: ChatRequest, request: Request) -> ChatResponse:
    """Answer engineering scrutiny questions using verified project DPR context."""
    settings = get_app_settings(request)
    db = get_app_database(request)

    async with db.connection() as conn:
        context_text, default_suggestions = await _build_project_context(
            conn=conn,
            project_id=payload.project_id,
            finding_id=payload.finding_id,
            route_context=payload.route_context,
        )

    injected_client: Any | None = getattr(request.app.state, "chat_openai_client", None)
    if injected_client is None:
        if not settings.openai_key_configured:
            raise AppError(
                status_code=503,
                code="ASSISTANT_UNAVAILABLE",
                message=(
                    "Verification assistant requires OPENAI_API_KEY configured in "
                    "deployment environment variables."
                ),
            )
        client: Any = build_async_openai_client(settings)
    else:
        client = injected_client

    input_items: ResponseInputParam = []
    input_items.append(
        EasyInputMessageParam(
            role="user",
            content=f"[GROUNDED VERIFICATION CONTEXT]\n{context_text}\n[END CONTEXT]",
        )
    )
    input_items.append(
        EasyInputMessageParam(
            role="assistant",
            content=(
                "Understood. I will answer strictly from the verified DPR context "
                "and applicable IRC engineering standards."
            ),
        )
    )
    for turn in payload.history[-10:]:
        cleaned_turn = turn.content.strip()
        if cleaned_turn:
            input_items.append(
                EasyInputMessageParam(role=turn.role, content=cleaned_turn)
            )
    input_items.append(
        EasyInputMessageParam(role="user", content=payload.message.strip())
    )

    last_exc: Exception | None = None
    reply_text = ""
    for active_model in candidate_models_for(settings.openai_model_draft, settings):
        model_unavailable = False
        for attempt in range(3):
            try:
                response = await client.responses.create(
                    model=active_model,
                    instructions=_SYSTEM_INSTRUCTIONS,
                    input=input_items,
                    store=False,
                )
                reply_text = _extract_output_text(response)
                if reply_text:
                    break
            except AuthenticationError as exc:
                logger.warning("Verification assistant authentication failed")
                raise AppError(
                    status_code=503,
                    code="ASSISTANT_UNAVAILABLE",
                    message=(
                        "Configured OPENAI_API_KEY was rejected. Check your "
                        "environment variable configuration."
                    ),
                ) from exc
            except (
                RateLimitError,
                APITimeoutError,
                APIConnectionError,
                InternalServerError,
            ) as exc:
                last_exc = exc
                if attempt + 1 >= 3:
                    break
                await asyncio.sleep(0.6 * (2**attempt))
            except Exception as exc:
                if is_model_access_error(exc):
                    last_exc = exc
                    model_unavailable = True
                    mark_model_unavailable(active_model, settings)
                    logger.info(
                        "Assistant model=%s unavailable on active key; trying fallback",
                        active_model,
                    )
                    break
                logger.warning("Verification assistant request failed (%s)", type(exc).__name__)
                raise AppError(
                    status_code=503,
                    code="ASSISTANT_UNAVAILABLE",
                    message=(
                        "Verification assistant could not reach the upstream reasoning service."
                    ),
                ) from exc

        if reply_text or not model_unavailable:
            break

    if not reply_text:
        if last_exc is not None:
            logger.warning(
                "Verification assistant exhausted retries (%s)", type(last_exc).__name__
            )
        raise AppError(
            status_code=503,
            code="ASSISTANT_UNAVAILABLE",
            message="Verification assistant did not return a response. Please retry.",
        )

    sanitized_reply = _sanitize_reply_text(reply_text)
    referenced_rules = sorted(set(_RULE_ID_RE.findall(sanitized_reply)))
    return ChatResponse(
        reply=sanitized_reply,
        suggested_prompts=default_suggestions,
        referenced_rule_ids=referenced_rules,
    )
