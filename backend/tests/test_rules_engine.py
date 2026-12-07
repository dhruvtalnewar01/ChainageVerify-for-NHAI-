"""Tests for verification Suites A-E, LLM client/cache, Provenance Gate, Eval, and Exports."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiosqlite
import httpx2
import openpyxl  # type: ignore[import-untyped]
import pytest
from openai import RateLimitError
from PIL import Image

from backend.config import Settings
from backend.db.database import Database, init_db
from backend.eval.fault_injector import generate_fault_injection_suite
from backend.eval.run_benchmark import (
    NaiveLlmAuditOutput,
    NaiveLlmFindingItem,
    evaluate_naive_baseline,
    run_benchmark_for_project,
)
from backend.export.pdf_exporter import (
    _resolve_crop_label,
    export_findings_pdf,
    resolve_pdf_page_num,
)
from backend.export.xlsx_exporter import export_findings_xlsx
from backend.ingest.pdf_streamer import PdfPageContent
from backend.llm.cache import count_cached_responses
from backend.llm.client import LlmClient
from backend.llm.drafter import ProvenanceSpanRow, draft_and_gate_findings, evaluate_provenance_gate
from backend.llm.extractors import (
    MAX_PAGES_PER_LLM_CHUNK,
    _chunk_pages_for_llm,
    extract_pavement_designs_deterministic,
    extract_schedule_b_pavement_deterministic,
    extract_schedule_d_deterministic,
    extract_structures_deterministic,
    extract_tcs_deterministic,
    normalize_tcs_code,
)
from backend.models.extraction import (
    DraftedObservation,
    ScheduleDParamsExtraction,
    TcsPlateDimensionExtraction,
    TcsSegmentItem,
)
from backend.rules.engine import run_verification_bundle
from backend.rules.models import (
    AuditFindingCandidate,
    BoqItemRecord,
    ChainageMappingRecord,
    CurveRecord,
    PavementDesignRecord,
    ScheduleDConflictRecord,
    SpeedDeviationZoneRecord,
    StructureRecord,
    SummaryKpiRecord,
    TcsSegmentRecord,
    TrafficSurveyRecord,
    VerificationBundle,
    clean_export_text,
    load_irc_catalog,
)
from backend.rules.suite_geometry import _compute_required_transition_m


def test_suite_a_chainage_checks() -> None:
    clean_bundle = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_84_2019",
        terrain_class="PLAIN_ROLLING",
        tcs_segments=(
            TcsSegmentRecord(
                "1", "TCS_SCHEDULE", "design", 0.0, 10000.0, 10000.0,
                "TCS-1", 7.5, 1.5, 2.0, "sp1",
            ),
            TcsSegmentRecord(
                "2", "TCS_SCHEDULE", "design", 10000.0, 20000.0, 10000.0,
                "TCS-2", 7.5, 1.5, 2.0, "sp2",
            ),
        ),
        alignment_geodesic_length_m=20020.0,
        alignment_provenance_id="sp_kmz",
        summary_kpis=(
            SummaryKpiRecord(
                "k1", "APPRAISAL_PPT", 20000.0,
                None, None, None, None, None, None, None, None, None, "sp_ppt",
            ),
        ),
    )
    assert run_verification_bundle(clean_bundle) == []

    faulty = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_84_2019",
        terrain_class="PLAIN_ROLLING",
        tcs_segments=(
            TcsSegmentRecord(
                "1", "TCS_SCHEDULE", "design", 0.0, 10000.0, 10000.0,
                "TCS-1", 6.0, 1.0, 2.0, "sp1",
            ),
            TcsSegmentRecord(
                "2", "TCS_SCHEDULE", "design", 10250.0, 15000.0, 4750.0,
                "TCS-2", 7.5, 1.5, 2.0, "sp2",
            ),
            TcsSegmentRecord(
                "3", "TCS_SCHEDULE", "design", 14800.0, 18000.0, 3200.0,
                "TCS-3", 7.5, 1.5, 2.0, "sp3",
            ),
            TcsSegmentRecord(
                "4", "TCS_SCHEDULE", "design", 19000.0, 18500.0, 500.0,
                "TCS-4", 7.5, 1.5, 2.0, "sp4",
            ),
        ),
        alignment_geodesic_length_m=21500.0,
        alignment_provenance_id="sp_kmz",
    )
    res = run_verification_bundle(faulty)
    rule_ids = {f.rule_id for f in res}
    assert {"CHN-001", "CHN-002", "CHN-003", "CHN-004", "CHN-005"}.issubset(rule_ids)


def test_suite_b_geometry_checks() -> None:
    clean_bundle = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_73_2018",
        terrain_class="PLAIN_ROLLING",
        curves=(
            CurveRecord(
                "c1", "HC-1", "design", 5000.0, 4850.0, 5150.0,
                1200.0, 20.0, 65.0, 5.0, 0.0, 100.0, "sp1",
            ),
        ),
    )
    assert run_verification_bundle(clean_bundle) == []

    faulty = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_73_2018",
        terrain_class="PLAIN_ROLLING",
        curves=(
            CurveRecord(
                "c1", "HC-1", "design", 5000.0, 4850.0, 5150.0,
                220.0, 30.0, 25.0, 8.5, 0.0, 70.0, "sp1",
            ),
        ),
    )
    res = run_verification_bundle(faulty)
    rule_ids = {f.rule_id for f in res}
    assert {"GEO-001", "GEO-002", "GEO-003", "GEO-004", "GEO-005"}.issubset(rule_ids)


def test_suite_c_reconcile_checks() -> None:
    clean_bundle = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_84_2019",
        structures=(
            StructureRecord(
                "s1", "SCHEDULE_A", "MINOR_BRIDGE", "existing", 10000.0,
                "2x15m", None, None, "Widening", "sp_a1",
            ),
            StructureRecord(
                "s2", "SCHEDULE_B", "MINOR_BRIDGE", "design", 9400.0,
                "2x15m", None, None, "Widening", "sp_b1",
            ),
            StructureRecord(
                "s3", "SCHEDULE_B", "VUP", "design", 12000.0,
                "1x20m", 5.6, None, "New", "sp_b2",
            ),
        ),
        chainage_mapping=(
            ChainageMappingRecord(0.0, 0.0, None),
            ChainageMappingRecord(10000.0, 9400.0, None),
        ),
        summary_kpis=(
            SummaryKpiRecord(
                "k1", "APPRAISAL_PPT", None, None, None, 1, None,
                1, None, None, None, None, "sp_ppt",
            ),
        ),
    )
    assert run_verification_bundle(clean_bundle) == []

    faulty = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_84_2019",
        structures=(
            StructureRecord(
                "s1", "SCHEDULE_A", "MAJOR_BRIDGE", "existing", 15000.0,
                "4x30m", None, None, "Retain", "sp_a1",
            ),
            StructureRecord(
                "s2", "SCHEDULE_B", "MINOR_BRIDGE", "design", 9400.0,
                "2x15m", None, None, "Widening", "sp_b1",
            ),
            StructureRecord(
                "s3", "SCHEDULE_B", "VUP", "design", 12000.0,
                "1x20m", 4.6, None, "New", "sp_b2",
            ),
        ),
        summary_kpis=(
            SummaryKpiRecord(
                "k1", "APPRAISAL_PPT", None, None, None, 3, None,
                2, None, None, None, None, "sp_ppt",
            ),
        ),
    )
    res = run_verification_bundle(faulty)
    rule_ids = {f.rule_id for f in res}
    assert {"REC-001", "REC-002", "REC-003"}.issubset(rule_ids)


def test_suite_d_pavement_checks() -> None:
    clean_bundle = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_84_2019",
        traffic_surveys=(
            TrafficSurveyRecord("t1", 20.0, 8.0, 50.0, 50.0, 6.0, "4-Lane", "sp_tr"),
        ),
        pavement_designs=(
            PavementDesignRecord(
                "pv1", "PAVEMENT_DESIGN", "FLEXIBLE", "unspecified", None, None,
                20.0, 50.0, 45.0, 110.0, 250.0, 200.0, None, None, "sp_pv",
            ),
            PavementDesignRecord(
                "pv2", "TCS_SCHEDULE", "FLEXIBLE", "design", 0.0, 10000.0,
                None, None, 45.0, 110.0, 250.0, 200.0, None, None, "sp_tcs",
            ),
        ),
        boq_items=(
            BoqItemRecord(
                "b1", "Bill-01", 2, "1.1", "Granular Sub Base (GSB)",
                "granular sub base gsb", "Cum", 100.0, 1000.0, 100000.0, "=D2*E2", 0, "sp_b1",
            ),
            BoqItemRecord(
                "b2", "Bill-01", 3, "1.2", "Wet Mix Macadam (WMM)",
                "wet mix macadam wmm", "Cum", 100.0, 1500.0, 150000.0, "=D3*E3", 0, "sp_b2",
            ),
            BoqItemRecord(
                "b3", "Bill-01", 4, "1.3", "Dense Bituminous Macadam (DBM)",
                "dense bituminous macadam dbm", "Cum", 100.0, 5000.0, 500000.0,
                "=D4*E4", 0, "sp_b3",
            ),
            BoqItemRecord(
                "b4", "Bill-01", 5, "1.4", "Bituminous Concrete (BC)",
                "bituminous concrete bc", "Cum", 50.0, 8000.0, 400000.0, "=D5*E5", 0, "sp_b4",
            ),
        ),
    )
    assert run_verification_bundle(clean_bundle) == []

    faulty = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_84_2019",
        traffic_surveys=(
            TrafficSurveyRecord("t1", 20.0, 8.0, 60.0, 60.0, 6.0, "4-Lane", "sp_tr"),
        ),
        pavement_designs=(
            PavementDesignRecord(
                "pv1", "PAVEMENT_DESIGN", "FLEXIBLE", "unspecified", None, None,
                12.0, 40.0, 45.0, 75.0, 250.0, 200.0, None, None, "sp_pv",
            ),
            PavementDesignRecord(
                "pv2", "TCS_SCHEDULE", "FLEXIBLE", "design", 0.0, 10000.0,
                None, None, 30.0, 75.0, 250.0, 200.0, None, None, "sp_tcs",
            ),
        ),
        boq_items=(
            BoqItemRecord(
                "b1", "Bill-01", 2, "1.1", "Granular Sub Base (GSB)",
                "granular sub base gsb", "Cum", 100.0, 1000.0, 100000.0, "=D2*E2", 0, "sp_b1",
            ),
        ),
    )
    res = run_verification_bundle(faulty)
    rule_ids = {f.rule_id for f in res}
    assert {"PAV-001", "PAV-002", "PAV-003", "PAV-004", "PAV-005"}.issubset(rule_ids)


def test_suite_e_boq_checks() -> None:
    faulty = VerificationBundle(
        project_id="p1",
        irc_standard="IRC_SP_84_2019",
        boq_items=(
            BoqItemRecord(
                "b1", "Bill-01", 4, "1.01", "Granular Sub Base (GSB)",
                "granular sub base gsb", "RM", 1000.0, 1200.0, 950000.0, "=D4*E4", 0, "sp1",
            ),
            BoqItemRecord(
                "b2", "Bill-01", 5, "1.02", "Wet Mix Macadam (WMM)",
                "wet mix macadam wmm", "Cum", 100.0, 1500.0, 150000.0, "=D5*E5", 0, "sp2",
            ),
            BoqItemRecord(
                "b2_dup", "Bill-01", 6, "1.03", "Wet Mix Macadam (WMM)",
                "wet mix macadam wmm", "Cum", 50.0, 1500.0, 75000.0, "=D6*E6", 0, "sp2b",
            ),
            BoqItemRecord(
                "bsub", "Bill-01", 7, None, "Sub-Total Bill 01",
                "sub total bill 01", None, None, None, 1999999.0, "=SUM(F4:F5)", 1, "sp3",
            ),
            BoqItemRecord(
                "bgrand", "Bill-01", 8, None, "Grand Total",
                "grand total", None, None, None, 3000000.0, "=SUM(F4:F7)", 1, "sp4",
            ),
            BoqItemRecord(
                "bdup", "Bill-02", 4, "2.01", "Wet Mix Macadam (WMM)",
                "wet mix macadam wmm", "SQM", 100.0, 1500.0, 150000.0, "=D4*E4", 0, "sp5",
            ),
        ),
    )
    res = run_verification_bundle(faulty)
    rule_ids = {f.rule_id for f in res}
    assert {"BOQ-001", "BOQ-002", "BOQ-003", "BOQ-003B", "BOQ-004", "BOQ-006"}.issubset(rule_ids)


async def test_llm_client_store_false_retry_and_cache(tmp_path: Path) -> None:
    db_path = tmp_path / "llm.db"
    db = await init_db(db_path)

    call_log: list[dict[str, Any]] = []

    class _FakeResponses:
        def __init__(self) -> None:
            self.attempts = 0

        async def parse(self, **kwargs: Any) -> Any:
            call_log.append(kwargs)
            self.attempts += 1
            if self.attempts == 1:
                req = httpx2.Request("POST", "https://api.openai.com/v1/responses")
                resp = httpx2.Response(429, request=req)
                raise RateLimitError("Rate limit hit", response=resp, body=None)
            parsed = ScheduleDParamsExtraction(
                detected_irc_standard="IRC_SP_84_2019",
                terrain_class="PLAIN_ROLLING",
                design_speed_kmph=100.0,
                total_length_km=46.21,
                source_location="Page 1",
                raw_text="IRC:SP:84-2019 4-lane design speed 100 kmph",
            )
            usage = SimpleNamespace(input_tokens=120, output_tokens=45)
            return SimpleNamespace(output_parsed=parsed, usage=usage)

    fake_openai = SimpleNamespace(responses=_FakeResponses())
    cfg = Settings(data_dir=tmp_path / "data", sqlite_db_path=db_path)
    client = LlmClient(settings=cfg, openai_client=fake_openai, max_retries=3, base_backoff_s=0.01)

    async with db.connection() as conn:
        res1 = await client.parse_text_structured(
            model="gpt-6-luna",
            instructions="Extract Schedule D",
            prompt="IRC:SP:84-2019",
            text_format=ScheduleDParamsExtraction,
            conn=conn,
        )
        assert res1 is not None
        assert res1.detected_irc_standard == "IRC_SP_84_2019"
        assert client.tracker.api_calls == 1
        assert client.tracker.tokens_in == 120
        assert client.tracker.tokens_out == 45
        assert client.tracker.estimated_cost_usd > 0.0
        assert len(call_log) == 2
        assert call_log[0]["store"] is False
        assert "temperature" not in call_log[0]

        # Second identical call must hit SQLite SHA-256 cache without hitting OpenAI again
        res2 = await client.parse_text_structured(
            model="gpt-6-luna",
            instructions="Extract Schedule D",
            prompt="IRC:SP:84-2019",
            text_format=ScheduleDParamsExtraction,
            conn=conn,
        )
        assert res2 is not None
        assert res2.total_length_km == pytest.approx(46.21)
        assert client.tracker.cache_hits == 1
        assert client.tracker.api_calls == 1
        assert len(call_log) == 2
        assert await count_cached_responses(conn) == 1


def test_provenance_gate_containment_and_hallucination_rejection() -> None:
    spans = {
        "sp-1": ProvenanceSpanRow(
            id="sp-1",
            project_id="proj-1",
            file_id="f-curve",
            file_name="Curve_Report_R2.xlsx",
            location_ref="Horizontal Curves!4",
            page_num=None,
            sheet_name="Horizontal Curves",
            cell_ref="A4:I4",
            raw_text="HC-2 | 18+250 | R=280 | e=7.0%",
            numeric_value=280.0,
        )
    }
    cand = AuditFindingCandidate(
        rule_id="GEO-001",
        suite="GEOMETRY",
        severity="CRITICAL",
        title="Horizontal Radius Below Absolute Minimum (HC-2)",
        chainage_m=18250.0,
        extracted_value_summary="Radius R=280.0 m at V=100 kmph",
        expected_rule_summary="Absolute minimum R >= 360 m for 100 kmph",
        irc_clause_ref="IRC:SP:84-2019 Clause 2.9.2",
        default_observation_text="Curve HC-2 at Km 18+250 specifies R=280.0 m (< 360 m).",
        default_suggested_action="Increase radius to >= 360 m.",
        provenance_ids=("sp-1",),
        expected_span_tokens=("HC-2", "280"),
    )

    # 1. Grounded LLM draft passes cleanly
    good_draft = DraftedObservation(
        observation_summary=(
            "Curve HC-2 at Km 18+250 specifies R=280.0 m, below 360 m per "
            "IRC:SP:84-2019 Clause 2.9.2."
        ),
        suggested_compliance_action="Increase radius to at least 360 m.",
        cited_file_names=["Curve_Report_R2.xlsx"],
        cited_locations=["Horizontal Curves!4"],
        cited_numeric_values=["280.0", "360"],
    )
    ok_res = evaluate_provenance_gate(cand, "proj-1", spans, good_draft)
    assert ok_res.provenance_verified is True
    assert ok_res.llm_draft_accepted is True

    # 2. Hallucinated numeric value + uncited external file gets rejected and reverted
    hallucinated_draft = DraftedObservation(
        observation_summary="As per External_Audit.pdf, HC-2 has R=145.0 m instead of 360 m.",
        suggested_compliance_action="Increase radius to 500 m.",
        cited_file_names=["External_Audit.pdf"],
        cited_locations=["Page 99"],
        cited_numeric_values=["145.0", "500"],
    )
    rev_res = evaluate_provenance_gate(cand, "proj-1", spans, hallucinated_draft)
    assert rev_res.provenance_verified is True
    assert rev_res.llm_draft_accepted is False
    assert "External_Audit.pdf" not in rev_res.final_observation_text
    assert "280.0" in rev_res.final_observation_text

    # 3. Missing provenance ID -> quarantined (provenance_verified = False)
    missing_prov_cand = AuditFindingCandidate(
        rule_id=cand.rule_id,
        suite=cand.suite,
        severity=cand.severity,
        title=cand.title,
        chainage_m=cand.chainage_m,
        extracted_value_summary=cand.extracted_value_summary,
        expected_rule_summary=cand.expected_rule_summary,
        irc_clause_ref=cand.irc_clause_ref,
        default_observation_text=cand.default_observation_text,
        default_suggested_action=cand.default_suggested_action,
        provenance_ids=("non-existent-span",),
        expected_span_tokens=cand.expected_span_tokens,
    )
    q1 = evaluate_provenance_gate(missing_prov_cand, "proj-1", spans, None)
    assert q1.provenance_verified is False

    # 4. Failed span containment -> quarantined (provenance_verified = False)
    bad_tok_cand = AuditFindingCandidate(
        rule_id=cand.rule_id,
        suite=cand.suite,
        severity=cand.severity,
        title=cand.title,
        chainage_m=cand.chainage_m,
        extracted_value_summary=cand.extracted_value_summary,
        expected_rule_summary=cand.expected_rule_summary,
        irc_clause_ref=cand.irc_clause_ref,
        default_observation_text=cand.default_observation_text,
        default_suggested_action=cand.default_suggested_action,
        provenance_ids=("sp-1",),
        expected_span_tokens=("HC-99", "999"),
    )
    q2 = evaluate_provenance_gate(bad_tok_cand, "proj-1", spans, None)
    assert q2.provenance_verified is False


async def test_fault_injection_benchmark_and_exporters(tmp_path: Path) -> None:
    db_path = tmp_path / "bench.db"
    db = await init_db(db_path)
    proj_id = str(uuid.uuid4())
    now = "2026-12-05T00:00:00Z"

    async with db.connection() as conn:
        await conn.execute(
            """
            INSERT INTO projects (
                id, name, source_dir, irc_standard, detected_irc_standard,
                terrain_class, created_at, updated_at
            ) VALUES (?, 'NH-48 Test', ?, 'AUTO', 'IRC_SP_84_2019', 'PLAIN_ROLLING', ?, ?)
            """,
            (proj_id, str(tmp_path), now, now),
        )
        await conn.commit()

        bench = await run_benchmark_for_project(conn, project_id=proj_id, seed=42)
        assert bench.injected_faults == 50
        assert bench.negative_controls == 10
        assert bench.precision_score >= 0.95
        assert bench.recall_score >= 0.95
        assert bench.f1_score >= 0.95
        assert bench.false_positive_rate == pytest.approx(0.0)
        assert bench.citation_grounding_rate == pytest.approx(1.0)
        assert set(bench.category_breakdown.keys()) == {
            "CHAINAGE",
            "GEOMETRY",
            "RECONCILIATION",
            "PAVEMENT",
            "BOQ",
        }

        async with conn.execute(
            "SELECT COUNT(*) FROM eval_runs WHERE project_id = ?", (proj_id,)
        ) as cur:
            row = await cur.fetchone()
        assert row is not None and int(row[0]) == 1

    # Test XLSX & PDF exporters with verified + quarantined findings + embedded crop thumbnail
    crop_img = tmp_path / "crop_test.png"
    Image.new("RGB", (320, 180), color=(240, 245, 250)).save(crop_img)

    proj_dict = {
        "id": proj_id,
        "name": "NH-48 Test",
        "irc_standard": "AUTO",
        "detected_irc_standard": "IRC_SP_84_2019",
        "terrain_class": "PLAIN_ROLLING",
    }
    audit_dict = {
        "id": "run-1",
        "status": "COMPLETED",
        "completed_at": now,
        "api_tokens_in": 500,
        "api_tokens_out": 200,
        "estimated_cost_usd": 0.0025,
    }
    findings_list: list[dict[str, Any]] = [
        {
            "id": "f-1",
            "rule_id": "GEO-001",
            "suite": "GEOMETRY",
            "severity": "CRITICAL",
            "title": "Horizontal Radius Below Absolute Minimum",
            "chainage_m": 18250.0,
            "extracted_value_summary": "R=280 m",
            "expected_rule_summary": "R >= 360 m",
            "irc_clause_ref": "IRC:SP:84-2019 Clause 2.9.2",
            "observation_text": "Radius 280 m violates IRC minimum 360 m.",
            "suggested_action": "Increase radius to 360 m.",
            "provenance_ids_json": json.dumps(["sp-1"]),
            "provenance_verified": 1,
            "review_status": "ACCEPTED",
            "officer_name": "Chief Engineer",
            "officer_remark": "Confirmed with site team.",
            "reviewed_at": now,
        },
        {
            "id": "f-2",
            "rule_id": "BOQ-001",
            "suite": "BOQ",
            "severity": "MAJOR",
            "title": "Quarantined candidate",
            "chainage_m": None,
            "extracted_value_summary": "100 vs 200",
            "expected_rule_summary": "Match",
            "irc_clause_ref": "MoRTH",
            "observation_text": "Quarantined test.",
            "suggested_action": "Check.",
            "provenance_ids_json": "[]",
            "provenance_verified": 0,
            "review_status": "PENDING",
            "officer_name": None,
            "officer_remark": None,
            "reviewed_at": None,
        },
    ]
    prov_map = {
        "sp-1": {"id": "sp-1", "file_name": "Curve_Report.xlsx", "location_ref": "Sheet1!4"}
    }

    xlsx_bytes = export_findings_xlsx(
        proj_dict, audit_dict, findings_list, prov_map, include_unverified=False
    )
    assert len(xlsx_bytes) > 2000
    xlsx_path = tmp_path / "matrix.xlsx"
    xlsx_path.write_bytes(xlsx_bytes)
    wb = openpyxl.load_workbook(xlsx_path)
    try:
        assert wb.sheetnames == [
            "Executive Summary",
            "Verified Findings",
            "Quarantined Findings",
            "Officer Disposition Log",
        ]
        assert wb["Verified Findings"].max_row == 2
        assert wb["Verified Findings"]["M2"].value == "ACCEPTED"
        assert wb["Officer Disposition Log"]["G2"].value == "Chief Engineer"
    finally:
        wb.close()

    pdf_bytes = export_findings_pdf(
        proj_dict,
        audit_dict,
        findings_list,
        prov_map,
        crop_paths_by_finding={"f-1": [crop_img]},
        include_unverified=False,
    )
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 2500


async def test_llm_vision_and_drafter_pipeline_with_cache(tmp_path: Path) -> None:
    db_path = tmp_path / "vision_draft.db"
    db = await init_db(db_path)

    img_path = tmp_path / "tcs_plate.png"
    Image.new("RGB", (200, 120), color=(255, 255, 255)).save(img_path)
    img_bytes = img_path.read_bytes()

    captured_models: list[str] = []

    class _FakeResponses:
        async def parse(self, **kwargs: Any) -> Any:
            captured_models.append(str(kwargs["model"]))
            assert kwargs["store"] is False
            assert "temperature" not in kwargs
            fmt = kwargs["text_format"]
            usage = SimpleNamespace(input_tokens=90, output_tokens=30)
            if fmt is TcsPlateDimensionExtraction:
                parsed: Any = TcsPlateDimensionExtraction(
                    tcs_type="TCS-Plate-1",
                    chainage_range_raw="Km 0+000 to Km 5+000",
                    start_ch_m=0.0,
                    end_ch_m=5000.0,
                    carriageway_width_m=7.5,
                    segments=[
                        TcsSegmentItem(
                            chainage_system="design",
                            start_chainage_raw="Km 0+000",
                            end_chainage_raw="Km 5+000",
                            start_ch_m=0.0,
                            end_ch_m=5000.0,
                            tcs_type="TCS-Plate-1",
                            carriageway_width_m=7.5,
                            source_location="Page 1",
                            raw_text="TCS-Plate-1 Km 0+000 to Km 5+000 CW 7.5m",
                        )
                    ],
                    source_location="Page 1",
                    raw_text="TCS-Plate-1 Km 0+000 to Km 5+000 CW 7.5m",
                )
            else:
                parsed = DraftedObservation(
                    observation_summary="Curve HC-2 specifies R=280 m (< 360 m) at Km 18+250.",
                    suggested_compliance_action="Increase radius to >= 360 m.",
                    cited_file_names=["Curve_Report.xlsx"],
                    cited_locations=["Sheet1!4"],
                    cited_numeric_values=["280", "360"],
                )
            return SimpleNamespace(output_parsed=parsed, usage=usage)

    cfg = Settings(data_dir=tmp_path / "data", sqlite_db_path=db_path)
    llm = LlmClient(
        settings=cfg,
        openai_client=SimpleNamespace(responses=_FakeResponses()),
        base_backoff_s=0.01,
    )

    proj_id = str(uuid.uuid4())
    file_id = str(uuid.uuid4())
    span_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    now = "2026-12-05T00:00:00Z"

    async with db.connection() as conn:
        plate = await llm.parse_vision_structured(
            model=cfg.openai_model_vision,
            instructions="Extract TCS dimensions",
            prompt="Page 1",
            image_bytes=img_bytes,
            text_format=TcsPlateDimensionExtraction,
            conn=conn,
        )
        assert plate is not None
        assert plate.tcs_type == "TCS-Plate-1"
        assert len(plate.segments) == 1

        await conn.execute(
            "INSERT INTO projects (id, name, source_dir, irc_standard, created_at, updated_at) "
            "VALUES (?, 'Draft Test', ?, 'IRC_SP_84_2019', ?, ?)",
            (proj_id, str(tmp_path), now, now),
        )
        await conn.execute(
            "INSERT INTO manifest_files (id, project_id, rel_path, file_name, file_ext, "
            "file_size_bytes, sha256, tier, artifact_role) "
            "VALUES (?, ?, 'Curve_Report.xlsx', 'Curve_Report.xlsx', '.xlsx', "
            "100, 'abc', 1, 'CURVE_REPORT')",
            (file_id, proj_id),
        )
        await conn.execute(
            "INSERT INTO provenance_spans (id, project_id, file_id, location_ref, sheet_name, "
            "cell_ref, raw_text, numeric_value) VALUES (?, ?, ?, 'Sheet1!4', 'Sheet1', 'A4', "
            "'HC-2 | Km 18+250 | R=280 m', 280.0)",
            (span_id, proj_id, file_id),
        )
        await conn.execute(
            "INSERT INTO audit_runs (id, project_id, status, started_at) "
            "VALUES (?, ?, 'RUNNING', ?)",
            (run_id, proj_id, now),
        )
        await conn.commit()

        cand = AuditFindingCandidate(
            rule_id="GEO-001",
            suite="GEOMETRY",
            severity="CRITICAL",
            title="Horizontal Radius Below Absolute Minimum (HC-2)",
            chainage_m=18250.0,
            extracted_value_summary="R=280 m",
            expected_rule_summary="R >= 360 m",
            irc_clause_ref="IRC:SP:84-2019 Clause 2.9.2",
            default_observation_text="HC-2 R=280 m < 360 m.",
            default_suggested_action="Increase radius to 360 m.",
            provenance_ids=(span_id,),
            expected_span_tokens=("HC-2", "280"),
        )
        drafted = await draft_and_gate_findings(
            conn=conn,
            project_id=proj_id,
            audit_run_id=run_id,
            candidates=[cand],
            llm_client=llm,
            settings=cfg,
            enable_llm_drafting=True,
        )
        assert len(drafted) == 1
        assert drafted[0].provenance_verified == 1
        assert "280 m" in drafted[0].observation_text
        assert "gpt-6.1-terra" in captured_models
        assert "gpt-6.2-sol" in captured_models


def test_schedule_d_conflict_chunked_tcs_and_continuation() -> None:
    """Resolve Schedule D IRC SP:73 vs 4-laning conflict, chunk <=12p, parse continuation TCS."""
    assert MAX_PAGES_PER_LLM_CHUNK == 12

    sched_d_page = PdfPageContent(
        page_num=1,
        text=(
            "Four Laning with Paved Shoulder of NH-753B\n"
            "Clause 2(a): Manual of Specifications and Standards IRC: SP: 73 - 2018\n"
            "Annexure-I confirms IRC:SP:84-2019 Plain/Rolling Terrain Design Speed 100 km/h"
        ),
        char_count=180,
        needs_vision=False,
        tables=[],
    )
    sd = extract_schedule_d_deterministic(sched_d_page)
    assert sd.detected_irc_standard == "IRC_SP_84_2019"
    assert sd.terrain_class == "PLAIN_ROLLING"

    # Multi-page chunking stays <= 12 pages and <= 28,000 chars per window
    many_pages = [
        PdfPageContent(
            page_num=i,
            text=f"Page {i} Chainage Km {i}+000 " + ("X" * 3000),
            char_count=3025,
            needs_vision=False,
            tables=[],
        )
        for i in range(1, 30)
    ]
    chunks = _chunk_pages_for_llm(many_pages)
    assert len(chunks) >= 3
    assert all(len(ch) <= 12 for ch in chunks)
    assert all(sum(len(p.text) for p in ch) <= 28500 for ch in chunks)

    # TCS Schedule multi-row From|To headers on p1 + headerless continuation table on p2
    tcs_state: dict[str, Any] = {}
    p1 = PdfPageContent(
        page_num=1,
        text="Typical Cross Section Schedule TCS Schedule",
        char_count=43,
        needs_vision=False,
        tables=[
            [
                ["Sr.", "Chainage (km)", "", "Length (m)", "TCS Type", "Remarks"],
                ["", "From", "To", "", "", ""],
                ["1", "116+670", "117+800", "1130", "Type-A1 | 4 Lane", "Main"],
            ]
        ],
    )
    p2 = PdfPageContent(
        page_num=2,
        text="Continuation of Typical Cross Section Schedule",
        char_count=46,
        needs_vision=False,
        tables=[
            [
                ["2", "117+800", "119+000", "1200", "Type-B | Service Rd", "Built-up"],
            ]
        ],
    )
    res1 = extract_tcs_deterministic(p1, table_state=tcs_state)
    res2 = extract_tcs_deterministic(p2, table_state=tcs_state)
    assert len(res1.segments) == 1
    assert len(res2.segments) == 1
    assert res1.segments[0].start_ch_m == pytest.approx(116670.0)
    assert res2.segments[0].end_ch_m == pytest.approx(119000.0)


async def test_sqlite_additive_migration_and_naive_baseline(tmp_path: Path) -> None:
    """Safely migrate legacy eval_runs table and compute deterministic naive baseline."""
    legacy_db = tmp_path / "legacy_nhai.db"
    async with aiosqlite.connect(legacy_db) as conn:
        await conn.executescript(
            """
            CREATE TABLE projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                source_dir TEXT NOT NULL,
                irc_standard TEXT NOT NULL,
                detected_irc_standard TEXT,
                terrain_class TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE eval_runs (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                seed INTEGER NOT NULL,
                injected_faults INTEGER NOT NULL,
                negative_controls INTEGER NOT NULL,
                precision_score REAL NOT NULL,
                recall_score REAL NOT NULL,
                f1_score REAL NOT NULL,
                false_positive_rate REAL NOT NULL,
                citation_grounding_rate REAL NOT NULL,
                category_breakdown_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        await conn.execute(
            "INSERT INTO projects (id, name, source_dir, irc_standard, created_at, updated_at) "
            "VALUES ('p1', 'Legacy', 'C:/dpr', 'IRC_SP_84_2019', '2026-01-01', '2026-01-01')"
        )
        await conn.commit()

    db = Database(legacy_db)
    await db.initialize()

    async with db.connection() as conn:
        async with conn.execute("PRAGMA table_info(eval_runs)") as cur:
            cols = {str(r["name"]) for r in await cur.fetchall()}
        assert "baseline_comparison_json" in cols

        bench = await run_benchmark_for_project(conn, project_id="p1", seed=42)
        assert bench.precision_score == 1.0
        assert bench.recall_score == 1.0
        assert "chainageverify" in bench.baseline_comparison
        assert "naive_llm_baseline" in bench.baseline_comparison
        naive = bench.baseline_comparison["naive_llm_baseline"]
        assert naive["recall_score"] < bench.recall_score
        assert naive["missed_faults"] > 0
        assert naive["citation_grounding_rate"] < bench.citation_grounding_rate

    fixtures = generate_fault_injection_suite("p1", "IRC_SP_84_2019", "PLAIN_ROLLING", seed=42)
    naive_direct = evaluate_naive_baseline(fixtures)
    assert naive_direct == naive


def test_tcs_normalization_section_gating_and_slip_road_skip() -> None:
    """Fix 1 & 3: TCS normalization, Section 2.10 state gating, slip-road CHN-005 exclusion."""
    assert normalize_tcs_code("TCS - 01") == "TCS-1"
    assert normalize_tcs_code("TCS-07A") == "TCS-7A"
    assert normalize_tcs_code("TCS \u2013 11B") == "TCS-11B"

    sb_state: dict[str, Any] = {}
    p_sec210 = PdfPageContent(
        page_num=14,
        text="2.10 Typical Cross Section (TCS) of the Project Highway",
        char_count=55,
        needs_vision=False,
        tables=[
            [
                ["Sr.", "From", "To", "Length", "TCS Type", "Remarks"],
                ["1", "116+670", "118+000", "1330", "TCS - 01", "Open Country 7.0m CW"],
                ["2", "118+000", "119+000", "1000", "TCS - 08B", "5.5m Slip Roads"],
            ]
        ],
    )
    p_sec6 = PdfPageContent(
        page_num=28,
        text="6.2 Lined/Unlined Roadside Drainage RCC Drain details",
        char_count=55,
        needs_vision=False,
        tables=[
            [
                ["1", "116+670", "117+000", "330", "RCC Drain", "Drain only"],
            ]
        ],
    )
    res_sec210 = extract_tcs_deterministic(p_sec210, table_state=sb_state, source_role="SCHEDULE_B")
    res_sec6 = extract_tcs_deterministic(p_sec6, table_state=sb_state, source_role="SCHEDULE_B")
    assert len(res_sec210.segments) == 2
    assert res_sec210.segments[0].tcs_type == "TCS-1"
    assert res_sec210.segments[1].tcs_type == "TCS-8B"
    assert res_sec210.segments[1].carriageway_width_m is None  # 5.5m slip road excluded
    assert len(res_sec6.segments) == 0

    bundle = VerificationBundle(
        project_id="p-tcs",
        irc_standard="IRC_SP_84_2019",
        tcs_segments=(
            TcsSegmentRecord(
                "s1", "TCS_SCHEDULE", "design", 116670.0, 118000.0, 1330.0, "TCS-1", 14.0, 1.5, 2.0,
                "sp1",
            ),
            TcsSegmentRecord(
                "s2", "TCS_SCHEDULE", "design", 118000.0, 119000.0, 1000.0, "TCS-8B", 5.5, None,
                None, "sp2",
            ),
            TcsSegmentRecord(
                "s3", "SCHEDULE_B", "design", 116670.0, 118000.0, 1330.0, "TCS-1", 14.0, 1.5, 2.0,
                "sp3",
            ),
            TcsSegmentRecord(
                "s4", "SCHEDULE_B", "design", 118000.0, 119000.0, 1000.0, "TCS-8B", 5.5, None, None,
                "sp4",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    assert not any(f.rule_id in {"CHN-005", "CHN-006"} for f in findings)


def test_schedule_d_speed_deviation_zones_and_conflict() -> None:
    """Fix 2: 24760 m Annexure-II ignored for total length, 80 km/h deviation & REC-004."""
    sched_d_p11 = PdfPageContent(
        page_num=11,
        text=(
            "Section (Design Ch. 116+670 to Design Ch. 172+900) of NH-753B\n"
            "Annexure-II: Deviation in Design Speed\n"
            "Total Length (m) 24760\n"
        ),
        char_count=120,
        needs_vision=False,
        tables=[
            [
                ["Sr. No.", "From (Km)", "To (Km)", "Length (m)", "Speed (Kmph)"],
                ["1", "120+000", "121+500", "1500", "80"],
                ["2", "130+000", "131+000", "1000", "80"],
                ["Total Length (m)", "", "", "24760", ""],
            ]
        ],
    )
    ext = extract_schedule_d_deterministic(sched_d_p11)
    assert ext.total_length_km == pytest.approx(56.230)
    assert len(ext.speed_deviation_zones) == 2
    assert ext.speed_deviation_zones[0].speed_kmph == pytest.approx(80.0)

    bundle = VerificationBundle(
        project_id="p-sd",
        irc_standard="IRC_SP_84_2019",
        terrain_class="PLAIN_ROLLING",
        curves=(
            CurveRecord(
                "c_in", "HC-1", "design", 120500.0, 120400.0, 120600.0, 270.0, 18.0, 110.0, 5.0,
                0.6, 80.0, "sp_c1",
            ),
            CurveRecord(
                "c_out", "HC-2", "design", 145000.0, 144900.0, 145100.0, 270.0, 18.0, 110.0, 5.0,
                0.6, 80.0, "sp_c2",
            ),
        ),
        speed_deviation_zones=(
            SpeedDeviationZoneRecord(
                "z1", 120000.0, 121500.0, 1500.0, 80.0, "Annexure-II", "sp_z1"
            ),
        ),
        schedule_d_conflicts=(
            ScheduleDConflictRecord(
                "conf1", "SCHEDULE_D", "IRC_STANDARD_MISMATCH", "IRC:SP:84-2019",
                "IRC:SP:73-2018", "sp_p84", "sp_p73",
                "Page 1 cites IRC:SP:73-2018 while Page 2 specifies IRC:SP:84-2019.",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    geo5 = [f for f in findings if f.rule_id == "GEO-005"]
    assert len(geo5) == 1
    assert "HC-2" in geo5[0].title  # HC-1 inside 80 km/h zone did not trigger false GEO-005
    rec4 = [f for f in findings if f.rule_id == "REC-004"]
    assert len(rec4) == 1
    assert rec4[0].severity == "MAJOR"


def test_anti_contradiction_gate_quarantine() -> None:
    """Fix 3: LLM draft self-contradiction phrases trigger immediate quarantine."""
    spans = {
        "sp-1": ProvenanceSpanRow(
            id="sp-1", project_id="p1", file_id="f1", file_name="Schedule_B.pdf",
            location_ref="Page 14", page_num=14, sheet_name=None, cell_ref=None,
            raw_text="116+670 to 118+000 | TCS-1 | CW 7.0m", numeric_value=7.0,
        )
    }
    cand = AuditFindingCandidate(
        rule_id="CHN-005", suite="CHAINAGE", severity="CRITICAL",
        title="Width Violation", chainage_m=116670.0,
        extracted_value_summary="CW 6.0m", expected_rule_summary=">= 7.0m",
        irc_clause_ref="IRC:SP:84-2019",
        default_observation_text="Width is deficient.",
        default_suggested_action="Widen.",
        provenance_ids=("sp-1",),
    )
    contradictory = DraftedObservation(
        observation_summary=(
            "The finding is unsubstantiated by the cited table and cannot be verified."
        ),
        suggested_compliance_action="Review manually.",
        cited_file_names=["Schedule_B.pdf"],
        cited_locations=["Page 14"],
        cited_numeric_values=["7.0"],
    )
    gate = evaluate_provenance_gate(cand, "p1", spans, contradictory)
    assert gate.provenance_verified is False
    assert gate.llm_draft_accepted is False
    assert "Anti-contradiction" in gate.rejection_reasons[0]


def test_suite_e_grade_parity_copy_paste_rate_diff_and_ref_filter() -> None:
    """Fix 4: Grade parity, #REF! exclusion, rate variance BOQ-005, and BOQ-003B copy-paste."""
    bundle = VerificationBundle(
        project_id="p-boq",
        irc_standard="IRC_SP_84_2019",
        boq_items=(
            BoqItemRecord(
                "b1", "Abs-MCW(Wid)", 4, "1", "PCC M15 for leveling course",
                "pcc m15 for leveling course", "Cum", 100.0, 4200.0, 420000.0, None, 0, "sp1",
            ),
            BoqItemRecord(
                "b2", "Abs-MCW(RE)", 4, "1", "PCC M20 for culvert apron",
                "pcc m20 for culvert apron", "Cum", 100.0, 5200.0, 520000.0, None, 0, "sp2",
            ),
            BoqItemRecord(
                "b3", "Abs-MCW(Wid)", 5, "2", "Excavation for Structures",
                "excavation for structures", "Cum", 500.0, 62.06, 31030.0, None, 0, "sp3",
            ),
            BoqItemRecord(
                "b4", "Abs-MCW(RE)", 5, "2", "Excavation for Structures",
                "excavation for structures", "Cum", 320.0, 71.16, 22771.2, None, 0, "sp4",
            ),
            BoqItemRecord(
                "b5", "Abs-Drain", 9, None, "#REF!", "ref",
                "Cum", 10.0, 100.0, 1000.0, None, 0, "sp5",
            ),
            BoqItemRecord(
                "b6", "Abs-Toll", 9, None, "#REF!", "ref",
                "Cum", 10.0, 100.0, 1000.0, None, 0, "sp6",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    rules = {f.rule_id for f in findings}
    assert "BOQ-005" in rules  # Excavation Rs 62.06 vs 71.16
    assert "BOQ-003" not in rules
    assert "BOQ-003B" not in rules  # #REF! skipped & M15 vs M20 distinct


def test_schedule_b_pavement_mandate_pav_002() -> None:
    """Fix 4: Schedule B Section 5.2.2/5.3.1 mandates trigger PAV-002 on thinner crust."""
    sb_p25 = PdfPageContent(
        page_num=25,
        text=(
            "5.2.2 Recommended Pavement Design Notwithstanding anything to the contrary, "
            "design the pavement of main carriageway for design traffic of minimum 75 MSA.\n"
            "5.3.1 Pavement Composition Minimum Crust Thickness (mm):\n"
            "BC 50\nDBM 50\nWMM 250\nGSB 200"
        ),
        char_count=200,
        needs_vision=False,
        tables=[
            [
                ["Pavement Composition", "Minimum Crust Thickness (mm)"],
                ["GSB", "200"],
                ["WMM", "250"],
                ["DBM", "50"],
                ["BC", "50"],
            ]
        ],
    )
    sb_pavs = extract_schedule_b_pavement_deterministic(sb_p25)
    assert len(sb_pavs) == 1
    assert sb_pavs[0].design_msa == pytest.approx(75.0)
    assert sb_pavs[0].bc_mm == pytest.approx(50.0)

    bundle = VerificationBundle(
        project_id="p-pav",
        irc_standard="IRC_SP_84_2019",
        pavement_designs=(
            PavementDesignRecord(
                "sb", "SCHEDULE_B", "FLEXIBLE", "unspecified", None, None, None, 75.0,
                50.0, 50.0, 250.0, 200.0, None, None, "sp_sb",
            ),
            PavementDesignRecord(
                "td", "TCS_DRAWING", "FLEXIBLE", "unspecified", None, None, None, None,
                40.0, 50.0, 250.0, 200.0, None, None, "sp_td",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    assert any(f.rule_id == "PAV-002" and "bc_mm" in f.extracted_value_summary for f in findings)


def test_pdf_concise_formatting_and_35_crop_summary_table() -> None:
    """Fix 6: Readable IRC/terrain labels, tallies, and compact table past finding #35."""
    import pymupdf as fitz_mod

    findings: list[dict[str, Any]] = [
        {
            "id": f"f-{i}",
            "rule_id": f"CHN-00{i % 5 + 1}",
            "suite": "CHAINAGE",
            "severity": "MAJOR",
            "title": f"Observation {i}",
            "chainage_m": 120000.0 + i * 100.0,
            "extracted_value_summary": f"Val {i}",
            "expected_rule_summary": "Expected",
            "irc_clause_ref": "IRC:SP:84-2019",
            "observation_text": f"Obs text {i}",
            "suggested_action": f"Action {i}",
            "provenance_ids_json": json.dumps(["sp1"]),
            "provenance_verified": 1,
            "review_status": "ACCEPTED" if i <= 2 else "PENDING",
        }
        for i in range(1, 41)
    ]
    spans = {
        "sp1": {
            "id": "sp1",
            "file_name": "TCS.pdf",
            "location_ref": "Page 1",
        }
    }
    pdf_bytes = export_findings_pdf(
        project={
            "id": "p-pdf",
            "name": "NH-753B Package",
            "irc_standard": "IRC_SP_84_2019",
            "terrain_class": "PLAIN_ROLLING",
        },
        audit_run={"id": "r1", "status": "COMPLETED"},
        findings=findings,
        provenance_by_id=spans,
    )
    assert pdf_bytes[:4] == b"%PDF"
    with fitz_mod.open(stream=pdf_bytes, filetype="pdf") as pdf_doc:  # type: ignore[no-untyped-call]
        full_text = "\n".join(pg.get_text("text") for pg in pdf_doc)
    assert "IRC:SP:84-2019 (4-Lane Highway)" in full_text
    assert "Plain & Rolling" in full_text
    assert "2 of 40 (2 Accepted)" in full_text
    assert "Additional Findings Summary Table (5 remaining items)" in full_text
    assert "Page 1 of" in full_text


async def test_live_naive_llm_benchmark_stratified_and_metadata(tmp_path: Path) -> None:
    """Fix 6: Live gpt-6.2-sol benchmark runs 12 stratified calls cached with metadata."""
    db_path = tmp_path / "bench_live.db"
    db = await init_db(db_path)
    calls = 0

    class _FakeNaiveResponses:
        async def parse(self, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            parsed = NaiveLlmAuditOutput(
                findings=[
                    NaiveLlmFindingItem(
                        suite="CHAINAGE",
                        rule_id="CHN-001",
                        description="Detected invalid segment",
                        cited_evidence_snippet="",
                        cited_file_or_location="",
                    )
                ]
            )
            usage = SimpleNamespace(input_tokens=150, output_tokens=50)
            return SimpleNamespace(output_parsed=parsed, usage=usage)

    cfg = Settings(
        data_dir=tmp_path / "data",
        sqlite_db_path=db_path,
        openai_api_key="sk-test-fake",  # type: ignore[arg-type]
    )
    client = LlmClient(settings=cfg, openai_client=SimpleNamespace(responses=_FakeNaiveResponses()))

    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO projects (id, name, source_dir, irc_standard, created_at, updated_at) "
            "VALUES ('p1', 'NH753B', 'C:/dpr', 'IRC_SP_84_2019', '2026-01-01', '2026-01-01')"
        )
        await conn.commit()

        bench1 = await run_benchmark_for_project(
            conn, project_id="p1", seed=42, llm_client=client, settings=cfg
        )
        assert calls == 12
        naive = bench1.baseline_comparison["naive_llm_baseline"]
        assert naive["sample_size"] == 12
        assert naive["model"] == cfg.openai_model_draft
        assert "12-case stratified" in naive["evaluation_scope"]
        assert naive["citation_grounding_rate"] == 0.0

        # Second identical benchmark run hits SQLite llm_cache with 0 additional OpenAI calls
        await run_benchmark_for_project(
            conn, project_id="p1", seed=42, llm_client=client, settings=cfg
        )
        assert calls == 12


def test_real_data_false_positive_guards() -> None:
    """Verify NH-753B edge cases: descriptive TCS labels, distinct MoRTH BOQ rates, DBM/DLC/PQC."""
    assert normalize_tcs_code("TCS-1 - Four-Lane Carriageway with NJCB") == "TCS-1"
    assert normalize_tcs_code("TCS-11B - Four-Lane with 5.50m Service Road") == "TCS-11B"

    bundle = VerificationBundle(
        project_id="p-guard",
        irc_standard="IRC_SP_84_2019",
        tcs_segments=(
            TcsSegmentRecord(
                "t1", "SCHEDULE_B", "design", 116670.0, 117240.0, 570.0,
                "TCS-1", None, None, None, "sp1",
            ),
            TcsSegmentRecord(
                "t2", "SCHEDULE_B", "design", 116670.0, 117240.0, 570.0,
                "TCS-1 - Four-Lane Carriageway with NJCB", None, None, None, "sp1b",
            ),
            TcsSegmentRecord(
                "t3", "TCS_SCHEDULE", "design", 116670.0, 117240.0, 570.0,
                "TCS-01", None, None, None, "sp2",
            ),
        ),
        pavement_designs=(
            PavementDesignRecord(
                "pv1", "PAVEMENT_DESIGN", "FLEXIBLE", "unspecified", None, None,
                20.0, 75.0, 50.0, 130.0, 250.0, 300.0, 300.0, 150.0, "sp_pv",
            ),
        ),
        boq_items=(
            BoqItemRecord(
                "b1", "Abs-Junction", 11, "7",
                "Providing and applying tack coat at 0.25 to 0.30 kg per sqm",
                "providing and applying tack coat at 0.25 to 0.30 kg per sqm",
                "Sqm", 18250.0, 13.98, 255135.0, None, 0, "sp_b1",
            ),
            BoqItemRecord(
                "b2", "Abs-Junction", 13, "9",
                "Providing and applying tack coat at 0.20 kg per sqm",
                "providing and applying tack coat at 0.20 kg per sqm",
                "Sqm", 18250.0, 11.41, 208232.5, None, 0, "sp_b2",
            ),
            BoqItemRecord(
                "b3", "Abs-MCW", 17, "5.2",
                "Dense Graded Bituminous Macadam-II (DBMT)",
                "dense graded bituminous macadam ii dbmt",
                "Cum", 100.0, 6000.0, 600000.0, None, 0, "sp_b3",
            ),
            BoqItemRecord(
                "b4", "Abs-MCW", 19, "5.3", "Bituminous Concrete Grading-II",
                "bituminous concrete grading ii", "Cum", 50.0, 8000.0, 400000.0, None, 0, "sp_b4",
            ),
            BoqItemRecord(
                "b5", "Abs-MCW", 14, "4.2", "Wet Mix Macadam and Granular Sub-Base",
                "wet mix macadam and granular sub base",
                "Cum", 200.0, 1500.0, 300000.0, None, 0, "sp_b5",
            ),
            BoqItemRecord(
                "b6", "Abs-MCW", 21, "6.1", "Dry Lean Cement Concrete Sub-base",
                "dry lean cement concrete sub base",
                "Cum", 100.0, 3500.0, 350000.0, None, 0, "sp_b6",
            ),
            BoqItemRecord(
                "b7", "Abs-MCW", 22, "6.2", "Cement Concrete Pavement (Un-reinforced)",
                "cement concrete pavement un reinforced",
                "Cum", 100.0, 5500.0, 550000.0, None, 0, "sp_b7",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    rules = {f.rule_id for f in findings}
    assert "CHN-003" not in rules
    assert "CHN-006" not in rules
    assert "BOQ-003" not in rules
    assert "PAV-005" not in rules


def test_pavement_mcw_vs_slip_road_separation_and_tcs13_extraction() -> None:
    """Suite D separates Flexible/Rigid MCW from Slip/Service Road and enforces Schedule B 5.3."""
    tcs13a = PdfPageContent(
        page_num=19,
        text=(
            "TCS-13 (A)\n"
            "2-LANE FLYOVER WITH 7.5 M. SLIP ROAD ON R.H.S\n"
            "230mm PQC\n150mm DLC\n200mm GSB\n"
            "CARRIAGEWAY\n300mm PQC\n150mm DLC\n200mm GSB\n"
        ),
        char_count=160,
        needs_vision=False,
        tables=[],
    )
    tcs_items = extract_pavement_designs_deterministic(tcs13a)
    assert len(tcs_items) == 2
    mcw_item = next(i for i in tcs_items if i.roadway_element == "MCW")
    slip_item = next(i for i in tcs_items if i.roadway_element == "SLIP_SERVICE_ROAD")
    assert mcw_item.pavement_type == "RIGID" and mcw_item.pqc_mm == 300.0
    assert slip_item.pavement_type == "RIGID" and slip_item.pqc_mm == 230.0

    pdr_p88 = PdfPageContent(
        page_num=88,
        text=(
            "9. PROPOSED CRUST COMPOSITION FOR PROJECT STRETCH\n"
            "Table 9-1 Proposed Flexible Crust Composition for Main Carriageway\n"
            "Sr. No. Design CBR % Design Traffic MSA BC DBM Reinforced WMM GSB\n"
            "1. 10.00% 75 40 50 250 200\n"
            "Table 9-2 Proposed Rigid Crust Composition for Main Carriageway\n"
            "1. 10.00% 3483 300 150 200\n"
        ),
        char_count=260,
        needs_vision=False,
        tables=[
            [
                ["Sr. No.", "Design CBR", "Design Traffic", "BC", "DBM", "Reinforced WMM", "GSB"],
                ["1.", "10.00%", "75", "40", "50", "250", "200"],
            ],
            [
                ["Sr. No.", "Design CBR", "CVPD", "PQC (M-40)", "DLC (M-10)", "GSB"],
                ["1.", "10.00%", "3483", "300", "150", "200"],
            ],
        ],
    )
    pdr_items = extract_pavement_designs_deterministic(pdr_p88)
    assert len(pdr_items) == 2
    assert pdr_items[0].pavement_type == "FLEXIBLE"
    assert "Table 9-1" in pdr_items[0].raw_text
    assert "PQC" not in pdr_items[0].raw_text
    assert pdr_items[1].pavement_type == "RIGID" and pdr_items[1].gsb_mm == 200.0

    bundle = VerificationBundle(
        project_id="p-pav-sep",
        irc_standard="IRC_SP_84_2019",
        pavement_designs=(
            PavementDesignRecord(
                "sb_flex", "SCHEDULE_B", "FLEXIBLE", "design", None, None,
                None, 75.0, 50.0, 50.0, 250.0, 200.0, None, None, "sp_sbf", "MCW",
            ),
            PavementDesignRecord(
                "sb_rig", "SCHEDULE_B", "RIGID", "design", None, None,
                None, 75.0, None, None, None, 300.0, 300.0, 150.0, "sp_sbr", "MCW",
            ),
            PavementDesignRecord(
                "pd_flex", "PAVEMENT_DESIGN", "FLEXIBLE", "unspecified", None, None,
                20.0, 75.0, 50.0, 130.0, 250.0, 200.0, None, None, "sp_pdf", "MCW",
            ),
            PavementDesignRecord(
                "pd_rig", "PAVEMENT_DESIGN", "RIGID", "unspecified", None, None,
                20.0, 75.0, None, None, None, 200.0, 300.0, 150.0, "sp_pdr", "MCW",
            ),
            PavementDesignRecord(
                "tcs_mcw", "TCS_DRAWING", "RIGID", "design", None, None,
                None, None, None, None, None, 200.0, 300.0, 150.0, "sp_tcs_m", "MCW",
            ),
            PavementDesignRecord(
                "tcs_slip", "TCS_DRAWING", "RIGID", "design", None, None,
                None, None, None, None, None, 200.0, 230.0, 150.0, "sp_tcs_s", "SLIP_SERVICE_ROAD",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    # No PAV-004 false flag comparing MCW PQC 300 against Slip Road PQC 230
    assert not any(f.rule_id == "PAV-004" for f in findings)
    pav2 = [f for f in findings if f.rule_id == "PAV-002"]
    # Rigid MCW GSB=200 < 300 IS flagged CRITICAL, Flexible MCW GSB=200 is NOT flagged!
    assert len(pav2) == 2
    assert all(f.severity == "CRITICAL" and "Granular Sub Base" in f.title for f in pav2)
    assert all("Rigid MCW" in f.title for f in pav2)


def test_boq005_subitem_and_boq004_footpath_guards() -> None:
    """BOQ-005 requires matching SoR code & sub-item; BOQ-004 permits SQM for footpaths."""
    bundle = VerificationBundle(
        project_id="p-boq-guard",
        irc_standard="IRC_SP_84_2019",
        boq_items=(
            BoqItemRecord(
                "e1", "ABS Breast Wall", 6, "12.1 (I) A (i)",
                "Excavation for Structures", "excavation for structures",
                "Cum", 980.56, 62.06, 60853.55, None, 0, "sp1",
            ),
            BoqItemRecord(
                "e2", "ABS Retaining.", 7, "12.1 (I) A (ii)",
                "Excavation for Structures", "excavation for structures",
                "Cum", 79147.0, 71.16, 5632100.52, None, 0, "sp2",
            ),
            BoqItemRecord(
                "fp1", "Abs-Misc", 12, "4.19",
                (
                    "Construction of footpath/separator by providing a 150 mm GSB overlaid "
                    "with pre-cast kerb stone"
                ),
                (
                    "construction of footpath separator by providing a 150 mm gsb overlaid "
                    "with pre cast kerb stone"
                ),
                "Sqm", 28378.0, 100.0, 2837800.0, None, 0, "sp3",
            ),
            BoqItemRecord(
                "tc1", "Abs-MCW(Wid)", 32, "5.2.i",
                "Providing and applying tack coat with bitumen emulsion",
                "providing and applying tack coat with bitumen emulsion",
                "Cum", 10.0, 5000.0, 50000.0, None, 0, "sp4",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    assert not any(f.rule_id == "BOQ-005" for f in findings)
    boq4 = [f for f in findings if f.rule_id == "BOQ-004"]
    assert len(boq4) == 1
    assert boq4[0].severity == "MAJOR" and "tack coat" in boq4[0].default_observation_text.lower()


def test_anti_contradiction_gate_expanded_phrases() -> None:
    """Quarantine drafted observations containing non-substantiation / uncertainty phrases."""
    cand = AuditFindingCandidate(
        rule_id="PAV-002",
        suite="PAVEMENT",
        severity="CRITICAL",
        title="Contractual Crust Deficit",
        chainage_m=None,
        extracted_value_summary="BC=40 mm",
        expected_rule_summary="BC >= 50 mm",
        irc_clause_ref="IRC:SP:84-2019",
        default_observation_text="BC is 40 mm.",
        default_suggested_action="Upgrade BC to 50 mm.",
        provenance_ids=("sp1",),
        expected_span_tokens=("40",),
    )
    span_map = {
        "sp1": ProvenanceSpanRow(
            id="sp1",
            project_id="p1",
            file_id="f1",
            file_name="Pavement.pdf",
            location_ref="Page 88",
            page_num=88,
            sheet_name=None,
            cell_ref=None,
            raw_text="Table 9-1 | BC 40 mm",
            numeric_value=40.0,
        )
    }
    for phrase in (
        "This thickness is not verified in the table.",
        "Claim not verified against Schedule B.",
        "The cited extract does not verify that count.",
        "Cited excerpts do not independently verify the bridge entry.",
        "Cited excerpt does not substantiate the BC deficit.",
        "Attached table excerpts do not establish the bus bay count.",
        "Provided records do not independently establish the deficit.",
    ):
        res = evaluate_provenance_gate(
            cand,
            "p1",
            span_map,
            DraftedObservation(
                observation_summary=f"BC is 40 mm in Pavement.pdf (Page 88). {phrase}",
                suggested_compliance_action="Upgrade BC to 50 mm.",
                cited_file_names=["Pavement.pdf"],
                cited_locations=["Page 88"],
                cited_numeric_values=["40", "50"],
            ),
        )
        assert res.provenance_verified is False


def test_schedule_b_footpath_and_workzone_excluded() -> None:
    """Schedule B structure extraction ignores footpath sub-tables & work-zone traffic plans."""
    sb_footpath = PdfPageContent(
        page_num=33,
        text="Details of Structures with footpaths\nMajor Bridge 147+960",
        char_count=80,
        needs_vision=False,
        tables=[
            [
                ["Sr. No.", "Structure", "Location (km)", "Footpath Width"],
                ["1", "Major Bridge", "147+960", "1.5"],
            ]
        ],
    )
    sb_workzone = PdfPageContent(
        page_num=59,
        text="Work Zone Traffic Management Plans\nBarricading Type - III\nBridge / Culvert",
        char_count=80,
        needs_vision=False,
        tables=[
            [
                ["Sr. No.", "From", "To", "Construction Activity", "Diversion"],
                ["2", "-", "-", "Bridge / Culvert", "Yes"],
            ]
        ],
    )
    assert extract_structures_deterministic(sb_footpath, source_role="SCHEDULE_B").structures == []
    assert extract_structures_deterministic(sb_workzone, source_role="SCHEDULE_B").structures == []


def test_xlsx_dual_cost_and_human_labels_strip_dashes(tmp_path: Path) -> None:
    """XLSX Executive Summary shows incremental + total cost and clean labels without en-dashes."""
    xlsx_bytes = export_findings_xlsx(
        project={
            "id": "p-exp",
            "name": "NH-753B — Sagbara Package",
            "irc_standard": "IRC_SP_84_2019",
            "terrain_class": "PLAIN_ROLLING",
        },
        audit_run={
            "id": "r-exp",
            "status": "COMPLETED",
            "completed_at": "2026-12-06T00:00:00Z",
            "api_tokens_in": 0,
            "api_tokens_out": 0,
            "estimated_cost_usd": 0.0,
        },
        findings=[
            {
                "id": "f1",
                "rule_id": "PAV-002",
                "suite": "PAVEMENT",
                "severity": "CRITICAL",
                "chainage_m": None,
                "title": "Crust Deficit in PAVEMENT_DESIGN",
                "extracted_value_summary": "DRAFT_DPR GSB=200 mm",
                "expected_rule_summary": "IRC_SP_84_2019 Schedule B min=300 mm",
                "irc_clause_ref": "IRC_SP_84_2019 / SCHEDULE_B Clause 5.3",
                "observation_text": "Printed pages 30–31 show deficit under PLAIN_ROLLING.",
                "suggested_action": "Align TCS_DRAWING and SCHEDULE_D.",
                "provenance_ids_json": '["sp1"]',
                "provenance_verified": 1,
                "review_status": "PENDING",
                "officer_name": None,
                "officer_remark": None,
                "reviewed_at": None,
            }
        ],
        provenance_by_id={
            "sp1": {
                "id": "sp1",
                "file_name": "PDR.pdf",
                "location_ref": "printed pages 30–31",
            }
        },
        total_package_cost_usd=0.4712,
        total_package_tokens=(200000, 80000),
    )
    out = tmp_path / "polish.xlsx"
    out.write_bytes(xlsx_bytes)
    wb = openpyxl.load_workbook(out)
    try:
        ws_sum = wb["Executive Summary"]
        sum_map = {
            ws_sum.cell(r, 1).value: ws_sum.cell(r, 2).value
            for r in range(1, ws_sum.max_row + 1)
            if ws_sum.cell(r, 1).value is not None
        }
        assert sum_map["Governing IRC Standard"] == "IRC:SP:84-2019"
        assert sum_map["Terrain Class"] == "Plain & Rolling"
        assert sum_map["Audit Run Incremental Cost (USD)"] == 0.0
        assert sum_map["Total Package LLM Cost (incl. Cached Spans, USD)"] == pytest.approx(0.4712)
        ws_ver = wb["Verified Findings"]
        row_vals = [str(ws_ver.cell(2, c).value or "") for c in range(1, 13)]
        joined = " | ".join(row_vals)
        for raw_tok in (
            "DRAFT_DPR",
            "PAVEMENT_DESIGN",
            "TCS_DRAWING",
            "SCHEDULE_B",
            "SCHEDULE_D",
            "PLAIN_ROLLING",
            "IRC_SP_84_2019",
            "\u2013",
            "\u2014",
        ):
            assert raw_tok not in joined
        assert "IRC:SP:84-2019" in joined
        assert "Pavement Design Report" in joined
        assert "Draft DPR" in joined
        assert "printed pages 30-31" in joined
    finally:
        wb.close()


def test_curve_155_geo001_recall_196_ceil_rounding_and_title_hygiene() -> None:
    """Verify Curve 155 GEO-001 gate, ceil 1dp rounding, Curve 196 speed zone, and hygiene."""
    cat = load_irc_catalog("IRC_SP_84_2019")
    tcfg = cat["horizontal_alignment"]["transition_curve"]
    assert _compute_required_transition_m(tcfg, 80.0, 230.0, "PLAIN_ROLLING") == 92.8
    assert _compute_required_transition_m(tcfg, 80.0, 1200.0, "PLAIN_ROLLING") == 17.8
    assert _compute_required_transition_m(tcfg, 100.0, 1200.0, "PLAIN_ROLLING") == 35.9

    bundle = VerificationBundle(
        project_id="p-geo",
        irc_standard="IRC_SP_84_2019",
        terrain_class="PLAIN_ROLLING",
        curves=(
            CurveRecord(
                id="c-155",
                curve_no="155",
                chainage_system="design",
                hip_chainage_m=None,
                start_ch_m=140089.62,
                end_ch_m=140130.61,
                radius_m=230.0,
                deflection_deg=32.63,
                transition_len_m=90.0,
                superelevation_pct=7.0,
                extra_widening_m=1.2,
                design_speed_kmph=80.0,
                provenance_id="sp155",
            ),
            CurveRecord(
                id="c-196",
                curve_no="196",
                chainage_system="design",
                hip_chainage_m=None,
                start_ch_m=144641.92,
                end_ch_m=145376.45,
                radius_m=1200.0,
                deflection_deg=35.07,
                transition_len_m=None,
                superelevation_pct=None,
                extra_widening_m=None,
                design_speed_kmph=80.0,
                provenance_id="sp196",
            ),
        ),
        speed_deviation_zones=(
            SpeedDeviationZoneRecord(
                id="z1",
                start_ch_m=138563.0,
                end_ch_m=140579.0,
                length_m=2016.0,
                speed_kmph=80.0,
                zone_label="Annexure-II",
                provenance_id="spz",
            ),
            SpeedDeviationZoneRecord(
                id="z2",
                start_ch_m=140983.0,
                end_ch_m=145513.0,
                length_m=4530.0,
                speed_kmph=80.0,
                zone_label="Annexure-II",
                provenance_id="spz",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    geo1 = [f for f in findings if f.rule_id == "GEO-001"]
    assert len(geo1) == 1
    assert "155" in geo1[0].title
    assert "((" not in geo1[0].title
    assert "))" not in geo1[0].title

    geo3_155 = [f for f in findings if f.rule_id == "GEO-003" and "155" in f.title]
    assert len(geo3_155) == 1 and "92.8 m" in geo3_155[0].expected_rule_summary
    geo3_196 = [f for f in findings if f.rule_id == "GEO-003" and "196" in f.title]
    assert len(geo3_196) == 1 and "17.8 m" in geo3_196[0].expected_rule_summary
    assert not any(f.rule_id == "GEO-005" for f in findings)

    spans = {
        "sp155": ProvenanceSpanRow(
            id="sp155",
            project_id="p-geo",
            file_id="f1",
            file_name="Curve Reports NH-753B.xlsx",
            location_ref="HCR!159",
            page_num=None,
            sheet_name="HCR",
            cell_ref="A158:U160",
            raw_text=(
                "155 | 230.000m | 140+089.62m | 140+130.61m | Right | 80 km/h | 7 | 1.2 "
                "|| Entry (HCR!158): 154 | 90.000m | 139+999.62m | 140+089.62m"
            ),
            numeric_value=230.0,
        )
    }
    gate_res = evaluate_provenance_gate(geo1[0], "p-geo", spans, None)
    assert gate_res.provenance_verified is True
    assert "[Source:" not in gate_res.final_observation_text

    hygiene_cleaned = clean_export_text(
        "Curve (112 (Km 132+106.92)) adopts 80 km/h \u2014 cited in HCR !116 [Source: X.xlsx]"
    )
    assert "km/h" not in hygiene_cleaned
    assert "kmph" in hygiene_cleaned
    assert "[Source:" not in hygiene_cleaned
    assert "HCR!116" in hygiene_cleaned
    assert "Curve 112 (Km 132+106.92)" in hygiene_cleaned
    assert "\u2014" not in hygiene_cleaned


async def test_pav003_dbm_iitpave_ircsp59_and_non_inferred_tcs_persist(tmp_path: Path) -> None:
    """Verify IITPAVE/IRC:SP:59 action on 50mm DBM and rejection of inferred LLM TCS rows."""
    from backend.llm.extractors import (
        ExtractionStats,
        ManifestFileRow,
        _persist_tcs_extraction,
    )
    from backend.models.extraction import TcsScheduleExtraction

    bundle = VerificationBundle(
        project_id="p-pav",
        irc_standard="IRC_SP_84_2019",
        pavement_designs=(
            PavementDesignRecord(
                "pv1", "PAVEMENT_DESIGN", "FLEXIBLE", "unspecified", None, None,
                20.0, 75.0, 50.0, 50.0, 250.0, 200.0, None, None, "sp1",
            ),
            PavementDesignRecord(
                "pv2", "SCHEDULE_B", "FLEXIBLE", "unspecified", None, None,
                None, 75.0, 50.0, 50.0, 250.0, 200.0, None, None, "sp2",
            ),
        ),
    )
    findings = run_verification_bundle(bundle)
    pav3_dbm = [
        f for f in findings if f.rule_id == "PAV-003" and "DBM" in f.extracted_value_summary
    ]
    assert len(pav3_dbm) == 1
    assert "IITPAVE" in pav3_dbm[0].default_suggested_action
    assert "IRC:SP:59" in pav3_dbm[0].default_suggested_action
    assert "250 mm geogrid-reinforced WMM" in pav3_dbm[0].default_suggested_action

    db_path = tmp_path / "tcs_reject.db"
    db = await init_db(db_path)
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO projects (id, name, source_dir, irc_standard, created_at, updated_at) "
            "VALUES ('p1', 'NH', 'C:/x', 'IRC_SP_84_2019', '2026-01-01', '2026-01-01')"
        )
        await conn.execute(
            "INSERT INTO manifest_files (id, project_id, rel_path, file_name, file_ext, "
            "file_size_bytes, sha256, tier, artifact_role, page_or_sheet_count, "
            "scanned_page_count, parse_status) "
            "VALUES ('f1', 'p1', 'tcs.pdf', 'tcs.pdf', '.pdf', 100, 'abc', 2, "
            "'TCS_SCHEDULE', 4, 0, 'PARSED')"
        )
        await conn.commit()
        frow = ManifestFileRow(
            id="f1",
            project_id="p1",
            rel_path="tcs.pdf",
            file_name="tcs.pdf",
            file_ext=".pdf",
            tier=2,
            artifact_role="TCS_SCHEDULE",
            abs_path=tmp_path / "tcs.pdf",
        )
        stats = ExtractionStats()
        await _persist_tcs_extraction(
            conn=conn,
            project_id="p1",
            file_row=frow,
            page_num=3,
            page_text="153+120 153+230 110 TCS-1 Four-Lane",
            extracted=TcsScheduleExtraction(
                segments=[
                    TcsSegmentItem(
                        chainage_system="design",
                        start_chainage_raw="153+120",
                        end_chainage_raw="153+230",
                        start_ch_m=153120.0,
                        end_ch_m=153230.0,
                        tcs_type="TCS-8B",
                        source_location="Pages 3-4, row 89 inferred from chainage continuity",
                        raw_text="153+120 153+230 TCS-8B",
                    )
                ]
            ),
            stats=stats,
            reject_inferred=True,
        )
        assert stats.tcs_inserted == 0


def test_pdf_exhibits_dedup_keeptogether_and_xlsx_autofilter_validation(tmp_path: Path) -> None:
    """Verify PDF Exhibit dedup, footers, XLSX AutoFilter, DataValidation, and INR cost."""
    import pymupdf as fitz_mod

    shared_crop = tmp_path / "sb_p25.png"
    unique_crop = tmp_path / "pdr_p88.png"
    Image.new("RGB", (320, 180), color=(235, 240, 245)).save(shared_crop)
    Image.new("RGB", (320, 180), color=(235, 245, 240)).save(unique_crop)

    findings: list[dict[str, Any]] = [
        {
            "id": "f-1",
            "rule_id": "PAV-002",
            "suite": "PAVEMENT",
            "severity": "CRITICAL",
            "title": "Crust Deficit Draft DPR",
            "chainage_m": None,
            "extracted_value_summary": "BC=40 mm",
            "expected_rule_summary": "BC >= 50 mm",
            "irc_clause_ref": "Schedule B Clause 5.3.1",
            "observation_text": "BC is 40 mm vs 50 mm minimum.",
            "suggested_action": "Increase BC to 50 mm.",
            "provenance_ids_json": json.dumps(["sp_sb", "sp_pdr"]),
            "provenance_verified": 1,
            "review_status": "PENDING",
        },
        {
            "id": "f-2",
            "rule_id": "PAV-002",
            "suite": "PAVEMENT",
            "severity": "CRITICAL",
            "title": "Crust Deficit TCS",
            "chainage_m": None,
            "extracted_value_summary": "GSB=200 mm",
            "expected_rule_summary": "GSB >= 300 mm",
            "irc_clause_ref": "Schedule B Clause 5.3.1",
            "observation_text": "GSB is 200 mm vs 300 mm minimum.",
            "suggested_action": "Increase GSB to 300 mm.",
            "provenance_ids_json": json.dumps(["sp_sb"]),
            "provenance_verified": 1,
            "review_status": "PENDING",
        },
        {
            "id": "f-q",
            "rule_id": "REC-002",
            "suite": "RECONCILIATION",
            "severity": "MAJOR",
            "title": "Quarantined Item",
            "chainage_m": 148022.667,
            "extracted_value_summary": "Bridge unmatched",
            "expected_rule_summary": "Match in Schedule B",
            "irc_clause_ref": "IRC:SP:84-2019",
            "observation_text": "Bridge unmatched in Schedule B.",
            "suggested_action": "Reconcile Schedule A & B.",
            "provenance_ids_json": "[]",
            "provenance_verified": 0,
            "quarantine_reason": (
                "Anti-contradiction gate triggered: draft contains 'does not verify'"
            ),
            "review_status": "PENDING",
        },
    ]
    prov = {
        "sp_sb": {
            "id": "sp_sb",
            "file_id": "sb",
            "file_name": "Schedule B.pdf",
            "location_ref": "Page 25",
            "page_num": 25,
        },
        "sp_pdr": {
            "id": "sp_pdr",
            "file_id": "pdr",
            "file_name": "Pavement Design Report.pdf",
            "location_ref": "Page 88",
            "page_num": 88,
        },
    }
    pdf_bytes = export_findings_pdf(
        project={"id": "p1", "name": "NH-753B Netrang-Sagbara", "irc_standard": "IRC_SP_84_2019"},
        audit_run={"id": "r1", "status": "COMPLETED"},
        findings=findings,
        provenance_by_id=prov,
        crop_paths_by_finding={"f-1": [shared_crop, unique_crop], "f-2": [shared_crop]},
        include_unverified=False,
    )
    with fitz_mod.open(stream=pdf_bytes, filetype="pdf") as pdoc:  # type: ignore[no-untyped-call]
        text = "\n".join(pg.get_text("text") for pg in pdoc)
        total_imgs = sum(len(pg.get_images()) for pg in pdoc)
    assert "Officer Reviewed" in text
    assert "0 of 2 (0 Accepted)" in text
    assert "Indexed Evidence Exhibits (1)" in text
    assert "See Evidence Exhibit E1" in text
    assert "Machine-Generated Findings Marked for NHAI Officer Review" in text
    assert total_imgs == 2

    xlsx_bytes = export_findings_xlsx(
        project={"id": "p1", "name": "NH-753B Netrang-Sagbara", "irc_standard": "IRC_SP_84_2019"},
        audit_run={
            "id": "r1",
            "status": "COMPLETED",
            "api_tokens_in": 100,
            "api_tokens_out": 50,
            "estimated_cost_usd": 0.64,
        },
        findings=findings,
        provenance_by_id=prov,
        include_unverified=True,
    )
    out_xlsx = tmp_path / "ex.xlsx"
    out_xlsx.write_bytes(xlsx_bytes)
    wb = openpyxl.load_workbook(out_xlsx)
    try:
        ws_sum = wb["Executive Summary"]
        sum_c_vals = [str(ws_sum.cell(r, 3).value or "") for r in range(1, ws_sum.max_row + 1)]
        assert any("~INR 54" in v for v in sum_c_vals)
        ws_ver = wb["Verified Findings"]
        assert ws_ver.auto_filter.ref == "A1:P3"
        assert len(ws_ver.data_validations.dataValidation) == 1
        assert (
            ws_ver.data_validations.dataValidation[0].formula1
            == '"PENDING,ACCEPTED,OVERRIDDEN,NOT_APPLICABLE"'
        )
        ws_log = wb["Officer Disposition Log"]
        assert ws_log.auto_filter.ref == "A1:I3"
        assert len(ws_log.data_validations.dataValidation) == 1
        ws_quar = wb["Quarantined Findings"]
        assert (
            ws_quar.cell(2, 8).value
            == "Anti-contradiction gate triggered: draft contains 'does not verify'"
        )
    finally:
        wb.close()


def test_resolve_pdf_page_num_schedule_a_and_exhibits_page_break(tmp_path: Path) -> None:
    """Verify explicit 'p. 7' override for Schedule A crops and non-orphaned Exhibits heading."""
    import pymupdf as fitz_mod

    assert resolve_pdf_page_num(1, "Schedule A, p. 7, Minor Bridges table, item 14") == 7
    assert resolve_pdf_page_num(19, "Report pages 19-22; page 26") == 19
    assert resolve_pdf_page_num(25, "Page 25") == 25

    crop_p7 = tmp_path / "sch_a_p7.png"
    shared_p7 = tmp_path / "sch_a_shared_p7.png"
    Image.new("RGB", (320, 180), color=(240, 244, 248)).save(crop_p7)
    Image.new("RGB", (320, 180), color=(236, 240, 244)).save(shared_p7)
    prov = {
        "sp_scha_p7": {
            "id": "sp_scha_p7",
            "file_id": "scha",
            "file_name": "Schedule A (NH-753B).pdf",
            "location_ref": "Schedule A, p. 7, Minor Bridges table, item 14",
            "page_num": 1,
        }
    }
    assert _resolve_crop_label(crop_p7, ["sp_scha_p7"], prov) == "Schedule A (NH-753B).pdf, Page 7"

    pdf_bytes = export_findings_pdf(
        project={"id": "p1", "name": "NH-753B Netrang-Sagbara", "irc_standard": "IRC_SP_84_2019"},
        audit_run={"id": "r1", "status": "COMPLETED"},
        findings=[
            {
                "id": "f-rec",
                "rule_id": "REC-002",
                "suite": "RECONCILIATION",
                "severity": "MAJOR",
                "title": "Schedule A MINOR_BRIDGE Unaccounted in Schedule B",
                "chainage_m": 148022.667,
                "extracted_value_summary": "Minor Bridge Km 150+240",
                "expected_rule_summary": "Match in Schedule B",
                "irc_clause_ref": "IRC:SP:84-2019",
                "observation_text": "Minor bridge on p. 7 is omitted in Schedule B.",
                "suggested_action": "Add missing minor bridge row to Schedule B.",
                "provenance_ids_json": json.dumps(["sp_scha_p7"]),
                "provenance_verified": 1,
                "review_status": "PENDING",
            },
            {
                "id": "f-rec-2",
                "rule_id": "REC-002",
                "suite": "RECONCILIATION",
                "severity": "MAJOR",
                "title": "Schedule A MINOR_BRIDGE Span Mismatch",
                "chainage_m": 149500.0,
                "extracted_value_summary": "Minor Bridge span mismatch",
                "expected_rule_summary": "Match in Schedule B",
                "irc_clause_ref": "IRC:SP:84-2019",
                "observation_text": "Second bridge row shares exhibit page 7.",
                "suggested_action": "Reconcile span schedule in Schedule B.",
                "provenance_ids_json": json.dumps(["sp_scha_p7"]),
                "provenance_verified": 1,
                "review_status": "PENDING",
            },
        ],
        provenance_by_id=prov,
        crop_paths_by_finding={"f-rec": [crop_p7, shared_p7], "f-rec-2": [shared_p7]},
        include_unverified=False,
    )
    with fitz_mod.open(stream=pdf_bytes, filetype="pdf") as pdoc:  # type: ignore[no-untyped-call]
        page_texts = [pg.get_text("text") for pg in pdoc]
    assert len(page_texts) >= 2
    assert "Source Crop: Schedule A (NH-753B).pdf, Page 7" in page_texts[0]
    assert "Indexed Evidence Exhibits (1)" not in page_texts[-2]
    assert "Indexed Evidence Exhibits (1)" in page_texts[-1]
    assert "Evidence Exhibit E1: Schedule A (NH-753B).pdf, Page 7" in page_texts[-1]



