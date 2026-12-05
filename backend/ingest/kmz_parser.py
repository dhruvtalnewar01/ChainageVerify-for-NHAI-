"""KMZ/KML parser computing WGS84 geodesic chainages and local centroid-relative ENU coords."""

from __future__ import annotations

import json
import math
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pyproj import Geod, Transformer

from backend.ingest.excel_parser import ParsedProvenanceSpan

_WGS84_GEOD = Geod(ellps="WGS84")
_LLA_TO_ECEF = Transformer.from_crs("EPSG:4979", "EPSG:4978", always_xy=True)
ENDPOINT_CHAIN_TOLERANCE_M: float = 1.0
MICRO_SEGMENT_MIN_LENGTH_M: float = 5.0
MAX_RENDER_VERTICES: int = 2500


@dataclass(frozen=True, slots=True)
class AlignmentPoint:
    """Single 3D alignment vertex in both geographic and centroid-relative ENU coordinates."""

    x: float
    y: float
    z: float
    lat: float
    lon: float
    ele: float
    chainage_m: float


@dataclass(frozen=True, slots=True)
class ParsedAlignmentGeometry:
    """Normalized alignment payload matching the canonical ``alignment_geometry`` table."""

    project_id: str
    file_id: str
    geodesic_length_m: float
    point_count: int
    points: list[AlignmentPoint]
    segments: list[list[AlignmentPoint]] = field(default_factory=list)

    def to_points_json(self) -> str:
        """Serialize alignment vertices and disjoint polyline segments to JSON for SQLite."""
        segs = self.segments if self.segments else ([self.points] if self.points else [])
        payload = {
            "points": [asdict(pt) for pt in self.points],
            "segments": [[asdict(pt) for pt in seg] for seg in segs],
        }
        return json.dumps(payload, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class KmzParseResult:
    """Return payload for ``parse_kmz_alignment``."""

    alignment: ParsedAlignmentGeometry
    provenance_spans: list[ParsedProvenanceSpan]


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_linestring_coords(text: str) -> list[tuple[float, float, float]]:
    coords: list[tuple[float, float, float]] = []
    for token in text.strip().split():
        parts = token.split(",")
        if len(parts) < 2:
            continue
        lon = float(parts[0])
        lat = float(parts[1])
        ele = float(parts[2]) if len(parts) >= 3 and parts[2] else 0.0
        if math.isfinite(lon) and math.isfinite(lat) and math.isfinite(ele):
            coords.append((lon, lat, ele))
    return coords


def _parse_gx_track(track_elem: ET.Element) -> list[tuple[float, float, float]]:
    coords: list[tuple[float, float, float]] = []
    for child in track_elem:
        if _local_tag(child.tag) == "coord" and child.text:
            parts = child.text.strip().split()
            if len(parts) < 2:
                continue
            lon = float(parts[0])
            lat = float(parts[1])
            ele = float(parts[2]) if len(parts) >= 3 else 0.0
            if math.isfinite(lon) and math.isfinite(lat) and math.isfinite(ele):
                coords.append((lon, lat, ele))
    return coords


def _geodesic_distance_m(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
) -> float:
    if p0[0] == p1[0] and p0[1] == p1[1]:
        return 0.0
    _, _, dist_m = _WGS84_GEOD.inv(p0[0], p0[1], p1[0], p1[1])
    return abs(float(dist_m))


def _polyline_geodesic_length(coords: list[tuple[float, float, float]]) -> float:
    total = 0.0
    for i in range(1, len(coords)):
        total += _geodesic_distance_m(coords[i - 1], coords[i])
    return total


def _chain_touching_segments(
    segments: list[list[tuple[float, float, float]]],
    tolerance_m: float = ENDPOINT_CHAIN_TOLERANCE_M,
) -> list[list[tuple[float, float, float]]]:
    """Chain touching polyline segments (<= tolerance_m), allowing reversed orientation."""
    if len(segments) <= 1:
        return [list(seg) for seg in segments if len(seg) >= 2]

    used = [False] * len(segments)
    endpoint_grid: dict[tuple[int, int], list[tuple[int, bool]]] = {}

    def _grid_neighbors(pt: tuple[float, float, float]) -> list[tuple[int, int]]:
        gx = int(round(pt[0] * 5000.0))
        gy = int(round(pt[1] * 5000.0))
        return [(gx + dx, gy + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)]

    for seg_idx, seg in enumerate(segments):
        if len(seg) < 2:
            used[seg_idx] = True
            continue
        for key in _grid_neighbors(seg[0]):
            endpoint_grid.setdefault(key, []).append((seg_idx, False))
        for key in _grid_neighbors(seg[-1]):
            endpoint_grid.setdefault(key, []).append((seg_idx, True))

    chains: list[list[tuple[float, float, float]]] = []
    for start_idx, start_seg in enumerate(segments):
        if used[start_idx]:
            continue
        used[start_idx] = True
        chain = list(start_seg)

        # Extend forward from chain[-1]
        while True:
            tail = chain[-1]
            cell = (int(round(tail[0] * 5000.0)), int(round(tail[1] * 5000.0)))
            best: tuple[int, bool] | None = None
            best_dist = tolerance_m + 1.0
            for cand_idx, is_tail in endpoint_grid.get(cell, ()):
                if used[cand_idx]:
                    continue
                cand_pt = segments[cand_idx][-1] if is_tail else segments[cand_idx][0]
                dist_m = _geodesic_distance_m(tail, cand_pt)
                if dist_m <= tolerance_m and dist_m < best_dist:
                    best_dist = dist_m
                    best = (cand_idx, is_tail)
            if best is None:
                break
            cand_idx, is_tail = best
            used[cand_idx] = True
            nxt = list(reversed(segments[cand_idx])) if is_tail else segments[cand_idx]
            if _geodesic_distance_m(chain[-1], nxt[0]) < 0.05:
                chain.extend(nxt[1:])
            else:
                chain.extend(nxt)

        # Extend backward from chain[0]
        while True:
            head = chain[0]
            cell = (int(round(head[0] * 5000.0)), int(round(head[1] * 5000.0)))
            best = None
            best_dist = tolerance_m + 1.0
            for cand_idx, is_tail in endpoint_grid.get(cell, ()):
                if used[cand_idx]:
                    continue
                cand_pt = segments[cand_idx][-1] if is_tail else segments[cand_idx][0]
                dist_m = _geodesic_distance_m(head, cand_pt)
                if dist_m <= tolerance_m and dist_m < best_dist:
                    best_dist = dist_m
                    best = (cand_idx, is_tail)
            if best is None:
                break
            cand_idx, is_tail = best
            used[cand_idx] = True
            prv = list(segments[cand_idx]) if is_tail else list(reversed(segments[cand_idx]))
            if _geodesic_distance_m(prv[-1], chain[0]) < 0.05:
                chain = prv[:-1] + chain
            else:
                chain = prv + chain

        chains.append(chain)

    return chains


def _extract_placemark_polylines(
    root: ET.Element,
) -> list[tuple[str, list[list[tuple[float, float, float]]]]]:
    polylines: list[tuple[str, list[list[tuple[float, float, float]]]]] = []

    def _collect_from_elem(elem: ET.Element) -> list[list[tuple[float, float, float]]]:
        segs: list[list[tuple[float, float, float]]] = []
        tag = _local_tag(elem.tag)
        # Explicitly exclude Point and Polygon geometries from polyline extraction
        if tag in ("Point", "Polygon"):
            return segs
        if tag == "LineString":
            for sub in elem:
                if _local_tag(sub.tag) == "coordinates" and sub.text:
                    pts = _parse_linestring_coords(sub.text)
                    if len(pts) >= 2:
                        segs.append(pts)
            return segs
        if tag == "Track":
            pts = _parse_gx_track(elem)
            if len(pts) >= 2:
                segs.append(pts)
            return segs
        for child in elem:
            segs.extend(_collect_from_elem(child))
        return segs

    for elem in root.iter():
        if _local_tag(elem.tag) == "Placemark":
            name = ""
            for child in elem:
                if _local_tag(child.tag) == "name" and child.text:
                    name = child.text.strip()
                    break
            segs = _collect_from_elem(elem)
            if segs:
                polylines.append((name, segs))

    if not polylines:
        segs = _collect_from_elem(root)
        if segs:
            polylines.append(("Alignment", segs))

    return polylines


def _is_non_alignment_name(name: str) -> bool:
    low = name.lower()
    return any(k in low for k in ("row", "boundary", "tick", "grid", "legend"))


def _is_alignment_name(name: str) -> bool:
    low = name.lower()
    return any(
        k in low for k in ("centerline", "centreline", "alignment", "proposed", "corridor")
    ) and not _is_non_alignment_name(name)


def _select_alignment_segments(
    polylines: list[tuple[str, list[list[tuple[float, float, float]]]]],
) -> tuple[str, list[list[tuple[float, float, float]]]]:
    preferred = [item for item in polylines if _is_alignment_name(item[0])]
    candidates = (
        preferred
        if preferred
        else [item for item in polylines if not _is_non_alignment_name(item[0])]
    )
    if not candidates:
        candidates = polylines

    # Filter out CAD tick/hatch placemarks whose chained segments are all < 5.0 m
    placemark_chains: list[tuple[str, list[list[tuple[float, float, float]]], float]] = []
    for name, raw_segs in candidates:
        chains = _chain_touching_segments(raw_segs, ENDPOINT_CHAIN_TOLERANCE_M)
        if not chains:
            continue
        max_len = max(_polyline_geodesic_length(c) for c in chains)
        placemark_chains.append((name, chains, max_len))

    non_micro_pms = [
        item for item in placemark_chains if item[2] >= MICRO_SEGMENT_MIN_LENGTH_M
    ]
    active_pms = non_micro_pms if non_micro_pms else placemark_chains

    # Chain touching segments across surviving placemarks (<= 1.0 m endpoint tolerance)
    combined_segs = [seg for _, chains, _ in active_pms for seg in chains]
    assembled = _chain_touching_segments(combined_segs, ENDPOINT_CHAIN_TOLERANCE_M)

    # Filter out disconnected micro-segments (< 5m or 2-point CAD ticks)
    substantial = [
        seg
        for seg in assembled
        if not (len(seg) == 2 and _polyline_geodesic_length(seg) < MICRO_SEGMENT_MIN_LENGTH_M)
        and _polyline_geodesic_length(seg) >= MICRO_SEGMENT_MIN_LENGTH_M
    ]
    if substantial:
        assembled = substantial

    # Order segments largest-first or along corridor progression without joining across air gaps
    assembled.sort(key=_polyline_geodesic_length, reverse=True)
    primary_name = next((name for name, _, _ in active_pms if name), "Alignment")
    return primary_name, assembled


def _read_kml_bytes(kmz_or_kml_path: Path) -> tuple[str, bytes]:
    ext = kmz_or_kml_path.suffix.lower()
    if ext == ".kml":
        return kmz_or_kml_path.name, kmz_or_kml_path.read_bytes()

    if ext == ".kmz":
        with zipfile.ZipFile(kmz_or_kml_path, "r") as zf:
            kml_members = [name for name in zf.namelist() if name.lower().endswith(".kml")]
            if not kml_members:
                raise ValueError(f"No .kml file found inside KMZ archive: {kmz_or_kml_path}")
            preferred = next(
                (name for name in kml_members if Path(name).name.lower() == "doc.kml"),
                kml_members[0],
            )
            return preferred, zf.read(preferred)

    raise ValueError(f"Unsupported alignment extension: {kmz_or_kml_path.suffix}")


def _downsample_segment_points(
    pts: list[AlignmentPoint],
    max_pts: int,
) -> list[AlignmentPoint]:
    if len(pts) <= max_pts or len(pts) <= 2:
        return pts
    if max_pts <= 2:
        return [pts[0], pts[-1]]
    step = max(2, math.ceil((len(pts) - 1) / (max_pts - 1)))
    sampled = [pts[i] for i in range(0, len(pts) - 1, step)]
    if sampled[-1] != pts[-1]:
        sampled.append(pts[-1])
    return sampled


def _to_enu_segments(
    raw_segments: list[list[tuple[float, float, float]]],
    max_render_vertices: int = MAX_RENDER_VERTICES,
) -> tuple[float, list[list[AlignmentPoint]], list[AlignmentPoint]]:
    all_coords = [c for seg in raw_segments for c in seg]
    n = len(all_coords)
    lon0 = sum(c[0] for c in all_coords) / n
    lat0 = sum(c[1] for c in all_coords) / n
    ele0 = sum(c[2] for c in all_coords) / n

    x0_ecef, y0_ecef, z0_ecef = _LLA_TO_ECEF.transform(lon0, lat0, ele0)
    lon_rad = math.radians(lon0)
    lat_rad = math.radians(lat0)
    sin_lon, cos_lon = math.sin(lon_rad), math.cos(lon_rad)
    sin_lat, cos_lat = math.sin(lat_rad), math.cos(lat_rad)

    full_segments: list[list[AlignmentPoint]] = []
    cum_chainage_m = 0.0

    for seg in raw_segments:
        seg_points: list[AlignmentPoint] = []
        for idx, (lon, lat, ele) in enumerate(seg):
            if idx > 0:
                prev_lon, prev_lat, _ = seg[idx - 1]
                if not (prev_lon == lon and prev_lat == lat):
                    _, _, seg_dist_m = _WGS84_GEOD.inv(prev_lon, prev_lat, lon, lat)
                    cum_chainage_m += abs(float(seg_dist_m))

            x_ecef, y_ecef, z_ecef = _LLA_TO_ECEF.transform(lon, lat, ele)
            dx = x_ecef - x0_ecef
            dy = y_ecef - y0_ecef
            dz = z_ecef - z0_ecef

            east = -sin_lon * dx + cos_lon * dy
            north = -sin_lat * cos_lon * dx - sin_lat * sin_lon * dy + cos_lat * dz
            # Keep vertical coordinate strictly as centroid-relative orthometric elevation
            # so long highway corridors (50+ km) do not exhibit Earth-curvature sag in 3D view.
            up = ele - ele0

            seg_points.append(
                AlignmentPoint(
                    x=round(float(east), 3),
                    y=round(float(north), 3),
                    z=round(float(up), 3),
                    lat=lat,
                    lon=lon,
                    ele=ele,
                    chainage_m=round(cum_chainage_m, 3),
                )
            )
        if seg_points:
            full_segments.append(seg_points)

    exact_geodesic_m = round(cum_chainage_m, 3)

    if n <= max_render_vertices:
        downsampled_segments = full_segments
    else:
        downsampled_segments = []
        remaining_budget = max_render_vertices
        remaining_total = n
        for idx, seg_pts in enumerate(full_segments):
            if idx == len(full_segments) - 1:
                seg_budget = max(2, remaining_budget)
            else:
                share = int(round((len(seg_pts) / max(remaining_total, 1)) * remaining_budget))
                rem_floor = remaining_budget - 2 * (len(full_segments) - 1 - idx)
                seg_budget = max(2, min(rem_floor, share))
            ds = _downsample_segment_points(seg_pts, seg_budget)
            downsampled_segments.append(ds)
            remaining_budget = max(0, remaining_budget - len(ds))
            remaining_total -= len(seg_pts)

    flat_points = [pt for seg in downsampled_segments for pt in seg]
    return exact_geodesic_m, downsampled_segments, flat_points


def parse_kmz_alignment(
    kmz_or_kml_path: Path,
    project_id: str,
    file_id: str,
) -> KmzParseResult:
    """Parse KMZ/KML centerline geometry with exact WGS84 geodesic chainage and local ENU coords."""
    kml_member_name, xml_bytes = _read_kml_bytes(kmz_or_kml_path)
    root = ET.fromstring(xml_bytes)

    polylines = _extract_placemark_polylines(root)
    if not polylines:
        raise ValueError(f"No LineString or gx:Track alignment found in {kmz_or_kml_path}")

    placemark_name, assembled_segments = _select_alignment_segments(polylines)
    if not assembled_segments:
        raise ValueError(f"No valid polyline segments found in {kmz_or_kml_path}")

    geodesic_length_m, enu_segments, points = _to_enu_segments(assembled_segments)

    start_pt = points[0]
    end_pt = points[-1]
    prov_id = str(uuid.uuid4())
    location_ref = f"{kml_member_name}#LineString"
    raw_text = (
        f"Placemark={placemark_name or 'Alignment'} | "
        f"Segments={len(enu_segments)} | "
        f"Points={len(points)} | "
        f"GeodesicLength_m={geodesic_length_m:.3f} | "
        f"Start=({start_pt.lat:.6f},{start_pt.lon:.6f}) | "
        f"End=({end_pt.lat:.6f},{end_pt.lon:.6f})"
    )

    span = ParsedProvenanceSpan(
        id=prov_id,
        project_id=project_id,
        file_id=file_id,
        location_ref=location_ref,
        page_num=None,
        sheet_name=kml_member_name,
        cell_ref=placemark_name or "LineString",
        bbox_json=None,
        raw_text=raw_text,
        numeric_value=geodesic_length_m,
    )

    alignment = ParsedAlignmentGeometry(
        project_id=project_id,
        file_id=file_id,
        geodesic_length_m=geodesic_length_m,
        point_count=len(points),
        points=points,
        segments=enu_segments,
    )
    return KmzParseResult(alignment=alignment, provenance_spans=[span])
