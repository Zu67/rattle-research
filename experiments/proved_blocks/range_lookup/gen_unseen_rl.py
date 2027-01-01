#!/usr/bin/env python3
"""Generate post-freeze held-out suite for Study 4 (seed = 2026123107, frozen in PLAN.md).

Generates:
  4 realistic bucketed-sum shapes (pass MUST fire):
    1. unseen_rl_risk_score_20     - 20-band risk-score table with demographic interaction
    2. unseen_rl_tax_brackets_10   - 10-band marginal tax bracket lookup sum (with c1 * rate + base)
    3. unseen_rl_age_income_2col   - two-column group: 8 age bands (c0) + 8 income bands (c1) summed
    4. unseen_rl_tiered_pricing_14 - 14 disjoint non-exhaustive quantity bands with gaps
  3 negative non-firing controls (pass MUST NOT fire):
    5. unseen_rl_ctrl_overlap_10       - overlapping range guards (e.g. [0,25] and [20,45])
    6. unseen_rl_ctrl_else_null_10     - disjoint ranges with nullable ELSE col(3)
    7. unseen_rl_ctrl_else_nonzero_10  - disjoint ranges with non-zero ELSE const(5)
"""
from __future__ import annotations

import json
import random
from pathlib import Path

SEED = 2026123107
PLAN_FREEZE_SHA = "eb47dd22cddf50f2c275657fd3f309559b876aae"


def copy_tree(x):
    return [copy_tree(c) for c in x] if isinstance(x, list) else x


def balanced_sum(terms: list):
    cur = list(terms)
    while len(cur) > 1:
        nxt = []
        for i in range(0, len(cur), 2):
            if i + 1 < len(cur):
                nxt.append(["add", cur[i], cur[i + 1]])
            else:
                nxt.append(cur[i])
        cur = nxt
    return cur[0]


def make_band_term(col: int, lo: int, hi: int, hit, else_expr=None):
    if else_expr is None:
        else_expr = ["const", 0]
    return [
        "if", ["gt", col, lo - 1],
        ["if", ["lt", col, hi + 1], hit, copy_tree(else_expr)],
        copy_tree(else_expr),
    ]


def gen_risk_score_20(rng: random.Random):
    """20 contiguous risk-score bands on c0 with shared demographic adjustment on c2, c3."""
    shared_adj = ["if", ["gt", 3, 0], ["add", ["col", 2], ["const", 12]], ["col", 2]]
    terms = []
    lo = 0
    for i in range(20):
        width = rng.choice([3, 4, 5, 6, 8])
        hi = lo + width - 1
        code = 100 + i * 11 + rng.randint(0, 5)
        hit = ["add", ["const", code], copy_tree(shared_adj)]
        terms.append(make_band_term(0, lo, hi, hit))
        lo = hi + 1
    return ["if", ["gt", 1, 0], balanced_sum(terms), copy_tree(shared_adj)]


def gen_tax_brackets_10(rng: random.Random):
    """10 contiguous tax brackets on c0 returning base_tax + c1 (marginal adjustment)."""
    adj = ["if", ["gt", 2, 0], ["add", ["col", 1], ["const", 50]], ["col", 1]]
    terms = []
    lo = 0
    for i in range(10):
        width = 10 + i * 5 + rng.randint(0, 4)
        hi = lo + width - 1
        base = 200 + i * 75 + rng.randint(0, 15)
        hit = ["add", ["const", base], copy_tree(adj)]
        terms.append(make_band_term(0, lo, hi, hit))
        lo = hi + 1
    return balanced_sum(terms)


def gen_age_income_2col(rng: random.Random):
    """Two-column disjoint range sums: 8 age bands on c0 + 8 income bands on c1."""
    adj0 = ["if", ["gt", 3, 0], ["col", 2], ["const", 7]]
    age_terms = []
    lo = 0
    for i in range(8):
        width = rng.choice([5, 8, 10])
        hi = lo + width - 1
        hit = ["add", ["const", 50 + i * 13], copy_tree(adj0)]
        age_terms.append(make_band_term(0, lo, hi, hit))
        lo = hi + 1

    inc_terms = []
    lo = 0
    for i in range(8):
        width = rng.choice([10, 15, 20])
        hi = lo + width - 1
        hit = ["add", ["const", 300 + i * 25], copy_tree(adj0)]
        inc_terms.append(make_band_term(1, lo, hi, hit))
        lo = hi + 1

    return ["add", balanced_sum(age_terms), balanced_sum(inc_terms)]


def gen_tiered_pricing_14(rng: random.Random):
    """14 disjoint non-exhaustive quantity bands on c0 WITH explicit gaps between bands."""
    adj = ["if", ["gt", 2, 0], ["add", ["col", 3], ["const", 5]], ["col", 3]]
    terms = []
    lo = 1
    for i in range(14):
        width = rng.choice([4, 6, 8])
        hi = lo + width - 1
        price = 500 - i * 20 + rng.randint(0, 5)
        hit = ["add", ["const", price], copy_tree(adj)]
        terms.append(make_band_term(0, lo, hi, hit))
        # Insert explicit gaps on roughly half of boundaries!
        gap = rng.choice([0, 0, 2, 3, 5])
        lo = hi + 1 + gap
    return ["if", ["gt", 1, 0], balanced_sum(terms), ["const", 0]]


def gen_ctrl_overlap_10(rng: random.Random):
    """Negative control: 10 range terms with deliberate overlaps (pass MUST NOT fire)."""
    terms = []
    lo = 0
    for i in range(10):
        hi = lo + 15
        hit = ["add", ["const", 100 + i * 10], ["col", 2]]
        terms.append(make_band_term(0, lo, hi, hit))
        # Overlap by 5 on bucket 3 and bucket 7!
        lo = (hi - 4) if i in (2, 6) else (hi + 1)
    return balanced_sum(terms)


def gen_ctrl_else_null_10(rng: random.Random):
    """Negative control: 10 disjoint ranges with nullable ELSE col(3) (pass MUST NOT fire)."""
    terms = []
    lo = 0
    for i in range(10):
        hi = lo + 9
        hit = ["add", ["const", 100 + i * 10], ["col", 2]]
        terms.append(make_band_term(0, lo, hi, hit, else_expr=["col", 3]))
        lo = hi + 1
    return balanced_sum(terms)


def gen_ctrl_else_nonzero_10(rng: random.Random):
    """Negative control: 10 disjoint ranges with ELSE const(5) (pass MUST NOT fire)."""
    terms = []
    lo = 0
    for i in range(10):
        hi = lo + 9
        hit = ["add", ["const", 100 + i * 10], ["col", 2]]
        terms.append(make_band_term(0, lo, hi, hit, else_expr=["const", 5]))
        lo = hi + 1
    return balanced_sum(terms)


def generate(out_path: Path):
    rng = random.Random(SEED)
    cases = {
        "unseen_rl_risk_score_20": {"expr": gen_risk_score_20(rng), "family": "risk_score_table", "expect_fire": True},
        "unseen_rl_tax_brackets_10": {"expr": gen_tax_brackets_10(rng), "family": "tax_brackets", "expect_fire": True},
        "unseen_rl_age_income_2col": {"expr": gen_age_income_2col(rng), "family": "age_income_2col", "expect_fire": True},
        "unseen_rl_tiered_pricing_14": {"expr": gen_tiered_pricing_14(rng), "family": "tiered_pricing_gaps", "expect_fire": True},
        "unseen_rl_ctrl_overlap_10": {"expr": gen_ctrl_overlap_10(rng), "family": "ctrl_overlap", "expect_fire": False},
        "unseen_rl_ctrl_else_null_10": {"expr": gen_ctrl_else_null_10(rng), "family": "ctrl_else_null", "expect_fire": False},
        "unseen_rl_ctrl_else_nonzero_10": {"expr": gen_ctrl_else_nonzero_10(rng), "family": "ctrl_else_nonzero", "expect_fire": False},
    }
    payload = {
        "seed": SEED,
        "plan_freeze_sha": PLAN_FREEZE_SHA,
        "cases": cases,
    }
    out_path.write_text(json.dumps(payload, indent=2))
    return payload


if __name__ == "__main__":
    p = Path(__file__).resolve().parent / "unseen_rl_cases.json"
    d = generate(p)
    print(f"Wrote {len(d['cases'])} post-freeze held-out cases (seed={SEED}) to {p}")
