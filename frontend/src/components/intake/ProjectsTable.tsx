"use client";

import { useState } from "react";
import Link from "next/link";
import { ArrowRight, FolderOpen, Trash2 } from "lucide-react";
import { EmptyState } from "@/components/layout/EmptyState";
import { ErrorBanner } from "@/components/layout/ErrorBanner";
import { SkeletonRows } from "@/components/layout/SkeletonRows";
import { deleteProject } from "@/lib/api";
import { formatIrcLabel, formatTimestamp } from "@/lib/format";
import type { AuditStatusType, ProjectSummary } from "@/lib/types";

interface ProjectsTableProps {
  projects: ProjectSummary[];
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  onDeleted: (projectId: string) => void;
}

function auditBadgeClass(status: AuditStatusType): string {
  switch (status) {
    case "COMPLETED":
      return "border-[#9FD2BF] bg-[#EDF7F3]/92 text-[#16654A]";
    case "RUNNING":
    case "QUEUED":
      return "border-[#A9BDC9] bg-[#EEF4F8]/92 text-[#16314A]";
    case "FAILED":
      return "border-[#E5B4B8] bg-[#FDF2F2]/92 text-[#991B1B]";
  }
}

function safeSourceLabel(rawSourceDir: string): string {
  if (/^[A-Za-z]:\\/.test(rawSourceDir) || /^\/(?:Users|home)\//.test(rawSourceDir)) {
    return "Local DPR Package";
  }
  return rawSourceDir || "Local DPR Package";
}

export function ProjectsTable({
  projects,
  loading,
  error,
  onRetry,
  onDeleted,
}: ProjectsTableProps) {
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<unknown>(null);

  const handleConfirmDelete = async (projectId: string) => {
    setDeleteError(null);
    setDeletingId(projectId);
    try {
      await deleteProject(projectId);
      setConfirmDeleteId(null);
      onDeleted(projectId);
    } catch (err) {
      setDeleteError(err);
    } finally {
      setDeletingId(null);
    }
  };

  if (loading) {
    return (
      <section aria-labelledby="projects-heading" className="space-y-4">
        <h2 id="projects-heading" className="text-prism-title">
          Ingested DPR Projects
        </h2>
        <SkeletonRows rows={4} columns={6} />
      </section>
    );
  }

  if (error) {
    return (
      <section aria-labelledby="projects-heading" className="space-y-4">
        <h2 id="projects-heading" className="text-prism-title">
          Ingested DPR Projects
        </h2>
        <ErrorBanner
          error={error}
          title="Unable to Load DPR Projects"
          onRetry={onRetry}
        />
      </section>
    );
  }

  return (
    <section aria-labelledby="projects-heading" className="space-y-4">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h2 id="projects-heading" className="text-prism-title">
          Ingested DPR Projects
        </h2>
        <span className="tabular-mono text-sm font-semibold uppercase tracking-wide text-[#2E4F6B]">
          {projects.length} {projects.length === 1 ? "project" : "projects"}
        </span>
      </div>

      {deleteError ? (
        <ErrorBanner error={deleteError} title="Project Deletion Failed" />
      ) : null}

      {projects.length === 0 ? (
        <EmptyState
          icon={FolderOpen}
          title="No DPR projects ingested yet"
          description="Submit a local DPR directory path or upload DPR deliverables in the intake panel above to profile files and begin deterministic IRC verification."
          testId="projects-empty-state"
        />
      ) : (
        <div className="liquid-glass-table liquid-hover-panel overflow-hidden rounded-2xl">
          <div className="overflow-x-auto">
            <table className="table w-full" data-testid="projects-table">
              <thead className="bg-gradient-to-r from-white/90 via-[#F4F8FA]/85 to-[#E8EFF3]/80">
                <tr>
                  <th scope="col">Project Name</th>
                  <th scope="col">Files</th>
                  <th scope="col">Detected IRC Code</th>
                  <th scope="col">Latest Audit</th>
                  <th scope="col">Critical / Major</th>
                  <th scope="col" className="text-right">
                    Actions
                  </th>
                </tr>
              </thead>
              <tbody>
                {projects.map((proj) => {
                  const ircDisplay = formatIrcLabel(
                    proj.detected_irc_standard ?? proj.irc_standard
                  );
                  const latest = proj.latest_audit;
                  const isConfirming = confirmDeleteId === proj.id;
                  const isDeleting = deletingId === proj.id;

                  return (
                    <tr key={proj.id} className="liquid-hover-row bg-white/60">
                      <td>
                        <div className="space-y-0.5">
                          <Link
                            href={`/projects/${encodeURIComponent(proj.id)}`}
                            className="text-base font-bold text-[#08131F] hover:text-[#2E4F6B]"
                          >
                            {proj.name}
                          </Link>
                          <p className="text-sm font-medium text-[#2E4F6B]">
                            {safeSourceLabel(proj.source_dir)} · {formatTimestamp(proj.created_at)}
                          </p>
                        </div>
                      </td>
                      <td>
                        <span className="tabular-mono font-bold text-[#08131F]">
                          {proj.file_count}
                        </span>
                      </td>
                      <td>
                        <span className="text-base font-medium text-[#08131F]">
                          {ircDisplay}
                        </span>
                      </td>
                      <td>
                        {latest ? (
                          <div className="space-y-1">
                            <span
                              className={`liquid-hover-pop inline-block rounded-lg border px-2.5 py-0.5 text-sm font-semibold ${auditBadgeClass(
                                latest.status
                              )}`}
                            >
                              {latest.status}
                            </span>
                            <p className="text-sm font-medium text-[#2E4F6B]">
                              {formatTimestamp(
                                latest.completed_at ?? latest.started_at
                              )}
                            </p>
                          </div>
                        ) : (
                          <span className="liquid-glass-pill liquid-hover-pop inline-block rounded-lg border-[#A9BDC9] px-2.5 py-0.5 text-sm font-semibold text-[#2E4F6B]">
                            NOT AUDITED
                          </span>
                        )}
                      </td>
                      <td>
                        {latest?.status === "COMPLETED" ? (
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="tabular-mono liquid-hover-pop whitespace-nowrap rounded-lg border border-[#E5B4B8] bg-[#FDF2F2]/92 px-2.5 py-0.5 text-sm font-semibold text-[#991B1B]">
                              {proj.severity_tally.critical} CRIT
                            </span>
                            <span className="tabular-mono liquid-hover-pop whitespace-nowrap rounded-lg border border-[#E6C896] bg-[#FEF7EC]/92 px-2.5 py-0.5 text-sm font-semibold text-[#92400E]">
                              {proj.severity_tally.major} MAJ
                            </span>
                          </div>
                        ) : (
                          <span className="tabular-mono text-base font-medium text-[#2E4F6B]">
                            -
                          </span>
                        )}
                      </td>
                      <td className="text-right">
                        <div className="flex flex-wrap items-center justify-end gap-2 sm:flex-nowrap">
                          <Link
                            href={`/projects/${encodeURIComponent(proj.id)}`}
                            className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] whitespace-nowrap px-4 text-base font-semibold text-[#F5F9FB]"
                          >
                            <span>Open Workbench</span>
                            <ArrowRight
                              className="h-4 w-4"
                              strokeWidth={1.8}
                              aria-hidden="true"
                            />
                          </Link>

                          {isConfirming ? (
                            <div className="flex items-center gap-1.5">
                              <button
                                type="button"
                                disabled={isDeleting}
                                onClick={() => handleConfirmDelete(proj.id)}
                                className="btn liquid-hover-btn min-h-[44px] border border-[#991B1B] bg-[#991B1B] px-3.5 text-sm font-semibold text-white"
                              >
                                {isDeleting ? "Deleting..." : "Confirm Delete"}
                              </button>
                              <button
                                type="button"
                                disabled={isDeleting}
                                onClick={() => setConfirmDeleteId(null)}
                                className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-3 text-sm font-semibold text-[#08131F]"
                              >
                                Cancel
                              </button>
                            </div>
                          ) : (
                            <button
                              type="button"
                              onClick={() => setConfirmDeleteId(proj.id)}
                              aria-label={`Delete project ${proj.name}`}
                              className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-3 text-sm font-semibold text-[#991B1B]"
                            >
                              <Trash2
                                className="h-4 w-4"
                                strokeWidth={2}
                                aria-hidden="true"
                              />
                              <span>Delete</span>
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
