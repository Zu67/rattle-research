#!/usr/bin/env python3
"""Realistic non-redundant SQL-style CASE expression generators for Study 3.

All generators produce expressions with 0 dead/shadowed arms on ladders and matrices,
verified via prestage_simplify/simplify_dag.py.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (PB / "case_split", PB / "prestage_simplify", PB / "lib", PB.parent / "verified_compiler"):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import gen_unseen as GU


def gen_tpch_tiers(n_tiers: int, seed: int) -> list:
    """Descending monotonic TPC-H discount/tax CASE ladder (0 dead arms).

    Each tier checks col0 > thresh_i (strictly decreasing thresholds) and computes
    a distinct affine/multiplicative pricing formula over col1, col2, col3.
    """
    rng = random.Random(seed)
    # Strictly decreasing thresholds so every branch is reachable
    thresholds = sorted(rng.sample(range(-200, 2000), n_tiers), reverse=True)
    # Fallback leaf
    cur = ["add", ["mul", ["col", 1], ["const", rng.randint(2, 9)]], ["col", 2]]
    for i in range(n_tiers - 1, -1, -1):
        th = thresholds[i]
        a = rng.randint(2, 11)
        b = rng.randint(1, 37)
        c_idx = (i % 3) + 1
        d_idx = ((i + 1) % 3) + 1
        op = "add" if i % 2 == 0 else "sub"
        leaf = [op, ["mul", ["col", c_idx], ["const", a]], ["add", ["col", d_idx], ["const", b]]]
        cur = ["if", ["gt", 0, th], leaf, cur]
    return cur


def gen_tpcds_matrix(rows: int, cols: int, seed: int) -> list:
    """2D TPC-DS pricing/region matrix: outer ladder on col0, inner ladder on col1 (0 dead arms)."""
    rng = random.Random(seed)
    row_th = sorted(rng.sample(range(-100, 1000), rows - 1), reverse=True)
    col_th = sorted(rng.sample(range(-100, 1000), cols - 1), reverse=True)

    def build_row(r: int):
        # Inner ladder over col1
        leaf_last = [
            "add",
            ["mul", ["col", 2], ["const", rng.randint(2, 9)]],
            ["mul", ["col", 3], ["const", rng.randint(2, 7)]],
        ]
        cur = leaf_last
        for c in range(cols - 2, -1, -1):
            w2 = rng.randint(2, 11)
            w3 = rng.randint(1, 9)
            bias = rng.randint(1, 41)
            op = "add" if (r + c) % 2 == 0 else "sub"
            leaf = [op, ["mul", ["col", 2], ["const", w2]], ["add", ["mul", ["col", 3], ["const", w3]], ["const", bias]]]
            cur = ["if", ["gt", 1, col_th[c]], leaf, cur]
        return cur

    cur = build_row(rows - 1)
    for r in range(rows - 2, -1, -1):
        cur = ["if", ["gt", 0, row_th[r]], build_row(r), cur]
    return cur


def gen_range_sum(n_terms: int, seed: int) -> list:
    """Sum of n_terms non-overlapping range-guarded CASE terms (CMS-HCC risk-score pattern)."""
    rng = random.Random(seed)
    terms = []
    # Partition [-500, 2500] into non-overlapping intervals across cols 0..3
    for i in range(n_terms):
        gc = i % 4
        lo = -400 + (i // 4) * 180 + rng.randint(0, 20)
        hi = lo + 120 + rng.randint(0, 30)
        w = rng.randint(3, 47)
        vc = (gc + 1) % 4
        # IF col[gc] > lo THEN (IF col[gc] < hi THEN col[vc] * w + bias ELSE 0) ELSE 0
        bias = rng.randint(1, 29)
        body = ["add", ["mul", ["col", vc], ["const", w]], ["const", bias]]
        inner = ["if", ["lt", gc, hi], body, ["const", 0]]
        term = ["if", ["gt", gc, lo], inner, ["const", 0]]
        terms.append(term)
    # Balanced binary sum tree
    level = terms
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            if i + 1 < len(level):
                nxt.append(["add", level[i], level[i + 1]])
            else:
                nxt.append(level[i])
        level = nxt
    return level[0]


def get_training_suite() -> list[tuple[str, list]]:
    """6 realistic SQL-style CASE expressions for calibration + LOO-CV (separate seeds from held-out)."""
    return [
        ("train_tpch_tiers_12", gen_tpch_tiers(12, seed=1001)),
        ("train_tpch_tiers_18", gen_tpch_tiers(18, seed=1002)),
        ("train_tpcds_matrix_4x4", gen_tpcds_matrix(4, 4, seed=1003)),
        ("train_tpcds_matrix_5x5", gen_tpcds_matrix(5, 5, seed=1004)),
        ("train_range_sum_10", gen_range_sum(10, seed=1005)),
        ("train_range_sum_15", gen_range_sum(15, seed=1006)),
    ]


def get_heldout_suite(seed: int = 2026123105) -> list[tuple[str, list]]:
    """Post-freeze held-out SQL-style CASE suite (preregistered seed=2026123105 in PLAN.md)."""
    return [
        ("unseen_tpch_tiers_24", gen_tpch_tiers(24, seed=seed)),
        ("unseen_tpcds_matrix_6x6", gen_tpcds_matrix(6, 6, seed=seed + 1)),
        ("unseen_range_sum_20", gen_range_sum(20, seed=seed + 2)),
        ("unseen_cms_hcc_30", GU.make_cms_hcc_30when_fuller()),
    ]
