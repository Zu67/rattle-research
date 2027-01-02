#!/usr/bin/env python3
"""Build, differentially test, and Core-2 benchmark the priority cases (especially the 5 deep chains)."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
for p in (HERE, BASE / "case_split", BASE / "staged_composition", BASE / "lib", BASE.parent / "verified_compiler"):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pipeline as PIPE
import diff_and_bench as DAB

CS_SCRATCH = Path(os.environ.get("CASE_SPLIT_SCRATCH", str(HERE / "work" / "case_split")))
SP_SCRATCH = Path(os.environ.get("SCALABLE_PIPELINE_SCRATCH", str(HERE / "work")))
HARNESS = Path(os.environ.get("CASE_SPLIT_HARNESS", str(CS_SCRATCH / "harness_case_split")))
EXPROOT = Path(os.environ.get("CASE_SPLIT_EXPROOT", str(CS_SCRATCH / "experts")))
CACHE_DIR = Path(os.environ.get("SCALABLE_PIPELINE_CACHE_DIR", str(SP_SCRATCH / "proof_cache")))
BUILD_ROOT = Path(os.environ.get("SCALABLE_PIPELINE_BUILD_ROOT", str(SP_SCRATCH / "priority_builds")))

PRIORITY_CASES = [
    # All 5 deep chains where 4-input case_split had a 5.5-23x gap vs monolithic experts:
    "t100x_chain_04",
    "t100x_chain_03",
    "t100x_chain_05",
    "unseen_lrg_ladder_00",
    "unseen_med_ladder_00",
    # Representative 10x chain, trees, shared DAG, and real CMS HCC:
    "t10x_chain_05",
    "t100x_tree_00",
    "t100x_tree_01",
    "unseen_lrg_shared_00",
    "real_cms_hcc_30when_fuller",
]


def diff_binary(name: str, bin_path: Path, expr) -> dict:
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


def bench_binary_core2(name: str, bin_path: Path, n_stages: int) -> dict:
    syms = DAB.get_sym_offsets(bin_path)
    case_off = syms["kernel::case_batch"]
    edir = EXPROOT / name
    SP_SCRATCH.mkdir(parents=True, exist_ok=True)
    rplan = SP_SCRATCH / "empty_plan.txt"; rplan.touch()
    cplan = edir / "cplan.txt"
    mlist = edir / "mono8_list.txt"
    assert mlist.exists(), f"Missing {mlist}"
    res = {}
    for N in (2048, 8192):
        reps = 100 if n_stages <= 8 else (30 if n_stages <= 25 else 15)
        if N == 8192:
            reps = max(6, reps // 4)
        out_b = subprocess.check_output(
            ["taskset", "-c", "2", str(HARNESS), "bench",
             str(bin_path), hex(case_off), str(rplan), str(cplan), str(mlist),
             str(N), str(reps), "41"],
            text=True,
        )
        row = {}
        for line in out_b.splitlines():
            mb = re.search(r"side=(\S+) med_ns=([0-9.]+) iqr_ns=([0-9.]+)", line)
            if mb:
                row[mb.group(1)] = {"med_ns": float(mb.group(2)), "iqr_ns": float(mb.group(3))}
        exps = {k: v["med_ns"] for k, v in row.items() if k.startswith("exp_")}
        best_exp_name = min(exps, key=exps.get)
        res[str(N)] = {
            "wide_rattle_ns": row["composed_rattle"]["med_ns"],
            "wide_rattle_iqr": row["composed_rattle"]["iqr_ns"],
            "best8_ns": exps[best_exp_name],
            "best8_name": best_exp_name,
            "all_sides": row,
        }
    return res


def main():
    cases_by_name = DAB.load_all_cases()
    old_bench = json.loads((BASE / "case_split/bench_results.json").read_text())
    old_builds = {}
    for line in (BASE / "case_split/build_results.jsonl").read_text().splitlines():
        if line.strip():
            rec = json.loads(line)
            old_builds[rec["name"]] = rec

    out_path = HERE / "priority_bench_results.json"
    results = json.loads(out_path.read_text()) if out_path.exists() else {}

    for name in PRIORITY_CASES:
        expr = cases_by_name[name]["expr"]
        print(f"\n=== {name} ===", flush=True)
        bdir = BUILD_ROOT / name
        rep = PIPE.build_expression(
            expr,
            name=name,
            out_dir=bdir,
            cache_dir=CACHE_DIR,
            k_max=8,
            mode="dp",
            fanout=16,
            max_workers=3,
            threads_per_worker=2,
            force_flat=True,  # flat for fastest runtime; also test hier on t100x_chain_04 separately
            verdict=True,
        )
        assert rep["ok"], f"Build failed for {name}: {rep}"
        bin_path = Path(rep["binary_path"])
        diff = diff_binary(name, bin_path, expr)
        bench = bench_binary_core2(name, bin_path, rep["partition"]["n_stages"])

        old_st = old_builds.get(name, {}).get("n_stages")
        old_2048 = old_bench.get(name, {}).get("2048", {}).get("composed_rattle", {}).get("med_ns")
        old_8192 = old_bench.get(name, {}).get("8192", {}).get("composed_rattle", {}).get("med_ns")

        w2048 = bench["2048"]["wide_rattle_ns"]
        b2048 = bench["2048"]["best8_ns"]
        w8192 = bench["8192"]["wide_rattle_ns"]
        b8192 = bench["8192"]["best8_ns"]

        rec = {
            "name": name,
            "ok": True,
            "spec_identical": rep["spec_identical"],
            "old_4in_stages": old_st,
            "wide_stages": rep["partition"]["n_stages"],
            "stage_reduction_x": round(old_st / rep["partition"]["n_stages"], 2) if old_st else None,
            "max_K": rep["partition"]["max_K"],
            "n_slots": rep["partition"]["n_slots"],
            "total_wall_s": rep["total_wall_s"],
            "peak_rss_mb": rep["peak_rss_mb"],
            "diff": diff,
            "N2048": {
                "wide_ns": w2048,
                "old_4in_ns": old_2048,
                "speedup_vs_4in_x": round(old_2048 / w2048, 2) if old_2048 else None,
                "best8_ns": b2048,
                "best8_name": bench["2048"]["best8_name"],
                "wide_vs_best8_x": round(w2048 / b2048, 2),
                "old_4in_vs_best8_x": round(old_2048 / b2048, 2) if old_2048 else None,
            },
            "N8192": {
                "wide_ns": w8192,
                "old_4in_ns": old_8192,
                "speedup_vs_4in_x": round(old_8192 / w8192, 2) if old_8192 else None,
                "best8_ns": b8192,
                "best8_name": bench["8192"]["best8_name"],
                "wide_vs_best8_x": round(w8192 / b8192, 2),
                "old_4in_vs_best8_x": round(old_8192 / b8192, 2) if old_8192 else None,
            },
        }
        results[name] = rec
        out_path.write_text(json.dumps(results, indent=2))
        print(
            f"  [OK] stages {old_st}->{rec['wide_stages']} ({rec['stage_reduction_x']}x), K<={rec['max_K']}, slots={rec['n_slots']}, diff={diff['runs']}runs/{diff['rows']}rows, trap={diff['stack_trap_sigtrap']}\n"
            f"       N=2048: wide={w2048:.3f}ns vs old4={old_2048}ns ({rec['N2048']['speedup_vs_4in_x']}x faster) | best8={b2048:.3f}ns -> gap {rec['N2048']['old_4in_vs_best8_x']}x => {rec['N2048']['wide_vs_best8_x']}x\n"
            f"       N=8192: wide={w8192:.3f}ns vs old4={old_8192}ns ({rec['N8192']['speedup_vs_4in_x']}x faster) | best8={b8192:.3f}ns -> gap {rec['N8192']['old_4in_vs_best8_x']}x => {rec['N8192']['wide_vs_best8_x']}x",
            flush=True,
        )

    # Also benchmark hierarchical t100x_chain_04 (fanout=7) to measure hierarchical overhead
    h_bin = SP_SCRATCH / "cli_test_chain04/kernel/kernel"
    if h_bin.exists():
        h_diff = diff_binary("t100x_chain_04", h_bin, cases_by_name["t100x_chain_04"]["expr"])
        h_bench = bench_binary_core2("t100x_chain_04", h_bin, 21)
        results["t100x_chain_04_hierarchical"] = {
            "diff": h_diff,
            "N2048_ns": h_bench["2048"]["wide_rattle_ns"],
            "N8192_ns": h_bench["8192"]["wide_rattle_ns"],
        }
        out_path.write_text(json.dumps(results, indent=2))
        print(f"\n  [HIER t100x_chain_04] N=2048: {h_bench['2048']['wide_rattle_ns']:.3f}ns, N=8192: {h_bench['8192']['wide_rattle_ns']:.3f}ns, diff={h_diff}", flush=True)


if __name__ == "__main__":
    main()
