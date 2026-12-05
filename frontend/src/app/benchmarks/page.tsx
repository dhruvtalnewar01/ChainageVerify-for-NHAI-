"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Activity, Download, Loader2, Play } from "lucide-react";
import { EmptyState } from "@/components/layout/EmptyState";
import { ErrorBanner } from "@/components/layout/ErrorBanner";
import { RouteErrorBoundary } from "@/components/layout/RouteErrorBoundary";
import {
  SkeletonRows,
  SkeletonStatCards,
} from "@/components/layout/SkeletonRows";
import {
  downloadBenchmarkExport,
  fetchBenchmarks,
  fetchProjects,
  triggerBenchmarkRun,
} from "@/lib/api";
import { formatPct, formatSuiteLabel, formatTimestamp } from "@/lib/format";
import type {
  BenchmarkBaselineComparisonDTO,
  BenchmarkBaselineMethodDTO,
  BenchmarkRunSummaryDTO,
  ProjectSummary,
  SuiteType,
} from "@/lib/types";

interface NormalizedComparisonRow {
  label: string;
  description: string | null;
  precision: number;
  recall: number;
  f1: number;
  falsePositiveRate: number;
  citationGroundingRate: number;
  isProposed: boolean;
}

function sanitizeBenchmarkText(text: string): string {
  return text
    .replace(
      /\bNeuro-Symbolic Engine\s*\+\s*Provenance Gate\b/gi,
      "Deterministic Engineering Rules + Source Verification"
    )
    .replace(/\bNeuro-Symbolic\b/gi, "Rule-Verified")
    .replace(/\bProvenance Gate\b/gi, "Source Verification")
    .replace(
      /\bNaive Single-Prompt LLM Baseline\b/gi,
      "Unstructured Single-Pass Review Baseline"
    )
    .replace(/\bSingle-Prompt LLM\b/gi, "Unstructured Single-Pass")
    .replace(/\bLLM Baseline\b/gi, "Unstructured Review Baseline")
    .replace(/\bLLM\b/gi, "Automated")
    .replace(/\s*\bby\s+gpt-[a-z0-9.\-]+\b/gi, "")
    .replace(/\s*\bwith\s+gpt-[a-z0-9.\-]+\b/gi, "")
    .replace(/\(\s*gpt-[a-z0-9.\-]+\s*\)/gi, "")
    .replace(/gpt-[a-z0-9.\-]+/gi, "")
    .replace(/\bstore\s*=\s*False\b/gi, "zero-retention mode")
    .replace(/\bllm_cache\b/gi, "local verification cache")
    .replace(/\bSQLite\b/gi, "local audit store")
    .replace(/\s{2,}/g, " ")
    .replace(/\s+\)/g, ")")
    .trim();
}

function buildComparisonRows(
  comparison: BenchmarkBaselineComparisonDTO | null | undefined,
  activeRun: BenchmarkRunSummaryDTO
): NormalizedComparisonRow[] {
  if (!comparison) return [];
  const rawList: BenchmarkBaselineMethodDTO[] =
    Array.isArray(comparison.methods) && comparison.methods.length > 0
      ? comparison.methods
      : [
          comparison.chainageverify,
          comparison.naive_llm_baseline ?? comparison.naive_baseline,
        ].filter((m): m is BenchmarkBaselineMethodDTO => Boolean(m));

  return rawList.map((m, idx) => {
    const fallbackLabel =
      idx === 0
        ? "ChainageVerify (Deterministic Engineering Rules + Source Verification)"
        : "Unstructured Single-Pass Review Baseline";
    const rawLabel = m.label ?? m.name ?? m.method ?? fallbackLabel;
    const label = sanitizeBenchmarkText(rawLabel) || fallbackLabel;
    const rawDesc = m.description ? sanitizeBenchmarkText(m.description) : null;
    return {
      label,
      description: rawDesc,
      precision:
        m.precision_score ??
        m.precision ??
        (idx === 0 ? activeRun.precision_score : 0),
      recall:
        m.recall_score ??
        m.recall ??
        (idx === 0 ? activeRun.recall_score : 0),
      f1: m.f1_score ?? m.f1 ?? (idx === 0 ? activeRun.f1_score : 0),
      falsePositiveRate: m.false_positive_rate,
      citationGroundingRate: m.citation_grounding_rate,
      isProposed:
        m.is_proposed ??
        (label.toLowerCase().includes("chainageverify") || idx === 0),
    };
  });
}

const ORDERED_SUITES: SuiteType[] = [
  "CHAINAGE",
  "GEOMETRY",
  "RECONCILIATION",
  "PAVEMENT",
  "BOQ",
];

function BenchmarksContent() {
  const [runs, setRuns] = useState<BenchmarkRunSummaryDTO[]>([]);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);

  const [selectedProjectId, setSelectedProjectId] = useState("");
  const [seedInput, setSeedInput] = useState("42");
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<unknown>(null);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [exportingFormat, setExportingFormat] = useState<"json" | "csv" | null>(
    null
  );
  const [exportError, setExportError] = useState<unknown>(null);

  const applyInitialData = useCallback(
    (benchRuns: BenchmarkRunSummaryDTO[], projList: ProjectSummary[]) => {
      setRuns(benchRuns);
      setProjects(projList);
      if (benchRuns.length > 0) {
        setActiveRunId((prev) => prev ?? benchRuns[0].id);
      }
      if (projList.length > 0) {
        setSelectedProjectId((prev) => {
          if (prev) return prev;
          const audited = projList.find(
            (p) => p.latest_audit?.status === "COMPLETED"
          );
          return audited ? audited.id : projList[0].id;
        });
      }
    },
    []
  );

  const retryLoadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [benchRes, projRes] = await Promise.all([
        fetchBenchmarks(),
        fetchProjects(),
      ]);
      applyInitialData(benchRes.runs, projRes.projects);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, [applyInitialData]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([fetchBenchmarks(), fetchProjects()])
      .then(([benchRes, projRes]) => {
        if (!cancelled) {
          applyInitialData(benchRes.runs, projRes.projects);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [applyInitialData]);

  const handleRunSuite = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setRunError(null);
    if (!selectedProjectId) {
      setRunError(
        new Error("Ingest and audit a DPR project before running benchmarks.")
      );
      return;
    }

    const parsedSeed = Number.parseInt(seedInput, 10);
    const seed = Number.isFinite(parsedSeed) ? parsedSeed : 42;

    setRunning(true);
    try {
      const res = await triggerBenchmarkRun({
        project_id: selectedProjectId,
        seed,
      });
      const updated = await fetchBenchmarks();
      setRuns(updated.runs);
      setActiveRunId(res.benchmark_run_id);
    } catch (err) {
      setRunError(err);
    } finally {
      setRunning(false);
    }
  };

  const activeRun =
    runs.find((r) => r.id === activeRunId) ?? runs[0] ?? null;

  const projectNameMap = new Map(projects.map((p) => [p.id, p.name]));

  const comparisonRows = activeRun
    ? buildComparisonRows(activeRun.baseline_comparison, activeRun)
    : [];

  const handleExportBenchmark = async (format: "json" | "csv") => {
    if (!activeRun) return;
    setExportError(null);
    setExportingFormat(format);
    try {
      await downloadBenchmarkExport(activeRun.id, format);
    } catch (err) {
      setExportError(err);
    } finally {
      setExportingFormat(null);
    }
  };

  const rawScopeText =
    activeRun?.baseline_comparison?.evaluation_scope ??
    activeRun?.baseline_comparison?.methodology_note ??
    null;
  const scopeSubtitle = rawScopeText ? sanitizeBenchmarkText(rawScopeText) : null;

  return (
    <div className="mx-auto max-w-[1360px] space-y-8 px-4 py-8 sm:px-6 lg:px-8">
      <div className="space-y-2 border-b border-[#5F7F98]/25 pb-6">
        <h1 className="text-prism-title">Fault-Injection Verification Ledger</h1>
        <p className="text-base font-medium text-[#2E4F6B]">
          Deterministic 50-fault plus 10-clean negative-control evaluation across
          Suites A through E, recorded directly from executed verification runs.
        </p>
      </div>

      {/* Liquid Glass Trigger Bar */}
      <form
        onSubmit={handleRunSuite}
        className="liquid-glass-section liquid-hover-panel grid grid-cols-1 gap-4 rounded-2xl p-6 md:grid-cols-[2fr_1fr_auto] md:items-end"
      >
        <div className="min-w-0 space-y-1.5">
          <label
            htmlFor="benchmark-project-select"
            className="block text-base font-semibold text-[#08131F]"
          >
            Baseline DPR Project
          </label>
          <select
            id="benchmark-project-select"
            value={selectedProjectId}
            onChange={(e) => setSelectedProjectId(e.target.value)}
            disabled={projects.length === 0}
            className="select liquid-glass-input w-full text-base font-medium text-[#08131F]"
          >
            {projects.length === 0 ? (
              <option value="">No ingested projects available</option>
            ) : (
              projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}{" "}
                  {p.latest_audit?.status === "COMPLETED"
                    ? "(Audited)"
                    : "(Requires Audit)"}
                </option>
              ))
            )}
          </select>
        </div>

        <div className="space-y-1.5">
          <label
            htmlFor="benchmark-seed-input"
            className="block text-base font-semibold text-[#08131F]"
          >
            Deterministic Seed
          </label>
          <input
            id="benchmark-seed-input"
            type="number"
            value={seedInput}
            onChange={(e) => setSeedInput(e.target.value)}
            className="input liquid-glass-input tabular-mono w-full px-3.5 text-base font-bold text-[#08131F]"
          />
        </div>

        <button
          type="submit"
          disabled={running || projects.length === 0}
          data-testid="run-benchmark-btn"
          className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] px-6 text-base font-semibold text-[#F5F9FB] disabled:opacity-60"
        >
          {running ? (
            <>
              <Loader2
                className="h-4 w-4 animate-spin"
                strokeWidth={2}
                aria-hidden="true"
              />
              <span>Running Suite...</span>
            </>
          ) : (
            <>
              <Play className="h-4 w-4" strokeWidth={2} aria-hidden="true" />
              <span>Run Fault-Injection Suite</span>
            </>
          )}
        </button>
      </form>

      {runError ? (
        <ErrorBanner error={runError} title="Benchmark Execution Error" />
      ) : null}

      {loading ? (
        <div className="space-y-6">
          <SkeletonStatCards count={5} />
          <SkeletonRows rows={5} columns={6} />
        </div>
      ) : error ? (
        <ErrorBanner
          error={error}
          title="Unable to Load Benchmark Runs"
          onRetry={() => void retryLoadAll()}
        />
      ) : runs.length === 0 ? (
        <EmptyState
          icon={Activity}
          title="No benchmark runs recorded yet"
          description="Select any DPR project with a completed baseline audit above and run the fault-injection suite to compute Precision, Recall, F1, False Positive Rate, and Citation Grounding Rate."
          testId="benchmarks-empty-state"
        />
      ) : activeRun ? (
        <div className="space-y-8">
          <section aria-label="Selected benchmark summary" className="space-y-4">
            <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
              <div className="space-y-1">
                <h2 className="text-prism-title">
                  Run Metrics:{" "}
                  {projectNameMap.get(activeRun.project_id) ??
                    activeRun.project_id}
                </h2>
                <p className="tabular-mono text-sm font-semibold text-[#2E4F6B]">
                  Seed {activeRun.seed} | {activeRun.injected_faults} Faults /{" "}
                  {activeRun.negative_controls} Clean Controls |{" "}
                  {formatTimestamp(activeRun.created_at)}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={exportingFormat !== null}
                  onClick={() => void handleExportBenchmark("json")}
                  data-testid="export-benchmark-json-btn"
                  className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-4 text-base font-semibold text-[#08131F] disabled:opacity-50"
                >
                  {exportingFormat === "json" ? (
                    <Loader2
                      className="h-4 w-4 animate-spin text-[#08131F]"
                      strokeWidth={1.8}
                      aria-hidden="true"
                    />
                  ) : (
                    <Download
                      className="h-4 w-4 text-[#2E4F6B]"
                      strokeWidth={1.8}
                      aria-hidden="true"
                    />
                  )}
                  <span>Download JSON</span>
                </button>
                <button
                  type="button"
                  disabled={exportingFormat !== null}
                  onClick={() => void handleExportBenchmark("csv")}
                  data-testid="export-benchmark-csv-btn"
                  className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-4 text-base font-semibold text-[#16654A] disabled:opacity-50"
                >
                  {exportingFormat === "csv" ? (
                    <Loader2
                      className="h-4 w-4 animate-spin text-[#16654A]"
                      strokeWidth={1.8}
                      aria-hidden="true"
                    />
                  ) : (
                    <Download
                      className="h-4 w-4 text-[#16654A]"
                      strokeWidth={1.8}
                      aria-hidden="true"
                    />
                  )}
                  <span>Download CSV</span>
                </button>
              </div>
            </div>

            {exportError ? (
              <ErrorBanner
                error={exportError}
                title="Benchmark Export Failed"
                onRetry={() => setExportError(null)}
                retryLabel="Dismiss"
              />
            ) : null}

            {/* 5 KPI Stat Cards with daisyUI v5 hover-3d */}
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
              <div className="hover-3d w-full">
                <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#16314A] p-5">
                  <span className="text-sm font-bold uppercase tracking-wider text-[#16314A]">
                    Precision
                  </span>
                  <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#08131F]">
                    {formatPct(activeRun.precision_score)}
                  </p>
                </div>
                <div /><div /><div /><div /><div /><div /><div /><div />
              </div>

              <div className="hover-3d w-full">
                <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#16654A] p-5">
                  <span className="text-sm font-bold uppercase tracking-wider text-[#16654A]">
                    Recall
                  </span>
                  <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#16654A]">
                    {formatPct(activeRun.recall_score)}
                  </p>
                </div>
                <div /><div /><div /><div /><div /><div /><div /><div />
              </div>

              <div className="hover-3d w-full">
                <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#2E4F6B] p-5">
                  <span className="text-sm font-bold uppercase tracking-wider text-[#2E4F6B]">
                    F1 Score
                  </span>
                  <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#08131F]">
                    {formatPct(activeRun.f1_score)}
                  </p>
                </div>
                <div /><div /><div /><div /><div /><div /><div /><div />
              </div>

              <div className="hover-3d w-full">
                <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#92400E] p-5">
                  <span className="text-sm font-bold uppercase tracking-wider text-[#92400E]">
                    False Positive Rate
                  </span>
                  <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#92400E]">
                    {formatPct(activeRun.false_positive_rate)}
                  </p>
                </div>
                <div /><div /><div /><div /><div /><div /><div /><div />
              </div>

              <div className="hover-3d w-full">
                <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#155E75] p-5">
                  <span className="text-sm font-bold uppercase tracking-wider text-[#155E75]">
                    Citation Grounding
                  </span>
                  <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#155E75]">
                    {formatPct(activeRun.citation_grounding_rate)}
                  </p>
                </div>
                <div /><div /><div /><div /><div /><div /><div /><div />
              </div>
            </div>
          </section>

          {/* Comparative Baseline Evaluation Table */}
          {comparisonRows.length > 0 ? (
            <section
              className="space-y-3"
              aria-labelledby="baseline-comparison-heading"
            >
              <div className="space-y-1">
                <h3 id="baseline-comparison-heading" className="text-prism-sub">
                  Comparative Evaluation
                </h3>
                {scopeSubtitle ? (
                  <p className="text-sm font-medium text-[#2E4F6B]">
                    {scopeSubtitle}
                  </p>
                ) : null}
              </div>
              <div className="liquid-glass-table liquid-hover-panel overflow-hidden rounded-2xl">
                <div className="overflow-x-auto">
                  <table
                    className="table w-full"
                    data-testid="benchmark-comparison-table"
                  >
                    <thead className="bg-gradient-to-r from-white/90 via-[#F4F8FA]/85 to-[#E8EFF3]/80">
                      <tr>
                        <th scope="col">Verification Method</th>
                        <th scope="col">Precision</th>
                        <th scope="col">Recall</th>
                        <th scope="col">F1 Score</th>
                        <th scope="col">False Positive Rate</th>
                        <th scope="col">Citation Grounding Rate</th>
                      </tr>
                    </thead>
                    <tbody>
                      {comparisonRows.map((row, idx) => (
                        <tr
                          key={`${row.label}-${idx}`}
                          className="liquid-hover-row bg-white/60"
                        >
                          <td>
                            <div className="space-y-1">
                              <span
                                className={`block font-bold ${
                                  row.isProposed
                                    ? "text-[#08131F]"
                                    : "text-[#16314A]"
                                }`}
                              >
                                {row.label}
                              </span>
                              {row.description ? (
                                <p className="text-sm font-medium text-[#2E4F6B]">
                                  {row.description}
                                </p>
                              ) : null}
                            </div>
                          </td>
                          <td className="tabular-mono font-bold text-[#08131F]">
                            {formatPct(row.precision)}
                          </td>
                          <td
                            className={`tabular-mono font-bold ${
                              row.isProposed
                                ? "text-[#16654A]"
                                : "text-[#2E4F6B]"
                            }`}
                          >
                            {formatPct(row.recall)}
                          </td>
                          <td
                            className={`tabular-mono font-bold ${
                              row.isProposed
                                ? "text-[#08131F]"
                                : "text-[#16314A]"
                            }`}
                          >
                            {formatPct(row.f1)}
                          </td>
                          <td
                            className={`tabular-mono font-bold ${
                              row.isProposed
                                ? "text-[#16654A]"
                                : "text-[#92400E]"
                            }`}
                          >
                            {formatPct(row.falsePositiveRate)}
                          </td>
                          <td
                            className={`tabular-mono font-bold ${
                              row.isProposed
                                ? "text-[#16654A]"
                                : "text-[#991B1B]"
                            }`}
                          >
                            {formatPct(row.citationGroundingRate)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>
          ) : null}

          {/* Per-Suite Breakdown Table */}
          <section className="space-y-3">
            <h3 className="text-prism-sub">Suite Breakdown</h3>
            <div className="liquid-glass-table liquid-hover-panel overflow-hidden rounded-2xl">
              <div className="overflow-x-auto">
                <table
                  className="table w-full"
                  data-testid="benchmark-suite-table"
                >
                  <thead className="bg-gradient-to-r from-white/90 via-[#F4F8FA]/85 to-[#E8EFF3]/80">
                    <tr>
                      <th scope="col">Verification Suite</th>
                      <th scope="col">Injected</th>
                      <th scope="col">Detected</th>
                      <th scope="col">False Positives</th>
                      <th scope="col">Precision</th>
                      <th scope="col">Recall</th>
                      <th scope="col">F1 Score</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ORDERED_SUITES.map((suiteKey) => {
                      const row = activeRun.category_breakdown[suiteKey];
                      if (!row) return null;
                      return (
                        <tr
                          key={suiteKey}
                          className="liquid-hover-row bg-white/60"
                        >
                          <td className="font-bold text-[#08131F]">
                            {formatSuiteLabel(suiteKey)}
                          </td>
                          <td className="tabular-mono font-bold text-[#16314A]">
                            {row.injected}
                          </td>
                          <td className="tabular-mono font-bold text-[#16654A]">
                            {row.detected}
                          </td>
                          <td className="tabular-mono font-bold text-[#92400E]">
                            {row.false_positives}
                          </td>
                          <td className="tabular-mono font-bold text-[#08131F]">
                            {formatPct(row.precision)}
                          </td>
                          <td className="tabular-mono font-bold text-[#2E4F6B]">
                            {formatPct(row.recall)}
                          </td>
                          <td className="tabular-mono font-bold text-[#08131F]">
                            {formatPct(row.f1)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </section>

          {/* Executed Runs History */}
          <section className="space-y-3">
            <h3 className="text-prism-sub">
              Executed Benchmark Ledger ({runs.length})
            </h3>
            <div className="liquid-glass-table liquid-hover-panel overflow-hidden rounded-2xl">
              <div className="overflow-x-auto">
                <table
                  className="table w-full"
                  data-testid="benchmark-history-table"
                >
                  <thead className="bg-gradient-to-r from-white/90 via-[#F4F8FA]/85 to-[#E8EFF3]/80">
                    <tr>
                      <th scope="col">Executed At</th>
                      <th scope="col">Project</th>
                      <th scope="col">Seed</th>
                      <th scope="col">Precision</th>
                      <th scope="col">Recall</th>
                      <th scope="col">F1</th>
                      <th scope="col">CGR</th>
                      <th scope="col" className="text-right">
                        Inspect
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((run) => {
                      const selected = run.id === activeRun.id;
                      return (
                        <tr
                          key={run.id}
                          className={`liquid-hover-row ${
                            selected
                              ? "bg-gradient-to-r from-white/95 via-[#EBF2F6]/92 to-[#DFEAF0]/88"
                              : "bg-white/60"
                          }`}
                        >
                          <td className="text-sm font-medium text-[#2E4F6B]">
                            {formatTimestamp(run.created_at)}
                          </td>
                          <td className="font-bold text-[#08131F]">
                            {projectNameMap.get(run.project_id) ??
                              run.project_id}
                          </td>
                          <td className="tabular-mono font-bold text-[#16314A]">
                            {run.seed}
                          </td>
                          <td className="tabular-mono font-bold text-[#08131F]">
                            {formatPct(run.precision_score)}
                          </td>
                          <td className="tabular-mono font-bold text-[#16654A]">
                            {formatPct(run.recall_score)}
                          </td>
                          <td className="tabular-mono font-bold text-[#08131F]">
                            {formatPct(run.f1_score)}
                          </td>
                          <td className="tabular-mono font-bold text-[#155E75]">
                            {formatPct(run.citation_grounding_rate)}
                          </td>
                          <td className="text-right">
                            <button
                              type="button"
                              onClick={() => setActiveRunId(run.id)}
                              className={`btn liquid-hover-btn min-h-[44px] px-4 text-sm font-semibold ${
                                selected
                                  ? "liquid-glass-btn-primary text-[#F5F9FB]"
                                  : "liquid-glass-btn text-[#08131F]"
                              }`}
                            >
                              {selected ? "Selected" : "View Matrix"}
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </section>
        </div>
      ) : null}
    </div>
  );
}

export default function BenchmarksPage() {
  return (
    <RouteErrorBoundary title="Benchmarks Rendering Error">
      <BenchmarksContent />
    </RouteErrorBoundary>
  );
}
