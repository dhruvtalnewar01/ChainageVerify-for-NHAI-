"""Deterministic 50-fault + 10-negative-control mutation fixture generator for Suites A-E."""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass

from backend.llm.drafter import ProvenanceSpanRow
from backend.rules.models import (
    BoqItemRecord,
    ChainageMappingRecord,
    CurveRecord,
    IrcCodeLiteral,
    PavementDesignRecord,
    StructureRecord,
    SuiteLiteral,
    SummaryKpiRecord,
    TcsSegmentRecord,
    TerrainLiteral,
    TrafficSurveyRecord,
    VerificationBundle,
)


@dataclass(frozen=True, slots=True)
class MutatedFixture:
    """Isolated verification fixture with deterministic ground-truth label."""

    fixture_id: str
    is_clean: bool
    expected_suite: SuiteLiteral | None
    expected_rule_id: str | None
    description: str
    bundle: VerificationBundle
    provenance_spans: dict[str, ProvenanceSpanRow]


@dataclass(slots=True)
class _BaselineState:
    project_id: str
    irc_standard: IrcCodeLiteral
    terrain_class: TerrainLiteral
    total_len: float
    seg1_len: float
    tcs: list[TcsSegmentRecord]
    curves: list[CurveRecord]
    structures: list[StructureRecord]
    boq: list[BoqItemRecord]
    chmap: list[ChainageMappingRecord]
    kmz_len: float
    kmz_prov: str
    traffic: list[TrafficSurveyRecord]
    pavement: list[PavementDesignRecord]
    kpis: list[SummaryKpiRecord]

    def to_bundle(self) -> VerificationBundle:
        return VerificationBundle(
            project_id=self.project_id,
            irc_standard=self.irc_standard,
            terrain_class=self.terrain_class,
            tcs_segments=tuple(self.tcs),
            curves=tuple(self.curves),
            structures=tuple(self.structures),
            boq_items=tuple(self.boq),
            chainage_mapping=tuple(self.chmap),
            alignment_geodesic_length_m=self.kmz_len,
            alignment_provenance_id=self.kmz_prov,
            traffic_surveys=tuple(self.traffic),
            pavement_designs=tuple(self.pavement),
            summary_kpis=tuple(self.kpis),
        )


def _make_clean_baseline(
    project_id: str,
    irc_standard: IrcCodeLiteral,
    terrain_class: TerrainLiteral,
    rng: random.Random,
) -> tuple[_BaselineState, dict[str, ProvenanceSpanRow]]:
    """Build a strictly compliant highway DPR VerificationBundle + matching provenance spans."""
    spans: dict[str, ProvenanceSpanRow] = {}

    def _add_span(
        file_id: str,
        file_name: str,
        loc: str,
        raw_text: str,
        numeric_val: float | None = None,
    ) -> str:
        pid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{project_id}:{file_id}:{loc}:{len(spans)}"))
        spans[pid] = ProvenanceSpanRow(
            id=pid,
            project_id=project_id,
            file_id=file_id,
            file_name=file_name,
            location_ref=loc,
            page_num=1,
            sheet_name=None,
            cell_ref=None,
            raw_text=raw_text,
            numeric_value=numeric_val,
        )
        return pid

    seg1_len = 10000.0 + rng.choice([0.0, 500.0, 1000.0])
    total_len = seg1_len + 10000.0
    s1_km = f"Km {int(seg1_len // 1000)}+{int(seg1_len % 1000):03d}"
    tot_km = f"Km {int(total_len // 1000)}+{int(total_len % 1000):03d}"

    p_tcs1 = _add_span(
        "f-tcs",
        "TCS_Schedule.pdf",
        "Page 1",
        f"TCS-1 | Km 0+000 to {s1_km} | CW 7.5m | PS 1.5m | BC 50mm DBM 130mm WMM 250mm GSB 200mm",
        7.5,
    )
    p_tcs2 = _add_span(
        "f-tcs",
        "TCS_Schedule.pdf",
        "Page 2",
        f"TCS-2 | {s1_km} to {tot_km} | CW 7.5m | PS 1.5m | BC 50mm DBM 130mm WMM 250mm GSB 200mm",
        7.5,
    )
    p_kmz = _add_span(
        "f-kmz",
        "Alignment.kmz",
        "doc.kml#LineString",
        f"GeodesicLength_m={total_len:.3f}",
        total_len,
    )
    p_ppt = _add_span(
        "f-ppt",
        "Appraisal_Deck.pptx",
        "Slide 1",
        f"Project Length: {total_len / 1000.0:.3f} Km | Culverts: 2 | Minor Bridges: 1 | VUP: 1",
        total_len,
    )
    p_c1 = _add_span(
        "f-cur",
        "Curve_Report.xlsx",
        "Horizontal Curves!3",
        "HC-1 | 5+200 | R=1200 | Ls=70 | e=5.0% | V=100",
        1200.0,
    )
    p_c2 = _add_span(
        "f-cur",
        "Curve_Report.xlsx",
        "Horizontal Curves!4",
        "HC-2 | 12+400 | R=650 | Ls=75 | e=5.5% | V=100",
        650.0,
    )
    p_sa_br = _add_span(
        "f-scha",
        "Schedule_A.pdf",
        "Page 1",
        "Existing Minor Bridge at Km 8+000",
        8000.0,
    )
    p_sb_c1 = _add_span("f-schb", "Schedule_B.pdf", "Page 1", "Box Culvert at Km 3+200", 3200.0)
    p_sb_c2 = _add_span("f-schb", "Schedule_B.pdf", "Page 1", "Pipe Culvert at Km 14+100", 14100.0)
    p_sb_br = _add_span(
        "f-schb", "Schedule_B.pdf", "Page 2", "Minor Bridge at Km 7+950 Widening", 7950.0
    )
    p_sb_vup = _add_span("f-schb", "Schedule_B.pdf", "Page 2", "VUP at Km 16+000 VC=5.8m", 5.8)

    p_dpr_c1 = _add_span("f-dpr", "Draft_DPR.pdf", "Page 10", "Box Culvert at Km 3+200", 3200.0)
    p_dpr_c2 = _add_span("f-dpr", "Draft_DPR.pdf", "Page 10", "Pipe Culvert at Km 14+100", 14100.0)
    p_dpr_br = _add_span("f-dpr", "Draft_DPR.pdf", "Page 11", "Minor Bridge at Km 7+950", 7950.0)
    p_dpr_vup = _add_span("f-dpr", "Draft_DPR.pdf", "Page 11", "VUP at Km 16+000 VC=5.8m", 5.8)

    p_traf = _add_span(
        "f-traf",
        "Traffic_Survey.pdf",
        "Page 4",
        "Design Life: 20 years | Design MSA: 45 | CBR: 8%",
        45.0,
    )
    p_pav = _add_span(
        "f-pav",
        "Pavement_Design.pdf",
        "Page 6",
        (
            "Flexible Pavement | Life: 20 years | MSA: 45 | "
            "BC: 50 mm DBM: 130 mm WMM: 250 mm GSB: 200 mm"
        ),
        45.0,
    )

    p_b1 = _add_span(
        "f-boq",
        "Cost_Estimate.xlsx",
        "Bill-01!F4",
        "1.01 | Granular Sub Base (GSB) | Cum | 1000 | 1200 | 1200000",
        1200000.0,
    )
    p_b2 = _add_span(
        "f-boq",
        "Cost_Estimate.xlsx",
        "Bill-01!F5",
        "1.02 | Wet Mix Macadam (WMM) | Cum | 500 | 1800 | 900000",
        900000.0,
    )
    p_b3 = _add_span(
        "f-boq",
        "Cost_Estimate.xlsx",
        "Bill-01!F6",
        "1.03 | Dense Bituminous Macadam (DBM) | Cum | 400 | 6500 | 2600000",
        2600000.0,
    )
    p_b4 = _add_span(
        "f-boq",
        "Cost_Estimate.xlsx",
        "Bill-01!F7",
        "1.04 | Bituminous Concrete (BC) | Cum | 200 | 8500 | 1700000",
        1700000.0,
    )
    p_b_sub = _add_span(
        "f-boq",
        "Cost_Estimate.xlsx",
        "Bill-01!F8",
        "Sub-Total Bill 01 | =SUM(F4:F7) | 6400000",
        6400000.0,
    )

    spd = 60.0 if terrain_class == "MOUNTAINOUS_STEEP" else 100.0
    state = _BaselineState(
        project_id=project_id,
        irc_standard=irc_standard,
        terrain_class=terrain_class,
        total_len=total_len,
        seg1_len=seg1_len,
        tcs=[
            TcsSegmentRecord(
                "t1",
                "TCS_SCHEDULE",
                "design",
                0.0,
                seg1_len,
                seg1_len,
                "TCS-1",
                7.5,
                1.5,
                2.0,
                p_tcs1,
            ),
            TcsSegmentRecord(
                "t2",
                "TCS_SCHEDULE",
                "design",
                seg1_len,
                total_len,
                10000.0,
                "TCS-2",
                7.5,
                1.5,
                2.0,
                p_tcs2,
            ),
        ],
        curves=[
            CurveRecord(
                "c1",
                "HC-1",
                "design",
                5200.0,
                5050.0,
                5350.0,
                1200.0,
                18.0,
                70.0,
                5.0,
                0.0,
                spd,
                p_c1,
            ),
            CurveRecord(
                "c2",
                "HC-2",
                "design",
                12400.0,
                12250.0,
                12550.0,
                650.0,
                24.0,
                75.0,
                5.5,
                0.0,
                spd,
                p_c2,
            ),
        ],
        structures=[
            StructureRecord(
                "sa1",
                "SCHEDULE_A",
                "MINOR_BRIDGE",
                "existing",
                8000.0,
                "2x15m",
                None,
                None,
                "Widening",
                p_sa_br,
            ),
            StructureRecord(
                "sb1",
                "SCHEDULE_B",
                "BOX_CULVERT",
                "design",
                3200.0,
                "1x3m",
                None,
                None,
                "New",
                p_sb_c1,
            ),
            StructureRecord(
                "sb2",
                "SCHEDULE_B",
                "PIPE_CULVERT",
                "design",
                14100.0,
                "1x1.2m",
                None,
                None,
                "New",
                p_sb_c2,
            ),
            StructureRecord(
                "sb3",
                "SCHEDULE_B",
                "MINOR_BRIDGE",
                "design",
                7950.0,
                "2x15m",
                None,
                None,
                "Widening",
                p_sb_br,
            ),
            StructureRecord(
                "sb4", "SCHEDULE_B", "VUP", "design", 16000.0, "1x20m", 5.8, None, "New", p_sb_vup
            ),
            StructureRecord(
                "dp1",
                "DRAFT_DPR",
                "BOX_CULVERT",
                "design",
                3200.0,
                "1x3m",
                None,
                None,
                "New",
                p_dpr_c1,
            ),
            StructureRecord(
                "dp2",
                "DRAFT_DPR",
                "PIPE_CULVERT",
                "design",
                14100.0,
                "1x1.2m",
                None,
                None,
                "New",
                p_dpr_c2,
            ),
            StructureRecord(
                "dp3",
                "DRAFT_DPR",
                "MINOR_BRIDGE",
                "design",
                7950.0,
                "2x15m",
                None,
                None,
                "Widening",
                p_dpr_br,
            ),
            StructureRecord(
                "dp4", "DRAFT_DPR", "VUP", "design", 16000.0, "1x20m", 5.8, None, "New", p_dpr_vup
            ),
        ],
        boq=[
            BoqItemRecord(
                "b1",
                "Bill-01",
                4,
                "1.01",
                "Granular Sub Base (GSB)",
                "granular sub base gsb",
                "Cum",
                1000.0,
                1200.0,
                1200000.0,
                "=D4*E4",
                0,
                p_b1,
            ),
            BoqItemRecord(
                "b2",
                "Bill-01",
                5,
                "1.02",
                "Wet Mix Macadam (WMM)",
                "wet mix macadam wmm",
                "Cum",
                500.0,
                1800.0,
                900000.0,
                "=D5*E5",
                0,
                p_b2,
            ),
            BoqItemRecord(
                "b3",
                "Bill-01",
                6,
                "1.03",
                "Dense Bituminous Macadam (DBM)",
                "dense bituminous macadam dbm",
                "Cum",
                400.0,
                6500.0,
                2600000.0,
                "=D6*E6",
                0,
                p_b3,
            ),
            BoqItemRecord(
                "b4",
                "Bill-01",
                7,
                "1.04",
                "Bituminous Concrete (BC)",
                "bituminous concrete bc",
                "Cum",
                200.0,
                8500.0,
                1700000.0,
                "=D7*E7",
                0,
                p_b4,
            ),
            BoqItemRecord(
                "bsub",
                "Bill-01",
                8,
                None,
                "Sub-Total Bill 01",
                "sub total bill 01",
                None,
                None,
                None,
                6400000.0,
                "=SUM(F4:F7)",
                1,
                p_b_sub,
            ),
        ],
        chmap=[
            ChainageMappingRecord(0.0, 0.0, None),
            ChainageMappingRecord(8000.0, 7950.0, None),
            ChainageMappingRecord(20000.0, 19950.0, None),
        ],
        kmz_len=total_len,
        kmz_prov=p_kmz,
        traffic=[TrafficSurveyRecord("tr1", 20.0, 8.0, 45.0, 45.0, 6.0, "4-Lane", p_traf)],
        pavement=[
            PavementDesignRecord(
                "pv1",
                "PAVEMENT_DESIGN",
                "FLEXIBLE",
                "unspecified",
                None,
                None,
                20.0,
                45.0,
                50.0,
                130.0,
                250.0,
                200.0,
                None,
                None,
                p_pav,
            ),
            PavementDesignRecord(
                "pv2",
                "TCS_SCHEDULE",
                "FLEXIBLE",
                "design",
                0.0,
                total_len,
                None,
                None,
                50.0,
                130.0,
                250.0,
                200.0,
                None,
                None,
                p_tcs1,
            ),
        ],
        kpis=[
            SummaryKpiRecord(
                "kpi1",
                "APPRAISAL_PPT",
                total_len,
                450.0,
                2,
                1,
                None,
                1,
                None,
                None,
                None,
                None,
                p_ppt,
            ),
        ],
    )
    return state, spans


def _update_span_text(
    spans: dict[str, ProvenanceSpanRow],
    pid: str,
    raw_text: str,
    numeric_value: float | None,
) -> None:
    sp = spans[pid]
    spans[pid] = ProvenanceSpanRow(
        id=sp.id,
        project_id=sp.project_id,
        file_id=sp.file_id,
        file_name=sp.file_name,
        location_ref=sp.location_ref,
        page_num=sp.page_num,
        sheet_name=sp.sheet_name,
        cell_ref=sp.cell_ref,
        raw_text=raw_text,
        numeric_value=numeric_value,
    )


def generate_fault_injection_suite(
    project_id: str,
    irc_standard: IrcCodeLiteral = "IRC_SP_84_2019",
    terrain_class: TerrainLiteral = "PLAIN_ROLLING",
    seed: int = 42,
) -> list[MutatedFixture]:
    """Generate 50 fault-injected fixtures (10 per suite) plus 10 clean negative controls."""
    rng = random.Random(seed)
    fixtures: list[MutatedFixture] = []

    # 10 clean negative-control packages
    for idx in range(10):
        state, spans = _make_clean_baseline(project_id, irc_standard, terrain_class, rng)
        fixtures.append(
            MutatedFixture(
                fixture_id=f"clean-{idx + 1}",
                is_clean=True,
                expected_suite=None,
                expected_rule_id=None,
                description=f"Clean negative control package #{idx + 1}",
                bundle=state.to_bundle(),
                provenance_spans=spans,
            )
        )

    # Suite A: 10 CHAINAGE faults
    for idx in range(10):
        state, spans = _make_clean_baseline(project_id, irc_standard, terrain_class, rng)
        seg1_len = state.seg1_len
        total_len = state.total_len
        rule_id = "CHN-002"
        desc = ""
        if idx in (0, 1):
            gap = rng.choice([80.0, 250.0])
            s2 = state.tcs[1]
            state.tcs[1] = TcsSegmentRecord(
                "t2",
                "TCS_SCHEDULE",
                "design",
                seg1_len + gap,
                total_len,
                total_len - (seg1_len + gap),
                "TCS-2",
                7.5,
                1.5,
                2.0,
                s2.provenance_id,
            )
            desc = f"TCS chainage gap of {gap} m"
        elif idx in (2, 3):
            ov = rng.choice([60.0, 300.0])
            s2 = state.tcs[1]
            state.tcs[1] = TcsSegmentRecord(
                "t2",
                "TCS_SCHEDULE",
                "design",
                seg1_len - ov,
                total_len,
                total_len - (seg1_len - ov),
                "TCS-2",
                7.5,
                1.5,
                2.0,
                s2.provenance_id,
            )
            rule_id = "CHN-003"
            desc = f"TCS chainage overlap of {ov} m"
        elif idx in (4, 5):
            s1 = state.tcs[0]
            state.tcs[0] = TcsSegmentRecord(
                "t1",
                "TCS_SCHEDULE",
                "design",
                seg1_len,
                0.0,
                seg1_len,
                "TCS-1",
                7.5,
                1.5,
                2.0,
                s1.provenance_id,
            )
            rule_id = "CHN-001"
            desc = "Reversed TCS start/end chainage"
        elif idx in (6, 7):
            state.kmz_len = total_len + rng.choice([1200.0, 2500.0])
            rule_id = "CHN-004"
            desc = "Cross-document KMZ vs TCS/PPT total length divergence"
        else:
            narrow_w = rng.choice([5.5, 6.2])
            s1 = state.tcs[0]
            _update_span_text(
                spans,
                s1.provenance_id,
                f"TCS-1 | Km 0+000 to Km 10+000 | CW {narrow_w}m | PS 1.5m",
                narrow_w,
            )
            state.tcs[0] = TcsSegmentRecord(
                "t1",
                "TCS_SCHEDULE",
                "design",
                0.0,
                seg1_len,
                seg1_len,
                "TCS-1",
                narrow_w,
                1.5,
                2.0,
                s1.provenance_id,
            )
            rule_id = "CHN-005"
            desc = f"Deficient carriageway width {narrow_w} m"

        fixtures.append(
            MutatedFixture(
                fixture_id=f"fault-A-{idx + 1}",
                is_clean=False,
                expected_suite="CHAINAGE",
                expected_rule_id=rule_id,
                description=desc,
                bundle=state.to_bundle(),
                provenance_spans=spans,
            )
        )

    # Suite B: 10 GEOMETRY faults
    for idx in range(10):
        state, spans = _make_clean_baseline(project_id, irc_standard, "PLAIN_ROLLING", rng)
        c2 = state.curves[1]
        rule_id = "GEO-001"
        desc = ""
        if idx in (0, 1):
            bad_r = rng.choice([180.0, 240.0])
            state.curves[1] = CurveRecord(
                "c2",
                "HC-2",
                "design",
                12400.0,
                12250.0,
                12550.0,
                bad_r,
                24.0,
                140.0,
                5.5,
                0.8,
                100.0,
                c2.provenance_id,
            )
            _update_span_text(spans, c2.provenance_id, f"HC-2 | 12+400 | R={bad_r:g}", bad_r)
            desc = f"Radius {bad_r} m below absolute minimum"
        elif idx in (2, 3):
            bad_r = 380.0
            state.curves[1] = CurveRecord(
                "c2",
                "HC-2",
                "design",
                12400.0,
                12250.0,
                12550.0,
                bad_r,
                24.0,
                90.0,
                5.5,
                0.0,
                100.0,
                c2.provenance_id,
            )
            _update_span_text(spans, c2.provenance_id, f"HC-2 | 12+400 | R={bad_r:g}", bad_r)
            desc = "Radius below ruling minimum"
        elif idx in (4, 5):
            bad_e = rng.choice([8.2, 9.5])
            state.curves[1] = CurveRecord(
                "c2",
                "HC-2",
                "design",
                12400.0,
                12250.0,
                12550.0,
                650.0,
                24.0,
                75.0,
                bad_e,
                0.0,
                100.0,
                c2.provenance_id,
            )
            rule_id = "GEO-002"
            desc = f"Superelevation {bad_e}% exceeds 7.0%"
        elif idx in (6, 7):
            state.curves[1] = CurveRecord(
                "c2",
                "HC-2",
                "design",
                12400.0,
                12250.0,
                12550.0,
                650.0,
                24.0,
                15.0,
                5.5,
                0.0,
                100.0,
                c2.provenance_id,
            )
            rule_id = "GEO-003"
            desc = "Insufficient spiral transition length"
        else:
            state.curves[1] = CurveRecord(
                "c2",
                "HC-2",
                "design",
                12400.0,
                12250.0,
                12550.0,
                270.0,
                24.0,
                90.0,
                6.0,
                0.0,
                80.0,
                c2.provenance_id,
            )
            rule_id = "GEO-004"
            desc = "Missing extra widening on R=270 m curve"

        fixtures.append(
            MutatedFixture(
                fixture_id=f"fault-B-{idx + 1}",
                is_clean=False,
                expected_suite="GEOMETRY",
                expected_rule_id=rule_id,
                description=desc,
                bundle=state.to_bundle(),
                provenance_spans=spans,
            )
        )

    # Suite C: 10 RECONCILIATION faults
    for idx in range(10):
        state, spans = _make_clean_baseline(project_id, irc_standard, terrain_class, rng)
        rule_id = "REC-001"
        desc = ""
        k0 = state.kpis[0]
        if idx in (0, 1):
            state.kpis[0] = SummaryKpiRecord(
                "kpi1",
                "APPRAISAL_PPT",
                state.total_len,
                450.0,
                5,
                1,
                None,
                1,
                None,
                None,
                None,
                None,
                k0.provenance_id,
            )
            desc = "Culvert count mismatch Schedule B vs Appraisal PPT"
        elif idx in (2, 3):
            state.kpis[0] = SummaryKpiRecord(
                "kpi1",
                "APPRAISAL_PPT",
                state.total_len,
                450.0,
                2,
                3,
                None,
                1,
                None,
                None,
                None,
                None,
                k0.provenance_id,
            )
            desc = "Minor bridge count mismatch Schedule B vs Appraisal PPT"
        elif idx in (4, 5):
            state.structures = [
                s
                for s in state.structures
                if not (s.source_role == "DRAFT_DPR" and s.structure_type == "VUP")
            ]
            desc = "VUP missing from Draft DPR vs Schedule B/PPT"
        elif idx in (6, 7):
            extra_prov = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{project_id}:extra-sa-br:{idx}"))
            spans[extra_prov] = ProvenanceSpanRow(
                extra_prov,
                project_id,
                "f-scha",
                "Schedule_A.pdf",
                "Page 2",
                2,
                None,
                None,
                "Existing Major Bridge at Km 18+500",
                18500.0,
            )
            state.structures.append(
                StructureRecord(
                    "sa2",
                    "SCHEDULE_A",
                    "MAJOR_BRIDGE",
                    "existing",
                    18500.0,
                    "4x30m",
                    None,
                    None,
                    "Retain",
                    extra_prov,
                )
            )
            rule_id = "REC-002"
            desc = "Existing Schedule A major bridge unaddressed in Schedule B"
        else:
            bad_vc = rng.choice([4.4, 4.8])
            vup_idx = next(
                i
                for i, s in enumerate(state.structures)
                if s.source_role == "SCHEDULE_B" and s.structure_type == "VUP"
            )
            vup_s = state.structures[vup_idx]
            _update_span_text(
                spans, vup_s.provenance_id, f"VUP at Km 16+000 VC={bad_vc:g}m", bad_vc
            )
            state.structures[vup_idx] = StructureRecord(
                "sb4",
                "SCHEDULE_B",
                "VUP",
                "design",
                16000.0,
                "1x20m",
                bad_vc,
                None,
                "New",
                vup_s.provenance_id,
            )
            rule_id = "REC-003"
            desc = f"VUP vertical clearance {bad_vc} m < 5.5 m"

        fixtures.append(
            MutatedFixture(
                fixture_id=f"fault-C-{idx + 1}",
                is_clean=False,
                expected_suite="RECONCILIATION",
                expected_rule_id=rule_id,
                description=desc,
                bundle=state.to_bundle(),
                provenance_spans=spans,
            )
        )

    # Suite D: 10 PAVEMENT faults
    for idx in range(10):
        state, spans = _make_clean_baseline(project_id, irc_standard, terrain_class, rng)
        pv0 = state.pavement[0]
        pv1 = state.pavement[1]
        rule_id = "PAV-001"
        desc = ""
        if idx in (0, 1):
            low_msa = 28.0
            state.pavement[0] = PavementDesignRecord(
                "pv1",
                "PAVEMENT_DESIGN",
                "FLEXIBLE",
                "unspecified",
                None,
                None,
                20.0,
                low_msa,
                50.0,
                130.0,
                250.0,
                200.0,
                None,
                None,
                pv0.provenance_id,
            )
            _update_span_text(spans, pv0.provenance_id, f"Design MSA: {low_msa:g}", low_msa)
            desc = "Pavement design MSA below Traffic Survey MSA"
        elif idx in (2, 3):
            low_life = 10.0
            state.pavement[0] = PavementDesignRecord(
                "pv1",
                "PAVEMENT_DESIGN",
                "FLEXIBLE",
                "unspecified",
                None,
                None,
                low_life,
                45.0,
                50.0,
                130.0,
                250.0,
                200.0,
                None,
                None,
                pv0.provenance_id,
            )
            _update_span_text(
                spans, pv0.provenance_id, f"Design Life: {low_life:g} years", low_life
            )
            rule_id = "PAV-002"
            desc = "Pavement design life below IRC standard"
        elif idx in (4, 5):
            low_dbm = 60.0
            state.pavement[0] = PavementDesignRecord(
                "pv1",
                "PAVEMENT_DESIGN",
                "FLEXIBLE",
                "unspecified",
                None,
                None,
                20.0,
                45.0,
                50.0,
                low_dbm,
                250.0,
                200.0,
                None,
                None,
                pv0.provenance_id,
            )
            state.pavement[1] = PavementDesignRecord(
                "pv2",
                "TCS_SCHEDULE",
                "FLEXIBLE",
                "design",
                0.0,
                state.total_len,
                None,
                None,
                50.0,
                low_dbm,
                250.0,
                200.0,
                None,
                None,
                pv1.provenance_id,
            )
            _update_span_text(spans, pv0.provenance_id, f"DBM: {low_dbm:g} mm", low_dbm)
            rule_id = "PAV-003"
            desc = "DBM thickness below IRC minimum for 45 MSA"
        elif idx in (6, 7):
            state.pavement[1] = PavementDesignRecord(
                "pv2",
                "TCS_SCHEDULE",
                "FLEXIBLE",
                "design",
                0.0,
                state.total_len,
                None,
                None,
                30.0,
                130.0,
                250.0,
                200.0,
                None,
                None,
                pv1.provenance_id,
            )
            rule_id = "PAV-004"
            desc = "Pavement Design BC=50mm vs TCS BC=30mm (>5mm mismatch)"
        else:
            filtered = [b for b in state.boq if "bituminous concrete" not in b.normalized_desc]
            new_sum = sum(float(b.cached_amount or 0.0) for b in filtered if b.is_subtotal == 0)
            state.boq = [
                BoqItemRecord(
                    b.id,
                    b.sheet_name,
                    b.row_num,
                    b.item_code,
                    b.description,
                    b.normalized_desc,
                    b.unit,
                    b.quantity,
                    b.rate,
                    new_sum,
                    "=SUM(F4:F6)",
                    1,
                    b.provenance_id,
                )
                if b.is_subtotal == 1
                else b
                for b in filtered
            ]
            rule_id = "PAV-005"
            desc = "Designed BC pavement layer missing from BOQ"

        fixtures.append(
            MutatedFixture(
                fixture_id=f"fault-D-{idx + 1}",
                is_clean=False,
                expected_suite="PAVEMENT",
                expected_rule_id=rule_id,
                description=desc,
                bundle=state.to_bundle(),
                provenance_spans=spans,
            )
        )

    # Suite E: 10 BOQ faults
    for idx in range(10):
        state, spans = _make_clean_baseline(project_id, irc_standard, terrain_class, rng)
        b0 = state.boq[0]
        b_sub = state.boq[4]
        rule_id = "BOQ-001"
        desc = ""
        if idx in (0, 1):
            stale = 950000.0
            _update_span_text(spans, b0.provenance_id, f"1.01 | GSB | {stale:g}", stale)
            state.boq[0] = BoqItemRecord(
                "b1",
                "Bill-01",
                4,
                "1.01",
                "Granular Sub Base (GSB)",
                "granular sub base gsb",
                "Cum",
                1000.0,
                1200.0,
                stale,
                "=D4*E4",
                0,
                b0.provenance_id,
            )
            desc = "BOQ qty*rate vs cached amount mismatch"
        elif idx in (2, 3):
            state.boq[4] = BoqItemRecord(
                "bsub",
                "Bill-01",
                8,
                None,
                "Sub-Total Bill 01",
                "sub total bill 01",
                None,
                None,
                None,
                7100000.0,
                "=SUM(F4:F7)",
                1,
                b_sub.provenance_id,
            )
            rule_id = "BOQ-002"
            desc = "BOQ SUM subtotal mismatch"
        elif idx in (4, 5):
            extra_sub_p = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{project_id}:boq-sub2:{idx}"))
            spans[extra_sub_p] = ProvenanceSpanRow(
                extra_sub_p,
                project_id,
                "f-boq",
                "Cost_Estimate.xlsx",
                "Bill-01!F9",
                None,
                "Bill-01",
                "F9",
                "Grand Total | =SUM(F4:F8)",
                12800000.0,
            )
            state.boq.append(
                BoqItemRecord(
                    "bgrand",
                    "Bill-01",
                    9,
                    None,
                    "Grand Total",
                    "grand total",
                    None,
                    None,
                    None,
                    12800000.0,
                    "=SUM(F4:F8)",
                    1,
                    extra_sub_p,
                )
            )
            rule_id = "BOQ-002"
            desc = "Double counting nested subtotal inside SUM range"
        elif idx == 6:
            dup_p = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{project_id}:boq-dup:{idx}"))
            spans[dup_p] = ProvenanceSpanRow(
                dup_p,
                project_id,
                "f-boq",
                "Cost_Estimate.xlsx",
                "Bill-01!F10",
                None,
                "Bill-01",
                "F10",
                "1.09 | Granular Sub Base (GSB) | Cum | 250 | 1200 | 300000",
                300000.0,
            )
            state.boq.append(
                BoqItemRecord(
                    "bdup",
                    "Bill-01",
                    10,
                    "1.09",
                    "Granular Sub Base (GSB)",
                    "granular sub base gsb",
                    "Cum",
                    250.0,
                    1200.0,
                    300000.0,
                    "=D10*E10",
                    0,
                    dup_p,
                )
            )
            rule_id = "BOQ-003"
            desc = "Intra-sheet duplicate BOQ description in Bill-01"
        elif idx == 7:
            dup_p = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{project_id}:boq-dup:{idx}"))
            spans[dup_p] = ProvenanceSpanRow(
                dup_p,
                project_id,
                "f-boq",
                "Cost_Estimate.xlsx",
                "Bill-02!F4",
                None,
                "Bill-02",
                "F4",
                "2.01 | Granular Sub Base (GSB) | Cum | 1000 | 1200 | 1200000",
                1200000.0,
            )
            state.boq.append(
                BoqItemRecord(
                    "bdup",
                    "Bill-02",
                    4,
                    "2.01",
                    "Granular Sub Base (GSB)",
                    "granular sub base gsb",
                    "Cum",
                    1000.0,
                    1200.0,
                    1200000.0,
                    "=D4*E4",
                    0,
                    dup_p,
                )
            )
            rule_id = "BOQ-003B"
            desc = "Cross-sheet copy-paste BOQ description with identical quantity"
        else:
            state.boq[0] = BoqItemRecord(
                "b1",
                "Bill-01",
                4,
                "1.01",
                "Granular Sub Base (GSB)",
                "granular sub base gsb",
                "RM",
                1000.0,
                1200.0,
                1200000.0,
                "=D4*E4",
                0,
                b0.provenance_id,
            )
            rule_id = "BOQ-004"
            desc = "Incompatible measurement unit RM for GSB"

        fixtures.append(
            MutatedFixture(
                fixture_id=f"fault-E-{idx + 1}",
                is_clean=False,
                expected_suite="BOQ",
                expected_rule_id=rule_id,
                description=desc,
                bundle=state.to_bundle(),
                provenance_spans=spans,
            )
        )

    return fixtures
