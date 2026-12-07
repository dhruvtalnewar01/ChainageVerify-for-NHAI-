import type {
  AuditStageEvent,
  BenchmarkRunListResponse,
  BenchmarkRunRequest,
  BenchmarkTriggerResponse,
  ChatRequest,
  ChatResponse,
  CorridorResponse,
  ErrorEnvelope,
  ExportFormatType,
  FindingDetailDTO,
  FindingEvidenceResponse,
  FindingsListResponse,
  HealthResponse,
  IngestLocalRequest,
  IrcStandardSetting,
  ManifestResponse,
  PathCheckResponse,
  ProjectDetail,
  ProjectIngestResponse,
  ProjectsListResponse,
  ReviewStatusType,
  SeverityType,
  SuiteType,
  TriggerAuditRequest,
  TriggerAuditResponse,
  UpdateReviewRequest,
} from "./types";

function computeApiBaseUrl(): string {
  const configured = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").trim();
  if (configured) {
    return configured.replace(/\/+$/, "");
  }
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host !== "localhost" && host !== "127.0.0.1") {
      return "";
    }
  }
  return "http://127.0.0.1:8000";
}

export const API_BASE_URL = computeApiBaseUrl();

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {}
  ) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function resolveApiUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) {
    return path;
  }
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE_URL}${normalized}`;
}

export function resolveArtifactUrl(path: string): string {
  return resolveApiUrl(path);
}

async function parseErrorResponse(response: Response): Promise<ApiClientError> {
  if (response.status === 413) {
    return new ApiClientError(
      413,
      "FILE_TOO_LARGE",
      "Upload payload exceeded the cloud request size limit. Remove heavy Tier-4 CAD drawings (>4 MB) or run ChainageVerify locally for large DPR bundles.",
      {}
    );
  }
  const fallbackMessage =
    response.statusText || `Request failed with HTTP ${response.status}`;
  try {
    const body = (await response.json()) as Partial<ErrorEnvelope>;
    if (body && body.error && typeof body.error.message === "string") {
      return new ApiClientError(
        response.status,
        body.error.code || "HTTP_ERROR",
        body.error.message,
        body.error.details ?? {}
      );
    }
  } catch {
    // Response body is not JSON; fall through to generic status error
  }
  return new ApiClientError(response.status, "HTTP_ERROR", fallbackMessage, {});
}

async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const url = resolveApiUrl(path);
  const headers = new Headers(init.headers);
  if (
    init.body !== undefined &&
    !(init.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }

  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers,
      cache: "no-store",
    });
  } catch (err) {
    const reason =
      err instanceof Error ? err.message : "Network connection failed";
    const targetLabel =
      API_BASE_URL ||
      (typeof window !== "undefined" ? window.location.origin : "same-origin API");
    throw new ApiClientError(
      0,
      "NETWORK_UNREACHABLE",
      `Unable to reach verification server (${targetLabel}): ${reason}`
    );
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export async function fetchHealth(): Promise<HealthResponse> {
  return apiFetch<HealthResponse>("/api/v1/health");
}

export async function fetchProjects(): Promise<ProjectsListResponse> {
  return apiFetch<ProjectsListResponse>("/api/v1/projects");
}

export async function checkLocalPath(
  directory_path: string
): Promise<PathCheckResponse> {
  return apiFetch<PathCheckResponse>("/api/v1/projects/check-path", {
    method: "POST",
    body: JSON.stringify({ directory_path }),
  });
}

export async function ingestLocalDirectory(
  payload: IngestLocalRequest
): Promise<ProjectIngestResponse> {
  return apiFetch<ProjectIngestResponse>("/api/v1/projects/ingest-local", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function ingestUploadedFiles(params: {
  name: string;
  irc_standard: IrcStandardSetting;
  files: File[];
}): Promise<ProjectIngestResponse> {
  const formData = new FormData();
  formData.append("name", params.name);
  formData.append("irc_standard", params.irc_standard);
  for (const file of params.files) {
    formData.append("files", file, file.name);
  }
  return apiFetch<ProjectIngestResponse>("/api/v1/projects/ingest-upload", {
    method: "POST",
    body: formData,
  });
}

export async function fetchProjectDetail(
  projectId: string
): Promise<ProjectDetail> {
  return apiFetch<ProjectDetail>(
    `/api/v1/projects/${encodeURIComponent(projectId)}`
  );
}

export async function fetchProjectManifest(
  projectId: string
): Promise<ManifestResponse> {
  return apiFetch<ManifestResponse>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/manifest`
  );
}

export async function deleteProject(projectId: string): Promise<void> {
  return apiFetch<void>(`/api/v1/projects/${encodeURIComponent(projectId)}`, {
    method: "DELETE",
  });
}

export async function triggerAudit(
  projectId: string,
  payload: TriggerAuditRequest = {
    force_reextract: false,
    enable_cad_tile_sniper: true,
  }
): Promise<TriggerAuditResponse> {
  return apiFetch<TriggerAuditResponse>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/audit`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export interface FindingsFilterParams {
  severity?: SeverityType | "";
  suite?: SuiteType | "";
  review_status?: ReviewStatusType | "";
  provenance_verified?: "true" | "false" | "";
  q?: string;
  audit_run_id?: string;
  page?: number;
  page_size?: number;
}

export async function fetchProjectFindings(
  projectId: string,
  filters: FindingsFilterParams = {}
): Promise<FindingsListResponse> {
  const search = new URLSearchParams();
  if (filters.severity) search.set("severity", filters.severity);
  if (filters.suite) search.set("suite", filters.suite);
  if (filters.review_status) search.set("review_status", filters.review_status);
  if (filters.provenance_verified === "true") {
    search.set("provenance_verified", "true");
  } else if (filters.provenance_verified === "false") {
    search.set("provenance_verified", "false");
  }
  if (filters.q && filters.q.trim()) search.set("q", filters.q.trim());
  if (filters.audit_run_id) search.set("audit_run_id", filters.audit_run_id);
  if (filters.page !== undefined) search.set("page", String(filters.page));
  if (filters.page_size !== undefined) {
    search.set("page_size", String(filters.page_size));
  }

  const qs = search.toString();
  const suffix = qs ? `?${qs}` : "";
  return apiFetch<FindingsListResponse>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/findings${suffix}`
  );
}

export async function fetchFindingEvidence(
  findingId: string
): Promise<FindingEvidenceResponse> {
  return apiFetch<FindingEvidenceResponse>(
    `/api/v1/findings/${encodeURIComponent(findingId)}/evidence`
  );
}

export async function updateFindingReview(
  findingId: string,
  payload: UpdateReviewRequest
): Promise<FindingDetailDTO> {
  return apiFetch<FindingDetailDTO>(
    `/api/v1/findings/${encodeURIComponent(findingId)}/review`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    }
  );
}

export async function fetchProjectCorridor(
  projectId: string
): Promise<CorridorResponse> {
  return apiFetch<CorridorResponse>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/corridor`
  );
}

export function getExportUrl(
  projectId: string,
  format: ExportFormatType,
  includeUnverified = false
): string {
  const params = new URLSearchParams({
    format,
    include_unverified: includeUnverified ? "true" : "false",
  });
  return resolveApiUrl(
    `/api/v1/projects/${encodeURIComponent(projectId)}/export?${params.toString()}`
  );
}

export async function downloadScrutinyExport(
  projectId: string,
  format: ExportFormatType,
  includeUnverified = false
): Promise<void> {
  const url = getExportUrl(projectId, format, includeUnverified);
  let response: Response;
  try {
    response = await fetch(url, { method: "GET", cache: "no-store" });
  } catch (err) {
    const reason =
      err instanceof Error ? err.message : "Network connection failed";
    throw new ApiClientError(
      0,
      "NETWORK_UNREACHABLE",
      `Export download failed: ${reason}`
    );
  }
  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  const cd = response.headers.get("content-disposition") ?? "";
  const fnMatch = cd.match(/filename\*?=(?:UTF-8'')?"?([^";\r\n]+)"?/i);
  const downloadName =
    (fnMatch && fnMatch[1]?.trim()) ||
    `ChainageVerify_${projectId}_${format === "pdf" ? "Scrutiny_Report" : "Observation_Matrix"}.${format}`;

  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = downloadName;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(objectUrl);
}

export async function fetchBenchmarks(): Promise<BenchmarkRunListResponse> {
  return apiFetch<BenchmarkRunListResponse>("/api/v1/benchmarks");
}

export async function triggerBenchmarkRun(
  payload: BenchmarkRunRequest
): Promise<BenchmarkTriggerResponse> {
  return apiFetch<BenchmarkTriggerResponse>("/api/v1/benchmarks/run", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getBenchmarkExportUrl(
  runId: string,
  format: "json" | "csv"
): string {
  const params = new URLSearchParams({ format });
  return resolveApiUrl(
    `/api/v1/benchmarks/${encodeURIComponent(runId)}/export?${params.toString()}`
  );
}

export async function downloadBenchmarkExport(
  runId: string,
  format: "json" | "csv"
): Promise<void> {
  const url = getBenchmarkExportUrl(runId, format);
  let response: Response;
  try {
    response = await fetch(url, { method: "GET", cache: "no-store" });
  } catch (err) {
    const reason =
      err instanceof Error ? err.message : "Network connection failed";
    throw new ApiClientError(
      0,
      "NETWORK_UNREACHABLE",
      `Benchmark export failed: ${reason}`
    );
  }
  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = `chainageverify_benchmark_${runId}.${format}`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(objectUrl);
}

export function openAuditEventSource(
  runId: string,
  handlers: {
    onEvent: (event: AuditStageEvent) => void;
    onError?: (err: Event) => void;
  }
): () => void {
  const url = resolveApiUrl(`/api/v1/audits/${encodeURIComponent(runId)}/stream`);
  const source = new EventSource(url);

  source.onmessage = (messageEvent) => {
    if (!messageEvent.data) return;
    try {
      const parsed = JSON.parse(messageEvent.data) as AuditStageEvent;
      handlers.onEvent(parsed);
      if (parsed.stage === "COMPLETE" || parsed.stage === "FAILED") {
        source.close();
      }
    } catch {
      // Ignore malformed heartbeat lines
    }
  };

  source.onerror = (event) => {
    handlers.onError?.(event);
  };

  return () => {
    source.close();
  };
}

export async function sendVerificationChat(
  payload: ChatRequest
): Promise<ChatResponse> {
  return apiFetch<ChatResponse>("/api/v1/chat", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
