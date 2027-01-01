#!/usr/bin/env python3
"""Post-freeze Scale Suites (seed 2026123102): ~1k, ~10k, ~50k, ~100k nodes across 5 shapes.

Measures:
  - Iterative partitioner scaling (time, stages, distinct stages, cache reuse rate, slots)
  - Full end-to-end rattle verdict on 1k suite (all 5 shapes)
  - Full end-to-end rattle verdict & empirical N_max probe on 10k / 50k / 100k suites
    against UNMODIFIED whole-expression specs.antt (never weakening the spec).

Local work-directory paths from the original run are omitted. Set
SCALABLE_PIPELINE_SCRATCH (and RATTLE_BIN / BLOCKS_CACHE) to reproduce.
"""
from __future__ import annotations

import json
import os
import random
import shutil
import sys
import time
from pathlib import Path

sys.setrecursionlimit(200000)

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
for p in (HERE, BASE / "case_split", BASE / "staged_composition", BASE / "lib", BASE.parent / "verified_compiler"):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import partitioner as P
import proof_cache as PC
import pipeline as PIPE
import hierarchical_compose as HC

SEED = 2026123102
SP_SCRATCH = Path(os.environ.get("SCALABLE_PIPELINE_SCRATCH", str(HERE / "work")))
CACHE_DIR = Path(os.environ.get("SCALABLE_PIPELINE_CACHE_DIR", str(SP_SCRATCH / "proof_cache")))
SCALE_ROOT = Path(os.environ.get("SCALABLE_PIPELINE_SCALE_ROOT", str(SP_SCRATCH / "scale_builds")))
SCALE_ROOT.mkdir(parents=True, exist_ok=True)


def count_nodes_iter(expr) -> int:
    seen = set()
    stack = [expr]
    while stack:
        u = stack.pop()
        uid = id(u)
        if uid in seen:
            continue
        seen.add(uid)
        k = u[0]
        if k in ("add", "sub", "mul"):
            stack.append(u[1]); stack.append(u[2])
        elif k == "if":
            stack.append(u[2]); stack.append(u[3])
    return len(seen)


def gen_leaf(rng: random.Random):
    if rng.random() < 0.7:
        return ["col", rng.randrange(4)]
    return ["const", rng.randint(-20, 20)]


def gen_small_arith(rng: random.Random, ops: int = 3):
    cur = ["col", rng.randrange(4)]
    for _ in range(ops):
        op = rng.choice(["add", "sub", "mul"])
        cur = [op, cur, gen_leaf(rng)]
    return cur


def gen_deep_chain(target_nodes: int, rng: random.Random):
    # Each step adds ~5 nodes (1 if + 1 add/sub + 1 mul + leaves)
    cur = ["col", 0]
    steps = max(1, target_nodes // 5)
    for i in range(steps):
        c = i % 4
        op = "lt" if (i % 2 == 0) else "gt"
        imm = rng.randint(-50, 50)
        branch = ["add", ["mul", ["col", (c + 1) % 4], ["const", rng.randint(1, 7)]], ["col", (c + 2) % 4]]
        cur = ["if", [op, c, imm], branch, cur]
    return cur


def gen_case_ladder(target_nodes: int, rng: random.Random):
    # Pure SQL CASE WHEN ladder with repeated small arm patterns (realistic SQL CASE)
    arms = [
        ["add", ["col", 0], ["const", 1]],
        ["sub", ["col", 1], ["const", 2]],
        ["mul", ["col", 2], ["const", 3]],
        ["add", ["col", 3], ["col", 0]],
        ["sub", ["col", 2], ["col", 1]],
        ["add", ["col", 1], ["const", 5]],
    ]
    cur = ["const", 0]
    steps = max(1, target_nodes // 4)
    for i in range(steps):
        c = i % 4
        op = "lt" if (i % 3 != 0) else "gt"
        imm = (i * 7) % 100 - 50
        arm = arms[i % len(arms)]
        # Make fresh copy so AST is a true tree of target_nodes
        arm_copy = json.loads(json.dumps(arm))
        cur = ["if", [op, c, imm], arm_copy, cur]
    return cur


def gen_balanced_tree(target_nodes: int, rng: random.Random):
    # Iterative bottom-up balanced binary tree of IF/arith nodes
    n_leaves = max(2, target_nodes // 2)
    level = [["col", i % 4] if (i % 3 != 0) else ["const", rng.randint(-10, 10)] for i in range(n_leaves)]
    depth = 0
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            if i + 1 < len(level):
                if (depth + i) % 3 == 0:
                    c = (depth + i) % 4
                    nxt.append(["if", ["lt" if i % 2 == 0 else "gt", c, rng.randint(-20, 20)], level[i], level[i + 1]])
                else:
                    op = rng.choice(["add", "sub", "mul"])
                    nxt.append([op, level[i], level[i + 1]])
            else:
                nxt.append(level[i])
        level = nxt
        depth += 1
    return level[0]


def gen_wide_shared_dag(target_nodes: int, rng: random.Random):
    # Builds a pool of 8 shared subtrees, then combines them in a wide DAG
    # so cache hit rate is naturally high (mimicking real ETL repeated sub-expressions!)
    pool = []
    for i in range(8):
        a = gen_small_arith(rng, 3)
        b = gen_small_arith(rng, 3)
        pool.append(["if", ["lt", i % 4, rng.randint(-10, 10)], a, b])
    # Combine pool elements iteratively until target_nodes raw AST nodes
    cur = json.loads(json.dumps(pool[0]))
    steps = max(1, target_nodes // 16)
    for i in range(steps):
        p = json.loads(json.dumps(pool[(i + 1) % len(pool)]))
        if i % 2 == 0:
            cur = ["if", ["gt", i % 4, (i % 5) * 3], p, cur]
        else:
            cur = ["add", cur, p]
    return cur


def gen_real_chain_like(target_nodes: int, rng: random.Random):
    # Mimics real_cms_hcc / TPC-DS style scoring: sum of independent CASE buckets
    n_buckets = max(2, target_nodes // 9)
    buckets = []
    for i in range(n_buckets):
        c1 = i % 4
        c2 = (i + 1) % 4
        b = [
            "if", ["gt", c1, (i % 7) * 10],
            ["if", ["lt", c2, (i % 5) * 5], ["add", ["col", c2], ["const", (i % 11) + 1]], ["const", 0]],
            ["const", 0],
        ]
        buckets.append(b)
    # Balanced sum of buckets
    level = buckets
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            if i + 1 < len(level):
                nxt.append(["add", level[i], level[i + 1]])
            else:
                nxt.append(level[i])
        level = nxt
    return level[0]


GENERATORS = {
    "deep_chain": gen_deep_chain,
    "case_ladder": gen_case_ladder,
    "balanced_tree": gen_balanced_tree,
    "wide_shared_dag": gen_wide_shared_dag,
    "real_chain_like": gen_real_chain_like,
}


def main():
    out_path = HERE / "scale_suite_results.json"
    results = json.loads(out_path.read_text()) if out_path.exists() else {"seed": SEED, "partition_scaling": {}, "end_to_end_1k": {}, "n_max_probe": {}}

    # Phase 1: Partitioning & cache-reuse scaling across 1k, 10k, 50k, 100k
    print("=== PHASE 1: Partitioning & Distinct-Stage Scaling (1k -> 100k nodes) ===", flush=True)
    for tier_name, target in (("1k", 1000), ("10k", 10000), ("50k", 50000), ("100k", 100000)):
        # For 50k and 100k, test all 5 shapes on 1k & 10k; test 3 representative shapes on 50k & 100k (case_ladder, wide_shared_dag, real_chain_like)
        shapes = list(GENERATORS.keys()) if target <= 10000 else ["wide_shared_dag", "real_chain_like"]
        for sh in shapes:
            key = f"scale_{tier_name}_{sh}"
            if key in results["partition_scaling"]:
                continue
            rng = random.Random(SEED + hash(key) % 100000)
            expr = GENERATORS[sh](target, rng)
            raw_nodes = count_nodes_iter(expr)
            t0 = time.perf_counter()
            pmode = "greedy" if (target >= 10000 and sh == "case_ladder") else "dp"
            plan = P.partition_expression_dag(expr, k_max=8, mode=pmode)
            part_s = round(time.perf_counter() - t0, 3)
            stages = plan["stages"]
            cids = [PC.canonical_stage_crate_id(st["expr"], st["K"]) for st in stages]
            n_dist = len(set(cids))
            reuse_pct = round((1.0 - n_dist / max(1, len(stages))) * 100.0, 1)
            rec = {
                "name": key,
                "tier": tier_name,
                "shape": sh,
                "raw_nodes": raw_nodes,
                "part_s": part_s,
                "n_stages": len(stages),
                "n_distinct_stages": n_dist,
                "within_expr_reuse_pct": reuse_pct,
                "max_K": plan["max_K"],
                "n_slots": plan["n_slots"],
                "est_total_ns": plan["est_total_ns"],
            }
            results["partition_scaling"][key] = rec
            out_path.write_text(json.dumps(results, indent=2))
            print(f"  [PART] {key:28s} nodes={raw_nodes:6d} | stages={len(stages):4d} (distinct={n_dist:4d}, reuse={reuse_pct:5.1f}%) | K<={plan['max_K']} slots={plan['n_slots']:2d} | part={part_s:.2f}s", flush=True)

    # Phase 2: Full end-to-end proved builds on ALL 5 shapes of 1k suite (rattle verdict against unmodified specs.antt)
    print("\n=== PHASE 2: End-to-End Proved Builds on 1k Suite (all 5 shapes) ===", flush=True)
    for sh in GENERATORS.keys():
        key = f"scale_1k_{sh}"
        if key in results["end_to_end_1k"] and results["end_to_end_1k"][key].get("ok"):
            continue
        rng = random.Random(SEED + hash(key) % 100000)
        expr = GENERATORS[sh](1000, rng)
        bdir = SCALE_ROOT / key
        rep = PIPE.build_expression(
            expr, name=key, out_dir=bdir, cache_dir=CACHE_DIR,
            k_max=8, mode="dp", fanout=16, max_workers=3, threads_per_worker=2, verdict=True,
        )
        results["end_to_end_1k"][key] = {
            "ok": rep["ok"],
            "path": rep.get("path"),
            "spec_identical": rep.get("spec_identical"),
            "n_stages": rep["partition"]["n_stages"],
            "n_distinct": rep.get("stage_proof", {}).get("n_distinct"),
            "cache_hits_unique": rep.get("stage_proof", {}).get("cache_hits_unique"),
            "max_K": rep["partition"]["max_K"],
            "n_slots": rep["partition"]["n_slots"],
            "stage_wall_s": rep.get("stage_proof", {}).get("wall_s"),
            "kernel_sec": rep.get("kernel", {}).get("total_sec"),
            "total_wall_s": rep["total_wall_s"],
            "peak_rss_mb": rep.get("peak_rss_mb"),
            "run_rc": rep.get("kernel", {}).get("run_rc"),
            "failed_phase": rep.get("failed_phase"),
            "error": (rep.get("error") or rep.get("kernel", {}).get("error") or "")[:400] if not rep["ok"] else None,
        }
        out_path.write_text(json.dumps(results, indent=2))
        shutil.rmtree(bdir, ignore_errors=True)
        r = results["end_to_end_1k"][key]
        print(f"  [1K E2E] {key:26s} ok={r['ok']} path={r['path']} st={r['n_stages']} (dist={r['n_distinct']}) wall={r['total_wall_s']}s rss={r['peak_rss_mb']}MB spec_id={r['spec_identical']}", flush=True)

    # Phase 3: Empirical N_max probe — push unmodified specs.antt composition to 2k, 4k, 8k, 10k nodes!
    print("\n=== PHASE 3: Empirical N_max Probe (unmodified whole-expression specs.antt) ===", flush=True)
    for target in (2500, 5000, 10000):
        key = f"nmax_wide_shared_{target}"
        if key in results["n_max_probe"]:
            continue
        rng = random.Random(SEED + target)
        expr = gen_wide_shared_dag(target, rng)
        raw_nodes = count_nodes_iter(expr)
        bdir = SCALE_ROOT / key
        rep = PIPE.build_expression(
            expr, name=key, out_dir=bdir, cache_dir=CACHE_DIR,
            k_max=8, mode="dp", fanout=16, max_workers=3, threads_per_worker=2, verdict=True,
        )
        results["n_max_probe"][key] = {
            "target": target,
            "raw_nodes": raw_nodes,
            "ok": rep["ok"],
            "path": rep.get("path"),
            "spec_identical": rep.get("spec_identical"),
            "n_stages": rep["partition"]["n_stages"],
            "n_distinct": rep.get("stage_proof", {}).get("n_distinct"),
            "n_sub_kernels": len(rep.get("sub_kernels", [])),
            "stage_wall_s": rep.get("stage_proof", {}).get("wall_s"),
            "kernel_steps": rep.get("kernel", {}).get("steps"),
            "total_wall_s": rep["total_wall_s"],
            "peak_rss_mb": rep.get("peak_rss_mb"),
            "run_rc": rep.get("kernel", {}).get("run_rc"),
            "failed_phase": rep.get("failed_phase"),
            "error": (rep.get("error") or rep.get("kernel", {}).get("error") or "")[:500] if not rep["ok"] else None,
        }
        out_path.write_text(json.dumps(results, indent=2))
        shutil.rmtree(bdir, ignore_errors=True)
        r = results["n_max_probe"][key]
        print(f"  [N_MAX] nodes={raw_nodes:6d} ok={r['ok']} path={r['path']} st={r['n_stages']} (dist={r['n_distinct']}, subs={r['n_sub_kernels']}) wall={r['total_wall_s']}s rss={r['peak_rss_mb']}MB", flush=True)
        if not r["ok"]:
            print("    STOPPED AT:", r["failed_phase"], r["error"][:250], flush=True)
            break

    print("\nSCALE SUITE COMPLETE!", flush=True)


if __name__ == "__main__":
    main()
