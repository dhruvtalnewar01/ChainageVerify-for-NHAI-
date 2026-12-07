"""FastAPI integration tests covering intake, audit SSE, evidence, review, export & eval."""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx
import openai
import openpyxl  # type: ignore[import-untyped]
import pymupdf as fitz
import pytest
from pptx import Presentation
from pptx.util import Inches

from backend.config import SERVERLESS_TMP_ROOT, Settings
from backend.db.database import Database
from backend.llm.client import LlmClient
from backend.main import create_app


def _build_sample_dpr_folder(dpr_dir: Path) -> None:
    dpr_dir.mkdir(parents=True, exist_ok=True)

    # 1. Curve_Report_R2.xlsx (one clean curve, one sharp curve failing radius & superelevation)
    wb_cur = openpyxl.Workbook()
    ws_c = wb_cur.active
    ws_c.title = "Horizontal Curves"
    ws_c.append(["Horizontal Curve Schedule", "Design Speed: 100 kmph"])
    ws_c.append(
        [
            "Curve No",
            "Design Chainage (Km)",
            "Start Ch",
            "End Ch",
            "Radius (m)",
            "Deflection Angle",
            "Transition Length (m)",
            "Superelevation (%)",
            "Extra Widening (m)",
        ]
    )
    ws_c.append(["HC-1", "4+500", "4+300", "4+700", 1200, 18.0, 65, 5.0, 0.0])
    ws_c.append(["HC-2", "12+450", "12+300", "12+600", 240, 32.0, 30, 8.5, 0.0])
    wb_cur.save(dpr_dir / "Curve_Report_R2.xlsx")
    wb_cur.close()

    # 2. Cost_Estimate_R4.xlsx (stale cached amount + duplicate across sheets)
    wb_boq = openpyxl.Workbook()
    ws_b1 = wb_boq.active
    ws_b1.title = "Bill-01"
    ws_b1.append(["Item No", "Description", "Unit", "Quantity", "Rate", "Amount"])
    ws_b1.append(["1.01", "Granular Sub Base (GSB)", "Cum", 1000, 1200, 950000.0])
    ws_b1.append(["1.02", "Wet Mix Macadam (WMM)", "Cum", 500, 1800, 900000.0])
    ws_b1.append(["1.03", "Dense Bituminous Macadam (DBM)", "Cum", 400, 6500, 2600000.0])
    ws_b1.append(["1.04", "Bituminous Concrete (BC)", "Cum", 200, 8500, 1700000.0])

    ws_b2 = wb_boq.create_sheet("Bill-02")
    ws_b2.append(["Item No", "Description", "Unit", "Quantity", "Rate", "Amount"])
    ws_b2.append(["2.01", "Wet Mix Macadam (WMM)", "Cum", 100, 1800, 180000.0])
    wb_boq.save(dpr_dir / "Cost_Estimate_R4.xlsx")
    wb_boq.close()

    # 3. Alignment_R11.kmz (~22 km centerline)
    kml_text = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark>
      <name>Proposed Alignment Centerline</name>
      <LineString>
        <coordinates>73.3000,21.6000,45.0 73.4000,21.6500,52.0 73.5000,21.7000,48.0</coordinates>
      </LineString>
    </Placemark>
  </Document>
</kml>"""
    with zipfile.ZipFile(dpr_dir / "Alignment_R11.kmz", "w") as zf:
        zf.writestr("doc.kml", kml_text)

    # 4. Appraisal_Deck_R02.pptx (diverging culvert count & project length)
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[5])
    tf = s1.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2)).text_frame
    tf.text = "Project Length: 25.50 Km"
    p2 = tf.add_paragraph()
    p2.text = "Total Cost: Rs. 520.00 Cr"
    s2 = prs.slides.add_slide(prs.slide_layouts[5])
    tbl = s2.shapes.add_table(3, 2, Inches(1), Inches(1), Inches(5), Inches(2)).table
    tbl.cell(0, 0).text = "Structure"
    tbl.cell(0, 1).text = "Count"
    tbl.cell(1, 0).text = "Culverts"
    tbl.cell(1, 1).text = "8"
    tbl.cell(2, 0).text = "Minor Bridges"
    tbl.cell(2, 1).text = "1"
    prs.save(str(dpr_dir / "Appraisal_Deck_R02.pptx"))

    # 5. PDF schedules & design reports
    def _make_pdf(fname: str, lines: list[str], blank_page: bool = False) -> None:
        doc: Any = fitz.open()  # type: ignore[no-untyped-call]
        p1 = doc.new_page(width=595, height=842)
        y = 70
        for ln in lines:
            p1.insert_text((50, y), ln)
            y += 22
        if blank_page:
            doc.new_page(width=595, height=842)
        doc.save(str(dpr_dir / fname))
        doc.close()

    _make_pdf(
        "Schedule_D_R1.pdf",
        [
            "Schedule D - Specifications and Standards",
            "Governing Manual: IRC:SP:84-2019 (Four Laning of Highways)",
            "Terrain Class: Plain and Rolling Terrain",
            "Design Speed: 100 kmph",
            "Total Length: 20.000 km",
        ],
    )
    _make_pdf(
        "TCS_Schedule_R1.pdf",
        [
            "Typical Cross Section Schedule (Design Chainage)",
            (
                "TCS-1 | Km 0+000 to Km 10+000 | CW 7.5 m | PS 1.5 m | "
                "BC 40 mm | DBM 110 mm | WMM 250 mm | GSB 200 mm"
            ),
            (
                "TCS-2 | Km 10+500 to Km 20+000 | CW 7.5 m | PS 1.5 m | "
                "BC 40 mm | DBM 110 mm | WMM 250 mm | GSB 200 mm"
            ),
        ],
    )
    _make_pdf(
        "Schedule_B_R4.pdf",
        [
            "Schedule B - Development of Project Highway (Design Chainage)",
            "Total Project Length: 20.000 km",
            "Box Culvert at Km 3+200 (1 x 3.0 m) New Construction",
            "Pipe Culvert at Km 14+100 (1 x 1.2 m) New Construction",
            "Minor Bridge at Km 8+500 (2 x 15.0 m) Widening",
            "VUP at Km 16+000 (1 x 20.0 m) Vertical Clearance 4.7 m New Construction",
        ],
        blank_page=True,
    )
    _make_pdf(
        "Traffic_Survey_R1.pdf",
        [
            "Traffic Survey Report",
            "Design Life: 20 years",
            "Projected MSA: 55 MSA",
            "Design MSA: 55 MSA",
            "CBR: 8%",
        ],
    )
    _make_pdf(
        "Pavement_Design_R1.pdf",
        [
            "Pavement Design Report",
            "Flexible Pavement",
            "Design Life: 20 years",
            "Design MSA: 45 MSA",
            "BC: 50 mm | DBM: 110 mm | WMM: 250 mm | GSB: 200 mm",
        ],
    )


async def test_full_api_lifecycle_and_error_contracts(tmp_path: Path) -> None:
    dpr_dir = tmp_path / "nh48_dpr"
    _build_sample_dpr_folder(dpr_dir)

    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_db_path=tmp_path / "data" / "test_integration.db",
        openai_api_key="",  # type: ignore[arg-type]
    )
    app = create_app(settings=settings)
    await app.state.db.initialize()
    # Force offline deterministic mode cleanly even if workspace .env has a key
    app.state.llm_client = LlmClient(settings=settings, openai_client=None)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Health check
        h_res = await client.get("/api/v1/health")
        assert h_res.status_code == 200
        h_json = h_res.json()
        assert h_json["status"] == "ok"
        assert h_json["sqlite"] == "connected"
        assert isinstance(h_json["openai_key_configured"], bool)

        # 2. Empty projects list
        p_list_0 = await client.get("/api/v1/projects")
        assert p_list_0.status_code == 200
        assert p_list_0.json() == {"projects": []}

        # 3. Invalid directory returns unified 400 error envelope
        bad_ing = await client.post(
            "/api/v1/projects/ingest-local",
            json={
                "name": "Missing",
                "directory_path": str(tmp_path / "does_not_exist"),
                "irc_standard": "AUTO",
            },
        )
        assert bad_ing.status_code == 400
        assert bad_ing.json()["error"]["code"] == "INVALID_DIRECTORY"

        # 4. Valid ingest-local
        ing_res = await client.post(
            "/api/v1/projects/ingest-local",
            json={
                "name": "NH-48 Demo DPR",
                "directory_path": str(dpr_dir),
                "irc_standard": "AUTO",
            },
        )
        assert ing_res.status_code == 201
        ing_data = ing_res.json()
        proj_id = ing_data["project"]["id"]
        assert len(ing_data["files"]) == 9

        # Manifest endpoint
        man_res = await client.get(f"/api/v1/projects/{proj_id}/manifest")
        assert man_res.status_code == 200
        assert man_res.json()["summary"]["total_files"] == 9
        assert man_res.json()["summary"]["scanned_pages_total"] >= 1

        # 5. Benchmarks before baseline extraction -> 404
        b_early = await client.post(
            "/api/v1/benchmarks/run",
            json={"project_id": proj_id, "seed": 42},
        )
        assert b_early.status_code == 404

        # 6. Trigger audit -> 202 + SSE stream until COMPLETE
        aud_res = await client.post(
            f"/api/v1/projects/{proj_id}/audit",
            json={"force_reextract": False, "enable_cad_tile_sniper": True},
        )
        assert aud_res.status_code == 202
        run_id = aud_res.json()["audit_run_id"]
        assert aud_res.json()["status"] == "QUEUED"

        sse_events: list[dict[str, Any]] = []
        async with client.stream("GET", f"/api/v1/audits/{run_id}/stream") as stream_resp:
            assert stream_resp.status_code == 200
            async for line in stream_resp.aiter_lines():
                if line.startswith("data:"):
                    payload_str = line[len("data:") :].strip()
                    if payload_str:
                        ev = json.loads(payload_str)
                        sse_events.append(ev)
                        if ev["stage"] in ("COMPLETE", "FAILED"):
                            break

        if not sse_events or sse_events[-1]["stage"] != "COMPLETE":
            # Poll briefly in case task completed prior to subscriber flush
            for _ in range(20):
                await asyncio.sleep(0.05)
                det = await client.get(f"/api/v1/projects/{proj_id}")
                if det.json()["latest_audit"]["status"] == "COMPLETED":
                    break
        assert any(e["stage"] == "COMPLETE" for e in sse_events)

        # 7. Verify project detail & detected IRC/terrain
        det_res = await client.get(f"/api/v1/projects/{proj_id}")
        assert det_res.status_code == 200
        det_json = det_res.json()
        assert det_json["detected_irc_standard"] == "IRC_SP_84_2019"
        assert det_json["terrain_class"] == "PLAIN_ROLLING"
        assert det_json["severity_tally"]["critical"] >= 1
        assert det_json["severity_tally"]["quarantined"] == 0

        # 8. List & filter findings across suites
        f_all = await client.get(f"/api/v1/projects/{proj_id}/findings?provenance_verified=true")
        assert f_all.status_code == 200
        items = f_all.json()["items"]
        assert f_all.json()["total"] >= 8
        suites_seen = {it["suite"] for it in items}
        assert {"CHAINAGE", "GEOMETRY", "RECONCILIATION", "PAVEMENT", "BOQ"}.issubset(suites_seen)

        # Search query filter
        f_geo = await client.get(
            f"/api/v1/projects/{proj_id}/findings?suite=GEOMETRY&severity=CRITICAL"
        )
        assert f_geo.status_code == 200
        assert f_geo.json()["total"] >= 1

        # 9. Evidence endpoint for PDF finding (PNG crop) & BOQ finding (Excel snippet)
        pdf_finding = next(it for it in items if it["suite"] == "RECONCILIATION")
        ev_pdf = await client.get(f"/api/v1/findings/{pdf_finding['id']}/evidence")
        assert ev_pdf.status_code == 200
        ev_pdf_json = ev_pdf.json()
        assert len(ev_pdf_json["provenance"]) >= 1
        assert len(ev_pdf_json["crop_image_urls"]) >= 1
        crop_res = await client.get(ev_pdf_json["crop_image_urls"][0])
        assert crop_res.status_code == 200
        assert crop_res.headers["content-type"].startswith("image/png")

        boq_finding = next(it for it in items if it["rule_id"] == "BOQ-001")
        ev_boq = await client.get(f"/api/v1/findings/{boq_finding['id']}/evidence")
        assert ev_boq.status_code == 200
        assert len(ev_boq.json()["excel_context_rows"]) >= 2

        # 10. Officer disposition review PATCH & persistence
        rev_res = await client.patch(
            f"/api/v1/findings/{boq_finding['id']}/review",
            json={
                "review_status": "ACCEPTED",
                "officer_name": "A. Sharma (PD NHAI)",
                "officer_remark": "Confirmed stale formula cache in Bill-01 F2.",
            },
        )
        assert rev_res.status_code == 200
        assert rev_res.json()["review_status"] == "ACCEPTED"
        assert rev_res.json()["officer_name"] == "A. Sharma (PD NHAI)"

        # 11. 3D Corridor endpoint
        cor_res = await client.get(f"/api/v1/projects/{proj_id}/corridor")
        assert cor_res.status_code == 200
        cor_json = cor_res.json()
        assert cor_json["has_alignment"] is True
        assert cor_json["geodesic_length_m"] > 20000.0
        assert len(cor_json["points"]) == 3
        assert len(cor_json["tcs_segments"]) >= 2
        assert len(cor_json["anomaly_pins"]) >= 1

        # 12. XLSX & PDF Exports
        xlsx_res = await client.get(f"/api/v1/projects/{proj_id}/export?format=xlsx")
        assert xlsx_res.status_code == 200
        assert (
            "spreadsheetml.sheet" in xlsx_res.headers["content-type"]
        )
        assert (
            'filename="ChainageVerify_NH48_Observation_Matrix.xlsx"'
            in xlsx_res.headers["content-disposition"]
        )
        xlsx_out = tmp_path / "exported.xlsx"
        xlsx_out.write_bytes(xlsx_res.content)
        wb_exp = openpyxl.load_workbook(xlsx_out)
        try:
            assert "Verified Findings" in wb_exp.sheetnames
            assert "Officer Disposition Log" in wb_exp.sheetnames
            log_vals = [
                wb_exp["Officer Disposition Log"].cell(r, 6).value
                for r in range(2, wb_exp["Officer Disposition Log"].max_row + 1)
            ]
            assert "ACCEPTED" in log_vals
        finally:
            wb_exp.close()

        pdf_res = await client.get(f"/api/v1/projects/{proj_id}/export?format=pdf")
        assert pdf_res.status_code == 200
        assert pdf_res.headers["content-type"].startswith("application/pdf")
        assert (
            'filename="ChainageVerify_NH48_Scrutiny_Report.pdf"'
            in pdf_res.headers["content-disposition"]
        )
        assert pdf_res.content.startswith(b"%PDF-")

        # 13. Fault-Injection Benchmarks POST & GET
        b_run = await client.post(
            "/api/v1/benchmarks/run",
            json={"project_id": proj_id, "seed": 42},
        )
        assert b_run.status_code == 202
        b_id = b_run.json()["benchmark_run_id"]

        b_list = await client.get("/api/v1/benchmarks")
        assert b_list.status_code == 200
        runs = b_list.json()["runs"]
        assert any(r["id"] == b_id for r in runs)
        matched_run = next(r for r in runs if r["id"] == b_id)
        assert matched_run["injected_faults"] == 50
        assert matched_run["negative_controls"] == 10
        assert matched_run["recall_score"] >= 0.95

        # 13.5 Fault-Injection Benchmark JSON/CSV Export + baseline comparison + 404
        assert matched_run["baseline_comparison"] is not None
        assert (
            matched_run["baseline_comparison"]["chainageverify"]["recall_score"]
            > matched_run["baseline_comparison"]["naive_llm_baseline"]["recall_score"]
        )

        exp_json_res = await client.get(f"/api/v1/benchmarks/{b_id}/export?format=json")
        assert exp_json_res.status_code == 200
        assert "application/json" in exp_json_res.headers["content-type"]
        exp_json = exp_json_res.json()
        assert exp_json["id"] == b_id
        assert exp_json["baseline_comparison"]["naive_llm_baseline"]["missed_faults"] > 0

        exp_csv_res = await client.get(f"/api/v1/benchmarks/{b_id}/export?format=csv")
        assert exp_csv_res.status_code == 200
        assert "text/csv" in exp_csv_res.headers["content-type"]
        assert "Naive Single-Prompt LLM Baseline" in exp_csv_res.text

        exp_404 = await client.get("/api/v1/benchmarks/nonexistent-id/export?format=json")
        assert exp_404.status_code == 404
        assert exp_404.json()["error"]["code"] == "RUN_NOT_FOUND"

        # 13.6 Re-running identical (project_id, seed) deduplicates eval_runs ledger
        b_run_dup = await client.post(
            "/api/v1/benchmarks/run",
            json={"project_id": proj_id, "seed": 42},
        )
        assert b_run_dup.status_code == 202
        b_id_2 = b_run_dup.json()["benchmark_run_id"]
        assert b_id_2 != b_id
        b_list_2 = await client.get("/api/v1/benchmarks")
        seed42_runs = [
            r
            for r in b_list_2.json()["runs"]
            if r["project_id"] == proj_id and r["seed"] == 42
        ]
        assert len(seed42_runs) == 1
        assert seed42_runs[0]["id"] == b_id_2

        # 13.6 PathCheck dry-run endpoint (quoted Windows path + missing path)
        chk_ok = await client.post(
            "/api/v1/projects/check-path",
            json={"directory_path": f'  "{dpr_dir}"  '},
        )
        assert chk_ok.status_code == 200
        chk_data = chk_ok.json()
        assert chk_data["valid"] is True
        assert chk_data["file_count"] >= 3
        assert chk_data["total_size_bytes"] > 0
        assert ".xlsx" in chk_data["supported_extensions"]

        chk_bad = await client.post(
            "/api/v1/projects/check-path",
            json={"directory_path": str(tmp_path / "does_not_exist")},
        )
        assert chk_bad.status_code == 200
        assert chk_bad.json()["valid"] is False

        # 13.7 Non-zero origin corridor pin projection + segments DTO
        assert len(cor_json["segments"]) >= 1
        origin_proj = str(cor_json.get("project_id", ""))
        _ = origin_proj  # keep local assertion clean

        # Verify non-zero origin stationing (e.g. 116+670 .. 172+900) distributes pins
        async with app.state.db.connection() as conn:
            nz_pid = "00000000-0000-0000-0000-000000000999"
            nz_fid = "00000000-0000-0000-0000-000000000998"
            nz_rid = "00000000-0000-0000-0000-000000000997"
            nz_sid = "00000000-0000-0000-0000-000000000996"
            await conn.execute(
                "INSERT INTO projects (id, name, source_dir, irc_standard, created_at, updated_at) "
                "VALUES (?, 'NonZeroOrigin', ?, 'IRC_SP_84_2019', '2026-12-05', '2026-12-05')",
                (nz_pid, str(dpr_dir)),
            )
            await conn.execute(
                "INSERT INTO manifest_files (id, project_id, rel_path, file_name, file_ext, "
                "file_size_bytes, sha256, tier, artifact_role) "
                "VALUES (?, ?, 'Align.kmz', 'Align.kmz', '.kmz', 100, 'nz1', 1, 'ALIGNMENT_KMZ')",
                (nz_fid, nz_pid),
            )
            await conn.execute(
                "INSERT INTO provenance_spans (id, project_id, file_id, location_ref, raw_text) "
                "VALUES (?, ?, ?, 'Page 1', 'Km 116+670 to 136+670')",
                (nz_sid, nz_pid, nz_fid),
            )
            await conn.execute(
                "INSERT INTO tcs_segments (id, project_id, source_role, tcs_type, "
                "chainage_system, start_ch_m, end_ch_m, length_m, provenance_id) "
                "VALUES (?, ?, 'TCS_SCHEDULE', 'TCS-1', 'design', "
                "116670.0, 136670.0, 20000.0, ?)",
                ("tcs-nz", nz_pid, nz_sid),
            )
            pts_payload = {
                "points": [
                    {
                        "x": 0.0,
                        "y": 0.0,
                        "z": 0.0,
                        "lat": 21.0,
                        "lon": 73.0,
                        "ele": 0.0,
                        "chainage_m": 0.0,
                    },
                    {
                        "x": 10000.0,
                        "y": 0.0,
                        "z": 0.0,
                        "lat": 21.0,
                        "lon": 73.1,
                        "ele": 0.0,
                        "chainage_m": 10000.0,
                    },
                    {
                        "x": 20000.0,
                        "y": 0.0,
                        "z": 0.0,
                        "lat": 21.0,
                        "lon": 73.2,
                        "ele": 0.0,
                        "chainage_m": 20000.0,
                    },
                ],
                "segments": [
                    [
                        {
                            "x": 0.0,
                            "y": 0.0,
                            "z": 0.0,
                            "lat": 21.0,
                            "lon": 73.0,
                            "ele": 0.0,
                            "chainage_m": 0.0,
                        },
                        {
                            "x": 20000.0,
                            "y": 0.0,
                            "z": 0.0,
                            "lat": 21.0,
                            "lon": 73.2,
                            "ele": 0.0,
                            "chainage_m": 20000.0,
                        },
                    ]
                ],
            }
            await conn.execute(
                "INSERT INTO alignment_geometry (project_id, file_id, "
                "geodesic_length_m, point_count, points_json) "
                "VALUES (?, ?, 20000.0, 3, ?)",
                (nz_pid, nz_fid, json.dumps(pts_payload)),
            )
            await conn.execute(
                "INSERT INTO audit_runs (id, project_id, status, started_at, completed_at) "
                "VALUES (?, ?, 'COMPLETED', '2026-12-05', '2026-12-05')",
                (nz_rid, nz_pid),
            )
            await conn.execute(
                "INSERT INTO findings (id, audit_run_id, project_id, rule_id, suite, "
                "severity, title, chainage_m, extracted_value_summary, expected_rule_summary, "
                "irc_clause_ref, observation_text, suggested_action, provenance_ids_json, "
                "provenance_verified, review_status) "
                "VALUES ('f-nz', ?, ?, 'GEO-001', 'GEOMETRY', 'CRITICAL', 'Midpoint Pin', "
                "126670.0, 'R=200', 'R=360', 'IRC:SP:84', 'Midpoint', 'Fix', ?, 1, 'PENDING')",
                (nz_rid, nz_pid, json.dumps([nz_sid])),
            )
            await conn.commit()

        nz_cor = await client.get(f"/api/v1/projects/{nz_pid}/corridor")
        assert nz_cor.status_code == 200
        nz_data = nz_cor.json()
        assert nz_data["start_chainage_m"] == pytest.approx(116670.0)
        assert len(nz_data["anomaly_pins"]) == 1
        # Pin at 126670.0 with base_ch_m=116670.0 projects to midpoint x~10000.0, NOT x=20000.0!
        assert nz_data["anomaly_pins"][0]["x"] == pytest.approx(10000.0, abs=10.0)

        # 14. Multipart upload intake + deletion
        up_res = await client.post(
            "/api/v1/projects/ingest-upload",
            data={"name": "Uploaded Test", "irc_standard": "IRC_SP_73_2018"},
            files=[
                (
                    "files",
                    (
                        "Curve_Report_R2.xlsx",
                        (dpr_dir / "Curve_Report_R2.xlsx").read_bytes(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                )
            ],
        )
        assert up_res.status_code == 201
        up_id = up_res.json()["project"]["id"]

        del_res = await client.delete(f"/api/v1/projects/{up_id}")
        assert del_res.status_code == 204
        gone_res = await client.get(f"/api/v1/projects/{up_id}")
        assert gone_res.status_code == 404
        assert gone_res.json()["error"]["code"] == "PROJECT_NOT_FOUND"

        # 15. Privacy & grounded OpenAI Verification Assistant endpoint tests
        p_check_privacy = await client.post(
            "/api/v1/projects/check-path",
            json={"directory_path": str(dpr_dir)},
        )
        assert p_check_privacy.status_code == 200
        assert str(dpr_dir.parent) not in p_check_privacy.json()["normalized_path"]

        list_after = await client.get("/api/v1/projects")
        assert list_after.status_code == 200
        for proj_item in list_after.json()["projects"]:
            assert str(dpr_dir.parent) not in proj_item["source_dir"]

        chat_unavail = await client.post(
            "/api/v1/chat",
            json={"message": "Summarize critical issues", "project_id": proj_id},
        )
        assert chat_unavail.status_code == 503
        assert chat_unavail.json()["error"]["code"] == "ASSISTANT_UNAVAILABLE"

        class _FakeResponses:
            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            async def create(self, **kwargs: Any) -> Any:
                self.calls.append(kwargs)
                return type(
                    "_Resp",
                    (),
                    {
                        "output_text": (
                            f"Review GEO-001 at Km 12+450 alongside BOQ-001. "
                            f"Check path {dpr_dir} and gpt-6.2-sol."
                        )
                    },
                )()

        fake_chat_client = type("_FakeClient", (), {"responses": _FakeResponses()})()
        app.state.chat_openai_client = fake_chat_client
        chat_ok = await client.post(
            "/api/v1/chat",
            json={
                "message": "What should the officer inspect first?",
                "project_id": proj_id,
                "route_context": "/projects/workbench",
                "history": [{"role": "user", "content": "Hi"}],
            },
        )
        assert chat_ok.status_code == 200
        chat_body = chat_ok.json()
        assert "GEO-001" in chat_body["referenced_rule_ids"]
        assert "BOQ-001" in chat_body["referenced_rule_ids"]
        assert str(dpr_dir) not in chat_body["reply"]
        assert "gpt-6.2-sol" not in chat_body["reply"].lower()
        assert fake_chat_client.responses.calls[0]["store"] is False


async def test_vercel_serverless_config_fallback_and_sync_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Vercel Services config, /tmp storage, DB cold init, and OpenAI fallback."""
    # 1. Quoted API key sanitization & serverless writable /tmp resolution
    monkeypatch.setenv("VERCEL", "1")
    serverless_settings = Settings(
        openai_api_key='  "sk-vercel-test-key"  ',  # type: ignore[arg-type]
        data_dir=Path("./data"),
        sqlite_db_path=Path("./data/chainageverify.db"),
    )
    assert serverless_settings.openai_key_configured is True
    assert serverless_settings.openai_api_key.get_secret_value() == "sk-vercel-test-key"
    assert serverless_settings.is_serverless is True
    assert serverless_settings.resolve_path(serverless_settings.data_dir) == (
        SERVERLESS_TMP_ROOT.resolve()
    )
    assert serverless_settings.resolve_path(serverless_settings.sqlite_db_path) == (
        (SERVERLESS_TMP_ROOT / "chainageverify.db").resolve()
    )

    # 2. Cold DB lazy auto-initialization when connection() runs before initialize()
    cold_db_path = tmp_path / "cold_start" / "cv.db"
    cold_db = Database(cold_db_path)
    async with cold_db.connection() as conn:
        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='projects'"
        ) as cur:
            assert await cur.fetchone() is not None

    # 3. Root vercel.json defines single-project Vercel Services wiring
    repo_root = Path(__file__).resolve().parent.parent.parent
    vercel_cfg = json.loads((repo_root / "vercel.json").read_text(encoding="utf-8"))
    assert "services" in vercel_cfg
    assert vercel_cfg["services"]["frontend"]["root"] == "frontend/"
    assert vercel_cfg["services"]["backend"]["root"] == "backend/"
    assert vercel_cfg["services"]["backend"]["entrypoint"] == "main.py"
    assert any(
        r.get("source") == "/api/(.*)" and r.get("destination", {}).get("service") == "backend"
        for r in vercel_cfg["rewrites"]
    )
    assert not (repo_root / "frontend" / "vercel.json").exists()

    # 4. Synchronous audit completion under serverless + OpenAI NotFoundError model fallback
    dpr_dir = tmp_path / "dpr_srv"
    _build_sample_dpr_folder(dpr_dir)

    app_settings = Settings(
        openai_api_key="sk-vercel-test-key",  # type: ignore[arg-type]
        data_dir=tmp_path / "data_srv",
        sqlite_db_path=tmp_path / "data_srv" / "chainageverify.db",
    )
    app = create_app(app_settings)
    await app.state.db.initialize()

    attempted_models: list[str] = []

    class _FallbackResponses:
        async def create(self, **kwargs: Any) -> Any:
            model_id = str(kwargs["model"])
            attempted_models.append(model_id)
            if model_id == "gpt-6.2-sol":
                req = httpx.Request("POST", "https://api.openai.com/v1/responses")
                resp: Any = httpx.Response(404, request=req)
                raise openai.NotFoundError("model_not_found", response=resp, body=None)
            return type(
                "_Resp",
                (),
                {"output_text": "GEO-001 indicates tight radius against IRC:SP:84-2019."},
            )()

        async def parse(self, **kwargs: Any) -> Any:
            raise AssertionError("parse should not run without mocks")

    app.state.chat_openai_client = type(
        "_FallbackClient", (), {"responses": _FallbackResponses()}
    )()
    app.state.llm_client = LlmClient(settings=app_settings, openai_client=None)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Ingest + trigger audit inline on serverless
        ing = await client.post(
            "/api/v1/projects/ingest-local",
            json={"name": "Vercel Services E2E", "directory_path": str(dpr_dir)},
        )
        assert ing.status_code == 201
        pid = ing.json()["project"]["id"]

        trig = await client.post(
            f"/api/v1/projects/{pid}/audit",
            json={"force_reextract": False, "enable_cad_tile_sniper": False},
        )
        assert trig.status_code == 202
        assert trig.json()["status"] == "COMPLETED"

        # /api health alias also works
        api_root = await client.get("/api")
        assert api_root.status_code == 200
        assert api_root.json()["openai_key_configured"] is True

        # Chat model fallback succeeds on second candidate model and caches unavailable primary
        chat_res = await client.post(
            "/api/v1/chat",
            json={"message": "Explain GEO-001 briefly", "project_id": pid},
        )
        assert chat_res.status_code == 200
        assert "GEO-001" in chat_res.json()["referenced_rule_ids"]
        assert len(attempted_models) == 2
        assert attempted_models[0] == "gpt-6.2-sol"
        assert attempted_models[1] == "gpt-4.1"

        # Second call under the same API key skips already-known-unavailable gpt-6.2-sol
        attempted_models.clear()
        chat_res_2 = await client.post(
            "/api/v1/chat",
            json={"message": "Summarize GEO-001", "project_id": pid},
        )
        assert chat_res_2.status_code == 200
        assert attempted_models == ["gpt-4.1"]
