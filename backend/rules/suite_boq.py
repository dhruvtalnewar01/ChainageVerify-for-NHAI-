"""Suite E: Deterministic BOQ formula audit, subtotal verification, duplicate & unit checks."""

from __future__ import annotations

import difflib
import re
from collections import defaultdict

from backend.rules.models import AuditFindingCandidate, BoqItemRecord, VerificationBundle

_SUM_RANGE_RE = re.compile(
    r"^=\s*(?P<fn>SUM|SUBTOTAL)\s*\(\s*(?:9\s*,\s*|109\s*,\s*)?"
    r"(?P<c1>[A-Z]{1,3})(?P<r1>\d+)\s*:\s*(?P<c2>[A-Z]{1,3})(?P<r2>\d+)\s*\)$",
    re.IGNORECASE,
)

_CANONICAL_UNITS: dict[str, str] = {
    "cum": "CUM",
    "cu.m": "CUM",
    "m3": "CUM",
    "cubic meter": "CUM",
    "cubic metre": "CUM",
    "sqm": "SQM",
    "sq.m": "SQM",
    "sqmt": "SQM",
    "sq.mt": "SQM",
    "sq.mtr": "SQM",
    "m2": "SQM",
    "square meter": "SQM",
    "square metre": "SQM",
    "rm": "RM",
    "rmt": "RM",
    "m": "RM",
    "mtr": "RM",
    "mtrs": "RM",
    "km": "KM",
    "kms": "KM",
    "mt": "MT",
    "tonne": "MT",
    "tonnes": "MT",
    "ton": "MT",
    "kg": "KG",
    "kgs": "KG",
    "nos": "NOS",
    "no": "NOS",
    "no.": "NOS",
    "nos.": "NOS",
    "each": "NOS",
    "ls": "LS",
    "lump sum": "LS",
    "lumpsum": "LS",
}

_EXPECTED_WORK_UNITS: tuple[tuple[re.Pattern[str], frozenset[str], str], ...] = (
    (
        re.compile(
            r"\b(?:granular\s+sub[\s\-]?base|wet\s+mix\s+macadam|dense\s+bituminous\s+macadam|dry\s+lean\s+concrete|pavement\s+quality\s+concrete|earthwork\s+excavation)\b",
            re.I,
        ),
        frozenset({"CUM", "MT"}),
        "CUM (or MT)",
    ),
    (
        re.compile(r"\b(?:prime\s+coat|tack\s+coat|seal\s+coat|road\s+marking)\b", re.I),
        frozenset({"SQM", "MT", "KM"}),
        "SQM",
    ),
    (
        re.compile(
            r"\b(?:w[\s\-]?beam\s+crash\s+barrier|metal\s+beam\s+crash\s+barrier|"
            r"(?<!footpath/separator by providing )(?<!footpath/)\bkerb\s+stone\b(?!.*footpath))",
            re.I,
        ),
        frozenset({"RM", "KM", "NOS"}),
        "RM",
    ),
)

_EXCEL_ERR_RE = re.compile(r"^#(?:REF!|NAME\?|VALUE!|N/A|DIV/0!|NUM!|NULL!)$", re.I)
_EXCEL_ERR_WORDS = frozenset({"ref", "na", "name", "value", "div 0", "num", "null"})
_CONCRETE_GRADE_RE = re.compile(r"\bm[\s\-]*(10|15|20|25|30|35|40|45|50|55|60)\b", re.I)
_STEEL_GRADE_RE = re.compile(r"\bfe[\s\-]*(415|500|550|600)\b", re.I)
_GRADING_RE = re.compile(r"\bgrad(?:e|ing)\s*[:\-]?\s*([ivx]+|\d+|[a-d])\b", re.I)
_WATT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:watts?|w)\b", re.I)
_DIM_MM_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:mm|cm)\b", re.I)
_MAT_QUALIFIER_RE = re.compile(
    r"\b(bituminous\s+surface|granular\s+surface|bituminous|granular|pqc|dlc|wmm|gsb|"
    r"dbm|bc|rcc|pcc|tmt|gabion|stone|rs[\-\s]?1|ss[\-\s]?1|vg[\-\s]?30|vg[\-\s]?40|"
    r"soil|rock|fly\s*ash|moorum)\b",
    re.I,
)


_FOOTPATH_SURFACING_RE = re.compile(
    r"\b(?:footpath|paver\s*block|interlocking\s+(?:concrete\s+)?block|separator)\b",
    re.I,
)


def _normalize_sor_item_code(code: str | None) -> str:
    """Normalize SoR item/sub-item reference string for exact rate parity checks."""
    if not code:
        return ""
    return re.sub(r"\s+", " ", code.strip().upper())


def _normalize_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    raw = unit.strip()
    if not raw or raw.startswith("=") or _EXCEL_ERR_RE.match(raw):
        return None
    cleaned = re.sub(r"\s+", " ", raw.lower()).rstrip(".")
    return _CANONICAL_UNITS.get(cleaned, cleaned.upper())


def _is_valid_boq_audit_item(item: BoqItemRecord) -> bool:
    """Return True if a leaf BOQ row has meaningful non-error text for audit grouping."""
    desc = (item.description or "").strip()
    norm = (item.normalized_desc or "").strip()
    if not desc or not norm or len(norm) < 12:
        return False
    if desc.startswith("#") or "#REF!" in desc.upper() or norm.lower() in _EXCEL_ERR_WORDS:
        return False
    return True


def _is_nontrivial_item_code(code: str | None) -> bool:
    """Avoid flagging reused serial numbers like '1', '2', '3' as duplicate item codes."""
    if not code:
        return False
    c = code.strip()
    if len(c) < 3 or c.isdigit() or _EXCEL_ERR_RE.match(c) or c.startswith("="):
        return False
    return bool(re.search(r"[./\-A-Za-z]", c))


def _extract_boq_qualifiers(desc: str) -> tuple[str, ...]:
    """Extract engineering grade, grading, rating, and material qualifiers for parity matching."""
    quals: set[str] = set()
    for m in _CONCRETE_GRADE_RE.finditer(desc):
        quals.add(f"M{m.group(1)}")
    for m in _STEEL_GRADE_RE.finditer(desc):
        quals.add(f"FE{m.group(1)}")
    for m in _GRADING_RE.finditer(desc):
        quals.add(f"GRADE_{m.group(1).upper()}")
    for m in _WATT_RE.finditer(desc):
        quals.add(f"W_{m.group(1)}")
    for m in _DIM_MM_RE.finditer(desc):
        quals.add(f"DIM_{m.group(1)}")
    for m in _MAT_QUALIFIER_RE.finditer(desc):
        quals.add(f"MAT_{m.group(1).upper()}")
    return tuple(sorted(quals))


def _distinct_boq_item_spec(a: BoqItemRecord, b: BoqItemRecord) -> bool:
    """Return True when two high-similarity BOQ descriptions represent distinct MoRTH items."""
    num_pat = r"(?<![A-Za-z])\d+(?:\.\d+)?(?![A-Za-z])"
    nums_a = tuple(float(m) for m in re.findall(num_pat, a.normalized_desc))
    nums_b = tuple(float(m) for m in re.findall(num_pat, b.normalized_desc))
    if nums_a != nums_b:
        return True

    head_a = re.sub(r"\s+", " ", a.description.split("(", 1)[0].strip().lower())
    head_b = re.sub(r"\s+", " ", b.description.split("(", 1)[0].strip().lower())
    if "(" in a.description and "(" in b.description and head_a and head_b and head_a != head_b:
        return True

    if ("embankment" in a.normalized_desc) != ("embankment" in b.normalized_desc):
        return True
    if ("subgrade" in a.normalized_desc) != ("subgrade" in b.normalized_desc):
        return True

    if a.rate is not None and b.rate is not None and max(abs(a.rate), abs(b.rate)) > 0:
        if abs(a.rate - b.rate) / max(abs(a.rate), abs(b.rate)) > 0.05:
            return True
    return False


def _desc_similarity_match(a: BoqItemRecord, b: BoqItemRecord, min_ratio: float = 0.92) -> float:
    if a.normalized_desc == b.normalized_desc:
        return 1.0
    if min(len(a.normalized_desc), len(b.normalized_desc)) < 18:
        return 0.0
    if abs(len(a.normalized_desc) - len(b.normalized_desc)) > 0.2 * max(
        len(a.normalized_desc), len(b.normalized_desc)
    ):
        return 0.0
    ratio = difflib.SequenceMatcher(None, a.normalized_desc, b.normalized_desc).ratio()
    return ratio if ratio >= min_ratio else 0.0


def run_boq_suite(bundle: VerificationBundle) -> list[AuditFindingCandidate]:
    """Execute Suite E deterministic BOQ arithmetic, subtotal, duplicate, and unit audits."""
    if not bundle.boq_items:
        return []

    findings: list[AuditFindingCandidate] = []
    by_sheet: dict[str, list[BoqItemRecord]] = defaultdict(list)
    for item in bundle.boq_items:
        by_sheet[item.sheet_name].append(item)

    # 1. Leaf item arithmetic (qty * rate vs cached_amount)
    for item in bundle.boq_items:
        if item.is_subtotal == 1:
            continue
        if item.quantity is None or item.rate is None or item.cached_amount is None:
            if (
                item.quantity is not None
                and item.quantity > 0
                and item.cached_amount is not None
                and item.cached_amount > 0
                and not item.unit
            ):
                findings.append(
                    AuditFindingCandidate(
                        rule_id="BOQ-004",
                        suite="BOQ",
                        severity="MINOR",
                        title=f"Missing BOQ Unit ({item.sheet_name}!R{item.row_num})",
                        chainage_m=None,
                        extracted_value_summary=(
                            f"Item '{item.description[:60]}' omits measurement unit"
                        ),
                        expected_rule_summary=(
                            "Every priced BOQ line item must specify a standard MoRTH unit"
                        ),
                        irc_clause_ref="MoRTH / NHAI Standard BOQ Format",
                        default_observation_text=(
                            f"BOQ item '{item.description}' on {item.sheet_name} "
                            f"row {item.row_num} omits a unit of measurement."
                        ),
                        default_suggested_action=(
                            "Specify the applicable MoRTH unit (Cum, Sqm, MT, RM, Nos)."
                        ),
                        provenance_ids=(item.provenance_id,),
                    )
                )
            continue

        expected_amt = round(item.quantity * item.rate, 2)
        diff = abs(expected_amt - item.cached_amount)
        pct_diff = (diff / max(abs(expected_amt), 1.0)) * 100.0
        if diff > 1.0 or (abs(expected_amt) > 0 and diff / abs(expected_amt) > 0.001):
            findings.append(
                AuditFindingCandidate(
                    rule_id="BOQ-001",
                    suite="BOQ",
                    severity="CRITICAL",
                    title=f"BOQ Arithmetic Mismatch ({item.sheet_name}!R{item.row_num})",
                    chainage_m=None,
                    extracted_value_summary=(
                        f"qty ({item.quantity:g}) x rate ({item.rate:,.2f}) = {expected_amt:,.2f} "
                        f"vs cached={item.cached_amount:,.2f} (delta={diff:,.2f}, {pct_diff:.2f}%)"
                    ),
                    expected_rule_summary=(
                        "Cached amount must equal quantity x rate within Rs. 1.00 or 0.1%"
                    ),
                    irc_clause_ref="NHAI Cost Estimate Scrutiny / Financial Propriety",
                    default_observation_text=(
                        f"Line item '{item.description}' ({item.sheet_name} row {item.row_num}) "
                        f"reports cached Rs. {item.cached_amount:,.2f}, whereas "
                        f"{item.quantity:g} x Rs. {item.rate:,.2f} = Rs. {expected_amt:,.2f}."
                    ),
                    default_suggested_action=(
                        "Correct the Excel formula or cached value so amount equals qty x rate."
                    ),
                    provenance_ids=(item.provenance_id,),
                    expected_span_tokens=(f"{item.cached_amount:g}",),
                )
            )

    # 2. Subtotal / SUM / SUBTOTAL formula reconciliation & double counting check
    for sheet_name, sheet_items in by_sheet.items():
        sorted_items = sorted(sheet_items, key=lambda x: x.row_num)
        rows_by_num = {it.row_num: it for it in sorted_items}

        for idx, sub_item in enumerate(sorted_items):
            if sub_item.is_subtotal != 1 or sub_item.cached_amount is None:
                continue

            if sub_item.formula_str:
                m_sum = _SUM_RANGE_RE.match(sub_item.formula_str.strip())
                if m_sum:
                    fn_name = m_sum.group("fn").upper()
                    r1 = int(m_sum.group("r1"))
                    r2 = int(m_sum.group("r2"))
                    low_r, high_r = min(r1, r2), max(r1, r2)
                    in_range = [
                        rows_by_num[r]
                        for r in range(low_r, high_r + 1)
                        if r in rows_by_num and r != sub_item.row_num
                    ]
                    nested_subs = [it for it in in_range if it.is_subtotal == 1]
                    has_leaf_rows = any(it.is_subtotal == 0 for it in in_range)
                    has_nested_sum_formula = any(
                        ns.formula_str is not None
                        and _SUM_RANGE_RE.match(ns.formula_str.strip()) is not None
                        for ns in nested_subs
                    )

                    if (
                        fn_name == "SUM"
                        and nested_subs
                        and len(in_range) >= 2
                        and (has_leaf_rows or has_nested_sum_formula)
                    ):
                        provs = tuple(
                            dict.fromkeys(
                                (
                                    sub_item.provenance_id,
                                    *(ns.provenance_id for ns in nested_subs[:2]),
                                )
                            )
                        )
                        findings.append(
                            AuditFindingCandidate(
                                rule_id="BOQ-002",
                                suite="BOQ",
                                severity="CRITICAL",
                                title=(
                                    f"BOQ Double-Counting Risk ({sheet_name}!R{sub_item.row_num})"
                                ),
                                chainage_m=None,
                                extracted_value_summary=(
                                    f"{sub_item.formula_str} includes {len(nested_subs)} "
                                    "subtotal row(s) alongside line items"
                                ),
                                expected_rule_summary=(
                                    "SUM ranges must not include nested subtotal rows"
                                ),
                                irc_clause_ref="NHAI BOQ Audit / Abstract Integrity",
                                default_observation_text=(
                                    f"Subtotal row {sub_item.row_num} on '{sheet_name}' uses "
                                    f"{sub_item.formula_str}, spanning existing subtotal row(s) "
                                    "and creating double-counting risk."
                                ),
                                default_suggested_action=(
                                    "Use SUBTOTAL(9, ...) or sum only non-subtotal leaf rows."
                                ),
                                provenance_ids=provs,
                            )
                        )
                        continue

                    target_rows = (
                        [it for it in in_range if it.is_subtotal == 0]
                        if fn_name == "SUBTOTAL"
                        else in_range
                    )
                    if target_rows and all(it.cached_amount is not None for it in target_rows):
                        computed_sum = sum(float(it.cached_amount or 0.0) for it in target_rows)
                        diff = abs(computed_sum - sub_item.cached_amount)
                        if diff > 1.0 and (
                            abs(computed_sum) == 0 or diff / abs(computed_sum) > 0.001
                        ):
                            findings.append(
                                AuditFindingCandidate(
                                    rule_id="BOQ-002",
                                    suite="BOQ",
                                    severity="CRITICAL",
                                    title=(
                                        f"BOQ Subtotal Mismatch ({sheet_name}!R{sub_item.row_num})"
                                    ),
                                    chainage_m=None,
                                    extracted_value_summary=(
                                        f"{sub_item.formula_str} sum={computed_sum:,.2f} "
                                        f"vs cached={sub_item.cached_amount:,.2f} "
                                        f"(delta={diff:,.2f})"
                                    ),
                                    expected_rule_summary=(
                                        "Subtotal must match sum of component rows within 0.1%"
                                    ),
                                    irc_clause_ref="NHAI Cost Estimate Scrutiny",
                                    default_observation_text=(
                                        f"Subtotal '{sub_item.description}' ({sheet_name} "
                                        f"row {sub_item.row_num}) states "
                                        f"Rs. {sub_item.cached_amount:,.2f} vs "
                                        f"Rs. {computed_sum:,.2f}."
                                    ),
                                    default_suggested_action=(
                                        "Recalculate workbook formulas and verify subtotal range."
                                    ),
                                    provenance_ids=(sub_item.provenance_id,),
                                )
                            )
            else:
                # Non-formula subtotal row: sum preceding contiguous leaf items since prior subtotal
                block_leaves: list[BoqItemRecord] = []
                for prev in reversed(sorted_items[:idx]):
                    if prev.is_subtotal == 1:
                        break
                    block_leaves.append(prev)
                if block_leaves and all(it.cached_amount is not None for it in block_leaves):
                    computed_sum = sum(float(it.cached_amount or 0.0) for it in block_leaves)
                    diff = abs(computed_sum - sub_item.cached_amount)
                    if diff > 1.0 and (abs(computed_sum) == 0 or diff / abs(computed_sum) > 0.001):
                        findings.append(
                            AuditFindingCandidate(
                                rule_id="BOQ-002",
                                suite="BOQ",
                                severity="MAJOR",
                                title=(
                                    f"Hardcoded Total Mismatch ({sheet_name}!R{sub_item.row_num})"
                                ),
                                chainage_m=None,
                                extracted_value_summary=(
                                    f"Hardcoded subtotal={sub_item.cached_amount:,.2f} vs "
                                    f"section leaf sum={computed_sum:,.2f}"
                                ),
                                expected_rule_summary=(
                                    "Section subtotal must match sum of preceding leaf BOQ rows"
                                ),
                                irc_clause_ref="NHAI Cost Estimate Scrutiny",
                                default_observation_text=(
                                    f"Hardcoded subtotal '{sub_item.description}' on {sheet_name} "
                                    f"row {sub_item.row_num} ({sub_item.cached_amount:,.2f}) "
                                    f"disagrees with block sum ({computed_sum:,.2f})."
                                ),
                                default_suggested_action=(
                                    "Replace hardcoded total with an Excel SUM/SUBTOTAL formula."
                                ),
                                provenance_ids=(sub_item.provenance_id,),
                            )
                        )

    # 3. Intra-sheet duplicate check (BOQ-003): mutually exclusive Abstract sheets represent
    #    distinct project zones and are NOT duplicates unless appearing inside the SAME sheet.
    leaf_items = [
        it
        for it in bundle.boq_items
        if it.is_subtotal == 0 and _is_valid_boq_audit_item(it)
    ]
    quals_by_id: dict[str, tuple[str, ...]] = {
        it.id: _extract_boq_qualifiers(it.description) for it in leaf_items
    }
    units_by_id: dict[str, str | None] = {
        it.id: _normalize_unit(it.unit) for it in leaf_items
    }

    reported_intra_pairs: set[tuple[str, str]] = set()
    for sheet_name, sheet_items in by_sheet.items():
        sheet_leaves = [
            it for it in sheet_items if it.is_subtotal == 0 and _is_valid_boq_audit_item(it)
        ]
        n = len(sheet_leaves)
        for i in range(n):
            a = sheet_leaves[i]
            qa = quals_by_id[a.id]
            for j in range(i + 1, n):
                b = sheet_leaves[j]
                if qa != quals_by_id[b.id] or _distinct_boq_item_spec(a, b):
                    continue
                pair_key = (min(a.id, b.id), max(a.id, b.id))
                if pair_key in reported_intra_pairs:
                    continue

                ratio = _desc_similarity_match(a, b, min_ratio=0.95)
                code_match = (
                    _is_nontrivial_item_code(a.item_code)
                    and a.item_code == b.item_code
                    and difflib.SequenceMatcher(None, a.normalized_desc, b.normalized_desc).ratio()
                    >= 0.70
                )
                if ratio >= 0.95 or code_match:
                    reported_intra_pairs.add(pair_key)
                    match_reason = (
                        f"Identical item code '{a.item_code}'"
                        if code_match and ratio < 0.92
                        else f"Duplicate description ({ratio * 100:.0f}% match)"
                    )
                    findings.append(
                        AuditFindingCandidate(
                            rule_id="BOQ-003",
                            suite="BOQ",
                            severity="MAJOR",
                            title=f"Intra-Sheet Duplicate BOQ Item ({sheet_name})",
                            chainage_m=None,
                            extracted_value_summary=(
                                f"{match_reason}: '{a.description[:45]}' on "
                                f"R{a.row_num} & R{b.row_num}"
                            ),
                            expected_rule_summary=(
                                "Each work item must appear only once within the same BOQ sheet"
                            ),
                            irc_clause_ref="NHAI BOQ Duplication Audit",
                            default_observation_text=(
                                f"Duplicate item '{a.description}' appears twice in '{sheet_name}' "
                                f"(rows {a.row_num} and {b.row_num})."
                            ),
                            default_suggested_action=(
                                "Remove or consolidate the duplicate line item within the sheet."
                            ),
                            provenance_ids=(a.provenance_id, b.provenance_id),
                        )
                    )

    # 3B. Cross-sheet copy-paste audit (BOQ-003B): distinct sheets sharing description,
    #     grade/material qualifiers, AND identical non-zero quantity (within 0.01%).
    by_desc_qual_cluster: dict[tuple[str, tuple[str, ...]], list[BoqItemRecord]] = defaultdict(list)
    for it in leaf_items:
        by_desc_qual_cluster[(it.normalized_desc, quals_by_id[it.id])].append(it)

    reported_copy_pairs: set[tuple[str, str]] = set()
    for (_norm_desc, _quals), group in by_desc_qual_cluster.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            a = group[i]
            if a.quantity is None or a.quantity <= 0:
                continue
            for j in range(i + 1, len(group)):
                b = group[j]
                if a.sheet_name == b.sheet_name or b.quantity is None or b.quantity <= 0:
                    continue
                if abs(a.quantity - b.quantity) > max(1e-4, 0.0001 * abs(a.quantity)):
                    continue
                pair_key = (min(a.id, b.id), max(a.id, b.id))
                if pair_key in reported_copy_pairs:
                    continue
                reported_copy_pairs.add(pair_key)
                findings.append(
                    AuditFindingCandidate(
                        rule_id="BOQ-003B",
                        suite="BOQ",
                        severity="MAJOR",
                        title=(
                            f"Suspected Cross-Sheet BOQ Copy-Paste "
                            f"({a.sheet_name} & {b.sheet_name})"
                        ),
                        chainage_m=None,
                        extracted_value_summary=(
                            f"'{a.description[:45]}' has identical qty={a.quantity:g} in "
                            f"{a.sheet_name}!R{a.row_num} & {b.sheet_name}!R{b.row_num}"
                        ),
                        expected_rule_summary=(
                            "Independent zone sheets should carry site-specific quantities rather "
                            "than identical copy-pasted quantities"
                        ),
                        irc_clause_ref="NHAI BOQ Cross-Sheet Copy-Paste Audit",
                        default_observation_text=(
                            f"Item '{a.description}' appears on both '{a.sheet_name}' (row "
                            f"{a.row_num}) and '{b.sheet_name}' (row {b.row_num}) with identical "
                            f"non-zero quantity {a.quantity:g}."
                        ),
                        default_suggested_action=(
                            "Verify quantity takeoff calculations independently for each sheet to "
                            "ensure no inadvertent cross-sheet copy-paste double counting."
                        ),
                        provenance_ids=(a.provenance_id, b.provenance_id),
                    )
                )

    # 4. Incompatible unit for work item (BOQ-004)
    for it in leaf_items:
        norm_u = units_by_id[it.id]
        if norm_u:
            if _FOOTPATH_SURFACING_RE.search(it.description) and norm_u == "SQM":
                continue
            for work_re, allowed_units, expected_label in _EXPECTED_WORK_UNITS:
                if work_re.search(it.description) and norm_u not in allowed_units:
                    findings.append(
                        AuditFindingCandidate(
                            rule_id="BOQ-004",
                            suite="BOQ",
                            severity="MAJOR",
                            title=(
                                f"Incompatible Unit for Work Item ({it.sheet_name}!R{it.row_num})"
                            ),
                            chainage_m=None,
                            extracted_value_summary=(
                                f"'{it.description[:50]}' uses unit '{it.unit}' ({norm_u})"
                            ),
                            expected_rule_summary=f"Expected MoRTH unit: {expected_label}",
                            irc_clause_ref="MoRTH Specifications / Standard BOQ Units",
                            default_observation_text=(
                                f"BOQ item '{it.description}' ({it.sheet_name} row {it.row_num}) "
                                f"uses unit '{it.unit}', incompatible with {expected_label}."
                            ),
                            default_suggested_action=(
                                f"Correct measurement unit and rate basis to {expected_label}."
                            ),
                            provenance_ids=(it.provenance_id,),
                        )
                    )
                    break

    # 5 & 6. Cross-sheet unit rate inconsistency (BOQ-005) & unit mismatch (BOQ-006)
    for (_norm_desc, _quals), group in by_desc_qual_cluster.items():
        if len({it.sheet_name for it in group}) < 2:
            continue

        # Group by (canonical_unit, SoR item code & sub-item) for rate consistency (BOQ-005)
        by_unit_and_code: dict[tuple[str, str], list[BoqItemRecord]] = defaultdict(list)
        unit_entries: list[tuple[str, BoqItemRecord]] = []
        for it in group:
            u = units_by_id[it.id]
            if u:
                unit_entries.append((u, it))
                norm_code = _normalize_sor_item_code(it.item_code)
                if it.rate is not None and it.rate > 0 and norm_code:
                    by_unit_and_code[(u, norm_code)].append(it)

        distinct_units = {u for u, _ in unit_entries}
        if len(distinct_units) >= 2:
            first_u, first_it = unit_entries[0]
            other_u, other_it = next((u, it) for u, it in unit_entries[1:] if u != first_u)
            findings.append(
                AuditFindingCandidate(
                    rule_id="BOQ-006",
                    suite="BOQ",
                    severity="MINOR",
                    title="Cross-Sheet BOQ Measurement Unit Mismatch",
                    chainage_m=None,
                    extracted_value_summary=(
                        f"{first_it.sheet_name}!R{first_it.row_num} ({first_it.unit}) vs "
                        f"{other_it.sheet_name}!R{other_it.row_num} ({other_it.unit})"
                    ),
                    expected_rule_summary=(
                        "Consistent measurement unit across sheets for identical item & grade"
                    ),
                    irc_clause_ref="MoRTH Specifications / Standard BOQ Units",
                    default_observation_text=(
                        f"Work item '{first_it.description}' uses unit '{first_it.unit}' on "
                        f"{first_it.sheet_name} vs '{other_it.unit}' on {other_it.sheet_name}."
                    ),
                    default_suggested_action=(
                        "Standardize unit and rate basis across estimate schedules."
                    ),
                    provenance_ids=(first_it.provenance_id, other_it.provenance_id),
                )
            )

        for (canon_u, sor_code), rated_items in by_unit_and_code.items():
            if len({it.sheet_name for it in rated_items}) < 2:
                continue
            min_it = min(rated_items, key=lambda x: float(x.rate or 0.0))
            max_it = max(rated_items, key=lambda x: float(x.rate or 0.0))
            assert min_it.rate is not None and max_it.rate is not None
            if max_it.rate <= 0:
                continue
            rel_diff = (max_it.rate - min_it.rate) / max_it.rate
            if rel_diff > 0.02 and (max_it.rate - min_it.rate) > 1.0:
                findings.append(
                    AuditFindingCandidate(
                        rule_id="BOQ-005",
                        suite="BOQ",
                        severity="MAJOR",
                        title=(
                            f"Cross-Sheet Unit Rate Inconsistency ({min_it.sheet_name} vs "
                            f"{max_it.sheet_name})"
                        ),
                        chainage_m=None,
                        extracted_value_summary=(
                            f"'{min_it.description[:45]}' [{sor_code}] ({canon_u}): "
                            f"Rs {min_it.rate:,.2f} ({min_it.sheet_name}!R{min_it.row_num}) vs "
                            f"Rs {max_it.rate:,.2f} ({max_it.sheet_name}!R{max_it.row_num})"
                        ),
                        expected_rule_summary=(
                            "Same work item, SoR sub-item, grade, and unit should carry "
                            "consistent SoR unit rate"
                        ),
                        irc_clause_ref="NHAI Cost Estimate / SoR Rate Consistency",
                        default_observation_text=(
                            f"Identical item '{min_it.description}' (SoR {sor_code}, {canon_u}) "
                            f"is priced at Rs {min_it.rate:,.2f} in '{min_it.sheet_name}' row "
                            f"{min_it.row_num} vs Rs {max_it.rate:,.2f} in '{max_it.sheet_name}' "
                            f"row {max_it.row_num} ({rel_diff * 100:.1f}% variance)."
                        ),
                        default_suggested_action=(
                            "Reconcile Schedule of Rates (SoR) unit rate across estimate sheets."
                        ),
                        provenance_ids=(min_it.provenance_id, max_it.provenance_id),
                    )
                )

    return findings
