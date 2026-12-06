"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import Image from "next/image";
import Link from "next/link";
import {
  Check,
  Compass,
  FileSpreadsheet,
  FileText,
  Loader2,
  Maximize2,
  MessageSquareText,
  RotateCcw,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  dispatchAssistantContext,
  dispatchOpenAssistant,
} from "@/components/chat/VerificationAssistant";
import { ErrorBanner } from "@/components/layout/ErrorBanner";
import {
  fetchFindingEvidence,
  resolveArtifactUrl,
  updateFindingReview,
} from "@/lib/api";
import {
  formatChainage,
  formatReadableText,
  formatSuiteLabel,
  formatTimestamp,
  reviewStatusStyle,
  severityStyle,
} from "@/lib/format";
import type {
  FindingDetailDTO,
  FindingEvidenceResponse,
  ReviewStatusType,
} from "@/lib/types";

interface EvidenceDrawerProps {
  finding: FindingDetailDTO | null;
  projectId: string;
  onClose: () => void;
  onReviewSaved: (updated: FindingDetailDTO) => void;
}

interface EvidenceDrawerPanelProps {
  finding: FindingDetailDTO;
  projectId: string;
  onClose: () => void;
  onReviewSaved: (updated: FindingDetailDTO) => void;
}

function EvidenceDrawerPanel({
  finding,
  projectId,
  onClose,
  onReviewSaved,
}: EvidenceDrawerPanelProps) {
  const [evidence, setEvidence] = useState<FindingEvidenceResponse | null>(
    null
  );
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<unknown>(null);

  const [activeCropIdx, setActiveCropIdx] = useState(0);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const dragStartRef = useRef<{ x: number; y: number } | null>(null);

  const [disposition, setDisposition] = useState<ReviewStatusType>(
    finding.review_status === "PENDING" ? "ACCEPTED" : finding.review_status
  );
  const [officerName, setOfficerName] = useState(finding.officer_name ?? "");
  const [officerRemark, setOfficerRemark] = useState(
    finding.officer_remark ?? ""
  );
  const [nameError, setNameError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<unknown>(null);
  const [saveSuccess, setSaveSuccess] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetchFindingEvidence(finding.id)
      .then((res) => {
        if (!cancelled) {
          setEvidence(res);
          setLoadError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoadError(err);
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
  }, [finding.id]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const activeFinding = evidence?.finding ?? finding;
  const sev = severityStyle(activeFinding.severity);
  const rev = reviewStatusStyle(activeFinding.review_status);
  const cropUrls = evidence?.crop_image_urls ?? [];
  const activeCropUrl = cropUrls[activeCropIdx] ?? null;
  const excelRows = evidence?.excel_context_rows ?? [];
  const provenance = evidence?.provenance ?? [];

  const handleRetryEvidence = async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const res = await fetchFindingEvidence(finding.id);
      setEvidence(res);
    } catch (err) {
      setLoadError(err);
    } finally {
      setLoading(false);
    }
  };

  const handleSaveReview = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSaveError(null);
    setSaveSuccess(false);

    if (!officerName.trim()) {
      setNameError("Officer name is required before recording a disposition.");
      return;
    }
    setNameError(null);
    setSaving(true);
    try {
      const updated = await updateFindingReview(activeFinding.id, {
        review_status: disposition,
        officer_name: officerName.trim(),
        officer_remark: officerRemark.trim(),
      });
      setEvidence((prev) => (prev ? { ...prev, finding: updated } : prev));
      setSaveSuccess(true);
      onReviewSaved(updated);
    } catch (err) {
      setSaveError(err);
    } finally {
      setSaving(false);
    }
  };

  const targetRowHint = provenance.find((p) => p.cell_ref || p.location_ref);

  useEffect(() => {
    dispatchAssistantContext({
      projectId,
      findingId: activeFinding.id,
      findingLabel: activeFinding.rule_id,
    });
  }, [projectId, activeFinding.id, activeFinding.rule_id]);

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-labelledby="evidence-drawer-title"
      data-testid="evidence-drawer"
    >
      <div
        className="fixed inset-0 bg-[#08131F]/28"
        aria-hidden="true"
        onClick={onClose}
      />

      <aside className="liquid-glass-drawer relative z-10 flex h-full w-full max-w-2xl flex-col overflow-y-auto">
        <div className="sticky top-0 z-20 flex items-start justify-between gap-4 border-b border-[#5F7F98]/25 bg-gradient-to-r from-white/97 via-[#F5F9FB]/95 to-[#E8EFF3]/92 px-6 py-4">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`liquid-hover-pop rounded-lg border px-2.5 py-0.5 text-sm font-semibold ${sev.bg} ${sev.text} ${sev.border}`}
              >
                {sev.label}
              </span>
              <span className="tabular-mono liquid-glass-pill liquid-hover-pop rounded-lg border-[#A9BDC9] px-2.5 py-0.5 text-sm font-semibold text-[#16314A]">
                {activeFinding.rule_id}
              </span>
              <span className="tabular-mono liquid-glass-pill liquid-hover-pop rounded-lg border-[#A9BDC9] px-2.5 py-0.5 text-sm font-semibold text-[#08131F]">
                {formatChainage(activeFinding.chainage_m)}
              </span>
            </div>
            <h3 id="evidence-drawer-title" className="text-prism-sub text-xl font-bold">
              {formatReadableText(activeFinding.title)}
            </h3>
            <p className="text-sm font-semibold text-[#2E4F6B]">
              {formatSuiteLabel(activeFinding.suite)} |{" "}
              {formatReadableText(activeFinding.irc_clause_ref)}
            </p>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close evidence drawer"
            className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] min-w-[44px] shrink-0 px-3 text-[#08131F]"
          >
            <X className="h-5 w-5" strokeWidth={1.8} aria-hidden="true" />
          </button>
        </div>

        <div className="flex-1 space-y-6 p-6">
          <div
            data-testid="drawer-review-banner"
            className={`liquid-glass-subcard liquid-hover-section rounded-2xl border px-4 py-3 ${rev.bg} ${rev.border} ${rev.text}`}
          >
            {activeFinding.review_status === "PENDING" ? (
              <p className="text-base font-semibold">
                Automated Verification Observation: Pending Officer Review
              </p>
            ) : (
              <div className="space-y-1">
                <p className="text-base font-bold">
                  Officer Reviewed: {rev.label}
                </p>
                <p className="text-sm font-semibold">
                  Recorded by {activeFinding.officer_name || "Appraisal Officer"} on{" "}
                  {formatTimestamp(activeFinding.reviewed_at)}
                </p>
                {activeFinding.officer_remark ? (
                  <p className="text-sm font-semibold text-[#08131F]">
                    Remark: {activeFinding.officer_remark}
                  </p>
                ) : null}
              </div>
            )}
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="liquid-glass-subcard liquid-hover-section rounded-2xl p-4">
              <p className="text-xs font-bold uppercase tracking-wider text-[#2E4F6B]">
                Extracted DPR Value
              </p>
              <p className="mt-1.5 text-base font-bold text-[#08131F]">
                {formatReadableText(activeFinding.extracted_value_summary)}
              </p>
            </div>
            <div className="liquid-glass-subcard liquid-hover-section rounded-2xl p-4">
              <p className="text-xs font-bold uppercase tracking-wider text-[#2E4F6B]">
                Governing IRC / Cross-Document Rule
              </p>
              <p className="mt-1.5 text-base font-bold text-[#08131F]">
                {formatReadableText(activeFinding.expected_rule_summary)}
              </p>
            </div>
          </div>

          <div className="liquid-glass-subcard liquid-hover-section space-y-3 rounded-2xl p-4">
            <div>
              <p className="text-xs font-bold uppercase tracking-wider text-[#2E4F6B]">
                Technical Observation
              </p>
              <p className="mt-1 text-base font-medium text-[#08131F]">
                {formatReadableText(activeFinding.observation_text)}
              </p>
            </div>
            <div className="border-t border-[#5F7F98]/20 pt-3">
              <p className="text-xs font-bold uppercase tracking-wider text-[#16654A]">
                Suggested Compliance Action
              </p>
              <p className="mt-1 text-base font-medium text-[#08131F]">
                {formatReadableText(activeFinding.suggested_action)}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 border-t border-[#5F7F98]/20 pt-3">
              {activeFinding.chainage_m !== null ? (
                <Link
                  href={`/projects/${encodeURIComponent(
                    projectId
                  )}/corridor?findingId=${encodeURIComponent(activeFinding.id)}`}
                  className="btn liquid-glass-btn liquid-hover-btn inline-flex min-h-[44px] items-center gap-2 px-4 text-sm font-semibold text-[#08131F]"
                >
                  <Compass className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
                  <span>
                    Inspect {formatChainage(activeFinding.chainage_m)} on 3D Corridor
                  </span>
                </Link>
              ) : null}
              <button
                type="button"
                onClick={() =>
                  dispatchOpenAssistant({
                    projectId,
                    findingId: activeFinding.id,
                    findingLabel: activeFinding.rule_id,
                  })
                }
                data-testid="drawer-ask-assistant-btn"
                className="btn liquid-glass-btn liquid-hover-btn inline-flex min-h-[44px] items-center gap-2 px-4 text-sm font-semibold text-[#16314A]"
              >
                <MessageSquareText className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
                <span>Ask Assistant about {activeFinding.rule_id}</span>
              </button>
            </div>
          </div>

          {loading ? (
            <div className="liquid-glass-subcard space-y-3 rounded-2xl p-4">
              <div className="skeleton h-5 w-44 animate-pulse rounded bg-[#D5E1E8]/85" />
              <div className="skeleton h-48 w-full animate-pulse rounded bg-[#E8EFF3]/90" />
            </div>
          ) : loadError ? (
            <ErrorBanner
              error={loadError}
              title="Unable to Load Source Evidence"
              onRetry={() => void handleRetryEvidence()}
            />
          ) : (
            <div className="space-y-4">
              {activeCropUrl ? (
                <div className="liquid-glass-subcard liquid-hover-section space-y-3 rounded-2xl p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <FileText
                        className="h-4 w-4 text-[#16314A]"
                        strokeWidth={1.8}
                        aria-hidden="true"
                      />
                      <span className="text-base font-bold text-[#08131F]">
                        Source PDF Page Crop
                      </span>
                      {cropUrls.length > 1 ? (
                        <span className="tabular-mono text-sm font-semibold text-[#2E4F6B]">
                          ({activeCropIdx + 1} / {cropUrls.length})
                        </span>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => setZoom((z) => Math.max(0.75, +(z - 0.25).toFixed(2)))}
                        aria-label="Zoom out PDF evidence"
                        className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-2.5 text-sm text-[#08131F]"
                      >
                        <ZoomOut className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        onClick={() => setZoom((z) => Math.min(3, +(z + 0.25).toFixed(2)))}
                        aria-label="Zoom in PDF evidence"
                        className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-2.5 text-sm text-[#08131F]"
                      >
                        <ZoomIn className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setZoom(1);
                          setPan({ x: 0, y: 0 });
                        }}
                        className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-3 text-sm font-semibold text-[#08131F]"
                      >
                        <Maximize2 className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
                        <span>Reset</span>
                      </button>
                    </div>
                  </div>

                  {cropUrls.length > 1 ? (
                    <div className="flex flex-wrap gap-2">
                      {cropUrls.map((url, idx) => (
                        <button
                          key={url}
                          type="button"
                          onClick={() => {
                            setActiveCropIdx(idx);
                            setZoom(1);
                            setPan({ x: 0, y: 0 });
                          }}
                          className={`btn liquid-hover-btn min-h-[44px] px-3 text-sm font-semibold ${
                            idx === activeCropIdx
                              ? "liquid-glass-btn-primary text-[#F5F9FB]"
                              : "liquid-glass-btn text-[#08131F]"
                          }`}
                        >
                          Crop {idx + 1}
                        </button>
                      ))}
                    </div>
                  ) : null}

                  <div
                    onMouseDown={(e) => {
                      dragStartRef.current = {
                        x: e.clientX - pan.x,
                        y: e.clientY - pan.y,
                      };
                    }}
                    onMouseMove={(e) => {
                      if (!dragStartRef.current) return;
                      setPan({
                        x: e.clientX - dragStartRef.current.x,
                        y: e.clientY - dragStartRef.current.y,
                      });
                    }}
                    onMouseUp={() => {
                      dragStartRef.current = null;
                    }}
                    onMouseLeave={() => {
                      dragStartRef.current = null;
                    }}
                    className="h-72 w-full cursor-grab overflow-hidden rounded-xl border border-[#A9BDC9]/70 bg-white/95 active:cursor-grabbing"
                  >
                    <Image
                      src={resolveArtifactUrl(activeCropUrl)}
                      alt={`Cropped PDF source page for ${activeFinding.rule_id}`}
                      width={1000}
                      height={1400}
                      unoptimized
                      draggable={false}
                      style={{
                        transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
                        transformOrigin: "center top",
                      }}
                      className="ui-transition mx-auto h-auto w-full select-none object-contain"
                    />
                  </div>
                </div>
              ) : null}

              {excelRows.length > 0 ? (
                <div className="liquid-glass-subcard liquid-hover-section space-y-3 rounded-2xl p-4">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <FileSpreadsheet
                        className="h-4 w-4 text-[#16654A]"
                        strokeWidth={1.8}
                        aria-hidden="true"
                      />
                      <span className="text-base font-bold text-[#08131F]">
                        Workbook Context Snippet
                      </span>
                    </div>
                    {targetRowHint?.location_ref ? (
                      <span className="tabular-mono liquid-glass-pill rounded-lg px-2.5 py-0.5 text-sm font-semibold text-[#16314A]">
                        {targetRowHint.location_ref}
                      </span>
                    ) : null}
                  </div>

                  <div className="liquid-glass-subcard overflow-hidden rounded-xl">
                    <div className="overflow-x-auto">
                      <table
                        className="table w-full"
                        data-testid="excel-context-table"
                      >
                        <tbody>
                          {excelRows.map((row, rIdx) => {
                            const joined = row.join(" ").toLowerCase();
                            const matchesTarget = provenance.some((p) => {
                              const snippet = p.raw_text
                                .split("|")[0]
                                ?.trim()
                                .toLowerCase();
                              return snippet && joined.includes(snippet);
                            });
                            return (
                              <tr
                                key={rIdx}
                                className={`liquid-hover-row ${
                                  matchesTarget
                                    ? "bg-[#FDF2F2]/95 font-bold"
                                    : "bg-white/70"
                                }`}
                              >
                                {row.map((cell, cIdx) => (
                                  <td
                                    key={cIdx}
                                    className={`tabular-mono border-r border-[#A9BDC9]/35 px-3 py-2 text-sm last:border-r-0 ${
                                      matchesTarget
                                        ? "text-[#991B1B]"
                                        : cIdx === 0
                                        ? "font-bold text-[#08131F]"
                                        : "text-[#16314A]"
                                    }`}
                                  >
                                    {cell || "-"}
                                  </td>
                                ))}
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </div>
              ) : null}

              <div className="liquid-glass-subcard liquid-hover-section space-y-3 rounded-2xl p-4">
                <p className="text-base font-bold text-[#08131F]">
                  Verified Source Evidence ({provenance.length})
                </p>
                {provenance.length === 0 ? (
                  <p className="text-sm font-medium text-[#2E4F6B]">
                    No source citations attached to this observation.
                  </p>
                ) : (
                  <div className="liquid-glass-subcard overflow-hidden rounded-xl">
                    <div className="overflow-x-auto">
                      <table className="table w-full">
                        <thead className="bg-gradient-to-r from-white/90 via-[#F4F8FA]/85 to-[#E8EFF3]/80">
                          <tr>
                            <th scope="col">Source File</th>
                            <th scope="col">Location</th>
                            <th scope="col">Extracted Text</th>
                          </tr>
                        </thead>
                        <tbody>
                          {provenance.map((span) => (
                            <tr key={span.id} className="liquid-hover-row bg-white/65">
                              <td className="font-bold text-[#08131F]">
                                {formatReadableText(span.file_name || span.file_id)}
                              </td>
                              <td className="tabular-mono whitespace-nowrap text-sm font-semibold text-[#2E4F6B]">
                                {formatReadableText(span.location_ref)}
                              </td>
                              <td className="tabular-mono text-sm font-medium text-[#08131F]">
                                {formatReadableText(span.raw_text)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}

          <form
            onSubmit={handleSaveReview}
            className="liquid-glass-subcard liquid-hover-panel space-y-4 rounded-2xl p-5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h4 className="text-prism-sub text-lg font-bold">
                Officer Disposition & Sign-off
              </h4>
              {activeFinding.review_status !== "PENDING" ? (
                <button
                  type="button"
                  aria-pressed={disposition === "PENDING"}
                  onClick={() => {
                    setDisposition("PENDING");
                    setSaveSuccess(false);
                  }}
                  className={`btn liquid-hover-btn min-h-[44px] px-3 text-sm font-semibold ${
                    disposition === "PENDING"
                      ? "liquid-glass-btn-primary text-[#F5F9FB]"
                      : "liquid-glass-btn text-[#08131F]"
                  }`}
                >
                  <RotateCcw className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                  <span>Reset Pending</span>
                </button>
              ) : null}
            </div>

            {disposition === "PENDING" && activeFinding.review_status !== "PENDING" ? (
              <p
                role="status"
                className="liquid-glass-pill rounded-xl border-[#A9BDC9] bg-[#EEF4F8]/95 px-3.5 py-2 text-sm font-semibold text-[#16314A]"
              >
                Pending status queued. Click Save Disposition to revert officer sign-off.
              </p>
            ) : null}

            {saveError ? (
              <ErrorBanner error={saveError} title="Unable to Save Disposition" />
            ) : null}

            {saveSuccess ? (
              <div
                role="status"
                className="liquid-glass-pill flex items-center gap-2 rounded-xl border-[#9FD2BF] bg-[#EDF7F3]/95 px-4 py-2.5 text-sm font-semibold text-[#16654A]"
              >
                <Check className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                <span>Disposition saved to audit log.</span>
              </div>
            ) : null}

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              {(
                [
                  { value: "ACCEPTED", label: "Accept" },
                  { value: "OVERRIDDEN", label: "Override" },
                  { value: "NOT_APPLICABLE", label: "Mark N/A" },
                ] as const
              ).map((opt) => {
                const selected = disposition === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    data-testid={`disposition-btn-${opt.value}`}
                    onClick={() => {
                      setDisposition(opt.value);
                      setSaveSuccess(false);
                    }}
                    aria-pressed={selected}
                    className={`btn liquid-hover-btn min-h-[44px] px-4 text-base font-semibold ${
                      selected
                        ? "liquid-glass-btn-primary text-[#F5F9FB]"
                        : "liquid-glass-btn text-[#08131F]"
                    }`}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="officer-name-input"
                className="block text-base font-semibold text-[#08131F]"
              >
                Reviewing Officer Name
              </label>
              <input
                id="officer-name-input"
                name="officer_name"
                type="text"
                value={officerName}
                onChange={(e) => {
                  setOfficerName(e.target.value);
                  setSaveSuccess(false);
                  if (nameError) setNameError(null);
                }}
                placeholder="Officer name and designation"
                aria-invalid={Boolean(nameError)}
                className="input liquid-glass-input w-full px-3.5 text-base font-medium text-[#08131F]"
              />
              {nameError ? (
                <p className="text-sm font-semibold text-[#991B1B]">
                  {nameError}
                </p>
              ) : null}
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="officer-remark-input"
                className="block text-base font-semibold text-[#08131F]"
              >
                Technical Remark
              </label>
              <textarea
                id="officer-remark-input"
                name="officer_remark"
                rows={3}
                value={officerRemark}
                onChange={(e) => {
                  setOfficerRemark(e.target.value);
                  setSaveSuccess(false);
                }}
                placeholder="Scrutiny remark for appraisal record"
                className="textarea liquid-glass-input w-full px-3.5 py-2.5 text-base font-medium text-[#08131F]"
              />
            </div>

            <div className="flex justify-end pt-1">
              <button
                type="submit"
                disabled={saving}
                data-testid="save-disposition-btn"
                className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] px-6 text-base font-semibold text-[#F5F9FB] disabled:opacity-60"
              >
                {saving ? (
                  <>
                    <Loader2
                      className="h-4 w-4 animate-spin"
                      strokeWidth={2}
                      aria-hidden="true"
                    />
                    <span>Saving...</span>
                  </>
                ) : (
                  <span>Save Disposition</span>
                )}
              </button>
            </div>
          </form>
        </div>
      </aside>
    </div>
  );
}

export function EvidenceDrawer({
  finding,
  projectId,
  onClose,
  onReviewSaved,
}: EvidenceDrawerProps) {
  if (!finding) {
    return null;
  }

  return (
    <EvidenceDrawerPanel
      key={finding.id}
      finding={finding}
      projectId={projectId}
      onClose={onClose}
      onReviewSaved={onReviewSaved}
    />
  );
}
