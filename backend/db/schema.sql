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
    quarantine_reason TEXT,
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
    baseline_comparison_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS traffic_surveys (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    design_life_years REAL,
    cbr_pct REAL,
    projected_msa REAL,
    design_msa REAL,
    growth_rate_pct REAL,
    traffic_lane_config TEXT,
    provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_traffic_project ON traffic_surveys(project_id);

CREATE TABLE IF NOT EXISTS pavement_designs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_role TEXT NOT NULL,
    pavement_type TEXT NOT NULL DEFAULT 'UNSPECIFIED',
    roadway_element TEXT NOT NULL DEFAULT 'MCW',
    chainage_system TEXT NOT NULL CHECK (chainage_system IN ('existing', 'design', 'unspecified')),
    start_ch_m REAL,
    end_ch_m REAL,
    design_life_years REAL,
    design_msa REAL,
    bc_mm REAL,
    dbm_mm REAL,
    wmm_mm REAL,
    gsb_mm REAL,
    pqc_mm REAL,
    dlc_mm REAL,
    provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_pavement_project ON pavement_designs(project_id);

CREATE TABLE IF NOT EXISTS summary_kpis (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_role TEXT NOT NULL,
    total_length_m REAL,
    total_cost_cr REAL,
    culvert_count INTEGER,
    minor_bridge_count INTEGER,
    major_bridge_count INTEGER,
    vup_count INTEGER,
    lvup_count INTEGER,
    rob_count INTEGER,
    junction_count INTEGER,
    bus_bay_count INTEGER,
    kpi_provenance_json TEXT,
    provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_kpis_project ON summary_kpis(project_id, source_role);

CREATE TABLE IF NOT EXISTS schedule_d_speed_zones (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    start_ch_m REAL NOT NULL,
    end_ch_m REAL NOT NULL,
    length_m REAL NOT NULL,
    speed_kmph REAL NOT NULL,
    zone_label TEXT,
    provenance_id TEXT NOT NULL REFERENCES provenance_spans(id)
);
CREATE INDEX IF NOT EXISTS idx_speed_zones_project ON schedule_d_speed_zones(project_id, start_ch_m, end_ch_m);

CREATE TABLE IF NOT EXISTS schedule_d_conflicts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_role TEXT NOT NULL,
    conflict_type TEXT NOT NULL,
    primary_manual TEXT NOT NULL,
    conflicting_manual TEXT NOT NULL,
    primary_provenance_id TEXT NOT NULL REFERENCES provenance_spans(id),
    conflicting_provenance_id TEXT NOT NULL REFERENCES provenance_spans(id),
    summary TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sched_d_conflicts_project ON schedule_d_conflicts(project_id);
