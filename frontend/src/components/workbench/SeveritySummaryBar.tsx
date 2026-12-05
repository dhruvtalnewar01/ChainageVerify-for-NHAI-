import { CheckCircle2, Filter } from "lucide-react";
import type { SeverityTallyDTO, SeverityType } from "@/lib/types";

interface SeveritySummaryBarProps {
  tally: SeverityTallyDTO;
  activeSeverity: SeverityType | "";
  onSelectSeverity: (severity: SeverityType | "") => void;
}

interface MetricCardConfig {
  key: SeverityType;
  label: string;
  count: number;
  accentBar: string;
  labelColor: string;
  numeralColor: string;
  descColor: string;
  activeBorder: string;
  description: string;
}

export function SeveritySummaryBar({
  tally,
  activeSeverity,
  onSelectSeverity,
}: SeveritySummaryBarProps) {
  const cards: MetricCardConfig[] = [
    {
      key: "CRITICAL",
      label: "Critical",
      count: tally.critical,
      accentBar: "border-t-4 border-t-[#991B1B]",
      labelColor: "text-[#991B1B]",
      numeralColor: "text-[#991B1B]",
      descColor: "text-[#08131F]",
      activeBorder: "ring-2 ring-[#991B1B]/70",
      description: "Code or arithmetic failures",
    },
    {
      key: "MAJOR",
      label: "Major",
      count: tally.major,
      accentBar: "border-t-4 border-t-[#92400E]",
      labelColor: "text-[#92400E]",
      numeralColor: "text-[#92400E]",
      descColor: "text-[#08131F]",
      activeBorder: "ring-2 ring-[#92400E]/70",
      description: "Cross-schedule divergences",
    },
    {
      key: "MINOR",
      label: "Minor",
      count: tally.minor,
      accentBar: "border-t-4 border-t-[#2E4F6B]",
      labelColor: "text-[#16314A]",
      numeralColor: "text-[#16314A]",
      descColor: "text-[#08131F]",
      activeBorder: "ring-2 ring-[#2E4F6B]/70",
      description: "Specification variances",
    },
    {
      key: "ADVISORY",
      label: "Advisory",
      count: tally.advisory,
      accentBar: "border-t-4 border-t-[#155E75]",
      labelColor: "text-[#155E75]",
      numeralColor: "text-[#155E75]",
      descColor: "text-[#08131F]",
      activeBorder: "ring-2 ring-[#155E75]/70",
      description: "Informational observations",
    },
  ];

  const reviewedPct =
    tally.total > 0 ? Math.round((tally.reviewed / tally.total) * 100) : 0;

  return (
    <section aria-label="Audit severity summary" className="space-y-4">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
        {cards.map((card) => {
          const isSelected = activeSeverity === card.key;
          return (
            <div key={card.key} className="flex flex-col gap-2.5">
              {/* Strictly non-interactive daisyUI v5 hover-3d KPI card */}
              <div className="hover-3d w-full flex-1">
                <div
                  className={`liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl p-5 ${
                    card.accentBar
                  } ${isSelected ? card.activeBorder : ""}`}
                >
                  <span
                    className={`text-sm font-bold uppercase tracking-wider ${card.labelColor}`}
                  >
                    {card.label}
                  </span>
                  <span
                    className={`tabular-mono mt-2 text-4xl font-extrabold leading-none ${card.numeralColor}`}
                  >
                    {card.count}
                  </span>
                  <span className={`mt-2 text-sm font-semibold ${card.descColor}`}>
                    {card.description}
                  </span>
                </div>
                <div />
                <div />
                <div />
                <div />
                <div />
                <div />
                <div />
                <div />
              </div>

              <button
                type="button"
                onClick={() => onSelectSeverity(isSelected ? "" : card.key)}
                aria-pressed={isSelected}
                className={`btn liquid-hover-btn min-h-[44px] w-full text-sm font-semibold ${
                  isSelected
                    ? "liquid-glass-btn-primary text-[#F5F9FB]"
                    : "liquid-glass-btn text-[#08131F]"
                }`}
              >
                <Filter className="h-4 w-4 shrink-0" strokeWidth={2} aria-hidden="true" />
                <span>
                  {isSelected ? `Filtering ${card.label}` : `Filter ${card.label}`}
                </span>
              </button>
            </div>
          );
        })}

        <div
          data-testid="officer-review-tally"
          className="flex flex-col gap-2.5"
        >
          <div className="hover-3d w-full flex-1">
            <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#16654A] p-5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-bold uppercase tracking-wider text-[#16654A]">
                  Officer Sign-off
                </span>
                <CheckCircle2
                  className="h-5 w-5 text-[#16654A]"
                  strokeWidth={1.8}
                  aria-hidden="true"
                />
              </div>
              <div className="mt-2 flex items-baseline gap-1.5">
                <span className="tabular-mono text-4xl font-extrabold leading-none text-[#16654A]">
                  {tally.reviewed}
                </span>
                <span className="tabular-mono text-xl font-bold text-[#08131F]">
                  / {tally.total}
                </span>
              </div>
              <p className="mt-2 text-sm font-semibold text-[#2E4F6B]">
                {reviewedPct}% reviewed
                {tally.quarantined > 0
                  ? ` (${tally.quarantined} unverified)`
                  : ""}
              </p>
            </div>
            <div />
            <div />
            <div />
            <div />
            <div />
            <div />
            <div />
            <div />
          </div>

          <div className="liquid-glass-pill liquid-hover-pop flex min-h-[44px] items-center justify-between gap-3 rounded-xl border-[#9FD2BF] px-3.5 py-2">
            <span className="text-sm font-bold text-[#16654A]">Progress</span>
            <progress
              aria-label="Officer review completion"
              className="progress progress-success h-2.5 flex-1"
              value={reviewedPct}
              max={100}
            />
            <span className="tabular-mono text-sm font-extrabold text-[#08131F]">
              {reviewedPct}%
            </span>
          </div>
        </div>
      </div>
    </section>
  );
}
