#!/usr/bin/env python3
"""Generate 24 fresh unseen CASE-heavy expressions (seed=20261231) AFTER PLAN.md freeze,
plus a fuller non-factored 30-WHEN CMS-HCC expression (using sentinel accumulation in our IR).

Generated strictly after the PLAN.md freeze commit.
"""
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dag_split as DS

SEED = 20261231


def rand_leaf(rng):
    if rng.random() < 0.7:
        return ["col", rng.randrange(4)]
    return ["const", rng.choice([-1000, -17, -5, -1, 0, 1, 3, 7, 15, 42, 100, 1024, 65535])]


def rand_arith(rng, depth):
    if depth <= 0 or rng.random() < 0.25:
        return rand_leaf(rng)
    op = rng.choice(["add", "sub", "mul"])
    return [op, rand_arith(rng, depth - 1), rand_arith(rng, depth - 1)]


def rand_case_tree(rng, depth, p_if=0.55):
    if depth <= 0:
        return rand_leaf(rng)
    if rng.random() < p_if:
        col = rng.randrange(4)
        op = rng.choice(["lt", "gt"])
        thr = rng.choice([-500, -50, -10, -1, 0, 1, 5, 10, 25, 100, 500])
        return ["if", [op, col, thr], rand_case_tree(rng, depth - 1, p_if), rand_case_tree(rng, depth - 1, p_if)]
    op = rng.choice(["add", "sub", "mul"])
    return [op, rand_case_tree(rng, depth - 1, p_if), rand_case_tree(rng, depth - 1, p_if)]


def rand_case_ladder(rng, n_whens, arm_depth=2):
    cur = rand_arith(rng, arm_depth)
    for _ in range(n_whens):
        col = rng.randrange(4)
        op = rng.choice(["lt", "gt"])
        thr = rng.randint(-200, 200)
        arm = rand_case_tree(rng, arm_depth, p_if=0.4)
        cur = ["if", [op, col, thr], arm, cur]
    return cur


def rand_shared_dag(rng, n_shared=3, shared_depth=3, outer_depth=4):
    """Build an expression that explicitly reuses non-trivial CASE/arith subtrees across branches."""
    import copy
    shared = [rand_case_tree(rng, shared_depth, p_if=0.5) for _ in range(n_shared)]
    def build(d):
        if d <= 0:
            if rng.random() < 0.65:
                return copy.deepcopy(rng.choice(shared))
            return rand_leaf(rng)
        if rng.random() < 0.55:
            col = rng.randrange(4)
            op = rng.choice(["lt", "gt"])
            thr = rng.randint(-100, 100)
            return ["if", [op, col, thr], build(d - 1), build(d - 1)]
        op = rng.choice(["add", "sub", "mul"])
        return [op, build(d - 1), build(d - 1)]
    return build(outer_depth)


def make_cms_hcc_30when_fuller():
    """Fuller non-factored CMS-HCC 30-WHEN expression expressible in our 4-column IR.

    Unlike real_cms_hcc_30when_factored (which factored the outer c1>0 predicate and
    collapsed BETWEENs into a monotonic ladder), here all 30 WHEN arms are evaluated
    with explicit per-band range checks and mixed arithmetic weights (simulating HCC
    risk-score factor lookup + demographic interaction across c0=age, c1=new_enrollee,
    c2=entitlement, c3=sex/dual flag) without exponential tree blowup.
    """
    # Continuing-member 12 bands (c1 <= 0) with explicit lo/hi guards + c3 dual multiplier
    cont_bands = [
        (0, 34, 101), (35, 44, 102), (45, 54, 103), (55, 59, 104),
        (60, 64, 105), (65, 69, 111), (70, 74, 112), (75, 79, 113),
        (80, 84, 114), (85, 89, 115), (90, 94, 116), (95, 200, 117),
    ]
    # New-enrollee 18 bands (c1 > 0), including age 64 split on c2 > 0
    new_bands = [
        (0, 34, 201), (35, 44, 202), (45, 54, 203), (55, 59, 204),
        (60, 63, 205), (65, 65, 206), (66, 66, 207), (67, 67, 208),
        (68, 68, 209), (69, 69, 210), (70, 74, 212), (75, 79, 213),
        (80, 84, 214), (85, 89, 215), (90, 94, 216), (95, 200, 217),
    ]
    def band_sum(bands):
        # Sum of disjoint indicator arms (only one band matches for any c0 in [0, 200])
        terms = []
        for lo, hi, code in bands:
            # Explicit lo <= c0 <= hi check returning code + (c3 > 0 ? 10 : 0) + (c2 > 0 ? c2 : 0)
            hit = ["add", ["const", code], ["if", ["gt", 3, 0], ["add", ["col", 2], ["const", 10]], ["col", 2]]]
            t = ["if", ["gt", 0, lo - 1], ["if", ["lt", 0, hi + 1], hit, ["const", 0]], ["const", 0]]
            terms.append(t)
        # Balanced sum tree of disjoint arms
        while len(terms) > 1:
            nxt = []
            for i in range(0, len(terms), 2):
                if i + 1 < len(terms):
                    nxt.append(["add", terms[i], terms[i + 1]])
                else:
                    nxt.append(terms[i])
            terms = nxt
        return terms[0]

    # Age 64 new-enrollee 2-WHEN split on c2 > 0
    age64 = ["if", ["gt", 0, 63], ["if", ["lt", 0, 65], ["if", ["gt", 2, 0], ["add", ["const", 205], ["col", 3]], ["add", ["const", 206], ["col", 3]]], ["const", 0]], ["const", 0]]
    new_all = ["add", band_sum(new_bands), age64]
    cont_all = band_sum(cont_bands)
    return ["if", ["gt", 1, 0], new_all, cont_all]


def generate_unseen_suite():
    rng = random.Random(SEED)
    suite = []
    # 12 medium (~10x-scale) CASE-heavy expressions (guaranteed to fail monolithic fix_ab or be CASE-heavy)
    for i in range(4):
        suite.append({"name": f"unseen_med_tree_{i:02d}", "group": "unseen_med", "expr": rand_case_tree(rng, depth=6, p_if=0.55)})
    for i in range(4):
        suite.append({"name": f"unseen_med_ladder_{i:02d}", "group": "unseen_med", "expr": rand_case_ladder(rng, n_whens=18, arm_depth=3)})
    for i in range(4):
        suite.append({"name": f"unseen_med_shared_{i:02d}", "group": "unseen_med", "expr": rand_shared_dag(rng, n_shared=3, shared_depth=3, outer_depth=4)})

    # 12 large (~30x-60x-scale) CASE-heavy expressions
    for i in range(4):
        suite.append({"name": f"unseen_lrg_tree_{i:02d}", "group": "unseen_lrg", "expr": rand_case_tree(rng, depth=8, p_if=0.55)})
    for i in range(4):
        suite.append({"name": f"unseen_lrg_ladder_{i:02d}", "group": "unseen_lrg", "expr": rand_case_ladder(rng, n_whens=45, arm_depth=3)})
    for i in range(4):
        suite.append({"name": f"unseen_lrg_shared_{i:02d}", "group": "unseen_lrg", "expr": rand_shared_dag(rng, n_shared=4, shared_depth=4, outer_depth=5)})

    return suite


if __name__ == "__main__":
    suite = generate_unseen_suite()
    cms30 = {"name": "real_cms_hcc_30when_fuller", "group": "real_extra", "expr": make_cms_hcc_30when_fuller()}
    out = {"seed": SEED, "plan_freeze_sha": "827f8f341baf019cdd40620403a5a058a84a9350", "cases": suite, "cms_hcc_30_fuller": cms30}
    (HERE / "unseen_cases.json").write_text(json.dumps(out, indent=2))
    print(f"Generated {len(suite)} unseen cases + cms_hcc_30_fuller -> {HERE / 'unseen_cases.json'}")
    for c in suite + [cms30]:
        mono = DS.try_monolithic(c["expr"])
        r_sh = DS.split_expression_dag(c["expr"], share_subexprs=True)
        r_no = DS.split_expression_dag(c["expr"], share_subexprs=False)
        diff_str = f" (no_share={r_no['n_stages']}st/{r_no['total_steps']}steps)" if r_sh["n_stages"] != r_no["n_stages"] or r_sh["total_steps"] != r_no["total_steps"] else ""
        print(f"  {c['name']:28s} ops={DS.count_ops(c['expr']):4d} mono={'OK('+str(len(mono.steps))+')' if mono else 'FAIL':>9s} -> {r_sh['n_stages']:2d}st {r_sh['n_slots']:2d}sl max={r_sh['max_stage_steps']:3d} tot={r_sh['total_steps']:4d}{diff_str}")
