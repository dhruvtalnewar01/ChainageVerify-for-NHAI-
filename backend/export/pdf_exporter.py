"""Evidence-backed PDF Technical Scrutiny Appraisal Report exporter via ReportLab."""

from __future__ import annotations

import io
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from PIL import Image as PilImage
from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # type: ignore[import-untyped]
from reportlab.lib.units import mm  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas as pdfgen_canvas  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from backend.ingest.chainage import format_chainage
from backend.rules.models import (
    clean_export_text,
    format_terrain_display,
    resolve_governing_irc_standard,
)

MAX_DETAILED_PDF_FINDINGS: int = 35

_SUITE_DISPLAY_LABELS: dict[str, str] = {
    "CHAINAGE": "Suite A: Chainage",
    "GEOMETRY": "Suite B: Geometry",
    "RECONCILIATION": "Suite C: Reconciliation",
    "PAVEMENT": "Suite D: Pavement",
    "BOQ": "Suite E: BOQ",
}
_IRC_DISPLAY_LABELS: dict[str, str] = {
    "IRC_SP_84_2019": "IRC:SP:84-2019 (4-Lane Highway)",
    "IRC_SP_73_2018": "IRC:SP:73-2018 (2-Lane Paved)",
}


def _format_irc_label(code: str) -> str:
    return _IRC_DISPLAY_LABELS.get(code, code)


def _format_terrain_label(code: str) -> str:
    return format_terrain_display(code)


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


def _format_sources(prov_ids: list[str], provenance_by_id: dict[str, dict[str, Any]]) -> str:
    refs: list[str] = []
    for pid in prov_ids:
        sp = provenance_by_id.get(pid)
        if sp is None:
            continue
        fname = clean_export_text(str(sp.get("file_name") or sp.get("file_id") or "source"))
        loc = clean_export_text(str(sp.get("location_ref") or ""))
        refs.append(f"{fname} ({loc})")
    return "; ".join(refs) if refs else "N/A"


def _scaled_image_flowable(img_path: Path, max_w_pt: float, max_h_pt: float) -> Image | None:
    if not img_path.exists():
        return None
    try:
        with PilImage.open(img_path) as im:
            w_px, h_px = im.size
        if w_px <= 0 or h_px <= 0:
            return None
        scale = min(max_w_pt / float(w_px), max_h_pt / float(h_px))
        return Image(str(img_path), width=w_px * scale, height=h_px * scale)
    except Exception:
        return None


class _NumberedFooterCanvas(pdfgen_canvas.Canvas):  # type: ignore[misc]
    """Two-pass ReportLab canvas drawing crisp 'Page X of Y' NHAI footers."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict[str, Any]] = []

    def showPage(self) -> None:
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, total_pages: int) -> None:
        page_width, _ = A4
        page_num = self._pageNumber
        self.saveState()
        self.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.setLineWidth(0.5)
        self.line(16 * mm, 12.5 * mm, page_width - 16 * mm, 12.5 * mm)
        self.setFont("Helvetica", 7.5)
        self.setFillColor(colors.HexColor("#475569"))
        footer_text = (
            f"ChainageVerify Technical Scrutiny Appraisal Report | "
            f"Page {page_num} of {total_pages} | "
            f"Machine-Generated Findings Marked for NHAI Officer Review"
        )
        self.drawCentredString(page_width / 2.0, 8.2 * mm, footer_text)
        self.restoreState()


_EXPLICIT_PAGE_REF_RE = re.compile(
    r"(?:^|\b(?:Schedule\s+[A-D]|Appendix|Annexure|Table|Plate)[^,;]*,\s*)"
    r"(?:page|p\.?)\s*(\d+)\b(?!\s*[-\u2013\u2014]\s*\d+)",
    re.IGNORECASE,
)
_SINGLE_PAGE_TOKEN_RE = re.compile(r"\b(?:page|p\.)\s*(\d+)\b", re.IGNORECASE)
_MULTI_PAGE_RANGE_RE = re.compile(r"\bpages\s+\d+", re.IGNORECASE)


def resolve_pdf_page_num(raw_page_num: Any, location_ref: Any = None) -> int | None:
    """Resolve explicit page locator (e.g. 'Schedule A, p. 7') over chunk fallback page_num."""
    loc_str = str(location_ref or "").strip()
    if loc_str and not _MULTI_PAGE_RANGE_RE.search(loc_str):
        m_pref = _EXPLICIT_PAGE_REF_RE.search(loc_str)
        if m_pref:
            return int(m_pref.group(1))
        if raw_page_num is None or int(raw_page_num) == 1:
            m_single = _SINGLE_PAGE_TOKEN_RE.search(loc_str)
            if m_single:
                return int(m_single.group(1))
    if raw_page_num is None:
        return None
    pg = int(raw_page_num)
    return pg if pg >= 1 else None


def _resolve_crop_label(
    crop_path: Path,
    prov_ids: list[str],
    provenance_by_id: dict[str, dict[str, Any]],
) -> str:
    """Resolve human-readable PDF file and page label for an evidence crop image."""
    stem = crop_path.stem
    target_fid: str | None = None
    target_pg: int | None = None
    if "_p" in stem:
        prefix, pg_str = stem.rsplit("_p", 1)
        if pg_str.isdigit():
            target_fid = prefix
            target_pg = int(pg_str)

    for pid in prov_ids:
        sp = provenance_by_id.get(pid)
        if sp is None:
            continue
        sp_fid = str(sp.get("file_id") or "")
        sp_pg = resolve_pdf_page_num(sp.get("page_num"), sp.get("location_ref"))
        if target_fid is not None and sp_fid and sp_fid == target_fid and sp_pg == target_pg:
            fname = clean_export_text(str(sp.get("file_name") or sp_fid))
            return f"{fname}, Page {target_pg}"

    for pid in prov_ids:
        sp = provenance_by_id.get(pid)
        if sp is None:
            continue
        sp_pg = resolve_pdf_page_num(sp.get("page_num"), sp.get("location_ref"))
        if target_pg is not None and sp_pg == target_pg:
            fname = clean_export_text(str(sp.get("file_name") or sp.get("file_id") or "Document"))
            return f"{fname}, Page {target_pg}"

    if target_pg is not None:
        return f"Document Page {target_pg}"
    return clean_export_text(crop_path.name)


def export_findings_pdf(
    project: dict[str, Any],
    audit_run: dict[str, Any],
    findings: list[dict[str, Any]],
    provenance_by_id: dict[str, dict[str, Any]],
    crop_paths_by_finding: dict[str, list[Path]] | None = None,
    include_unverified: bool = False,
) -> bytes:
    """Generate a formatted ReportLab PDF Scrutiny Report with indexed evidence exhibits."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title="ChainageVerify Technical Scrutiny Report",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "CVTitle",
        parent=styles["Heading1"],
        fontSize=16,
        leading=20,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=6,
    )
    h2_style = ParagraphStyle(
        "CVH2",
        parent=styles["Heading2"],
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#1E293B"),
        spaceBefore=10,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "CVBody",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#0F172A"),
    )
    small_style = ParagraphStyle(
        "CVSmall",
        parent=styles["Normal"],
        fontSize=8,
        leading=10.5,
        textColor=colors.HexColor("#334155"),
    )

    verified = [f for f in findings if int(f.get("provenance_verified", 0)) == 1]
    quarantined = [f for f in findings if int(f.get("provenance_verified", 0)) == 0]
    display_findings = list(verified) + (list(quarantined) if include_unverified else [])

    governing_irc = resolve_governing_irc_standard(
        str(project.get("irc_standard", "AUTO")),
        str(project["detected_irc_standard"]) if project.get("detected_irc_standard") else None,
    )

    story: list[Any] = [
        Paragraph("ChainageVerify - Technical Scrutiny Appraisal Report", title_style),
        Spacer(1, 4),
    ]

    meta_data = [
        [
            "Project Name",
            clean_export_text(str(project.get("name", ""))),
            "Governing IRC",
            _format_irc_label(governing_irc),
        ],
        [
            "Project ID",
            str(project.get("id", "")),
            "Terrain Class",
            _format_terrain_label(str(project.get("terrain_class") or "PLAIN_ROLLING")),
        ],
        [
            "Audit Run ID",
            str(audit_run.get("id", "")),
            "Audit Status",
            str(audit_run.get("status", "")),
        ],
    ]
    meta_table = Table(meta_data, colWidths=[28 * mm, 62 * mm, 28 * mm, 60 * mm])
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#E2E8F0")),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#E2E8F0")),
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(meta_table)
    story.append(Spacer(1, 8))

    sev_counts = Counter(str(f.get("severity", "")) for f in verified)
    disp_counts = Counter(str(f.get("review_status", "PENDING")) for f in verified)
    reviewed_cnt = len(verified) - disp_counts.get("PENDING", 0)
    tally_data = [
        [
            "CRITICAL",
            "MAJOR",
            "MINOR",
            "ADVISORY",
            "Verified Total",
            "Quarantined",
            "Officer Reviewed",
        ],
        [
            str(sev_counts.get("CRITICAL", 0)),
            str(sev_counts.get("MAJOR", 0)),
            str(sev_counts.get("MINOR", 0)),
            str(sev_counts.get("ADVISORY", 0)),
            str(len(verified)),
            str(len(quarantined)),
            f"{reviewed_cnt} of {len(verified)} ({disp_counts.get('ACCEPTED', 0)} Accepted)",
        ],
    ]
    tally_table = Table(
        tally_data, colWidths=[20 * mm, 18 * mm, 18 * mm, 20 * mm, 26 * mm, 24 * mm, 52 * mm]
    )
    tally_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(tally_table)
    story.append(Spacer(1, 10))
    story.append(Paragraph(f"Scrutiny Observations ({len(display_findings)})", h2_style))

    if not display_findings:
        story.append(Paragraph("No engineering anomalies verified for this audit run.", body_style))

    crops_map = crop_paths_by_finding or {}
    detailed_findings = display_findings[:MAX_DETAILED_PDF_FINDINGS]
    summary_findings = display_findings[MAX_DETAILED_PDF_FINDINGS:]

    # Deduplicate shared visual crops (e.g., Schedule B Clause 5.3.1 / Pavement Design Table 9-1)
    # into indexed Evidence Exhibits rendered once rather than bloated across cards.
    crop_usage_count: Counter[str] = Counter()
    for f in detailed_findings:
        fid = str(f.get("id", ""))
        seen_in_finding: set[str] = set()
        for cp in crops_map.get(fid, [])[:2]:
            key = str(cp.resolve()) if cp.exists() else str(cp)
            if key not in seen_in_finding:
                seen_in_finding.add(key)
                crop_usage_count[key] += 1

    exhibit_registry: dict[str, tuple[str, Path, str]] = {}
    exhibits_ordered: list[tuple[str, Path, str]] = []

    for f in detailed_findings:
        fid = str(f.get("id", ""))
        prov_ids = _parse_prov_ids(f.get("provenance_ids_json"))
        for cp in crops_map.get(fid, [])[:2]:
            key = str(cp.resolve()) if cp.exists() else str(cp)
            if crop_usage_count[key] >= 2 and key not in exhibit_registry and cp.exists():
                ex_id = f"E{len(exhibits_ordered) + 1}"
                label = _resolve_crop_label(cp, prov_ids, provenance_by_id)
                ex_entry = (ex_id, cp, label)
                exhibit_registry[key] = ex_entry
                exhibits_ordered.append(ex_entry)

    for idx, f in enumerate(detailed_findings, start=1):
        fid = str(f.get("id", ""))
        ch_m = f.get("chainage_m")
        ch_str = format_chainage(float(ch_m)) if ch_m is not None else "Project-wide"
        prov_ids = _parse_prov_ids(f.get("provenance_ids_json"))
        src_str = _format_sources(prov_ids, provenance_by_id)
        is_verified = int(f.get("provenance_verified", 0)) == 1
        badge = "" if is_verified else " [QUARANTINED]"

        raw_suite = str(f.get("suite", ""))
        suite_disp = _SUITE_DISPLAY_LABELS.get(raw_suite, clean_export_text(raw_suite))
        title_clean = clean_export_text(str(f.get("title", "")))
        clause_clean = clean_export_text(str(f.get("irc_clause_ref", "")))
        ext_clean = clean_export_text(str(f.get("extracted_value_summary", "")))
        rule_clean = clean_export_text(str(f.get("expected_rule_summary", "")))
        obs_clean = clean_export_text(str(f.get("observation_text", "")))
        act_clean = clean_export_text(str(f.get("suggested_action", "")))

        header_line = (
            f"<b>{idx}. [{escape(str(f.get('severity', '')))}] "
            f"{escape(str(f.get('rule_id', '')))} - "
            f"{escape(title_clean)}{badge}</b>"
        )
        card_flowables: list[Any] = [Paragraph(header_line, body_style)]

        detail_rows = [
            [
                Paragraph(f"<b>Suite:</b> {escape(suite_disp)}", small_style),
                Paragraph(f"<b>Chainage:</b> {escape(ch_str)}", small_style),
                Paragraph(
                    f"<b>Clause:</b> {escape(clause_clean)}", small_style
                ),
            ],
            [
                Paragraph(
                    f"<b>Extracted:</b> {escape(ext_clean)}",
                    small_style,
                ),
                Paragraph(
                    f"<b>Rule:</b> {escape(rule_clean)}", small_style
                ),
                Paragraph(
                    f"<b>Status:</b> {escape(str(f.get('review_status', 'PENDING')))}", small_style
                ),
            ],
        ]
        det_table = Table(detail_rows, colWidths=[58 * mm, 64 * mm, 56 * mm])
        det_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        card_flowables.append(det_table)
        card_flowables.append(Spacer(1, 3))
        card_flowables.append(
            Paragraph(f"<b>Observation:</b> {escape(obs_clean)}", small_style)
        )
        card_flowables.append(
            Paragraph(f"<b>Recommended Action:</b> {escape(act_clean)}", small_style)
        )
        card_flowables.append(Paragraph(f"<b>Provenance:</b> {escape(src_str)}", small_style))

        if f.get("officer_name") or f.get("officer_remark"):
            officer_str = clean_export_text(
                f"{f.get('officer_name') or 'Officer'}: {f.get('officer_remark') or ''}"
            )
            card_flowables.append(
                Paragraph(f"<b>Officer Remark:</b> {escape(officer_str)}", small_style)
            )

        exhibit_refs: list[str] = []
        inline_crops: list[tuple[Path, str]] = []
        for cp in crops_map.get(fid, [])[:2]:
            key = str(cp.resolve()) if cp.exists() else str(cp)
            if key in exhibit_registry:
                ex_id, _, ex_label = exhibit_registry[key]
                ref_str = f"Evidence Exhibit {ex_id} ({ex_label})"
                if ref_str not in exhibit_refs:
                    exhibit_refs.append(ref_str)
            elif cp.exists():
                inline_crops.append((cp, _resolve_crop_label(cp, prov_ids, provenance_by_id)))

        if exhibit_refs:
            card_flowables.append(
                Paragraph(
                    f"<b>Evidence Exhibit:</b> See {escape('; '.join(exhibit_refs))}",
                    small_style,
                )
            )

        for cp, cp_label in inline_crops:
            img_flow = _scaled_image_flowable(cp, max_w_pt=165 * mm, max_h_pt=56 * mm)
            if img_flow is not None:
                card_flowables.append(Spacer(1, 3))
                card_flowables.append(
                    Paragraph(f"<i>Source Crop: {escape(cp_label)}</i>", small_style)
                )
                card_flowables.append(img_flow)

        card_flowables.append(Spacer(1, 8))
        story.append(KeepTogether(card_flowables))

    if exhibits_ordered:
        story.append(PageBreak())
        story.append(Paragraph(f"Indexed Evidence Exhibits ({len(exhibits_ordered)})", h2_style))
        for ex_id, ex_path, ex_label in exhibits_ordered:
            img_flow = _scaled_image_flowable(ex_path, max_w_pt=165 * mm, max_h_pt=105 * mm)
            if img_flow is not None:
                story.append(
                    KeepTogether(
                        [
                            Paragraph(
                                f"<b>Evidence Exhibit {ex_id}:</b> {escape(ex_label)}",
                                body_style,
                            ),
                            Spacer(1, 3),
                            img_flow,
                            Spacer(1, 8),
                        ]
                    )
                )

    if summary_findings:
        story.append(
            Paragraph(
                f"Additional Findings Summary Table ({len(summary_findings)} remaining items)",
                h2_style,
            )
        )
        summary_rows: list[list[Any]] = [
            [
                Paragraph("<b>#</b>", small_style),
                Paragraph("<b>Severity / Rule</b>", small_style),
                Paragraph("<b>Suite</b>", small_style),
                Paragraph("<b>Chainage</b>", small_style),
                Paragraph("<b>Title & Extracted vs Rule</b>", small_style),
                Paragraph("<b>Source</b>", small_style),
                Paragraph("<b>Status</b>", small_style),
            ]
        ]
        for offset, f in enumerate(summary_findings, start=MAX_DETAILED_PDF_FINDINGS + 1):
            ch_m = f.get("chainage_m")
            ch_str = format_chainage(float(ch_m)) if ch_m is not None else "Project-wide"
            prov_ids = _parse_prov_ids(f.get("provenance_ids_json"))
            src_str = _format_sources(prov_ids, provenance_by_id)
            raw_suite = str(f.get("suite", ""))
            suite_disp = _SUITE_DISPLAY_LABELS.get(raw_suite, clean_export_text(raw_suite))
            ext_clean = clean_export_text(str(f.get("extracted_value_summary", "")))
            rule_clean = clean_export_text(str(f.get("expected_rule_summary", "")))
            title_and_diff = (
                f"<b>{escape(clean_export_text(str(f.get('title', ''))))}</b><br/>"
                f"Extracted: {escape(ext_clean)}<br/>"
                f"Rule: {escape(rule_clean)}"
            )
            summary_rows.append(
                [
                    Paragraph(str(offset), small_style),
                    Paragraph(
                        (
                            f"{escape(str(f.get('severity', '')))}<br/>"
                            f"{escape(str(f.get('rule_id', '')))}"
                        ),
                        small_style,
                    ),
                    Paragraph(escape(suite_disp), small_style),
                    Paragraph(escape(ch_str), small_style),
                    Paragraph(title_and_diff, small_style),
                    Paragraph(escape(src_str[:110]), small_style),
                    Paragraph(escape(str(f.get("review_status", "PENDING"))), small_style),
                ]
            )
        comp_table = Table(
            summary_rows,
            colWidths=[10 * mm, 24 * mm, 20 * mm, 20 * mm, 58 * mm, 28 * mm, 18 * mm],
            repeatRows=1,
        )
        comp_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 3.5),
                ]
            )
        )
        story.append(comp_table)

    doc.build(story, canvasmaker=_NumberedFooterCanvas)
    return buf.getvalue()
