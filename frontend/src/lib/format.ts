import type {
  IrcStandardSetting,
  ParseStatusType,
  ReviewStatusType,
  SeverityType,
  SuiteType,
  TerrainClassType,
} from "./types";

export function formatChainage(chainageM: number | null | undefined): string {
  if (chainageM === null || chainageM === undefined || Number.isNaN(chainageM)) {
    return "General";
  }
  const absVal = Math.abs(chainageM);
  const km = Math.floor(absVal / 1000);
  const rem = Math.round(absVal % 1000);
  const safeKm = rem === 1000 ? km + 1 : km;
  const safeRem = rem === 1000 ? 0 : rem;
  const sign = chainageM < 0 ? "-" : "";
  return `${sign}Km ${safeKm}+${String(safeRem).padStart(3, "0")}`;
}

export function formatBytesToMb(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return "0.00 MB";
  }
  const mb = bytes / (1024 * 1024);
  if (mb < 0.01) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${mb.toFixed(2)} MB`;
}

export function formatDistanceKm(meters: number): string {
  if (!Number.isFinite(meters)) return "0.000 km";
  return `${(meters / 1000).toFixed(3)} km`;
}

export function formatIrcLabel(
  code: string | IrcStandardSetting | null | undefined
): string {
  if (!code || code === "AUTO") return "Auto-Detect (Schedule D)";
  if (code === "IRC_SP_73_2018") return "IRC:SP:73-2018 (2-Lane Paved)";
  if (code === "IRC_SP_84_2019") return "IRC:SP:84-2019 (4-Lane Highway)";
  return code;
}

export function formatTerrainLabel(
  terrain: TerrainClassType | null | undefined
): string {
  if (!terrain || terrain === "UNKNOWN") return "Unclassified";
  if (terrain === "PLAIN_ROLLING") return "Plain & Rolling";
  if (terrain === "MOUNTAINOUS_STEEP") return "Mountainous & Steep";
  return terrain;
}

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "Not recorded";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString("en-IN", {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatSuiteLabel(suite: SuiteType): string {
  switch (suite) {
    case "CHAINAGE":
      return "Suite A: Chainage";
    case "GEOMETRY":
      return "Suite B: Geometry";
    case "RECONCILIATION":
      return "Suite C: Reconciliation";
    case "PAVEMENT":
      return "Suite D: Pavement";
    case "BOQ":
      return "Suite E: BOQ";
  }
}

export function severityStyle(severity: SeverityType): {
  bg: string;
  text: string;
  border: string;
  hex: string;
  label: string;
} {
  switch (severity) {
    case "CRITICAL":
      return {
        bg: "bg-[#FDF2F2]/92",
        text: "text-[#991B1B]",
        border: "border-[#E5B4B8]",
        hex: "#991B1B",
        label: "CRITICAL",
      };
    case "MAJOR":
      return {
        bg: "bg-[#FEF7EC]/92",
        text: "text-[#92400E]",
        border: "border-[#E6C896]",
        hex: "#92400E",
        label: "MAJOR",
      };
    case "MINOR":
      return {
        bg: "bg-[#EEF4F8]/92",
        text: "text-[#16314A]",
        border: "border-[#A9BDC9]",
        hex: "#2E4F6B",
        label: "MINOR",
      };
    case "ADVISORY":
      return {
        bg: "bg-[#EDF6F9]/92",
        text: "text-[#155E75]",
        border: "border-[#A5CBD6]",
        hex: "#155E75",
        label: "ADVISORY",
      };
  }
}

export function reviewStatusStyle(status: ReviewStatusType): {
  bg: string;
  text: string;
  border: string;
  label: string;
} {
  switch (status) {
    case "ACCEPTED":
      return {
        bg: "bg-[#EDF7F3]/92",
        text: "text-[#16654A]",
        border: "border-[#9FD2BF]",
        label: "ACCEPTED",
      };
    case "OVERRIDDEN":
      return {
        bg: "bg-[#FEF7EC]/92",
        text: "text-[#92400E]",
        border: "border-[#E6C896]",
        label: "OVERRIDDEN",
      };
    case "NOT_APPLICABLE":
      return {
        bg: "bg-[#EEF4F8]/92",
        text: "text-[#2E4F6B]",
        border: "border-[#A9BDC9]",
        label: "NOT APPLICABLE",
      };
    case "PENDING":
      return {
        bg: "bg-[#F5F8FA]/92",
        text: "text-[#08131F]",
        border: "border-[#A9BDC9]",
        label: "PENDING",
      };
  }
}

export function parseStatusStyle(status: ParseStatusType): {
  bg: string;
  text: string;
  border: string;
} {
  switch (status) {
    case "PARSED":
      return {
        bg: "bg-[#EDF7F3]/92",
        text: "text-[#16654A]",
        border: "border-[#9FD2BF]",
      };
    case "PARTIAL":
      return {
        bg: "bg-[#FEF7EC]/92",
        text: "text-[#92400E]",
        border: "border-[#E6C896]",
      };
    case "FAILED":
      return {
        bg: "bg-[#FDF2F2]/92",
        text: "text-[#991B1B]",
        border: "border-[#E5B4B8]",
      };
    case "PENDING":
      return {
        bg: "bg-[#EEF4F8]/92",
        text: "text-[#2E4F6B]",
        border: "border-[#A9BDC9]",
      };
  }
}

export function formatPct(ratio: number): string {
  if (!Number.isFinite(ratio)) return "0.0%";
  const normalized = ratio <= 1 ? ratio * 100 : ratio;
  return `${normalized.toFixed(1)}%`;
}

const HUMAN_LABEL_MAP: Record<string, string> = {
  IRC_SP_84_2019: "IRC:SP:84-2019",
  IRC_SP_73_2018: "IRC:SP:73-2018",
  PLAIN_ROLLING: "Plain & Rolling",
  MOUNTAINOUS_STEEP: "Mountainous & Steep",
  DRAFT_DPR: "Draft DPR",
  PAVEMENT_DESIGN: "Pavement Design Report",
  TCS_DRAWING: "TCS Drawing",
  TCS_SCHEDULE: "TCS Schedule",
  SCHEDULE_A: "Schedule A",
  SCHEDULE_B: "Schedule B",
  SCHEDULE_C: "Schedule C",
  SCHEDULE_D: "Schedule D",
  APPRAISAL_PPT: "Appraisal PPT",
  TRAFFIC_SURVEY: "Traffic Survey",
  COST_ESTIMATE: "Cost Estimate",
  CURVE_REPORT: "Curve Report",
  ALIGNMENT_KMZ: "Alignment KMZ",
};

const RAW_ENUM_RE = new RegExp(
  `\\b(${Object.keys(HUMAN_LABEL_MAP).join("|")})\\b`,
  "g"
);

export function formatReadableText(text: string | null | undefined): string {
  if (!text) return "";
  return text
    .replace(/\s*\[Source:[^\]]*\]/g, "")
    .replace(RAW_ENUM_RE, (tok) => HUMAN_LABEL_MAP[tok] ?? tok)
    .replace(/\bkm\/h\b/gi, "kmph")
    .replace(/([A-Za-z0-9_.\-()])\s+!(\d+)/g, "$1!$2")
    .replace(/\b(on\s+)?Curve\s+\(([^()]+?\([^()]+\))\)/gi, (_, p1, p2) => `${p1 ?? ""}Curve ${p2}`)
    .replace(/[\u2013\u2014]/g, "-")
    .replace(/\s{2,}/g, " ")
    .trim();
}
