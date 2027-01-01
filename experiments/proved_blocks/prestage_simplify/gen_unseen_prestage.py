#!/usr/bin/env python3
"""Generate post-freeze unseen benchmark suite for Study 1 (seed 2026123101)."""
from __future__ import annotations

import json
import random
from pathlib import Path

SEED = 2026123101
PLAN_FREEZE_SHA = "6b9b6872ada074cc4079dea50cfcd0f37bcc39a7"


def rand_leaf(rng: random.Random):
    if rng.random() < 0.65:
        return ["col", rng.randrange(4)]
    return ["const", rng.choice([-100, -7, -1, 0, 1, 2, 5, 13, 42, 255])]


def rand_arith(rng: random.Random, depth: int):
    if depth <= 0 or rng.random() < 0.35:
        return rand_leaf(rng)
    op = rng.choice(["add", "sub", "mul"])
    return [op, rand_arith(rng, depth - 1), rand_arith(rng, depth - 1)]


def gen_deep_ladder(rng: random.Random, n_arms: int, lo: int, hi: int):
    cur = rand_arith(rng, 2)
    for _ in range(n_arms):
        col = rng.randrange(4)
        op = rng.choice(["gt", "lt"])
        imm = rng.randint(lo, hi)
        then_br = rand_arith(rng, 2)
        if rng.random() < 0.35:
            # Nested condition on same or different column
            c2 = rng.randrange(4)
            o2 = rng.choice(["gt", "lt"])
            i2 = rng.randint(lo, hi)
            then_br = ["if", [o2, c2, i2], rand_arith(rng, 2), then_br]
        cur = ["if", [op, col, imm], then_br, cur]
    return cur


def gen_shared_diamond(rng: random.Random, n_layers: int):
    # Expression with heavy structural duplication (not shared by Python id) across branches
    def copy_tree(x):
        return [copy_tree(c) for c in x] if isinstance(x, list) else x

    base_a = ["add", ["mul", ["col", 0], ["const", 3]], ["sub", ["col", 1], ["const", 7]]]
    base_b = ["if", ["gt", 2, 10], ["add", ["col", 3], ["const", 5]], ["sub", ["col", 2], ["const", 2]]]
    cur = copy_tree(base_a)
    for k in range(n_layers):
        col = k % 4
        imm = rng.randint(-50, 50)
        op = "gt" if k % 2 == 0 else "lt"
        t_br = ["add", copy_tree(base_a), copy_tree(base_b)] if k % 3 == 0 else copy_tree(base_b)
        cur = ["if", [op, col, imm], t_br, cur]
    return cur


def gen_const_ident_chain(rng: random.Random, n_arms: int):
    cur = ["add", ["mul", ["col", 0], ["const", 1]], ["sub", ["const", 100], ["const", 100]]]
    for _ in range(n_arms):
        col = rng.randrange(4)
        op = rng.choice(["gt", "lt"])
        imm = rng.randint(-200, 200)
        # Mix of constant-foldable and identity-foldable subtrees
        cfold = ["add", ["mul", ["const", rng.randint(-20, 20)], ["const", rng.randint(-20, 20)]], ["const", rng.randint(-50, 50)]]
        ident = ["add", ["mul", rand_leaf(rng), ["const", 1]], ["const", 0]]
        t_br = ["add", ident, cfold]
        cur = ["if", [op, col, imm], t_br, cur]
    return cur


def gen_multi_bucket_sum(rng: random.Random, n_buckets: int):
    # CMS-HCC-like sum of bucketed IFs with repeated inner subexpression
    def copy_tree(x):
        return [copy_tree(c) for c in x] if isinstance(x, list) else x

    shared_adj = ["if", ["gt", 3, 0], ["add", ["col", 2], ["const", 15]], ["col", 2]]
    terms = []
    for b in range(n_buckets):
        lo = b * 10
        hi = lo + 10
        weight = 100 + b * 7
        t = ["if", ["gt", 0, lo - 1], ["if", ["lt", 0, hi], ["add", ["const", weight], copy_tree(shared_adj)], ["const", 0]], ["const", 0]]
        terms.append(t)
    # Balanced binary sum
    while len(terms) > 1:
        nxt = []
        for i in range(0, len(terms), 2):
            if i + 1 < len(terms):
                nxt.append(["add", terms[i], terms[i + 1]])
            else:
                nxt.append(terms[i])
        terms = nxt
    return ["if", ["gt", 1, 0], terms[0], copy_tree(shared_adj)]


def generate(out_path: Path):
    rng = random.Random(SEED)
    cases = {
        "unseen_ps_ladder_60": {"expr": gen_deep_ladder(rng, 60, -500, 500), "family": "deep_ladder"},
        "unseen_ps_ladder_90": {"expr": gen_deep_ladder(rng, 90, -1000, 1000), "family": "deep_ladder"},
        "unseen_ps_diamond_24": {"expr": gen_shared_diamond(rng, 24), "family": "shared_diamond"},
        "unseen_ps_const_ident_40": {"expr": gen_const_ident_chain(rng, 40), "family": "const_ident"},
        "unseen_ps_buckets_16": {"expr": gen_multi_bucket_sum(rng, 16), "family": "multi_bucket_sum"},
        "unseen_ps_same_arm_30": {
            "expr": (lambda: (
                # Construct ladder with several identical-arm merges + range prunes
                (lambda base: (
                    (lambda cur: [cur := ["if", [rng.choice(["gt", "lt"]), rng.randrange(4), rng.randint(-100, 100)],
                                          (base if i % 4 == 0 else rand_arith(rng, 1)),
                                          (base if i % 4 == 0 else cur)] for i in range(30)][-1]
                    )(base)
                ))(["add", ["col", 0], ["col", 1]])
            ))(),
            "family": "same_arm_ladder",
        },
    }
    payload = {
        "seed": SEED,
        "plan_freeze_sha": PLAN_FREEZE_SHA,
        "cases": cases,
    }
    out_path.write_text(json.dumps(payload, indent=2))
    return payload


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "unseen_prestage_cases.json"
    p = generate(out)
    print(f"Generated {len(p['cases'])} unseen cases (seed={SEED}) -> {out}")
