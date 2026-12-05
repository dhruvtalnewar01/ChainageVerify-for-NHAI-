"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Clock, Loader2, XCircle } from "lucide-react";
import { fetchProjectDetail, openAuditEventSource } from "@/lib/api";
import type { AuditStageEvent, AuditStageType } from "@/lib/types";

interface PipelineProgressProps {
  projectId: string;
  runId: string;
  initialStage?: string | null;
  initialProgress?: number;
  onFinished: (finalStage: "COMPLETE" | "FAILED", event?: AuditStageEvent) => void;
}

const ORDERED_STAGES: AuditStageType[] = [
  "INGEST",
  "EXTRACT",
  "VERIFY",
  "DRAFT",
  "GATE",
  "COMPLETE",
];

function stageLabel(stage: AuditStageType): string {
  switch (stage) {
    case "INGEST":
      return "Ingest";
    case "EXTRACT":
      return "Extract";
    case "VERIFY":
      return "Verify";
    case "DRAFT":
      return "Draft";
    case "GATE":
      return "Source Verification";
    case "COMPLETE":
      return "Complete";
    case "FAILED":
      return "Failed";
  }
}

function sanitizeStageMessage(message: string): string {
  return message
    .replace(/provenance gate/gi, "source verification")
    .replace(/\bLLM\b/gi, "Automated")
    .replace(/gpt-[a-z0-9.\-]+/gi, "extraction engine");
}

export function PipelineProgress({
  projectId,
  runId,
  initialStage,
  initialProgress = 0,
  onFinished,
}: PipelineProgressProps) {
  const [event, setEvent] = useState<AuditStageEvent>({
    stage: (initialStage as AuditStageType) || "INGEST",
    progress_pct: initialProgress,
    message: "Connecting to verification pipeline stream...",
    findings_count: 0,
  });
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setElapsedSec((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [runId]);

  useEffect(() => {
    let settled = false;

    const finish = (stage: "COMPLETE" | "FAILED", ev?: AuditStageEvent) => {
      if (settled) return;
      settled = true;
      onFinished(stage, ev);
    };

    const closeStream = openAuditEventSource(runId, {
      onEvent: (incoming) => {
        setEvent(incoming);
        if (incoming.stage === "COMPLETE" || incoming.stage === "FAILED") {
          finish(incoming.stage, incoming);
        }
      },
      onError: () => {
        // Fallback polling handled below if SSE closes prematurely
      },
    });

    const fallbackPoll = window.setInterval(async () => {
      if (settled) return;
      try {
        const detail = await fetchProjectDetail(projectId);
        const latest = detail.latest_audit;
        if (!latest || latest.id !== runId) return;
        if (latest.status === "COMPLETED") {
          const doneEv: AuditStageEvent = {
            stage: "COMPLETE",
            progress_pct: 100,
            message: `Verification complete: ${detail.severity_tally.total} verified finding(s).`,
            findings_count: detail.severity_tally.total,
          };
          setEvent(doneEv);
          finish("COMPLETE", doneEv);
        } else if (latest.status === "FAILED") {
          const failEv: AuditStageEvent = {
            stage: "FAILED",
            progress_pct: 100,
            message: latest.error_message || "Verification pipeline failed.",
            findings_count: 0,
          };
          setEvent(failEv);
          finish("FAILED", failEv);
        } else {
          setEvent((prev) => ({
            ...prev,
            stage: (latest.current_stage as AuditStageType) || prev.stage,
            progress_pct: Math.max(prev.progress_pct, latest.progress_pct),
          }));
        }
      } catch {
        // Keep trying on transient polling hiccup
      }
    }, 1500);

    return () => {
      settled = true;
      closeStream();
      window.clearInterval(fallbackPoll);
    };
  }, [projectId, runId, onFinished]);

  const currentIdx = ORDERED_STAGES.indexOf(event.stage);
  const mins = Math.floor(elapsedSec / 60);
  const secs = elapsedSec % 60;
  const elapsedLabel = `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;

  return (
    <section
      data-testid="pipeline-progress"
      aria-live="polite"
      className="liquid-glass-section liquid-hover-section rounded-2xl p-6"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-3">
          {event.stage === "FAILED" ? (
            <XCircle
              className="h-6 w-6 shrink-0 text-[#991B1B]"
              strokeWidth={1.8}
              aria-hidden="true"
            />
          ) : event.stage === "COMPLETE" ? (
            <CheckCircle2
              className="h-6 w-6 shrink-0 text-[#16654A]"
              strokeWidth={1.8}
              aria-hidden="true"
            />
          ) : (
            <Loader2
              className="h-6 w-6 shrink-0 animate-spin text-[#16314A]"
              strokeWidth={1.8}
              aria-hidden="true"
            />
          )}
          <div>
            <h3 className="text-prism-sub text-xl font-bold">
              Verification Pipeline: {stageLabel(event.stage)}
            </h3>
            <p className="text-base font-medium text-[#2E4F6B]">
              {sanitizeStageMessage(event.message)}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-3">
          <span className="tabular-mono liquid-glass-pill liquid-hover-pop inline-flex items-center gap-1.5 rounded-xl border-[#A9BDC9]/70 px-3 py-1.5 text-sm font-semibold text-[#08131F]">
            <Clock className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
            <span>{elapsedLabel}</span>
          </span>
          <span className="tabular-mono liquid-glass-pill liquid-hover-pop rounded-xl border-[#A9BDC9]/70 bg-white/95 px-3 py-1.5 text-sm font-semibold text-[#08131F]">
            {event.progress_pct}%
          </span>
        </div>
      </div>

      <div className="mt-4">
        <progress
          className={`progress h-3 w-full ${
            event.stage === "FAILED" ? "progress-error" : "progress-primary"
          }`}
          value={event.progress_pct}
          max={100}
        />
      </div>

      <ol className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
        {ORDERED_STAGES.map((st, idx) => {
          const isFailed = event.stage === "FAILED";
          const completed = !isFailed && currentIdx > idx;
          const active = !isFailed && currentIdx === idx;
          return (
            <li
              key={st}
              className={`liquid-glass-pill liquid-hover-pop rounded-xl border px-3 py-2 text-sm font-semibold ${
                active
                  ? "border-[#16314A] bg-white/95 text-[#08131F]"
                  : completed
                  ? "border-[#9FD2BF] bg-[#EDF7F3]/92 text-[#16654A]"
                  : "border-[#A9BDC9]/55 text-[#2E4F6B]"
              }`}
            >
              {stageLabel(st)}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
