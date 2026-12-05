"""Dual-axis Indian NHAI chainage parser, formatter, and piecewise linear mapper."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

ChainageSystem = Literal["existing", "design", "unspecified"]
UnitHint = Literal["auto", "km", "m"]

_PLUS_CHAINAGE_RE = re.compile(
    r"^(?:(?:km|ch(?:ainage)?)\.?\s*)?"
    r"(\d+)\s*\+\s*(\d+(?:\.\d+)?)"
    r"(?:\s*(?:km|kms|m|mtr|mtrs|meters|metres)\.?)?$",
    re.IGNORECASE,
)

_SCALAR_CHAINAGE_RE = re.compile(
    r"^(?P<prefix>(?:km|kms|ch(?:ainage)?)\.?\s*)?"
    r"(?P<num>\d[\d,]*(?:\.\d+)?|\.\d+)"
    r"(?P<suffix>\s*(?:km|kms|m|mtr|mtrs|meters|metres)\.?)?$",
    re.IGNORECASE,
)

_AXIS_PARENS_RE = re.compile(
    r"\s*[\(\[]\s*(?:existing|ex\.?|old|design|des\.?|proposed)\s*(?:ch\.?|chainage)?\s*[\)\]]\s*$",
    re.IGNORECASE,
)

_INTERVAL_SPLIT_RE = re.compile(
    r"^\s*(?:from\s+)?(?P<start>.+?)\s+(?:to|[-–—~])\s+(?P<end>.+?)\s*$"
    r"|^\s*(?P<start_dash>[^-–—]+?)\s*[-–—]\s*(?P<end_dash>[^-–—]+?)\s*$",
    re.IGNORECASE,
)

_EXISTING_PATTERNS = (
    re.compile(r"\b(?:existing|ex|old|as[-_\s]?built)\.?\s*(?:chainage|ch\.?|km)\b", re.I),
    re.compile(r"\b(?:chainage|ch\.?|km)\s*[\(\[\-_:\s]*(?:existing|ex\.?|old)\b", re.I),
    re.compile(r"\be\.?\s*[-_.]?\s*ch\.?\b", re.I),
)

_DESIGN_PATTERNS = (
    re.compile(
        r"\b(?:design|des|proposed|prop|revised|project|alignment)\.?\s*(?:chainage|ch\.?|km)\b",
        re.I,
    ),
    re.compile(r"\b(?:chainage|ch\.?|km)\s*[\(\[\-_:\s]*(?:design|des\.?|proposed)\b", re.I),
    re.compile(r"\bd\.?\s*[-_.]?\s*ch\.?\b", re.I),
)

_EMPTY_TOKENS = {"", "-", "--", "n/a", "na", "nil", "null", "none"}


def parse_chainage(
    raw: str | int | float | None,
    unit_hint: UnitHint = "auto",
) -> float | None:
    """Parse an Indian NHAI chainage representation into float meters.

    Examples:
        "Km 12+450" -> 12450.0
        "12+450" -> 12450.0
        "Ch. 12.450" -> 12450.0
        "CH 12450" -> 12450.0
        "0+000" -> 0.0
        "12+450.5" -> 12450.5
    """
    if raw is None or isinstance(raw, bool):
        return None

    if isinstance(raw, int):
        val = float(raw)
        if unit_hint == "km":
            return val * 1000.0
        return val

    if isinstance(raw, float):
        if not math.isfinite(raw):
            return None
        if unit_hint == "km":
            return raw * 1000.0
        if unit_hint == "m":
            return raw
        if not raw.is_integer() and raw < 500.0:
            return raw * 1000.0
        return raw

    text = str(raw).strip()
    if text.lower() in _EMPTY_TOKENS:
        return None

    text = _AXIS_PARENS_RE.sub("", text).strip()
    text = re.sub(r"\s+", " ", text)

    plus_match = _PLUS_CHAINAGE_RE.match(text)
    if plus_match:
        km_part = float(plus_match.group(1))
        m_part = float(plus_match.group(2))
        return km_part * 1000.0 + m_part

    scalar_match = _SCALAR_CHAINAGE_RE.match(text)
    if not scalar_match:
        return None

    prefix = (scalar_match.group("prefix") or "").strip().lower()
    num_str = scalar_match.group("num").replace(",", "")
    suffix = (scalar_match.group("suffix") or "").strip().lower()

    try:
        value = float(num_str)
    except ValueError:
        return None

    if not math.isfinite(value):
        return None

    has_km = prefix.startswith("km") or suffix.startswith("km")
    has_m = suffix.startswith("m")

    if has_m and not has_km:
        return value
    if has_km:
        return value * 1000.0
    if unit_hint == "km":
        return value * 1000.0
    if unit_hint == "m":
        return value

    if "." in num_str:
        frac_digits = len(num_str.split(".", 1)[1])
        if frac_digits == 3 and value < 1000.0:
            return value * 1000.0
        if value < 500.0:
            return value * 1000.0
        return value

    return value


def parse_chainage_interval(
    raw: str | None,
    unit_hint: UnitHint = "auto",
) -> tuple[float, float] | None:
    """Parse a chainage interval string into a ``(start_m, end_m)`` tuple."""
    if raw is None:
        return None

    cleaned = re.sub(r"\s+", " ", str(raw).strip())
    if not cleaned:
        return None

    match = _INTERVAL_SPLIT_RE.match(cleaned)
    if not match:
        return None

    start_raw = (match.group("start") or match.group("start_dash") or "").strip()
    end_raw = (match.group("end") or match.group("end_dash") or "").strip()
    if not start_raw or not end_raw:
        return None

    start_m = parse_chainage(start_raw, unit_hint=unit_hint)
    if start_m is None:
        return None

    inferred_end_hint: UnitHint = unit_hint
    if inferred_end_hint == "auto" and re.search(r"\bkm\b", start_raw, re.I):
        inferred_end_hint = "km"

    end_m = parse_chainage(end_raw, unit_hint=inferred_end_hint)
    if end_m is None and inferred_end_hint != unit_hint:
        end_m = parse_chainage(end_raw, unit_hint=unit_hint)
    if end_m is None:
        return None

    return (start_m, end_m)


def format_chainage(chainage_m: float) -> str:
    """Format metric meters into canonical NHAI ``Km 12+450`` notation."""
    if not math.isfinite(chainage_m):
        raise ValueError(f"Chainage must be finite, got {chainage_m!r}")

    sign = "-" if chainage_m < 0 else ""
    abs_m = abs(chainage_m)

    # Round to 3 decimals to absorb binary floating point drift cleanly
    rounded = round(abs_m, 3)
    km_part = int(rounded // 1000.0)
    rem = round(rounded - km_part * 1000.0, 3)
    if rem >= 1000.0:
        km_part += 1
        rem = round(rem - 1000.0, 3)

    rem_int = int(rem)
    frac = round(rem - rem_int, 3)
    if frac < 1e-6:
        return f"{sign}Km {km_part}+{rem_int:03d}"

    frac_str = f"{frac:.3f}".lstrip("0").rstrip("0")
    return f"{sign}Km {km_part}+{rem_int:03d}{frac_str}"


def detect_chainage_system(context_text: str | None) -> ChainageSystem:
    """Classify chainage context as ``existing``, ``design``, or ``unspecified``."""
    if not context_text:
        return "unspecified"

    text = re.sub(r"\s+", " ", context_text.strip())
    if not text:
        return "unspecified"

    lowered = text.lower().strip("()[]{}:.- ")
    if lowered in {"existing", "ex", "old"}:
        return "existing"
    if lowered in {"design", "des", "proposed", "project"}:
        return "design"

    has_existing = any(pattern.search(text) for pattern in _EXISTING_PATTERNS)
    has_design = any(pattern.search(text) for pattern in _DESIGN_PATTERNS)

    if has_existing and not has_design:
        return "existing"
    if has_design and not has_existing:
        return "design"
    return "unspecified"


@dataclass(frozen=True, slots=True)
class ChainageControlPoint:
    """Tie point mapping existing highway chainage to design chainage in meters."""

    existing_ch_m: float
    design_ch_m: float


class PiecewiseChainageMapper:
    """Piecewise-linear bidirectional converter between existing and design chainages."""

    def __init__(self, points: Sequence[tuple[float, float] | ChainageControlPoint]) -> None:
        normalized: list[ChainageControlPoint] = []
        for pt in points:
            if isinstance(pt, ChainageControlPoint):
                ex, des = pt.existing_ch_m, pt.design_ch_m
            else:
                ex, des = pt[0], pt[1]
            if not (math.isfinite(ex) and math.isfinite(des)):
                raise ValueError(f"Control point must be finite: ({ex}, {des})")
            normalized.append(ChainageControlPoint(existing_ch_m=float(ex), design_ch_m=float(des)))

        self._by_existing = self._dedupe_sorted(normalized, key_attr="existing_ch_m")
        self._by_design = self._dedupe_sorted(normalized, key_attr="design_ch_m")

    @staticmethod
    def _dedupe_sorted(
        points: Sequence[ChainageControlPoint],
        key_attr: Literal["existing_ch_m", "design_ch_m"],
    ) -> list[ChainageControlPoint]:
        ordered = sorted(
            points,
            key=lambda p: (getattr(p, key_attr), p.design_ch_m, p.existing_ch_m),
        )
        deduped: list[ChainageControlPoint] = []
        for pt in ordered:
            if deduped and getattr(deduped[-1], key_attr) == getattr(pt, key_attr):
                deduped[-1] = pt
            else:
                deduped.append(pt)
        return deduped

    @property
    def is_empty(self) -> bool:
        """Return True when no mapping control points exist."""
        return len(self._by_existing) == 0

    def to_design(self, existing_ch_m: float) -> float:
        """Convert existing chainage (m) to design chainage (m)."""
        if not math.isfinite(existing_ch_m):
            raise ValueError(f"existing_ch_m must be finite, got {existing_ch_m!r}")
        if not self._by_existing:
            raise ValueError("PiecewiseChainageMapper has no control points")
        return self._interpolate(existing_ch_m, self._by_existing, forward=True)

    def to_existing(self, design_ch_m: float) -> float:
        """Convert design chainage (m) to existing chainage (m)."""
        if not math.isfinite(design_ch_m):
            raise ValueError(f"design_ch_m must be finite, got {design_ch_m!r}")
        if not self._by_design:
            raise ValueError("PiecewiseChainageMapper has no control points")
        return self._interpolate(design_ch_m, self._by_design, forward=False)

    def offset_at_existing(self, existing_ch_m: float) -> float:
        """Return ``design_ch_m - existing_ch_m`` at a given existing chainage."""
        return self.to_design(existing_ch_m) - existing_ch_m

    def offset_at_design(self, design_ch_m: float) -> float:
        """Return ``design_ch_m - existing_ch_m`` at a given design chainage."""
        return design_ch_m - self.to_existing(design_ch_m)

    @staticmethod
    def _interpolate(
        x: float,
        points: list[ChainageControlPoint],
        forward: bool,
    ) -> float:
        def src(pt: ChainageControlPoint) -> float:
            return pt.existing_ch_m if forward else pt.design_ch_m

        def dst(pt: ChainageControlPoint) -> float:
            return pt.design_ch_m if forward else pt.existing_ch_m

        first = points[0]
        if x <= src(first):
            return x + (dst(first) - src(first))

        last = points[-1]
        if x >= src(last):
            return x + (dst(last) - src(last))

        for i in range(len(points) - 1):
            p0 = points[i]
            p1 = points[i + 1]
            x0, x1 = src(p0), src(p1)
            if x0 <= x <= x1:
                if x1 == x0:
                    return dst(p0)
                t = (x - x0) / (x1 - x0)
                return dst(p0) + t * (dst(p1) - dst(p0))

        return x + (dst(last) - src(last))
