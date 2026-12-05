"""Unit tests for dual-axis NHAI chainage parsing, formatting, and piecewise mapping."""

from __future__ import annotations

import math

import pytest

from backend.ingest.chainage import (
    ChainageControlPoint,
    PiecewiseChainageMapper,
    detect_chainage_system,
    format_chainage,
    parse_chainage,
    parse_chainage_interval,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Km 12+450", 12450.0),
        ("KM 12+450", 12450.0),
        ("12+450", 12450.0),
        ("Ch. 12.450", 12450.0),
        ("CH 12450", 12450.0),
        ("0+000", 0.0),
        ("12+450.5", 12450.5),
        ("12.450", 12450.0),
        ("Km 0+050", 50.0),
        ("Ch. 0.000", 0.0),
        ("12450.5 m", 12450.5),
        ("CH 12450 m", 12450.0),
        ("Km 12+450 (Design)", 12450.0),
        ("Ch 10+200 [Existing]", 10200.0),
        (12450, 12450.0),
        (12.45, 12450.0),
    ],
)
def test_parse_chainage_valid_formats(raw: str | int | float, expected: float) -> None:
    parsed = parse_chainage(raw)
    assert parsed == pytest.approx(expected)


def test_parse_chainage_unit_hints_and_invalid_inputs() -> None:
    assert parse_chainage(12, unit_hint="km") == pytest.approx(12000.0)
    assert parse_chainage(12.5, unit_hint="m") == pytest.approx(12.5)
    assert parse_chainage(None) is None
    assert parse_chainage("") is None
    assert parse_chainage("-") is None
    assert parse_chainage("N/A") is None
    assert parse_chainage("Box Culvert") is None
    assert parse_chainage("10+200 - 15+800") is None
    assert parse_chainage(True) is None
    assert parse_chainage(math.nan) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Km 10+200 to Km 15+800", (10200.0, 15800.0)),
        ("10+200 - 15+800", (10200.0, 15800.0)),
        ("From Ch 0+000 to Ch 5+500", (0.0, 5500.0)),
        ("Ch. 12.450 to Ch. 18.900", (12450.0, 18900.0)),
        ("From Km 10 to 15", (10000.0, 15000.0)),
        ("10+200\u201315+800", (10200.0, 15800.0)),
    ],
)
def test_parse_chainage_interval(raw: str, expected: tuple[float, float]) -> None:
    parsed = parse_chainage_interval(raw)
    assert parsed is not None
    assert parsed[0] == pytest.approx(expected[0])
    assert parsed[1] == pytest.approx(expected[1])


def test_parse_chainage_interval_invalid() -> None:
    assert parse_chainage_interval(None) is None
    assert parse_chainage_interval("") is None
    assert parse_chainage_interval("Km 12+450") is None


def test_format_chainage() -> None:
    assert format_chainage(0.0) == "Km 0+000"
    assert format_chainage(50.0) == "Km 0+050"
    assert format_chainage(12450.0) == "Km 12+450"
    assert format_chainage(12450.5) == "Km 12+450.5"
    assert format_chainage(12005.25) == "Km 12+005.25"
    assert format_chainage(12999.9999) == "Km 13+000"
    with pytest.raises(ValueError):
        format_chainage(math.inf)


@pytest.mark.parametrize(
    ("context", "expected"),
    [
        ("Design Chainage (Km)", "design"),
        ("Proposed Ch. 12+450", "design"),
        ("Des. Ch", "design"),
        ("Design", "design"),
        ("Existing Chainage (m)", "existing"),
        ("Ex. Ch. 10+200", "existing"),
        ("Old Chainage", "existing"),
        ("Existing", "existing"),
        ("Chainage (Km)", "unspecified"),
        ("Existing pipe culvert at Ch 12+450", "unspecified"),
        ("Design speed 100 kmph at Ch 12+450", "unspecified"),
        ("Existing Chainage vs Design Chainage", "unspecified"),
        ("", "unspecified"),
        (None, "unspecified"),
    ],
)
def test_detect_chainage_system(context: str | None, expected: str) -> None:
    assert detect_chainage_system(context) == expected


def test_piecewise_chainage_mapper_bidirectional_and_boundary_offset() -> None:
    # Includes a 800m bypass shortening between existing km 10 and km 15
    mapper = PiecewiseChainageMapper(
        [
            ChainageControlPoint(15000.0, 14200.0),
            (0.0, 0.0),
            (25000.0, 24200.0),
            (10000.0, 10000.0),
        ]
    )

    assert not mapper.is_empty
    assert mapper.to_design(0.0) == pytest.approx(0.0)
    assert mapper.to_design(10000.0) == pytest.approx(10000.0)
    assert mapper.to_design(12500.0) == pytest.approx(12100.0)
    assert mapper.to_design(15000.0) == pytest.approx(14200.0)
    assert mapper.to_design(20000.0) == pytest.approx(19200.0)

    # Boundary offset clamping (preserves terminal offset outside control points)
    assert mapper.to_design(-200.0) == pytest.approx(-200.0)
    assert mapper.to_design(30000.0) == pytest.approx(29200.0)
    assert mapper.offset_at_existing(30000.0) == pytest.approx(-800.0)
    assert mapper.offset_at_design(29200.0) == pytest.approx(-800.0)

    # Exact bidirectional round-trip
    for sample_ex in (-200.0, 0.0, 7500.0, 12500.0, 15000.0, 22000.0, 30000.0):
        des = mapper.to_design(sample_ex)
        assert mapper.to_existing(des) == pytest.approx(sample_ex)


def test_piecewise_chainage_mapper_single_and_empty() -> None:
    single = PiecewiseChainageMapper([(10000.0, 9850.0)])
    assert single.to_design(12000.0) == pytest.approx(11850.0)
    assert single.to_existing(11850.0) == pytest.approx(12000.0)

    empty = PiecewiseChainageMapper([])
    assert empty.is_empty
    with pytest.raises(ValueError):
        empty.to_design(1000.0)
    with pytest.raises(ValueError):
        empty.to_existing(1000.0)
