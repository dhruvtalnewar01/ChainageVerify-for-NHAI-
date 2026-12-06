export type IrcStandardSetting = "AUTO" | "IRC_SP_73_2018" | "IRC_SP_84_2019";
export type TerrainClassType = "PLAIN_ROLLING" | "MOUNTAINOUS_STEEP" | "UNKNOWN";
export type ParseStatusType = "PENDING" | "PARSED" | "PARTIAL" | "FAILED";
export type AuditStatusType = "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED";
export type AuditStageType =
  | "INGEST"
  | "EXTRACT"
  | "VERIFY"
  | "DRAFT"
  | "GATE"
  | "COMPLETE"
  | "FAILED";
export type SuiteType =
  | "CHAINAGE"
  | "GEOMETRY"
  | "RECONCILIATION"
  | "PAVEMENT"
  | "BOQ";
export type SeverityType = "CRITICAL" | "MAJOR" | "MINOR" | "ADVISORY";
export type ReviewStatusType =
  | "PENDING"
  | "ACCEPTED"
  | "OVERRIDDEN"
  | "NOT_APPLICABLE";
export type ExportFormatType = "xlsx" | "pdf";

export interface ErrorDetail {
  code: string;
  message: string;
  details: Record<string, unknown>;
}

export interface ErrorEnvelope {
  error: ErrorDetail;
}

export interface HealthResponse {
  status: string;
  sqlite: string;
  openai_key_configured: boolean;
}

export interface IngestLocalRequest {
  name: string;
  directory_path: string;
  irc_standard: IrcStandardSetting;
}

export interface PathCheckRequest {
  directory_path: string;
}

export interface PathCheckResponse {
  valid: boolean;
  directory_path?: string;
  resolved_path?: string | null;
  file_count: number;
  supported_file_count?: number;
  total_size_bytes: number;
  message: string;
  error_code?: string | null;
  exists?: boolean;
}

export interface ManifestFileDTO {
  id: string;
  project_id: string;
  rel_path: string;
  file_name: string;
  file_ext: string;
  file_size_bytes: number;
  sha256: string;
  tier: number;
  artifact_role: string;
  revision_tag: string | null;
  page_or_sheet_count: number;
  scanned_page_count: number;
  parse_status: ParseStatusType;
}

export interface ManifestSummaryDTO {
  total_files: number;
  total_size_bytes: number;
  parsed_files: number;
  partial_files: number;
  failed_files: number;
  pending_files: number;
  scanned_pages_total: number;
  tier_counts: Record<string, number>;
  cached_api_calls: number;
}

export interface SeverityTallyDTO {
  critical: number;
  major: number;
  minor: number;
  advisory: number;
  total: number;
  reviewed: number;
  quarantined: number;
}

export interface AuditRunSummaryDTO {
  id: string;
  project_id: string;
  status: AuditStatusType;
  current_stage: string | null;
  progress_pct: number;
  started_at: string;
  completed_at: string | null;
  api_tokens_in: number;
  api_tokens_out: number;
  estimated_cost_usd: number;
  error_message: string | null;
}

export interface ProjectSummary {
  id: string;
  name: string;
  source_dir: string;
  irc_standard: IrcStandardSetting;
  detected_irc_standard: string | null;
  terrain_class: TerrainClassType | null;
  created_at: string;
  updated_at: string;
  file_count: number;
  latest_audit: AuditRunSummaryDTO | null;
  severity_tally: SeverityTallyDTO;
}

export interface ProjectsListResponse {
  projects: ProjectSummary[];
}

export interface ProjectDetail {
  id: string;
  name: string;
  source_dir: string;
  irc_standard: IrcStandardSetting;
  detected_irc_standard: string | null;
  terrain_class: TerrainClassType | null;
  created_at: string;
  updated_at: string;
  manifest_counts: ManifestSummaryDTO;
  latest_audit: AuditRunSummaryDTO | null;
  severity_tally: SeverityTallyDTO;
}

export interface ProjectIngestResponse {
  project: ProjectDetail;
  files: ManifestFileDTO[];
}

export interface ManifestResponse {
  project_id: string;
  summary: ManifestSummaryDTO;
  files: ManifestFileDTO[];
}

export interface TriggerAuditRequest {
  force_reextract?: boolean;
  enable_cad_tile_sniper?: boolean;
}

export interface TriggerAuditResponse {
  audit_run_id: string;
  status: AuditStatusType;
}

export interface AuditStageEvent {
  stage: AuditStageType;
  progress_pct: number;
  message: string;
  findings_count: number;
}

export interface ProvenanceSpanDTO {
  id: string;
  project_id: string;
  file_id: string;
  file_name: string | null;
  location_ref: string;
  page_num: number | null;
  sheet_name: string | null;
  cell_ref: string | null;
  bbox_json: string | null;
  raw_text: string;
  numeric_value: number | null;
}

export interface FindingDetailDTO {
  id: string;
  audit_run_id: string;
  project_id: string;
  rule_id: string;
  suite: SuiteType;
  severity: SeverityType;
  title: string;
  chainage_m: number | null;
  extracted_value_summary: string;
  expected_rule_summary: string;
  irc_clause_ref: string;
  observation_text: string;
  suggested_action: string;
  provenance_ids: string[];
  provenance_verified: boolean;
  review_status: ReviewStatusType;
  officer_name: string | null;
  officer_remark: string | null;
  reviewed_at: string | null;
}

export interface FindingsListResponse {
  total: number;
  items: FindingDetailDTO[];
}

export interface FindingEvidenceResponse {
  finding: FindingDetailDTO;
  provenance: ProvenanceSpanDTO[];
  crop_image_urls: string[];
  excel_context_rows: string[][];
}

export interface UpdateReviewRequest {
  review_status: ReviewStatusType;
  officer_name: string;
  officer_remark: string;
}

export interface CorridorPointDTO {
  x: number;
  y: number;
  z: number;
  lat: number;
  lon: number;
  ele: number;
  chainage_m: number;
}

export interface CorridorTcsSegmentDTO {
  id: string;
  tcs_type: string;
  start_ch_m: number;
  end_ch_m: number;
  length_m: number;
  carriageway_width_m: number | null;
  source_role: string;
}

export interface CorridorPinDTO {
  finding_id: string;
  chainage_m: number;
  severity: SeverityType;
  suite: SuiteType;
  rule_id: string;
  title: string;
  irc_clause_ref: string;
  x: number;
  y: number;
  z: number;
  lat: number;
  lon: number;
}

export interface CorridorResponse {
  has_alignment: boolean;
  geodesic_length_m: number;
  start_chainage_m?: number;
  points: CorridorPointDTO[];
  segments?: CorridorPointDTO[][];
  tcs_segments: CorridorTcsSegmentDTO[];
  anomaly_pins: CorridorPinDTO[];
}

export interface BenchmarkRunRequest {
  project_id: string;
  seed: number;
}

export interface BenchmarkCategoryBreakdownDTO {
  suite: SuiteType;
  injected: number;
  detected: number;
  false_positives: number;
  precision: number;
  recall: number;
  f1: number;
}

export interface BenchmarkBaselineMethodDTO {
  method?: string;
  name?: string;
  label?: string;
  model?: string | null;
  description?: string | null;
  precision?: number;
  precision_score?: number;
  recall?: number;
  recall_score?: number;
  f1?: number;
  f1_score?: number;
  false_positive_rate: number;
  citation_grounding_rate: number;
  is_proposed?: boolean;
}

export interface BenchmarkBaselineComparisonDTO {
  evaluation_scope?: string | null;
  methodology_note?: string | null;
  methods?: BenchmarkBaselineMethodDTO[];
  chainageverify?: BenchmarkBaselineMethodDTO;
  naive_llm_baseline?: BenchmarkBaselineMethodDTO;
  naive_baseline?: BenchmarkBaselineMethodDTO;
}

export interface BenchmarkRunSummaryDTO {
  id: string;
  project_id: string;
  seed: number;
  injected_faults: number;
  negative_controls: number;
  precision_score: number;
  recall_score: number;
  f1_score: number;
  false_positive_rate: number;
  citation_grounding_rate: number;
  category_breakdown: Record<string, BenchmarkCategoryBreakdownDTO>;
  baseline_comparison?: BenchmarkBaselineComparisonDTO | null;
  created_at: string;
}

export interface BenchmarkRunListResponse {
  runs: BenchmarkRunSummaryDTO[];
}

export interface BenchmarkTriggerResponse {
  benchmark_run_id: string;
}

export interface ChatMessageDTO {
  role: "user" | "assistant";
  content: string;
}

export interface ChatRequest {
  message: string;
  project_id?: string | null;
  finding_id?: string | null;
  route_context?: string | null;
  history?: ChatMessageDTO[];
}

export interface ChatResponse {
  reply: string;
  suggested_prompts: string[];
  referenced_rule_ids: string[];
}
