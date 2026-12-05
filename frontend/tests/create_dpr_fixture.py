"""Programmatic multi-file DPR fixture generator for ChainageVerify E2E verification."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import openpyxl  # type: ignore[import-untyped]
import pymupdf as fitz
from pptx import Presentation
from pptx.util import Inches


def _inject_cached_formula_values(
    xlsx_path: Path,
    sheet_xml_member: str,
    cell_cached_values: dict[str, str],
) -> None:
    """Inject Excel cached <v> tags into formula cells to simulate Excel-saved workbooks."""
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


def _write_pdf_with_table(
    out_path: Path,
    title: str,
    subtitle: str,
    lines: list[str],
    table_rows: list[list[str]] | None = None,
) -> None:
    doc: Any = fitz.open()  # type: ignore[no-untyped-call]
    page = doc.new_page(width=595, height=842)
    page.insert_text((45, 55), title, fontsize=14)
    page.insert_text((45, 76), subtitle, fontsize=10)
    y = 108
    for ln in lines:
        page.insert_text((45, y), ln, fontsize=10)
        y += 20

    if table_rows:
        y += 12
        col_count = max(len(r) for r in table_rows)
        table_w = 505.0
        col_w = table_w / max(col_count, 1)
        row_h = 24.0
        for r_idx, row in enumerate(table_rows):
            y0 = y + r_idx * row_h
            for c_idx in range(col_count):
                x0 = 45.0 + c_idx * col_w
                rect = fitz.Rect(x0, y0, x0 + col_w, y0 + row_h)
                page.draw_rect(rect, color=(0.2, 0.25, 0.33), width=0.7)
                cell_text = row[c_idx] if c_idx < len(row) else ""
                page.insert_text((x0 + 5, y0 + 16), cell_text, fontsize=8.5)

    doc.save(str(out_path))
    doc.close()


def build_fixture(target_dir: Path) -> None:
    """Create a realistic multi-format highway DPR folder at ``target_dir``."""
    target_dir.mkdir(parents=True, exist_ok=True)

    # 1. Curve_Report_R3.xlsx (tight radius < IRC min & superelevation > 7.0%)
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
    ws_c.append(["HC-2", "12+450", "12+300", "12+600", 230, 32.0, 30, 8.5, 0.0])
    ws_c.append(["HC-3", "17+200", "17+050", "17+350", 310, 24.0, 40, 7.6, 0.0])
    wb_cur.save(target_dir / "Curve_Report_R3.xlsx")
    wb_cur.close()

    # 2. Cost_Estimate_BOQ_R4.xlsx (Indian number formatting, stale cached formula, duplicate item)
    wb_boq = openpyxl.Workbook()
    ws_b1 = wb_boq.active
    ws_b1.title = "Bill-01"
    ws_b1.append(["Item No", "Description", "Unit", "Quantity", "Rate", "Amount"])
    ws_b1.append(["1.01", "Granular Sub Base (GSB)", "Cum", 10, "1,25,000.00", "=D2*E2"])
    ws_b1.append(["1.02", "Wet Mix Macadam (WMM)", "Cum", 500, "1,800.00", "=D3*E3"])
    ws_b1.append(["1.03", "Dense Bituminous Macadam (DBM)", "Cum", 400, "6,500.00", "=D4*E4"])
    ws_b1.append(["1.04", "Bituminous Concrete (BC)", "Cum", 200, "8,500.00", "=D5*E5"])
    ws_b1.append(["", "Subtotal Bill-01", "", "", "", "=SUM(F2:F5)"])

    ws_b2 = wb_boq.create_sheet("Bill-02")
    ws_b2.append(["Item No", "Description", "Unit", "Quantity", "Rate", "Amount"])
    ws_b2.append(["2.01", "Wet Mix Macadam (WMM)", "Cum", 100, "1,800.00", "=D2*E2"])

    boq_path = target_dir / "Cost_Estimate_BOQ_R4.xlsx"
    wb_boq.save(boq_path)
    wb_boq.close()

    _inject_cached_formula_values(
        boq_path,
        "xl/worksheets/sheet1.xml",
        {
            "F2": "950000",     # stale: 10 * 1,25,000.00 = 12,50,000 vs 9,50,000
            "F3": "900000",
            "F4": "2600000",
            "F5": "1700000",
            "F6": "6150000",
        },
    )
    _inject_cached_formula_values(
        boq_path,
        "xl/worksheets/sheet2.xml",
        {"F2": "180000"},
    )

    # 3. Highway_Alignment_R11.kmz (multi-km WGS84 LineString with elevations)
    coords = [
        (73.3000, 21.6000, 45.0),
        (73.3200, 21.6110, 51.5),
        (73.3410, 21.6225, 48.2),
        (73.3620, 21.6350, 56.8),
        (73.3840, 21.6475, 63.4),
        (73.4050, 21.6580, 59.0),
        (73.4270, 21.6695, 52.4),
        (73.4480, 21.6820, 61.1),
        (73.4690, 21.6940, 57.3),
        (73.4890, 21.7060, 49.8),
    ]
    coord_str = " ".join(f"{lon:.4f},{lat:.4f},{ele:.1f}" for lon, lat, ele in coords)
    kml_text = f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark>
      <name>Proposed Highway Alignment Centerline</name>
      <LineString>
        <coordinates>{coord_str}</coordinates>
      </LineString>
    </Placemark>
  </Document>
</kml>"""
    with zipfile.ZipFile(target_dir / "Highway_Alignment_R11.kmz", "w") as zf:
        zf.writestr("doc.kml", kml_text)

    # 4. Appraisal_Deck_R02.pptx (executive table with total length & structure counts)
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[5])
    tf = s1.shapes.add_textbox(Inches(0.8), Inches(0.8), Inches(7.5), Inches(2.0)).text_frame
    tf.text = "Project Length: 24.50 Km"
    p2 = tf.add_paragraph()
    p2.text = "Total Cost: Rs. 545.00 Cr"

    s2 = prs.slides.add_slide(prs.slide_layouts[5])
    tbl = s2.shapes.add_table(4, 2, Inches(0.8), Inches(1.0), Inches(5.5), Inches(2.5)).table
    tbl.cell(0, 0).text = "Structure"
    tbl.cell(0, 1).text = "Count"
    tbl.cell(1, 0).text = "Culverts"
    tbl.cell(1, 1).text = "8"
    tbl.cell(2, 0).text = "Minor Bridges"
    tbl.cell(2, 1).text = "1"
    tbl.cell(3, 0).text = "VUP"
    tbl.cell(3, 1).text = "1"
    prs.save(str(target_dir / "Appraisal_Deck_R02.pptx"))

    # 5. Real text-layer PDFs triggering Chainage, Reconciliation, and Pavement findings
    _write_pdf_with_table(
        target_dir / "Schedule_D_Parameters.pdf",
        "Schedule D - Specifications and Standards",
        "Four-Laning Highway Appraisal Specification",
        [
            "Governing Manual: IRC:SP:84-2019 (Four Laning of Highways)",
            "Terrain Class: Plain and Rolling Terrain",
            "Design Speed: 100 kmph",
            "Total Length: 20.000 km",
        ],
    )

    _write_pdf_with_table(
        target_dir / "TCS_Schedule.pdf",
        "Typical Cross Section Schedule (Design Chainage)",
        "Cross-Sectional Intervals & Crust Layers",
        [
            "TCS-1 | Km 0+000 to Km 10+000 | CW 7.5 m | PS 1.5 m | BC 40 mm | DBM 110 mm | WMM 250 mm | GSB 200 mm",
            "TCS-2 | Km 10+500 to Km 20+000 | CW 7.5 m | PS 1.5 m | BC 40 mm | DBM 110 mm | WMM 250 mm | GSB 200 mm",
        ],
        table_rows=[
            ["TCS Type", "From Ch", "To Ch", "CW (m)", "PS (m)", "BC (mm)", "DBM (mm)"],
            ["TCS-1", "Km 0+000", "Km 10+000", "7.5", "1.5", "40", "110"],
            ["TCS-2", "Km 10+500", "Km 20+000", "7.5", "1.5", "40", "110"],
        ],
    )

    _write_pdf_with_table(
        target_dir / "Schedule_B_Structures.pdf",
        "Schedule B - Development of Project Highway (Design Chainage)",
        "Proposed Cross-Drainage and Grade-Separated Structures",
        [
            "Total Project Length: 20.000 km",
            "Box Culvert at Km 3+200 (1 x 3.0 m) New Construction",
            "Pipe Culvert at Km 14+100 (1 x 1.2 m) New Construction",
            "Minor Bridge at Km 8+500 (2 x 15.0 m) Widening",
            "VUP at Km 16+000 (1 x 20.0 m) Vertical Clearance 4.7 m New Construction",
        ],
        table_rows=[
            ["Structure Type", "Design Chainage", "Span", "Clearance (m)", "Action"],
            ["Box Culvert", "Km 3+200", "1 x 3.0 m", "-", "New Construction"],
            ["Minor Bridge", "Km 8+500", "2 x 15.0 m", "-", "Widening"],
            ["Pipe Culvert", "Km 14+100", "1 x 1.2 m", "-", "New Construction"],
            ["VUP", "Km 16+000", "1 x 20.0 m", "4.7", "New Construction"],
        ],
    )

    _write_pdf_with_table(
        target_dir / "Traffic_Survey_Report.pdf",
        "Traffic Survey Report",
        "Axle Load & Cumulative ESAL Traffic Projections",
        [
            "Design Life: 20 years",
            "Projected MSA: 55 MSA",
            "Design MSA: 55 MSA",
            "CBR: 8%",
        ],
    )

    _write_pdf_with_table(
        target_dir / "Pavement_Design_Report.pdf",
        "Pavement Design Report",
        "Flexible Crust Thickness Design (IRC:37-2018)",
        [
            "Flexible Pavement",
            "Design Life: 20 years",
            "Design MSA: 45 MSA",
            "BC: 50 mm | DBM: 110 mm | WMM: 250 mm | GSB: 200 mm",
        ],
    )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: create_dpr_fixture.py <target_dir>")
    build_fixture(Path(sys.argv[1]))
