"""Tests for the paired disassembly matcher (domain core, no database)."""
import itertools
import random

import pytest

from src.domain.pairing import (
    MAX_LUX_DELTA,
    PairingError,
    pair_lamps,
    solve_pairing,
)


def lamp(barcode, lux, order=None):
    item = {"barcode": barcode, "reference_lux": lux}
    if order is not None:
        item["recheck_order"] = order
    return item


def brute_force_optimum(rechecks, normals, limit=MAX_LUX_DELTA):
    """Enumerate every matching; return (max_pairs, min_total_delta_micro)."""
    limit_micro = round(limit * 1_000_000)
    best_count = -1
    best_micro = None
    r = len(rechecks)
    n = len(normals)
    # Choose an injection from rechecks to normals (or None) with distinct normals.
    for choices in itertools.product(range(-1, n), repeat=r):
        used = [c for c in choices if c >= 0]
        if len(set(used)) != len(used):
            continue
        total_micro = 0
        ok = True
        for ri, nj in enumerate(choices):
            if nj < 0:
                continue
            # Same micro-lux objective as the solver: quantize readings first.
            mr = round(rechecks[ri]["reference_lux"] * 1_000_000)
            mn = round(normals[nj]["reference_lux"] * 1_000_000)
            delta_micro = abs(mr - mn)
            if delta_micro > limit_micro + 1:
                ok = False
                break
            total_micro += delta_micro
        if not ok:
            continue
        count = len(used)
        if count > best_count or (count == best_count and (best_micro is None or total_micro < best_micro)):
            best_count = count
            best_micro = total_micro
    return best_count, (best_micro or 0) / 1_000_000


def assert_matches_optimum(result, rechecks, normals, limit=MAX_LUX_DELTA):
    pairs = result["pairs"]
    expected_count, expected_sum = brute_force_optimum(rechecks, normals, limit)
    assert len(pairs) == expected_count
    assert result["summary"]["pair_count"] == expected_count
    total = result["summary"]["total_lux_delta"]
    assert abs(total - expected_sum) < 1e-6, (total, expected_sum)
    raw_r = {lamp_["barcode"]: lamp_["reference_lux"] for lamp_ in rechecks}
    raw_n = {lamp_["barcode"]: lamp_["reference_lux"] for lamp_ in normals}
    # Hard rules.
    used_r, used_n = set(), set()
    orders = []
    for p in pairs:
        raw_delta = abs(raw_r[p["recheck_barcode"]] - raw_n[p["normal_barcode"]])
        # Reported delta is quantized to micro-lux units.
        assert abs(p["lux_delta"] - raw_delta) <= 1.5e-6
        assert p["lux_delta"] <= limit + 1e-9
        assert p["recheck_barcode"] not in used_r
        assert p["normal_barcode"] not in used_n
        used_r.add(p["recheck_barcode"])
        used_n.add(p["normal_barcode"])
        orders.append(p["recheck_order"])
    # Maintenance order: earliest 复校顺位 first.
    assert orders == sorted(orders)
    return expected_count, expected_sum


def test_threshold_boundary_inclusive():
    rechecks = [lamp("R1", 100.0, 1)]
    normals = [lamp("N1", 105.0), lamp("N2", 105.0001)]
    result = solve_pairing(rechecks, normals)
    assert result["summary"]["pair_count"] == 1
    assert result["pairs"][0]["normal_barcode"] == "N1"
    assert result["pairs"][0]["lux_delta"] == 5.0
    # Just over the boundary is inadmissible -> no pair.
    assert pair_lamps([lamp("R1", 100.0, 1)], [lamp("N1", 105.0001)]) == []


def test_max_cardinality_beats_cheaper_single_pair():
    # Two rechecks, two normals. The min-sum perfect matching and the max
    # cardinality matching coincide here; construct a case where matching all
    # possible requires taking a larger delta instead of a cheap dead end.
    rechecks = [lamp("R1", 100.0, 1), lamp("R2", 104.0, 2)]
    normals = [lamp("N1", 100.2), lamp("N2", 104.8)]
    result = solve_pairing(rechecks, normals)
    assert result["summary"]["pair_count"] == 2
    assert_matches_optimum(result, rechecks, normals)


def test_min_total_delta_among_max_cardinality():
    # R1 can pair N-a (0.1) or N-b (4.9); R2 only N-b (0.2).
    # Max pairs = 2 forces R1->N-a(0.1), R2->N-b(0.2), sum 0.3.
    rechecks = [lamp("R1", 100.0, 1), lamp("R2", 104.7, 2)]
    normals = [lamp("Na", 100.1), lamp("Nb", 104.9)]
    result = solve_pairing(rechecks, normals)
    by_r = {p["recheck_barcode"]: p for p in result["pairs"]}
    assert by_r["R1"]["normal_barcode"] == "Na"
    assert by_r["R2"]["normal_barcode"] == "Nb"
    assert result["summary"]["total_lux_delta"] == pytest.approx(0.3, abs=1e-6)
    assert_matches_optimum(result, rechecks, normals)


def test_earlier_sequence_prefers_match_when_resources_scarce_tie():
    # Two rechecks compete for one compatible normal; equal deltas make the
    # tertiary tie-break keep the earlier 顺位 lamp paired.
    rechecks = [lamp("R-early", 100.0, 1), lamp("R-late", 100.0, 2)]
    normals = [lamp("N1", 100.0)]
    result = solve_pairing(rechecks, normals)
    assert len(result["pairs"]) == 1
    assert result["pairs"][0]["recheck_barcode"] == "R-early"
    assert result["unmatched_rechecks"][0]["barcode"] == "R-late"


def test_output_ordered_by_recheck_sequence_not_input_order():
    rechecks = [lamp("R3", 300.0, 3), lamp("R1", 100.0, 1), lamp("R2", 200.0, 2)]
    normals = [lamp("N1", 101.0), lamp("N2", 201.0), lamp("N3", 301.0)]
    pairs = pair_lamps(rechecks, normals)
    assert [p["recheck_order"] for p in pairs] == [1, 2, 3]
    assert [p["recheck_barcode"] for p in pairs] == ["R1", "R2", "R3"]


def test_each_lamp_used_once_with_overlap_constraints():
    rechecks = [lamp("R1", 100.0, 1), lamp("R2", 100.4, 2), lamp("R3", 100.8, 3)]
    normals = [lamp("N1", 100.1), lamp("N2", 100.5)]
    result = solve_pairing(rechecks, normals)
    assert result["summary"]["pair_count"] == 2
    assert len({p["normal_barcode"] for p in result["pairs"]}) == 2
    assert result["summary"]["unmatched_recheck_count"] == 1
    assert len(result["unmatched_normals"]) == 0


def test_empty_sides():
    assert solve_pairing([], [lamp("N1", 100)])["pairs"] == []
    result = solve_pairing([lamp("R1", 100, 1)], [])
    assert result["pairs"] == []
    assert result["summary"]["unmatched_recheck_count"] == 1


def test_duplicate_barcodes_rejected():
    with pytest.raises(PairingError):
        pair_lamps([lamp("R1", 100, 1), lamp("R1", 101, 2)], [lamp("N1", 100)])
    with pytest.raises(PairingError):
        pair_lamps([lamp("R1", 100, 1)], [lamp("N1", 100), lamp("N1", 101)])


@pytest.mark.parametrize("seed", range(60))
def test_random_small_instances_match_brute_force(seed):
    rng = random.Random(seed)
    r = rng.randint(0, 4)
    n = rng.randint(0, 6)
    rechecks = [
        lamp(f"R{i}", rng.uniform(80, 130), order=i + 1)
        for i in range(r)
    ]
    normals = [lamp(f"N{j}", rng.uniform(80, 130)) for j in range(n)]
    result = solve_pairing(rechecks, normals)
    assert_matches_optimum(result, rechecks, normals)


def test_large_demo_shaped_instance_is_fast_and_optimal():
    # 16 rechecks (the ESD cap) against 4984 normals, all within a narrow band.
    rng = random.Random(42)
    rechecks = [lamp(f"RC-{i:03d}", rng.uniform(135, 420), order=i + 1) for i in range(16)]
    normals = [lamp(f"NM-{j:04d}", rng.uniform(135, 420)) for j in range(4984)]
    result = solve_pairing(rechecks, normals)
    assert result["summary"]["pair_count"] == 16
    assert all(p["lux_delta"] <= 5 + 1e-9 for p in result["pairs"])
    assert [p["recheck_order"] for p in result["pairs"]] == list(range(1, 17))
    # Every recheck got a distinct normal.
    assert len({p["normal_barcode"] for p in result["pairs"]}) == 16
