#!/usr/bin/env python3
"""Post-freeze held-out generator for Study 4b (seed 2026123111).

Generates 4 realistic firing SQL bucketed-sum shapes (2 gapped with shared adj,
2 non-zero constant ELSE d including mixed d_i and INT32 edge bounds) plus
3 non-firing controls (ELSE col, ELSE nullable expr, overlapping gapped ranges).
"""
from __future__ import annotations

import json
import random
from pathlib import Path

SEED = 2026123111
PLAN_FREEZE_SHA = "df591f9ff307a09bcd5962f250b841370a9763d0"
HERE = Path(__file__).resolve().parent


def add_balanced(terms: list) -> list:
    assert len(terms) >= 1
    if len(terms) == 1:
        return terms[0]
    mid = len(terms) // 2
    return ["add", add_balanced(terms[:mid]), add_balanced(terms[mid:])]


def make_range_term(col: int, lo: int | None, hi: int | None, hit: list, else_expr: list | None = None) -> list:
    el = else_expr if else_expr is not None else ["const", 0]
    if lo is not None and hi is not None:
        return ["if", ["gt", col, lo - 1], ["if", ["lt", col, hi + 1], hit, el], el]
    if lo is not None:
        return ["if", ["gt", col, lo - 1], hit, el]
    if hi is not None:
        return ["if", ["lt", col, hi + 1], hit, el]
    raise ValueError("unbounded range")


def generate_suite() -> dict:
    rng = random.Random(SEED)
    cases: dict[str, dict] = {}

    # 1. Gapped shipping weight/zone table (16 disjoint ranges on c0, 6 explicit gaps, shared compound adj, ELSE 0)
    adj_ship = ["if", ["gt", 2, 0], ["add", ["col", 3], ["const", 12]], ["col", 3]]
    terms1 = []
    cur = 1
    for i in range(16):
        width = rng.randint(4, 9)
        lo, hi = cur, cur + width
        base = 800 - i * 35 + rng.randint(-5, 5)
        terms1.append(make_range_term(0, lo, hi, ["add", ["const", base], adj_ship], ["const", 0]))
        gap = rng.randint(2, 5) if i in (1, 4, 6, 9, 11, 13) else 0
        cur = hi + 1 + gap
    cases["unseen_rle_gapped_shipping_16"] = {
        "name": "unseen_rle_gapped_shipping_16",
        "kind": "firing_gapped",
        "description": "16 disjoint shipping weight tiers on c0 with 6 explicit gaps, shared compound adj, ELSE 0",
        "expect_fire": True,
        "expr": add_balanced(terms1),
    }

    # 2. Gapped credit-score bands with non-zero constant ELSE d=3 per term (12 ranges, 4 gaps, shared compound adj)
    adj_cred = ["if", ["gt", 1, 50], ["add", ["col", 2], ["const", 7]], ["col", 2]]
    terms2 = []
    cur = 300
    for i in range(12):
        width = rng.randint(25, 45)
        lo, hi = cur, cur + width
        base = 100 + i * 25 + rng.randint(-4, 4)
        terms2.append(make_range_term(0, lo, hi, ["add", ["const", base], adj_cred], ["const", 3]))
        gap = rng.randint(5, 15) if i in (2, 5, 7, 9) else 0
        cur = hi + 1 + gap
    cases["unseen_rle_gapped_credit_12_nz"] = {
        "name": "unseen_rle_gapped_credit_12_nz",
        "kind": "firing_gapped_nonzero_else",
        "description": "12 disjoint credit bands on c0 with 4 explicit gaps, shared compound adj, non-zero ELSE const(3) (D=36)",
        "expect_fire": True,
        "expr": add_balanced(terms2),
    }

    # 3. Non-zero mixed constant ELSE d_i (14 contiguous ranges on c0, positive & negative d_i + INT32_MAX-adjacent wrap)
    adj_mix = ["add", ["col", 1], ["const", 5]]
    d_vals = [10, -4, 7, 0, -12, 25, 3, -8, 15, 6, -2, 9, -5, 11]
    terms3 = []
    cur = -50
    for i in range(14):
        width = rng.randint(8, 14)
        lo, hi = cur, cur + width
        base = 50 + i * 17
        terms3.append(make_range_term(0, lo, hi, ["add", ["const", base], adj_mix], ["const", d_vals[i]]))
        cur = hi + 1
    cases["unseen_rle_nonzero_else_mixed_14"] = {
        "name": "unseen_rle_nonzero_else_mixed_14",
        "kind": "firing_nonzero_else",
        "description": "14 contiguous ranges on c0 with mixed positive/negative constant ELSE d_i (D=55) and shared adj",
        "expect_fire": True,
        "expr": add_balanced(terms3),
    }

    # 4. 2-column non-zero constant ELSE with INT32_MIN edge (8 ranges on c0 with ELSE 5 + 8 ranges on c1 with ELSE -2)
    terms4a = []
    terms4a.append(make_range_term(0, None, -100, ["add", ["const", 40], ["col", 2]], ["const", 5]))
    cur = -99
    for i in range(6):
        lo, hi = cur, cur + 30
        terms4a.append(make_range_term(0, lo, hi, ["add", ["const", 60 + i * 15], ["col", 2]], ["const", 5]))
        cur = hi + 1
    terms4a.append(make_range_term(0, cur, None, ["add", ["const", 180], ["col", 2]], ["const", 5]))

    terms4b = []
    cur = 0
    for i in range(8):
        lo, hi = cur, cur + 19
        terms4b.append(make_range_term(1, lo, hi, ["add", ["const", 20 + i * 10], ["col", 3]], ["const", -2]))
        cur = hi + 1
    cases["unseen_rle_nonzero_else_2col_16"] = {
        "name": "unseen_rle_nonzero_else_2col_16",
        "kind": "firing_nonzero_else_2col",
        "description": "2-column bucket sum: 8 full-line ranges on c0 (ELSE 5, D=40) + 8 ranges on c1 (ELSE -2, D=-16)",
        "expect_fire": True,
        "expr": ["add", add_balanced(terms4a), add_balanced(terms4b)],
    }

    # 5. Non-firing control 1: ELSE col(3) (nullable!)
    terms_c1 = [make_range_term(0, i * 10, i * 10 + 9, ["const", 10 + i], ["col", 3]) for i in range(10)]
    cases["unseen_rle_ctrl_else_col_10"] = {
        "name": "unseen_rle_ctrl_else_col_10",
        "kind": "ctrl_no_fire",
        "description": "10 disjoint ranges with nullable ELSE col(3) — must NOT fire",
        "expect_fire": False,
        "expr": add_balanced(terms_c1),
    }

    # 6. Non-firing control 2: ELSE (c3 + 1) (nullable compound expr!)
    terms_c2 = [make_range_term(0, i * 10, i * 10 + 9, ["const", 10 + i], ["add", ["col", 3], ["const", 1]]) for i in range(10)]
    cases["unseen_rle_ctrl_else_nullable_expr_10"] = {
        "name": "unseen_rle_ctrl_else_nullable_expr_10",
        "kind": "ctrl_no_fire",
        "description": "10 disjoint ranges with nullable ELSE (c3 + 1) — must NOT fire",
        "expect_fire": False,
        "expr": add_balanced(terms_c2),
    }

    # 7. Non-firing control 3: overlapping gapped ranges (bucket 4 overlaps bucket 5)
    terms_c3 = []
    cur = 1
    for i in range(10):
        lo = cur - (3 if i == 5 else 0)
        hi = cur + 8
        terms_c3.append(make_range_term(0, lo, hi, ["add", ["const", 20 + i * 5], ["col", 1]], ["const", 2]))
        cur = hi + (3 if i in (1, 3, 7) else 1)
    cases["unseen_rle_ctrl_overlap_gapped_10"] = {
        "name": "unseen_rle_ctrl_overlap_gapped_10",
        "kind": "ctrl_no_fire",
        "description": "10 gapped ranges with overlap at bucket 4/5 — must NOT fire",
        "expect_fire": False,
        "expr": add_balanced(terms_c3),
    }

    return {"seed": SEED, "plan_freeze_sha": PLAN_FREEZE_SHA, "cases": cases}


if __name__ == "__main__":
    suite = generate_suite()
    out = HERE / "unseen_rl_ext_cases.json"
    out.write_text(json.dumps(suite, indent=2) + "\n")
    print(f"Wrote {len(suite['cases'])} cases to {out}")
