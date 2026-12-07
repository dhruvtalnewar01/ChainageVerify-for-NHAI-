<div align="center">
  <img src="docs/media/hero-banner-3d.svg" alt="ChainageVerify — 3D Highway DPR Scrutiny & IRC Compliance Platform" width="100%" />
</div>

<div align="center">

**Automated technical scrutiny, spatial alignment twin, and code-compliance audit engine for National Highway Detailed Project Reports (NHAI DPRs).**

![Python 3.12](https://img.shields.io/badge/Python-3.12-08131F?style=flat-square&logo=python&logoColor=E8EFF3)
![FastAPI](https://img.shields.io/badge/FastAPI-API-16314A?style=flat-square&logo=fastapi&logoColor=FFFFFF)
![Next.js 16](https://img.shields.io/badge/Next.js-16.5-2E4F6B?style=flat-square&logo=nextdotjs&logoColor=FFFFFF)
![Three.js](https://img.shields.io/badge/Three.js-3D%20Corridor-155E75?style=flat-square&logo=threedotjs&logoColor=FFFFFF)
![SQLite WAL](https://img.shields.io/badge/SQLite-WAL%20Mode-16654A?style=flat-square&logo=sqlite&logoColor=FFFFFF)
![Vercel Ready](https://img.shields.io/badge/Frontend-Vercel%20Ready-08131F?style=flat-square&logo=vercel&logoColor=FFFFFF)
[![Demo Video](https://img.shields.io/badge/Demo%20Video-YouTube-B91C1C?style=flat-square&logo=youtube&logoColor=FFFFFF)](https://www.youtube.com/watch?v=fsf0jTYlxmc&t=2s)

**Prototype Demo Video:** [Watch the Full Walkthrough on YouTube](https://www.youtube.com/watch?v=fsf0jTYlxmc&t=2s)

[The Problem](#the-problem) · [The Solution](#the-solution) · [Live 3D Corridor](#interactive-3d-corridor-twin) · [Core USPs](#what-sets-chainageverify-apart) · [Architecture](#system-architecture) · [Walkthrough](#prototype-walkthrough) · [Vercel & Local Setup](#deployment--local-setup)

</div>

---

## The Problem

Detailed Project Reports (DPRs) submitted for National Highway pre-appraisal are fragmented across thousands of pages and incompatible engineering formats:

- **Asynchronous Revision Drift:** Consultants revise alignment KMZ files (`R11`), road-work BOQ estimates (`R4`), Draft DPR narratives (`R1`), Technical Schedules (`A–D`), and PATSC appraisal decks (`R02`) on separate tracks—routinely leaving total lengths, cross-section stretches, or structure counts out of sync across documents.
- **Unmapped Chainage Axes:** Existing chainages (`Schedule A`) and proposed design chainages (`Schedule B`, `Curve Reports`) frequently shift or skip across bypasses and realignments, masking missing culverts or mislocated structures during manual review.
- **Heavy CAD Bottlenecks:** Plan & Profile drawings and Road Furniture bundles routinely exceed 200–300 MB of vector/SHX-outlined PDFs that stall naive document tools and exhaust context budgets.
- **Costly Post-Award Disputes:** Undetected curve radius violations, pavement crust under-design against Schedule B/IRC mandates, unit mismatches (`Rs.` vs `Rs. in Lakhs`), and cross-sheet BOQ copy-paste duplications trigger Change of Scope (CoS) claims and time overruns during execution.

Manual appraisal is sample-based by necessity—checking 100+ horizontal curves, hundreds of structures, and 70+ BOQ estimate worksheets cell-by-cell is slow, non-reproducible, and error-prone.

---

## The Solution

**ChainageVerify** pairs multi-format deterministic civil-engineering parsers with auditable IRC/MoRTH verification suites (`IRC:SP:73-2018`, `IRC:SP:84-2019`, `IRC:37`), locking every technical observation to verifiable page crops, workbook cell coordinates, and 3D WGS84 alignment geometry.

1. **Tiered Recursive Ingestion:** Profiles mixed local directories (`PDF`, `XLSX`, `XLSM`, `KMZ`, `KML`, `PPTX`), skips Office lockfiles, deduplicates by SHA-256 checksum, samples heavy `>50 MB` CAD PDFs across 5 stratified pages in seconds during intake, and measures per-page character density to route low-text pages through raster crop extraction.
2. **Deterministic Verification Core (Suites A–E):** Pure Python engineering calculators execute 100% of interval algebra, curve kinematics, crust thickness checks, Indian-numbered (`1,25,000.00`) BOQ math, and copy-paste detection—never delegating numerical arithmetic to probabilistic text generation.
3. **Containment & Anti-Contradiction Provenance Gate:** Every finding is validated against exact `provenance_spans` before surfacing in the workbench, automatically quarantining ungrounded or internally self-contradictory observations.
4. **Engineer-in-the-Loop Workbench & 3D Digital Twin:** Appraisal officers inspect findings beside cropped PDF pages, explore clustered fault beacons along the live 3D highway alignment, consult a scoped technical assistant, record `ACCEPTED / OVERRIDDEN / NOT_APPLICABLE` dispositions, and export formal ReportLab PDF and multi-sheet Excel scrutiny packs.

---

## Interactive 3D Corridor Twin

*Real-time WebGL orbit captured live from the 56.233 km NH-753B (Netrang–Sagbara) alignment KMZ, extruded TCS width ribbons, kilometer chainage posts, and severity-clustered anomaly beacons:*

<div align="center">
  <img src="docs/media/corridor-3d-orbit.webp" alt="Live 3D Three.js WebGL orbit over the 56.233 km NH-753B highway corridor" width="88%" />
</div>

---

## What Sets ChainageVerify Apart

### Key USPs

- **Strict Main-Carriageway & Clause Gating:** Automatically distinguishes main carriageway TCS tables from slip/service roads, lined drains, and work-zone traffic schemes—preventing hundreds of false-positive overlap alerts while catching real cross-document TCS drift (`CHN-006`).
- **Schedule D Speed-Zone Aware Geometry Audit (`GEO-001`..`005`):** Parses Annexure speed-deviation stretches (e.g., 80 kmph terrain segments within a 100 kmph highway) so curves inside sanctioned stretches are graded against the exact governing IRC threshold instead of raising false positives.
- **Piecewise Dual-Axis Chainage Interpolation:** Maps `Existing` chainages (`Schedule A`) to `Design` chainages (`Schedule B` / `Curve Reports`) via piecewise linear interpolation (`chainage.py`), accounting for realignment shifts and bypass equations.
- **Dual-Mode Indian Highway Excel Auditing:** Evaluates workbooks under both formula view (`data_only=False`) and cached value view (`data_only=True`), detects Lakh/Crore header scaling across sheets, isolates `SUM`/`SUBTOTAL` recap rows to avoid double counting, checks concrete grade parity, and flags cross-sheet BOQ copy-paste cloning (`BOQ-003B`).
- **Zero-Path-Leak & Privacy-Safe Operations:** Masks local workstation paths on screen (`Local DPR Package`), passes `store=False` on all structured API calls, and keeps raw project packages and SQLite stores out of client bundles.

### How ChainageVerify Stands Out

Evaluated on a 60-case fault-injection benchmark (50 seeded engineering faults across Suites A–E + 10 clean negative controls) built on the NH-753B DPR baseline:

| Evaluation Metric | Manual Sample Appraisal | Unstructured Single-Pass Prompt Review\* | **ChainageVerify (Rule Engine + Provenance Gate)** |
| :--- | :---: | :---: | :---: |
| **Precision** | High on sampled pages | `15.8%` | **`100.0%`** |
| **Recall** | Low across multi-file packages | `60.0%` | **`100.0%`** |
| **F1 Score** | Non-reproducible | `25.0%` | **`100.0%`** |
| **False Positive Rate** | Moderate | `100.0%` | **`0.0%`** |
| **Citation Grounding Rate** | Manual cross-reference | `0.0%` | **`100.0%`** |
| **Arithmetic & Chainage Determinism** | Spreadsheets by hand | Unreliable | **Pure Python (Auditable)** |

*\*Unstructured Single-Pass Review metrics measured on the live 12-case stratified baseline subset (Seed 42: 2 faults per suite A–E + 2 clean negative controls); full-package comparison exportable directly from `/benchmarks` as JSON/CSV.*

---

## System Architecture

<div align="center">
  <img src="docs/media/architecture-3d.svg" alt="ChainageVerify Three-Tier Architecture Diagram" width="100%" />
</div>

### End-to-End Processing Pipeline

```mermaid
flowchart TB
    subgraph Intake["01 · DPR Package Intake & Profiling"]
        A["Local Folder / File Upload\n(PDF, XLSX, KMZ, PPTX)"] --> B["Directory Profiler\nSHA-256 + Tier 1–4 Classification\n5-Page Sampling on >50 MB CAD"]
        B --> C["openpyxl Dual-Mode\nLakh/Crore + Curve Parser"]
        B --> D["KMZ Multi-LineString\nWGS84 Geodesic + ENU 3D"]
        B --> E["PyMuPDF & pdfplumber\n12-Page Window + Density Router"]
        B --> F["python-pptx Extractor\nSummary Cost & Structure KPIs"]
    end

    subgraph Core["02 · Canonical Store & Verification Core"]
        C & D & E & F --> G[("SQLite WAL Store\n18 Normalized Tables\nProvenance Spans")]
        G --> H["Piecewise ChainageMapper\nExisting <-> Design Mapping"]
        H --> I["Deterministic Rule Engine\nSuite A · Chainage & TCS\nSuite B · Curve Geometry\nSuite C · Structures & Spec Conflict\nSuite D · Traffic MSA & Crust\nSuite E · BOQ Math & Copy-Paste"]
        I --> J{"Provenance &\nAnti-Contradiction Gate"}
        J -- "Verified Citation" --> K["Grounded AuditFinding\nprovenance_verified = 1"]
        J -- "Uncited / Contradictory" --> L["Quarantined Finding\nprovenance_verified = 0"]
    end

    subgraph Workbench["03 · Interactive Workbench & Appraisal Outputs"]
        K --> M["Scrutiny Workbench UI\nFilters, Dispositions, Officer Notes"]
        M --> N["On-Demand PyMuPDF\nPDF Page Crop Viewer"]
        D & K --> O["Three.js 3D Corridor Twin\nClustered Beacons + 2D Fallback"]
        M --> P["Scoped Scrutiny Assistant\nStateless Project/Finding Q&A"]
        M --> Q["Export Engine\nReportLab PDF w/ Crops + Multi-Sheet XLSX"]
    end
```

---

## Verification Suites Reference

All rules live under `backend/rules/` and map directly to IRC/MoRTH clauses defined in `backend/rules/catalog/irc_sp_73_2018.yaml` and `backend/rules/catalog/irc_sp_84_2019.yaml`:

| Suite | Module | Rule IDs | Engineering Checks Performed |
| :--- | :--- | :--- | :--- |
| **Suite A** | `suite_chainage.py` | `CHN-001` – `CHN-006` | TCS interval arithmetic, coverage gaps, overlaps, cross-document project length parity (`KMZ` vs `Schedule D` vs `Summary`), IRC carriageway/paved-shoulder width checks, cross-file TCS boundary drift |
| **Suite B** | `suite_geometry.py` | `GEO-001` – `GEO-005` | Horizontal radius vs ruling & absolute IRC minimum (respecting Schedule D speed-deviation zones), superelevation limits (`7%` / `5%`), transition curve length (`Ls`), tight-curve extra widening, curve design speed parity |
| **Suite C** | `suite_reconcile.py` | `REC-001` – `REC-004` | Cross-document structure inventory parity (`Culverts`, `MJB`, `MNB`, `VUP/LVUP`), Schedule A→B structure reconciliation across chainage equations, vertical clearance thresholds, internal Schedule D standard conflicts |
| **Suite D** | `suite_pavement.py` | `PAV-001` – `PAV-005` | Traffic survey MSA projections vs Pavement Design report, design life compliance, contractual Schedule B minimum crust layers (`BC`, `DBM`, `WMM`, `GSB`, `PQC`, `DLC`), and Pavement Report vs TCS drawing thickness consistency |
| **Suite E** | `suite_boq.py` | `BOQ-001` – `BOQ-006`, `BOQ-003B` | `Qty × Rate = Amount` parity, recap/subtotal integrity, intra-sheet duplicate rows, suspected cross-sheet BOQ copy-paste cloning, missing units & concrete grade parity, cross-sheet unit rate drift, measurement unit inconsistency |

---

## Prototype Walkthrough

Captured directly from the live **NH-753B Netrang–Sagbara DPR** package (`15` deliverables · `680.69 MB` · `56.233 km` alignment · `35` source-verified scrutiny observations: `9 CRITICAL`, `14 MAJOR`, `3 MINOR`, `9 ADVISORY`, with `2` quarantined with explicit anti-contradiction gate reasons):

| Workspace & Package Intake (`/`) | Scrutiny Workbench (`/projects/[id]`) |
| :---: | :---: |
| ![Workspace Overview](docs/media/01-workspace-overview.png) | ![Scrutiny Workbench](docs/media/02-scrutiny-workbench.png) |
| **Source Evidence Drawer (`PyMuPDF` Crops)** | **3D Alignment Twin (`/projects/[id]/corridor`)** |
| ![Evidence Drawer](docs/media/03-evidence-drawer.png) | ![3D Corridor Twin](docs/media/04-corridor-3d.png) |
| **Scoped DPR Scrutiny Assistant** | **Document Manifest (`/projects/[id]/manifest`)** |
| ![Scrutiny Assistant](docs/media/05-scrutiny-assistant.png) | ![Document Manifest](docs/media/06-document-manifest.png) |

<details>
<summary><strong>Fault-Injection Verification Ledger (`/benchmarks`)</strong> — Click to preview comparative precision, recall, F1, and JSON/CSV export UI</summary>

<br />

![Verification Ledger](docs/media/07-verification-ledger.png)

</details>

---

## Repository Structure

```text
├── vercel.json                  # Unified Vercel Services config (Next.js frontend + FastAPI backend)
├── .vercelignore                # Excludes caches, docs, and local databases from cloud bundles
├── .env.example                 # Backend environment configuration template
├── .dockerignore                # Excludes local DBs, secrets, and node_modules from container builds
├── render.yaml                  # Render blueprint for persistent FastAPI + SQLite WAL deployment
├── docs/
│   ├── PRD.md                   # Engineering product & verification specification
│   └── media/                   # Live prototype captures, 3D orbit WebP, and SMIL 3D SVG visuals
├── backend/
│   ├── Dockerfile               # Python 3.12 container build for FastAPI + PyMuPDF + ReportLab
│   ├── requirements.txt         # Runtime dependencies for Vercel & container deployments
│   ├── pyproject.toml           # Poetry/PEP 621 config, ruff, and mypy strict settings
│   ├── main.py                  # FastAPI entrypoint, CORS regex, serverless bootstrap & health probe
│   ├── config.py                # Pydantic settings (/tmp serverless fallback, OpenAI key & timeouts)
│   ├── db/                      # Async SQLite connection pool, cold-start auto-init, schema.sql
│   ├── ingest/                  # Profiler, openpyxl parser, KMZ/ENU engine, PyMuPDF, chainage mapper
│   ├── llm/                     # Structured Responses client (store=False), model fallback, cache
│   ├── rules/                   # Deterministic Suites A–E + IRC:SP:73-2018 / IRC:SP:84-2019 YAML
│   ├── routes/                  # REST endpoints (/projects, /audits, /reviews, /chat, /benchmarks)
│   ├── export/                  # Formatted XLSX scrutiny workbook & ReportLab PDF exporter
│   ├── eval/                    # Seeded 60-case fault-injection benchmark & baseline evaluator
│   └── tests/                   # Unit + FastAPI lifecycle integration suite
└── frontend/
    ├── .env.example             # Frontend API proxy/origin configuration template
    ├── next.config.ts           # Conditional /api/v1/* rewrites & security headers
    ├── package.json             # Next.js 16.5, React 19, Three.js, Tailwind v4, daisyUI 5
    ├── src/                     # App Router views, Arctic Harbor theme, CorridorCanvas3D, Assistant
    └── tests/                   # Playwright end-to-end suite
```

---

## Core API Surface

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/health` | Backend readiness, SQLite connection, and configuration check |
| `POST` | `/api/v1/projects/check-path` | Validate a local DPR directory before intake |
| `POST` | `/api/v1/projects/ingest-local` | Profile and ingest multi-format local DPR folder asynchronously |
| `POST` | `/api/v1/projects/ingest-upload` | Multipart upload ingestion for web-hosted DPR bundles |
| `GET` | `/api/v1/projects/{project_id}/manifest` | File tiers, SHA-256 checksums, page density, and extraction status |
| `POST` | `/api/v1/projects/{project_id}/audit` | Queue deterministic Suites A–E + Provenance Gate pipeline |
| `GET` | `/api/v1/audits/{run_id}/stream` | Live Server-Sent Events (SSE) progress updates |
| `GET` | `/api/v1/projects/{project_id}/findings` | Filtered findings ledger (severity, suite, review status, search) |
| `GET` | `/api/v1/findings/{finding_id}/evidence` | Linked source spans and crop image URLs |
| `PATCH` | `/api/v1/findings/{finding_id}/review` | Persist officer disposition (`ACCEPTED`, `OVERRIDDEN`, `NOT_APPLICABLE`) + note |
| `GET` | `/api/v1/projects/{project_id}/corridor` | Normalized 3D alignment polyline, TCS intervals, and pin markers |
| `GET` | `/api/v1/projects/{project_id}/export` | Export `.xlsx` Scrutiny Matrix or `.pdf` Appraisal Report (`format=xlsx\|pdf`) |
| `POST` | `/api/v1/chat` | Project- or finding-scoped grounded Q&A for review officers |
| `POST` | `/api/v1/benchmarks/run` | Execute deterministic fault-injection evaluation + export JSON/CSV |

---

## Deployment & Local Setup

### 1. Local Development

**Prerequisites:** Python `3.12+`, Node.js `20+`

```bash
# Backend API (port 8000)
python -m venv backend/.venv
backend/.venv/Scripts/activate        # Windows PowerShell
# source backend/.venv/bin/activate   # macOS / Linux

pip install -e "backend[dev]"
cp .env.example .env                  # Add your OPENAI_API_KEY
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

```bash
# Frontend UI (port 3000)
cd frontend
npm install
npm run dev
```

Visit `http://localhost:3000` in your browser.

---

### 2. Deploying All-in-One on Vercel (Single Project via Vercel Services)

Root [`vercel.json`](vercel.json) configures **Vercel Services** so both the **Next.js 16 frontend** (`/`) and **FastAPI backend** (`/api/(.*)`) deploy together into a **single Vercel project** sharing one domain:

1. Import this repository in **Vercel** keeping **Root Directory** as `./` and **Application Preset** as `Services` (do **not** click "Import single project" on only one subfolder).
2. Under **Environment Variables**, add:
   - `OPENAI_API_KEY`: Your OpenAI API key (powers structured schema synthesis and the Scrutiny Assistant).
   - *(Optional)* Override `OPENAI_MODEL_EXTRACT`, `OPENAI_MODEL_VISION`, or `OPENAI_MODEL_DRAFT` if you want to pin specific OpenAI model snapshots; otherwise automatic fallback handles standard API keys cleanly.
3. Click **Deploy** — Vercel builds `frontend/` and `backend/` together, routes `/api/(.*)` directly to FastAPI, initializes ephemeral SQLite storage under `/tmp/chainageverify_data`, and serves the entire application on one URL.

*(Note: Serverless uploads on Vercel follow standard platform payload limits and `/tmp` storage is ephemeral across cold starts. For multi-hundred-MB local CAD bundles and persistent storage across restarts, run locally or pair Vercel with `render.yaml` / `backend/Dockerfile` using a `/app/data` persistent disk.)*

---

## Verification & Automated Tests

```bash
# Backend static checks & unit/integration suite
python -m ruff check backend
python -m mypy --strict backend
python -m pytest -v backend/tests/

# Frontend typecheck, lint & production build
cd frontend
npx tsc --noEmit
npm run lint
npm run build

# Headless Playwright E2E tests (runs against isolated temp SQLite database)
npx playwright test --reporter=list
```

Latest verified test results:
- **Backend:** `91 passed` (`pytest`), `0 errors` (`mypy --strict` across 46 source files), clean `ruff check`.
- **Frontend:** TypeScript, ESLint, Next.js production build, and `4` Playwright end-to-end flows passing.

---

## License

Built for National Highway DPR engineering verification and pre-appraisal workflows. See repository settings for licensing terms.
