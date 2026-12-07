"""Unit tests for Indian numbers, Excel BOQ/Curve, KMZ, PPTX, PDF, Profiler, and SQLite."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import openpyxl  # type: ignore[import-untyped]
import pymupdf as fitz
import pytest
from pptx import Presentation
from pptx.util import Inches
from pyproj import Geod

from backend.config import Settings
from backend.db.database import init_db
from backend.ingest.excel_parser import (
    _iter_sheet_rows_bounded,
    extract_excel_context_rows,
    parse_cost_estimate,
    parse_curve_report,
    parse_indian_number,
)
from backend.ingest.kmz_parser import parse_kmz_alignment
from backend.ingest.pdf_streamer import (
    PdfPageContent,
    render_page_crop,
    search_pdf_pages_for_terms,
    stream_pdf_pages,
)
from backend.ingest.pptx_parser import parse_appraisal_pptx
from backend.ingest.profiler import (
    classify_artifact,
    clean_directory_path,
    compute_sha256,
    extract_revision_tag,
    profile_directory,
    scan_pdf_density,
)
from backend.llm.extractors import extract_structures_deterministic
from backend.rules.models import BoqItemRecord, VerificationBundle
from backend.rules.suite_boq import run_boq_suite


def _inject_cached_formula_values(
    xlsx_path: Path,
    sheet_xml_member: str,
    cell_cached_values: dict[str, str],
) -> None:
    """Inject Excel cached ``<v>`` tags into formula cells to simulate Excel-saved workbooks."""
    ns_uri = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ET.register_namespace("", ns_uri)

    tmp_zip = xlsx_path.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(tmp_zip, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == sheet_xml_member:
                root = ET.fromstring(data)
                for cell_el in root.iter(f"{{{ns_uri}}}c"):
                    ref = cell_el.attrib.get("r")
                    if ref in cell_cached_values:
                        cell_el.attrib.pop("t", None)
                        existing_v = cell_el.find(f"{{{ns_uri}}}v")
                        if existing_v is None:
                            existing_v = ET.SubElement(cell_el, f"{{{ns_uri}}}v")
                        existing_v.text = cell_cached_values[ref]
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            zout.writestr(item, data)
    tmp_zip.replace(xlsx_path)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,25,000.00", 125000.0),
        ("12,34,567.89", 1234567.89),
        ("(1,250.00)", -1250.0),
        ("Rs. 1,25,000/-", 125000.0),
        ("(Rs. 1,250.00)", -1250.0),
        ("\u20b9 9,87,654.32", 987654.32),
        ("INR 45,000", 45000.0),
        (125000, 125000.0),
        (12.75, 12.75),
    ],
)
def test_parse_indian_number_valid(raw: Any, expected: float) -> None:
    assert parse_indian_number(raw) == pytest.approx(expected)


def test_parse_indian_number_invalid() -> None:
    assert parse_indian_number(None) is None
    assert parse_indian_number(True) is None
    assert parse_indian_number(math.nan) is None
    assert parse_indian_number("-") is None
    assert parse_indian_number("N/A") is None
    assert parse_indian_number("Km 12+450") is None
    assert parse_indian_number("Box Culvert 2x3m") is None


def test_parse_cost_estimate_dual_mode_and_subtotals(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "Cost Estimate R4.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bill-01 Pavement"
    ws.append(["NHAI DPR COST ESTIMATE"])
    ws.append([])
    ws.append(["Item No", "Description", "Unit", "Quantity", "Rate (Rs)", "Amount (Rs)"])
    ws.append(["1.01", "Granular Sub Base (GSB)", "Cum", "1,000", "Rs. 1,250.00/-", "=D4*E4"])
    ws.append(["1.02", "Total station survey for alignment", "Km", 10, 5000, "=D5*E5"])
    ws.append(["", "Sub-Total Bill 01", "", "", "", "=SUM(F4:F5)"])
    ws.append(["", "Carried Over to Abstract", "", "", "", "=F6"])

    ws_abs = wb.create_sheet("Abstract")
    ws_abs.append(["Sl. No", "Particulars", "Amount"])
    ws_abs.append(["1", "Brought Forward from Bill 01", "=F7"])
    ws_abs.append(["", "Grand Total", "=SUBTOTAL(9, C2:C2)"])
    wb.save(xlsx_path)
    wb.close()

    # Inject cached values on Bill-01 (F4 intentionally stale 999999 vs 1000*1250=1250000)
    _inject_cached_formula_values(
        xlsx_path,
        "xl/worksheets/sheet1.xml",
        {
            "F4": "999999.00",
            "F5": "50000.00",
            "F6": "1049999.00",
            "F7": "1049999.00",
        },
    )
    _inject_cached_formula_values(
        xlsx_path,
        "xl/worksheets/sheet2.xml",
        {
            "C2": "1049999.00",
            "C3": "1049999.00",
        },
    )

    result = parse_cost_estimate(xlsx_path, project_id="proj-1", file_id="file-boq")
    items = result.boq_items
    assert len(items) == 6

    gsb = items[0]
    assert gsb.item_code == "1.01"
    assert gsb.quantity == pytest.approx(1000.0)
    assert gsb.rate == pytest.approx(1250.0)
    assert gsb.formula_str == "=D4*E4"
    assert gsb.cached_amount == pytest.approx(999999.0)
    assert gsb.is_subtotal == 0

    survey = items[1]
    assert survey.description == "Total station survey for alignment"
    assert survey.is_subtotal == 0

    subtotal_row = items[2]
    assert subtotal_row.is_subtotal == 1
    assert subtotal_row.formula_str == "=SUM(F4:F5)"

    carried_row = items[3]
    assert carried_row.is_subtotal == 1

    bf_row = items[4]
    assert bf_row.sheet_name == "Abstract"
    assert bf_row.is_subtotal == 1

    grand_total = items[5]
    assert grand_total.is_subtotal == 1
    assert grand_total.formula_str == "=SUBTOTAL(9, C2:C2)"

    spans_by_id = {sp.id: sp for sp in result.provenance_spans}
    gsb_span = spans_by_id[gsb.provenance_id]
    assert gsb_span.location_ref == "Bill-01 Pavement!F4"
    assert gsb_span.cell_ref == "F4"
    assert gsb_span.sheet_name == "Bill-01 Pavement"
    assert "=D4*E4" in gsb_span.raw_text

    ctx_rows = extract_excel_context_rows(xlsx_path, "Bill-01 Pavement", row_num=5, radius=1)
    assert len(ctx_rows) == 3
    assert any("Granular Sub Base" in cell for cell in ctx_rows[0])


def test_parse_curve_report_workbook(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "Curve_Report_R2.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Horizontal Curves"
    ws.append(["Curve Geometry Report", "Design Speed: 100 kmph"])
    ws.append(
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
    ws.append(["HC-1", "12+450", "12+300", "12+600", "1,200", "25\u00b0 30' 00\"", 65, "5.0%", 0.6])
    ws.append(["HC-2", "18.250", "18+100", "18+400", 280, 32.4, 45, 7.0, 0.9])
    wb.save(xlsx_path)
    wb.close()

    res = parse_curve_report(xlsx_path, project_id="proj-1", file_id="file-curve")
    assert len(res.curves) == 2

    c1, c2 = res.curves
    assert c1.curve_no == "HC-1"
    assert c1.chainage_system == "design"
    assert c1.hip_chainage_m == pytest.approx(12450.0)
    assert c1.radius_m == pytest.approx(1200.0)
    assert c1.deflection_deg == pytest.approx(25.5)
    assert c1.transition_len_m == pytest.approx(65.0)
    assert c1.superelevation_pct == pytest.approx(5.0)
    assert c1.extra_widening_m == pytest.approx(0.6)
    assert c1.design_speed_kmph == pytest.approx(100.0)

    assert c2.hip_chainage_m == pytest.approx(18250.0)
    assert c2.radius_m == pytest.approx(280.0)

    span = res.provenance_spans[0]
    assert span.location_ref == "Horizontal Curves!3"
    assert span.sheet_name == "Horizontal Curves"
    assert "HC-1" in span.raw_text


def test_parse_kmz_and_kml_geodesic_and_enu(tmp_path: Path) -> None:
    coords = [
        (73.3000, 21.6000, 45.0),
        (73.3500, 21.6200, 52.0),
        (73.4000, 21.6400, 48.0),
    ]
    geod = Geod(ellps="WGS84")
    _, _, d01 = geod.inv(coords[0][0], coords[0][1], coords[1][0], coords[1][1])
    _, _, d12 = geod.inv(coords[1][0], coords[1][1], coords[2][0], coords[2][1])
    expected_len = float(d01) + float(d12)

    coord_str = " ".join(f"{lon},{lat},{ele}" for lon, lat, ele in coords)
    kml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark>
      <name>ROW Tick</name>
      <LineString><coordinates>73.30,21.60,0 73.3001,21.6001,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <name>Proposed Alignment Centerline</name>
      <LineString><coordinates>{coord_str}</coordinates></LineString>
    </Placemark>
  </Document>
</kml>"""

    kmz_path = tmp_path / "Alignment R11.kmz"
    with zipfile.ZipFile(kmz_path, "w") as zf:
        zf.writestr("doc.kml", kml_content)

    kmz_res = parse_kmz_alignment(kmz_path, project_id="proj-1", file_id="file-kmz")
    assert kmz_res.alignment.point_count == 3
    assert kmz_res.alignment.geodesic_length_m == pytest.approx(expected_len, abs=0.05)
    assert kmz_res.alignment.points[0].chainage_m == pytest.approx(0.0)
    assert kmz_res.alignment.points[-1].chainage_m == pytest.approx(expected_len, abs=0.05)

    # Centroid-relative ENU coordinates average near 0 (within convergence over 11 km)
    mean_x = sum(p.x for p in kmz_res.alignment.points) / 3.0
    mean_y = sum(p.y for p in kmz_res.alignment.points) / 3.0
    mean_z = sum(p.z for p in kmz_res.alignment.points) / 3.0
    assert abs(mean_x) < 1.0
    assert abs(mean_y) < 1.0
    assert abs(mean_z) < 0.01
    assert len(kmz_res.provenance_spans) == 1
    assert kmz_res.provenance_spans[0].location_ref == "doc.kml#LineString"

    # Also verify gx:Track KML support
    gx_kml = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2" xmlns:gx="http://www.google.com/kml/ext/2.2">
  <Document>
    <Placemark>
      <name>Track Alignment</name>
      <gx:Track>
        <gx:coord>73.3000 21.6000 45.0</gx:coord>
        <gx:coord>73.3500 21.6200 52.0</gx:coord>
      </gx:Track>
    </Placemark>
  </Document>
</kml>"""
    kml_path = tmp_path / "track.kml"
    kml_path.write_text(gx_kml, encoding="utf-8")
    kml_res = parse_kmz_alignment(kml_path, project_id="proj-1", file_id="file-kml")
    assert kml_res.alignment.point_count == 2
    assert kml_res.alignment.geodesic_length_m == pytest.approx(float(d01), abs=0.05)


def test_parse_appraisal_pptx(tmp_path: Path) -> None:
    pptx_path = tmp_path / "Appraisal Deck R02.pptx"
    prs = Presentation()
    slide1 = prs.slides.add_slide(prs.slide_layouts[5])
    box = slide1.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2))
    tf = box.text_frame
    tf.text = "Project Length: 46.21 Km"
    p2 = tf.add_paragraph()
    p2.text = "Total Project Cost: Rs. 1,245.60 Cr"

    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    rows_data = [
        ("Structure Type", "Proposed Count"),
        ("Box Culverts", "28"),
        ("Pipe Culverts", "14"),
        ("Minor Bridges", "9"),
        ("Major Bridges", "2"),
        ("VUP", "4"),
        ("LVUP", "3"),
        ("ROB", "1"),
        ("Junctions", "16"),
        ("Bus Bays", "12"),
    ]
    table_shape = slide2.shapes.add_table(
        len(rows_data), 2, Inches(1), Inches(1), Inches(6), Inches(4)
    )
    table = table_shape.table
    for r_i, (k, v) in enumerate(rows_data):
        table.cell(r_i, 0).text = k
        table.cell(r_i, 1).text = v
    prs.save(str(pptx_path))

    res = parse_appraisal_pptx(pptx_path, project_id="proj-1", file_id="file-ppt")
    assert len(res.slides) == 2
    assert res.summary_kpi is not None
    assert res.summary_kpi.total_length_m == pytest.approx(46210.0)
    assert res.summary_kpi.total_cost_cr == pytest.approx(1245.6)
    assert res.summary_kpi.culvert_count == 42
    assert res.summary_kpi.minor_bridge_count == 9
    assert res.summary_kpi.major_bridge_count == 2
    assert res.summary_kpi.vup_count == 4
    assert res.summary_kpi.lvup_count == 3
    assert res.summary_kpi.rob_count == 1
    assert res.summary_kpi.junction_count == 16
    assert res.summary_kpi.bus_bay_count == 12
    assert any(sp.location_ref == "Slide 2!T1!R2" for sp in res.provenance_spans)


async def test_database_wal_schema_profiler_and_pdf_streamer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "db" / "chainageverify.db"
    db = await init_db(db_path)

    async with db.connection() as conn:
        async with conn.execute("PRAGMA journal_mode;") as cur:
            mode_row = await cur.fetchone()
            assert mode_row is not None
            assert str(mode_row[0]).lower() == "wal"

        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table';"
        ) as cur:
            tables = {str(r[0]) for r in await cur.fetchall()}

        expected_tables = {
            "projects",
            "manifest_files",
            "provenance_spans",
            "chainage_mapping",
            "tcs_segments",
            "curves",
            "structures",
            "boq_items",
            "alignment_geometry",
            "audit_runs",
            "findings",
            "llm_cache",
            "eval_runs",
            "traffic_surveys",
            "pavement_designs",
            "summary_kpis",
        }
        assert expected_tables.issubset(tables)

    # Create a mixed DPR folder with vector PDF + scanned/blank PDF page + Excel
    dpr_dir = tmp_path / "dpr_pkg"
    dpr_dir.mkdir()
    pdf_path = dpr_dir / "Schedule B Rev 4.pdf"
    doc: Any = fitz.open()  # type: ignore[no-untyped-call]
    page1 = doc.new_page(width=595, height=842)
    page1.insert_text(
        (72, 72),
        "Schedule B: Box Culvert at Km 12+450 and Minor Bridge at Km 15+200.",
    )
    doc.new_page(width=595, height=842)  # Low-text / scanned fallback page
    doc.save(str(pdf_path))
    doc.close()

    # Ignore lock files
    (dpr_dir / "~$temp.xlsx").write_text("lock", encoding="utf-8")

    cfg = Settings(data_dir=tmp_path / "data", sqlite_db_path=db_path)
    profiled = profile_directory(dpr_dir, settings=cfg)
    assert len(profiled) == 1
    pf = profiled[0]
    assert pf.tier == 2
    assert pf.artifact_role == "SCHEDULE_B"
    assert pf.revision_tag == "Rev 4"
    assert pf.page_or_sheet_count == 2
    assert pf.scanned_page_count == 1
    assert pf.sha256 == compute_sha256(pdf_path)

    assert extract_revision_tag("Alignment R11.kmz") == "R11"
    assert extract_revision_tag("Appraisal Deck R02.pptx") == "R02"
    assert extract_revision_tag("Road_DPR.pdf") is None

    streamed = list(stream_pdf_pages(pdf_path, extract_tables=False, min_text_chars_per_page=40))
    assert len(streamed) == 2
    assert streamed[0].needs_vision is False
    assert streamed[1].needs_vision is True
    assert search_pdf_pages_for_terms(pdf_path, ["12+450"]) == [1]

    crop = render_page_crop(
        pdf_path,
        page_num=1,
        project_id="proj-1",
        data_dir=tmp_path / "data",
        dpi=150,
    )
    assert crop.file_path.exists()
    assert crop.size_bytes < 20 * 1024 * 1024
    assert crop.file_path.parent == (tmp_path / "data" / "crops" / "proj-1").resolve()

    # Exercise pdfplumber single-page table extraction on a real drawn grid table
    table_pdf = tmp_path / "tcs_table.pdf"
    tdoc: Any = fitz.open()  # type: ignore[no-untyped-call]
    tpage = tdoc.new_page(width=595, height=400)
    # Draw a 2x2 grid so pdfplumber detects cells deterministically
    for x in (50, 220, 400):
        tpage.draw_line((x, 50), (x, 110))
    for y in (50, 80, 110):
        tpage.draw_line((50, y), (400, y))
    tpage.insert_text((60, 70), "Chainage")
    tpage.insert_text((230, 70), "TCS Type")
    tpage.insert_text((60, 100), "Km 0+000 - Km 5+000")
    tpage.insert_text((230, 100), "TCS-1 (4 Lane)")
    tdoc.save(str(table_pdf))
    tdoc.close()

    table_pages = list(stream_pdf_pages(table_pdf, extract_tables=True, min_text_chars_per_page=10))
    assert len(table_pages) == 1
    assert len(table_pages[0].tables) >= 1
    flat_cells = [cell for row in table_pages[0].tables[0] for cell in row]
    assert any("TCS-1" in c for c in flat_cells)

    # Exercise auto-DPI/PIL size bound enforcement
    bounded_crop = render_page_crop(
        table_pdf,
        page_num=1,
        project_id="proj-1",
        data_dir=tmp_path / "data",
        dpi=200,
        max_bytes=4096,
        file_tag="bounded_tcs",
    )
    assert bounded_crop.file_path.exists()
    assert bounded_crop.size_bytes < 4096

    # Exercise tier classification and comma-separated CORS parsing
    assert classify_artifact("Schedule_A.pdf", "Schedule_A.pdf", ".pdf", 1024) == (2, "SCHEDULE_A")
    assert classify_artifact("TCS_Schedule.pdf", "TCS_Schedule.pdf", ".pdf", 1024) == (
        2,
        "TCS_SCHEDULE",
    )
    assert classify_artifact("Draft_DPR_R1.pdf", "Draft_DPR_R1.pdf", ".pdf", 1024) == (
        3,
        "DRAFT_DPR",
    )
    assert classify_artifact("Pavement_Design.pdf", "Pavement_Design.pdf", ".pdf", 1024) == (
        3,
        "PAVEMENT_DESIGN",
    )
    assert classify_artifact("Traffic_Survey.pdf", "Traffic_Survey.pdf", ".pdf", 1024) == (
        3,
        "TRAFFIC_SURVEY",
    )
    assert classify_artifact("Plan_and_Profile.pdf", "Plan_and_Profile.pdf", ".pdf", 1024) == (
        4,
        "PLAN_PROFILE_CAD",
    )
    assert classify_artifact("Large_Schedule.pdf", "Large_Schedule.pdf", ".pdf", 35 * 1024 * 1024)[
        0
    ] == 4

    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    cors_cfg = Settings()
    assert cors_cfg.cors_origins == ["http://localhost:3000", "http://127.0.0.1:3000"]

    with pytest.raises(ValueError):
        render_page_crop(
            pdf_path,
            page_num=1,
            project_id="../escape",
            data_dir=tmp_path / "data",
        )


def test_indian_highway_curve_hardening_and_bounded_rows(tmp_path: Path) -> None:
    """Reject Excel errors, flatten multi-row headers, coalesce triplets, dedupe HCR tabs."""
    for err in ("#REF!", "#N/A", "#VALUE!", "#DIV/0!", "#NAME?", "#NUM!"):
        assert parse_indian_number(err) is None

    wb = openpyxl.Workbook()
    ws_hcr = wb.active
    ws_hcr.title = "HCR "
    # Multi-row merged style header spanning rows 2 and 3
    ws_hcr.append(["NH-753B Horizontal Curve Report"])
    ws_hcr.append(
        [
            "Curve No",
            "Start",
            "End",
            "Hand of Arc",
            "Type",
            "Radius",
            "Transition",
            "Superelevation",
            "Design Speed",
        ]
    )
    ws_hcr.append(
        [
            "",
            "Station",
            "Station",
            "",
            "",
            "(m)",
            "Length",
            "(%)",
            "",
        ]
    )
    # Row 4: Straight tangent Line (must be skipped)
    ws_hcr.append(["", "116+670.00m", "119+149.35m", "", "Line", "#REF!", "-", "-", "100 km/h"])
    # Rows 5-7: Spiral-Curve-Spiral triplet (Entry Spiral -> Circular Arc -> Exit Spiral)
    ws_hcr.append(
        [
            "HC-1",
            "119+149.35m",
            "119+224.35m",
            "Right",
            "Spiral-Curve-Spiral",
            "",
            "75.000m",
            "5.0%",
            "100 km/h",
        ]
    )
    ws_hcr.append(
        [
            "HC-1",
            "119+224.35m",
            "119+400.00m",
            "Right",
            "Spiral-Curve-Spiral",
            "8696.348m",
            "",
            "5.0%",
            "100 km/h",
        ]
    )
    ws_hcr.append(
        [
            "HC-1",
            "119+400.00m",
            "119+485.00m",
            "Right",
            "Spiral-Curve-Spiral",
            "",
            "85.000m",
            "5.0%",
            "100 km/h",
        ]
    )

    # Duplicate raw Civil 3D dump tab that should be skipped since 'HCR ' succeeded
    ws_raw = wb.create_sheet("HCR Data ")
    ws_raw.append(
        ["Curve No", "Start Station", "End Station", "Type", "Radius", "Transition Length"]
    )
    ws_raw.append(["HC-1", "119+149.35m", "119+485.00m", "Curve", "300.000m", "75.000m"])

    xlsx_path = tmp_path / "Curve_NH753B.xlsx"
    wb.save(xlsx_path)

    res = parse_curve_report(xlsx_path, project_id="p-curve", file_id="curve-nh")
    assert len(res.curves) == 1
    c = res.curves[0]
    assert c.curve_no == "HC-1"
    assert c.start_ch_m == pytest.approx(119149.35)
    assert c.end_ch_m == pytest.approx(119485.0)
    assert c.radius_m == pytest.approx(8696.348)
    # Conservative min of entry (75.0) and exit (85.0) transitions
    assert c.transition_len_m == pytest.approx(75.0)
    assert c.superelevation_pct == pytest.approx(5.0)
    assert c.design_speed_kmph == 100.0

    # Verify bounded row iterator stops after trailing blank streak
    wb2 = openpyxl.Workbook(write_only=True)
    ws2 = wb2.create_sheet("BlankTail")
    ws2.append(["Header", "Value"])
    for _ in range(150):
        ws2.append([None, None])
    ws2.append(["WayAfterTail", 999])
    tail_xlsx = tmp_path / "tail.xlsx"
    wb2.save(tail_xlsx)
    wb_ro = openpyxl.load_workbook(tail_xlsx, read_only=True, data_only=True)
    try:
        rows = _iter_sheet_rows_bounded(wb_ro["BlankTail"], max_empty_streak=50, max_rows=5000)
        assert len(rows) == 1
    finally:
        wb_ro.close()


def test_boq_unit_dot_currency_scaling_and_recap_subtotals(tmp_path: Path) -> None:
    """Detect 'Unit.', scale Rs. Cr. vs Rs., tag RECAP is_subtotal=1 without false duplicate."""
    wb = openpyxl.Workbook()
    ws_abs = wb.active
    ws_abs.title = "Abs-01"
    ws_abs.append(["Abstract of Road Works (Amount in Rs.)"])
    ws_abs.append(["Item No", "Description", "Unit.", "Qty", "Rate", "Amount"])
    ws_abs.append(["1.01", "Granular Sub-base Grade-V", "Cum", 1000, 1200, 1200000])
    ws_abs.append(["TOTAL", "Total Abs-01", "", "", "", "=SUM(F3:F3)"])

    ws_recap = wb.create_sheet("RECAP (HAM)")
    ws_recap.append(["RECAPITULATION SUMMARY"])
    ws_recap.append(["Bill No", "Description", "Amount (Rs.)", "Amount (Rs. Cr.)"])
    ws_recap.append(["Bill-01", "Road Works Abs-01", 1200000, 0.12])
    ws_recap.append(["TOTAL", "Total Civil Cost", "=SUM(C3:C3)", "=SUM(D3:D3)"])

    xlsx_path = tmp_path / "NH_Estimate.xlsx"
    wb.save(xlsx_path)
    _inject_cached_formula_values(
        xlsx_path,
        "xl/worksheets/sheet1.xml",
        {"F4": "1200000"},
    )
    _inject_cached_formula_values(
        xlsx_path,
        "xl/worksheets/sheet2.xml",
        {"C4": "1200000", "D4": "0.12"},
    )

    res = parse_cost_estimate(xlsx_path, project_id="p-est", file_id="est-1")
    abs_leaf = [b for b in res.boq_items if b.sheet_name == "Abs-01" and b.is_subtotal == 0]
    assert len(abs_leaf) == 1
    assert abs_leaf[0].unit == "Cum"
    assert abs_leaf[0].cached_amount == pytest.approx(1200000.0)

    recap_rows = [b for b in res.boq_items if b.sheet_name == "RECAP (HAM)"]
    assert len(recap_rows) >= 2
    assert all(b.is_subtotal == 1 for b in recap_rows)

    boq_records = tuple(
        BoqItemRecord(
            id=b.id,
            sheet_name=b.sheet_name,
            row_num=b.row_num,
            item_code=b.item_code,
            description=b.description,
            normalized_desc=b.normalized_desc,
            unit=b.unit,
            quantity=b.quantity,
            rate=b.rate,
            cached_amount=b.cached_amount,
            formula_str=b.formula_str,
            is_subtotal=b.is_subtotal,
            provenance_id=b.provenance_id,
        )
        for b in res.boq_items
    )
    bundle = VerificationBundle(
        project_id="p-recap",
        irc_standard="IRC_SP_84_2019",
        boq_items=boq_records,
    )
    boq_findings = run_boq_suite(bundle)
    assert boq_findings == []


def test_multi_placemark_kmz_segments_ticks_and_reversed_chaining(tmp_path: Path) -> None:
    """Exclude Point/Polygon and 3m ticks, chain reversed touching lines, preserve air gaps."""
    kml = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark><name>Camp Point</name>
      <Point><coordinates>73.000,21.000,10</coordinates></Point>
    </Placemark>
    <Placemark><name>PROW Boundary</name>
      <Polygon><outerBoundaryIs><LinearRing><coordinates>
        73.0,21.0,0 73.1,21.0,0 73.1,21.1,0 73.0,21.0,0
      </coordinates></LinearRing></outerBoundaryIs></Polygon>
    </Placemark>
    <Placemark><name>8FDE:0</name>
      <LineString><coordinates>73.00000,21.00000,0 73.00001,21.00001,0</coordinates></LineString>
    </Placemark>
    <Placemark><name>8FE1:1</name>
      <LineString><coordinates>73.000,21.000,100 73.050,21.000,102</coordinates></LineString>
    </Placemark>
    <Placemark><name>8FE1:2</name>
      <LineString><coordinates>73.100,21.000,105 73.050,21.000,102</coordinates></LineString>
    </Placemark>
    <Placemark><name>Bypass Loop</name>
      <LineString><coordinates>73.200,21.000,110 73.220,21.000,112</coordinates></LineString>
    </Placemark>
  </Document>
</kml>"""
    kmz_path = tmp_path / "NH_Multi.kmz"
    with zipfile.ZipFile(kmz_path, "w") as zf:
        zf.writestr("doc.kml", kml)

    parsed = parse_kmz_alignment(kmz_path, project_id="p-kmz", file_id="kmz-1")
    alg = parsed.alignment
    assert len(alg.segments) == 2
    assert len(alg.segments[0]) == 3  # 8FE1:1 + reversed 8FE1:2 chained seamlessly
    assert len(alg.segments[1]) == 2  # Disjoint Bypass Loop preserved separately

    geod = Geod(ellps="WGS84")
    _, _, d1 = geod.inv(73.000, 21.000, 73.050, 21.000)
    _, _, d2 = geod.inv(73.050, 21.000, 73.100, 21.000)
    _, _, d3 = geod.inv(73.200, 21.000, 73.220, 21.000)
    # Must NOT include the ~10.4 km air gap between 73.100 and 73.200
    assert alg.geodesic_length_m == pytest.approx(d1 + d2 + d3, rel=1e-4)

    payload = alg.to_points_json()
    assert "\"segments\"" in payload
    assert "\"points\"" in payload


def test_profiler_path_clean_ignores_lockfiles_and_large_pdf_sampling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clean Windows quotes, skip lock/dot files, and stratified-sample large CAD PDFs."""
    assert clean_directory_path('  "C:\\DPR\\NH 753B"  ') == "C:\\DPR\\NH 753B"
    assert clean_directory_path("'/tmp/dpr'") == "/tmp/dpr"

    root = tmp_path / "nh_pkg"
    root.mkdir()
    (root / "~$Cost_Estimate.xlsx").write_bytes(b"lock")
    (root / ".DS_Store").write_bytes(b"mac")
    (root / "Thumbs.db").write_bytes(b"win")
    (root / ".git").mkdir()
    (root / ".git" / "ignored.pdf").write_bytes(b"%PDF")

    cad_pdf = root / "Plan_and_Profile_CAD.pdf"
    doc: Any = fitz.open()  # type: ignore[no-untyped-call]
    for idx in range(10):
        pg = doc.new_page(width=400, height=300)
        if idx % 2 == 0:
            pg.insert_text((20, 40), "PROPOSED HORIZONTAL ALIGNMENT CHAINAGE " * 5)
    doc.save(str(cad_pdf))
    doc.close()

    # Force LARGE_CAD_SAMPLE_THRESHOLD_BYTES below cad_pdf size to exercise 5-page sampling
    monkeypatch.setattr("backend.ingest.profiler.LARGE_CAD_SAMPLE_THRESHOLD_BYTES", 100)
    total, scanned = scan_pdf_density(cad_pdf, min_text_chars_per_page=80)
    assert total == 10
    assert 0 <= scanned <= 10

    files = profile_directory(f'"{root}"')
    names = [f.file_name for f in files]
    assert names == ["Plan_and_Profile_CAD.pdf"]


def test_excel_formula_unit_cleanup_and_structure_gating(tmp_path: Path) -> None:
    """Fix 4 & 5: Strip formula strings in BOQ units, isolate Schedule C/Draft DPR structures."""
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Abs-MCW(Wid)"
    ws1.append(["Sr. No.", "Description", "Unit", "Quantity", "Rate", "Amount"])
    ws1.append(["1", "PCC M20 for drain headwall", "=+'Mes-MCW(Wid)'!J71", 10.0, 5000.0, 50000.0])
    ws1.append(["2", "#REF!", "Cum", 10.0, 100.0, 1000.0])

    ws_ref = wb.create_sheet("Mes-MCW(Wid)")
    for _ in range(70):
        ws_ref.append([""] * 10)
    ws_ref.cell(row=71, column=10, value="Cum")

    xlsx_path = tmp_path / "Cost_Estimate.xlsx"
    wb.save(xlsx_path)

    boq_res = parse_cost_estimate(xlsx_path, project_id="p-ex", file_id="f-ex")
    pcc_item = next(it for it in boq_res.boq_items if "PCC M20" in it.description)
    assert pcc_item.unit == "Cum"

    sc_state: dict[str, Any] = {}
    sc_signs = PdfPageContent(
        page_num=6,
        text="Road Signs Height Limit signs At VUP/LVUP locations 40",
        char_count=55,
        needs_vision=False,
        tables=[[["1", "Height Limit signs", "40", "At VUP/LVUP locations"]]],
    )
    sc_fac = PdfPageContent(
        page_num=18,
        text=(
            "6.1 Bus Shelters\n"
            "Bus Bays shall be provided at 07 locations as mentioned in plan.\n"
            "8. Highway Lighting"
        ),
        char_count=90,
        needs_vision=False,
        tables=[
            [
                ["Sr. No.", "From", "Side", "Nos.", "Remarks"],
                ["13", "147+280", "LHS", "1", "-"],
                ["14", "147+540", "RHS", "1", "-"],
            ]
        ],
    )
    res_signs = extract_structures_deterministic(
        sc_signs, struct_state=sc_state, source_role="SCHEDULE_C"
    )
    res_fac = extract_structures_deterministic(
        sc_fac, struct_state=sc_state, source_role="SCHEDULE_C"
    )
    assert len(res_signs.structures) == 0
    assert len(res_fac.structures) == 2
    assert all(s.structure_type == "BUS_SHELTER" for s in res_fac.structures)
    assert res_fac.bus_bay_count_stated == 7

    dpr_state: dict[str, Any] = {}
    dpr_p57 = PdfPageContent(
        page_num=57,
        text="Table 14-1 Salient features and key financial aspects of the project road",
        char_count=72,
        needs_vision=False,
        tables=[
            [
                ["Design Length", "56.23 km", ""],
                ["Proposed features", "Current road", "Proposed"],
                ["Major Junctions (Nos.)", "05", "03"],
                ["Minor Junctions (Nos.)", "45", "49"],
                ["Major Bridges (Nos.)", "01", "05"],
                ["Minor Bridges (Nos.)", "21", "26"],
                ["Box Culverts (Nos.)", "21", "92"],
            ]
        ],
    )
    dpr_p58 = PdfPageContent(
        page_num=58,
        text="Table 14-1 continued",
        char_count=22,
        needs_vision=False,
        tables=[
            [
                ["Pipe Culverts (Nos.)", "71", "22"],
                ["Vehicular Underpass (Nos.)", "-", "07"],
                ["Light Vehicular Underpass (Nos.)", "-", "12"],
                ["Bus Bays/Shelters (Nos.)", "-", "07 Bays / 20 Shelter"],
            ]
        ],
    )
    _ = extract_structures_deterministic(dpr_p57, struct_state=dpr_state, source_role="DRAFT_DPR")
    ext_dpr = extract_structures_deterministic(
        dpr_p58, struct_state=dpr_state, source_role="DRAFT_DPR"
    )
    assert ext_dpr.total_length_km == pytest.approx(56.23)
    assert ext_dpr.culvert_count_stated == 114
    assert ext_dpr.junction_count_stated == 52
    assert ext_dpr.major_bridge_count_stated == 5
    assert ext_dpr.minor_bridge_count_stated == 26
    assert ext_dpr.vup_count_stated == 7
    assert ext_dpr.lvup_count_stated == 12
    assert ext_dpr.bus_bay_count_stated == 7


def test_distinct_srno_curve_row_alignment_and_trimmed_hcr_context(tmp_path: Path) -> None:
    """Distinct Sr. No. spiral rows bind strictly to curve row chainage with trimmed HCR! ref."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "HCR "
    ws.append(
        [
            "Sr. No.",
            "Radius",
            "Transition Length",
            "Start Station",
            "End Station",
            "Hand of Arc",
            "Design Speed",
            "Super Elevation",
            "Extra Widening",
            "Type",
        ]
    )
    # Triplets: Curves 154/155/156, 228/229/230, 298/299/300 -> rows 2..10
    scs = "Spiral-Curve-Spiral"
    triplets: list[list[Any]] = [
        [154, "", "90.000m", "139+999.62m", "140+089.62m", "", "80 km/h", "", "", scs],
        [155, "230.000m", "", "140+089.62m", "140+130.61m", "Right", "80 km/h", 7, 1.2, scs],
        [156, "", "90.000m", "140+130.61m", "140+220.61m", "", "80 km/h", "", "", scs],
        [228, "", "130.000m", "150+713.29m", "150+843.29m", "", "80 km/h", "", "", scs],
        [229, "360.000m", "", "150+843.29m", "150+909.26m", "Right", "80 km/h", 7, "", scs],
        [230, "", "130.000m", "150+909.26m", "151+039.26m", "", "80 km/h", "", "", scs],
        [298, "", "115.000m", "164+762.22m", "164+877.22m", "", "80 km/h", "", "", scs],
        [299, "400.000m", "", "164+877.22m", "164+915.26m", "Right", "80 km/h", 5, "", scs],
        [300, "", "115.000m", "164+915.26m", "165+030.26m", "", "80 km/h", "", "", scs],
    ]
    for r_vals in triplets:
        ws.append(r_vals)

    xlsx_path = tmp_path / "curve_align.xlsx"
    wb.save(xlsx_path)

    res = parse_curve_report(xlsx_path, project_id="p-hcr", file_id="f-hcr")
    assert len(res.curves) == 3
    by_no = {c.curve_no: c for c in res.curves}
    spans_by_id = {sp.id: sp for sp in res.provenance_spans}

    assert by_no["155"].start_ch_m == pytest.approx(140089.62)
    assert by_no["155"].end_ch_m == pytest.approx(140130.61)
    assert spans_by_id[by_no["155"].provenance_id].location_ref == "HCR!3"
    assert spans_by_id[by_no["155"].provenance_id].sheet_name == "HCR"

    assert by_no["229"].start_ch_m == pytest.approx(150843.29)
    assert by_no["229"].end_ch_m == pytest.approx(150909.26)
    assert spans_by_id[by_no["229"].provenance_id].location_ref == "HCR!6"

    assert by_no["299"].start_ch_m == pytest.approx(164877.22)
    assert by_no["299"].end_ch_m == pytest.approx(164915.26)
    assert spans_by_id[by_no["299"].provenance_id].location_ref == "HCR!9"

    # Context lookup using trimmed sheet name 'HCR' still resolves workbook tab 'HCR '
    ctx = extract_excel_context_rows(xlsx_path, sheet_name="HCR", row_num=6, radius=1)
    assert len(ctx) == 3
    assert ctx[1][0] == "229"
