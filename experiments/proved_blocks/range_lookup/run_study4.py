#!/usr/bin/env python3
"""Study 4 Driver: Verified Range-Lookup & Bucket-Dispatch Pass.

Runs:
  1. Firing-rate audit across realistic SQL bucketed-sum shapes vs synthetic suites.
  2. Primary targets (4 in-repo CMS-HCC & bucket cases) + post-freeze held-out suite
     (seed 2026123107: 4 realistic firing shapes + 3 non-firing controls).
     - Cold & warm proof wall time and peak RSS (labeled separately)
     - Spec identity against unmodified original whole-expression specs.antt
     - Differential tests (31,360 rows + SIGTRAP) on every proved ELF
     - Core-2 (taskset -c 2) 41-sample benchmarks at N=2048 and N=8192 with 95% CIs:
       RL-Rattle vs Prestage-Rattle vs Best-of-8 Mono C (original AND rewritten expr) vs Staged Clang
  3. 5 Soundness Negative Controls (all 5 must be rejected at rattle theorem):
     - neg_overlapping_range
     - neg_wrong_table_entry
     - neg_off_by_one_boundary
     - neg_null_mishandling
     - neg_wrong_else
"""
from __future__ import annotations

import json
import math
import random
import os
import re
import shutil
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
    PB / "prestage_simplify",
    PB / "scalable_pipeline",
    PB / "case_split",
    PB / "staged_composition",
    PB / "joint_partitioner",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import diff_and_bench as DAB
import gen_unseen as GU
import prestage_pipeline as PP
import range_lookup as RL
import range_pipeline as RP

SCRATCH = Path(os.environ.get("RANGE_LOOKUP_SCRATCH", str(HERE / "work")))
EXPROOT = SCRATCH / "experts"
HARNESS = SCRATCH / "harness_case_split"
RESULTS_PATH = HERE / "study4_results.json"


def ensure_harness():
    DAB.HARNESS_BIN = HARNESS
    HARNESS.parent.mkdir(parents=True, exist_ok=True)
    if not HARNESS.exists():
        DAB.compile_harness()


def ci95_from_iqr(med: float, iqr: float, n: int = 41) -> list[float]:
    se = 1.2533 * (iqr / 1.349) / math.sqrt(n)
    half = 1.96 * se
    return [round(med - half, 4), round(med + half, 4)]


def ci95_bootstrap(samples: list[float], n_boot: int = 2000, seed: int = 20261231) -> list[float]:
    rng = random.Random(seed)
    k = len(samples)
    meds = []
    for _ in range(n_boot):
        draw = sorted(samples[rng.randrange(k)] for _ in range(k))
        meds.append(draw[k // 2])
    meds.sort()
    return [round(meds[int(0.025 * n_boot)], 4), round(meds[int(0.975 * n_boot)], 4)]


def diff_binary(name: str, bin_path: Path, orig_expr) -> dict:
    syms = DAB.get_sym_offsets(bin_path)
    case_off = syms["kernel::case_batch"]
    ref_so = DAB.build_ref_so(name, orig_expr, EXPROOT / f"{name}_orig")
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


def bench_against_expr(name: str, bin_path: Path, expr, tag: str, n_stages: int) -> dict:
    syms = DAB.get_sym_offsets(bin_path)
    case_off = syms["kernel::case_batch"]
    edir = EXPROOT / f"{name}_{tag}"
    mlist = edir / "mono8_list.txt"
    cplan = edir / "cplan.txt"
    if not mlist.exists() or not cplan.exists():
        DAB.build_staged_clang_and_8_experts(f"{name}_{tag}", expr, DAB.DS.split_expression_dag(expr)["stages"], edir)
    rplan = SCRATCH / "empty_plan_rl.txt"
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
            mb = re.search(r"side=(\S+) med_ns=([0-9.]+) iqr_ns=([0-9.]+)(?: samples=([0-9.,]+))?", line)
            if mb:
                samps = [float(x) for x in mb.group(4).split(",")] if mb.group(4) else []
                row[mb.group(1)] = {"med_ns": float(mb.group(2)), "iqr_ns": float(mb.group(3)), "samples": samps}
        exps = {k: v["med_ns"] for k, v in row.items() if k.startswith("exp_")}
        best_exp_name = min(exps, key=exps.get)
        best_exp_ns = exps[best_exp_name]
        best_exp_iqr = row[best_exp_name]["iqr_ns"]
        best_exp_samps = row[best_exp_name]["samples"]
        r_ns = row["composed_rattle"]["med_ns"]
        r_iqr = row["composed_rattle"]["iqr_ns"]
        r_samps = row["composed_rattle"]["samples"]
        c_staged = row.get("staged_clang_B256") or row.get("composed_clang")
        res[f"N{N}"] = {
            "rattle_ns": round(r_ns, 4),
            "rattle_iqr_ns": round(r_iqr, 4),
            "rattle_ci95_ns": ci95_bootstrap(r_samps) if r_samps else ci95_from_iqr(r_ns, r_iqr),
            "rattle_samples_ns": r_samps,
            "best8_ns": round(best_exp_ns, 4),
            "best8_iqr_ns": round(best_exp_iqr, 4),
            "best8_ci95_ns": ci95_bootstrap(best_exp_samps) if best_exp_samps else ci95_from_iqr(best_exp_ns, best_exp_iqr),
            "best8_samples_ns": best_exp_samps,
            "best8_expert": best_exp_name,
            "ratio_vs_best8": round(r_ns / best_exp_ns, 3),
            "staged_clang_ns": round(c_staged["med_ns"], 4) if c_staged else None,
            "staged_clang_ci95_ns": (ci95_bootstrap(c_staged["samples"]) if c_staged["samples"] else ci95_from_iqr(c_staged["med_ns"], c_staged["iqr_ns"])) if c_staged else None,
            "staged_clang_samples_ns": c_staged["samples"] if c_staged else None,
        }
    return res


def run_firing_rate_audit(unseen_rl: dict) -> dict:
    """Report how often range_lookup fires on realistic SQL bucketed-sum shapes vs synthetic suites."""
    import sql_shapes as SS
    all_cases = DAB.load_all_cases()
    upc = json.loads((PB / "prestage_simplify/unseen_prestage_cases.json").read_text())["cases"]

    buckets = {
        "realistic_bucketed_sums": [],
        "realistic_other_sql": [],
        "synthetic_suites": [],
        "negative_nonfiring_controls": [],
    }

    # Realistic bucketed sums
    buckets["realistic_bucketed_sums"].append(("real_cms_hcc_30when_fuller", GU.make_cms_hcc_30when_fuller()))
    buckets["realistic_bucketed_sums"].append(("unseen_ps_buckets_16", upc["unseen_ps_buckets_16"]["expr"]))
    for k, v in unseen_rl.items():
        if v["expect_fire"]:
            buckets["realistic_bucketed_sums"].append((k, v["expr"]))
        else:
            buckets["negative_nonfiring_controls"].append((k, v["expr"]))

    # Realistic non-bucketed SQL shapes (ladders, matrices, factored CMS-HCC)
    for k in ("real_cms_hcc_30when_factored", "real_cms_hcc_12when_cont"):
        if k in all_cases:
            buckets["realistic_other_sql"].append((k, all_cases[k]["expr"]))
    for k, expr in SS.get_heldout_suite(2026123105):
        if k != "unseen_cms_hcc_30":
            buckets["realistic_other_sql"].append((k, expr))

    # Synthetic suites (case_split + prestage_simplify non-bucketed)
    for k, v in all_cases.items():
        if k not in ("real_cms_hcc_30when_fuller", "real_cms_hcc_30when_factored", "real_cms_hcc_12when_cont"):
            buckets["synthetic_suites"].append((k, v["expr"]))
    for k, v in upc.items():
        if k != "unseen_ps_buckets_16":
            buckets["synthetic_suites"].append((k, v["expr"]))

    summary = {}
    for bname, items in buckets.items():
        fired_names = []
        details = []
        for cname, expr in items:
            r = RL.rewrite_range_lookup(expr)
            if r["fired"]:
                fired_names.append(cname)
            details.append({
                "name": cname,
                "fired": r["fired"],
                "groups": r["stats"]["groups_rewritten"],
                "terms": r["stats"]["terms_rewritten"],
                "orig_nodes": r["orig_nodes"],
                "rew_nodes": r["rewritten_nodes"],
            })
        summary[bname] = {
            "total": len(items),
            "fired": len(fired_names),
            "rate": round(len(fired_names) / max(1, len(items)), 4),
            "fired_names": fired_names,
            "details": details,
        }
    return summary


def run_negative_controls(unseen_rl: dict, upc: dict) -> dict:
    """Run all 5 required soundness negative controls; all 5 must be rejected at rattle theorem."""
    controls = [
        ("neg_overlapping_range", "unseen_rl_ctrl_overlap_10", unseen_rl["unseen_rl_ctrl_overlap_10"]["expr"]),
        ("neg_wrong_table_entry", "unseen_ps_buckets_16", upc["unseen_ps_buckets_16"]["expr"]),
        ("neg_off_by_one_boundary", "unseen_ps_buckets_16", upc["unseen_ps_buckets_16"]["expr"]),
        ("neg_null_mishandling", "unseen_ps_buckets_16", upc["unseen_ps_buckets_16"]["expr"]),
        ("neg_wrong_else", "unseen_rl_ctrl_else_nonzero_10", unseen_rl["unseen_rl_ctrl_else_nonzero_10"]["expr"]),
    ]
    out = {}
    neg_cache = SCRATCH / "neg_cache"
    shutil.rmtree(neg_cache, ignore_errors=True)
    for mut, cname, expr in controls:
        bdir = SCRATCH / "neg_builds" / mut
        shutil.rmtree(bdir, ignore_errors=True)
        r = RP.build_range_lookup_expression(
            expr, name=f"{cname}_{mut}", out_dir=bdir, cache_dir=neg_cache,
            verdict=False, mutation=mut,
        )
        kinfo = r.get("kernel", {})
        failed_stage = kinfo.get("failed_stage")
        rejected = (not r["ok"]) and bool(r.get("mut_fired"))
        out[mut] = {
            "case": cname,
            "mut_fired": bool(r.get("mut_fired")),
            "ok": r["ok"],
            "rejected": rejected,
            "kernel_ok": kinfo.get("ok"),
            "failed_stage": failed_stage,
            "error_excerpt": (kinfo.get("error") or r.get("error") or "")[:350],
        }
        print(f"NEG {mut:26s}: fired={r.get('mut_fired')} rejected={rejected} failed_stage={failed_stage}", flush=True)
    all_rej = all(v["rejected"] for v in out.values())
    return {"all_rejected": all_rej, "controls": out}


def evaluate_case(name: str, expr, group: str, expect_fire: bool) -> dict:
    print(f"\n=== [{group}] {name} (expect_fire={expect_fire}) ===", flush=True)
    rl_preview = RL.rewrite_range_lookup(expr)
    assert rl_preview["fired"] == expect_fire, f"{name}: expected fired={expect_fire}, got {rl_preview['fired']}"

    if not expect_fire and group == "heldout_ctrl":
        return {
            "group": group,
            "expect_fire": False,
            "rl_fired": False,
            "rl_stats": rl_preview["stats"],
            "orig_nodes": rl_preview["orig_nodes"],
            "rl_nodes": rl_preview["rewritten_nodes"],
        }

    # 1. Cold Range-Lookup build (dedicated empty cache per case for true cold wall & RSS!)
    cold_cache = SCRATCH / "caches_cold" / name
    shutil.rmtree(cold_cache, ignore_errors=True)
    rl_dir = SCRATCH / "builds_rl" / name
    shutil.rmtree(rl_dir, ignore_errors=True)

    r_cold = RP.build_range_lookup_expression(expr, name=name, out_dir=rl_dir, cache_dir=cold_cache, verdict=True)
    assert r_cold["ok"], f"RL cold proof failed on {name}: {r_cold.get('kernel', {}).get('error', r_cold.get('error'))}"

    # 2. Warm Range-Lookup build (reusing populated cold_cache)
    rl_warm_dir = SCRATCH / "builds_rl_warm" / name
    shutil.rmtree(rl_warm_dir, ignore_errors=True)
    r_warm = RP.build_range_lookup_expression(expr, name=name, out_dir=rl_warm_dir, cache_dir=cold_cache, verdict=True)
    assert r_warm["ok"], f"RL warm proof failed on {name}"

    # 3. Differential test on extracted RL ELF against ORIGINAL expression
    diff_res = diff_binary(name, Path(r_cold["binary"]), expr)

    # 4. Benchmark RL ELF against ORIGINAL mono8 + staged Clang
    rl_stages = r_cold["partition"]["n_stages"]
    bench_orig = bench_against_expr(name, Path(r_cold["binary"]), expr, "orig", rl_stages)

    # 5. If RL fired: also benchmark against REWRITTEN mono8 (fairness) AND build Prestage-only baseline!
    bench_rew = None
    prestage_info = None
    if r_cold["rl_fired"]:
        bench_rew = bench_against_expr(name, Path(r_cold["binary"]), rl_preview["rewritten"], "rew", rl_stages)

        ps_cache = SCRATCH / "caches_ps" / name
        shutil.rmtree(ps_cache, ignore_errors=True)
        ps_dir = SCRATCH / "builds_ps" / name
        shutil.rmtree(ps_dir, ignore_errors=True)
        r_ps = PP.build_simplified_expression(expr, name=f"{name}_ps", out_dir=ps_dir, cache_dir=ps_cache, verdict=True)
        baseline_mode = "prestage_simplify"
        if not r_ps["ok"]:
            # Fallback to unmodified wide-stage scalable_pipeline when prestage_simplify's simp_k hits K<4 CSE sharing
            baseline_mode = "wide_unsimp"
            shutil.rmtree(ps_dir, ignore_errors=True)
            shutil.rmtree(ps_cache, ignore_errors=True)
            r_ps = RP.build_range_lookup_expression(
                expr, name=f"{name}_wide", out_dir=ps_dir, cache_dir=ps_cache, verdict=True, mutation="disable_rl_noop"
            )
        assert r_ps["ok"], f"Baseline failed on {name}: {r_ps.get('error')}"
        ps_bench = bench_against_expr(name, Path(r_ps["binary"]), expr, "orig", r_ps["partition"]["n_stages"])
        prestage_info = {
            "ok": r_ps["ok"],
            "baseline_mode": baseline_mode,
            "simp_nodes": r_ps.get("simp_nodes", r_ps.get("orig_nodes")),
            "n_stages": r_ps["partition"]["n_stages"],
            "cold_wall_s": r_ps["total_wall_sec"],
            "peak_rss_mb": r_ps["peak_rss_mb"],
            "bench": ps_bench,
        }

    out = {
        "group": group,
        "expect_fire": expect_fire,
        "rl_fired": r_cold["rl_fired"],
        "rl_stats": r_cold["rl_stats"],
        "ok": r_cold["ok"],
        "spec_identical": r_cold["spec_identical"],
        "orig_nodes": r_cold["orig_nodes"],
        "rl_nodes": r_cold["rl_nodes"],
        "n_stages": rl_stages,
        "simp_path": r_cold.get("simp_path"),
        "cold_wall_s": r_cold["total_wall_sec"],
        "warm_wall_s": r_warm["total_wall_sec"],
        "peak_rss_mb": r_cold["peak_rss_mb"],
        "kernel_sec": r_cold["kernel"]["total_sec"],
        "run_rc": r_cold["kernel"]["run_rc"],
        "diff": diff_res,
        "bench_vs_orig": bench_orig,
        "bench_vs_rew": bench_rew,
        "prestage_baseline": prestage_info,
    }

    # Print compact summary line
    n8_rl = bench_orig["N8192"]["rattle_ns"]
    n8_b8o = bench_orig["N8192"]["best8_ns"]
    n8_b8r = bench_rew["N8192"]["best8_ns"] if bench_rew else n8_b8o
    n8_ps = prestage_info["bench"]["N8192"]["rattle_ns"] if prestage_info else n8_rl
    sp = round(n8_ps / n8_rl, 2)
    print(
        f"DONE {name}: stages={rl_stages} cold={r_cold['total_wall_sec']}s warm={r_warm['total_wall_sec']}s rss={r_cold['peak_rss_mb']}MB | "
        f"N8192: RL={n8_rl}ns vs PS={n8_ps}ns ({sp}x) | vs Best8(orig)={n8_b8o}ns ({round(n8_rl/n8_b8o,2)}x) | vs Best8(rew)={n8_b8r}ns ({round(n8_rl/n8_b8r,2)}x) | diff={diff_res['rows']}r SIGTRAP={diff_res['stack_trap_sigtrap']}",
        flush=True,
    )
    return out


def main():
    ensure_harness()
    all_cases = DAB.load_all_cases()
    upc = json.loads((PB / "prestage_simplify/unseen_prestage_cases.json").read_text())["cases"]
    unseen_rl_payload = json.loads((HERE / "unseen_rl_cases.json").read_text())
    unseen_rl = unseen_rl_payload["cases"]

    if RESULTS_PATH.exists():
        results = json.loads(RESULTS_PATH.read_text())
    else:
        results = {
            "seed": unseen_rl_payload["seed"],
            "plan_freeze_sha": unseen_rl_payload["plan_freeze_sha"],
            "firing_rate_audit": {},
            "targets": {},
            "heldout": {},
            "negative_controls": {},
        }

    print("=== Part 1: Firing-Rate Audit ===", flush=True)
    results["firing_rate_audit"] = run_firing_rate_audit(unseen_rl)
    for bname, s in results["firing_rate_audit"].items():
        print(f"  {bname:30s}: {s['fired']}/{s['total']} ({s['rate']*100:.1f}%)", flush=True)
    RESULTS_PATH.write_text(json.dumps(results, indent=2))

    print("\n=== Part 2: Primary Targets (4 in-repo expressions) ===", flush=True)
    target_list = [
        ("real_cms_hcc_30when_fuller", GU.make_cms_hcc_30when_fuller(), True),
        ("unseen_ps_buckets_16", upc["unseen_ps_buckets_16"]["expr"], True),
        ("real_cms_hcc_30when_factored", all_cases["real_cms_hcc_30when_factored"]["expr"], False),
        ("real_cms_hcc_12when_cont", all_cases["real_cms_hcc_12when_cont"]["expr"], False),
    ]
    for name, expr, exp_fire in target_list:
        if name in results.get("targets", {}) and results["targets"][name].get("ok"):
            print(f"SKIP already-completed target {name}", flush=True)
            continue
        results["targets"][name] = evaluate_case(name, expr, "target", exp_fire)
        RESULTS_PATH.write_text(json.dumps(results, indent=2))

    print("\n=== Part 3: Post-Freeze Held-Out Suite (seed 2026123107) ===", flush=True)
    for name, entry in unseen_rl.items():
        if name in results.get("heldout", {}) and (results["heldout"][name].get("ok") or not entry["expect_fire"]):
            print(f"SKIP already-completed heldout {name}", flush=True)
            continue
        grp = "heldout_fire" if entry["expect_fire"] else "heldout_ctrl"
        results["heldout"][name] = evaluate_case(name, entry["expr"], grp, entry["expect_fire"])
        RESULTS_PATH.write_text(json.dumps(results, indent=2))

    print("\n=== Part 4: 5 Soundness Negative Controls ===", flush=True)
    results["negative_controls"] = run_negative_controls(unseen_rl, upc)
    RESULTS_PATH.write_text(json.dumps(results, indent=2))
    if not results["negative_controls"]["all_rejected"]:
        raise SystemExit("ERROR: One or more soundness negative controls were NOT rejected!")

    print("\nALL STUDY 4 CHECKS PASSED!", flush=True)


if __name__ == "__main__":
    main()
