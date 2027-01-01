#!/usr/bin/env python3
"""Run Study 1: target 6 cases + 6 post-freeze unseen cases + 4 negative controls + diff + Core-2 bench."""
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
PB = HERE.parent
for p in (
    HERE,
    PB / "scalable_pipeline",
    PB / "case_split",
    PB / "staged_composition",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import diff_and_bench as DAB
import prestage_pipeline as PP

SCRATCH = Path(os.environ.get("PRESTAGE_SIMPLIFY_SCRATCH", str(HERE / "work")))
CACHE_DIR = SCRATCH / "proof_cache_cold"
BUILD_ROOT = SCRATCH / "builds"
EXPROOT = SCRATCH / "experts"
HARNESS = SCRATCH / "harness_case_split"

TARGET_6 = [
    "t100x_chain_03",
    "t100x_chain_04",
    "t100x_chain_05",
    "unseen_lrg_ladder_00",
    "unseen_med_ladder_00",
    "real_cms_hcc_30when_fuller",
]


def ensure_harness():
    DAB.HARNESS_BIN = HARNESS
    HARNESS.parent.mkdir(parents=True, exist_ok=True)
    if not HARNESS.exists():
        DAB.compile_harness()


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


def bench_binary_core2(name: str, bin_path: Path, expr, n_stages: int) -> dict:
    syms = DAB.get_sym_offsets(bin_path)
    case_off = syms["kernel::case_batch"]
    edir = EXPROOT / name
    # Build 8 monolithic C experts (+ staged clang plan) if missing
    mlist = edir / "mono8_list.txt"
    cplan = edir / "cplan.txt"
    if not mlist.exists() or not cplan.exists():
        DAB.build_staged_clang_and_8_experts(name, expr, DAB.DS.split_expression_dag(expr)["stages"], edir)
    rplan = SCRATCH / "empty_plan_ps.txt"
    rplan.touch()
    res = {}
    for N in (2048, 8192):
        reps = 100 if n_stages <= 8 else 30
        if N == 8192:
            reps = max(10, reps // 4)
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
        best_exp_ns = exps[best_exp_name]
        ps_ns = row["composed_rattle"]["med_ns"]
        c_staged_ns = row.get("composed_clang", {}).get("med_ns")
        res[f"N{N}"] = {
            "prestage_rattle_ns": round(ps_ns, 4),
            "prestage_iqr_ns": round(row["composed_rattle"]["iqr_ns"], 4),
            "best_mono_ns": round(best_exp_ns, 4),
            "best_mono_expert": best_exp_name,
            "ratio_vs_best_mono": round(ps_ns / best_exp_ns, 3),
            "staged_clang_4in_ns": round(c_staged_ns, 4) if c_staged_ns else None,
        }
    return res


def run_negative_controls(all_cases: dict, unseen_cases: dict) -> dict:
    # Choose cases where each mutation is guaranteed to fire
    controls = [
        ("mut_wrong_branch", "t100x_chain_04", all_cases["t100x_chain_04"]["expr"]),
        ("mut_unsound_mul0_nullable", "unseen_med_ladder_00", all_cases["unseen_med_ladder_00"]["expr"]),
        ("mut_off_by_one_bound", "t100x_chain_04", all_cases["t100x_chain_04"]["expr"]),
        ("mut_wrong_const_fold", "unseen_ps_const_ident_40", unseen_cases["unseen_ps_const_ident_40"]["expr"]),
    ]
    out = {}
    neg_cache = SCRATCH / "neg_cache"
    for mut, cname, expr in controls:
        r = PP.build_simplified_expression(
            expr,
            f"{cname}_{mut}",
            out_dir=SCRATCH / "neg_builds" / mut,
            cache_dir=neg_cache,
            verdict=False,
            mutation=mut,
        )
        rejected = (not r["ok"]) and r["mut_fired"]
        out[mut] = {
            "case": cname,
            "mut_fired": r["mut_fired"],
            "ok": r["ok"],
            "rejected": rejected,
            "kernel_ok": r.get("kernel", {}).get("ok"),
            "error_excerpt": r.get("kernel", {}).get("error", r.get("error", ""))[:300],
        }
        print(f"NEG {mut:28s}: fired={r['mut_fired']} rejected={rejected}", flush=True)
    return out


def main():
    ensure_harness()
    all_cases = DAB.load_all_cases()
    prio_ref = json.loads((PB / "scalable_pipeline/priority_bench_results.json").read_text())
    unseen_payload = json.loads((HERE / "unseen_prestage_cases.json").read_text())
    unseen_cases = unseen_payload["cases"]

    results = {"target_6": {}, "unseen_6": {}}

    # Target 6 (fresh cold cache per run? Use one fresh cold cache for the suite, recording cold hits/misses)
    for name in TARGET_6:
        expr = all_cases[name]["expr"]
        r = PP.build_simplified_expression(
            expr, name, out_dir=BUILD_ROOT / name, cache_dir=CACHE_DIR, verdict=True,
        )
        assert r["ok"], f"FAILED on {name}: {r}"
        diff = diff_binary(name, Path(r["binary"]), expr)
        bench = bench_binary_core2(name, Path(r["binary"]), expr, r["partition"]["n_stages"])
        # Attach prior baselines from priority_bench_results.json
        ref = prio_ref.get(name, {})
        for nk in ("N2048", "N8192"):
            if nk in ref:
                bench[nk]["old_4in_ns"] = ref[nk].get("old_4in_ns")
                bench[nk]["wide_unsimp_ns"] = ref[nk].get("wide_ns")
                bench[nk]["wide_staged_clang_ns"] = ref[nk].get("wide_staged_clang_ns")
                if ref[nk].get("wide_ns"):
                    bench[nk]["speedup_vs_wide_unsimp"] = round(ref[nk]["wide_ns"] / bench[nk]["prestage_rattle_ns"], 3)
                if ref[nk].get("old_4in_ns"):
                    bench[nk]["speedup_vs_old_4in"] = round(ref[nk]["old_4in_ns"] / bench[nk]["prestage_rattle_ns"], 3)
        results["target_6"][name] = {
            "ok": r["ok"],
            "spec_identical": r["spec_identical"],
            "orig_nodes": r["orig_nodes"],
            "simp_nodes": r["simp_nodes"],
            "node_reduction_x": r["node_reduction_x"],
            "old_4in_stages": ref.get("old_4in_stages"),
            "wide_unsimp_stages": ref.get("wide_stages"),
            "prestage_stages": r["partition"]["n_stages"],
            "simp_path": r["simp_path"],
            "total_wall_sec": r["total_wall_sec"],
            "peak_rss_mb": r["peak_rss_mb"],
            "simplify_stats": r["simplify_stats"],
            "diff": diff,
            "bench": bench,
        }
        print(
            f"TARGET {name:26s}: {r['orig_nodes']}->{r['simp_nodes']} ({r['node_reduction_x']}x), "
            f"st={r['partition']['n_stages']}, wall={r['total_wall_sec']}s, rss={r['peak_rss_mb']}MB, "
            f"N8192={bench['N8192']['prestage_rattle_ns']}ns (vs mono {bench['N8192']['best_mono_ns']}ns = {bench['N8192']['ratio_vs_best_mono']}x)",
            flush=True,
        )

    # Post-freeze unseen 6
    for name, item in unseen_cases.items():
        expr = item["expr"]
        r = PP.build_simplified_expression(
            expr, name, out_dir=BUILD_ROOT / name, cache_dir=CACHE_DIR, verdict=True,
        )
        assert r["ok"], f"FAILED on unseen {name}: {r}"
        diff = diff_binary(name, Path(r["binary"]), expr)
        bench = bench_binary_core2(name, Path(r["binary"]), expr, r["partition"]["n_stages"])
        results["unseen_6"][name] = {
            "family": item["family"],
            "ok": r["ok"],
            "spec_identical": r["spec_identical"],
            "orig_nodes": r["orig_nodes"],
            "simp_nodes": r["simp_nodes"],
            "node_reduction_x": r["node_reduction_x"],
            "prestage_stages": r["partition"]["n_stages"],
            "simp_path": r["simp_path"],
            "total_wall_sec": r["total_wall_sec"],
            "peak_rss_mb": r["peak_rss_mb"],
            "simplify_stats": r["simplify_stats"],
            "diff": diff,
            "bench": bench,
        }
        print(
            f"UNSEEN {name:26s}: {r['orig_nodes']}->{r['simp_nodes']} ({r['node_reduction_x']}x), "
            f"st={r['partition']['n_stages']}, wall={r['total_wall_sec']}s, rss={r['peak_rss_mb']}MB, "
            f"N8192={bench['N8192']['prestage_rattle_ns']}ns (vs mono {bench['N8192']['best_mono_ns']}ns = {bench['N8192']['ratio_vs_best_mono']}x)",
            flush=True,
        )

    neg = run_negative_controls(all_cases, unseen_cases)
    (HERE / "study1_results.json").write_text(json.dumps(results, indent=2))
    (HERE / "negative_controls.json").write_text(json.dumps(neg, indent=2))
    print("STUDY 1 COMPLETE!")


if __name__ == "__main__":
    main()
