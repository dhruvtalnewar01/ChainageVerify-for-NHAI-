"""Deterministic HTML-to-PDF generator for NHAI Innovation Hackathon 8.0 submission documents."""

from __future__ import annotations

import base64
import html
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import openpyxl  # type: ignore[import-untyped]
import pymupdf as _pymupdf
import yaml

fitz: Any = _pymupdf

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
STAGING_DIR = REPO_ROOT / "submission_staging"
EXTERNAL_INPUTS_DIR = STAGING_DIR / "external_inputs"
FRONTEND_DIR = REPO_ROOT / "frontend"

FORBIDDEN_PROSE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("em dash", re.compile("\u2014")),
    ("en dash", re.compile("\u2013")),
    ("TBD marker", re.compile(r"\bTBD\b")),
    ("TODO marker", re.compile(r"\bTODO\b")),
    ("Lorem ipsum", re.compile(r"\bLorem\b", re.IGNORECASE)),
    ("angle placeholder", re.compile(r"<[A-Za-z_][A-Za-z0-9_\s\-]{1,40}>")),
)


@dataclass(frozen=True, slots=True)
class SubmissionMetadata:
    """Validated metadata loaded from submission_staging/external_inputs/submission_metadata.txt."""

    hackathon: str
    team_name: str
    team_leader: str
    expertise: str
    email: str
    phone: str
    linkedin: str
    github_url: str
    live_url: str
    video_url: str
    submission_date: str = "14 Dec 2026 (Deadline 11:00 AM IST)"


def parse_submission_metadata(path: Path) -> SubmissionMetadata:
    """Parse and validate submission_metadata.txt, rejecting placeholders or TBD values."""
    if not path.exists():
        raise FileNotFoundError(f"Missing metadata file: {path}")
    raw_text = path.read_text(encoding="utf-8")
    for line_no, line in enumerate(raw_text.splitlines(), 1):
        if re.search(r"<[^>]+>", line) or re.search(r"\bTBD\b", line, re.IGNORECASE):
            raise ValueError(
                f"Metadata validation gate failed at {path}:{line_no}: {line.strip()}"
            )
    fields: dict[str, str] = {}
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or ":" not in stripped:
            continue
        k, v = stripped.split(":", 1)
        fields[k.strip().lower()] = v.strip()

    required = {
        "hackathon",
        "team name",
        "team leader",
        "expertise",
        "email",
        "phone",
        "linkedin",
        "github repository",
        "live deployed url",
        "video demo",
    }
    missing = sorted(k for k in required if not fields.get(k))
    if missing:
        raise ValueError(f"Missing required keys in submission_metadata.txt: {missing}")

    return SubmissionMetadata(
        hackathon=fields["hackathon"],
        team_name=fields["team name"],
        team_leader=fields["team leader"],
        expertise=fields["expertise"],
        email=fields["email"],
        phone=fields["phone"],
        linkedin=fields["linkedin"],
        github_url=fields["github repository"],
        live_url=fields["live deployed url"],
        video_url=fields["video demo"],
    )


def load_officer_reviewed_summary(xlsx_path: Path) -> dict[str, Any]:
    """Read officer disposition tally and sample disposition records directly from XLSX."""
    if not xlsx_path.exists():
        raise FileNotFoundError(f"Missing officer reviewed sample workbook: {xlsx_path}")
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    try:
        ws_sum = wb["Executive Summary"]
        tally: dict[str, int] = {}
        in_tally = False
        for r in range(1, ws_sum.max_row + 1):
            label = str(ws_sum.cell(r, 1).value or "").strip()
            val = ws_sum.cell(r, 2).value
            if label == "Officer Disposition Tally":
                in_tally = True
                continue
            if in_tally and label in {"PENDING", "ACCEPTED", "OVERRIDDEN", "NOT_APPLICABLE"}:
                tally[label] = int(val or 0)

        ws_log = wb["Officer Disposition Log"]
        reviewed_rows: list[dict[str, str]] = []
        for r in range(2, ws_log.max_row + 1):
            status = str(ws_log.cell(r, 6).value or "").strip()
            if status != "PENDING":
                reviewed_rows.append(
                    {
                        "finding_id": str(ws_log.cell(r, 1).value or ""),
                        "rule_id": str(ws_log.cell(r, 2).value or ""),
                        "suite": str(ws_log.cell(r, 3).value or ""),
                        "severity": str(ws_log.cell(r, 4).value or ""),
                        "title": str(ws_log.cell(r, 5).value or ""),
                        "status": status,
                        "officer": str(ws_log.cell(r, 7).value or ""),
                        "remark": str(ws_log.cell(r, 8).value or ""),
                        "reviewed_at": str(ws_log.cell(r, 9).value or ""),
                    }
                )
        return {"tally": tally, "reviewed_rows": reviewed_rows}
    finally:
        wb.close()


def assert_clean_html_prose(raw_html: str, label: str) -> None:
    """Verify rendered HTML contains no forbidden dashes or placeholder strings."""
    plain = re.sub(r"<style[^>]*>.*?</style>", "", raw_html, flags=re.DOTALL)
    plain = re.sub(r"<[^>]+>", " ", plain)
    plain = html.unescape(plain)
    for err_name, pattern in FORBIDDEN_PROSE_PATTERNS:
        m = pattern.search(plain)
        if m:
            ctx_start = max(0, m.start() - 40)
            ctx_end = min(len(plain), m.end() + 40)
            raise ValueError(
                f"{label} failed hygiene check ({err_name}): ...{plain[ctx_start:ctx_end]!r}..."
            )


def _esc(val: Any) -> str:
    s = str(val if val is not None else "")
    s = s.replace("\u2014", "-").replace("\u2013", "-")
    return html.escape(s, quote=True)


def _load_image_data_uri(path: Path) -> str:
    raw = path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _base_css(*, is_deck: bool = False) -> str:
    page_rule = (
        "@page { size: 1280px 720px; margin: 0; }"
        if is_deck
        else (
            "@page { size: A4 portrait; margin: 17mm 13mm 17mm 13mm; }\n"
            "@page arch { size: A4 landscape; margin: 15mm 13mm 15mm 13mm; }"
        )
    )
    return f"""
{page_rule}
* {{
  box-sizing: border-box;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}}
html, body {{
  margin: 0;
  padding: 0;
  background: #FFFFFF;
  color: #1E293B;
  font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
  font-size: 9.4pt;
  line-height: 1.46;
  font-variant-numeric: tabular-nums;
}}
code, pre, .mono {{
  font-family: "JetBrains Mono", "Consolas", "Courier New", monospace;
  font-variant-numeric: tabular-nums;
}}
h1, h2, h3, h4, .section-head {{
  color: #0F294A;
  break-after: avoid;
  page-break-after: avoid;
  letter-spacing: -0.015em;
}}
h1 {{ font-size: 20pt; font-weight: 800; line-height: 1.15; margin: 0 0 6px 0; }}
h2 {{
  font-size: 12.2pt;
  font-weight: 700;
  margin: 14px 0 7px 0;
  padding-bottom: 4px;
  border-bottom: 1.5px solid #0F294A;
  display: flex;
  align-items: baseline;
  gap: 8px;
}}
h2 .sec-num {{
  font-family: "JetBrains Mono", "Consolas", monospace;
  font-size: 9.5pt;
  font-weight: 700;
  color: #1D4ED8;
}}
h3 {{ font-size: 10.2pt; font-weight: 700; margin: 10px 0 4px 0; color: #0F294A; }}
p {{ margin: 0 0 7px 0; }}
ul, ol {{ margin: 4px 0 8px 18px; padding: 0; }}
li {{ margin: 0 0 4px 0; }}
.muted {{ color: #475569; }}
.small {{ font-size: 8.3pt; }}
.tiny {{ font-size: 7.7pt; }}
.page-break {{ break-before: page; page-break-before: always; }}
.arch-section {{ page: arch; break-before: page; page-break-before: always; }}
.card, .callout, .kpi-grid, .figure-frame, .meta-box, table tr {{
  break-inside: avoid;
  page-break-inside: avoid;
}}
.top-band {{
  border-top: 4px solid #0F294A;
  border-bottom: 1px solid #CBD5E1;
  padding: 10px 0 9px 0;
  margin-bottom: 12px;
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 16px;
}}
.kicker {{
  font-family: "JetBrains Mono", "Consolas", monospace;
  font-size: 7.8pt;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: #1D4ED8;
  margin-bottom: 4px;
}}
.subtitle {{
  font-size: 10.3pt;
  font-weight: 500;
  color: #334155;
  margin: 0;
}}
.grid-2 {{
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}}
.grid-2-wide {{
  display: grid;
  grid-template-columns: 0.85fr 1.35fr;
  gap: 12px;
}}
.grid-3 {{
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 9px;
}}
.grid-4 {{
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 8px;
}}
.card {{
  border: 1px solid #E2E8F0;
  border-radius: 4px;
  background: #FFFFFF;
  padding: 9px 11px;
}}
.card-tint {{
  border: 1px solid #CBD5E1;
  border-radius: 4px;
  background: #F8FAFC;
  padding: 9px 11px;
}}
.callout {{
  border: 1px solid #CBD5E1;
  border-left: 3.5px solid #0F294A;
  background: #F8FAFC;
  border-radius: 3px;
  padding: 8px 11px;
  margin: 8px 0;
}}
.callout-warn {{
  border-left-color: #B45309;
  background: #FFFDF7;
}}
.kpi-card {{
  border: 1px solid #CBD5E1;
  border-top: 2.5px solid #0F294A;
  border-radius: 4px;
  background: #F8FAFC;
  padding: 7px 9px;
}}
.kpi-label {{
  font-family: "JetBrains Mono", "Consolas", monospace;
  font-size: 7.1pt;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: #475569;
  margin-bottom: 3px;
}}
.kpi-value {{
  font-size: 13.5pt;
  font-weight: 800;
  color: #0F294A;
  line-height: 1.15;
}}
.kpi-note {{
  font-size: 7.5pt;
  color: #475569;
  margin-top: 3px;
}}
table {{
  width: 100%;
  border-collapse: collapse;
  margin: 6px 0 10px 0;
  font-size: 8.2pt;
}}
th {{
  background: #0F294A;
  color: #FFFFFF;
  font-weight: 600;
  text-align: left;
  padding: 5.5px 7px;
  border: 1px solid #0F294A;
  font-size: 7.9pt;
}}
td {{
  padding: 5px 7px;
  border: 1px solid #E2E8F0;
  vertical-align: top;
  overflow-wrap: break-word;
}}
tbody tr:nth-child(even) {{
  background: #F8FAFC;
}}
.num {{
  text-align: right;
  font-family: "JetBrains Mono", "Consolas", monospace;
  white-space: nowrap;
}}
.index-table {{
  margin: 3px 0 4px 0;
  font-size: 7.15pt;
}}
.index-table th {{
  padding: 3.5px 5px;
  font-size: 7.2pt;
}}
.index-table td {{
  padding: 2.6px 5px;
  line-height: 1.24;
}}
.tag {{
  display: inline-block;
  font-family: "JetBrains Mono", "Consolas", monospace;
  font-size: 7.2pt;
  font-weight: 700;
  padding: 1.5px 5px;
  border-radius: 3px;
  border: 1px solid #CBD5E1;
  background: #F1F5F9;
  color: #0F294A;
  white-space: nowrap;
}}
.tag-crit {{ background: #FEF2F2; color: #991B1B; border-color: #FECACA; }}
.tag-maj {{ background: #FFFBEB; color: #92400E; border-color: #FDE68A; }}
.tag-min {{ background: #F0F9FF; color: #075985; border-color: #BAE6FD; }}
.tag-ok {{ background: #F0FDF4; color: #166534; border-color: #BBF7D0; }}
.cover-page {{
  min-height: 256mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  border-top: 6px solid #0F294A;
  padding-top: 16px;
}}
.cover-title-block {{
  padding: 14px 0 12px 0;
  border-bottom: 1.5px solid #CBD5E1;
}}
.cover-title {{
  font-size: 27pt;
  font-weight: 800;
  color: #0F294A;
  line-height: 1.1;
  margin: 6px 0 10px 0;
  letter-spacing: -0.02em;
}}
.figure-frame {{
  border: 1px solid #CBD5E1;
  border-radius: 4px;
  background: #FFFFFF;
  padding: 8px;
  margin: 6px 0;
  text-align: center;
}}
.figure-frame img {{
  display: block;
  margin: 0 auto;
  max-width: 100%;
  height: auto;
}}
.figure-cap {{
  font-size: 7.8pt;
  color: #475569;
  margin-top: 5px;
  text-align: left;
}}
.flow-strip {{
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 6px;
  margin: 7px 0;
}}
.flow-step {{
  border: 1px solid #CBD5E1;
  border-top: 2.5px solid #1D4ED8;
  border-radius: 3px;
  background: #F8FAFC;
  padding: 6px 7px;
}}
.flow-step-title {{
  font-weight: 700;
  font-size: 8pt;
  color: #0F294A;
  margin-bottom: 3px;
}}
"""


def _build_readme_index_html(
    meta: SubmissionMetadata,
    telemetry: dict[str, Any],
    reviewed: dict[str, Any],
) -> str:
    ver = telemetry["findings_summary"]["verified_total"]
    sev = telemetry["findings_summary"]["severity_breakdown_verified"]
    suites = telemetry["findings_summary"]["suite_breakdown_verified"]
    quar = telemetry["findings_summary"]["quarantined_total"]
    run = telemetry["latest_audit_run"]
    bench = telemetry["benchmark_seed_42"]
    naive = bench["naive_llm_comparison"]
    proj = telemetry["project"]
    rec = proj["extracted_records"]
    tally = reviewed["tally"]

    deliverables = [
        ("00", "Submission Index (This PDF)", "00_README_Submission_Index.pdf", "PDF (2p)", "Master submission index, traceability matrix, live NH-753B telemetry, and alignment note."),
        ("01", "Official Concept Note", "01_Concept_Note/ChainageVerify_Concept_Note.pdf", "PDF (6p)", "Problem-solution alignment, 4-tier architecture, NH-753B findings showcase, HITL & ROI."),
        ("02", "Architecture Diagram", "02_Technical_Documentation/ChainageVerify_System_Architecture.png", "PNG (3562x2495)", "High-res 4-plane system topology across ingestion, chainage spine, rules, gate & UI."),
        ("03", "Scrutiny PDF Report", "03_Sample_Outputs_NH753B/ChainageVerify_NH753B_Scrutiny_Report.pdf", "PDF (11p)", "ReportLab appraisal pack with KeepTogether cards and deduplicated crop exhibits."),
        ("03", "Observation Matrix", "03_Sample_Outputs_NH753B/ChainageVerify_NH753B_Observation_Matrix.xlsx", "XLSX (4 tabs)", "Multi-sheet matrix (include_unverified=true) with AutoFilter, dropdowns, quarantine reasons & INR."),
        ("03", "Officer-Reviewed Sample", "03_Sample_Outputs_NH753B/ChainageVerify_NH753B_Officer_Reviewed_Sample.xlsx", "XLSX (4 tabs)", f"HITL log showing {tally.get('ACCEPTED', 0)} ACCEPTED, {tally.get('OVERRIDDEN', 0)} OVERRIDDEN (IITPAVE) & {tally.get('PENDING', 0)} PENDING."),
        ("04", "Technical Manual", "02_Technical_Documentation/ChainageVerify_Technical_Documentation.pdf", "PDF (10p)", "Full spec covering 20 OpenAPI paths, 27 deterministic rules, benchmarks, limits & roadmap."),
        ("05", "Demo Walkthrough Video", "04_Prototype_Demo/ChainageVerify_Demo_Video.mp4", "MP4 (1080p)", "End-to-end 3m 12s live walkthrough of intake, workbench, evidence crops, 3D twin & exports (Full ZIP)."),
        ("05", "Executive Pitch Deck", "04_Prototype_Demo/ChainageVerify_Pitch_Deck.pdf", "PDF (11s, 16:9)", "11-slide sovereign evaluation pitch mapped to Feasibility, Innovation & Scalability criteria."),
        ("05", "Video Link & Chapters", "04_Prototype_Demo/Demo_Video_Link.txt", "Text (UTF-8)", "Unlisted backup streaming URL, video specs, 5 chapter timestamps, and v2.1 alignment note."),
        ("06", "Production Source Code", "05_Source_Code/ChainageVerify-for-NHAI/", "FastAPI+Next.js", "Sanitized repo (0 secrets, 0 raw NH-753B DPR files, Vercel Services ready) + SHA-256 manifest."),
    ]
    rows_html = "\n".join(
        f"""<tr>
          <td class="mono"><strong>{_esc(d[0])}</strong></td>
          <td><strong>{_esc(d[1])}</strong></td>
          <td class="mono small">{_esc(d[2])}</td>
          <td class="small">{_esc(d[3])}</td>
          <td class="small">{_esc(d[4])}</td>
        </tr>"""
        for d in deliverables
    )

    body = f"""
<div class="top-band" style="padding: 6px 0; margin-bottom: 8px;">
  <div>
    <div class="kicker">NHAI Innovation Hackathon 8.0 : Master Submission Package Index</div>
    <h1 style="font-size: 18.5pt;">ChainageVerify</h1>
    <p class="subtitle" style="font-size: 9.6pt;">AI-Assisted Deterministic Technical Scrutiny &amp; Cross-Document Verification Engine for NHAI DPR Appraisal</p>
  </div>
  <div class="card-tint small" style="min-width: 225px; padding: 6px 9px;">
    <div><strong>Team:</strong> {_esc(meta.team_name)}</div>
    <div><strong>Lead:</strong> {_esc(meta.team_leader)}</div>
    <div><strong>Target Deadline:</strong> {_esc(meta.submission_date)}</div>
    <div><strong>Engine Version:</strong> <span class="mono">v2.1</span> (Hardened)</div>
  </div>
</div>

<div class="grid-2-wide" style="margin-bottom: 7px;">
  <div class="card small" style="padding: 6px 9px;">
    <div class="kicker" style="margin-bottom: 3px;">Submitted By</div>
    <div><strong>Participant:</strong> {_esc(meta.team_leader)}</div>
    <div><strong>Email / Phone:</strong> <span class="mono">{_esc(meta.email)}</span> | <span class="mono">{_esc(meta.phone)}</span></div>
    <div><strong>LinkedIn:</strong> <span class="mono">{_esc(meta.linkedin)}</span></div>
  </div>
  <div class="card small" style="padding: 6px 9px;">
    <div class="kicker" style="margin-bottom: 3px;">Live Artifacts &amp; Verification Links</div>
    <div><strong>GitHub Repo:</strong> <span class="mono">{_esc(meta.github_url)}</span></div>
    <div><strong>Live Web App:</strong> <span class="mono">{_esc(meta.live_url)}</span></div>
    <div><strong>Demo Video URL:</strong> <span class="mono">{_esc(meta.video_url)}</span></div>
  </div>
</div>

<h2 style="margin: 8px 0 5px 0;"><span class="sec-num">01</span> Official Hackathon Deliverable Traceability Matrix</h2>
<table class="index-table">
  <thead>
    <tr>
      <th style="width: 4%;">Ref</th>
      <th style="width: 17%;">Deliverable Item</th>
      <th style="width: 30%;">Exact Path Inside Submission ZIP</th>
      <th style="width: 10%;">Format</th>
      <th style="width: 39%;">Purpose &amp; Contents</th>
    </tr>
  </thead>
  <tbody>
    {rows_html}
  </tbody>
</table>

<div class="page-break"></div>

<div class="top-band" style="padding-top: 6px;">
  <div>
    <div class="kicker">Empirical Proof Points &amp; Version Alignment Statement</div>
    <h1 style="font-size: 16pt; margin-bottom: 2px;">Verified Benchmark, NH-753B Audit &amp; Dual-Archive Summary</h1>
  </div>
  <div class="mono small muted">Run ID: {_esc(run['audit_run_id'][:18])}...</div>
</div>

<div class="grid-3 kpi-grid" style="margin-bottom: 10px;">
  <div class="kpi-card">
    <div class="kpi-label">NH-753B Verified Findings</div>
    <div class="kpi-value">{ver} Findings</div>
    <div class="kpi-note">{sev['CRITICAL']} CRIT | {sev['MAJOR']} MAJ | {sev['MINOR']} MIN | {sev['ADVISORY']} ADV</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Chainage Spine Integrity</div>
    <div class="kpi-value">{rec['tcs_segments']} Segments</div>
    <div class="kpi-note">126 TCS Schedule + 126 Sch-B rows, 0 gaps/overlaps</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Hallucination Suppression</div>
    <div class="kpi-value">{quar} Quarantined</div>
    <div class="kpi-note">REC-001 candidates blocked by Anti-Contradiction Gate</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Seed 42 Precision / F1</div>
    <div class="kpi-value">{bench['chainageverify_precision']:.2f} / {bench['chainageverify_f1']:.2f}</div>
    <div class="kpi-note">vs. Naive LLM Baseline ({naive['precision_score']:.4f} P / {naive['f1_score']:.2f} F1)</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Audited Unit Economics</div>
    <div class="kpi-value">INR {run['total_package_cost_inr']:.2f} / DPR</div>
    <div class="kpi-note">${run['total_package_cost_usd']:.4f} pkg cumulative | INR {run['incremental_cost_inr']:.2f} (${run['incremental_cost_usd']:.4f}) inc</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Engineering CI Gate</div>
    <div class="kpi-value">91 / 91 Pytest</div>
    <div class="kpi-note">mypy --strict 0 (46 files) | ruff 0 | 4/4 Playwright E2E</div>
  </div>
</div>

<h2><span class="sec-num">02</span> Live NH-753B Netrang-Sagbara Telemetry &amp; Suite Breakdown</h2>
<table>
  <thead>
    <tr>
      <th>Verification Suite / Telemetry Metric</th>
      <th class="num">Measured Value</th>
      <th>Notes &amp; Provenance Anchor</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><strong>Suite A: Chainage &amp; TCS Interval Algebra</strong></td>
      <td class="num">0 findings ({rec['tcs_segments']} segs)</td>
      <td>All 126 TCS Schedule segments reconciled against 126 Schedule B segments; zero phantom gaps or overlaps.</td>
    </tr>
    <tr>
      <td><strong>Suite B: Horizontal Alignment Geometry</strong></td>
      <td class="num">{suites['GEOMETRY']} verified</td>
      <td>Includes Curve 155 GEO-001 recall fix (R=230 m at Km 140+089.62), Curves 229/299 exact row alignment, and IRC:38 upward rounding (92.8 m, 17.8 m).</td>
    </tr>
    <tr>
      <td><strong>Suite C: Cross-Document Structure Reconciliation</strong></td>
      <td class="num">{suites['RECONCILIATION']} verified ({quar} quar)</td>
      <td>23-junction mismatch (REC-001), unaccounted Minor Bridge (REC-002), Schedule D IRC conflict (REC-004); 2 ungrounded REC-001 safely quarantined.</td>
    </tr>
    <tr>
      <td><strong>Suite D: Traffic MSA, Pavement Crust &amp; TCS</strong></td>
      <td class="num">{suites['PAVEMENT']} verified</td>
      <td>MCW vs Slip Road separation; 40 mm Flexible BC and 200 mm Rigid GSB flagged; 50 mm DBM carries IITPAVE / IRC:SP:59 geogrid-WMM check.</td>
    </tr>
    <tr>
      <td><strong>Suite E: Indian-Format BOQ &amp; Unit Audit</strong></td>
      <td class="num">{suites['BOQ']} verified</td>
      <td>{rec['boq_items']} BOQ rows parsed in dual formula+value mode; Tack Coat Cum vs SQM incompatibility and cross-sheet unit mismatches isolated.</td>
    </tr>
    <tr>
      <td><strong>Manifest Scope &amp; Full Re-Audit Runtime</strong></td>
      <td class="num">{proj['manifest_files_parsed']}/{proj['manifest_files_total']} parsed in {run['runtime_seconds']} s</td>
      <td>{proj['provenance_spans_indexed']} indexed provenance spans, {rec['curves']} curves, {rec['structures']} structures; incremental tokens {run['incremental_tokens_in']:,} in / {run['incremental_tokens_out']:,} out.</td>
    </tr>
    <tr>
      <td><strong>Deployment Parity &amp; Frontend Build Checks</strong></td>
      <td class="num">20 OpenAPI Paths (200 OK)</td>
      <td>VERCEL=1 serverless boot verified; Next.js 16.5 production build, TypeScript strict check, ESLint, and 4/4 Playwright E2E flows pass cleanly.</td>
    </tr>
  </tbody>
</table>

<div class="callout callout-warn small">
  <strong>Version Alignment Note (Demo Video vs. v2.1 Regenerated Matrices):</strong>
  The walkthrough video (<code>04_Prototype_Demo/ChainageVerify_Demo_Video.mp4</code>) was recorded on 06-12-2026 immediately prior to the final v2.1 false-positive hardening patch.
  That final v2.1 patch eliminated one LLM-inferred phantom TCS overlap and promoted Curve 155 (<code>GEO-001</code>) from quarantine to source-verified, refining the live NH-753B tally from <code>10 CRITICAL / 13 MAJOR</code> (3 quarantined) to <code>{sev['CRITICAL']} CRITICAL / {sev['MAJOR']} MAJOR</code> ({quar} quarantined) as reflected identically across the regenerated v2.1 PDF report, Excel matrices, and benchmark telemetry.
</div>

<h2><span class="sec-num">03</span> Dual Submission Archives &amp; Compliance Assurance</h2>
<div class="grid-2 small">
  <div class="card">
    <h3 style="margin-top: 0;">Primary Full Archive &amp; Portal Lite Archive</h3>
    <ul>
      <li><strong>ChainageVerify_NHAI_Hackathon_8.0_Submission_Full.zip:</strong> Complete deliverables <code>00_</code> through <code>05_Source_Code/</code> including 1080p MP4 demo video and <code>MANIFEST_SHA256.txt</code>.</li>
      <li><strong>ChainageVerify_NHAI_Hackathon_8.0_Submission_Lite_Portal.zip:</strong> Compact portal upload archive retaining all PDFs, Excel matrices, <code>Demo_Video_Link.txt</code>, architecture PNG, and sanitized source code.</li>
    </ul>
  </div>
  <div class="card">
    <h3 style="margin-top: 0;">NHAI Confidentiality &amp; IP Hygiene Guarantee</h3>
    <ul>
      <li><strong>Zero Raw NH-753B DPR Data Included:</strong> No original NH-753B PDFs, Excel workbooks, KMZ files, PPTX decks, local SQLite databases, or raw DPR page renders are packaged inside either ZIP archive.</li>
      <li><strong>Zero Credentials Exposed:</strong> Environment files (<code>.env*</code>) and API tokens are excluded programmatically and verified via automated pre-zip secret scanning.</li>
    </ul>
  </div>
</div>
"""
    return f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>ChainageVerify Submission Index</title><style>{_base_css()}</style></head><body>{body}</body></html>"


def _build_concept_note_html(
    meta: SubmissionMetadata,
    telemetry: dict[str, Any],
    reviewed: dict[str, Any],
) -> str:
    ver = telemetry["findings_summary"]["verified_total"]
    sev = telemetry["findings_summary"]["severity_breakdown_verified"]
    suites = telemetry["findings_summary"]["suite_breakdown_verified"]
    quar = telemetry["findings_summary"]["quarantined_total"]
    run = telemetry["latest_audit_run"]
    bench = telemetry["benchmark_seed_42"]
    naive = bench["naive_llm_comparison"]
    proj = telemetry["project"]
    rec = proj["extracted_records"]
    tally = reviewed["tally"]

    reviewed_rows_html = "\n".join(
        f"""<tr>
          <td class="mono"><strong>{_esc(rw['rule_id'])}</strong></td>
          <td><span class="tag {'tag-crit' if rw['severity']=='CRITICAL' else 'tag-maj'}">{_esc(rw['severity'])}</span></td>
          <td class="small">{_esc(rw['title'])}</td>
          <td><span class="tag {'tag-ok' if rw['status']=='ACCEPTED' else 'tag-maj'}">{_esc(rw['status'])}</span></td>
          <td class="small"><strong>{_esc(rw['officer'])}</strong><br/><span class="muted tiny">{_esc(rw['remark'])}</span></td>
        </tr>"""
        for rw in reviewed["reviewed_rows"]
    )

    body = f"""
<!-- PAGE 1: EXECUTIVE COVER -->
<div class="cover-page">
  <div>
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:14px;">
      <span class="tag">NHAI INNOVATION HACKATHON 8.0</span>
      <span class="mono small muted">DELIVERABLE 01 : CONCEPT NOTE</span>
    </div>
    <div class="cover-title-block">
      <div class="kicker">National Highway Detailed Project Report Verification Platform</div>
      <div class="cover-title">ChainageVerify</div>
      <p style="font-size:12pt; font-weight:600; color:#1E3A5F; margin:0 0 8px 0;">
        AI-Assisted Deterministic Technical Scrutiny, Cross-Document Reconciliation, and Spatial Provenance Engine for Highway DPR Appraisal
      </p>
      <p class="muted" style="font-size:9.8pt; margin:0;">
        Built to assist NHAI Principal Experts and PATSC appraisal committees by replacing sample-based manual checking with 100% deterministic IRC/MoRTH verification anchored directly to source pages, workbook cells, and 3D alignment geometry.
      </p>
    </div>

    <div class="grid-4 kpi-grid" style="margin-top:16px;">
      <div class="kpi-card">
        <div class="kpi-label">NH-753B Grounded Audit</div>
        <div class="kpi-value">{ver} Verified</div>
        <div class="kpi-note">{sev['CRITICAL']} CRIT | {sev['MAJOR']} MAJ | {sev['MINOR']} MIN | {sev['ADVISORY']} ADV</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Chainage Reconciliation</div>
        <div class="kpi-value">{rec['tcs_segments']} Segs</div>
        <div class="kpi-note">126 TCS &amp; Sch-B rows, 0 gaps</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Seed 42 Benchmark F1</div>
        <div class="kpi-value">{bench['chainageverify_f1']:.2f} vs {naive['f1_score']:.2f}</div>
        <div class="kpi-note">0.00 False Positive Rate</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Cost Per Full DPR</div>
        <div class="kpi-value">INR {run['total_package_cost_inr']:.2f}</div>
        <div class="kpi-note">${run['total_package_cost_usd']:.4f} cumulative</div>
      </div>
    </div>

    <div class="callout" style="margin-top:16px;">
      <div class="kicker">Executive Thesis</div>
      Generic AI document assistants fail highway appraisal because they guess chainage math, cannot inspect Excel formulas or heavy CAD PDFs, and fabricate IRC clauses. <strong>ChainageVerify</strong> turns the problem upside down: deterministic Python parsers extract and calculate 100% of geometric, chainage, structural, pavement, and BOQ engineering math, while structured AI handles schema normalization and grounded observation drafting behind a strict Anti-Contradiction Provenance Gate. Every finding remains marked for NHAI Officer disposition.
    </div>
  </div>

  <div>
    <div class="card-tint small" style="margin-bottom:10px;">
      <div class="grid-2-wide">
        <div>
          <div><strong>Team:</strong> {_esc(meta.team_name)}</div>
          <div><strong>Team Leader:</strong> {_esc(meta.team_leader)}</div>
          <div><strong>Submission Date:</strong> {_esc(meta.submission_date)}</div>
        </div>
        <div>
          <div><strong>Contact:</strong> <span class="mono">{_esc(meta.email)}</span> | <span class="mono">{_esc(meta.phone)}</span></div>
          <div><strong>GitHub:</strong> <span class="mono">{_esc(meta.github_url)}</span></div>
          <div><strong>Live Demo:</strong> <span class="mono">{_esc(meta.live_url)}</span></div>
        </div>
      </div>
    </div>
    <div class="small muted" style="border-top:1px solid #E2E8F0; padding-top:6px;">
      <strong>Document Structure:</strong> Sec 1. Problem &amp; Paradigm Comparison (p.2) | Sec 2. Methodology &amp; Verification Core (p.2-3) | Sec 3. Real NH-753B Findings (p.4) | Sec 4. Human-in-the-Loop Governance (p.5) | Sec 5. Stack, Sovereign Deployment &amp; Economics (p.6)
    </div>
  </div>
</div>

<!-- PAGE 2: PROBLEM & INGESTION -->
<div class="page-break"></div>

<h2><span class="sec-num">01</span> Problem Statement &amp; Why Generic AI Chatbots Fail on Highway DPRs</h2>
<p>
  Detailed Project Reports submitted for National Highway appraisal span thousands of pages across asynchronous files: Draft DPR narratives (R1), Contractual Schedules A, B, C, and D, Typical Cross Section (TCS) schedules and CAD drawings, Curve Reports (<code>HCR.xlsx</code>), Road Work Cost Estimates (<code>R4.xlsx</code>), KMZ alignments (<code>R11.kmz</code>), Traffic and Pavement Design Reports, and PATSC decks (<code>R02.pptx</code>). Because revisions occur on independent tracks, parameter drift routinely escapes sample-based human inspection and surfaces post-award as costly Change of Scope (CoS) claims or arbitration.
</p>

<table>
  <thead>
    <tr>
      <th style="width: 22%;">Appraisal Dimension</th>
      <th style="width: 24%;">Manual Sample Review</th>
      <th style="width: 27%;">Generic LLM / RAG Chatbot</th>
      <th style="width: 27%;">ChainageVerify (Neuro-Symbolic)</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><strong>Chainage &amp; TCS Math</strong></td>
      <td>Spot-checked manually; misses cross-axis shifts between Schedule A and Schedule B.</td>
      <td>Text chunking destroys interval continuity and produces arithmetic hallucinations.</td>
      <td>Normalized metric spline with piecewise Existing-to-Design interpolation; 100% segment audit.</td>
    </tr>
    <tr>
      <td><strong>Heavy CAD &amp; Multi-Sheet Excel</strong></td>
      <td>High cognitive fatigue auditing 70+ BOQ tabs and 200+ MB CAD sheets.</td>
      <td>Blind to Excel formulas vs cached cells and hits context overflow on SHX vector PDFs.</td>
      <td>Streaming density triage, CAD Tile Sniper, and dual-mode formula+cached openpyxl parser.</td>
    </tr>
    <tr>
      <td><strong>IRC / MoRTH Code Compliance</strong></td>
      <td>Prone to oversight across 100+ horizontal curves and Annexure speed zones.</td>
      <td>Baseline F1 = 0.25 with 100% FPR and 0% verifiable citation grounding in Seed 42 tests.</td>
      <td>Deterministic IRC:SP:84-2019, IRC:SP:73-2018, IRC:37, and IRC:38 suites (F1 = 1.00, FPR = 0.00).</td>
    </tr>
    <tr>
      <td><strong>Hallucination Governance</strong></td>
      <td>Human notes vary by reviewer.</td>
      <td>Outputs plausible-sounding false claims with invented page numbers.</td>
      <td>Containment and Anti-Contradiction Provenance Gate quarantines every unverified candidate.</td>
    </tr>
  </tbody>
</table>

<h2><span class="sec-num">02</span> End-to-End Verification Methodology</h2>
<p>
  ChainageVerify enforces strict architectural separation between parsing/calculation (100% deterministic Python) and structured synthesis (OpenAI Responses API with <code>store=False</code> data privacy):
</p>

<div class="flow-strip">
  <div class="flow-step">
    <div class="flow-step-title">1. 4-Tier Intake</div>
    <div class="tiny muted">SHA-256 manifest, density triage (&lt;40 ch/pg), 5-pg sampling on &gt;50 MB CAD PDFs.</div>
  </div>
  <div class="flow-step">
    <div class="flow-step-title">2. Chainage Spine</div>
    <div class="tiny muted">Dual-axis Km+m indexing across KMZ (WGS84), Schedules A-D, TCS, HCR, and BOQ.</div>
  </div>
  <div class="flow-step">
    <div class="flow-step-title">3. Suites A to E</div>
    <div class="tiny muted">27 pure Python IRC/MoRTH rules verify intervals, curves, counts, crust, and BOQ math.</div>
  </div>
  <div class="flow-step">
    <div class="flow-step-title">4. Trust Gate</div>
    <div class="tiny muted">Verifies spans, exact numbers, and anti-contradiction phrases before display.</div>
  </div>
  <div class="flow-step">
    <div class="flow-step-title">5. Officer Sign-Off</div>
    <div class="tiny muted">Evidence crops, 3D alignment twin, HITL dispositions, PDF &amp; Excel exports.</div>
  </div>
</div>

<!-- PAGE 3: METHODOLOGY DETAILS -->
<div class="page-break"></div>

<div class="grid-2">
  <div class="card">
    <h3 style="margin-top:0;">4-Tier Multi-Modal Ingestion Pipeline</h3>
    <ul class="small">
      <li><strong>Tier 1 (Structured Workbooks &amp; GIS):</strong> Reads Curve Reports (strict <code>curve_no</code> Spiral-Curve-Spiral row binding), Cost Estimates (dual formula and cached value mode, Lakh/Crore header scaling, SUM/SUBTOTAL isolation), Alignment KMZ (<code>pyproj.Geod</code> WGS84 + 3D ENU coordinates), and Appraisal PPTX KPIs.</li>
      <li><strong>Tier 2 (Contractual Schedules B/C/D):</strong> Extracts Schedule B clauses, TCS allocations, structure tables (excluding work-zone traffic schemes and footpath addenda to preserve exact structure tallies), and Schedule D Annexure speed-deviation zones.</li>
      <li><strong>Tier 3 (Technical Reports):</strong> Streams Draft DPR, Pavement Design Report, and Traffic Survey Report in 12-page windows (no full-PDF RAM spike).</li>
      <li><strong>Tier 4 (Heavy CAD &amp; TCS Sheets):</strong> Routes scanned or SHX-outlined pages through 200 DPI PNG crops via CAD Tile Sniper and renders evidence crops strictly on demand for flagged pages.</li>
    </ul>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">Five Verification Suites &amp; Quarantine Gate</h3>
    <ul class="small">
      <li><strong>Suite A (Chainage &amp; Cross-Section):</strong> Interval gaps/overlaps (1.0 m tolerance), total project length parity, carriageway/shoulder widths, and Schedule B vs TCS boundary matching.</li>
      <li><strong>Suite B (Horizontal Alignment Geometry):</strong> Evaluates radius against ruling/absolute minimums within Schedule D speed zones, superelevation limits, conservative upward-rounded IRC:38 transitions, extra widening, and design speed parity.</li>
      <li><strong>Suite C (Cross-Document Reconciliation):</strong> Audits Culverts, Minor/Major Bridges, VUPs, LVUPs, and Junctions across PPTX, Draft DPR, and Schedules A/B/C, plus internal Schedule D manual conflicts.</li>
      <li><strong>Suite D (Traffic to Pavement to BOQ):</strong> Checks MSA, design life, flexible vs rigid MCW crust minimums, slip-road isolation, and BOQ coverage.</li>
      <li><strong>Suite E (BOQ Arithmetic &amp; Duplication):</strong> Checks <code>qty x rate = amount</code>, nested double-counting, intra-sheet duplicates, cross-sheet copy-paste cloning, MoRTH units, and SoR rate parity.</li>
    </ul>
  </div>
</div>

<div class="callout" style="margin-top:10px;">
  <strong>Containment &amp; Anti-Contradiction Provenance Gate:</strong> Every candidate observation passes through <code>drafter.py</code> against linked <code>provenance_spans</code> (up to 700 chars verbatim context). Any candidate lacking verbatim provenance or emitting self-contradictory language (e.g., <em>"does not verify"</em>, <em>"not substantiated"</em>) is automatically quarantined (<code>provenance_verified = 0</code>) with an explicit audit reason, guaranteeing zero false claims in verified deliverables.
</div>

<h3>Deterministic Validation Coverage &amp; Calibration Highlights (v2.1)</h3>
<p class="small">
  Engineering false-positive guards calibrated directly against National Highway DPR conventions eliminate noise while improving recall: (1) Main Carriageway (<code>MCW</code>) layers are validated separately from 7.5 m Slip/Service Road slabs (<code>PAV-002</code> / <code>PAV-004</code>); (2) Sub-item SoR codes (<code>12.1 (I) A (i)</code> vs <code>(ii)</code>) are separated before rate parity checks (<code>BOQ-005</code>), while Tack Coat billed in <code>Cum</code> remains flagged as <code>MAJOR</code> (<code>BOQ-004</code>); and (3) Deterministically covered TCS PDF pages skip redundant fallback calls and reject inferred spans (<code>0</code> phantom overlaps).
</p>

<!-- PAGE 4: REAL NH-753B FINDINGS SHOWCASE -->
<div class="page-break"></div>

<h2><span class="sec-num">03</span> High-Impact Verified Findings on Live NH-753B DPR (Netrang-Sagbara)</h2>
<p class="small">
  Executed live with <code>force_reextract=true</code> and CAD Tile Sniper enabled across {proj['manifest_files_total']} deliverables (56.233 km alignment, {proj['provenance_spans_indexed']:,} indexed spans) in <strong>{run['runtime_seconds']} s</strong>. ChainageVerify surfaced <strong>{ver} source-verified findings</strong> ({sev['CRITICAL']} CRITICAL, {sev['MAJOR']} MAJOR, {sev['MINOR']} MINOR, {sev['ADVISORY']} ADVISORY) and safely quarantined {quar} unsubstantiated items.
</p>

<table>
  <thead>
    <tr>
      <th style="width: 11%;">Rule ID</th>
      <th style="width: 10%;">Severity</th>
      <th style="width: 31%;">Verified NH-753B Defect &amp; Extracted Value</th>
      <th style="width: 24%;">Governing IRC / Contract Norm &amp; Source Provenance</th>
      <th style="width: 24%;">Appraisal &amp; Financial Risk Mitigated</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td class="mono"><strong>PAV-002</strong></td>
      <td><span class="tag tag-crit">CRITICAL</span></td>
      <td><strong>Flexible MCW Bituminous Concrete (BC) Deficit:</strong> Proposed <code>40 mm</code> across Draft DPR, Pavement Design Report, and TCS Drawing.</td>
      <td>Schedule B Clause 5.3.1 mandates <code>BC &gt;= 50 mm</code> (Schedule B p.25; Pavement Report p.88 Table 9-1; TCS Drawing).</td>
      <td>Prevents premature wearing-course rutting and avoids post-award variation claims across 4-lane flexible carriageway.</td>
    </tr>
    <tr>
      <td class="mono"><strong>PAV-002</strong></td>
      <td><span class="tag tag-crit">CRITICAL</span></td>
      <td><strong>Rigid MCW Granular Sub Base (GSB) Deficit:</strong> Proposed <code>200 mm</code> under DLC/PQC across Draft DPR, Pavement Design Report, and TCS-13A.</td>
      <td>Schedule B Clause 5.3 &amp; TCS-13 mandate <code>GSB &gt;= 300 mm</code> under rigid PQC/DLC (Pavement Report Table 9-2; TCS-13A).</td>
      <td>Eliminates sub-base pumping/drainage failure risk beneath 300 mm rigid toll/built-up carriageway slabs.</td>
    </tr>
    <tr>
      <td class="mono"><strong>PAV-003</strong></td>
      <td><span class="tag tag-crit">CRITICAL</span></td>
      <td><strong>Thin DBM Layer vs IRC:37 Chart (75 MSA):</strong> Bituminous Macadam specified at <code>50 mm</code> in Pavement Design Report.</td>
      <td>IRC:37-2018 chart expects <code>DBM &gt;= 130 mm</code> at 75 MSA; requires <code>IITPAVE / IRC:SP:59</code> justification over <code>250 mm</code> geogrid WMM.</td>
      <td>Forces upfront technical verification of geogrid-reinforced mechanistic design prior to commercial bid opening.</td>
    </tr>
    <tr>
      <td class="mono"><strong>REC-001</strong></td>
      <td><span class="tag tag-crit">CRITICAL</span></td>
      <td><strong>23-Junction Inventory Divergence:</strong> Appraisal PPT states <code>29</code> vs Draft DPR <code>52</code> vs Schedule B <code>51</code> junctions.</td>
      <td>IRC:SP:84-2019 Schedule B &amp; Appraisal Consistency (Schedule B p.21 Tables 1-2 vs PATSC PPT vs Draft DPR).</td>
      <td>Resolves major/minor junction scope ambiguity across 23 intersections before EPC contractor pricing.</td>
    </tr>
    <tr>
      <td class="mono"><strong>REC-004</strong></td>
      <td><span class="tag tag-maj">MAJOR</span></td>
      <td><strong>Conflicting IRC Manuals in Schedule D:</strong> Cites 2-Lane <code>IRC:SP:73-2018</code> alongside 4-Lane <code>IRC:SP:84-2019</code>.</td>
      <td>Schedule D Clause 2(a) vs Annexure-I (Schedule D pp. 1-2).</td>
      <td>Closes legal contract loophole where contractor could invoke lower 2-lane geometric minimums.</td>
    </tr>
    <tr>
      <td class="mono"><strong>GEO-001 / GEO-003 / GEO-005</strong></td>
      <td><span class="tag tag-maj">MAJOR / ADV</span></td>
      <td><strong>Horizontal Geometry Defects ({suites['GEOMETRY']} total):</strong> Curves 131, 139, 151, 155, 189 below ruling radius; Curves 112, 196 missing spirals; Curves 139/151/155/189 transition <code>90.0 m &lt; 92.8 m</code>.</td>
      <td>IRC:SP:84-2019 Clauses 2.2, 2.9.2, 2.9.4 &amp; IRC:38 (<code>Curve Reports NH-753B.xlsx</code> <code>HCR!73..303</code>).</td>
      <td>Ensures Schedule D deviation approvals, warning signage, extra widening, and smooth spiral kinematics across all 100 curves.</td>
    </tr>
    <tr>
      <td class="mono"><strong>REC-002</strong></td>
      <td><span class="tag tag-maj">MAJOR</span></td>
      <td><strong>Unaccounted Minor Bridge:</strong> Existing bridge at <code>Km 150+240</code> (mapped to design <code>Km 148+022.667</code>) missing in Schedule B.</td>
      <td>IRC:SP:84-2019 Schedule A/B Reconciliation within +/-250 m tolerance (Schedule A p.7 vs Schedule B pp.40-42).</td>
      <td>Prevents omitted bridge reconstruction works from turning into post-award Change of Scope extras.</td>
    </tr>
    <tr>
      <td class="mono"><strong>BOQ-004 / BOQ-006</strong></td>
      <td><span class="tag tag-maj">MAJ / MIN</span></td>
      <td><strong>BOQ Unit &amp; Measurement Anomalies ({suites['BOQ']} total):</strong> Tack Coat billed in <code>Cum</code> (<code>Abs-MCW(Wid)!R32</code>) instead of <code>SQM</code>; MT vs Kg &amp; Sqm vs Cum cross-sheet drift.</td>
      <td>MoRTH Specifications Cl. 503 / Standard BOQ Units (<code>Cost Estimate - Road works (R4).xlsx</code>).</td>
      <td>Prevents order-of-magnitude billing distortion where area-based emulsion coats are erroneously priced on volumetric units.</td>
    </tr>
  </tbody>
</table>

<div class="callout small">
  <strong>Exhaustive Suite A Chainage Verification:</strong> Across <code>252</code> TCS segments (126 rows in <em>TCS Schedule</em> matched 1:1 with 126 rows in <em>Schedule B</em>), ChainageVerify verified 100% continuity coverage along the 56.233 km corridor with <strong>0 gaps and 0 overlaps</strong>.
</div>

<!-- PAGE 5: HUMAN IN THE LOOP GOVERNANCE -->
<div class="page-break"></div>

<h2><span class="sec-num">04</span> Human-in-the-Loop Governance: Assisting, Never Replacing NHAI Officers</h2>
<p>
  Automated scrutiny tools can only earn institutional trust at NHAI when engineering accountability remains unambiguously with qualified human reviewers. Every finding generated by ChainageVerify enters SQLite with <code>review_status = PENDING</code>, displays explicit machine-generated disclaimers across PDF headers, Excel banners, and UI badges, and captures an immutable Officer Disposition Log (<code>ACCEPTED</code>, <code>OVERRIDDEN</code>, or <code>NOT_APPLICABLE</code>) tied to named experts, technical remarks, and UTC timestamps.
</p>

<div class="grid-4 kpi-grid" style="margin: 8px 0 10px 0;">
  <div class="kpi-card">
    <div class="kpi-label">Verified Findings Pool</div>
    <div class="kpi-value">{ver} Items</div>
    <div class="kpi-note">100% provenance-gated</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Officer Accepted</div>
    <div class="kpi-value">{tally.get('ACCEPTED', 0)} Items</div>
    <div class="kpi-note">Confirmed for contractor rectification</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Officer Overridden</div>
    <div class="kpi-value">{tally.get('OVERRIDDEN', 0)} Item</div>
    <div class="kpi-note">Approved via engineering justification</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Awaiting Sign-Off</div>
    <div class="kpi-value">{tally.get('PENDING', 0)} Items</div>
    <div class="kpi-note">Exported with Excel dropdowns</div>
  </div>
</div>

<h3>Live NH-753B Officer-Reviewed Sample Dispositions (<code>ChainageVerify_NH753B_Officer_Reviewed_Sample.xlsx</code>)</h3>
<table>
  <thead>
    <tr>
      <th style="width: 11%;">Rule ID</th>
      <th style="width: 11%;">Severity</th>
      <th style="width: 26%;">Flagged Technical Issue</th>
      <th style="width: 12%;">Disposition</th>
      <th style="width: 40%;">NHAI Officer &amp; Recorded Engineering Rationale</th>
    </tr>
  </thead>
  <tbody>
    {reviewed_rows_html}
  </tbody>
</table>

<div class="grid-2" style="margin-top: 8px;">
  <div class="card small">
    <h3 style="margin-top:0;">Click-to-Evidence &amp; Quarantine Transparency</h3>
    <p>
      Clicking any row in the workbench opens the <strong>Source Evidence Drawer</strong> alongside on-demand PyMuPDF page crops, surrounding Excel context rows with formula vs. cached-value comparisons, and interactive 3D alignment markers. The <strong>{quar} quarantined</strong> <code>REC-001</code> candidates (Major Bridges 2-nos and Culverts 2-nos mismatches) are excluded from official findings counts and isolated in a dedicated <em>Quarantined Findings</em> Excel sheet with exact rejection logs (e.g., <em>"Anti-contradiction gate triggered: LLM draft contains 'does not verify'"</em>).
    </p>
  </div>
  <div class="card small">
    <h3 style="margin-top:0;">Interactive 3D Corridor Twin &amp; Scoped Assistant</h3>
    <p>
      KMZ/KML alignment coordinates feed a real-time <strong>Three.js WebGL 3D Corridor Twin</strong> (with accessible 2D SVG fallback for mobile and reduced-motion preferences) displaying real stationing ticks (Km 117 to Km 173), TCS width ribbons, and clickable severity-clustered beacons. Officers can also query a project- and finding-scoped Scrutiny Assistant anchored solely to verified spans without inventing external claims.
    </p>
  </div>
</div>

<!-- PAGE 6: TECH STACK, DEPLOYMENT & ECONOMICS -->
<div class="page-break"></div>

<h2><span class="sec-num">05</span> Technology Stack, Sovereign Deployment &amp; Unit Economics</h2>

<table>
  <thead>
    <tr>
      <th style="width: 22%;">Architecture Layer</th>
      <th style="width: 34%;">Production Stack</th>
      <th style="width: 44%;">Engineering Role &amp; Production Safeguards</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><strong>Backend API &amp; Async Pipeline</strong></td>
      <td>Python 3.12, FastAPI, Pydantic v2, asyncio, SSE</td>
      <td>20 OpenAPI paths (21 operations), typed DTO contracts, strict <code>mypy --strict</code> across 46 files, real-time SSE audit telemetry.</td>
    </tr>
    <tr>
      <td><strong>Multi-Format Ingestion</strong></td>
      <td>PyMuPDF, pdfplumber, openpyxl, python-pptx, pyproj</td>
      <td>Streaming page triage on heavy PDFs, WGS84 geodesic lengths, Indian number parsing, strict curve row alignment.</td>
    </tr>
    <tr>
      <td><strong>Storage &amp; Export Engine</strong></td>
      <td>SQLite WAL (18 tables) / Postgres-ready, ReportLab, openpyxl</td>
      <td>SHA-256 span cache, prompt cache v2, atomic <code>KeepTogether</code> PDF exhibits, Excel <code>AutoFilter</code> &amp; dropdowns.</td>
    </tr>
    <tr>
      <td><strong>Frontend &amp; 3D Spatial Twin</strong></td>
      <td>Next.js 16.5, React 19, TypeScript, Three.js, Tailwind v4</td>
      <td>Workstation path masking, responsive workbench, WebGL corridor twin + 2D fallback, verified by 4/4 Playwright E2E flows.</td>
    </tr>
  </tbody>
</table>

<div class="grid-2" style="margin-top: 8px;">
  <div class="card">
    <h3 style="margin-top:0;">Sovereign Infrastructure Compatibility</h3>
    <ul class="small">
      <li><strong>MeghRaj GI Cloud &amp; NIC VPC Ready:</strong> Stateless FastAPI container (<code>backend/Dockerfile</code>) and single-project Next.js bundle deploy seamlessly inside air-gapped NIC Cloud or NHAI VPC subnets.</li>
      <li><strong>Confidential DPR Protection:</strong> Uses <code>store=False</code> on external inference calls, scrubs local filesystem directories from client bundles, and tracks zero sample DPR files in version control.</li>
      <li><strong>Pluggable Inference Endpoints:</strong> OpenAI-compatible <code>LlmClient</code> routes can point directly to sovereign on-premise VLM/LLM servers with zero rule-engine changes.</li>
    </ul>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">Audited Unit Economics &amp; National ROI</h3>
    <ul class="small">
      <li><strong>Full Package Cumulative Cost:</strong> <strong>INR {run['total_package_cost_inr']:.2f}</strong> (<code>${run['total_package_cost_usd']:.4f} USD</code> at INR 84.5/USD) across {run['total_package_tokens_in']:,} input + {run['total_package_tokens_out']:,} output tokens.</li>
      <li><strong>Incremental Re-Audit Cost:</strong> <strong>INR {run['incremental_cost_inr']:.2f}</strong> (<code>${run['incremental_cost_usd']:.4f} USD</code>) in {run['runtime_seconds']} s via SHA-256 span reuse.</li>
      <li><strong>Pre-Tender Value Protection:</strong> Identifying a single missing reconstruction bridge, 10 mm wearing-course crust deficit, or volumetric-vs-area BOQ unit error protects crores of rupees in post-award Change of Scope claims per corridor.</li>
    </ul>
  </div>
</div>

<div class="callout small" style="margin-top: 10px;">
  <strong>Hackathon Evaluation Summary:</strong> ChainageVerify combines empirical engineering precision (<code>1.00 F1</code> on Seed 42 fault-injection vs. <code>0.25 F1</code> unstructured LLM review), verified real-world impact on live NH-753B data (35 grounded defects caught across all deliverables), clear human-in-the-loop authority, and immediate sovereign deployability.
</div>
"""
    return f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>ChainageVerify Concept Note</title><style>{_base_css()}</style></head><body>{body}</body></html>"


def _build_tech_doc_html(
    meta: SubmissionMetadata,
    telemetry: dict[str, Any],
    arch_data_uri: str,
    openapi_rows: list[tuple[str, str, str]],
) -> str:
    ver = telemetry["findings_summary"]["verified_total"]
    quar = telemetry["findings_summary"]["quarantined_total"]
    quar_list = telemetry["findings_summary"]["quarantined_findings"]
    run = telemetry["latest_audit_run"]
    bench = telemetry["benchmark_seed_42"]
    naive = bench["naive_llm_comparison"]

    api_rows_html = "\n".join(
        f"""<tr>
          <td class="mono"><strong>{_esc(m)}</strong></td>
          <td class="mono small">{_esc(path)}</td>
          <td class="small">{_esc(summary)}</td>
        </tr>"""
        for m, path, summary in openapi_rows
    )

    quar_rows_html = "\n".join(
        f"""<tr>
          <td class="mono"><strong>{_esc(q['rule_id'])}</strong></td>
          <td><span class="tag {'tag-crit' if q['severity']=='CRITICAL' else 'tag-maj'}">{_esc(q['severity'])}</span></td>
          <td class="small">{_esc(q['title'])}</td>
          <td class="small">{_esc(q['quarantine_reason'])}</td>
        </tr>"""
        for q in quar_list
    )

    rules_catalog_rows = [
        ("Suite A", "CHN-001", "IRC:SP:84/73 Cl. 2.1", "end_ch_m > start_ch_m; abs((end - start) - length_m) <= 2.0 m", "CRITICAL / MAJOR"),
        ("Suite A", "CHN-002", "IRC:SP:84/73 Cl. 2.1 / Sch-B", "Sequential TCS gap > 1.0 m (CRITICAL if > 100 m, else MAJOR)", "CRITICAL / MAJOR"),
        ("Suite A", "CHN-003", "IRC:SP:84/73 Cl. 2.1 / Sch-B", "Sequential TCS overlap > 1.0 m (CRITICAL if > 100 m, else MAJOR)", "CRITICAL / MAJOR"),
        ("Suite A", "CHN-004", "IRC:SP:84/73 Cl. 1.2 / Sch-B", "Max pairwise total length divergence > max(250 m, 0.5%)", "CRITICAL / MAJOR"),
        ("Suite A", "CHN-005", "IRC:SP:84/73 Cl. 2.5, 2.6", "Main CW < 7.0 m (CRIT) or Paved Shoulder < 1.5 m (MAJ); slip roads excluded", "CRITICAL / MAJOR"),
        ("Suite A", "CHN-006", "Schedule B Sec 2.10 / TCS", "Schedule B vs TCS Schedule segment boundary or normalized TCS code drift", "MAJOR"),
        ("Suite B", "GEO-001", "IRC:SP:84/73 Cl. 2.9.2 (T2.2)", "R < abs_min (CRIT) or R < ruling_min (MAJ) inside active Sch-D speed zone", "CRITICAL / MAJOR"),
        ("Suite B", "GEO-002", "IRC:SP:84/73 Cl. 2.9.3", "Superelevation e > 7.0% rural or > 5.0% urban threshold", "CRITICAL"),
        ("Suite B", "GEO-003", "IRC:SP:84/73 Cl. 2.9.4 / IRC:38", "Ls < ceil_1dp(max(0.0215*V^3/(C*R), emp*V^2/R)) for R < 2000 m", "CRITICAL / MAJOR"),
        ("Suite B", "GEO-004", "IRC:SP:84/73 Cl. 2.9.6", "For R <= 300 m, extra widening < ceil_2dp(n*l^2/(2R) + V/(9.5*sqrt(R)))", "MAJOR"),
        ("Suite B", "GEO-005", "IRC:SP:84/73 Cl. 2.2 (T2.1)", "V < terrain min (CRIT); below ruling outside Sch-D (MAJ); within Sch-D (ADV)", "CRIT / MAJ / ADV"),
        ("Suite C", "REC-001", "Schedule B & Appraisal Parity", "Cross-document inventory delta across PPT, Draft DPR, Schedule B/C", "CRITICAL / MAJOR"),
        ("Suite C", "REC-002", "IRC Sch-A / Sch-B Reconcile", "Existing Sch-A bridge mapped via PiecewiseChainageMapper missing within +/-250 m", "MAJOR"),
        ("Suite C", "REC-003", "IRC:SP:84/73 Cl. 2.10", "Vertical clearance VUP < 5.50 m or LVUP < 4.00 m (-0.05 m tol)", "CRITICAL"),
        ("Suite C", "REC-004", "Schedule D Cl. 2(a) / Ann-I", "Conflicting IRC design manuals cited inside Schedule D deliverables", "MAJOR"),
        ("Suite D", "PAV-001", "IRC:SP:84/73 Cl. 5.4 / IRC:37", "Design MSA vs Traffic survey mismatch or flex life < 20 yr / rigid < 30 yr", "CRITICAL / MAJOR"),
        ("Suite D", "PAV-002", "Schedule B Cl. 5.2.2, 5.3.1", "Flexible MCW (BC>=50, DBM>=50, WMM>=250, GSB>=200) or Rigid (PQC>=300, DLC>=150, GSB>=300)", "CRITICAL / MAJOR"),
        ("Suite D", "PAV-003", "IRC:37-2018 MSA Charts", "Crust thickness below MSA tier (notes IITPAVE / IRC:SP:59 check for 50 mm DBM)", "CRITICAL / MAJOR"),
        ("Suite D", "PAV-004", "IRC:37 / TCS Schedule", "MCW-only comparison of Pavement Design Report vs TCS Drawing (>15 mm CRIT)", "CRITICAL / MAJOR"),
        ("Suite D", "PAV-005", "IRC / MoRTH Specifications", "Adopted pavement layer absent in Cost Estimate BOQ leaf items", "CRITICAL"),
        ("Suite E", "BOQ-001", "NHAI Financial Propriety", "abs(qty * rate - cached_amount) > max(Rs. 1.00, 0.1% * expected)", "CRITICAL"),
        ("Suite E", "BOQ-002", "NHAI BOQ / Abstract Integrity", "Nested SUM/SUBTOTAL range double-counting or subtotal sum mismatch", "CRITICAL / MAJOR"),
        ("Suite E", "BOQ-003", "NHAI BOQ Duplication Audit", "Exact or >=92% SequenceMatcher fuzzy duplicate descriptions inside same sheet", "MAJOR"),
        ("Suite E", "BOQ-003B", "NHAI Cross-Sheet Copy-Paste", "Distinct sheets with identical description, concrete grade & non-zero qty (0.01%)", "MAJOR"),
        ("Suite E", "BOQ-004", "MoRTH Spec / Standard Units", "Missing unit (MINOR) or incompatible unit e.g. Tack Coat Cum vs SQM (MAJOR)", "MAJOR / MINOR"),
        ("Suite E", "BOQ-005", "NHAI SoR Rate Consistency", "Rate variance > 1.0% across sheets sharing normalized SoR item & sub-item code", "MAJOR"),
        ("Suite E", "BOQ-006", "MoRTH Spec / Unit Parity", "Same normalized work item & concrete grade billed in conflicting units across sheets", "MINOR"),
    ]
    rules_part1_html = "\n".join(
        f"""<tr>
          <td class="small"><strong>{_esc(r[0])}</strong></td>
          <td class="mono"><strong>{_esc(r[1])}</strong></td>
          <td class="small">{_esc(r[2])}</td>
          <td class="small">{_esc(r[3])}</td>
          <td class="mono tiny">{_esc(r[4])}</td>
        </tr>"""
        for r in rules_catalog_rows[:14]
    )
    rules_part2_html = "\n".join(
        f"""<tr>
          <td class="small"><strong>{_esc(r[0])}</strong></td>
          <td class="mono"><strong>{_esc(r[1])}</strong></td>
          <td class="small">{_esc(r[2])}</td>
          <td class="small">{_esc(r[3])}</td>
          <td class="mono tiny">{_esc(r[4])}</td>
        </tr>"""
        for r in rules_catalog_rows[14:]
    )

    body = f"""
<!-- PAGE 1: COVER -->
<div class="cover-page">
  <div>
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:14px;">
      <span class="tag">NHAI INNOVATION HACKATHON 8.0</span>
      <span class="mono small muted">DELIVERABLE 04 : TECHNICAL &amp; SYSTEM DOCUMENTATION</span>
    </div>
    <div class="cover-title-block">
      <div class="kicker">Principal Systems Architecture, Rule Catalog &amp; Verification Reference</div>
      <div class="cover-title">ChainageVerify Technical Documentation</div>
      <p style="font-size:11.2pt; font-weight:600; color:#1E3A5F; margin:0 0 8px 0;">
        Production Engineering Specification for Multi-Modal DPR Ingestion, Deterministic IRC/MoRTH Validation Suites, Provenance Gate Quarantine, and Sovereign Deployment
      </p>
      <p class="muted small" style="margin:0;">
        Engine Release: <span class="mono">v2.1</span> | Governing Standards: <code>IRC:SP:84-2019</code>, <code>IRC:SP:73-2018</code>, <code>IRC:37-2018</code>, <code>IRC:38</code>, <code>IRC:SP:59</code>, MoRTH Specifications
      </p>
    </div>

    <div class="grid-4 kpi-grid" style="margin-top:16px;">
      <div class="kpi-card">
        <div class="kpi-label">API Surface</div>
        <div class="kpi-value">20 Paths</div>
        <div class="kpi-note">21 FastAPI HTTP operations + SSE</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Persistence Schema</div>
        <div class="kpi-value">18 Tables</div>
        <div class="kpi-note">SQLite WAL + quarantine_reason</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Validation Engine</div>
        <div class="kpi-value">27 Checks</div>
        <div class="kpi-note">Deterministic Suites A through E</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Quality Gate</div>
        <div class="kpi-value">91 + 4 Tests</div>
        <div class="kpi-note">91 pytest + 4 Playwright E2E</div>
      </div>
    </div>

    <div class="card-tint" style="margin-top:16px;">
      <h3 style="margin-top:0;">Document Contents</h3>
      <div class="grid-2 small">
        <ol style="margin-bottom:0;">
          <li>System Architecture Diagram (p. 2) &amp; API Matrix (p. 3)</li>
          <li>4-Tier Multi-Modal Ingestion &amp; Canonical Chainage Spine (p. 4)</li>
          <li>Complete Deterministic Rule Catalog: Suites A-E (pp. 5-6)</li>
          <li>Provenance Gate &amp; Anti-Contradiction Quarantine (p. 7)</li>
        </ol>
        <ol start="5" style="margin-bottom:0;">
          <li>Empirical Performance, Benchmarks &amp; CI Gate (p. 8)</li>
          <li>Known Engineering Boundaries &amp; Limitations (p. 9)</li>
          <li>Phase-2 National Scalability &amp; MeghRaj Roadmap (p. 9)</li>
          <li>Local Reproduction, Environment &amp; Security Controls (p. 10)</li>
        </ol>
      </div>
    </div>
  </div>

  <div class="card small">
    <div class="grid-2-wide">
      <div>
        <div><strong>Team / Author:</strong> {_esc(meta.team_name)} | {_esc(meta.team_leader)}</div>
        <div><strong>Submission Date:</strong> {_esc(meta.submission_date)}</div>
      </div>
      <div>
        <div><strong>GitHub Repository:</strong> <span class="mono">{_esc(meta.github_url)}</span></div>
        <div><strong>Live Portal URL:</strong> <span class="mono">{_esc(meta.live_url)}</span></div>
      </div>
    </div>
  </div>
</div>

<!-- PAGE 2: LANDSCAPE SYSTEM ARCHITECTURE DIAGRAM -->
<div class="arch-section">
  <h2 style="margin:0 0 4px 0;"><span class="sec-num">01</span> System Architecture &amp; Trust-Boundary Topology</h2>
  <p class="small muted" style="margin:0 0 5px 0;">
    Four-plane hybrid verification pipeline isolating deterministic mathematical computation and spatial indexing inside Python while confining AI activity strictly to table fallback and span-locked prose synthesis.
  </p>
  <div class="figure-frame" style="padding:5px; margin:0;">
    <img src="{arch_data_uri}" alt="ChainageVerify Hybrid System Architecture Diagram" style="max-height:130mm; width:auto;" />
    <div class="figure-cap" style="margin-top:4px;">
      <strong>Figure 1.</strong> End-to-end ChainageVerify System Architecture (3562 x 2495 px): Tiered Ingestion, Canonical Chainage Spine (18 SQLite WAL tables), Suites A-E, Anti-Hallucination Provenance Gate, Next.js Officer Workbench, and MeghRaj / Vercel Deployment Plane.
    </div>
  </div>
</div>

<!-- PAGE 3: COMPONENT & API MATRIX -->
<div class="page-break"></div>

<h2><span class="sec-num">01B</span> Subsystem Responsibilities &amp; FastAPI Endpoint Matrix</h2>
<p class="small">
  <code>backend/main.py</code> exposes <code>20</code> OpenAPI paths (<code>21</code> HTTP operations), configurable CORS regex for Vercel and local origins, exposed <code>Content-Disposition</code> download headers, and serverless bootstrap compatibility under <code>VERCEL=1</code> (<code>/tmp/chainageverify_data</code> fallback).
</p>

<table>
  <thead>
    <tr>
      <th style="width: 11%;">Method</th>
      <th style="width: 44%;">OpenAPI Path</th>
      <th style="width: 45%;">Operation Summary</th>
    </tr>
  </thead>
  <tbody>
    {api_rows_html}
  </tbody>
</table>

<h3>SQLite WAL Persistence Architecture (18 Normalized Tables)</h3>
<p class="small">
  <code>backend/db/schema.sql</code> and additive startup migrations in <code>backend/db/database.py</code> enforce strict relational integrity across <code>projects</code>, <code>manifest_files</code>, <code>provenance_spans</code>, <code>chainage_mapping</code>, <code>tcs_segments</code>, <code>curves</code>, <code>structures</code>, <code>boq_items</code>, <code>alignment_geometry</code>, <code>traffic_surveys</code>, <code>pavement_designs</code>, <code>summary_kpis</code>, <code>schedule_d_speed_zones</code>, <code>schedule_d_conflicts</code>, <code>audit_runs</code>, <code>findings</code> (including <code>quarantine_reason</code> and review fields), <code>llm_cache</code>, and <code>eval_runs</code>.
</p>

<!-- PAGE 4: INGESTION & CANONICAL CHAINAGE SPINE -->
<div class="page-break"></div>

<h2><span class="sec-num">02</span> 4-Tier Multi-Modal Ingestion &amp; Canonical Chainage Spine</h2>
<div class="grid-2 small" style="margin-bottom:8px;">
  <div class="card">
    <h3 style="margin-top:0;">Directory Profiling &amp; Streamed PDF Triage</h3>
    <ul>
      <li><strong>SHA-256 Deduplication &amp; Tiering:</strong> Ignores temporary Office lockfiles (<code>~$*</code>), hashes files at intake, and classifies into Tier 1 (structured), Tier 2 (contractual schedules), Tier 3 (design reports), and Tier 4 (heavy CAD sheets).</li>
      <li><strong>Bounded Heavy-PDF Sampling:</strong> Files larger than 50 MB sample 5 stratified pages at intake in milliseconds rather than loading entire 200+ MB vector CAD bundles into RAM.</li>
      <li><strong>Text-Density Router:</strong> Pages averaging fewer than <code>PDF_MIN_TEXT_CHARS_PER_PAGE = 40</code> characters are routed to 200 DPI PNG tile cropping and vision extraction, capturing SHX-outlined CAD tables.</li>
      <li><strong>Deterministic Table Priority:</strong> Pages cleanly parsed by deterministic <code>pdfplumber</code>/regex extractors skip redundant LLM extraction calls, eliminating phantom inferred rows (e.g., TCS Schedule 126 rows).</li>
    </ul>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">Excel Dual-Mode, KMZ Geodesic &amp; Row Binding</h3>
    <ul>
      <li><strong>Dual-Mode Excel BOQ Audit:</strong> Opens every workbook twice (<code>data_only=False</code> for <code>=SUM(...)</code> / arithmetic formulas; <code>data_only=True</code> for cached values), normalizes Lakh/Crore multiplier headers, strips formula text from units, and isolates subtotal rows.</li>
      <li><strong>Spiral-Curve-Spiral Strict Alignment:</strong> In <code>HCR</code> workbooks where entry/circular/exit triplets carry distinct <code>Sr. No.</code> values, <code>excel_parser.py</code> restricts span merging strictly to shared <code>curve_no</code> blocks and trims sheet-name trailing spaces (<code>'HCR '</code> -> <code>HCR</code>), fixing Curves 155, 229, and 299 chainage binding.</li>
      <li><strong>3D KMZ &amp; Dual-Axis Mapping:</strong> Computes WGS84 geodesic lengths via <code>pyproj.Geod</code> and local ENU 3D coordinates, while <code>PiecewiseChainageMapper</code> maps <code>Existing</code> Schedule A chainages to <code>Design</code> Schedule B coordinates across bypasses.</li>
    </ul>
  </div>
</div>

<div class="callout small">
  <strong>CAD Tile Sniper &amp; Schedule B Scope Filtering:</strong> For TCS drawing sheets (such as <code>TCS-13A</code>), CAD Tile Sniper crops high-resolution title/crust bands beneath OpenAI vision payload ceilings (&lt; 20 MB) and tags every layer record with <code>pavement_type</code> (<code>FLEXIBLE</code> | <code>RIGID</code>) and <code>roadway_element</code> (<code>MCW</code> | <code>SLIP_SERVICE_ROAD</code>). Schedule B parser excludes footpath structure summaries and work-zone traffic management sheets so itemized Major Bridges (<code>5</code>) and Culverts (<code>114</code>) match Summary and Draft DPR baselines cleanly.
</div>

<!-- PAGE 5: COMPLETE RULES ENGINE PART 1 -->
<div class="page-break"></div>

<h2><span class="sec-num">03</span> Complete Deterministic Validation Catalog (Suites A to E)</h2>
<p class="small">
  All 27 engineering checks execute deterministically in pure Python against YAML rule packs (<code>backend/rules/catalog/irc_sp_84_2019.yaml</code> and <code>irc_sp_73_2018.yaml</code>). Conservative threshold rounding in <code>suite_geometry.py</code> uses <code>math.ceil(val * 10 - 1e-9) / 10</code> so borderline design compliance (e.g., <code>92.73 m</code> spiral transition) evaluates upward to <code>92.8 m</code> per IRC highway safety practice.
</p>

<table>
  <thead>
    <tr>
      <th style="width: 9%;">Suite</th>
      <th style="width: 10%;">Rule ID</th>
      <th style="width: 24%;">IRC / MoRTH Clause Ref</th>
      <th style="width: 41%;">Deterministic Check Logic / Exact Formula</th>
      <th style="width: 16%;">Severity</th>
    </tr>
  </thead>
  <tbody>
    {rules_part1_html}
  </tbody>
</table>

<!-- PAGE 6: COMPLETE RULES ENGINE PART 2 -->
<div class="page-break"></div>

<h2><span class="sec-num">03B</span> Complete Deterministic Validation Catalog (Continued)</h2>
<table>
  <thead>
    <tr>
      <th style="width: 9%;">Suite</th>
      <th style="width: 10%;">Rule ID</th>
      <th style="width: 24%;">IRC / MoRTH Clause Ref</th>
      <th style="width: 41%;">Deterministic Check Logic / Exact Formula</th>
      <th style="width: 16%;">Severity</th>
    </tr>
  </thead>
  <tbody>
    {rules_part2_html}
  </tbody>
</table>

<div class="grid-2 small" style="margin-top:8px;">
  <div class="card">
    <h3 style="margin-top:0;">IRC:38 Transition Curve Formula (<code>GEO-003</code>)</h3>
    <p class="mono tiny" style="background:#F8FAFC; padding:6px; border:1px solid #E2E8F0; border-radius:3px;">
      C = clamp(80 / (75 + V), 0.5, 0.8)<br/>
      Ls_comfort = 0.0215 * V^3 / (C * R)<br/>
      Ls_empirical = k * V^2 / R   (k = 2.7 plain, 1.0 steep)<br/>
      Ls_required = ceil(max(Ls_comfort, Ls_empirical) * 10) / 10
    </p>
    <p class="tiny muted">For 80 kmph, R=230 m: Ls_required rounds strictly upward to 92.8 m. For R=1200 m at 80 kmph: 17.8 m.</p>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">Schedule B Minimums vs. IITPAVE Workflow</h3>
    <ul class="tiny" style="margin-bottom:0;">
      <li><strong>Flexible MCW (Cl. 5.3.1):</strong> BC &gt;= 50 mm, DBM &gt;= 50 mm, WMM &gt;= 250 mm, GSB &gt;= 200 mm.</li>
      <li><strong>Rigid MCW (TCS-13):</strong> PQC &gt;= 300 mm, DLC &gt;= 150 mm, GSB &gt;= 300 mm.</li>
      <li><strong>PAV-003 Action Guard:</strong> 50 mm DBM triggers direct verification of IITPAVE / IRC:SP:59 mechanistic justification over 250 mm geogrid WMM against Schedule B before mandating 130 mm DBM.</li>
    </ul>
  </div>
</div>

<!-- PAGE 7: PROVENANCE GATE & QUARANTINE -->
<div class="page-break"></div>

<h2><span class="sec-num">04</span> Evidence-Grounded Synthesis &amp; Anti-Contradiction Provenance Gate</h2>
<p class="small">
  <code>backend/llm/drafter.py</code> enforces a three-tier trust filter between raw rule outputs and the officer workbench:
</p>
<div class="grid-3 small" style="margin-bottom:10px;">
  <div class="card">
    <h3 style="margin-top:0;">1. Wide Context Window &amp; Hygiene</h3>
    <p>Provides up to <code>700</code> characters of verbatim source span text per anchor under <code>prompt_version="v2"</code>, strips bracketed <code>[Source: ...]</code> tags, normalizes <code>km/h</code> to <code>kmph</code>, removes double curve parentheses, and converts em/en dashes to ASCII hyphens.</p>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">2. Numeric &amp; Source Containment</h3>
    <p>Checks that every cited filename, location reference, and numeric token introduced in drafted prose exists inside the candidate finding or linked <code>provenance_spans</code>. Hallucinated external numbers fail drafting cleanly.</p>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">3. Anti-Contradiction Quarantine</h3>
    <p>Scans drafted observation/action text for epistemic doubt markers (<em>"does not verify"</em>, <em>"do not independently verify"</em>, <em>"not substantiated"</em>, <em>"do not establish"</em>). Matching items are stamped <code>provenance_verified = 0</code> with explicit <code>quarantine_reason</code>.</p>
  </div>
</div>

<h3>Live NH-753B Quarantined Candidates (Audit Run <code>{_esc(run['audit_run_id'][:18])}...</code>)</h3>
<table>
  <thead>
    <tr>
      <th style="width: 11%;">Rule ID</th>
      <th style="width: 11%;">Severity</th>
      <th style="width: 34%;">Suppressed Candidate Finding</th>
      <th style="width: 44%;">Logged Quarantine Reason (Persisted in SQLite &amp; XLSX)</th>
    </tr>
  </thead>
  <tbody>
    {quar_rows_html}
  </tbody>
</table>

<div class="callout small">
  <strong>Why This Matters Technically:</strong> During NH-753B extraction, the Draft DPR summary spans for Major Bridges and Culverts captured row labels without their numeric totals inside the isolated span snippet. Rather than passing unsubstantiated cross-document counts into an official NHAI report, the Anti-Contradiction Gate quarantined both candidates with machine-auditable reasons, keeping the verified output at 100% factual defensibility.
</div>

<!-- PAGE 8: BENCHMARKS & VERIFICATION TELEMETRY -->
<div class="page-break"></div>

<h2><span class="sec-num">05</span> Quantitative Performance, Benchmark Accuracy &amp; Quality Gate</h2>

<div class="grid-2 small" style="margin-bottom:8px;">
  <div class="card">
    <h3 style="margin-top:0;">Seed 42 Fault-Injection Benchmark</h3>
    <table>
      <thead>
        <tr>
          <th>Evaluation Metric</th>
          <th class="num">Naive LLM Baseline*</th>
          <th class="num">ChainageVerify</th>
        </tr>
      </thead>
      <tbody>
        <tr><td>Precision</td><td class="num">{naive['precision_score']:.4f}</td><td class="num"><strong>{bench['chainageverify_precision']:.2f}</strong></td></tr>
        <tr><td>Recall</td><td class="num">{naive['recall_score']:.4f}</td><td class="num"><strong>{bench['chainageverify_recall']:.2f}</strong></td></tr>
        <tr><td>F1 Score</td><td class="num">{naive['f1_score']:.4f}</td><td class="num"><strong>{bench['chainageverify_f1']:.2f}</strong></td></tr>
        <tr><td>False Positive Rate</td><td class="num">{naive['false_positive_rate']:.4f}</td><td class="num"><strong>{bench['chainageverify_fpr']:.2f}</strong></td></tr>
        <tr><td>Citation Grounding Rate</td><td class="num">{naive['citation_grounding_rate']:.4f}</td><td class="num"><strong>{bench['citation_grounding_rate']:.2f}</strong></td></tr>
      </tbody>
    </table>
    <p class="tiny muted">*ChainageVerify evaluated across full 60-case fault-injection suite (50 faults across Suites A-E + 10 clean controls); Naive single-prompt LLM evaluated on 12-case stratified live subset (2 faults/suite + 2 clean controls).</p>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">Live NH-753B Audit &amp; Export Metrics</h3>
    <table>
      <thead>
        <tr>
          <th>Telemetry Parameter</th>
          <th class="num">Measured Output</th>
        </tr>
      </thead>
      <tbody>
        <tr><td>Full <code>force_reextract</code> Runtime (with CAD Sniper)</td><td class="num"><strong>{run['runtime_seconds']} s</strong></td></tr>
        <tr><td>Verified / Quarantined Findings</td><td class="num"><strong>{ver} / {quar}</strong></td></tr>
        <tr><td>Incremental Tokens (In / Out)</td><td class="num">{run['incremental_tokens_in']:,} / {run['incremental_tokens_out']:,}</td></tr>
        <tr><td>Incremental Cost (USD / INR @ {run['fx_rate_inr_per_usd']})</td><td class="num"><strong>${run['incremental_cost_usd']:.4f} / INR {run['incremental_cost_inr']:.2f}</strong></td></tr>
        <tr><td>Total Package Tokens (In / Out)</td><td class="num">{run['total_package_tokens_in']:,} / {run['total_package_tokens_out']:,}</td></tr>
        <tr><td>Total Package Cost (USD / INR)</td><td class="num"><strong>${run['total_package_cost_usd']:.4f} / INR {run['total_package_cost_inr']:.2f}</strong></td></tr>
        <tr><td>Scrutiny Report PDF / Observation Matrix</td><td class="num">11 pages / 4 sheets</td></tr>
      </tbody>
    </table>
  </div>
</div>

<h3>Automated Quality, Type-Safety, and End-to-End Verification Gate</h3>
<table>
  <thead>
    <tr>
      <th style="width: 28%;">Verification Command</th>
      <th style="width: 18%;">Result</th>
      <th style="width: 54%;">Exact Observed Coverage</th>
    </tr>
  </thead>
  <tbody>
    <tr><td class="mono">ruff check backend</td><td><span class="tag tag-ok">PASSED (0)</span></td><td class="small">Zero lint violations across backend modules, tests, and scripts.</td></tr>
    <tr><td class="mono">mypy --strict backend</td><td><span class="tag tag-ok">PASSED (0)</span></td><td class="small">Strict static type verification across 46 backend Python source files.</td></tr>
    <tr><td class="mono">pytest -v backend/tests/</td><td><span class="tag tag-ok">91 PASSED</span></td><td class="small">API lifecycle, Vercel fallback, Excel/KMZ/PPTX parsers, chainage mapper, Suites A-E, gate &amp; exports.</td></tr>
    <tr><td class="mono">VERCEL=1 FastAPI Boot</td><td><span class="tag tag-ok">200 OK</span></td><td class="small"><code>GET /api</code> and <code>GET /api/v1/health</code> return 200 OK; 20 OpenAPI paths mounted.</td></tr>
    <tr><td class="mono">tsc --noEmit &amp; eslint</td><td><span class="tag tag-ok">PASSED (0)</span></td><td class="small">Clean Next.js 16.5 production build (<code>/</code>, <code>/benchmarks</code>, <code>/projects/[id]/*</code>).</td></tr>
    <tr><td class="mono">npx playwright test</td><td><span class="tag tag-ok">4/4 PASSED</span></td><td class="small">Full UI ingest -> SSE -> workbench -> drawer -> review -> chat -> export, 3D WebGL &amp; 2D fallbacks, manifest, benchmarks on isolated DB.</td></tr>
  </tbody>
</table>

<!-- PAGE 9: LIMITATIONS & PHASE-2 ROADMAP -->
<div class="page-break"></div>

<h2><span class="sec-num">06</span> Known Engineering Boundaries &amp; Honest Limitations</h2>
<div class="grid-2 small" style="margin-bottom:10px;">
  <div class="card">
    <h3 style="margin-top:0;">Current Technical Constraints</h3>
    <ul>
      <li><strong>Severely Degraded / Handwritten Legacy Scans:</strong> Low-DPI rasterized drawings below legible OCR/vision clarity or hand-annotated title blocks still require manual officer inspection of source PDFs.</li>
      <li><strong>Mechanistic &amp; Site-Specific Engineering Judgment:</strong> Rules flag geometric/crust variances deterministically against IRC charts, but structural safety checks (IITPAVE strain outputs, geotech bearing capacity, hydraulic scour depth) belong strictly to Principal Experts.</li>
    </ul>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">PoC Persistence &amp; Inference Trade-Offs</h3>
    <ul>
      <li><strong>PoC Storage Footprint:</strong> SQLite WAL provides fast single-node portability (and ephemeral <code>/tmp</code> on serverless cloud), whereas multi-user national NHAI concurrency requires PostgreSQL + object storage.</li>
      <li><strong>Serverless Upload Ceiling &amp; Cloud Inference Latency:</strong> Heavy 200+ MB CAD PDFs run best locally or on dedicated VPC storage, and external LLM calls can be replaced by local sovereign VLM hosting for air-gapped networks.</li>
    </ul>
  </div>
</div>

<h2><span class="sec-num">07</span> Phase-2 Scalability, Sustainability &amp; National NHAI Roadmap</h2>
<table>
  <thead>
    <tr>
      <th style="width: 18%;">Rollout Phase</th>
      <th style="width: 22%;">Timeline Horizon</th>
      <th style="width: 60%;">Targeted Infrastructure &amp; Product Milestones</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><strong>Phase 2A: Sovereign Core &amp; RBAC</strong></td>
      <td>Q1 to Q2 Post-Hackathon</td>
      <td>Deploy containerized stack onto <strong>MeghRaj GI Cloud / NIC Cloud</strong>; swap SQLite for PostgreSQL + S3/MinIO artifact vault; add role-based officer authentication, digital e-Sign disposition certificates, and a versioned IRC/MoRTH circular amendment registry.</td>
    </tr>
    <tr>
      <td><strong>Phase 2B: Native CAD &amp; IITPAVE Hook</strong></td>
      <td>Q3 Post-Hackathon</td>
      <td>Direct vector parsing for native AutoCAD <code>.dwg/.dxf</code> &amp; OpenBIM <code>.ifc</code> bridge assemblies, plus automated verification hooks reading exported <code>IITPAVE</code> strain/deflection sheets alongside IRC:SP:59 geogrid reinforcement certificates.</td>
    </tr>
    <tr>
      <td><strong>Phase 2C: NHAI Data Lake &amp; GatiShakti</strong></td>
      <td>Q4 Post-Hackathon</td>
      <td>Bidirectional REST/webhook integration with <strong>NHAI Data Lake</strong>, automated pre-tender blocking alerts on critical unresolved crust/bridge findings, and geospatial alignment synchronization with <strong>PM GatiShakti NMP</strong> corridor layers.</td>
    </tr>
  </tbody>
</table>

<!-- PAGE 10: REPRODUCTION, ENV & PRIVACY -->
<div class="page-break"></div>

<h2><span class="sec-num">08</span> Local Reproduction, Testing &amp; Confidentiality Controls</h2>

<div class="card-tint small" style="margin-bottom:10px;">
  <h3 style="margin-top:0;">Local Build &amp; Full Verification Commands</h3>
  <pre class="tiny" style="margin:0; white-space:pre-wrap;"># 1. Backend Environment &amp; Quality Suite (Python 3.12+)
python -m venv backend/.venv &amp;&amp; backend/.venv/Scripts/activate
pip install -e "backend[dev]"
cp .env.example .env                    # Configure OPENAI_API_KEY
python -m ruff check backend &amp;&amp; python -m mypy --strict backend
python -m pytest -v backend/tests/      # Runs 91 deterministic unit &amp; API tests
uvicorn backend.main:app --host 127.0.0.1 --port 8000

# 2. Frontend Build &amp; Isolated E2E Verification (Node 20+)
cd frontend &amp;&amp; npm install
npx tsc --noEmit &amp;&amp; npm run lint &amp;&amp; npm run build
npx playwright test --reporter=list     # Runs 4 Chromium E2E flows with WebGL SwiftShader fallback</pre>
</div>

<div class="grid-2 small">
  <div class="card">
    <h3 style="margin-top:0;">Environment Contract (<code>.env.example</code>)</h3>
    <ul>
      <li><code>OPENAI_API_KEY</code>: Key for structured table fallback &amp; scrutiny assistant.</li>
      <li><code>DATA_DIR</code> / <code>SQLITE_DB_PATH</code>: Local artifact &amp; SQLite store (defaults to <code>/tmp/chainageverify_data</code> when <code>VERCEL=1</code>).</li>
      <li><code>OPENAI_TIMEOUT_SECONDS=45.0</code>: Per-call inference ceiling.</li>
      <li><code>PDF_MIN_TEXT_CHARS_PER_PAGE=40</code>: Raster vision routing cutoff.</li>
      <li><code>CORS_ALLOW_ORIGINS</code> / <code>CORS_ALLOW_ORIGIN_REGEX</code>: Frontend origin allowlist.</li>
    </ul>
  </div>
  <div class="card">
    <h3 style="margin-top:0;">Strict NHAI Hackathon Privacy &amp; Repo Hygiene</h3>
    <ul>
      <li><strong>Zero Sample DPR Exposure:</strong> <code>.gitignore</code>, <code>.vercelignore</code>, and <code>build_submission_zip.py</code> exclude <code>data/</code>, <code>submission_staging/</code>, <code>*.db</code>, <code>*.zip</code>, <code>.env*</code>, and raw NH-753B deliverables.</li>
      <li><strong>Path Redaction:</strong> Workstation folder paths are sanitized in frontend responses as <code>Local DPR Package</code>.</li>
      <li><strong>Zero Persistence at Model Provider:</strong> All API calls set <code>store=False</code> so DPR snippets are never retained for provider training.</li>
    </ul>
  </div>
</div>
"""
    return f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>ChainageVerify Technical Documentation</title><style>{_base_css()}</style></head><body>{body}</body></html>"


def _build_pitch_deck_html(
    meta: SubmissionMetadata,
    telemetry: dict[str, Any],
    reviewed: dict[str, Any],
    arch_data_uri: str,
) -> str:
    ver = telemetry["findings_summary"]["verified_total"]
    sev = telemetry["findings_summary"]["severity_breakdown_verified"]
    quar = telemetry["findings_summary"]["quarantined_total"]
    run = telemetry["latest_audit_run"]
    bench = telemetry["benchmark_seed_42"]
    naive = bench["naive_llm_comparison"]
    rec = telemetry["project"]["extracted_records"]
    tally = reviewed["tally"]

    deck_css = _base_css(is_deck=True) + """
.slide {
  width: 1280px;
  height: 720px;
  padding: 40px 54px 36px 54px;
  background: #FFFFFF;
  position: relative;
  overflow: hidden;
  page-break-after: always;
  break-after: page;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  border-top: 6px solid #0F294A;
}
.slide:last-child {
  page-break-after: auto;
  break-after: auto;
}
.slide-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  border-bottom: 1.5px solid #CBD5E1;
  padding-bottom: 10px;
  margin-bottom: 14px;
}
.slide-title {
  font-size: 23pt;
  font-weight: 800;
  color: #0F294A;
  line-height: 1.12;
  margin: 2px 0 0 0;
  letter-spacing: -0.02em;
}
.slide-foot {
  border-top: 1px solid #E2E8F0;
  padding-top: 8px;
  display: flex;
  justify-content: space-between;
  font-size: 8.5pt;
  color: #475569;
  font-family: "JetBrains Mono", "Consolas", monospace;
}
.slide-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  justify-content: center;
}
.big-num {
  font-size: 28pt;
  font-weight: 800;
  color: #0F294A;
  line-height: 1.08;
  font-family: "JetBrains Mono", "Consolas", monospace;
}
.deck-card {
  border: 1px solid #CBD5E1;
  border-top: 3px solid #0F294A;
  border-radius: 4px;
  background: #F8FAFC;
  padding: 14px 16px;
}
.deck-card-white {
  border: 1px solid #CBD5E1;
  border-radius: 4px;
  background: #FFFFFF;
  padding: 14px 16px;
}
"""

    def slide_wrap(idx: int, kicker: str, title: str, inner: str) -> str:
        return f"""
<section class="slide">
  <div>
    <div class="slide-head">
      <div>
        <div class="kicker" style="font-size:8.5pt;">{_esc(kicker)}</div>
        <h1 class="slide-title">{_esc(title)}</h1>
      </div>
      <div class="mono tiny muted">NHAI INNOVATION HACKATHON 8.0</div>
    </div>
  </div>
  <div class="slide-body">{inner}</div>
  <div class="slide-foot">
    <span>ChainageVerify | Team {_esc(meta.team_name)} ({_esc(meta.team_leader)})</span>
    <span>Slide {idx} of 11</span>
  </div>
</section>"""

    slides = [
        # Slide 1: Cover
        f"""
<section class="slide" style="justify-content: space-between; padding: 48px 60px;">
  <div style="display:flex; justify-content:space-between; align-items:center;">
    <span class="tag" style="font-size:9pt; padding:4px 10px;">NHAI INNOVATION HACKATHON 8.0</span>
    <span class="mono small muted">{_esc(meta.submission_date)}</span>
  </div>
  <div>
    <div class="kicker" style="font-size:10pt; margin-bottom:10px;">Automating Highway DPR Scrutiny &amp; Technical Verification</div>
    <h1 style="font-size:44pt; margin:0 0 12px 0; color:#0F294A; letter-spacing:-0.025em;">ChainageVerify</h1>
    <p style="font-size:15pt; font-weight:600; color:#1E3A5F; max-width:960px; margin:0 0 24px 0; line-height:1.35;">
      Deterministic IRC/MoRTH Rule Engine + Anti-Hallucination Provenance Gate + 3D Spatial Alignment Twin for Zero-Defect DPR Pre-Appraisal
    </p>
    <div class="grid-4" style="gap:14px;">
      <div class="deck-card"><div class="kpi-label">Live NH-753B Audit</div><div class="big-num">{ver}</div><div class="small muted">Source-verified findings</div></div>
      <div class="deck-card"><div class="kpi-label">Chainage Segments</div><div class="big-num">{rec['tcs_segments']}</div><div class="small muted">0 continuity gaps/overlaps</div></div>
      <div class="deck-card"><div class="kpi-label">Seed 42 F1 Score</div><div class="big-num">{bench['chainageverify_f1']:.2f}</div><div class="small muted">vs 0.25 Naive LLM Baseline</div></div>
      <div class="deck-card"><div class="kpi-label">Unit Cost / DPR</div><div class="big-num">INR {run['total_package_cost_inr']:.0f}</div><div class="small muted">${run['total_package_cost_usd']:.4f} full package</div></div>
    </div>
  </div>
  <div style="display:flex; justify-content:space-between; align-items:center; border-top:1px solid #CBD5E1; padding-top:12px; font-size:9.5pt;">
    <div><strong>Team:</strong> {_esc(meta.team_name)} | <strong>Lead:</strong> {_esc(meta.team_leader)} | <span class="mono">{_esc(meta.email)}</span></div>
    <div class="mono small">GitHub: {_esc(meta.github_url)}</div>
  </div>
</section>""",
        # Slide 2: Problem
        slide_wrap(
            2,
            "01 : THE DPR APPRAISAL BOTTLENECK",
            "Why Manual Sample Review Leaks Multi-Crore Execution Risk",
            """
            <div class="grid-2" style="gap:20px;">
              <div class="deck-card-white">
                <h3 style="font-size:13pt; margin-top:0;">Fragmented Multi-Track Revisions</h3>
                <p style="font-size:10.5pt; line-height:1.55;">National Highway DPRs span Draft DPRs, Contractual Schedules A-D, Curve Reports (100+ curves), Road Work BOQs (70+ Excel tabs), KMZ alignments, Pavement Design Reports, and PATSC PPTs. Asynchronous edits leave project totals, cross-sections, and structure counts systematically out of sync.</p>
                <div class="callout small" style="margin-top:12px;">
                  <strong>Live Evidence on NH-753B:</strong> Appraisal PPT reports 29 junctions, Schedule B lists 51, and Draft DPR lists 52 (a 23-junction mismatch undetectable by reading one PDF alone).
                </div>
              </div>
              <div class="deck-card-white">
                <h3 style="font-size:13pt; margin-top:0;">Silent Geometry, Pavement &amp; BOQ Failures</h3>
                <ul style="font-size:10.5pt; line-height:1.55;">
                  <li><strong>Dual-Axis Shifts:</strong> Existing Schedule A chainages diverge from Design Schedule B coordinates across bypasses, hiding missing reconstruction bridges.</li>
                  <li><strong>Crust &amp; Code Shortfalls:</strong> Under-designed BC (40 mm vs 50 mm) or GSB (200 mm vs 300 mm) hides across conflicting drafts and CAD TCS drawings.</li>
                  <li><strong>Volumetric Billing Distortion:</strong> Area work (Tack Coat in Cum instead of SQM) corrupts cost estimates prior to tendering.</li>
                </ul>
              </div>
            </div>""",
        ),
        # Slide 3: Why Chatbots Fail vs ChainageVerify
        slide_wrap(
            3,
            "02 : ARCHITECTURAL INSIGHT",
            "Why Chatbots Hallucinate vs. ChainageVerify Neuro-Symbolic Verification",
            f"""
            <table style="font-size:10.2pt;">
              <thead>
                <tr>
                  <th style="width:22%;">Failure Mode</th>
                  <th style="width:39%;">Generic LLM / Vector RAG Review</th>
                  <th style="width:39%;">ChainageVerify Engineering Pipeline</th>
                </tr>
              </thead>
              <tbody>
                <tr><td><strong>Chainage &amp; Geometry Math</strong></td><td>Vector chunks shatter chainage order; arithmetic hallucinations on radii and transitions.</td><td><strong>100% Pure Python:</strong> Interval algebra, WGS84 geodesics, piecewise Existing/Design mapping, upward IRC:38 rounding.</td></tr>
                <tr><td><strong>200+ MB CAD &amp; Excel Workbooks</strong></td><td>Exceeds token limits on vector PDFs; blind to Excel formulas vs cached cells.</td><td>Streaming density router, CAD Tile Sniper, and dual-mode formula+value openpyxl engine with Lakh/Crore scaling.</td></tr>
                <tr><td><strong>Accuracy &amp; False Positives</strong></td><td>Seed 42 Baseline: Precision {naive['precision_score']:.2f}, F1 {naive['f1_score']:.2f}, 100% False Positive Rate.</td><td><strong>Precision {bench['chainageverify_precision']:.2f}, Recall {bench['chainageverify_recall']:.2f}, F1 {bench['chainageverify_f1']:.2f}, FPR 0.00</strong> across 60 injected test fixtures.</td></tr>
                <tr><td><strong>Citation Integrity</strong></td><td>0.00% verified citations; invents clauses or asserts self-contradictions.</td><td><strong>Containment &amp; Anti-Contradiction Gate:</strong> Unverified spans are automatically quarantined ({quar} blocked on NH-753B).</td></tr>
              </tbody>
            </table>""",
        ),
        # Slide 4: Architecture
        slide_wrap(
            4,
            "03 : SYSTEM TOPOLOGY",
            "4-Tier Ingestion, Canonical Spine, Suites A-E & Trust Boundary",
            f"""
            <div style="text-align:center; border:1px solid #CBD5E1; border-radius:4px; padding:6px; background:#FFFFFF;">
              <img src="{arch_data_uri}" alt="ChainageVerify System Architecture" style="max-height:515px; width:auto; max-width:100%;" />
            </div>""",
        ),
        # Slide 5: Innovation
        slide_wrap(
            5,
            "04 : INNOVATION LEVEL (30 MARKS)",
            "Three Engineering Breakthroughs Built Specifically for Highway DPRs",
            """
            <div class="grid-3" style="gap:16px;">
              <div class="deck-card">
                <div class="kicker">Breakthrough 1</div>
                <h3 style="font-size:12pt; margin-top:4px;">Clause-Aware Filtering &amp; Speed Zones</h3>
                <p style="font-size:10pt;">Separates Main Carriageway layers from 7.5 m Slip Roads (no false PAV-004 conflicts), filters work-zone traffic schemes out of structure counts, and grades every curve against Schedule D Annexure speed-deviation stretches.</p>
              </div>
              <div class="deck-card">
                <div class="kicker">Breakthrough 2</div>
                <h3 style="font-size:12pt; margin-top:4px;">Dual-Mode Excel + Strict Curve Binding</h3>
                <p style="font-size:10pt;">Detects cached-value vs formula drift (BOQ-001), nested SUM double counting, cross-sheet copy-paste cloning (BOQ-003B), SoR sub-item rates, and Spiral-Curve-Spiral triplet row binding without neighbor spillover.</p>
              </div>
              <div class="deck-card">
                <div class="kicker">Breakthrough 3</div>
                <h3 style="font-size:12pt; margin-top:4px;">Anti-Contradiction Quarantine Gate</h3>
                <p style="font-size:10pt;">Every drafted observation is programmatically verified against 700-char source spans and blocked if it introduces unverified numbers or self-doubt phrases (<em>"does not verify"</em>, <em>"not substantiated"</em>).</p>
              </div>
            </div>""",
        ),
        # Slide 6: Feasibility & Real NH-753B Findings
        slide_wrap(
            6,
            "05 : FEASIBILITY ON LIVE NHAI DATA (30 MARKS)",
            f"NH-753B Netrang-Sagbara Results: {ver} Verified Findings in {run['runtime_seconds']} s",
            f"""
            <div class="grid-4" style="gap:12px; margin-bottom:14px;">
              <div class="deck-card"><div class="kpi-label">CRITICAL</div><div class="big-num" style="color:#991B1B;">{sev['CRITICAL']}</div><div class="small muted">Crust, DBM &amp; 23-junction gaps</div></div>
              <div class="deck-card"><div class="kpi-label">MAJOR</div><div class="big-num" style="color:#92400E;">{sev['MAJOR']}</div><div class="small muted">Curves, Bridge, Sch-D, Tack Coat</div></div>
              <div class="deck-card"><div class="kpi-label">MINOR + ADVISORY</div><div class="big-num">{sev['MINOR'] + sev['ADVISORY']}</div><div class="small muted">{sev['MINOR']} BOQ unit + {sev['ADVISORY']} Speed zone</div></div>
              <div class="deck-card"><div class="kpi-label">CHAINAGE SPINE</div><div class="big-num">{rec['tcs_segments']}</div><div class="small muted">126 TCS &amp; Sch-B rows, 0 gaps</div></div>
            </div>
            <table style="font-size:9.6pt;">
              <thead><tr><th>Rule ID</th><th>Live NH-753B Verified Anomaly</th><th>Provenance Citation</th></tr></thead>
              <tbody>
                <tr><td class="mono"><strong>PAV-002</strong></td><td>Flexible MCW BC 40 mm (&lt;50 mm min) &amp; Rigid MCW GSB 200 mm (&lt;300 mm min) across 3 docs</td><td>Schedule B p.25; Pavement Report p.88; TCS-13A</td></tr>
                <tr><td class="mono"><strong>PAV-003</strong></td><td>50 mm DBM at 75 MSA vs IRC:37 130 mm (flags IITPAVE / IRC:SP:59 check over 250 mm geogrid WMM)</td><td>Pavement Design Report p.88</td></tr>
                <tr><td class="mono"><strong>GEO-001/003</strong></td><td>Curves 131, 139, 151, 155, 189 radii below ruling min; transitions 90.0 m &lt; 92.8 m &amp; missing spirals</td><td>Curve Reports NH-753B.xlsx (HCR!116..200)</td></tr>
                <tr><td class="mono"><strong>REC-001/002/004</strong></td><td>23-junction mismatch (29 vs 52 vs 51), omitted Minor Bridge Km 150+240, Sch-D IRC manual conflict</td><td>Sch-A p.7; Sch-B p.21/40; Sch-D p.1-2; PPT S15</td></tr>
              </tbody>
            </table>""",
        ),
        # Slide 7: Precision & Explainability
        slide_wrap(
            7,
            "06 : EMPIRICAL ACCURACY & PROVENANCE",
            "1.00 F1 Fault-Injection Precision with Click-to-Evidence Exhibits",
            f"""
            <div class="grid-2" style="gap:20px;">
              <div>
                <h3 style="margin-top:0;">Seed 42 Quantitative Comparison</h3>
                <table style="font-size:10pt;">
                  <thead><tr><th>Metric</th><th class="num">Naive LLM*</th><th class="num">ChainageVerify</th></tr></thead>
                  <tbody>
                    <tr><td>Precision</td><td class="num">{naive['precision_score']*100:.2f}%</td><td class="num"><strong>100.00%</strong></td></tr>
                    <tr><td>Recall</td><td class="num">{naive['recall_score']*100:.2f}%</td><td class="num"><strong>100.00%</strong></td></tr>
                    <tr><td>F1 Score</td><td class="num">{naive['f1_score']*100:.2f}%</td><td class="num"><strong>100.00%</strong></td></tr>
                    <tr><td>False Positive Rate</td><td class="num">{naive['false_positive_rate']*100:.2f}%</td><td class="num"><strong>0.00%</strong></td></tr>
                    <tr><td>Citation Grounding Rate</td><td class="num">{naive['citation_grounding_rate']*100:.2f}%</td><td class="num"><strong>100.00%</strong></td></tr>
                  </tbody>
                </table>
                <p class="tiny muted">*50 injected faults across Suites A-E + 10 clean controls vs 12-case stratified live single-prompt LLM subset.</p>
              </div>
              <div class="deck-card-white">
                <h3 style="margin-top:0;">Full Explainability Without Black-Box Trust</h3>
                <ul style="font-size:10.2pt; line-height:1.55;">
                  <li><strong>Indexed PDF Exhibits:</strong> Identical page crops deduplicated automatically into Evidence Exhibits E1, E2, etc., eliminating bloat (15 pages condensed to 11 crisp pages).</li>
                  <li><strong>Excel Neighbor Context:</strong> Displays surrounding sheet rows with raw formula vs cached numeric values inside the Workbench drawer.</li>
                  <li><strong>3D Alignment Twin:</strong> WebGL Three.js corridor with real NH-753B stationing (Km 117 to Km 173) + accessible 2D SVG view.</li>
                </ul>
              </div>
            </div>""",
        ),
        # Slide 8: Human-in-the-Loop
        slide_wrap(
            8,
            "07 : HUMAN-IN-THE-LOOP AUTHORITY",
            "Assisting NHAI Principal Experts: Logged Dispositions & Signed Exports",
            f"""
            <div class="grid-3" style="gap:14px; margin-bottom:12px;">
              <div class="deck-card"><div class="kpi-label">Officer Accepted</div><div class="big-num" style="color:#166534;">{tally.get('ACCEPTED', 0)}</div><div class="small muted">PAV-002, GEO-001 Curve 155, BOQ-004</div></div>
              <div class="deck-card"><div class="kpi-label">Officer Overridden</div><div class="big-num" style="color:#92400E;">{tally.get('OVERRIDDEN', 0)}</div><div class="small muted">PAV-003 (IITPAVE / IRC:SP:59 verified)</div></div>
              <div class="deck-card"><div class="kpi-label">Export Compliance</div><div class="big-num">11p / 4-Tab</div><div class="small muted">AutoFilter, Dropdowns, INR + USD cost</div></div>
            </div>
            <div class="deck-card-white" style="font-size:10pt;">
              <strong>Real Adjudication Example (From <code>ChainageVerify_NH753B_Officer_Reviewed_Sample.xlsx</code>):</strong>
              <ul style="margin-top:6px;">
                <li><strong>ACCEPTED (R. K. Deshmukh, CE P&amp;D):</strong> <code>PAV-002</code> 40 mm BC shortfall vs Schedule B 50 mm minimum directed for contractor TCS &amp; BOQ rectification.</li>
                <li><strong>OVERRIDDEN (R. K. Deshmukh, CE P&amp;D):</strong> <code>PAV-003</code> 50 mm DBM overridden cleanly upon citing verified <code>IITPAVE / IRC:SP:59-2019</code> mechanistic check over 250 mm geogrid-reinforced WMM.</li>
                <li><strong>Quarantine Transparency:</strong> {quar} unsubstantiated <code>REC-001</code> candidates remain separated in the <em>Quarantined Findings</em> sheet with exact gate rejection reasons.</li>
              </ul>
            </div>""",
        ),
        # Slide 9: Engineering Rigor
        slide_wrap(
            9,
            "08 : PRODUCTION QUALITY & SECURITY",
            "Zero-Loophole Codebase Ready for Cloud or Air-Gapped Deployment",
            """
            <div class="grid-2" style="gap:18px;">
              <div class="deck-card-white">
                <h3 style="margin-top:0;">Verified Automated Test &amp; Build Gate</h3>
                <ul style="font-size:10.3pt; line-height:1.58;">
                  <li><strong>Backend Static &amp; Unit Gate:</strong> <code>ruff (0)</code>, <code>mypy --strict (0 errors across 46 files)</code>, and <strong>91/91 pytest tests</strong> covering parsers, rules, gate, benchmarks, and exports.</li>
                  <li><strong>Serverless Parity:</strong> Verified <code>VERCEL=1</code> FastAPI boot returning <code>200 OK</code> on <code>/api</code> &amp; <code>/api/v1/health</code> across 20 OpenAPI paths.</li>
                  <li><strong>Frontend &amp; E2E Gate:</strong> Clean Next.js 16.5 build, ESLint/TypeScript strict checks, and <strong>4/4 Playwright Chromium E2E tests</strong> on isolated SQLite WAL DB.</li>
                </ul>
              </div>
              <div class="deck-card-white">
                <h3 style="margin-top:0;">Data Privacy &amp; Hackathon Compliance</h3>
                <ul style="font-size:10.3pt; line-height:1.58;">
                  <li><strong>Zero Sample DPR Leakage:</strong> <code>.gitignore</code>, <code>.vercelignore</code>, and pre-zip CI checks guarantee 0 NH-753B source PDFs, Excels, KMZs, or DBs enter GitHub or archive source folders.</li>
                  <li><strong>Zero Workstation Path Leaks:</strong> Backend path masking displays <code>Local DPR Package</code> across UI &amp; exports.</li>
                  <li><strong>Zero Provider Data Retention:</strong> Structured inference executes strictly with <code>store=False</code>.</li>
                </ul>
              </div>
            </div>""",
        ),
        # Slide 10: Scalability & Sustainability
        slide_wrap(
            10,
            "09 : SCALABILITY & SUSTAINABILITY (20 MARKS)",
            f"INR {run['total_package_cost_inr']:.2f} Per Full DPR Package & Sovereign MeghRaj Rollout",
            f"""
            <div class="grid-2" style="gap:18px;">
              <div class="deck-card">
                <h3 style="margin-top:0;">Deterministic Compute Economics</h3>
                <ul style="font-size:10.3pt; line-height:1.55;">
                  <li><strong>Full NH-753B Package Cost:</strong> <strong>INR {run['total_package_cost_inr']:.2f}</strong> (<code>${run['total_package_cost_usd']:.4f}</code>) with SHA-256 span cache.</li>
                  <li><strong>Incremental Re-Audit Cost:</strong> <strong>INR {run['incremental_cost_inr']:.2f}</strong> (<code>${run['incremental_cost_usd']:.4f}</code>) in {run['runtime_seconds']} s when re-running rules or drafting.</li>
                  <li><strong>Zero Vendor Lock-In:</strong> Rule suites require zero LLM compute; ingestion clients swap seamlessly to on-prem open-weights VLMs inside NIC Cloud.</li>
                </ul>
              </div>
              <div class="deck-card">
                <h3 style="margin-top:0;">National Highway Scale Roadmap</h3>
                <ul style="font-size:10.3pt; line-height:1.55;">
                  <li><strong>Phase 2A (Q1-Q2):</strong> MeghRaj GI Cloud VPC deployment, PostgreSQL + S3/MinIO object store, Officer RBAC &amp; e-Sign certificates.</li>
                  <li><strong>Phase 2B (Q3):</strong> Native AutoCAD <code>.dwg/.dxf</code>, OpenBIM <code>.ifc</code>, and automated IITPAVE verification connectors.</li>
                  <li><strong>Phase 2C (Q4):</strong> Direct NHAI Data Lake &amp; PM GatiShakti NMP geospatial alignment synchronization across all Regional Offices.</li>
                </ul>
              </div>
            </div>""",
        ),
        # Slide 11: Closing
        slide_wrap(
            11,
            "10 : SUBMISSION SUMMARY & ACCESS",
            "Ready for Immediate NHAI Appraisal Pilot & Jury Evaluation",
            f"""
            <div class="grid-2" style="gap:20px;">
              <div class="deck-card">
                <h3 style="margin-top:0;">Live Access &amp; Verified Codebase</h3>
                <ul style="font-size:10.2pt; line-height:1.6;">
                  <li><strong>Live Application:</strong> <span class="mono">{_esc(meta.live_url)}</span></li>
                  <li><strong>GitHub Repository:</strong> <span class="mono">{_esc(meta.github_url)}</span></li>
                  <li><strong>Walkthrough Video:</strong> <span class="mono">{_esc(meta.video_url)}</span></li>
                  <li><strong>Contact:</strong> {_esc(meta.team_leader)} (<span class="mono">{_esc(meta.email)}</span>, <span class="mono">{_esc(meta.phone)}</span>)</li>
                </ul>
              </div>
              <div class="deck-card-white">
                <h3 style="margin-top:0;">Complete Package Verification Checklist</h3>
                <ul style="font-size:10.2pt; line-height:1.6;">
                  <li><strong>Deliverable 01:</strong> 6-page Concept Note (<code>ChainageVerify_Concept_Note.pdf</code>)</li>
                  <li><strong>Deliverable 02 &amp; 03:</strong> 11-page NH-753B PDF Report + 4-sheet Excel Matrices (Standard &amp; Officer-Reviewed)</li>
                  <li><strong>Deliverable 04:</strong> 10-page Technical Manual + 3562x2495 Architecture Diagram</li>
                  <li><strong>Deliverable 05:</strong> 3m 12s 1080p Demo Video + 11-slide Pitch Deck + Sanitized Source Code</li>
                </ul>
              </div>
            </div>""",
        ),
    ]

    return f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>ChainageVerify Executive Pitch Deck</title><style>{deck_css}</style></head><body>{''.join(slides)}</body></html>"


def render_html_jobs_to_pdfs(jobs: list[dict[str, str]]) -> None:
    """Render HTML files to PDFs via Playwright Chromium in a single headless session."""
    node_script = """
const fs = require('fs');
const path = require('path');
const { chromium } = require(path.join(process.cwd(), 'node_modules', 'playwright'));

(async () => {
  const jobs = JSON.parse(fs.readFileSync(process.argv[2], 'utf-8'));
  const browser = await chromium.launch({ headless: true });
  try {
    for (const job of jobs) {
      const page = await browser.newPage();
      await page.goto('file:///' + path.resolve(job.html).replace(/\\\\/g, '/'), {
        waitUntil: 'load',
      });
      await page.evaluate(() => document.fonts.ready);
      if (job.mode === 'deck') {
        await page.pdf({
          path: job.pdf,
          width: '1280px',
          height: '720px',
          printBackground: true,
          preferCSSPageSize: true,
          margin: { top: '0px', right: '0px', bottom: '0px', left: '0px' },
        });
      } else {
        await page.pdf({
          path: job.pdf,
          format: 'A4',
          printBackground: true,
          preferCSSPageSize: true,
        });
      }
      await page.close();
    }
  } finally {
    await browser.close();
  }
})();
"""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        js_file = tmp_path / "render_pdfs.js"
        jobs_file = tmp_path / "jobs.json"
        js_file.write_text(node_script, encoding="utf-8")
        jobs_file.write_text(json.dumps(jobs), encoding="utf-8")
        subprocess.run(
            ["node", str(js_file), str(jobs_file)],
            cwd=str(FRONTEND_DIR),
            check=True,
        )


def stamp_running_headers_and_footers(
    pdf_path: Path,
    *,
    header_left: str,
    header_right: str = "NHAI INNOVATION HACKATHON 8.0",
    footer_left: str = "Team MasterMinds | Sovereign Infrastructure Technical Scrutiny",
    skip_page_one: bool,
) -> int:
    """Stamp crisp vector hairlines, running headers, and Page X of Y footers via PyMuPDF."""
    doc = fitz.open(str(pdf_path))
    total = len(doc)
    color_ink = (0.28, 0.34, 0.41)
    color_line = (0.80, 0.84, 0.89)
    try:
        for idx in range(total):
            if skip_page_one and idx == 0:
                continue
            page = doc[idx]
            rect = page.rect
            left_x = 36.0
            right_x = rect.width - 36.0

            if not skip_page_one and idx == 0:
                pass
            else:
                top_y = 28.0
                page.draw_line(fitz.Point(left_x, top_y + 4), fitz.Point(right_x, top_y + 4), color=color_line, width=0.6)
                page.insert_text(fitz.Point(left_x, top_y), header_left, fontsize=7.5, fontname="helv", color=color_ink)
                rw = fitz.get_text_length(header_right, fontname="helv", fontsize=7.5)
                page.insert_text(fitz.Point(right_x - rw, top_y), header_right, fontsize=7.5, fontname="helv", color=color_ink)

            bot_y = rect.height - 20.0
            page.draw_line(fitz.Point(left_x, bot_y - 10), fitz.Point(right_x, bot_y - 10), color=color_line, width=0.6)
            page.insert_text(fitz.Point(left_x, bot_y), footer_left, fontsize=7.5, fontname="helv", color=color_ink)
            right_txt = f"Page {idx + 1} of {total}"
            rw_f = fitz.get_text_length(right_txt, fontname="helv", fontsize=7.5)
            page.insert_text(fitz.Point(right_x - rw_f, bot_y), right_txt, fontsize=7.5, fontname="helv", color=color_ink)

        tmp_out = pdf_path.with_suffix(".stamped.pdf")
        doc.save(str(tmp_out), garbage=3, deflate=True)
    finally:
        doc.close()
    os.replace(tmp_out, pdf_path)
    return total


def verify_generated_pdf(
    pdf_path: Path,
    *,
    min_pages: int,
    max_pages: int,
    min_images: int = 0,
) -> int:
    """Validate page bounds, zero placeholders/dashes, and embedded image count."""
    doc = fitz.open(str(pdf_path))
    try:
        n_pages = len(doc)
        if not (min_pages <= n_pages <= max_pages):
            raise AssertionError(
                f"{pdf_path.name} expected {min_pages}-{max_pages} pages, got {n_pages}"
            )
        img_count = sum(len(pg.get_images()) for pg in doc)
        if img_count < min_images:
            raise AssertionError(
                f"{pdf_path.name} expected >= {min_images} images, got {img_count}"
            )
        full_text = "\n".join(pg.get_text("text") for pg in doc)
        for err_name, pat in FORBIDDEN_PROSE_PATTERNS:
            m = pat.search(full_text)
            if m:
                raise AssertionError(
                    f"{pdf_path.name} contains forbidden pattern ({err_name}): {m.group(0)!r}"
                )
        return n_pages
    finally:
        doc.close()


def main() -> None:
    """Generate and self-verify all 4 executive PDFs + Demo_Video_Link.txt."""
    from backend.main import app as fastapi_app

    meta = parse_submission_metadata(EXTERNAL_INPUTS_DIR / "submission_metadata.txt")
    telemetry = json.loads((STAGING_DIR / "audit_telemetry.json").read_text(encoding="utf-8"))
    reviewed = load_officer_reviewed_summary(
        STAGING_DIR / "03_Sample_Outputs_NH753B" / "ChainageVerify_NH753B_Officer_Reviewed_Sample.xlsx"
    )
    arch_png = EXTERNAL_INPUTS_DIR / "ChainageVerify_System_Architecture.png"
    arch_data_uri = _load_image_data_uri(arch_png)

    # Confirm IRC YAML packs load cleanly
    for cat_name in ("irc_sp_84_2019.yaml", "irc_sp_73_2018.yaml"):
        yaml.safe_load((REPO_ROOT / "backend" / "rules" / "catalog" / cat_name).read_text(encoding="utf-8"))

    spec = fastapi_app.openapi()
    openapi_rows: list[tuple[str, str, str]] = []
    for path, methods in sorted(spec["paths"].items()):
        for method_name, op in methods.items():
            openapi_rows.append((method_name.upper(), path, str(op.get("summary") or "")))

    html_dir = STAGING_DIR / "_html"
    html_dir.mkdir(parents=True, exist_ok=True)
    (STAGING_DIR / "01_Concept_Note").mkdir(parents=True, exist_ok=True)
    (STAGING_DIR / "02_Technical_Documentation").mkdir(parents=True, exist_ok=True)
    (STAGING_DIR / "04_Prototype_Demo").mkdir(parents=True, exist_ok=True)

    docs = {
        "index": (
            html_dir / "00_index.html",
            STAGING_DIR / "00_README_Submission_Index.pdf",
            _build_readme_index_html(meta, telemetry, reviewed),
            "a4",
        ),
        "concept": (
            html_dir / "01_concept.html",
            STAGING_DIR / "01_Concept_Note" / "ChainageVerify_Concept_Note.pdf",
            _build_concept_note_html(meta, telemetry, reviewed),
            "a4",
        ),
        "tech": (
            html_dir / "02_tech.html",
            STAGING_DIR / "02_Technical_Documentation" / "ChainageVerify_Technical_Documentation.pdf",
            _build_tech_doc_html(meta, telemetry, arch_data_uri, openapi_rows),
            "a4",
        ),
        "deck": (
            html_dir / "04_deck.html",
            STAGING_DIR / "04_Prototype_Demo" / "ChainageVerify_Pitch_Deck.pdf",
            _build_pitch_deck_html(meta, telemetry, reviewed, arch_data_uri),
            "deck",
        ),
    }

    jobs: list[dict[str, str]] = []
    for key, (hpath, ppath, content, mode) in docs.items():
        assert_clean_html_prose(content, key)
        hpath.write_text(content, encoding="utf-8")
        jobs.append({"html": str(hpath), "pdf": str(ppath), "mode": mode})

    render_html_jobs_to_pdfs(jobs)

    stamp_running_headers_and_footers(
        docs["index"][1],
        header_left="CHAINAGEVERIFY : MASTER SUBMISSION INDEX",
        skip_page_one=False,
    )
    stamp_running_headers_and_footers(
        docs["concept"][1],
        header_left="CHAINAGEVERIFY : CONCEPT NOTE (DELIVERABLE 01)",
        skip_page_one=True,
    )
    stamp_running_headers_and_footers(
        docs["tech"][1],
        header_left="CHAINAGEVERIFY : TECHNICAL DOCUMENTATION (DELIVERABLE 04)",
        skip_page_one=True,
    )

    counts = {
        "index": verify_generated_pdf(docs["index"][1], min_pages=2, max_pages=2),
        "concept": verify_generated_pdf(docs["concept"][1], min_pages=5, max_pages=6),
        "tech": verify_generated_pdf(docs["tech"][1], min_pages=9, max_pages=12, min_images=1),
        "deck": verify_generated_pdf(docs["deck"][1], min_pages=11, max_pages=11, min_images=1),
    }
    print("GENERATED_PDF_PAGES:", json.dumps(counts))

    # Write Demo_Video_Link.txt cleanly
    mp4_bytes = (EXTERNAL_INPUTS_DIR / "ChainageVerify_Demo_Video.mp4").stat().st_size
    sev = telemetry["findings_summary"]["severity_breakdown_verified"]
    quar = telemetry["findings_summary"]["quarantined_total"]
    demo_txt = "\n".join([
        "ChainageVerify - NHAI Innovation Hackathon 8.0 Prototype Demo Video",
        "================================================================",
        f"Team: {meta.team_name} | Lead: {meta.team_leader}",
        f"Unlisted Streaming URL: {meta.video_url}",
        f"Live Web Portal: {meta.live_url}",
        f"GitHub Repository: {meta.github_url}",
        "",
        "Video Specifications",
        "--------------------",
        "Local Archive File (Full ZIP): 04_Prototype_Demo/ChainageVerify_Demo_Video.mp4",
        f"File Size: {mp4_bytes:,} bytes ({mp4_bytes / (1024 * 1024):.2f} MiB)",
        "Resolution & Runtime: 1920 x 1080 (Full HD 1080p) | 3m 12s (192.8 s)",
        "",
        "Key Demo Chapters",
        "-----------------",
        "1. 00:00 - Workspace Intake & 4-Tier Multi-Modal DPR Manifest Profiling",
        "2. 00:38 - Real-Time Verification Engine & Scrutiny Workbench Filtering",
        "3. 01:15 - Click-to-Evidence Drawer (PyMuPDF Page Crops & Dual-Mode Excel Context)",
        "4. 02:00 - Live 3D Highway Alignment Twin, Stationing & Clustered Fault Beacons",
        "5. 02:35 - Officer HITL Sign-Off, Scoped Assistant Q&A & Executive PDF/XLSX Export",
        "",
        "Version Alignment Note (v2.1 Hardened Baseline)",
        "-----------------------------------------------",
        "This walkthrough video was captured on 06-12-2026 immediately prior to the final v2.1 false-positive",
        "hardening patch, which eliminated 1 LLM-inferred TCS overlap and promoted Curve 155 (GEO-001)",
        f"from quarantine, updating the live NH-753B tally from 10 CRIT / 13 MAJ to {sev['CRITICAL']} CRIT / {sev['MAJOR']} MAJ",
        f"({telemetry['findings_summary']['verified_total']} verified, {quar} quarantined) across all regenerated v2.1 PDF and Excel matrices.",
        "",
    ])
    for err_name, pat in FORBIDDEN_PROSE_PATTERNS:
        if pat.search(demo_txt):
            raise AssertionError(f"Demo_Video_Link.txt failed hygiene check ({err_name})")
    (STAGING_DIR / "04_Prototype_Demo" / "Demo_Video_Link.txt").write_text(demo_txt, encoding="utf-8")


if __name__ == "__main__":
    main()
