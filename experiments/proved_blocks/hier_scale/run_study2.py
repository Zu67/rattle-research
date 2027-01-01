#!/usr/bin/env python3
"""Study 2 Driver: Multi-level hierarchical scaling past 20k nodes on irreducible DAGs.

Runs:
  1. Direct 20k wall-breaker: scale_20k_wide_shared_dag (exact scalable_pipeline 20,015-node expr)
  2. Irreducible scaling ladder: 2.5k, 5k, 10k, 20k, 50k nodes (retention ~0.858–0.864 under simplify_dag)
      - 100k (irred_chain_100000) and low_reuse_chain_50000: not run in the recorded study; run only with `unrecorded` or by individual name
     - Cold & warm wall time, peak RSS, stage & sub-kernel cache reuse, scaling exponents
  3. Post-freeze unseen irreducible suite (seed 2026123103): ~15k sum-of-chains + ~25k 4-way tree
  4. Negative controls: mut_level1_spec_mismatch + mut_level2_spec_mismatch (rejected at theorem)
  5. Differential tests (31,360 rows + SIGTRAP) on extracted ELFs

Local toolchain and work-directory paths from the original run are omitted.
Set RATTLE_BIN, RATTLE_ROOT, BLOCKS_CACHE, and HIER_SCALE_SCRATCH to reproduce,
and HIER_SCALE_RESULTS to keep the recorded study2_results.json unchanged
(see README.md).
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.setrecursionlimit(300000)

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (
    HERE,
    PB / "prestage_simplify",
    PB / "scalable_pipeline",
    PB / "case_split",
    PB / "staged_composition",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import simplify_dag as SD
import diff_and_bench as DAB
import gen_and_run_scale_suites as GS
import multi_hier as MH

SEED = 2026123103
PLAN_FREEZE_SHA = "5d6ab8b"
SCRATCH = Path(os.environ.get("HIER_SCALE_SCRATCH", str(HERE / "work")))
SCRATCH.mkdir(parents=True, exist_ok=True)
HARNESS = SCRATCH / "harness_hier"
EXPROOT = SCRATCH / "ref_so"
# Set HIER_SCALE_RESULTS to write a reproduction run elsewhere and keep the recorded study2_results.json.
RESULTS_PATH = Path(os.environ.get("HIER_SCALE_RESULTS", str(HERE / "study2_results.json")))


def ensure_harness():
    DAB.HARNESS_BIN = HARNESS
    HARNESS.parent.mkdir(parents=True, exist_ok=True)
    if not HARNESS.exists():
        DAB.compile_harness()


def diff_binary(name: str, bin_path: Path, expr) -> dict:
    ensure_harness()
    syms = DAB.get_sym_offsets(bin_path)
    case_off = syms["kernel::case_batch"]
    ref_so = DAB.build_ref_so(name, expr, EXPROOT / name)
    n_list = "0,16,32,48,64,80,96,112,128,240,256,272,528,2048"
    out1 = subprocess.check_output([str(HARNESS), "diff", str(bin_path), hex(case_off), str(ref_so), n_list], text=True).strip()
    out2 = subprocess.check_output([str(HARNESS), "diff-fast", str(bin_path), hex(case_off), str(ref_so), n_list], text=True).strip()
    m1 = re.search(r"DIFF_OK runs=(\d+) rows=(\d+)", out1)
    m2 = re.search(r"DIFF_OK runs=(\d+) rows=(\d+)", out2)
    assert m1 and m2, f"diff failed on {name}: {out1} | {out2}"
    p = subprocess.run([str(HARNESS), "diff-stack-trap", str(bin_path), hex(case_off), str(ref_so), "16"], capture_output=True)
    trapped = (p.returncode == -signal.SIGTRAP) or (p.returncode == 128 + signal.SIGTRAP)
    return {
        "ok": True,
        "runs": int(m1.group(1)) + int(m2.group(1)),
        "rows": int(m1.group(2)) + int(m2.group(2)),
        "stack_trap_sigtrap": trapped,
    }


def measure_simplification(expr) -> dict:
    N.NCOL = N.gen.NCOL = 4
    raw = len(N.gen.dag_nodes(expr)[0])
    t0 = time.perf_counter()
    res = SD.simplify_expression(expr)
    simp_s = round(time.perf_counter() - t0, 3)
    simp = len(N.gen.dag_nodes(res["simp"])[0])
    return {
        "raw_nodes": raw,
        "simp_nodes": simp,
        "retention": round(simp / max(1, raw), 4),
        "simp_s": simp_s,
    }


def gen_irred_case_chain(target_nodes: int, seed_offset: int = 0):
    """Irreducible nullable CASE+arith DAG (~0.858–0.864 node retention under simplify_dag).

    Uses shared leaf atoms (col 0..3, small consts) and small 1-op CASE guards inlined into
    wide stages, so every internal node depends on the running spine and cannot be collapsed
    by global CSE, dead-branch elimination, or constant folding.
    """
    cols = [["col", i] for i in range(4)]
    consts = [["const", k] for k in (3, 5, 7, 11, 13, 17, 19, 23)]
    guards = [
        ("gt", 0, 5 + seed_offset),
        ("lt", 1, -4 - seed_offset),
        ("gt", 2, 9 + seed_offset),
        ("lt", 3, 2 - seed_offset),
    ]
    cur = ["if", list(guards[0]), cols[1], cols[2]]
    n_steps = max(40, int((target_nodes - 12) * 0.86))
    for t in range(n_steps):
        c = t % 4
        if t % 6 == 5:
            g = guards[(t // 6) % 4]
            cb = ["if", list(g), cols[(c + 1) % 4], cols[(c + 2) % 4]]
            cur = ["add" if (t // 6) % 2 == 0 else "sub", cur, cb]
        elif t % 3 == 0:
            cur = ["mul", cur, cols[c]]
        elif t % 3 == 1:
            cur = ["sub", cur, consts[t % len(consts)]]
        else:
            cur = ["add", cur, cols[(c + 1) % 4]]
    return cur


def gen_low_reuse_case_chain(target_nodes: int, seed: int = 2026123199):
    """Post-freeze low-reuse irreducible CASE+arith DAG (~95-100% distinct stages).

    Varies comparison ops, column mixes, guard thresholds, and arithmetic constants at every step
    so that almost no two partitioned stages share the same canonical stage crate ID.
    """
    rng = random.Random(seed)
    cur = ["if", ["gt", 0, rng.randint(-500, 500)], ["col", 1], ["col", 2]]
    n_steps = max(40, int((target_nodes - 12) * 0.62))
    for t in range(n_steps):
        c1 = rng.randrange(4)
        c2 = (c1 + rng.randint(1, 3)) % 4
        r = t % 6
        if r == 5:
            cmp_op = rng.choice(["gt", "lt"])
            gc = rng.randrange(4)
            thresh = rng.randint(-5000, 5000)
            cb = ["if", [cmp_op, gc, thresh], ["col", c1], ["col", c2]]
            cur = [rng.choice(["add", "sub"]), cur, cb]
        elif r in (0, 3):
            cur = ["mul", cur, ["col", c1]]
        elif r in (1, 4):
            k = rng.randint(2, 9999)
            cur = [rng.choice(["add", "sub"]), cur, ["const", k]]
        else:
            cur = [rng.choice(["add", "sub"]), cur, ["col", c1]]
    return cur


def gen_unseen_irred_sum_15k(seed: int = SEED):
    """Post-freeze unseen shape 1 (~15k nodes): balanced sum of 8 distinct irreducible CASE+arith chains."""
    rng = random.Random(seed)
    chains = []
    for k in range(8):
        off = rng.randint(1, 50) + k * 7
        chains.append(gen_irred_case_chain(1900, seed_offset=off))
    level = chains
    step = 0
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            op = "add" if (step + i) % 2 == 0 else "sub"
            nxt.append([op, level[i], level[i + 1]])
        level = nxt
        step += 1
    return level[0]


def gen_unseen_irred_tree_25k(seed: int = SEED + 1):
    """Post-freeze unseen shape 2 (~25k nodes): 4-way balanced tree of irreducible CASE+arith chains."""
    rng = random.Random(seed)
    chains = []
    for k in range(4):
        off = rng.randint(10, 90) + k * 13
        chains.append(gen_irred_case_chain(6300, seed_offset=off))
    left = ["add", chains[0], chains[1]]
    right = ["sub", chains[2], chains[3]]
    return ["if", ["gt", 0, 17], left, right]


def free_gb() -> float:
    st = os.statvfs(str(SCRATCH if SCRATCH.exists() else HERE))
    return round(st.f_bavail * st.f_frsize / (1024 ** 3), 2)


def load_results() -> dict:
    if RESULTS_PATH.exists():
        return json.loads(RESULTS_PATH.read_text())
    return {
        "seed": SEED,
        "plan_freeze_sha": PLAN_FREEZE_SHA,
        "direct_wall_breaker": {},
        "irred_ladder": {},
        "low_reuse_ladder": {},
        "unseen_suite": {},
        "negative_controls": {},
        "scaling_fits": {},
    }


def save_results(data: dict):
    RESULTS_PATH.write_text(json.dumps(data, indent=2))


def run_cold_and_warm(name: str, expr, run_diff: bool = True, prune_after: bool = True, run_warm: bool = True) -> dict:
    print(f"\n=== [{name}] (disk free: {free_gb()} GB) ===", flush=True)
    simp_info = measure_simplification(expr)
    print(f"  nodes: raw={simp_info['raw_nodes']} simp={simp_info['simp_nodes']} ret={simp_info['retention']}", flush=True)

    case_dir = SCRATCH / f"run_{name}"
    cache_dir = case_dir / "cache"
    cold_out = case_dir / "cold"
    warm_out = case_dir / "warm"
    if case_dir.exists():
        shutil.rmtree(case_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    # Cold run (empty cache)
    cold = MH.build_multi_hier_expression(
        expr, name, cold_out, cache_dir,
        fanout=16, k_sub_max=12, mode="greedy", max_workers=3, threads_per_worker=2, verdict=True,
    )
    print(
        f"  COLD: ok={cold['ok']} depth={cold.get('depth')} levels={cold.get('level_sizes')} "
        f"wall={cold.get('total_wall_s')}s kernel={cold.get('kernel_sec')}s rss={cold.get('peak_rss_mb')}MB "
        f"failed={cold.get('failed_phase')}",
        flush=True,
    )

    entry = {
        "name": name,
        **simp_info,
        "cold": cold,
    }

    if cold["ok"]:
        if run_warm:
            # Warm run (same populated cache)
            warm = MH.build_multi_hier_expression(
            expr, name, warm_out, cache_dir,
                fanout=16, k_sub_max=12, mode="greedy", max_workers=3, threads_per_worker=2, verdict=True,
            )
            print(
                f"  WARM: ok={warm['ok']} wall={warm.get('total_wall_s')}s kernel={warm.get('kernel_sec')}s rss={warm.get('peak_rss_mb')}MB",
                flush=True,
            )
            entry["warm"] = warm

        if run_diff and cold.get("binary") and Path(cold["binary"]).exists():
            # For very large expressions (>30k), ref_so compilation in GCC -O0 can take a few seconds; run it!
            t_d = time.perf_counter()
            diff_res = diff_binary(name, Path(cold["binary"]), expr)
            diff_res["sec"] = round(time.perf_counter() - t_d, 2)
            print(f"  DIFF: ok={diff_res['ok']} runs={diff_res['runs']} rows={diff_res['rows']} sigtrap={diff_res['stack_trap_sigtrap']} ({diff_res['sec']}s)", flush=True)
            entry["diff"] = diff_res

    if prune_after:
        # Prune rebuildable scratch artifacts to keep disk healthy
        shutil.rmtree(case_dir, ignore_errors=True)
        shutil.rmtree(EXPROOT / name, ignore_errors=True)

    return entry


def fit_power_law(xs: list[float], ys: list[float]) -> dict:
    if len(xs) < 2:
        return {}
    lx = [math.log(x) for x in xs]
    ly = [math.log(y) for y in ys]
    mx = sum(lx) / len(lx)
    my = sum(ly) / len(ly)
    sxx = sum((a - mx) ** 2 for a in lx)
    sxy = sum((a - mx) * (b - my) for a, b in zip(lx, ly))
    slope = sxy / sxx if sxx > 0 else 0.0
    intercept = my - slope * mx
    ss_tot = sum((b - my) ** 2 for b in ly)
    ss_res = sum((b - (slope * a + intercept)) ** 2 for a, b in zip(lx, ly))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 1.0
    return {"exponent": round(slope, 3), "coeff": round(math.exp(intercept), 6), "r2": round(r2, 4), "n_points": len(xs)}


def main():
    only = set(sys.argv[1:]) if len(sys.argv) > 1 else None
    data = load_results()

    # 1. Direct 20k wall-breaker
    if (only is None or "wall20k" in only) and "scale_20k_wide_shared_dag" not in data["direct_wall_breaker"]:
        e20 = GS.gen_wide_shared_dag(20000, random.Random(GS.SEED + 20000))
        data["direct_wall_breaker"]["scale_20k_wide_shared_dag"] = run_cold_and_warm("scale_20k_wide_shared_dag", e20, run_diff=True)
        save_results(data)

    # 2. Irreducible scaling ladder
    ladder_sizes = [2500, 5000, 10000, 20000, 50000, 100000]
    for sz in ladder_sizes:
        key = f"irred_chain_{sz}"
        if key == "irred_chain_100000":  # not run in the recorded study
            if only is None or not (key in only or "unrecorded" in only):
                continue
        elif only is not None and key not in only and "ladder" not in only:
            continue
        if key in data["irred_ladder"]:
            continue
        if free_gb() < 8.0:
            print(f"STOP: disk free {free_gb()} GB < 8 GB", flush=True)
            break
        expr = gen_irred_case_chain(sz, seed_offset=0)
        entry = run_cold_and_warm(key, expr, run_diff=(sz <= 50000), run_warm=(sz <= 50000))
        data["irred_ladder"][key] = entry
        save_results(data)
        if not entry["cold"]["ok"]:
            print(f"Wall hit at {key}: {entry['cold'].get('failed_phase')}", flush=True)
            # Don't skip 100k if 50k failed? Actually if 50k fails, 100k will also fail; stop ladder.
            if sz >= 50000:
                break

    # 2b. Post-freeze low-reuse scaling ladder (nearly 100% distinct stages)
    data.setdefault("low_reuse_ladder", {})
    low_reuse_sizes = [2500, 5000, 10000, 20000, 50000]
    for sz in low_reuse_sizes:
        key = f"low_reuse_chain_{sz}"
        if key == "low_reuse_chain_50000":  # not run in the recorded study
            if only is None or not (key in only or "unrecorded" in only):
                continue
        elif only is not None and key not in only and "low_reuse" not in only:
            continue
        if key in data["low_reuse_ladder"]:
            continue
        if free_gb() < 8.0:
            print(f"STOP: disk free {free_gb()} GB < 8 GB", flush=True)
            break
        expr = gen_low_reuse_case_chain(sz, seed=2026123199 + sz)
        entry = run_cold_and_warm(key, expr, run_diff=(sz <= 20000))
        entry["post_freeze_addition"] = True
        data["low_reuse_ladder"][key] = entry
        save_results(data)
        if not entry["cold"]["ok"]:
            print(f"Wall hit at {key}: {entry['cold'].get('failed_phase')}", flush=True)
            if sz >= 20000:
                break

    # 3. Post-freeze unseen suite (seed 2026123103)
    if only is None or "unseen" in only:
        if "unseen_irred_sum_15k" not in data["unseen_suite"]:
            e15 = gen_unseen_irred_sum_15k(SEED)
            data["unseen_suite"]["unseen_irred_sum_15k"] = run_cold_and_warm("unseen_irred_sum_15k", e15, run_diff=True)
            save_results(data)
        if "unseen_irred_tree_25k" not in data["unseen_suite"]:
            e25 = gen_unseen_irred_tree_25k(SEED + 1)
            data["unseen_suite"]["unseen_irred_tree_25k"] = run_cold_and_warm("unseen_irred_tree_25k", e25, run_diff=True)
            save_results(data)

    # 4. Negative controls (L1 and L2 spec mismatch)
    if only is None or "neg" in only:
        neg_cache = SCRATCH / "neg_cache"
        neg_cache.mkdir(parents=True, exist_ok=True)
        # Use irred_chain_5000 (depth 2, ~213 stages -> L1 ~14, wait: fanout=16 -> for depth 2 we need >16 L1 sub-kernels, so irred_chain_10000 has 431 stages -> L1 ~27 -> L2 ~2 -> depth 2!)
        e_neg = gen_irred_case_chain(20000, seed_offset=0)
        for mut_name in ("mut_level1_spec_mismatch", "mut_level2_spec_mismatch"):
            if mut_name in data["negative_controls"]:
                continue
            print(f"\n=== [NEG: {mut_name}] ===", flush=True)
            out_d = SCRATCH / f"neg_{mut_name}"
            if out_d.exists():
                shutil.rmtree(out_d)
            r = MH.build_multi_hier_expression(
                e_neg, f"irred_chain_20000_{mut_name}", out_d, neg_cache,
                fanout=16, k_sub_max=12, mode="greedy", max_workers=3, threads_per_worker=2,
                verdict=True, mutation=mut_name,
            )
            print(f"  NEG {mut_name}: ok={r['ok']} mut_fired={r.get('mut_fired')} failed_phase={r.get('failed_phase')}", flush=True)
            data["negative_controls"][mut_name] = {
                "ok": r["ok"],
                "rejected": not r["ok"],
                "mut_fired": r.get("mut_fired", False),
                "mut_level": r.get("mut_level"),
                "mut_crate": r.get("mut_crate"),
                "depth": r.get("depth"),
                "failed_phase": r.get("failed_phase"),
                "error_snippet": (r.get("error") or "")[-400:],
            }
            shutil.rmtree(out_d, ignore_errors=True)
            save_results(data)
        shutil.rmtree(neg_cache, ignore_errors=True)

    # 5. Fit scaling exponents on proved ladder points (separately for high-reuse and low-reuse)
    def _fit_family(entries: dict) -> dict:
        proved = [v for v in entries.values() if v.get("cold", {}).get("ok")]
        proved.sort(key=lambda x: x["raw_nodes"])
        if len(proved) < 2:
            return {}
        ns = [v["raw_nodes"] for v in proved]
        warm_pts = [v for v in proved if v.get("warm", {}).get("ok")]
        out = {
            "cold_wall_s": fit_power_law(ns, [v["cold"]["total_wall_s"] for v in proved]),
            "kernel_sec": fit_power_law(ns, [v["cold"]["kernel_sec"] for v in proved]),
            "peak_rss_mb": fit_power_law(ns, [v["cold"]["peak_rss_mb"] for v in proved]),
        }
        if len(warm_pts) >= 2:
            out["warm_wall_s"] = fit_power_law(
                [v["raw_nodes"] for v in warm_pts],
                [v["warm"]["total_wall_s"] for v in warm_pts],
            )
        return out

    hr_fit = _fit_family(data.get("irred_ladder", {}))
    lr_fit = _fit_family(data.get("low_reuse_ladder", {}))
    if hr_fit or lr_fit:
        data["scaling_fits"] = {
            **hr_fit,
            "high_reuse_irred_ladder": hr_fit,
            "low_reuse_ladder_post_freeze": lr_fit,
        }
        save_results(data)
        print("\n=== SCALING FITS ===", json.dumps(data["scaling_fits"], indent=2), flush=True)


if __name__ == "__main__":
    main()
