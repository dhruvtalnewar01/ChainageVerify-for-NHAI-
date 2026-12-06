"""Benchmark listing and deterministic fault-injection runner routes."""

from __future__ import annotations

import csv
import io
import json
from typing import Literal

import aiosqlite
from fastapi import APIRouter, Query, Request, Response, status

from backend.eval.run_benchmark import run_benchmark_for_project
from backend.models.api import (
    BenchmarkBaselineComparisonDTO,
    BenchmarkCategoryBreakdownDTO,
    BenchmarkRunListResponse,
    BenchmarkRunRequest,
    BenchmarkRunSummaryDTO,
    BenchmarkTriggerResponse,
)
from backend.routes._helpers import AppError, get_app_database, get_app_settings
from backend.routes.audits import _build_llm_client

router = APIRouter(prefix="/api/v1/benchmarks", tags=["benchmarks"])


def _row_to_benchmark_summary(r: aiosqlite.Row) -> BenchmarkRunSummaryDTO:
    """Map an ``eval_runs`` SQLite row into ``BenchmarkRunSummaryDTO``."""
    raw_breakdown = json.loads(str(r["category_breakdown_json"]))
    parsed_breakdown = {k: BenchmarkCategoryBreakdownDTO(**v) for k, v in raw_breakdown.items()}

    parsed_baseline: BenchmarkBaselineComparisonDTO | None = None
    if "baseline_comparison_json" in r.keys() and r["baseline_comparison_json"] is not None:
        raw_baseline = json.loads(str(r["baseline_comparison_json"]))
        if isinstance(raw_baseline, dict):
            parsed_baseline = BenchmarkBaselineComparisonDTO(**raw_baseline)

    return BenchmarkRunSummaryDTO(
        id=str(r["id"]),
        project_id=str(r["project_id"]),
        seed=int(r["seed"]),
        injected_faults=int(r["injected_faults"]),
        negative_controls=int(r["negative_controls"]),
        precision_score=float(r["precision_score"]),
        recall_score=float(r["recall_score"]),
        f1_score=float(r["f1_score"]),
        false_positive_rate=float(r["false_positive_rate"]),
        citation_grounding_rate=float(r["citation_grounding_rate"]),
        category_breakdown=parsed_breakdown,
        baseline_comparison=parsed_baseline,
        created_at=str(r["created_at"]),
    )


@router.get("", response_model=BenchmarkRunListResponse)
async def list_benchmarks(request: Request) -> BenchmarkRunListResponse:
    """Return executed ``eval_runs`` ordered by creation timestamp descending."""
    db = get_app_database(request)
    async with db.connection() as conn:
        async with conn.execute("SELECT * FROM eval_runs ORDER BY created_at DESC") as cur:
            rows = await cur.fetchall()

    deduped_rows: list[aiosqlite.Row] = []
    seen_pairs: set[tuple[str, int]] = set()
    for r in rows:
        pair = (str(r["project_id"]), int(r["seed"]))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        deduped_rows.append(r)

    return BenchmarkRunListResponse(runs=[_row_to_benchmark_summary(r) for r in deduped_rows])


@router.post(
    "/run",
    response_model=BenchmarkTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_benchmark(
    payload: BenchmarkRunRequest,
    request: Request,
) -> BenchmarkTriggerResponse:
    """Execute deterministic 50-fault + 10-clean benchmark against a baseline-extracted project."""
    db = get_app_database(request)
    async with db.connection() as conn:
        async with conn.execute(
            "SELECT id FROM projects WHERE id = ?",
            (payload.project_id,),
        ) as cur:
            if await cur.fetchone() is None:
                raise AppError(
                    404,
                    "PROJECT_NOT_FOUND",
                    f"Project '{payload.project_id}' has no baseline extraction or was not found.",
                )

        async with conn.execute(
            "SELECT COUNT(*) AS cnt FROM provenance_spans WHERE project_id = ?",
            (payload.project_id,),
        ) as cur:
            span_row = await cur.fetchone()
        async with conn.execute(
            "SELECT COUNT(*) AS cnt FROM audit_runs WHERE project_id = ? AND status = 'COMPLETED'",
            (payload.project_id,),
        ) as cur:
            run_row = await cur.fetchone()

        has_baseline = (int(span_row["cnt"]) if span_row is not None else 0) > 0 or (
            int(run_row["cnt"]) if run_row is not None else 0
        ) > 0
        if not has_baseline:
            raise AppError(
                404,
                "NO_BASELINE_EXTRACTION",
                f"Project '{payload.project_id}' has no baseline extraction. Run an audit first.",
            )

        cfg = get_app_settings(request)
        llm_client = _build_llm_client(request, cfg)
        result = await run_benchmark_for_project(
            conn=conn,
            project_id=payload.project_id,
            seed=payload.seed,
            llm_client=llm_client,
            settings=cfg,
        )

    return BenchmarkTriggerResponse(benchmark_run_id=result.id)


@router.get("/{run_id}/export")
async def export_benchmark(
    run_id: str,
    request: Request,
    format: Literal["json", "csv"] = Query("json"),
) -> Response:
    """Export an ``eval_runs`` benchmark record (including baseline comparison) as JSON or CSV."""
    db = get_app_database(request)
    async with db.connection() as conn:
        async with conn.execute("SELECT * FROM eval_runs WHERE id = ?", (run_id,)) as cur:
            row = await cur.fetchone()

    if row is None:
        raise AppError(404, "RUN_NOT_FOUND", f"Benchmark run '{run_id}' not found.")

    summary = _row_to_benchmark_summary(row)

    if format == "json":
        return Response(
            content=summary.model_dump_json(indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="benchmark_{run_id}.json"'
            },
        )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "section",
            "name",
            "run_id",
            "project_id",
            "seed",
            "precision",
            "recall",
            "f1",
            "false_positive_rate",
            "citation_grounding_rate",
            "injected_or_detected",
            "false_positives",
            "missed_or_controls",
            "model",
            "sample_size",
            "evaluation_scope",
            "methodology_note",
            "description",
            "created_at",
        ]
    )
    writer.writerow(
        [
            "OVERALL",
            "ChainageVerify",
            summary.id,
            summary.project_id,
            summary.seed,
            summary.precision_score,
            summary.recall_score,
            summary.f1_score,
            summary.false_positive_rate,
            summary.citation_grounding_rate,
            summary.injected_faults,
            "",
            summary.negative_controls,
            "",
            summary.injected_faults + summary.negative_controls,
            "",
            "",
            "",
            summary.created_at,
        ]
    )
    for suite_key, suite_metrics in summary.category_breakdown.items():
        writer.writerow(
            [
                "SUITE",
                suite_key,
                summary.id,
                summary.project_id,
                summary.seed,
                suite_metrics.precision,
                suite_metrics.recall,
                suite_metrics.f1,
                "",
                "",
                suite_metrics.detected,
                suite_metrics.false_positives,
                suite_metrics.injected,
                "",
                suite_metrics.injected,
                "",
                "",
                "",
                summary.created_at,
            ]
        )
    if summary.baseline_comparison is not None:
        for method in (
            summary.baseline_comparison.chainageverify,
            summary.baseline_comparison.naive_llm_baseline,
        ):
            writer.writerow(
                [
                    "COMPARISON",
                    method.name,
                    summary.id,
                    summary.project_id,
                    summary.seed,
                    method.precision_score,
                    method.recall_score,
                    method.f1_score,
                    method.false_positive_rate,
                    method.citation_grounding_rate,
                    method.detected_faults,
                    method.false_positives,
                    method.missed_faults,
                    method.model or "",
                    method.sample_size if method.sample_size is not None else "",
                    method.evaluation_scope or "",
                    method.methodology_note or "",
                    method.description or "",
                    summary.created_at,
                ]
            )

    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="benchmark_{run_id}.csv"'
        },
    )
