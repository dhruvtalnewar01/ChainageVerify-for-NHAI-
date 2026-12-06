"use client";

import { ChevronLeft, ChevronRight, RotateCcw, Search, ShieldAlert } from "lucide-react";
import { EmptyState } from "@/components/layout/EmptyState";
import { SkeletonRows } from "@/components/layout/SkeletonRows";
import {
  formatChainage,
  formatReadableText,
  formatSuiteLabel,
  reviewStatusStyle,
  severityStyle,
} from "@/lib/format";
import type {
  FindingDetailDTO,
  ReviewStatusType,
  SeverityType,
  SuiteType,
} from "@/lib/types";

export interface FindingsFilterState {
  q: string;
  severity: SeverityType | "";
  suite: SuiteType | "";
  review_status: ReviewStatusType | "";
  provenance_verified: "true" | "false" | "";
  page: number;
  page_size: number;
}

interface FindingsTableProps {
  items: FindingDetailDTO[];
  total: number;
  loading: boolean;
  filters: FindingsFilterState;
  selectedFindingId: string | null;
  onFiltersChange: (next: Partial<FindingsFilterState>) => void;
  onResetFilters: () => void;
  onSelectFinding: (finding: FindingDetailDTO) => void;
}

export function FindingsTable({
  items,
  total,
  loading,
  filters,
  selectedFindingId,
  onFiltersChange,
  onResetFilters,
  onSelectFinding,
}: FindingsTableProps) {
  const totalPages = Math.max(1, Math.ceil(total / filters.page_size));
  const hasActiveFilters =
    Boolean(filters.q.trim()) ||
    Boolean(filters.severity) ||
    Boolean(filters.suite) ||
    Boolean(filters.review_status) ||
    filters.provenance_verified !== "true";

  const startIndex = total === 0 ? 0 : (filters.page - 1) * filters.page_size + 1;
  const endIndex = Math.min(total, filters.page * filters.page_size);

  return (
    <section aria-labelledby="findings-table-heading" className="space-y-4">
      <div className="liquid-glass-section liquid-hover-panel flex flex-col gap-3 rounded-2xl p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="findings-table-heading" className="text-prism-title text-xl font-bold">
            Scrutiny Observations Matrix
          </h2>
          {hasActiveFilters ? (
            <button
              type="button"
              onClick={onResetFilters}
              className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-3.5 text-sm font-semibold text-[#08131F]"
            >
              <RotateCcw className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
              <span>Reset Filters</span>
            </button>
          ) : null}
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-5">
          <div className="relative">
            <label htmlFor="findings-search" className="sr-only">
              Search observations
            </label>
            <Search
              className="pointer-events-none absolute top-1/2 left-3.5 z-10 h-4 w-4 -translate-y-1/2 text-[#2E4F6B]"
              strokeWidth={1.8}
              aria-hidden="true"
            />
            <input
              id="findings-search"
              type="search"
              value={filters.q}
              onChange={(e) => onFiltersChange({ q: e.target.value, page: 1 })}
              placeholder="Search"
              className="input liquid-glass-input w-full pl-10 pr-3 text-base font-medium text-[#08131F]"
            />
          </div>

          <div>
            <label htmlFor="filter-severity" className="sr-only">
              Filter by Severity
            </label>
            <select
              id="filter-severity"
              value={filters.severity}
              onChange={(e) =>
                onFiltersChange({
                  severity: e.target.value as SeverityType | "",
                  page: 1,
                })
              }
              className="select liquid-glass-input w-full text-base font-medium text-[#08131F]"
            >
              <option value="">All Severities</option>
              <option value="CRITICAL">CRITICAL</option>
              <option value="MAJOR">MAJOR</option>
              <option value="MINOR">MINOR</option>
              <option value="ADVISORY">ADVISORY</option>
            </select>
          </div>

          <div>
            <label htmlFor="filter-suite" className="sr-only">
              Filter by Verification Suite
            </label>
            <select
              id="filter-suite"
              value={filters.suite}
              onChange={(e) =>
                onFiltersChange({
                  suite: e.target.value as SuiteType | "",
                  page: 1,
                })
              }
              className="select liquid-glass-input w-full text-base font-medium text-[#08131F]"
            >
              <option value="">All Suites</option>
              <option value="CHAINAGE">Suite A: Chainage</option>
              <option value="GEOMETRY">Suite B: Geometry</option>
              <option value="RECONCILIATION">Suite C: Reconciliation</option>
              <option value="PAVEMENT">Suite D: Pavement</option>
              <option value="BOQ">Suite E: BOQ</option>
            </select>
          </div>

          <div>
            <label htmlFor="filter-review-status" className="sr-only">
              Filter by Review Status
            </label>
            <select
              id="filter-review-status"
              value={filters.review_status}
              onChange={(e) =>
                onFiltersChange({
                  review_status: e.target.value as ReviewStatusType | "",
                  page: 1,
                })
              }
              className="select liquid-glass-input w-full text-base font-medium text-[#08131F]"
            >
              <option value="">All Review States</option>
              <option value="PENDING">Pending Review</option>
              <option value="ACCEPTED">Accepted</option>
              <option value="OVERRIDDEN">Overridden</option>
              <option value="NOT_APPLICABLE">Not Applicable</option>
            </select>
          </div>

          <div>
            <label htmlFor="filter-provenance" className="sr-only">
              Filter by Verification Status
            </label>
            <select
              id="filter-provenance"
              value={filters.provenance_verified}
              onChange={(e) =>
                onFiltersChange({
                  provenance_verified: e.target.value as "true" | "false" | "",
                  page: 1,
                })
              }
              className="select liquid-glass-input w-full text-base font-medium text-[#08131F]"
            >
              <option value="true">Source Verified</option>
              <option value="">Include Unverified</option>
              <option value="false">Unverified Only</option>
            </select>
          </div>
        </div>
      </div>

      {loading ? (
        <SkeletonRows rows={6} columns={6} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={ShieldAlert}
          title="No scrutiny observations match current filters"
          description="Adjust severity, verification suite, or search filters to view all source-verified findings for this DPR audit."
          action={
            <button
              type="button"
              onClick={onResetFilters}
              className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] px-5 text-base font-semibold text-[#F5F9FB]"
            >
              Show All Verified Findings
            </button>
          }
          testId="findings-empty-filtered"
        />
      ) : (
        <div className="liquid-glass-table liquid-hover-panel overflow-hidden rounded-2xl">
          <div className="overflow-x-auto">
            <table
              className="table table-pin-rows w-full"
              data-testid="findings-table"
            >
              <thead className="bg-gradient-to-r from-white/90 via-[#F4F8FA]/85 to-[#E8EFF3]/80">
                <tr>
                  <th scope="col">Severity</th>
                  <th scope="col">Chainage</th>
                  <th scope="col">Rule ID</th>
                  <th scope="col">Suite</th>
                  <th scope="col">Observation</th>
                  <th scope="col">IRC Clause</th>
                  <th scope="col">Review Status</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => {
                  const sev = severityStyle(item.severity);
                  const rev = reviewStatusStyle(item.review_status);
                  const isSelected = selectedFindingId === item.id;

                  return (
                    <tr
                      key={item.id}
                      data-testid={`finding-row-${item.rule_id}`}
                      onClick={() => onSelectFinding(item)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          onSelectFinding(item);
                        }
                      }}
                      tabIndex={0}
                      aria-selected={isSelected}
                      className={`liquid-hover-row cursor-pointer ${
                        isSelected
                          ? "bg-gradient-to-r from-white/95 via-[#EBF2F6]/92 to-[#DFEAF0]/88"
                          : "bg-white/60"
                      }`}
                    >
                      <td>
                        <span
                          className={`liquid-hover-pop inline-block rounded-lg border px-2.5 py-1 text-sm font-bold ${sev.bg} ${sev.text} ${sev.border}`}
                        >
                          {sev.label}
                        </span>
                      </td>
                      <td>
                        <span className="tabular-mono whitespace-nowrap font-bold text-[#08131F]">
                          {formatChainage(item.chainage_m)}
                        </span>
                      </td>
                      <td>
                        <span className="tabular-mono whitespace-nowrap font-bold text-[#16314A]">
                          {item.rule_id}
                        </span>
                      </td>
                      <td>
                        <span className="whitespace-nowrap text-sm font-semibold text-[#2E4F6B]">
                          {formatSuiteLabel(item.suite)}
                        </span>
                      </td>
                      <td className="min-w-[260px]">
                        <div className="space-y-0.5">
                          <p className="text-base font-bold text-[#08131F]">
                            {formatReadableText(item.title)}
                          </p>
                          <p className="line-clamp-2 text-sm font-medium text-[#2E4F6B]">
                            {formatReadableText(item.extracted_value_summary)}
                          </p>
                        </div>
                      </td>
                      <td>
                        <span className="tabular-mono text-sm font-semibold text-[#08131F]">
                          {formatReadableText(item.irc_clause_ref)}
                        </span>
                      </td>
                      <td>
                        <div className="flex flex-col items-start gap-1">
                          <span
                            className={`liquid-hover-pop inline-block whitespace-nowrap rounded-lg border px-2.5 py-1 text-sm font-semibold ${rev.bg} ${rev.text} ${rev.border}`}
                          >
                            {rev.label}
                          </span>
                          {!item.provenance_verified ? (
                            <span className="liquid-hover-pop rounded-lg border border-[#E5B4B8] bg-[#FDF2F2]/92 px-2 py-0.5 text-sm font-semibold text-[#991B1B]">
                              UNVERIFIED
                            </span>
                          ) : null}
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

      {total > 0 ? (
        <div className="liquid-glass-section liquid-hover-section flex flex-col items-start justify-between gap-3 rounded-2xl px-4 py-3 sm:flex-row sm:items-center">
          <p className="tabular-mono text-sm font-semibold text-[#08131F]">
            Showing {startIndex} to {endIndex} of {total} observations
          </p>

          <div className="join gap-1">
            <button
              type="button"
              disabled={filters.page <= 1}
              onClick={() => onFiltersChange({ page: filters.page - 1 })}
              className="btn join-item liquid-glass-btn liquid-hover-btn min-h-[44px] px-3.5 text-sm font-semibold text-[#08131F] disabled:opacity-50"
            >
              <ChevronLeft className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
              <span>Previous</span>
            </button>
            <span className="join-item tabular-mono liquid-glass-pill inline-flex min-h-[44px] items-center whitespace-nowrap px-4 text-sm font-bold text-[#08131F]">
              Page {filters.page} of {totalPages}
            </span>
            <button
              type="button"
              disabled={filters.page >= totalPages}
              onClick={() => onFiltersChange({ page: filters.page + 1 })}
              className="btn join-item liquid-glass-btn liquid-hover-btn min-h-[44px] px-3.5 text-sm font-semibold text-[#08131F] disabled:opacity-50"
            >
              <span>Next</span>
              <ChevronRight className="h-4 w-4" strokeWidth={2} aria-hidden="true" />
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}
