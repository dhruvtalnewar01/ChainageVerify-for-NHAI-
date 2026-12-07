"""Multi-sheet Technical Scrutiny Matrix Excel (.xlsx) exporter."""

from __future__ import annotations

import io
import json
from collections import Counter
from typing import Any

import openpyxl  # type: ignore[import-untyped]
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # type: ignore[import-untyped]
from openpyxl.utils import get_column_letter  # type: ignore[import-untyped]
from openpyxl.worksheet.datavalidation import DataValidation  # type: ignore[import-untyped]

from backend.ingest.chainage import format_chainage
from backend.rules.models import (
    clean_export_text,
    format_irc_short,
    format_terrain_display,
    resolve_governing_irc_standard,
)

_SUITE_DISPLAY_LABELS: dict[str, str] = {
    "CHAINAGE": "Suite A: Chainage",
    "GEOMETRY": "Suite B: Geometry",
    "RECONCILIATION": "Suite C: Reconciliation",
    "PAVEMENT": "Suite D: Pavement",
    "BOQ": "Suite E: BOQ",
}

_HEADER_FILL = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_SUBHEADER_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
_SUBHEADER_FONT = Font(name="Calibri", size=11, bold=True, color="0F172A")
_BODY_FONT = Font(name="Calibri", size=10, color="0F172A")
_THIN_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)

_SEVERITY_STYLES: dict[str, tuple[PatternFill, Font]] = {
    "CRITICAL": (
        PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
        Font(name="Calibri", size=10, bold=True, color="991B1B"),
    ),
    "MAJOR": (
        PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
        Font(name="Calibri", size=10, bold=True, color="92400E"),
    ),
    "MINOR": (
        PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid"),
        Font(name="Calibri", size=10, bold=True, color="1E40AF"),
    ),
    "ADVISORY": (
        PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid"),
        Font(name="Calibri", size=10, bold=True, color="334155"),
    ),
}


def _parse_prov_ids(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, list):
                return [str(x) for x in loaded]
        except Exception:
            return []
    return []


def _format_sources(
    prov_ids: list[str],
    provenance_by_id: dict[str, dict[str, Any]],
) -> str:
    refs: list[str] = []
    for pid in prov_ids:
        sp = provenance_by_id.get(pid)
        if sp is None:
            continue
        fname = clean_export_text(str(sp.get("file_name") or sp.get("file_id") or "source"))
        loc = clean_export_text(str(sp.get("location_ref") or ""))
        refs.append(f"{fname} [{loc}]")
    return "; ".join(refs) if refs else "N/A"


def _style_table_sheet(
    ws: Any,
    headers: list[str],
    rows: list[list[Any]],
    sev_col_idx: int | None = None,
    enable_autofilter: bool = False,
    review_status_col_idx: int | None = None,
) -> None:
    ws.append(headers)
    for col_i in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_i)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        cell.border = _THIN_BORDER
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"

    for r_idx, row_vals in enumerate(rows, start=2):
        ws.append(row_vals)
        for c_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.font = _BODY_FONT
            cell.border = _THIN_BORDER
            cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            if sev_col_idx is not None and c_idx == sev_col_idx:
                sev_key = str(cell.value or "").upper()
                if sev_key in _SEVERITY_STYLES:
                    fill, font = _SEVERITY_STYLES[sev_key]
                    cell.fill = fill
                    cell.font = font

    for col_i in range(1, len(headers) + 1):
        max_len = len(str(headers[col_i - 1]))
        for r_i in range(2, len(rows) + 2):
            val = ws.cell(row=r_i, column=col_i).value
            if val is not None:
                lines = str(val).splitlines()
                first_line = lines[0] if lines else ""
                max_len = max(max_len, len(first_line))
        ws.column_dimensions[get_column_letter(col_i)].width = max(12, min(52, max_len + 4))

    if enable_autofilter and headers:
        last_col = get_column_letter(len(headers))
        last_row = max(1, len(rows) + 1)
        ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    if review_status_col_idx is not None:
        dv = DataValidation(
            type="list",
            formula1='"PENDING,ACCEPTED,OVERRIDDEN,NOT_APPLICABLE"',
            allow_blank=False,
        )
        dv.promptTitle = "Officer Disposition"
        dv.prompt = "Choose PENDING, ACCEPTED, OVERRIDDEN, or NOT_APPLICABLE."
        ws.add_data_validation(dv)
        col_let = get_column_letter(review_status_col_idx)
        dv.add(f"{col_let}2:{col_let}{max(2, len(rows) + 1)}")


def export_findings_xlsx(
    project: dict[str, Any],
    audit_run: dict[str, Any],
    findings: list[dict[str, Any]],
    provenance_by_id: dict[str, dict[str, Any]],
    include_unverified: bool = False,
    total_package_cost_usd: float | None = None,
    total_package_tokens: tuple[int, int] | None = None,
) -> bytes:
    """Generate a styled multi-sheet Technical Scrutiny Matrix ``.xlsx`` binary."""
    wb = openpyxl.Workbook()

    verified = [f for f in findings if int(f.get("provenance_verified", 0)) == 1]
    quarantined = [f for f in findings if int(f.get("provenance_verified", 0)) == 0]

    governing_irc = resolve_governing_irc_standard(
        str(project.get("irc_standard", "AUTO")),
        str(project["detected_irc_standard"]) if project.get("detected_irc_standard") else None,
    )

    # Sheet 1: Executive Summary
    ws_sum = wb.active
    ws_sum.title = "Executive Summary"
    ws_sum.append(["ChainageVerify - Technical Scrutiny Observation Matrix"])
    ws_sum["A1"].font = Font(name="Calibri", size=15, bold=True, color="0F172A")
    ws_sum.append([])

    inc_tokens_in = int(audit_run.get("api_tokens_in", 0))
    inc_tokens_out = int(audit_run.get("api_tokens_out", 0))
    inc_cost = float(audit_run.get("estimated_cost_usd", 0.0))
    pkg_cost = (
        max(inc_cost, float(total_package_cost_usd))
        if total_package_cost_usd is not None
        else inc_cost
    )
    if total_package_tokens is not None:
        pkg_in = max(inc_tokens_in, int(total_package_tokens[0]))
        pkg_out = max(inc_tokens_out, int(total_package_tokens[1]))
    else:
        pkg_in, pkg_out = inc_tokens_in, inc_tokens_out
    cache_note = (
        " (cached spans reused)"
        if (inc_tokens_in == 0 and inc_tokens_out == 0 and (pkg_in > 0 or pkg_out > 0))
        else ""
    )

    meta_rows: list[list[Any]] = [
        ["Project Name", clean_export_text(str(project.get("name", "")))],
        ["Project ID", str(project.get("id", ""))],
        ["Governing IRC Standard", format_irc_short(governing_irc)],
        [
            "Terrain Class",
            format_terrain_display(str(project.get("terrain_class") or "PLAIN_ROLLING")),
        ],
        ["Audit Run ID", str(audit_run.get("id", ""))],
        ["Audit Status", str(audit_run.get("status", ""))],
        ["Completed At (UTC)", str(audit_run.get("completed_at") or "")],
        [
            "Audit Run API Tokens (In / Out)",
            f"{inc_tokens_in:,} / {inc_tokens_out:,}{cache_note}",
        ],
        ["Audit Run Incremental Cost (USD)", inc_cost],
        [
            "Total Package API Tokens (incl. Cached Spans)",
            f"{pkg_in:,} / {pkg_out:,}",
        ],
        ["Total Package LLM Cost (incl. Cached Spans, USD)", pkg_cost],
    ]
    inr_per_usd = 84.5
    for row in meta_rows:
        ws_sum.append(row)
        r_num = ws_sum.max_row
        ws_sum.cell(row=r_num, column=1).font = _SUBHEADER_FONT
        ws_sum.cell(row=r_num, column=1).fill = _SUBHEADER_FILL
        ws_sum.cell(row=r_num, column=1).border = _THIN_BORDER
        val_cell = ws_sum.cell(row=r_num, column=2)
        val_cell.font = _BODY_FONT
        val_cell.border = _THIN_BORDER
        if row[0] in (
            "Audit Run Incremental Cost (USD)",
            "Total Package LLM Cost (incl. Cached Spans, USD)",
        ):
            val_cell.number_format = "$#,##0.0000"
            usd_val = float(row[1])
            inr_val = usd_val * inr_per_usd
            inr_text = (
                f"${usd_val:.2f} USD (~INR {round(inr_val):,} @ {inr_per_usd:.1f} INR/USD)"
                if usd_val >= 0.05
                else f"${usd_val:.4f} USD (~INR {inr_val:.2f} @ {inr_per_usd:.1f} INR/USD)"
            )
            inr_cell = ws_sum.cell(row=r_num, column=3, value=inr_text)
            inr_cell.font = _BODY_FONT
            inr_cell.border = _THIN_BORDER

    ws_sum.append([])
    ws_sum.append(["Severity Tally (Verified Findings)", "Count"])
    hdr_row = ws_sum.max_row
    for c_i in (1, 2):
        c = ws_sum.cell(row=hdr_row, column=c_i)
        c.fill = _HEADER_FILL
        c.font = _HEADER_FONT
        c.border = _THIN_BORDER

    sev_counts = Counter(str(f.get("severity", "")) for f in verified)
    for sev in ("CRITICAL", "MAJOR", "MINOR", "ADVISORY"):
        ws_sum.append([sev, sev_counts.get(sev, 0)])
        r_num = ws_sum.max_row
        c1 = ws_sum.cell(row=r_num, column=1)
        c2 = ws_sum.cell(row=r_num, column=2)
        fill, font = _SEVERITY_STYLES[sev]
        c1.fill = fill
        c1.font = font
        c1.border = _THIN_BORDER
        c2.font = _BODY_FONT
        c2.border = _THIN_BORDER
        c2.number_format = "#,##0"

    ws_sum.append(["Total Verified Findings", len(verified)])
    ws_sum.cell(row=ws_sum.max_row, column=2).number_format = "#,##0"
    ws_sum.append(["Quarantined Findings (Unverified)", len(quarantined)])
    ws_sum.cell(row=ws_sum.max_row, column=2).number_format = "#,##0"

    ws_sum.append([])
    ws_sum.append(["Officer Disposition Tally", "Count"])
    disp_hdr = ws_sum.max_row
    for c_i in (1, 2):
        c = ws_sum.cell(row=disp_hdr, column=c_i)
        c.fill = _HEADER_FILL
        c.font = _HEADER_FONT
        c.border = _THIN_BORDER
    disp_counts = Counter(str(f.get("review_status", "PENDING")) for f in verified)
    for status in ("PENDING", "ACCEPTED", "OVERRIDDEN", "NOT_APPLICABLE"):
        ws_sum.append([status, disp_counts.get(status, 0)])
        r_num = ws_sum.max_row
        ws_sum.cell(row=r_num, column=1).border = _THIN_BORDER
        ws_sum.cell(row=r_num, column=2).border = _THIN_BORDER
        ws_sum.cell(row=r_num, column=2).number_format = "#,##0"

    ws_sum.column_dimensions["A"].width = 38
    ws_sum.column_dimensions["B"].width = 44
    ws_sum.column_dimensions["C"].width = 40

    # Sheet 2: Verified Findings
    ws_ver = wb.create_sheet("Verified Findings")
    ver_headers = [
        "Finding ID",
        "Rule ID",
        "Suite",
        "Severity",
        "Chainage",
        "Title",
        "Extracted DPR Value",
        "Governing IRC / Rule",
        "IRC Clause Ref",
        "Observation Summary",
        "Suggested Compliance Action",
        "Source References",
        "Review Status",
        "Officer Name",
        "Officer Remark",
        "Reviewed At",
    ]
    ver_rows: list[list[Any]] = []
    for f in verified:
        prov_ids = _parse_prov_ids(f.get("provenance_ids_json"))
        ch_m = f.get("chainage_m")
        ch_str = format_chainage(float(ch_m)) if ch_m is not None else "Project-wide"
        raw_suite = str(f.get("suite", ""))
        ver_rows.append(
            [
                str(f.get("id", "")),
                str(f.get("rule_id", "")),
                _SUITE_DISPLAY_LABELS.get(raw_suite, clean_export_text(raw_suite)),
                str(f.get("severity", "")),
                ch_str,
                clean_export_text(str(f.get("title", ""))),
                clean_export_text(str(f.get("extracted_value_summary", ""))),
                clean_export_text(str(f.get("expected_rule_summary", ""))),
                clean_export_text(str(f.get("irc_clause_ref", ""))),
                clean_export_text(str(f.get("observation_text", ""))),
                clean_export_text(str(f.get("suggested_action", ""))),
                _format_sources(prov_ids, provenance_by_id),
                str(f.get("review_status", "PENDING")),
                str(f.get("officer_name") or ""),
                clean_export_text(str(f.get("officer_remark") or "")),
                str(f.get("reviewed_at") or ""),
            ]
        )
    _style_table_sheet(
        ws_ver,
        ver_headers,
        ver_rows,
        sev_col_idx=4,
        enable_autofilter=True,
        review_status_col_idx=13,
    )

    # Sheet 3: Quarantined Findings
    ws_quar = wb.create_sheet("Quarantined Findings")
    quar_headers = [
        "Finding ID",
        "Rule ID",
        "Suite",
        "Severity",
        "Chainage",
        "Title",
        "Extracted Value",
        "Quarantine Reason",
        "Observation Text",
    ]
    quar_rows: list[list[Any]] = []
    if include_unverified:
        for f in quarantined:
            ch_m = f.get("chainage_m")
            ch_str = format_chainage(float(ch_m)) if ch_m is not None else "Project-wide"
            raw_suite = str(f.get("suite", ""))
            reason_str = clean_export_text(
                str(
                    f.get("quarantine_reason")
                    or "Failed Deterministic Source Gate (provenance_verified=0)"
                )
            )
            quar_rows.append(
                [
                    str(f.get("id", "")),
                    str(f.get("rule_id", "")),
                    _SUITE_DISPLAY_LABELS.get(raw_suite, clean_export_text(raw_suite)),
                    str(f.get("severity", "")),
                    ch_str,
                    clean_export_text(str(f.get("title", ""))),
                    clean_export_text(str(f.get("extracted_value_summary", ""))),
                    reason_str,
                    clean_export_text(str(f.get("observation_text", ""))),
                ]
            )
    elif quarantined:
        quar_rows.append(
            [
                "-",
                "-",
                "-",
                "ADVISORY",
                "-",
                f"{len(quarantined)} finding(s) suppressed by Provenance Gate",
                "-",
                "Exported with include_unverified=false",
                "Re-export with include_unverified=true to inspect quarantined candidates.",
            ]
        )
    _style_table_sheet(ws_quar, quar_headers, quar_rows, sev_col_idx=4, enable_autofilter=True)

    # Sheet 4: Officer Disposition Log
    ws_log = wb.create_sheet("Officer Disposition Log")
    log_headers = [
        "Finding ID",
        "Rule ID",
        "Suite",
        "Severity",
        "Title",
        "Review Status",
        "Officer Name",
        "Officer Remark",
        "Reviewed At",
    ]
    log_rows: list[list[Any]] = []
    for f in verified:
        raw_suite = str(f.get("suite", ""))
        log_rows.append(
            [
                str(f.get("id", "")),
                str(f.get("rule_id", "")),
                _SUITE_DISPLAY_LABELS.get(raw_suite, clean_export_text(raw_suite)),
                str(f.get("severity", "")),
                clean_export_text(str(f.get("title", ""))),
                str(f.get("review_status", "PENDING")),
                str(f.get("officer_name") or ""),
                clean_export_text(str(f.get("officer_remark") or "")),
                str(f.get("reviewed_at") or ""),
            ]
        )
    _style_table_sheet(
        ws_log,
        log_headers,
        log_rows,
        sev_col_idx=4,
        enable_autofilter=True,
        review_status_col_idx=6,
    )

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()
