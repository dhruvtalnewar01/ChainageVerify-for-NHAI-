"""FastAPI request and response Pydantic DTOs conforming to docs/PRD.md Section 3.2."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

IrcStandardSetting = Literal["AUTO", "IRC_SP_73_2018", "IRC_SP_84_2019"]
TerrainClassType = Literal["PLAIN_ROLLING", "MOUNTAINOUS_STEEP", "UNKNOWN"]
ParseStatusType = Literal["PENDING", "PARSED", "PARTIAL", "FAILED"]
AuditStatusType = Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED"]
AuditStageType = Literal["INGEST", "EXTRACT", "VERIFY", "DRAFT", "GATE", "COMPLETE", "FAILED"]
SuiteType = Literal["CHAINAGE", "GEOMETRY", "RECONCILIATION", "PAVEMENT", "BOQ"]
SeverityType = Literal["CRITICAL", "MAJOR", "MINOR", "ADVISORY"]
ReviewStatusType = Literal["PENDING", "ACCEPTED", "OVERRIDDEN", "NOT_APPLICABLE"]
ExportFormatType = Literal["xlsx", "pdf"]


class ErrorDetail(BaseModel):
    """Structured error body matching the unified API error envelope."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(BaseModel):
    """Unified REST error envelope."""

    error: ErrorDetail


class HealthResponse(BaseModel):
    """Response DTO for GET /api/v1/health."""

    status: str
    sqlite: str
    openai_key_configured: bool


class IngestLocalRequest(BaseModel):
    """Request DTO for POST /api/v1/projects/ingest-local."""

    name: str = Field(..., min_length=1, max_length=200)
    directory_path: str = Field(..., min_length=1)
    irc_standard: IrcStandardSetting = "AUTO"


class PathCheckRequest(BaseModel):
    """Request DTO for POST /api/v1/projects/check-path."""

    directory_path: str = Field(..., min_length=1)


class PathCheckResponse(BaseModel):
    """Response DTO for POST /api/v1/projects/check-path."""

    valid: bool
    normalized_path: str
    file_count: int = 0
    total_size_bytes: int = 0
    supported_extensions: dict[str, int] = Field(default_factory=dict)
    message: str


class ManifestFileDTO(BaseModel):
    """File manifest entry matching the canonical manifest_files table."""

    id: str
    project_id: str
    rel_path: str
    file_name: str
    file_ext: str
    file_size_bytes: int
    sha256: str
    tier: int
    artifact_role: str
    revision_tag: str | None = None
    page_or_sheet_count: int
    scanned_page_count: int
    parse_status: ParseStatusType


class ManifestSummaryDTO(BaseModel):
    """Aggregated package profiling counts for ProjectDetail and Manifest views."""

    total_files: int = 0
    total_size_bytes: int = 0
    parsed_files: int = 0
    partial_files: int = 0
    failed_files: int = 0
    pending_files: int = 0
    scanned_pages_total: int = 0
    tier_counts: dict[str, int] = Field(default_factory=dict)
    cached_api_calls: int = 0


class SeverityTallyDTO(BaseModel):
    """Finding severity and officer review counters."""

    critical: int = 0
    major: int = 0
    minor: int = 0
    advisory: int = 0
    total: int = 0
    reviewed: int = 0
    quarantined: int = 0


class AuditRunSummaryDTO(BaseModel):
    """Summary of an audit execution run."""

    id: str
    project_id: str
    status: AuditStatusType
    current_stage: str | None = None
    progress_pct: int = 0
    started_at: str
    completed_at: str | None = None
    api_tokens_in: int = 0
    api_tokens_out: int = 0
    estimated_cost_usd: float = 0.0
    error_message: str | None = None


class ProjectSummary(BaseModel):
    """Summary project row returned by GET /api/v1/projects."""

    id: str
    name: str
    source_dir: str
    irc_standard: IrcStandardSetting
    detected_irc_standard: str | None = None
    terrain_class: TerrainClassType | None = None
    created_at: str
    updated_at: str
    file_count: int = 0
    latest_audit: AuditRunSummaryDTO | None = None
    severity_tally: SeverityTallyDTO = Field(default_factory=SeverityTallyDTO)


class ProjectsListResponse(BaseModel):
    """Response DTO for GET /api/v1/projects."""

    projects: list[ProjectSummary]


class ProjectDetail(BaseModel):
    """Detailed project overview returned by GET /api/v1/projects/{id}."""

    id: str
    name: str
    source_dir: str
    irc_standard: IrcStandardSetting
    detected_irc_standard: str | None = None
    terrain_class: TerrainClassType | None = None
    created_at: str
    updated_at: str
    manifest_counts: ManifestSummaryDTO
    latest_audit: AuditRunSummaryDTO | None = None
    severity_tally: SeverityTallyDTO


class ProjectIngestResponse(BaseModel):
    """Response DTO for POST /ingest-local and POST /ingest-upload."""

    project: ProjectDetail
    files: list[ManifestFileDTO]


class ManifestResponse(BaseModel):
    """Response DTO for GET /api/v1/projects/{id}/manifest."""

    project_id: str
    summary: ManifestSummaryDTO
    files: list[ManifestFileDTO]


class TriggerAuditRequest(BaseModel):
    """Request DTO for POST /api/v1/projects/{id}/audit."""

    force_reextract: bool = False
    enable_cad_tile_sniper: bool = True


class TriggerAuditResponse(BaseModel):
    """Response DTO for POST /api/v1/projects/{id}/audit."""

    audit_run_id: str
    status: AuditStatusType


class AuditStageEvent(BaseModel):
    """SSE event payload streamed by GET /api/v1/audits/{run_id}/stream."""

    stage: AuditStageType
    progress_pct: int
    message: str
    findings_count: int = 0


class ProvenanceSpanDTO(BaseModel):
    """Source provenance span returned in finding evidence queries."""

    id: str
    project_id: str
    file_id: str
    file_name: str | None = None
    location_ref: str
    page_num: int | None = None
    sheet_name: str | None = None
    cell_ref: str | None = None
    bbox_json: str | None = None
    raw_text: str
    numeric_value: float | None = None


class FindingDetailDTO(BaseModel):
    """Full finding detail returned in findings lists and officer review responses."""

    id: str
    audit_run_id: str
    project_id: str
    rule_id: str
    suite: SuiteType
    severity: SeverityType
    title: str
    chainage_m: float | None = None
    extracted_value_summary: str
    expected_rule_summary: str
    irc_clause_ref: str
    observation_text: str
    suggested_action: str
    provenance_ids: list[str]
    provenance_verified: bool
    review_status: ReviewStatusType
    officer_name: str | None = None
    officer_remark: str | None = None
    reviewed_at: str | None = None


class FindingsListResponse(BaseModel):
    """Paginated findings response DTO."""

    total: int
    items: list[FindingDetailDTO]


class FindingEvidenceResponse(BaseModel):
    """Source evidence response DTO for GET /api/v1/findings/{id}/evidence."""

    finding: FindingDetailDTO
    provenance: list[ProvenanceSpanDTO]
    crop_image_urls: list[str]
    excel_context_rows: list[list[str]]


class UpdateReviewRequest(BaseModel):
    """Officer disposition update DTO for PATCH /api/v1/findings/{id}/review."""

    review_status: ReviewStatusType
    officer_name: str = Field(..., min_length=1, max_length=120)
    officer_remark: str = ""


class CorridorPointDTO(BaseModel):
    """Single 3D centerline vertex for Corridor visualization."""

    x: float
    y: float
    z: float
    lat: float
    lon: float
    ele: float = 0.0
    chainage_m: float


class CorridorTcsSegmentDTO(BaseModel):
    """TCS pavement band overlay along corridor chainage."""

    id: str
    tcs_type: str
    start_ch_m: float
    end_ch_m: float
    length_m: float
    carriageway_width_m: float | None = None
    source_role: str


class CorridorPinDTO(BaseModel):
    """3D/2D anomaly pin mapped onto the KMZ centerline at finding chainage."""

    finding_id: str
    chainage_m: float
    severity: SeverityType
    suite: SuiteType
    rule_id: str
    title: str
    irc_clause_ref: str
    x: float
    y: float
    z: float
    lat: float
    lon: float


class CorridorResponse(BaseModel):
    """Response DTO for GET /api/v1/projects/{id}/corridor."""

    has_alignment: bool
    geodesic_length_m: float
    start_chainage_m: float = 0.0
    points: list[CorridorPointDTO]
    segments: list[list[CorridorPointDTO]] = Field(default_factory=list)
    tcs_segments: list[CorridorTcsSegmentDTO] = Field(default_factory=list)
    anomaly_pins: list[CorridorPinDTO] = Field(default_factory=list)


class BenchmarkRunRequest(BaseModel):
    """Request DTO for POST /api/v1/benchmarks/run."""

    project_id: str
    seed: int = 42


class BenchmarkCategoryBreakdownDTO(BaseModel):
    """Per-suite precision/recall/F1 statistics in an eval run."""

    suite: SuiteType
    injected: int
    detected: int
    false_positives: int
    precision: float
    recall: float
    f1: float


class BenchmarkMethodMetricsDTO(BaseModel):
    """Metrics summary for one verification method in baseline comparison."""

    name: str
    precision_score: float
    recall_score: float
    f1_score: float
    false_positive_rate: float
    citation_grounding_rate: float
    detected_faults: int = 0
    false_positives: int = 0
    missed_faults: int = 0
    model: str | None = None
    sample_size: int | None = None
    evaluation_scope: str | None = None
    methodology_note: str | None = None
    description: str | None = None


class BenchmarkBaselineComparisonDTO(BaseModel):
    """Comparative metrics: ChainageVerify vs Naive Single-Prompt LLM Baseline."""

    chainageverify: BenchmarkMethodMetricsDTO
    naive_llm_baseline: BenchmarkMethodMetricsDTO
    evaluation_scope: str | None = None
    methodology_note: str | None = None


class BenchmarkRunSummaryDTO(BaseModel):
    """Persisted fault-injection benchmark run record."""

    id: str
    project_id: str
    seed: int
    injected_faults: int
    negative_controls: int
    precision_score: float
    recall_score: float
    f1_score: float
    false_positive_rate: float
    citation_grounding_rate: float
    category_breakdown: dict[str, BenchmarkCategoryBreakdownDTO]
    baseline_comparison: BenchmarkBaselineComparisonDTO | None = None
    created_at: str


class BenchmarkRunListResponse(BaseModel):
    """Response DTO for GET /api/v1/benchmarks."""

    runs: list[BenchmarkRunSummaryDTO]


class BenchmarkTriggerResponse(BaseModel):
    """Response DTO for POST /api/v1/benchmarks/run."""

    benchmark_run_id: str


class ChatMessageDTO(BaseModel):
    """Single conversational turn sent to the verification assistant."""

    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    """Request DTO for POST /api/v1/chat."""

    message: str = Field(..., min_length=1, max_length=4000)
    project_id: str | None = None
    finding_id: str | None = None
    route_context: str | None = Field(default=None, max_length=200)
    history: list[ChatMessageDTO] = Field(default_factory=list, max_length=12)


class ChatResponse(BaseModel):
    """Response DTO for POST /api/v1/chat (omits internal model and filesystem metadata)."""

    reply: str
    suggested_prompts: list[str] = Field(default_factory=list)
    referenced_rule_ids: list[str] = Field(default_factory=list)
