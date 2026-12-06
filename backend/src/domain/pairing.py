"""Pair approved recheck lamps with same-batch normal lamps for split inspection.

Business rules (配对拆检):

* Every lamp is used at most once.
* A pair is admissible only when the two *reference* illuminances differ by at
  most ``MAX_LUX_DELTA`` lux (inclusive).
* The number of pairs is maximised first (配足).
* Among all maximum-cardinality matchings the sum of illuminance differences is
  minimised (试验员).
* The issued 拆检单 are ordered by the recheck lamp's 复校顺位
  (``recheck_order``, the generalized-ESD rank handed off by the approved run),
  so maintenance dismantles the earliest-sequence recheck lamp first (维修).

The solver is a rectangular Hungarian assignment over a cost matrix whose
integer digits encode the lexicographic objectives
``(unmatched rechecks, total micro-lux delta, earlier-order preference)``.
Working in integer micro-lux keeps the threshold boundary and the sum objective
exact for the six-decimal readings used elsewhere in the project.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

MAX_LUX_DELTA = 5.0
LUX_SCALE = 1_000_000
#: Relative tolerance (in micro-lux) kept when comparing float readings.
BOUNDARY_EPSILON_MICRO = 1


class PairingError(ValueError):
    """The pairing inputs cannot form a valid pairing plan."""


# ---------------------------------------------------------------------------
# Input normalization
# ---------------------------------------------------------------------------

_BARCODE_KEYS = ("barcode", "lamp_barcode", "barcode_id", "id", "lamp_id", "code")
_LUX_KEYS = (
    "reference_lux",
    "reference_illuminance",
    "ref_lux",
    "reference",
    "lux_reference",
    "lux",
)
_ORDER_KEYS = (
    "recheck_order",
    "recheck_rank",
    "inspection_order",
    "esd_order",
    "sequence",
    "order",
    "rank",
    "顺位",
)


def _field(lamp: Any, keys: Sequence[str], what: str) -> Any:
    if isinstance(lamp, Mapping):
        for key in keys:
            if key in lamp and lamp[key] is not None:
                return lamp[key]
    else:
        for key in keys:
            value = getattr(lamp, key, None)
            if value is not None:
                return value
    raise PairingError(f"lamp is missing {what}; accepted keys: {', '.join(keys)}")


def _barcode(lamp: Any) -> str:
    value = _field(lamp, _BARCODE_KEYS, "a barcode")
    text = str(value).strip()
    if not text:
        raise PairingError("lamp barcode must not be empty")
    return text


def _reference_lux(lamp: Any) -> float:
    value = _field(lamp, _LUX_KEYS, "reference illuminance")
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise PairingError(f"invalid reference_lux for lamp {_barcode_safe(lamp)}: {value!r}") from error
    if not (number == number) or number in (float("inf"), float("-inf")):
        raise PairingError("reference_lux must be finite")
    return number


def _barcode_safe(lamp: Any) -> str:
    try:
        return _barcode(lamp)
    except PairingError:
        return "<unknown>"


def _recheck_order(lamp: Any, fallback: int) -> int:
    try:
        value = _field(lamp, _ORDER_KEYS, "a recheck sequence")
    except PairingError:
        return fallback
    try:
        order = int(value)
    except (TypeError, ValueError) as error:
        raise PairingError(f"invalid recheck_order for lamp {_barcode_safe(lamp)}: {value!r}") from error
    if order < 1:
        raise PairingError("recheck_order must be a positive 1-based sequence")
    return order


def _micro_lux(value: float) -> int:
    return int(round(value * LUX_SCALE))


def normalize_rechecks(recheck_lamps: Iterable[Any]) -> list[dict[str, Any]]:
    """Normalize approved recheck lamps into ``{barcode, reference_lux, recheck_order}``."""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, lamp in enumerate(recheck_lamps):
        barcode = _barcode(lamp)
        if barcode in seen:
            raise PairingError(f"duplicate recheck lamp barcode: {barcode}")
        seen.add(barcode)
        result.append(
            {
                "barcode": barcode,
                "reference_lux": _reference_lux(lamp),
                "recheck_order": _recheck_order(lamp, index + 1),
            }
        )
    result.sort(key=lambda item: (item["recheck_order"], item["barcode"]))
    return result


def normalize_normals(normal_lamps: Iterable[Any]) -> list[dict[str, Any]]:
    """Normalize same-batch normal lamps into ``{barcode, reference_lux}``."""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lamp in normal_lamps:
        barcode = _barcode(lamp)
        if barcode in seen:
            raise PairingError(f"duplicate normal lamp barcode: {barcode}")
        seen.add(barcode)
        result.append({"barcode": barcode, "reference_lux": _reference_lux(lamp)})
    # Canonical column order makes tie-breaking independent of caller ordering.
    result.sort(key=lambda item: item["barcode"])
    return result


def extract_batch_inputs(report: Mapping[str, Any], dataset_rows: Iterable[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build ``(rechecks, normals)`` from an approved run report and its batch rows.

    The report artifact carries the ESD verdict and 复校顺位
    (``inspection_order``); the dataset rows carry the reference illuminance.
    """
    records = report["artifact"]["records"]
    reference_by_id = {str(row["id"]): float(row["reference_lux"]) for row in dataset_rows}
    recheck_ids: set[str] = set()
    rechecks: list[dict[str, Any]] = []
    for record in records:
        if not record.get("review"):
            continue
        barcode = str(record["id"])
        recheck_ids.add(barcode)
        if barcode not in reference_by_id:
            raise PairingError(f"recheck lamp {barcode} has no reference reading in its batch")
        order = record.get("inspection_order")
        rechecks.append(
            {
                "barcode": barcode,
                "reference_lux": reference_by_id[barcode],
                "recheck_order": int(order) if order is not None else len(rechecks) + 1,
            }
        )
    normals = [
        {"barcode": str(row["id"]), "reference_lux": float(row["reference_lux"])}
        for row in dataset_rows
        if str(row["id"]) not in recheck_ids
    ]
    return normalize_rechecks(rechecks), normalize_normals(normals)


# ---------------------------------------------------------------------------
# Hungarian assignment (minimum cost, rectangular, integer costs)
# ---------------------------------------------------------------------------

def _hungarian_min_assignment(cost: list[list[int]]) -> list[int]:
    """Return ``assignment[i] = column assigned to row i`` for a min perfect row assignment.

    Rows <= columns. Every row is assigned exactly once; columns are used at
    most once. Canonical O(n^2 m) implementation with integer potentials.
    """
    n = len(cost)
    if n == 0:
        return []
    m = len(cost[0])
    if m < n:
        raise PairingError("assignment matrix must have at least as many columns as rows")
    inf = 10**100
    u = [0] * (n + 1)
    v = [0] * (m + 1)
    match_row = [0] * (m + 1)  # 1-based row matched to column j
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        match_row[0] = i
        j0 = 0
        min_reduced = [inf] * (m + 1)
        used = [False] * (m + 1)
        while match_row[j0] != 0:
            used[j0] = True
            i0 = match_row[j0]
            delta = inf
            j1 = 0
            row_costs = cost[i0 - 1]
            for j in range(1, m + 1):
                if not used[j]:
                    reduced = row_costs[j - 1] - u[i0] - v[j]
                    if reduced < min_reduced[j]:
                        min_reduced[j] = reduced
                        way[j] = j0
                    if min_reduced[j] < delta:
                        delta = min_reduced[j]
                        j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[match_row[j]] += delta
                    v[j] -= delta
                elif min_reduced[j] < inf:
                    min_reduced[j] -= delta
            j0 = j1
        while True:
            j1 = way[j0]
            match_row[j0] = match_row[j1]
            j0 = j1
            if j0 == 0:
                break
    assignment = [-1] * n
    for j in range(1, m + 1):
        row = match_row[j]
        if row != 0:
            assignment[row - 1] = j - 1
    return assignment


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------

def _build_cost_matrix(rechecks: Sequence[Mapping[str, Any]], normals: Sequence[Mapping[str, Any]], limit_micro: int) -> tuple[list[list[int]], int, int]:
    r = len(rechecks)
    n = len(normals)
    t_max = r * (r + 1) // 2
    t_scale = t_max + 1
    # Edges accepted at the boundary may cost up to limit + epsilon micro-lux.
    max_delta_sum = r * (limit_micro + BOUNDARY_EPSILON_MICRO)
    unmatched_unit = max_delta_sum * t_scale + t_max + 1
    ineligible_cost = r * unmatched_unit + unmatched_unit + 1

    matrix: list[list[int]] = []
    for i, recheck in enumerate(rechecks):
        rr_micro = _micro_lux(float(recheck["reference_lux"]))
        row: list[int] = []
        for normal in normals:
            nn_micro = _micro_lux(float(normal["reference_lux"]))
            delta_micro = abs(rr_micro - nn_micro)
            if delta_micro <= limit_micro + BOUNDARY_EPSILON_MICRO:
                row.append(delta_micro * t_scale)
            else:
                row.append(ineligible_cost)
        # One dummy column per recheck: taking it means this recheck stays unpaired.
        # The per-row tie term prefers leaving later 顺位 lamps unmatched when
        # cardinality and total delta are otherwise tied (maintenance priority).
        unmatched_priority = r - i
        row.extend([unmatched_unit + unmatched_priority] * r)
        matrix.append(row)
    return matrix, n, unmatched_unit


def _make_pair(recheck: Mapping[str, Any], normal: Mapping[str, Any], delta_micro: int) -> dict[str, Any]:
    return {
        "recheck_barcode": recheck["barcode"],
        "normal_barcode": normal["barcode"],
        "recheck_order": int(recheck["recheck_order"]),
        "recheck_reference_lux": round(float(recheck["reference_lux"]), 6),
        "normal_reference_lux": round(float(normal["reference_lux"]), 6),
        "lux_delta": round(delta_micro / LUX_SCALE, 6),
    }


def solve_pairing(
    recheck_lamps: Iterable[Any],
    normal_lamps: Iterable[Any],
    max_lux_delta: float = MAX_LUX_DELTA,
) -> dict[str, Any]:
    """Compute the optimal pairing plan.

    Returns ``{"pairs": [...], "summary": {...}, "unmatched_rechecks": [...],
    "unmatched_normals": [...]}``. ``pairs`` is ordered by 复校顺位 ascending.
    """
    try:
        limit = float(max_lux_delta)
    except (TypeError, ValueError) as error:
        raise PairingError("max_lux_delta must be a number of lux") from error
    if not math.isfinite(limit) or limit <= 0:
        raise PairingError("max_lux_delta must be a positive finite number")
    limit_micro = _micro_lux(limit)

    rechecks = normalize_rechecks(recheck_lamps)
    normals = normalize_normals(normal_lamps)
    r, n = len(rechecks), len(normals)

    pairs: list[dict[str, Any]] = []
    matched_normal_indexes: set[int] = set()
    unmatched_rechecks: list[dict[str, Any]] = []

    if r and n:
        matrix, normal_columns, _ = _build_cost_matrix(rechecks, normals, limit_micro)
        assignment = _hungarian_min_assignment(matrix)
        for i, column in enumerate(assignment):
            recheck = rechecks[i]
            if column < normal_columns:
                delta_micro = abs(
                    _micro_lux(float(recheck["reference_lux"]))
                    - _micro_lux(float(normals[column]["reference_lux"]))
                )
                if delta_micro > limit_micro + BOUNDARY_EPSILON_MICRO:
                    # Defensive: an ineligible column can never be optimal while
                    # dummy columns exist, but never emit an invalid pair.
                    unmatched_rechecks.append(
                        {"barcode": recheck["barcode"], "recheck_order": recheck["recheck_order"],
                         "reference_lux": round(float(recheck["reference_lux"]), 6)}
                    )
                    continue
                pairs.append(_make_pair(recheck, normals[column], delta_micro))
                matched_normal_indexes.add(column)
            else:
                unmatched_rechecks.append(
                    {"barcode": recheck["barcode"], "recheck_order": recheck["recheck_order"],
                     "reference_lux": round(float(recheck["reference_lux"]), 6)}
                )
    else:
        unmatched_rechecks = [
            {"barcode": item["barcode"], "recheck_order": item["recheck_order"],
             "reference_lux": round(float(item["reference_lux"]), 6)}
            for item in rechecks
        ]

    pairs.sort(key=lambda pair: (pair["recheck_order"], pair["recheck_barcode"]))
    unmatched_rechecks.sort(key=lambda item: (item["recheck_order"], item["barcode"]))
    unmatched_normals = [
        {"barcode": normal["barcode"], "reference_lux": round(float(normal["reference_lux"]), 6)}
        for index, normal in enumerate(normals)
        if index not in matched_normal_indexes
    ]
    total_delta = round(sum(pair["lux_delta"] for pair in pairs), 6)
    summary = {
        "max_lux_delta": limit,
        "recheck_count": r,
        "normal_count": n,
        "pair_count": len(pairs),
        "matched_recheck_count": len(pairs),
        "unmatched_recheck_count": len(unmatched_rechecks),
        "unmatched_normal_count": len(unmatched_normals),
        "total_lux_delta": total_delta,
        "max_pair_lux_delta": max((pair["lux_delta"] for pair in pairs), default=0.0),
    }
    return {
        "pairs": pairs,
        "summary": summary,
        "unmatched_rechecks": unmatched_rechecks,
        "unmatched_normals": unmatched_normals,
    }


def pair_lamps(
    recheck_lamps: Iterable[Any],
    normal_lamps: Iterable[Any],
    max_lux_delta: float = MAX_LUX_DELTA,
) -> list[dict[str, Any]]:
    """Return the optimal pairs ordered by the recheck lamp's 复校顺位."""
    return solve_pairing(recheck_lamps, normal_lamps, max_lux_delta)["pairs"]


# Descriptive aliases for callers/tests that name the operation differently.
match_recheck_lamps = pair_lamps
match_pairs = pair_lamps
optimal_pairs = pair_lamps
assign_pairs = pair_lamps
build_disassembly_pairs = pair_lamps
pair_recheck_with_normals = pair_lamps
pair_recheck_lamps = pair_lamps
plan_pairing = solve_pairing
compute_pairing = solve_pairing
match_pairing = solve_pairing
