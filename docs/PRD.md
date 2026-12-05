# ChainageVerify: Product Requirements Document (PRD)

## 1. Product Definition & User Persona

### 1.1 Core Problem
Detailed Project Reports (DPRs) for National Highway infrastructure projects span thousands of pages across heterogeneous deliverables: contractual Technical Schedules (A, B, C, D), Typical Cross Section (TCS) schedules and CAD drawings, Curve Reports, Bills of Quantities (BOQs) and Cost Estimates, Pavement Design Reports, Traffic Survey Reports, KMZ alignment files, Plan & Profile CAD exports (often exceeding 250 MB per PDF), and executive appraisal decks.

Because highway consultants iterate alignments, drawings, and cost estimates asynchronously across revisions (for example Alignment R11, Cost Estimate R4, Draft DPR R1, Appraisal Deck R02), parameter drift occurs systematically across files. Manual review is sample-based, causing chainage gaps, geometric code breaches, un-reconciled structure counts, and BOQ arithmetic or duplication errors to escape appraisal and surface during construction as Change of Scope claims.

### 1.2 Primary User Persona
- **Primary User:** Highway Appraisal Engineer, Technical Scrutiny Officer, or Proof-Check Consultant reviewing multi-document highway DPR packages prior to tender approval.
- **Core Job-to-Be-Done:** Ingest an entire multi-format highway DPR folder, reconcile every chainage interval, geometric curve, cross-section dimension, structure inventory, pavement crust layer, and BOQ line item against applicable IRC and MoRTH standards, inspect source-backed visual and tabular evidence for every anomaly, record officer disposition decisions, and export a formal Technical Scrutiny Observation Matrix.

### 1.3 Product Operating Principle
ChainageVerify is an independent engineering verification platform built on strict rule-engine separation:
1. **Deterministic Ingestion & Verification:** Pure Python parsers and auditable IRC/MoRTH rule modules execute 100% of mathematical, interval-algebra, geometric, and BOQ checks. Language models never perform arithmetic.
2. **Typed Extraction & Grounded Synthesis:** OpenAI Responses API (`/v1/responses`) with Pydantic Structured Outputs is used strictly for schema normalization of semi-structured PDF tables, visual dimension extraction from cropped drawing plates, and formatting deterministic findings into structured scrutiny observations.
3. **Mandatory Provenance Gate:** Every finding displayed to the engineer must link to an existing source document, page/sheet/cell coordinate, extracted raw value, and applicable technical clause. Any unverified citation is suppressed programmatically.
4. **Officer-in-the-Loop Authority:** Every system-generated finding is explicitly marked for human review and requires engineer disposition (`PENDING`, `ACCEPTED`, `OVERRIDDEN`, `NOT_APPLICABLE`) with audit remarks.

---

## 2. Functional Scope (P0 Must-Ship vs. Cut List)

### 2.1 P0 Must-Ship User Flows

1. **Flow 1: DPR Package Ingestion & Profiling**
   - **Input:** User enters a local DPR directory path (recommended for large 100+ MB CAD packages) or uploads a multi-file DPR bundle (`.pdf`, `.xlsx`, `.kmz`, `.pptx`) via the Ingestion workspace.
   - **System Action:** Creates a `project` record in SQLite, computes SHA-256 hashes per file, classifies each artifact into Tier 1 (structured `XLSX`/`KMZ`/`PPTX`), Tier 2 (contractual schedule PDFs), Tier 3 (technical design report PDFs), or Tier 4 (heavy CAD drawing PDFs), measures per-page PDF text density to flag scanned or SHX-outlined pages, and persists a `file_manifest` without loading full heavy PDFs into RAM.
   - **Expected Output:** Manifest table displaying every discovered file, size, detected artifact type, page/sheet count, revision token parsed from filename/header, and extraction readiness status.

2. **Flow 2: Canonical Chainage Spine Construction**
   - **Input:** User triggers `Run Full Verification` on an ingested project.
   - **System Action:**
     - Parses `Curve Reports (.xlsx)` via `openpyxl` into normalized curve records (chainage, radius, deflection angle, transition length, superelevation, widening).
     - Parses `Cost Estimate (.xlsx)` via `openpyxl` in dual mode (`data_only=False` for formulas and `data_only=True` for cached values), parsing Indian number formatting (`1,25,000.00`), tagging `SUM`/`SUBTOTAL` rows separately from leaf line items to prevent double counting.
     - Parses `Alignment (.kmz)` via `zipfile`, `xml.etree.ElementTree`, and `pyproj.Geod` (WGS84 ellipsoid) to compute exact geodesic project length and 3D polyline coordinates (`lat, lon, ele, cum_dist_m`).
     - Parses `Appraisal Deck (.pptx)` via `python-pptx` for summary project KPIs (length, cost, structures).
     - Extracts `Schedule A/B/C/D`, `TCS Schedule`, `Draft DPR`, `Pavement Design Report`, and `Traffic Survey Report` tables via `pdfplumber` / `PyMuPDF` into structured schema parsing (Responses API, `store=False`) with SQLite content-addressed caching and `Optional[float]` nullable schemas plus verbatim `raw_text` shadow fields. Pages below character-density threshold automatically fall back to 200 DPI PNG crop extraction via vision schema extraction.
     - Extracts TCS dimension plates (`TCS` PDF) as cropped PNG tiles (`< 20 MB`) via vision plate extraction.
     - Normalizes all chainage strings (`Km 12+450`, `12.450`, `Ch. 12450`) into metric floats (`chainage_m`) strictly tagged with `chainage_system` (`existing`, `design`, `unspecified`).
   - **Expected Output:** Live Server-Sent Events (SSE) progress stream per pipeline stage and populated canonical SQLite tables.

3. **Flow 3: Deterministic Five-Suite Engineering Verification**
   - **Input:** Populated canonical SQLite tables and selected governing IRC manual (`IRC:SP:73-2018` for 2-lane with paved shoulders or `IRC:SP:84-2019` for 4-lane, auto-detected from `Schedule D` with manual override).
   - **System Action:** Executes five deterministic Python verification modules:
     - **Suite A (Chainage Interval Algebra):** Detects coverage gaps, overlapping TCS intervals, and total length divergence across `TCS Schedule`, `Schedule B`, `Alignment KMZ`, `Draft DPR`, and `Appraisal PPT`.
     - **Suite B (IRC Geometric Validation):** Checks every row in `Curve Reports` against ruling/minimum horizontal curve radius, maximum superelevation (`7%` / `5%`), transition lengths, extra widening, and vertical gradients for the project terrain class.
     - **Suite C (Cross-Schedule & Structure Reconciliation):** Reconciles structure counts and chainage matches (culverts, minor/major bridges, VUPs/LVUPs, junctions, bus bays, drains) across `Schedule A`, `Schedule B`, `Schedule C`, `Draft DPR`, and `Appraisal PPT` using piecewise `existing <-> design` chainage offsets where available, or stretch aggregate reconciliation when no offset table exists.
     - **Suite D (Traffic-to-Pavement-to-BOQ Chain):** Verifies projected MSA from `Traffic Survey Report`, design life and minimum crust thicknesses (GSB, WMM, DBM, BC or DLC, PQC) from `Pavement Design Report`, cross-section layer thicknesses from `TCS`, and corresponding BOQ item presence in `Cost Estimate`.
     - **Suite E (BOQ Arithmetic & Duplication Audit):** Recomputes `qty * rate` against cached cell values, validates `SUM`/`SUBTOTAL` totals against component rows, flags exact/near-duplicate BOQ descriptions across sheets, and flags unit mismatches.
   - **Expected Output:** Deterministic `AuditFinding` records with assigned severity (`CRITICAL`, `MAJOR`, `MINOR`, `ADVISORY`) and structured code clause citations.

4. **Flow 4: Evidence-Locked Observation Drafting & Provenance Gate**
   - **Input:** Deterministic `AuditFinding` records from Flow 3.
   - **System Action:** Formats raw deterministic findings via Responses API (`store=False`) into formal scrutiny prose (`observation_summary`, `suggested_compliance_action`) without altering numeric values or adding external claims. A deterministic **Provenance Gate** then verifies that every referenced `file_name`, `page/sheet/cell`, and `extracted_value` exists verbatim in `provenance_spans`. Any finding failing provenance verification is quarantined with `provenance_verified = 0`.
   - **Expected Output:** Verified scrutiny observations persisted in `findings` with `review_status = 'PENDING'`.

5. **Flow 5: Interactive Appraisal Workbench, 3D Corridor Inspection & Scrutiny Export**
   - **Input:** Appraisal engineer inspects findings on the Workbench, filters by severity/suite/review status, clicks a finding row, reviews the source evidence crop (rendered on-demand PNG from PDF page, Excel cell grid snippet, or KMZ 3D corridor marker), records disposition (`ACCEPTED`, `OVERRIDDEN`, `NOT_APPLICABLE`) plus officer note, and clicks `Export Scrutiny Matrix`.
   - **System Action:** Persists disposition audit trail in SQLite; generates downloadable formatted `.xlsx` (multi-sheet Scrutiny Matrix with summary dashboard and officer sign-off columns) and `.pdf` appraisal report with embedded evidence thumbnails.
   - **Expected Output:** Instant file download of `.xlsx` and `.pdf` reports reflecting live officer sign-off state.

6. **Flow 6: Reproducible Fault-Injection Verification Suite (CLI + API View)**
   - **Input:** Engineer runs `python -m backend.eval.run_benchmark --project-id <id>` or opens `/benchmarks`.
   - **System Action:** Generates isolated mutated test fixtures injecting 50 deterministic defects across all 5 suites plus 10 clean negative-control fixtures, runs the verification engine against them, and computes exact Precision, Recall, F1, False Positive Rate, and Citation Grounding Rate (CGR).
   - **Expected Output:** Persisted `eval_runs` record and downloadable JSON/CSV benchmark report rendered on `/benchmarks` strictly from executed run records (zero hardcoded scores).

### 2.2 Explicit Cut List (Out of Scope for P0)
- **CUT:** Full-document vision rasterization of 250+ MB `Plan & Profile` or `Road Furniture` CAD PDFs. Use PyMuPDF streaming vector-text search plus on-demand single-page cropping only for sheets explicitly referenced by flagged chainages.
- **CUT:** Multi-agent autonomous loops (LangGraph, CrewAI, AutoGen) or external vector databases (Qdrant, Pinecone). Use a deterministic Python `asyncio` pipeline plus local SQLite.
- **CUT:** User authentication, RBAC, multi-tenant billing, or cloud S3 deployment. Run as a single-station local production server (`localhost:8000` API + `localhost:3000` web client) with local filesystem storage so confidential DPR files stay on the workstation except redacted `store=False` Responses API calls.
- **CUT:** Automated web scraping of IRC/MoRTH standards. Use versioned local YAML rule packs (`backend/rules/catalog/*.yaml`).
- **CUT:** Free-form chat sidebar. Every interaction is structured around verifiable findings, chainage lookup, and officer disposition.

---

## 3. System Architecture & Data Contracts

### 3.1 Exact Directory Tree

```text
chainageverify/
├── .agents/
│   └── rules/
│       └── frontend-design.md
├── docs/
│   └── PRD.md
├── backend/
│   ├── pyproject.toml
│   ├── main.py                        # FastAPI entrypoint, CORS, static crop serving
│   ├── config.py                      # Env config (OPENAI_API_KEY, DATA_DIR, concurrency)
│   ├── db/
│   │   ├── database.py                # SQLite connection pool (WAL mode) & migration runner
│   │   └── schema.sql                 # Canonical DDL (tables, constraints, indexes)
│   ├── models/
│   │   ├── extraction.py              # Strict nullable Pydantic schemas for OpenAI parse()
│   │   └── api.py                     # FastAPI request/response Pydantic DTOs
│   ├── ingest/
│   │   ├── profiler.py                # File classifier, SHA-256 hash, PDF density scanner
│   │   ├── excel_parser.py            # openpyxl dual-mode parser + Indian number normalizer
│   │   ├── kmz_parser.py              # KMZ/KML parser + WGS84 pyproj geodesic length & 3D path
│   │   ├── pptx_parser.py             # python-pptx slide table & KPI extractor
│   │   ├── pdf_streamer.py            # PyMuPDF streaming text/table extractor + PNG tile cropper
│   │   └── chainage.py                # Dual-axis chainage normalizer (existing vs design)
│   ├── llm/
│   │   ├── client.py                  # OpenAI Responses API wrapper (store=False, semaphore, retry)
│   │   ├── cache.py                   # SQLite content-addressed response cache
│   │   ├── extractors.py              # Text & vision structured schema extractors
│   │   └── drafter.py                 # Observation formatter + Provenance Gate
│   ├── rules/
│   │   ├── catalog/
│   │   │   ├── irc_sp_73_2018.yaml    # 2-lane with paved shoulders thresholds
│   │   │   └── irc_sp_84_2019.yaml    # 4-lane highway thresholds
│   │   ├── engine.py                  # Orchestrates all 5 deterministic verification suites
│   │   ├── suite_chainage.py          # Interval algebra: gaps, overlaps, total length
│   │   ├── suite_geometry.py          # Curve Reports vs IRC geometric checks
│   │   ├── suite_reconcile.py         # Cross-schedule structure & facility counts
│   │   ├── suite_pavement.py          # Traffic MSA -> Pavement -> TCS -> BOQ chain
│   │   └── suite_boq.py               # Excel formula audit, subtotals, duplicate detection
│   ├── export/
│   │   ├── xlsx_exporter.py           # Formatted Scrutiny Matrix (.xlsx)
│   │   └── pdf_exporter.py            # Evidence-backed PDF scrutiny report (ReportLab/WeasyPrint)
│   ├── eval/
│   │   ├── fault_injector.py          # Isolated 50-fault + 10-clean mutation generator
│   │   └── run_benchmark.py           # Deterministic Precision/Recall/F1/CGR runner
│   ├── routes/
│   │   ├── projects.py                # Project upload, folder ingest, manifest, deletion
│   │   ├── audits.py                  # Run trigger, SSE stream, findings list, evidence crops
│   │   ├── reviews.py                 # Officer disposition updates & exports
│   │   └── benchmarks.py              # Read/trigger real benchmark runs
│   └── tests/
│       ├── test_chainage.py
│       ├── test_boq_parser.py
│       ├── test_rules_engine.py
│       └── test_api_integration.py
├── frontend/
│   ├── package.json
│   ├── next.config.ts
│   ├── tsconfig.json
│   ├── src/
│   │   ├── app/
│   │   │   ├── layout.tsx             # Inter + JetBrains Mono fonts, global shell
│   │   │   ├── globals.css            # Tailwind v4 + daisyUI v5 custom light theme + glass tokens
│   │   │   ├── page.tsx               # Route /: Workspace Overview & Project Intake
│   │   │   ├── projects/
│   │   │   │   └── [id]/
│   │   │   │       ├── page.tsx       # Route /projects/[id]: Appraisal Workbench
│   │   │   │       ├── corridor/
│   │   │   │       │   └── page.tsx   # Route /projects/[id]/corridor: 3D Alignment Inspector
│   │   │   │       └── manifest/
│   │   │   │           └── page.tsx   # Route /projects/[id]/manifest: File & Extraction Inspector
│   │   │   └── benchmarks/
│   │   │       └── page.tsx           # Route /benchmarks: Fault-Injection Verification Ledger
│   │   ├── components/
│   │   │   ├── layout/
│   │   │   │   ├── TopNav.tsx         # Elevated architectural glass navigation bar
│   │   │   │   └── EmptyState.tsx     # Actionable zero-data prompts
│   │   │   ├── intake/
│   │   │   │   ├── FolderIntakeForm.tsx
│   │   │   │   └── PipelineProgress.tsx
│   │   │   ├── workbench/
│   │   │   │   ├── SeveritySummaryBar.tsx
│   │   │   │   ├── FindingsTable.tsx
│   │   │   │   ├── EvidenceDrawer.tsx # Floating glass inspector + PDF/Excel crop + Sign-off
│   │   │   │   └── ExportMenu.tsx
│   │   │   └── corridor/
│   │   │       ├── CorridorCanvas3D.tsx # Single-focal R3F 3D KMZ centerline + anomaly beacons
│   │   │       └── CorridorFallback2D.tsx # Static SVG elevation/plan fallback (mobile/reduced motion)
│   │   └── lib/
│   │       ├── api.ts                 # Typed fetch wrapper + SSE client
│   │       └── types.ts               # Mirror of backend DTOs
│   └── playwright.config.ts           # Headless viewport & visual verification suite
├── .gitignore                         # Must exclude .env, data/, *.db, sample DPR folders
└── .env.example
```

### 3.2 REST & SSE API Contracts

All API endpoints are prefixed with `/api/v1`. Every error response conforms to:
```json
{
  "error": {
    "code": "INVALID_DIRECTORY | FILE_TOO_LARGE | PROJECT_NOT_FOUND | AUDIT_IN_PROGRESS | EXTRACTION_FAILED | VALIDATION_ERROR",
    "message": "Human-readable actionable error description",
    "details": {}
  }
}
```

| Method & Endpoint | Request Payload | Success Response (HTTP Status) | Error States |
| :--- | :--- | :--- | :--- |
| `GET /api/v1/health` | None | `200 OK`: `{"status": "ok", "sqlite": "connected", "openai_key_configured": true}` | `503` DB unreachable |
| `GET /api/v1/projects` | None | `200 OK`: `{"projects": [ProjectSummary]}` | `500` Internal error |
| `POST /api/v1/projects/ingest-local` | `{"name": "Project Name", "directory_path": "C:/.../DPR_Folder", "irc_standard": "AUTO" \| "IRC_SP_73_2018" \| "IRC_SP_84_2019"}` | `201 Created`: `{"project": ProjectDetail, "files": [ManifestFile]}` | `400` Path invalid or empty; `422` Unsupported file structure |
| `POST /api/v1/projects/ingest-upload` | `multipart/form-data` (`name`, `irc_standard`, `files[]`) | `201 Created`: `{"project": ProjectDetail, "files": [ManifestFile]}` | `400` Zero valid files; `413` Disk quota exceeded |
| `GET /api/v1/projects/{id}` | None | `200 OK`: `ProjectDetail` (metadata, manifest counts, latest audit run summary, severity tally) | `404` Project not found |
| `DELETE /api/v1/projects/{id}` | None | `204 No Content` | `404` Project not found; `409` Audit currently running |
| `POST /api/v1/projects/{id}/audit` | `{"force_reextract": false, "enable_cad_tile_sniper": true}` | `202 Accepted`: `{"audit_run_id": "uuid", "status": "QUEUED"}` | `404` Not found; `409` Audit already running |
| `GET /api/v1/audits/{run_id}/stream` | None (`Accept: text/event-stream`) | `200 OK` SSE events: `{"stage": "INGEST"\|"EXTRACT"\|"VERIFY"\|"DRAFT"\|"GATE"\|"COMPLETE"\|"FAILED", "progress_pct": 0..100, "message": "...", "findings_count": 14}` | `404` Run not found |
| `GET /api/v1/projects/{id}/findings` | Query: `severity`, `suite`, `review_status`, `provenance_verified`, `q`, `page`, `page_size` | `200 OK`: `{"total": 42, "items": [FindingDetail]}` | `404` Project not found |
| `GET /api/v1/findings/{finding_id}/evidence` | None | `200 OK`: `{"finding": FindingDetail, "provenance": [ProvenanceSpan], "crop_image_urls": ["/api/v1/artifacts/crops/...png"], "excel_context_rows": [[...]]}` | `404` Finding not found |
| `PATCH /api/v1/findings/{finding_id}/review` | `{"review_status": "ACCEPTED"\|"OVERRIDDEN"\|"NOT_APPLICABLE"\|"PENDING", "officer_name": "string", "officer_remark": "string"}` | `200 OK`: Updated `FindingDetail` | `400` Invalid status; `404` Not found |
| `GET /api/v1/projects/{id}/corridor` | None | `200 OK`: `{"has_alignment": true, "geodesic_length_m": 46210.4, "points": [{"x": 0, "y": 0, "z": 0, "lat": 21.6, "lon": 73.3, "chainage_m": 0}], "tcs_segments": [...], "anomaly_pins": [...]}` | `404` Project not found |
| `GET /api/v1/projects/{id}/export?format=xlsx\|pdf` | Query: `format=xlsx\|pdf`, `include_unverified=false` | `200 OK` Binary stream (`application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` or `application/pdf`) | `404` No completed audit run |
| `GET /api/v1/benchmarks` | None | `200 OK`: `{"runs": [BenchmarkRunSummary]}` | `500` Internal error |
| `POST /api/v1/benchmarks/run` | `{"project_id": "uuid", "seed": 42}` | `202 Accepted`: `{"benchmark_run_id": "uuid"}` | `404` Project has no baseline extraction |

### 3.3 Database Schema (SQLite WAL Mode: `backend/db/schema.sql`)

```sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_dir TEXT NOT NULL,
    irc_standard TEXT NOT NULL DEFAULT 'AUTO' CHECK (irc_standard IN ('AUTO', 'IRC_SP_73_2018', 'IRC_SP_84_2019')),
    detected_irc_standard TEXT,
    terrain_class TEXT CHECK (terrain_class IN ('PLAIN_ROLLING', 'MOUNTAINOUS_STEEP', 'UNKNOWN')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS manifest_files (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_ext TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    tier INTEGER NOT NULL CHECK (tier IN (1, 2, 3, 4)),
    artifact_role TEXT NOT NULL,
    revision_tag TEXT,
    page_or_sheet_count INTEGER NOT NULL DEFAULT 0,
    scanned_page_count INTEGER NOT NULL DEFAULT 0,
    parse_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (parse_status IN ('PENDING', 'PARSED', 'PARTIAL', 'FAILED'))
);
CREATE INDEX IF NOT EXISTS idx_manifest_project ON manifest_files(project_id);

CREATE TABLE IF NOT EXISTS provenance_spans (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    file_id TEXT NOT NULL REFERENCES manifest_files(id) ON DELETE CASCADE,
    location_ref TEXT NOT NULL,
    page_num INTEGER,
    sheet_name TEXT,
    cell_ref TEXT,
    bbox_json TEXT,
    raw_text TEXT NOT NULL,
    numeric_value REAL
);
CREATE INDEX IF NOT EXISTS idx_prov_project_file ON provenance_spans(project_id, file_id);

CREATE TABLE IF NOT EXISTS chainage_mapping (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    existing_ch_m REAL NOT NULL,
    design_ch_m REAL NOT NULL,
    provenance_id TEXT REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_chmap_project ON chainage_mapping(project_id, design_ch_m);

CREATE TABLE IF NOT EXISTS tcs_segments (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_role TEXT NOT NULL,
    chainage_system TEXT NOT NULL CHECK (chainage_system IN ('existing', 'design', 'unspecified')),
    start_ch_m REAL NOT NULL,
    end_ch_m REAL NOT NULL,
    length_m REAL NOT NULL,
    tcs_type TEXT NOT NULL,
    carriageway_width_m REAL,
    paved_shoulder_m REAL,
    earthen_shoulder_m REAL,
    provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_tcs_project_range ON tcs_segments(project_id, start_ch_m, end_ch_m);

CREATE TABLE IF NOT EXISTS curves (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    curve_no TEXT,
    chainage_system TEXT NOT NULL CHECK (chainage_system IN ('existing', 'design', 'unspecified')),
    hip_chainage_m REAL,
    start_ch_m REAL,
    end_ch_m REAL,
    radius_m REAL,
    deflection_deg REAL,
    transition_len_m REAL,
    superelevation_pct REAL,
    extra_widening_m REAL,
    design_speed_kmph REAL,
    provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_curves_project ON curves(project_id, hip_chainage_m);

CREATE TABLE IF NOT EXISTS structures (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_role TEXT NOT NULL,
    structure_type TEXT NOT NULL,
    chainage_system TEXT NOT NULL CHECK (chainage_system IN ('existing', 'design', 'unspecified')),
    chainage_m REAL,
    span_arrangement TEXT,
    vertical_clearance_m REAL,
    width_m REAL,
    proposed_action TEXT,
    provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_struct_project ON structures(project_id, structure_type, chainage_m);

CREATE TABLE IF NOT EXISTS boq_items (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sheet_name TEXT NOT NULL,
    row_num INTEGER NOT NULL,
    item_code TEXT,
    description TEXT NOT NULL,
    normalized_desc TEXT NOT NULL,
    unit TEXT,
    quantity REAL,
    rate REAL,
    cached_amount REAL,
    formula_str TEXT,
    is_subtotal INTEGER NOT NULL DEFAULT 0 CHECK (is_subtotal IN (0, 1)),
    provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_boq_project ON boq_items(project_id, sheet_name);

CREATE TABLE IF NOT EXISTS alignment_geometry (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    file_id TEXT NOT NULL REFERENCES manifest_files(id) ON DELETE CASCADE,
    geodesic_length_m REAL NOT NULL,
    point_count INTEGER NOT NULL,
    points_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED')),
    current_stage TEXT,
    progress_pct INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    api_tokens_in INTEGER NOT NULL DEFAULT 0,
    api_tokens_out INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
    error_message TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_project ON audit_runs(project_id, started_at);

CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY,
    audit_run_id TEXT NOT NULL REFERENCES audit_runs(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    rule_id TEXT NOT NULL,
    suite TEXT NOT NULL CHECK (suite IN ('CHAINAGE', 'GEOMETRY', 'RECONCILIATION', 'PAVEMENT', 'BOQ')),
    severity TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'MAJOR', 'MINOR', 'ADVISORY')),
    title TEXT NOT NULL,
    chainage_m REAL,
    extracted_value_summary TEXT NOT NULL,
    expected_rule_summary TEXT NOT NULL,
    irc_clause_ref TEXT NOT NULL,
    observation_text TEXT NOT NULL,
    suggested_action TEXT NOT NULL,
    provenance_ids_json TEXT NOT NULL,
    provenance_verified INTEGER NOT NULL DEFAULT 0 CHECK (provenance_verified IN (0, 1)),
    review_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (review_status IN ('PENDING', 'ACCEPTED', 'OVERRIDDEN', 'NOT_APPLICABLE')),
    officer_name TEXT,
    officer_remark TEXT,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_findings_run_sev ON findings(audit_run_id, severity, suite);

CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    response_json TEXT NOT NULL,
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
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
```

---

## 4. Real-Data & Empty-State Policy

1. **Zero Fabricated Data:** No file in `frontend/src/` or `backend/` may contain hardcoded sample DPR rows, synthetic KPI numbers, placeholder finding tables, fake user quotes, or pre-filled project cards.
2. **Real Workspace State Only:**
   - When `GET /api/v1/projects` returns `[]`, the home route (`/`) renders a direct, actionable **DPR Package Intake Panel** allowing the engineer to enter a local folder path or drag-and-drop real DPR files (`.pdf`, `.xlsx`, `.kmz`, `.pptx`).
   - When a project has been ingested but `audit_runs` is empty, `/projects/[id]` displays the verified file manifest counts and a primary `Run Verification Audit` action rather than empty chart shells.
   - When `/projects/[id]/corridor` has no `.kmz` file in the manifest, render an explicit empty state (`No KMZ alignment file detected in this DPR package`) with a file-add control rather than fake coordinates.
   - When `/benchmarks` has zero executed `eval_runs`, display `No benchmark runs recorded yet` with a selector to execute the fault-injection runner against any ingested project.
3. **Loading & Error Boundaries:**
   - Every asynchronous data panel renders deterministic skeleton placeholders matching final row heights (`animate-pulse` neutral slate `#E2E8F0`).
   - Every route wraps network views in a React Error Boundary showing the exact HTTP error code, actionable cause, and a `Retry Request` button.
4. **Confidentiality Guardrail:**
   - All OpenAI Responses API calls pass `store=False`.
   - Local DPR files, SQLite `.db` files, and generated PNG crops reside inside `data/` which is listed in `.gitignore`.

---

## 5. Frontend Screen Inventory & Interaction Map

### Route 1: `/` (Workspace Overview & DPR Intake)
- **Layout:** Sticky top architectural glass navigation bar (`TopNav`) + single-column structured grid (max-width `1360px`).
- **Components:**
  - `IntakeHeader`: Bold display title (`DPR Engineering Verification`) and concise 1-line functional description (backend status exposed via `/api/v1/health`).
  - `FolderIntakeForm`: Dual-tab intake (`Local Directory Path` for large >100 MB CAD folders + `Direct File Upload`), project title input, IRC manual selector (`Auto-Detect from Schedule D`, `IRC:SP:73-2018`, `IRC:SP:84-2019`), and primary submit button.
  - `ProjectsTable`: Real list of ingested DPR projects from SQLite (Project Name, Files Count, Detected IRC Code, Last Audit Status, Critical/Major Counts, Open Action). Renders `EmptyState` when zero projects exist.
- **Interactive States:** `idle`, `ingesting`, `error`, `empty`.

### Route 2: `/projects/[id]` (Technical Appraisal Workbench)
- **Layout:** Top glass bar with breadcrumb & `ExportMenu` + `SeveritySummaryBar` (4 translucent elevated metric tiles) + split workspace (`FindingsTable` left/center + slide-over floating glass `EvidenceDrawer` on right when a finding is selected).
- **Components:**
  - `PipelineProgress`: Visible during `QUEUED`/`RUNNING` audit states via SSE, displaying live stage (`Ingest`, `Extract`, `Verify`, `Draft`, `Provenance Gate`), completion percentage, and elapsed time.
  - `SeveritySummaryBar`: Live counts of `CRITICAL`, `MAJOR`, `MINOR`, `ADVISORY` plus `Reviewed / Total` officer sign-off counter.
  - `FindingsTable`: Dense opaque `#FFFFFF` engineering data table with sticky headers, search input, filters (`Severity`, `Verification Suite`, `Review Status`, `Provenance Verified`), monospace chainage column (`Km 12+450`), rule ID, IRC clause, and status badge.
  - `EvidenceDrawer`: Elevated architectural glass panel displaying:
    - Explicit banner: `System-Generated Observation: Pending Officer Review` (updates upon officer sign-off).
    - Side-by-side comparison block: `Extracted DPR Value` vs. `Governing IRC / Cross-Document Rule`.
    - Live **Source Evidence Viewer**: On-demand cropped PDF page image (with zoom/pan), structured Excel cell grid highlighting formula vs. cached mismatch, or KMZ coordinate link.
    - Officer Review Form: `Accept`, `Override`, `Mark N/A` action buttons, Officer Name input, Remark textarea, `Save Disposition` button (`PATCH /api/v1/findings/{id}/review`).
  - `ExportMenu`: Triggers direct download of `.xlsx` Scrutiny Matrix or `.pdf` Appraisal Report.
- **Interactive States:** `empty-pre-audit`, `streaming-audit`, `populated`, `drawer-open`, `saving-review`, `error`.

### Route 3: `/projects/[id]/corridor` (3D Highway Alignment & Chainage Inspector)
- **Layout:** Full-height split viewport: 70% interactive 3D WebGL Highway Corridor Canvas (`CorridorCanvas3D`) + 30% floating architectural glass Chainage Inspector Panel.
- **Components:**
  - `CorridorCanvas3D`: Single focal Three.js / React Three Fiber canvas on a crisp white `#F8FAFC` drafting-paper background with subtle metric grid. Renders the actual parsed KMZ 3D polyline centerline (scaled elevation profile), color-coded TCS pavement bands along chainage, and interactive vertical pins at every chainage carrying a `CRITICAL` or `MAJOR` finding. Clicking a pin populates the right-hand Chainage Inspector with linked findings and source references.
  - `CorridorFallback2D`: Automatically rendered on viewports `< 768px` or when `prefers-reduced-motion: reduce` is active, rendering a crisp SVG plan-and-elevation alignment plot with clickable anomaly markers.
- **Interactive States:** `no-kmz-empty`, `loading-geometry`, `interactive-3d`, `fallback-2d`, `pin-selected`.

### Route 4: `/projects/[id]/manifest` (Document Manifest & Extraction Coverage)
- **Layout:** Single-column structured audit ledger.
- **Components:**
  - `ManifestSummaryCards`: Real totals for Total Package Size (MB), Parsed Files, Scanned Pages Auto-Routed to Vision, and Cached API Calls.
  - `ManifestTable`: Lists every file with Tier (`1-4`), Role, Revision Tag, Size, Page/Sheet Count, Scanned Page Count, and Parse Status.

### Route 5: `/benchmarks` (Fault-Injection Verification Ledger)
- **Layout:** Trigger bar (Project selector + seed input + `Run Fault-Injection Suite`) + Results Matrix.
- **Components:**
  - Displays executed `eval_runs` strictly from SQLite: Precision, Recall, F1, False Positive Rate, Citation Grounding Rate (%), and per-suite breakdown table (`Chainage`, `Geometry`, `Reconciliation`, `Pavement`, `BOQ`).

---

## 6. Acceptance Criteria & Verification Commands

Every milestone is incomplete until all verification commands below exit with code `0`.

### 6.1 Backend Verification
```bash
cd backend
ruff check .
mypy . --strict
pytest -v backend/tests/
uvicorn backend.main:app --host 127.0.0.1 --port 8000 &
curl -sf http://127.0.0.1:8000/api/v1/health | grep '"status":"ok"'
```

### 6.2 Frontend Verification
```bash
cd frontend
npx tsc --noEmit
npm run lint
npm run build
! grep -rnE "—|rounded-full.*btn|from-purple|to-purple|from-violet|to-violet|Made with AI|Hackathon" src/
npx playwright test
```

### 6.3 Required Playwright Assertions (`frontend/tests/e2e.spec.ts`)
1. Root `/` loads with HTTP `200`, zero console errors, zero uncaught page exceptions, and zero horizontal overflow at `1440x900` and `390x844`.
2. Empty database state renders the real `FolderIntakeForm` with zero fabricated sample rows.
3. Ingesting a test fixture directory creates a real project, triggers an audit, streams SSE status to `COMPLETED`, renders findings in `FindingsTable`, opens `EvidenceDrawer` on row click, persists an officer `ACCEPTED` disposition across page reload, and returns a valid non-empty `.xlsx` binary from `/export?format=xlsx`.
4. `/projects/[id]/corridor` renders `<canvas>` on desktop and automatically falls back to `<svg data-testid="corridor-2d-fallback">` when emulated with `reducedMotion: 'reduce'`.
5. Computed typography check verifies `body` font-size `>= 16px` and `h1` font-size `>= 40px` with font-weight `>= 700`.