"use client";

import { formatChainage, formatDistanceKm, severityStyle } from "@/lib/format";
import type {
  CorridorPinDTO,
  CorridorPointDTO,
  CorridorTcsSegmentDTO,
} from "@/lib/types";

interface CorridorFallback2DProps {
  points: CorridorPointDTO[];
  segments?: CorridorPointDTO[][];
  tcsSegments: CorridorTcsSegmentDTO[];
  anomalyPins: CorridorPinDTO[];
  geodesicLengthM: number;
  startChainageM?: number;
  selectedPinId: string | null;
  onSelectPin: (pin: CorridorPinDTO) => void;
  fallbackReason?: string;
}

const TCS_COLORS = [
  "#16314A",
  "#2E4F6B",
  "#16654A",
  "#92400E",
  "#155E75",
  "#5F7F98",
];

export function CorridorFallback2D({
  points,
  segments,
  tcsSegments,
  anomalyPins,
  geodesicLengthM,
  startChainageM = 0,
  selectedPinId,
  onSelectPin,
  fallbackReason,
}: CorridorFallback2DProps) {
  const validSegs = (segments ?? []).filter((seg) => seg.length >= 2);
  const effectiveSegments =
    validSegs.length > 0 ? validSegs : points.length >= 2 ? [points] : [];
  const allPoints = points.length > 0 ? points : effectiveSegments.flat();

  if (allPoints.length === 0) {
    return null;
  }

  const width = 960;
  const height = 576;

  // Plan View box (top section)
  const planPadX = 64;
  const planTop = 44;
  const planBottom = 285;
  const planW = width - planPadX * 2;
  const planH = planBottom - planTop;

  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  let minEle = Infinity;
  let maxEle = -Infinity;

  for (const pt of allPoints) {
    if (pt.x < minX) minX = pt.x;
    if (pt.x > maxX) maxX = pt.x;
    if (pt.y < minY) minY = pt.y;
    if (pt.y > maxY) maxY = pt.y;
    if (pt.ele < minEle) minEle = pt.ele;
    if (pt.ele > maxEle) maxEle = pt.ele;
  }

  const spanX = Math.max(maxX - minX, 1);
  const spanY = Math.max(maxY - minY, 1);
  const planScale = Math.min(planW / spanX, planH / spanY);
  const offsetPlanX = planPadX + (planW - spanX * planScale) / 2;
  const offsetPlanY = planTop + (planH - spanY * planScale) / 2;

  const mapPlan = (x: number, y: number) => ({
    sx: offsetPlanX + (x - minX) * planScale,
    // Northing (+y) increases upward on plan view
    sy: offsetPlanY + (maxY - y) * planScale,
  });

  // Elevation Profile box (bottom section with >= 50px headroom for peak pins)
  const profPadX = 64;
  const profTop = 384;
  const profBottom = 502;
  const profW = width - profPadX * 2;
  const profH = profBottom - profTop;
  const maxCh = Math.max(
    geodesicLengthM,
    allPoints[allPoints.length - 1]?.chainage_m ?? 1,
    1
  );
  const eleDiff = maxEle - minEle;
  const isFlatElevation = eleDiff < 0.1;
  const flatEleLabelVal = Math.abs(minEle) < 0.05 ? 0 : minEle;
  const spanEle = Math.max(eleDiff, 1);

  const mapProfile = (chM: number, ele: number) => ({
    px: profPadX + (Math.min(Math.max(chM, 0), maxCh) / maxCh) * profW,
    py: isFlatElevation
      ? profBottom - profH * 0.35
      : profBottom - ((ele - minEle) / spanEle) * profH,
  });

  const uniqueTcsTypes = Array.from(
    new Set(tcsSegments.map((s) => s.tcs_type))
  );

  const firstPt = effectiveSegments[0]?.[0] ?? allPoints[0];
  const lastSeg = effectiveSegments[effectiveSegments.length - 1];
  const lastPt =
    lastSeg?.[lastSeg.length - 1] ?? allPoints[allPoints.length - 1];
  const startPlan = mapPlan(firstPt.x, firstPt.y);
  const endPlan = mapPlan(lastPt.x, lastPt.y);

  return (
    <div className="drafting-grid flex h-full w-full flex-col justify-start gap-4 p-4 sm:p-6">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-base font-bold text-[#08131F]">
            2D Plan & Elevation Alignment Plot
          </p>
          <p className="text-sm font-medium text-[#2E4F6B]">
            {fallbackReason ||
              "Engineering planimetric centerline and vertical elevation profile."}
          </p>
        </div>
        <span className="tabular-mono liquid-glass-pill liquid-hover-pop rounded-xl px-3.5 py-1.5 text-sm font-bold text-[#08131F]">
          Total Length: {formatDistanceKm(geodesicLengthM)}
        </span>
      </div>

      <div className="liquid-glass-card w-full overflow-hidden rounded-2xl p-1">
        <svg
          data-testid="corridor-2d-fallback"
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label="Highway alignment 2D plan and elevation profile with clickable verification pins"
          className="h-auto w-full select-none rounded-xl"
        >
          <defs>
            <pattern
              id="drafting-subgrid"
              width="24"
              height="24"
              patternUnits="userSpaceOnUse"
            >
              <path
                d="M 24 0 L 0 0 0 24"
                fill="none"
                stroke="#DDE7EE"
                strokeWidth="1"
              />
            </pattern>
          </defs>

          <rect width={width} height={height} fill="#F3F7FA" />
          <rect width={width} height={height} fill="url(#drafting-subgrid)" />

          {/* Section Headings inside SVG */}
          <text
            x={planPadX}
            y={26}
            fill="#08131F"
            fontSize="14"
            fontWeight="700"
          >
            PLAN VIEW (WGS84 ENU CENTERLINE)
          </text>
          <text
            x={profPadX}
            y={328}
            fill="#16314A"
            fontSize="14"
            fontWeight="700"
          >
            {isFlatElevation
              ? `VERTICAL ELEVATION PROFILE & TCS BANDS: Flat elevation (${flatEleLabelVal.toFixed(1)} m)`
              : `VERTICAL ELEVATION PROFILE & TCS BANDS (${minEle.toFixed(1)} m to ${maxEle.toFixed(1)} m)`}
          </text>

          {/* Divider */}
          <line
            x1={24}
            y1={302}
            x2={width - 24}
            y2={302}
            stroke="#A9BDC9"
            strokeWidth="1.5"
          />

          {/* Plan Centerline */}
          {effectiveSegments.map((seg, segIdx) => {
            const segPts = seg
              .map((pt) => {
                const { sx, sy } = mapPlan(pt.x, pt.y);
                return `${sx.toFixed(1)},${sy.toFixed(1)}`;
              })
              .join(" ");
            return (
              <polyline
                key={`plan-seg-${segIdx}`}
                fill="none"
                stroke="#16314A"
                strokeWidth="3.5"
                strokeLinecap="round"
                strokeLinejoin="round"
                points={segPts}
              />
            );
          })}

          {/* Start / End Markers */}
          <circle cx={startPlan.sx} cy={startPlan.sy} r={6} fill="#16654A" />
          <text
            x={startPlan.sx + 10}
            y={startPlan.sy + 4}
            fill="#16654A"
            fontSize="14"
            fontWeight="700"
          >
            {formatChainage(startChainageM)}
          </text>

          <circle cx={endPlan.sx} cy={endPlan.sy} r={6} fill="#991B1B" />
          <text
            x={Math.min(endPlan.sx + 10, width - 110)}
            y={endPlan.sy + 4}
            fill="#991B1B"
            fontSize="14"
            fontWeight="700"
          >
            {formatChainage(startChainageM + geodesicLengthM)}
          </text>

          {/* Plan Anomaly Pins */}
          {anomalyPins.map((pin) => {
            const { sx, sy } = mapPlan(pin.x, pin.y);
            const sev = severityStyle(pin.severity);
            const isSelected = selectedPinId === pin.finding_id;
            return (
              <g
                key={`plan-${pin.finding_id}`}
                tabIndex={0}
                role="button"
                aria-label={`${pin.severity} finding ${pin.rule_id} at ${formatChainage(
                  pin.chainage_m
                )}`}
                onClick={() => onSelectPin(pin)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelectPin(pin);
                  }
                }}
                className="cursor-pointer"
              >
                {isSelected ? (
                  <circle
                    cx={sx}
                    cy={sy}
                    r={14}
                    fill="none"
                    stroke="#2E4F6B"
                    strokeWidth="2.5"
                  />
                ) : null}
                <circle
                  cx={sx}
                  cy={sy}
                  r={isSelected ? 8.5 : 7}
                  fill={sev.hex}
                  stroke="#FFFFFF"
                  strokeWidth="2"
                />
              </g>
            );
          })}

          {/* Elevation Profile Fill & Line */}
          {effectiveSegments.map((seg, segIdx) => {
            const segProfPts = seg
              .map((pt) => {
                const { px, py } = mapProfile(pt.chainage_m, pt.ele);
                return `${px.toFixed(1)},${py.toFixed(1)}`;
              })
              .join(" ");
            const firstProf = mapProfile(seg[0].chainage_m, seg[0].ele);
            const lastProf = mapProfile(
              seg[seg.length - 1].chainage_m,
              seg[seg.length - 1].ele
            );
            const areaPoints = `${firstProf.px.toFixed(1)},${profBottom} ${segProfPts} ${lastProf.px.toFixed(
              1
            )},${profBottom}`;
            return (
              <g key={`prof-seg-${segIdx}`}>
                <polygon points={areaPoints} fill="#DDE7EE" opacity="0.88" />
                <polyline
                  fill="none"
                  stroke="#2E4F6B"
                  strokeWidth="2.5"
                  strokeLinejoin="round"
                  points={segProfPts}
                />
              </g>
            );
          })}

          {/* Baseline Axis */}
          <line
            x1={profPadX}
            y1={profBottom}
            x2={profPadX + profW}
            y2={profBottom}
            stroke="#5F7F98"
            strokeWidth="1.5"
          />

          {/* TCS Bands Strip */}
          {tcsSegments.map((seg) => {
            const colorIdx = uniqueTcsTypes.indexOf(seg.tcs_type);
            const bandColor =
              TCS_COLORS[(colorIdx >= 0 ? colorIdx : 0) % TCS_COLORS.length];
            const x1 = profPadX + (Math.max(0, seg.start_ch_m) / maxCh) * profW;
            const x2 =
              profPadX + (Math.min(maxCh, seg.end_ch_m) / maxCh) * profW;
            const segW = Math.max(x2 - x1, 4);
            return (
              <g key={seg.id}>
                <rect
                  x={x1}
                  y={profBottom + 10}
                  width={segW}
                  height={14}
                  rx={3}
                  fill={bandColor}
                />
                {segW >= 54 ? (
                  <text
                    x={x1 + segW / 2}
                    y={profBottom + 40}
                    textAnchor="middle"
                    fill="#08131F"
                    fontSize="14"
                    fontWeight="700"
                  >
                    {seg.tcs_type}
                  </text>
                ) : null}
              </g>
            );
          })}

          {/* Profile Anomaly Pins */}
          {anomalyPins.map((pin) => {
            const matchedPt =
              allPoints.reduce((best, cur) =>
                Math.abs(cur.chainage_m - pin.chainage_m) <
                Math.abs(best.chainage_m - pin.chainage_m)
                  ? cur
                  : best
              ) ?? allPoints[0];
            const { px, py } = mapProfile(pin.chainage_m, matchedPt.ele);
            const sev = severityStyle(pin.severity);
            const isSelected = selectedPinId === pin.finding_id;
            return (
              <g
                key={`prof-${pin.finding_id}`}
                tabIndex={0}
                role="button"
                aria-label={`${pin.severity} profile marker ${pin.rule_id} at ${formatChainage(
                  pin.chainage_m
                )}`}
                onClick={() => onSelectPin(pin)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelectPin(pin);
                  }
                }}
                className="cursor-pointer"
              >
                <line
                  x1={px}
                  y1={py}
                  x2={px}
                  y2={py - 28}
                  stroke={sev.hex}
                  strokeWidth={isSelected ? "3" : "2"}
                />
                <circle
                  cx={px}
                  cy={py - 32}
                  r={isSelected ? 8 : 6.5}
                  fill={sev.hex}
                  stroke={isSelected ? "#08131F" : "#FFFFFF"}
                  strokeWidth="2"
                />
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
