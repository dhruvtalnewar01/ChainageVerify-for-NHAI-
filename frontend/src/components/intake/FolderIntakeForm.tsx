"use client";

import {
  useRef,
  useState,
  useSyncExternalStore,
  type DragEvent,
  type FormEvent,
} from "react";
import {
  AlertCircle,
  CheckCircle2,
  FolderCheck,
  FolderInput,
  Loader2,
  Trash2,
  Upload,
} from "lucide-react";
import { ErrorBanner } from "@/components/layout/ErrorBanner";
import {
  checkLocalPath,
  ingestLocalDirectory,
  ingestUploadedFiles,
} from "@/lib/api";
import { formatBytesToMb } from "@/lib/format";
import type {
  IrcStandardSetting,
  PathCheckResponse,
  ProjectDetail,
} from "@/lib/types";

interface FolderIntakeFormProps {
  onProjectCreated: (project: ProjectDetail) => void;
}

type IntakeMode = "local" | "upload";

const ACCEPTED_EXT_LIST = [".pdf", ".xlsx", ".xlsm", ".kmz", ".kml", ".pptx"];
const NOOP_SUBSCRIBE = () => () => {};

function isSupportedFile(fileName: string): boolean {
  const low = fileName.toLowerCase();
  return ACCEPTED_EXT_LIST.some((ext) => low.endsWith(ext));
}

function sanitizeDirectoryPath(raw: string): string {
  let cleaned = raw.trim();
  while (
    (cleaned.startsWith('"') && cleaned.endsWith('"') && cleaned.length >= 2) ||
    (cleaned.startsWith("'") && cleaned.endsWith("'") && cleaned.length >= 2)
  ) {
    cleaned = cleaned.slice(1, -1).trim();
  }
  return cleaned;
}

export function FolderIntakeForm({ onProjectCreated }: FolderIntakeFormProps) {
  const isRemoteHost = useSyncExternalStore(
    NOOP_SUBSCRIBE,
    () =>
      typeof window !== "undefined" &&
      window.location.hostname !== "localhost" &&
      window.location.hostname !== "127.0.0.1",
    () => false
  );
  const [modeOverride, setMode] = useState<IntakeMode | null>(null);
  const mode: IntakeMode = modeOverride ?? (isRemoteHost ? "upload" : "local");
  const [projectName, setProjectName] = useState("");
  const [directoryPath, setDirectoryPath] = useState("");
  const [ircStandard, setIrcStandard] = useState<IrcStandardSetting>("AUTO");
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [isDragging, setIsDragging] = useState(false);

  const [fieldErrors, setFieldErrors] = useState<{
    name?: string;
    directoryPath?: string;
    files?: string;
  }>({});
  const [checkingPath, setCheckingPath] = useState(false);
  const [pathCheckResult, setPathCheckResult] =
    useState<PathCheckResponse | null>(null);
  const [pathCheckError, setPathCheckError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const appendFiles = (incoming: FileList | null) => {
    if (!incoming) return;
    const valid: File[] = [];
    const ignored: string[] = [];
    Array.from(incoming).forEach((f) => {
      if (isSupportedFile(f.name)) {
        valid.push(f);
      } else {
        ignored.push(f.name);
      }
    });

    if (ignored.length > 0) {
      setFieldErrors((prev) => ({
        ...prev,
        files: `Unsupported file format skipped: ${ignored.join(", ")}. Supported: .pdf, .xlsx, .xlsm, .kmz, .kml, .pptx.`,
      }));
    } else {
      setFieldErrors((prev) => ({ ...prev, files: undefined }));
    }

    if (valid.length > 0) {
      setSelectedFiles((prev) => {
        const existingKeys = new Set(prev.map((p) => `${p.name}:${p.size}`));
        const merged = [...prev];
        for (const f of valid) {
          const key = `${f.name}:${f.size}`;
          if (!existingKeys.has(key)) {
            merged.push(f);
          }
        }
        return merged;
      });
    }
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setIsDragging(false);
    appendFiles(event.dataTransfer.files);
  };

  const handleVerifyPath = async () => {
    const cleanedPath = sanitizeDirectoryPath(directoryPath);
    if (cleanedPath !== directoryPath) {
      setDirectoryPath(cleanedPath);
    }
    setPathCheckResult(null);
    setPathCheckError(null);

    if (!cleanedPath) {
      setFieldErrors((prev) => ({
        ...prev,
        directoryPath: "Local DPR folder path is required.",
      }));
      return;
    }

    setFieldErrors((prev) => ({ ...prev, directoryPath: undefined }));
    setCheckingPath(true);
    try {
      const result = await checkLocalPath(cleanedPath);
      setPathCheckResult(result);
    } catch (err) {
      setPathCheckError(
        err instanceof Error
          ? err.message
          : "Unable to verify local DPR directory path."
      );
    } finally {
      setCheckingPath(false);
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSubmitError(null);

    const cleanedPath = sanitizeDirectoryPath(directoryPath);
    if (mode === "local" && cleanedPath !== directoryPath) {
      setDirectoryPath(cleanedPath);
    }

    const nextErrors: typeof fieldErrors = {};
    if (!projectName.trim()) {
      nextErrors.name = "Project name is required.";
    }
    if (mode === "local" && !cleanedPath) {
      nextErrors.directoryPath = "Local DPR folder path is required.";
    }
    if (mode === "upload" && selectedFiles.length === 0) {
      nextErrors.files = "Select at least one supported DPR deliverable.";
    }

    setFieldErrors(nextErrors);
    if (nextErrors.name || nextErrors.directoryPath || nextErrors.files) {
      return;
    }

    setSubmitting(true);
    try {
      const result =
        mode === "local"
          ? await ingestLocalDirectory({
              name: projectName.trim(),
              directory_path: cleanedPath,
              irc_standard: ircStandard,
            })
          : await ingestUploadedFiles({
              name: projectName.trim(),
              irc_standard: ircStandard,
              files: selectedFiles,
            });
      setProjectName("");
      setDirectoryPath("");
      setSelectedFiles([]);
      setFieldErrors({});
      setPathCheckResult(null);
      setPathCheckError(null);
      onProjectCreated(result.project);
    } catch (err) {
      setSubmitError(err);
    } finally {
      setSubmitting(false);
    }
  };

  const pathValid = pathCheckResult
    ? (pathCheckResult.valid ?? pathCheckResult.exists ?? false)
    : false;
  const pathCount = pathCheckResult
    ? (pathCheckResult.file_count ?? pathCheckResult.supported_file_count ?? 0)
    : 0;
  const pathSizeBytes = pathCheckResult?.total_size_bytes ?? 0;
  const pathFeedbackText = pathCheckResult
    ? pathCheckResult.message && pathCheckResult.message.trim().length > 0
      ? pathCheckResult.message
      : pathValid
      ? `Valid DPR directory: ${pathCount} ${pathCount === 1 ? "file" : "files"} (${formatBytesToMb(pathSizeBytes)})`
      : "Directory path is invalid or contains no supported DPR files."
    : null;

  return (
    <section
      aria-labelledby="intake-heading"
      className="liquid-glass-section liquid-hover-panel rounded-2xl p-5 sm:p-8"
    >
      <div className="flex flex-col gap-4 border-b border-[#5F7F98]/25 pb-5 lg:flex-row lg:items-center lg:justify-between">
        <div className="min-w-0 flex-1 space-y-1">
          <h2 id="intake-heading" className="text-prism-title text-2xl font-bold">
            DPR Package Intake
          </h2>
          <p className="text-base font-medium text-[#2E4F6B]">
            Register a local directory for large CAD bundles or upload DPR
            schedules, workbooks, and alignment files directly.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="DPR ingestion mode"
          className="liquid-glass-pill grid w-full shrink-0 grid-cols-2 gap-1.5 rounded-xl p-1.5 sm:inline-flex sm:w-auto sm:flex-row sm:flex-nowrap sm:items-center lg:self-center"
        >
          <button
            type="button"
            role="tab"
            aria-selected={mode === "local"}
            data-testid="intake-mode-local"
            onClick={() => {
              setMode("local");
              setSubmitError(null);
            }}
            className={`liquid-hover-btn inline-flex min-h-[44px] shrink-0 items-center justify-center gap-2 rounded-lg px-2.5 text-sm font-semibold sm:whitespace-nowrap sm:px-4 sm:text-base ${
              mode === "local"
                ? "liquid-glass-btn-primary text-[#F5F9FB]"
                : "text-[#08131F] hover:bg-white/80 hover:text-[#16314A]"
            }`}
          >
            <FolderInput
              className="hidden h-4 w-4 shrink-0 sm:inline-block"
              strokeWidth={1.8}
              aria-hidden="true"
            />
            <span>Local Directory Path</span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={mode === "upload"}
            data-testid="intake-mode-upload"
            onClick={() => {
              setMode("upload");
              setSubmitError(null);
            }}
            className={`liquid-hover-btn inline-flex min-h-[44px] shrink-0 items-center justify-center gap-2 rounded-lg px-2.5 text-sm font-semibold sm:whitespace-nowrap sm:px-4 sm:text-base ${
              mode === "upload"
                ? "liquid-glass-btn-primary text-[#F5F9FB]"
                : "text-[#08131F] hover:bg-white/80 hover:text-[#16314A]"
            }`}
          >
            <Upload
              className="hidden h-4 w-4 shrink-0 sm:inline-block"
              strokeWidth={2}
              aria-hidden="true"
            />
            <span>Direct File Upload</span>
          </button>
        </div>
      </div>

      <form onSubmit={handleSubmit} className="mt-6 space-y-6" noValidate>
        {submitError ? (
          <ErrorBanner error={submitError} title="Package Ingestion Failed" />
        ) : null}

        <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
          <div className="space-y-1.5">
            <label
              htmlFor="project-name-input"
              className="block text-base font-semibold text-[#08131F]"
            >
              Project Name
            </label>
            <input
              id="project-name-input"
              name="project_name"
              type="text"
              value={projectName}
              onChange={(e) => {
                setProjectName(e.target.value);
                if (fieldErrors.name) {
                  setFieldErrors((prev) => ({ ...prev, name: undefined }));
                }
              }}
              placeholder="Project name"
              aria-invalid={Boolean(fieldErrors.name)}
              aria-describedby={fieldErrors.name ? "project-name-error" : undefined}
              className="input liquid-glass-input w-full px-3.5 text-base font-medium text-[#08131F]"
            />
            {fieldErrors.name ? (
              <p id="project-name-error" className="text-sm font-semibold text-[#991B1B]">
                {fieldErrors.name}
              </p>
            ) : null}
          </div>

          <div className="min-w-0 space-y-1.5">
            <label
              htmlFor="irc-standard-select"
              className="block text-base font-semibold text-[#08131F]"
            >
              Governing IRC Standard
            </label>
            <select
              id="irc-standard-select"
              name="irc_standard"
              value={ircStandard}
              onChange={(e) => setIrcStandard(e.target.value as IrcStandardSetting)}
              className="select liquid-glass-input w-full px-3.5 text-base font-medium text-[#08131F]"
            >
              <option value="AUTO">Auto-Detect from Schedule D</option>
              <option value="IRC_SP_73_2018">
                IRC:SP:73-2018 (2-Lane with Paved Shoulders)
              </option>
              <option value="IRC_SP_84_2019">
                IRC:SP:84-2019 (4-Lane Highway)
              </option>
            </select>
          </div>
        </div>

        {mode === "local" ? (
          <div className="space-y-2">
            <label
              htmlFor="directory-path-input"
              className="block text-base font-semibold text-[#08131F]"
            >
              Local DPR Directory Path
            </label>
            <div className="flex flex-col gap-2.5 sm:flex-row sm:items-stretch">
              <input
                id="directory-path-input"
                name="directory_path"
                type="text"
                value={directoryPath}
                onChange={(e) => {
                  setDirectoryPath(e.target.value);
                  setPathCheckResult(null);
                  setPathCheckError(null);
                  if (fieldErrors.directoryPath) {
                    setFieldErrors((prev) => ({
                      ...prev,
                      directoryPath: undefined,
                    }));
                  }
                }}
                onBlur={() => {
                  const cleaned = sanitizeDirectoryPath(directoryPath);
                  if (cleaned !== directoryPath) {
                    setDirectoryPath(cleaned);
                  }
                }}
                placeholder="Enter or paste local DPR folder path"
                aria-invalid={Boolean(fieldErrors.directoryPath || pathCheckError)}
                aria-describedby={
                  fieldErrors.directoryPath
                    ? "directory-path-error"
                    : "directory-path-help"
                }
                className="input liquid-glass-input tabular-mono min-w-0 flex-1 px-3.5 text-base font-medium text-[#08131F]"
              />
              <button
                type="button"
                onClick={() => void handleVerifyPath()}
                disabled={checkingPath || submitting}
                data-testid="verify-path-btn"
                className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] shrink-0 whitespace-nowrap px-4 text-base font-semibold text-[#08131F] disabled:opacity-60"
              >
                {checkingPath ? (
                  <>
                    <Loader2
                      className="h-4 w-4 animate-spin text-[#16314A]"
                      strokeWidth={1.8}
                      aria-hidden="true"
                    />
                    <span>Verifying...</span>
                  </>
                ) : (
                  <>
                    <FolderCheck
                      className="h-4 w-4 text-[#2E4F6B]"
                      strokeWidth={1.8}
                      aria-hidden="true"
                    />
                    <span>Verify Path</span>
                  </>
                )}
              </button>
            </div>
            <p id="directory-path-help" className="text-sm font-medium text-[#2E4F6B]">
              Profiles .pdf, .xlsx, .xlsm, .kmz, .kml, and .pptx deliverables locally without storing your private path on screen.
            </p>
            {fieldErrors.directoryPath ? (
              <p
                id="directory-path-error"
                className="text-sm font-semibold text-[#991B1B]"
              >
                {fieldErrors.directoryPath}
              </p>
            ) : pathCheckError ? (
              <div
                role="status"
                data-testid="path-check-feedback"
                className="liquid-glass-pill flex items-start gap-2 rounded-xl border border-[#E5B4B8] bg-[#FDF2F2]/92 px-3.5 py-2.5 text-sm font-semibold text-[#991B1B]"
              >
                <AlertCircle
                  className="mt-0.5 h-4 w-4 shrink-0"
                  strokeWidth={1.8}
                  aria-hidden="true"
                />
                <span>{pathCheckError}</span>
              </div>
            ) : pathFeedbackText ? (
              <div
                role="status"
                data-testid="path-check-feedback"
                className={`liquid-glass-pill flex items-start gap-2 rounded-xl border px-3.5 py-2.5 text-sm font-semibold ${
                  pathValid
                    ? "border-[#9FD2BF] bg-[#EDF7F3]/92 text-[#16654A]"
                    : "border-[#E5B4B8] bg-[#FDF2F2]/92 text-[#991B1B]"
                }`}
              >
                {pathValid ? (
                  <CheckCircle2
                    className="mt-0.5 h-4 w-4 shrink-0"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                ) : (
                  <AlertCircle
                    className="mt-0.5 h-4 w-4 shrink-0"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                )}
                <span>{pathFeedbackText}</span>
              </div>
            ) : null}
          </div>
        ) : (
          <div className="space-y-3">
            <label
              htmlFor="dpr-file-upload"
              className="block text-base font-semibold text-[#08131F]"
            >
              Deliverable Files (.pdf, .xlsx, .xlsm, .kmz, .kml, .pptx)
            </label>

            <div
              onDragOver={(e) => {
                e.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={handleDrop}
              className={`liquid-glass-card liquid-hover-pop flex flex-col items-start justify-between gap-4 rounded-2xl border-2 border-dashed p-6 sm:flex-row sm:items-center ${
                isDragging
                  ? "border-[#16314A] bg-white/95"
                  : "border-[#5F7F98]/55"
              }`}
            >
              <div className="space-y-1">
                <p className="text-base font-bold text-[#08131F]">
                  Drop DPR files here or browse from workstation
                </p>
                <p className="text-sm font-medium text-[#2E4F6B]">
                  Supports Technical Schedules, TCS PDFs, Curve Reports, BOQ
                  workbooks, KMZ alignments, and Appraisal Decks.
                </p>
              </div>
              <input
                ref={fileInputRef}
                id="dpr-file-upload"
                type="file"
                multiple
                accept={ACCEPTED_EXT_LIST.join(",")}
                onChange={(e) => appendFiles(e.target.files)}
                className="sr-only"
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] shrink-0 px-4 text-base font-semibold text-[#08131F]"
              >
                <Upload className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
                <span>Select Files</span>
              </button>
            </div>

            {fieldErrors.files ? (
              <p className="text-sm font-semibold text-[#991B1B]">
                {fieldErrors.files}
              </p>
            ) : null}

            {selectedFiles.length > 0 ? (
              <div className="liquid-glass-card overflow-hidden rounded-xl">
                <div className="border-b border-[#5F7F98]/25 bg-gradient-to-r from-white/90 via-[#F4F8FA]/85 to-[#E8EFF3]/80 px-4 py-2.5 text-xs font-bold uppercase tracking-wider text-[#08131F]">
                  Selected Deliverables ({selectedFiles.length})
                </div>
                <ul className="divide-y divide-[#A9BDC9]/35">
                  {selectedFiles.map((file) => (
                    <li
                      key={`${file.name}-${file.size}`}
                      className="flex items-center justify-between gap-3 px-4 py-2.5"
                    >
                      <div className="min-w-0">
                        <p className="truncate text-base font-semibold text-[#08131F]">
                          {file.name}
                        </p>
                        <p className="tabular-mono text-sm font-medium text-[#2E4F6B]">
                          {formatBytesToMb(file.size)}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() =>
                          setSelectedFiles((prev) =>
                            prev.filter(
                              (f) => !(f.name === file.name && f.size === file.size)
                            )
                          )
                        }
                        aria-label={`Remove ${file.name}`}
                        className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] border-[#E5B4B8] px-3 text-sm font-semibold text-[#991B1B]"
                      >
                        <Trash2 className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                        <span>Remove</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-4 border-t border-[#5F7F98]/25 pt-5">
          <p className="text-sm font-medium text-[#2E4F6B]">
            SHA-256 checksums and document text-density metrics are verified locally upon
            intake.
          </p>
          <button
            type="submit"
            disabled={submitting}
            className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] px-6 text-base font-semibold text-[#F5F9FB] disabled:opacity-60"
          >
            {submitting ? (
              <>
                <Loader2
                  className="h-4 w-4 animate-spin"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <span>Profiling DPR Package...</span>
              </>
            ) : (
              <span>Ingest DPR Package</span>
            )}
          </button>
        </div>
      </form>
    </section>
  );
}
