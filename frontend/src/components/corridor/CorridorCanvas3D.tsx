"use client";

import {
  Component,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Canvas, useFrame } from "@react-three/fiber";
import { Line, OrbitControls } from "@react-three/drei";
import { RotateCcw } from "lucide-react";
import * as THREE from "three";
import { formatChainage, severityStyle } from "@/lib/format";
import type {
  CorridorPinDTO,
  CorridorPointDTO,
  CorridorTcsSegmentDTO,
  SeverityType,
} from "@/lib/types";
import { CorridorFallback2D } from "./CorridorFallback2D";

interface CorridorCanvas3DProps {
  points: CorridorPointDTO[];
  segments?: CorridorPointDTO[][];
  tcsSegments: CorridorTcsSegmentDTO[];
  anomalyPins: CorridorPinDTO[];
  geodesicLengthM: number;
  startChainageM?: number;
  selectedPinId: string | null;
  onSelectPin: (pin: CorridorPinDTO) => void;
}

const TCS_BAND_COLORS = [
  "#16314A",
  "#2E4F6B",
  "#16654A",
  "#92400E",
  "#155E75",
  "#5F7F98",
];

const SEVERITY_RANK: Record<SeverityType, number> = {
  CRITICAL: 0,
  MAJOR: 1,
  MINOR: 2,
  ADVISORY: 3,
};

const CLUSTER_RADIUS_M = 150;

interface WebGlBoundaryProps {
  fallback: ReactNode;
  children: ReactNode;
}

interface WebGlBoundaryState {
  hasError: boolean;
}

class WebGlErrorBoundary extends Component<
  WebGlBoundaryProps,
  WebGlBoundaryState
> {
  state: WebGlBoundaryState = { hasError: false };

  static getDerivedStateFromError(): WebGlBoundaryState {
    return { hasError: true };
  }

  render() {
    if (this.state.hasError) {
      return this.props.fallback;
    }
    return this.props.children;
  }
}

interface NormalizedTransform {
  midX: number;
  midY: number;
  minZ: number;
  scaleH: number;
  scaleV: number;
}

interface PinClusterGroup {
  id: string;
  pins: CorridorPinDTO[];
  primaryPin: CorridorPinDTO;
  pos: [number, number, number];
  stemHeight: number;
}

interface ChainageTickMarker {
  id: string;
  chainageM: number;
  label: string;
  pos: [number, number, number];
}

function toSceneVec(
  x: number,
  y: number,
  z: number,
  tf: NormalizedTransform
): [number, number, number] {
  return [
    (x - tf.midX) * tf.scaleH,
    (z - tf.minZ) * tf.scaleV + 0.38,
    -(y - tf.midY) * tf.scaleH,
  ];
}

function sampleSegmentAtChainage(
  points: CorridorPointDTO[],
  targetCh: number,
  tf: NormalizedTransform
): [number, number, number] | null {
  for (let i = 0; i < points.length - 1; i++) {
    const a = points[i];
    const b = points[i + 1];
    if (
      (a.chainage_m <= targetCh && targetCh <= b.chainage_m) ||
      (b.chainage_m <= targetCh && targetCh <= a.chainage_m)
    ) {
      const span = b.chainage_m - a.chainage_m;
      const t = Math.abs(span) > 1e-6 ? (targetCh - a.chainage_m) / span : 0;
      const ix = a.x + t * (b.x - a.x);
      const iy = a.y + t * (b.y - a.y);
      const iz = a.z + t * (b.z - a.z);
      return toSceneVec(ix, iy, iz, tf);
    }
  }
  return null;
}

function interpolateSegmentPoints(
  points: CorridorPointDTO[],
  startCh: number,
  endCh: number,
  tf: NormalizedTransform
): [number, number, number][] {
  if (points.length < 2) return [];
  const segMin = Math.min(points[0].chainage_m, points[points.length - 1].chainage_m);
  const segMax = Math.max(points[0].chainage_m, points[points.length - 1].chainage_m);
  const lo = Math.max(Math.min(startCh, endCh), segMin);
  const hi = Math.min(Math.max(startCh, endCh), segMax);
  if (hi - lo <= 1e-6) return [];

  const out: [number, number, number][] = [];
  const first = sampleSegmentAtChainage(points, lo, tf);
  if (first) out.push(first);
  for (const pt of points) {
    if (pt.chainage_m > lo && pt.chainage_m < hi) {
      out.push(toSceneVec(pt.x, pt.y, pt.z, tf));
    }
  }
  const last = sampleSegmentAtChainage(points, hi, tf);
  if (last) out.push(last);

  return out;
}

function buildExtrudedRibbonGeometry(
  rawPts: [number, number, number][],
  halfWidth: number,
  thickness: number,
  yOffset: number
): THREE.BufferGeometry | null {
  const pts: [number, number, number][] = [];
  for (const pt of rawPts) {
    const prev = pts[pts.length - 1];
    if (
      !prev ||
      Math.hypot(pt[0] - prev[0], pt[1] - prev[1], pt[2] - prev[2]) > 1e-4
    ) {
      pts.push([pt[0], pt[1] + yOffset, pt[2]]);
    }
  }
  if (pts.length < 2) return null;

  const leftTop: [number, number, number][] = [];
  const rightTop: [number, number, number][] = [];
  const leftBot: [number, number, number][] = [];
  const rightBot: [number, number, number][] = [];

  for (let i = 0; i < pts.length; i++) {
    const prev = pts[Math.max(0, i - 1)];
    const next = pts[Math.min(pts.length - 1, i + 1)];
    let dx = next[0] - prev[0];
    let dz = next[2] - prev[2];
    const len = Math.hypot(dx, dz);
    if (len < 1e-6) {
      dx = 1;
      dz = 0;
    } else {
      dx /= len;
      dz /= len;
    }
    const nx = -dz;
    const nz = dx;

    const [cx, cy, cz] = pts[i];
    leftTop.push([cx + nx * halfWidth, cy, cz + nz * halfWidth]);
    rightTop.push([cx - nx * halfWidth, cy, cz - nz * halfWidth]);
    leftBot.push([cx + nx * (halfWidth * 1.08), cy - thickness, cz + nz * (halfWidth * 1.08)]);
    rightBot.push([cx - nx * (halfWidth * 1.08), cy - thickness, cz - nz * (halfWidth * 1.08)]);
  }

  const positions: number[] = [];
  const pushTri = (
    a: [number, number, number],
    b: [number, number, number],
    c: [number, number, number]
  ) => {
    positions.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
  };

  for (let i = 0; i < pts.length - 1; i++) {
    // Top roadway face
    pushTri(leftTop[i], rightTop[i], rightTop[i + 1]);
    pushTri(leftTop[i], rightTop[i + 1], leftTop[i + 1]);

    // Left shoulder bevel
    pushTri(leftBot[i], leftTop[i], leftTop[i + 1]);
    pushTri(leftBot[i], leftTop[i + 1], leftBot[i + 1]);

    // Right shoulder bevel
    pushTri(rightTop[i], rightBot[i], rightBot[i + 1]);
    pushTri(rightTop[i], rightBot[i + 1], rightBot[i + 1]);
  }

  const geom = new THREE.BufferGeometry();
  geom.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geom.computeVertexNormals();
  return geom;
}

function clusterAnomalyPins(
  anomalyPins: CorridorPinDTO[],
  tf: NormalizedTransform
): PinClusterGroup[] {
  if (anomalyPins.length === 0) return [];
  const sortedByCh = [...anomalyPins].sort((a, b) => a.chainage_m - b.chainage_m);
  const rawClusters: { anchor: CorridorPinDTO; pins: CorridorPinDTO[] }[] = [];

  for (const pin of sortedByCh) {
    let targetCluster: { anchor: CorridorPinDTO; pins: CorridorPinDTO[] } | null =
      null;
    let bestDist = Infinity;

    for (const cluster of rawClusters) {
      const chDist = Math.abs(pin.chainage_m - cluster.anchor.chainage_m);
      const xyDist = Math.hypot(
        pin.x - cluster.anchor.x,
        pin.y - cluster.anchor.y
      );
      if (chDist <= CLUSTER_RADIUS_M || xyDist <= CLUSTER_RADIUS_M) {
        const d = Math.min(chDist, xyDist);
        if (d < bestDist) {
          bestDist = d;
          targetCluster = cluster;
        }
      }
    }

    if (targetCluster) {
      targetCluster.pins.push(pin);
    } else {
      rawClusters.push({ anchor: pin, pins: [pin] });
    }
  }

  return rawClusters.map((cluster, idx) => {
    const orderedPins = [...cluster.pins].sort((a, b) => {
      const rankDiff = SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity];
      if (rankDiff !== 0) return rankDiff;
      return a.chainage_m - b.chainage_m;
    });
    const primaryPin = orderedPins[0];

    let sumX = 0;
    let sumY = 0;
    let sumZ = 0;
    for (const p of orderedPins) {
      sumX += p.x;
      sumY += p.y;
      sumZ += p.z;
    }
    const n = orderedPins.length;
    const pos = toSceneVec(sumX / n, sumY / n, sumZ / n, tf);
    const stemHeight = n > 1 ? 2.85 + (idx % 2) * 0.35 : 2.15 + (idx % 3) * 0.35;

    return {
      id: orderedPins.map((p) => p.finding_id).join("|"),
      pins: orderedPins,
      primaryPin,
      pos,
      stemHeight,
    };
  });
}

function formatTickKmLabel(chainageM: number, startChainageM = 0): string {
  const stationM = chainageM + startChainageM;
  const nearestKm = Math.round(stationM / 1000);
  if (startChainageM > 0 || Math.abs(stationM - nearestKm * 1000) <= 60) {
    return `Km ${nearestKm}`;
  }
  return formatChainage(stationM);
}

function buildChainageTicks(
  effectiveSegments: CorridorPointDTO[][],
  allPoints: CorridorPointDTO[],
  tf: NormalizedTransform,
  startChainageM = 0
): ChainageTickMarker[] {
  if (allPoints.length < 2) return [];
  let minCh = Infinity;
  let maxCh = -Infinity;
  for (const pt of allPoints) {
    if (pt.chainage_m < minCh) minCh = pt.chainage_m;
    if (pt.chainage_m > maxCh) maxCh = pt.chainage_m;
  }
  const span = maxCh - minCh;
  if (!Number.isFinite(span) || span <= 100) return [];

  const candidateSteps = [
    500, 1000, 2000, 5000, 10000, 15000, 20000, 25000, 50000,
  ];
  const step =
    candidateSteps.find((s) => Math.floor(span / s) <= 6) ?? 50000;

  const targetChainages: number[] = [minCh];
  const firstStep = Math.ceil(minCh / step) * step;
  for (let ch = firstStep; ch <= maxCh; ch += step) {
    if (ch - minCh > step * 0.32 && maxCh - ch > step * 0.32) {
      targetChainages.push(ch);
    }
  }
  targetChainages.push(maxCh);

  const ticks: ChainageTickMarker[] = [];
  for (const ch of targetChainages) {
    let pos: [number, number, number] | null = null;
    for (const seg of effectiveSegments) {
      pos = sampleSegmentAtChainage(seg, ch, tf);
      if (pos) break;
    }
    if (!pos) {
      const closest = allPoints.reduce((best, cur) =>
        Math.abs(cur.chainage_m - ch) < Math.abs(best.chainage_m - ch)
          ? cur
          : best
      );
      pos = toSceneVec(closest.x, closest.y, closest.z, tf);
    }
    ticks.push({
      id: `tick-${Math.round(ch)}`,
      chainageM: ch,
      label: formatTickKmLabel(ch, startChainageM),
      pos,
    });
  }
  return ticks;
}

function createClusterBadgeTexture(
  count: number,
  accentHex: string
): THREE.CanvasTexture | null {
  if (typeof document === "undefined") return null;
  const canvas = document.createElement("canvas");
  canvas.width = 160;
  canvas.height = 160;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  ctx.clearRect(0, 0, 160, 160);

  // Outer luminous ring
  ctx.beginPath();
  ctx.arc(80, 80, 62, 0, Math.PI * 2);
  ctx.fillStyle = "rgba(247, 250, 252, 0.96)";
  ctx.fill();
  ctx.lineWidth = 8;
  ctx.strokeStyle = accentHex;
  ctx.stroke();

  // Inner Arctic Harbor medallion
  const grad = ctx.createLinearGradient(28, 28, 132, 132);
  grad.addColorStop(0, "#08131F");
  grad.addColorStop(0.55, "#16314A");
  grad.addColorStop(1, "#2E4F6B");
  ctx.beginPath();
  ctx.arc(80, 80, 50, 0, Math.PI * 2);
  ctx.fillStyle = grad;
  ctx.fill();

  // Count numeral
  ctx.fillStyle = "#FFFFFF";
  ctx.font = "800 54px Inter, system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(String(count), 80, 83);

  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  return texture;
}

function createTickLabelTexture(label: string): THREE.CanvasTexture | null {
  if (typeof document === "undefined") return null;
  const canvas = document.createElement("canvas");
  canvas.width = 280;
  canvas.height = 92;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  ctx.clearRect(0, 0, 280, 92);

  // Frosted pill background
  const x = 8;
  const y = 10;
  const w = 264;
  const h = 72;
  const r = 18;

  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();

  const grad = ctx.createLinearGradient(x, y, x + w, y + h);
  grad.addColorStop(0, "rgba(255, 255, 255, 0.98)");
  grad.addColorStop(1, "rgba(232, 239, 243, 0.96)");
  ctx.fillStyle = grad;
  ctx.fill();

  ctx.lineWidth = 3.5;
  ctx.strokeStyle = "#5F7F98";
  ctx.stroke();

  ctx.fillStyle = "#08131F";
  ctx.font = "800 34px JetBrains Mono, ui-monospace, monospace";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(label, 140, 47);

  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  return texture;
}

function ClusterBeacon({
  cluster,
  selectedPinId,
  onSelectPin,
}: {
  cluster: PinClusterGroup;
  selectedPinId: string | null;
  onSelectPin: (pin: CorridorPinDTO) => void;
}) {
  const haloRef = useRef<THREE.Mesh | null>(null);
  const count = cluster.pins.length;
  const sev = severityStyle(cluster.primaryPin.severity);
  const selectedIdx = cluster.pins.findIndex(
    (p) => p.finding_id === selectedPinId
  );
  const isSelected = selectedIdx >= 0;

  const badgeTexture = useMemo(() => {
    if (count <= 1) return null;
    return createClusterBadgeTexture(count, sev.hex);
  }, [count, sev.hex]);

  useEffect(() => {
    return () => {
      badgeTexture?.dispose();
    };
  }, [badgeTexture]);

  useFrame((_, delta) => {
    if (haloRef.current) {
      haloRef.current.rotation.z += delta * 0.9;
      haloRef.current.rotation.y += delta * 0.45;
    }
  });

  const handleBeaconClick = () => {
    if (count > 1 && isSelected) {
      const nextPin = cluster.pins[(selectedIdx + 1) % count];
      onSelectPin(nextPin);
    } else {
      onSelectPin(cluster.primaryPin);
    }
  };

  const headY = cluster.stemHeight + 0.42;

  return (
    <group position={cluster.pos}>
      {/* Deck Plinth Footing */}
      <mesh position={[0, 0.04, 0]}>
        <cylinderGeometry args={[0.24, 0.3, 0.08, 16]} />
        <meshStandardMaterial
          color={sev.hex}
          emissive={sev.hex}
          emissiveIntensity={0.35}
          roughness={0.25}
          metalness={0.3}
        />
      </mesh>

      {/* Luminous Vertical Stem */}
      <mesh position={[0, cluster.stemHeight / 2, 0]}>
        <cylinderGeometry args={[0.055, 0.055, cluster.stemHeight, 12]} />
        <meshStandardMaterial
          color={sev.hex}
          emissive={sev.hex}
          emissiveIntensity={0.28}
          roughness={0.22}
          metalness={0.25}
        />
      </mesh>

      {/* Glowing Inner Crystal Core */}
      <mesh position={[0, headY, 0]} scale={isSelected ? 1.25 : 1}>
        <octahedronGeometry args={[count > 1 ? 0.25 : 0.19, 0]} />
        <meshStandardMaterial
          color="#FFFFFF"
          emissive={sev.hex}
          emissiveIntensity={1.15}
          roughness={0.15}
        />
      </mesh>

      {/* Translucent Liquid-Glass Octahedron Beacon */}
      <mesh
        position={[0, headY, 0]}
        scale={isSelected ? 1.32 : 1}
        onClick={(event) => {
          event.stopPropagation();
          handleBeaconClick();
        }}
        onPointerOver={() => {
          document.body.style.cursor = "pointer";
        }}
        onPointerOut={() => {
          document.body.style.cursor = "auto";
        }}
      >
        <octahedronGeometry args={[count > 1 ? 0.56 : 0.45, 0]} />
        <meshPhysicalMaterial
          color={sev.hex}
          emissive={sev.hex}
          emissiveIntensity={isSelected ? 0.42 : 0.2}
          clearcoat={1}
          clearcoatRoughness={0.08}
          roughness={0.12}
          metalness={0.08}
          transmission={0.35}
          thickness={0.5}
          ior={1.45}
          transparent
          opacity={0.94}
        />
      </mesh>

      {/* Rotating Luminous Halo Torus Ring for Clustered Beacons */}
      {count > 1 ? (
        <mesh
          ref={haloRef}
          position={[0, headY, 0]}
          rotation={[Math.PI / 2.6, 0.3, 0]}
        >
          <torusGeometry args={[0.84, 0.048, 12, 36]} />
          <meshStandardMaterial
            color="#A9BDC9"
            emissive={sev.hex}
            emissiveIntensity={0.6}
            roughness={0.18}
            metalness={0.4}
          />
        </mesh>
      ) : null}

      {/* Active Selection Ring */}
      {isSelected ? (
        <mesh position={[0, headY, 0]} rotation={[Math.PI / 2, 0, 0]}>
          <torusGeometry args={[count > 1 ? 1.06 : 0.78, 0.055, 12, 36]} />
          <meshStandardMaterial
            color="#08131F"
            emissive="#5F7F98"
            emissiveIntensity={0.85}
            roughness={0.15}
          />
        </mesh>
      ) : null}

      {/* Procedural CanvasTexture Cluster Count Badge */}
      {count > 1 && badgeTexture ? (
        <sprite position={[0, headY + 1.08, 0]} scale={[1.05, 1.05, 1]}>
          <spriteMaterial map={badgeTexture} transparent depthTest={false} />
        </sprite>
      ) : null}
    </group>
  );
}

function ChainageTickPost({ tick }: { tick: ChainageTickMarker }) {
  const labelTexture = useMemo(
    () => createTickLabelTexture(tick.label),
    [tick.label]
  );

  useEffect(() => {
    return () => {
      labelTexture?.dispose();
    };
  }, [labelTexture]);

  const [tx, ty, tz] = tick.pos;
  const postHeight = Math.max(ty + 0.55, 0.8);

  return (
    <group position={[tx, 0, tz]}>
      <mesh position={[0, postHeight / 2, 0]}>
        <cylinderGeometry args={[0.032, 0.032, postHeight, 8]} />
        <meshStandardMaterial
          color="#5F7F98"
          emissive="#A9BDC9"
          emissiveIntensity={0.22}
          roughness={0.25}
        />
      </mesh>
      <mesh position={[0, 0.02, 0]}>
        <cylinderGeometry args={[0.14, 0.16, 0.04, 12]} />
        <meshStandardMaterial color="#16314A" roughness={0.3} />
      </mesh>
      {labelTexture ? (
        <sprite position={[0, postHeight + 0.52, 0]} scale={[2.25, 0.74, 1]}>
          <spriteMaterial map={labelTexture} transparent depthTest={false} />
        </sprite>
      ) : null}
    </group>
  );
}

function CorridorSceneContent({
  points,
  segments,
  tcsSegments,
  anomalyPins,
  startChainageM = 0,
  selectedPinId,
  onSelectPin,
  onClusterCountChange,
}: {
  points: CorridorPointDTO[];
  segments?: CorridorPointDTO[][];
  tcsSegments: CorridorTcsSegmentDTO[];
  anomalyPins: CorridorPinDTO[];
  startChainageM?: number;
  selectedPinId: string | null;
  onSelectPin: (pin: CorridorPinDTO) => void;
  onClusterCountChange?: (count: number) => void;
}) {
  const {
    lineSegments,
    shadowSegments,
    deckGeometries,
    tcsGeometries,
    tcsPolylines,
    clusters,
    chainageTicks,
  } = useMemo(() => {
    const validSegs = (segments ?? []).filter((seg) => seg.length >= 2);
    const effectiveSegments =
      validSegs.length > 0 ? validSegs : points.length >= 2 ? [points] : [];
    const allPoints = points.length > 0 ? points : effectiveSegments.flat();

    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;

    for (const pt of allPoints) {
      if (pt.x < minX) minX = pt.x;
      if (pt.x > maxX) maxX = pt.x;
      if (pt.y < minY) minY = pt.y;
      if (pt.y > maxY) maxY = pt.y;
      if (pt.z < minZ) minZ = pt.z;
      if (pt.z > maxZ) maxZ = pt.z;
    }

    if (!Number.isFinite(minX)) {
      minX = 0;
      maxX = 0;
      minY = 0;
      maxY = 0;
      minZ = 0;
      maxZ = 0;
    }

    const hSpan = Math.max(maxX - minX, maxY - minY, 100);
    const scaleH = 22 / hSpan;
    const zDiff = maxZ - minZ;
    const flatElevation = zDiff < 0.1;
    const zSpan = Math.max(zDiff, 1);
    const scaleV = flatElevation
      ? 1
      : Math.min(Math.max(4.5 / zSpan, scaleH * 15), scaleH * 150);

    const tf: NormalizedTransform = {
      midX: (minX + maxX) / 2,
      midY: (minY + maxY) / 2,
      minZ,
      scaleH,
      scaleV,
    };

    const lines = effectiveSegments.map((seg) =>
      seg.map((pt) => toSceneVec(pt.x, pt.y, pt.z, tf))
    );
    const shadows = lines.map((segPts) =>
      segPts.map(([sx, , sz]) => [sx, 0.03, sz] as [number, number, number])
    );

    const decks = lines
      .map((segPts) => buildExtrudedRibbonGeometry(segPts, 0.34, 0.14, 0))
      .filter((g): g is THREE.BufferGeometry => g !== null);

    const uniqueTypes = Array.from(
      new Set(tcsSegments.map((seg) => seg.tcs_type))
    );
    const bands: {
      id: string;
      points: [number, number, number][];
      color: string;
      widthScale: number;
    }[] = [];

    for (const seg of tcsSegments) {
      const cIdx = uniqueTypes.indexOf(seg.tcs_type);
      const color =
        TCS_BAND_COLORS[(cIdx >= 0 ? cIdx : 0) % TCS_BAND_COLORS.length];
      const cw = seg.carriageway_width_m ?? 7.5;
      const widthScale = Math.min(Math.max(cw / 15, 0.38), 0.72);
      effectiveSegments.forEach((alnSeg, segIdx) => {
        const pts = interpolateSegmentPoints(
          alnSeg,
          seg.start_ch_m,
          seg.end_ch_m,
          tf
        ).map(([bx, by, bz]) => [bx, by + 0.05, bz] as [number, number, number]);
        if (pts.length >= 2) {
          bands.push({
            id: `${seg.id}-${segIdx}`,
            points: pts,
            color,
            widthScale,
          });
        }
      });
    }

    const tcsRibbonGeoms = bands
      .map((band) => {
        const geom = buildExtrudedRibbonGeometry(
          band.points,
          band.widthScale,
          0.07,
          0.03
        );
        return geom ? { id: band.id, geom, color: band.color } : null;
      })
      .filter(
        (
          item
        ): item is { id: string; geom: THREE.BufferGeometry; color: string } =>
          item !== null
      );

    const clusteredPins = clusterAnomalyPins(anomalyPins, tf);
    const ticks = buildChainageTicks(effectiveSegments, allPoints, tf, startChainageM);

    return {
      lineSegments: lines,
      shadowSegments: shadows,
      deckGeometries: decks,
      tcsGeometries: tcsRibbonGeoms,
      tcsPolylines: bands,
      clusters: clusteredPins,
      chainageTicks: ticks,
    };
  }, [points, segments, tcsSegments, anomalyPins, startChainageM]);

  useEffect(() => {
    onClusterCountChange?.(clusters.length);
  }, [clusters.length, onClusterCountChange]);

  useEffect(() => {
    return () => {
      deckGeometries.forEach((g) => g.dispose());
      tcsGeometries.forEach((item) => item.geom.dispose());
    };
  }, [deckGeometries, tcsGeometries]);

  return (
    <>
      {/* Offline Studio & Rim Lighting */}
      <hemisphereLight args={["#F5F9FB", "#A9BDC9", 1.15]} />
      <directionalLight position={[22, 34, 18]} intensity={1.2} color="#FFFFFF" />
      <directionalLight position={[-20, 16, -16]} intensity={0.65} color="#A9BDC9" />
      <pointLight position={[0, 14, -22]} intensity={0.85} color="#5F7F98" distance={75} />

      {/* Reflective Translucent Glass Ground Stage */}
      <mesh rotation={[-Math.PI / 2, 0, 0]} position={[0, -0.02, 0]}>
        <planeGeometry args={[54, 54]} />
        <meshPhysicalMaterial
          color="#E8EFF3"
          roughness={0.18}
          metalness={0.08}
          clearcoat={1}
          clearcoatRoughness={0.12}
          transparent
          opacity={0.78}
        />
      </mesh>

      <gridHelper args={[50, 25, "#A9BDC9", "#D5E1E8"]} position={[0, 0.005, 0]} />

      {/* Ground Alignment Projection Shadows */}
      {shadowSegments.map((segPts, idx) =>
        segPts.length >= 2 ? (
          <Line
            key={`shadow-${idx}`}
            points={segPts}
            color="#5F7F98"
            lineWidth={1.6}
            transparent
            opacity={0.75}
          />
        ) : null
      )}

      {/* Extruded 3D Highway Carriageway Decks */}
      {deckGeometries.map((geom, idx) => (
        <mesh key={`deck-${idx}`} geometry={geom}>
          <meshPhysicalMaterial
            color="#16314A"
            clearcoat={0.65}
            clearcoatRoughness={0.22}
            roughness={0.36}
            metalness={0.18}
          />
        </mesh>
      ))}

      {/* Elevated TCS Width Band Ribbons */}
      {tcsGeometries.map((band) => (
        <mesh key={`tcs-mesh-${band.id}`} geometry={band.geom}>
          <meshPhysicalMaterial
            color={band.color}
            emissive={band.color}
            emissiveIntensity={0.14}
            clearcoat={0.85}
            roughness={0.2}
            transparent
            opacity={0.84}
          />
        </mesh>
      ))}

      {tcsPolylines.map((band) => (
        <Line
          key={`tcs-line-${band.id}`}
          points={band.points.map(([x, y, z]) => [x, y + 0.06, z])}
          color={band.color}
          lineWidth={2.5}
        />
      ))}

      {/* Crisp Centerline Crown Stripe */}
      {lineSegments.map((segPts, idx) =>
        segPts.length >= 2 ? (
          <Line
            key={`centerline-${idx}`}
            points={segPts.map(([x, y, z]) => [x, y + 0.09, z])}
            color="#E8EFF3"
            lineWidth={3.2}
          />
        ) : null
      )}

      {/* Chainage Tick Markers & Procedural Km Labels */}
      {chainageTicks.map((tick) => (
        <ChainageTickPost key={tick.id} tick={tick} />
      ))}

      {/* Clustered Anomaly Beacons (<= 150m grouped) */}
      {clusters.map((cluster) => (
        <ClusterBeacon
          key={cluster.id}
          cluster={cluster}
          selectedPinId={selectedPinId}
          onSelectPin={onSelectPin}
        />
      ))}
    </>
  );
}

export function CorridorCanvas3D({
  points,
  segments,
  tcsSegments,
  anomalyPins,
  geodesicLengthM,
  startChainageM = 0,
  selectedPinId,
  onSelectPin,
}: CorridorCanvas3DProps) {
  const [contextLost, setContextLost] = useState(false);
  const [resetKey, setResetKey] = useState(0);
  const [beaconCount, setBeaconCount] = useState(anomalyPins.length);

  useEffect(() => {
    return () => {
      document.body.style.cursor = "auto";
    };
  }, []);

  const segmentCount = useMemo(() => {
    const valid = (segments ?? []).filter((seg) => seg.length >= 2);
    return valid.length > 0 ? valid.length : points.length >= 2 ? 1 : 0;
  }, [segments, points]);

  const isFlatElevation = useMemo(() => {
    const allPts = points.length > 0 ? points : (segments ?? []).flat();
    if (allPts.length === 0) return false;
    let minZ = Infinity;
    let maxZ = -Infinity;
    for (const pt of allPts) {
      if (pt.z < minZ) minZ = pt.z;
      if (pt.z > maxZ) maxZ = pt.z;
    }
    return maxZ - minZ < 0.1;
  }, [points, segments]);

  const fallbackElement = (
    <CorridorFallback2D
      points={points}
      segments={segments}
      tcsSegments={tcsSegments}
      anomalyPins={anomalyPins}
      geodesicLengthM={geodesicLengthM}
      startChainageM={startChainageM}
      selectedPinId={selectedPinId}
      onSelectPin={onSelectPin}
      fallbackReason="WebGL context unavailable on this device; displaying interactive 2D alignment profile."
    />
  );

  if (contextLost) {
    return fallbackElement;
  }

  const cameraPosition: [number, number, number] = isFlatElevation
    ? [18, 25, 27]
    : [24, 24, 33];

  return (
    <WebGlErrorBoundary fallback={fallbackElement}>
      <div className="drafting-grid relative h-full min-h-[480px] w-full overflow-hidden">
        <div className="liquid-glass-card liquid-hover-pop absolute top-4 left-4 z-10 flex flex-wrap items-center gap-3 rounded-2xl px-4 py-2.5">
          <span className="text-sm font-bold text-[#08131F]">
            KMZ 3D Alignment Centerline
          </span>
          <span className="tabular-mono text-sm font-semibold text-[#2E4F6B]">
            {points.length} vertices
          </span>
          {segmentCount > 1 ? (
            <span className="tabular-mono text-sm font-semibold text-[#16314A]">
              {segmentCount} segments
            </span>
          ) : null}
          <span className="tabular-mono text-sm font-semibold text-[#08131F]">
            {anomalyPins.length} pins
            {beaconCount < anomalyPins.length ? ` · ${beaconCount} beacons` : ""}
          </span>
        </div>

        <button
          type="button"
          onClick={() => setResetKey((k) => k + 1)}
          className="btn liquid-glass-btn liquid-hover-btn absolute top-4 right-4 z-10 inline-flex min-h-[44px] items-center gap-2 px-3.5 text-sm font-semibold text-[#08131F]"
        >
          <RotateCcw className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
          <span>Reset Camera</span>
        </button>

        <div className="liquid-glass-pill pointer-events-none absolute bottom-4 left-4 z-10 hidden rounded-xl px-3.5 py-2 text-sm font-semibold text-[#08131F] sm:block">
          Drag to orbit · Scroll to zoom · Click beacon to inspect or cycle clusters
        </div>

        <Canvas
          key={`${resetKey}-${isFlatElevation ? "flat" : "elev"}`}
          camera={{ position: cameraPosition, fov: 44, near: 0.1, far: 500 }}
          gl={{ antialias: true, alpha: true }}
          onCreated={({ gl }) => {
            gl.domElement.addEventListener("webglcontextlost", (ev) => {
              ev.preventDefault();
              setContextLost(true);
            });
          }}
        >
          <CorridorSceneContent
            points={points}
            segments={segments}
            tcsSegments={tcsSegments}
            anomalyPins={anomalyPins}
            startChainageM={startChainageM}
            selectedPinId={selectedPinId}
            onSelectPin={onSelectPin}
            onClusterCountChange={setBeaconCount}
          />
          <OrbitControls
            target={isFlatElevation ? [0, 0.4, 0] : [0, 1.2, 0]}
            enableDamping
            dampingFactor={0.08}
            maxPolarAngle={Math.PI / 2 - 0.04}
            minDistance={6}
            maxDistance={90}
          />
        </Canvas>
      </div>
    </WebGlErrorBoundary>
  );
}
