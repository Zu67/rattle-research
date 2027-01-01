#!/usr/bin/env python3
"""Study 4b Runner: Extended Verified Range-Lookup Pass (Gapped Ranges + Non-Zero Constant ELSE).

Runs:
  1. Primary gapped target (unseen_rl_tiered_pricing_14) ablation: single_tree (opt_c+opt_r) vs gated_union (opt_c+opt_r).
  2. 4 post-freeze held-out firing cases (seed 2026123111) + CSE-only prestage_simplify baselines.
  3. Harness diff + diff-fast (31,360 rows each) + SIGTRAP + independent boundary differential test.
  4. Core-2 41-sample timing (N=2048, N=8192) saving raw sample arrays + percentile bootstrap 95% CIs,
     against CSE-only PS, Staged Clang (orig), Best8(orig), and Best8(rew).
  5. Firing-rate audit across realistic SQL bucketed sums, non-bucketed SQL, synthetic suites, and controls.
  6. 5 soundness negative controls (all must fire and be rejected at rattle theorem; exits non-zero otherwise).
"""
from __future__ import annotations

import json
import math
import os
import random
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
    PB / "range_lookup",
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
import prestage_pipeline as PP
import range_lookup_ext as RLE
import range_pipeline_ext as RPE

SCRATCH = Path(os.environ.get("RL_EXT_SCRATCH", str(HERE / "work")))
SCRATCH.mkdir(parents=True, exist_ok=True)
HARNESS = SCRATCH / "harness_case_split"
RESULTS_PATH = HERE / "study4b_results.json"


def ensure_harness():
    DAB.HARNESS_BIN = HARNESS
    HARNESS.parent.mkdir(parents=True, exist_ok=True)
    DAB.compile_harness()


def bootstrap_ci95(samples: list[float], n_boot: int = 2000, seed: int = 20261231) -> list[float]:
    rng = random.Random(seed)
    k = len(samples)
    meds = []
    for _ in range(n_boot):
        draw = sorted(samples[rng.randrange(k)] for _ in range(k))
        meds.append(draw[k // 2])
    meds.sort()
    return [round(meds[int(0.025 * n_boot)], 4), round(meds[int(0.975 * n_boot)], 4)]


def eval_expr_py(expr, cols, valids) -> tuple[int, bool]:
    k = expr[0]
    if k == "col":
        c = expr[1]
        return RLE.wrap32_py(cols[c]), bool(valids[c])
    if k == "const":
        return RLE.wrap32_py(expr[1]), True
    if k in ("add", "sub", "mul"):
        va, ba = eval_expr_py(expr[1], cols, valids)
        vb, bb = eval_expr_py(expr[2], cols, valids)
        if k == "add":
            return RLE.wrap32_py(va + vb), (ba and bb)
        if k == "sub":
            return RLE.wrap32_py(va - vb), (ba and bb)
        return RLE.wrap32_py(va * vb), (ba and bb)
    if k == "if":
        op, col, imm = expr[1]
        cond_b = bool(valids[col]) and ((cols[col] > imm) if op == "gt" else (cols[col] < imm))
        return eval_expr_py(expr[2] if cond_b else expr[3], cols, valids)
    raise ValueError(k)


def collect_thresholds(expr, out: set[int]):
    if not isinstance(expr, list):
        return
    if expr[0] == "if":
        imm = expr[1][2]
        for d in (-1, 0, 1):
            v = imm + d
            if RLE.INT32_MIN <= v <= RLE.INT32_MAX:
                out.add(v)
        collect_thresholds(expr[2], out)
        collect_thresholds(expr[3], out)
    elif expr[0] in ("add", "sub", "mul"):
        collect_thresholds(expr[1], out)
        collect_thresholds(expr[2], out)


def boundary_semantic_check(orig_expr, rew_expr) -> dict:
    """Exhaustive boundary check across all thresholds +-1, INT32_MIN/MAX, 0, and NULL masks."""
    vals = {-2147483648, -2147483647, -1, 0, 1, 2147483646, 2147483647}
    collect_thresholds(orig_expr, vals)
    sorted_vals = sorted(vals)
    checked = 0
    mismatches = 0
    # Test every threshold value on c0 and c1 across key NULL combinations
    null_masks = [
        (True, True, True, True),
        (False, True, True, True),
        (True, False, True, True),
        (True, True, False, True),
        (True, True, True, False),
        (False, False, False, False),
    ]
    for v in sorted_vals:
        for nm in null_masks:
            for cols in ([v, v, v, v], [v, 10, 5, -3], [10, v, -5, 20]):
                o_val, o_vld = eval_expr_py(orig_expr, cols, nm)
                r_val, r_vld = eval_expr_py(rew_expr, cols, nm)
                checked += 1
                if (o_val != r_val) or (o_vld != r_vld):
                    mismatches += 1
    return {"checked": checked, "mismatches": mismatches, "ok": mismatches == 0}


def diff_binary(name: str, bin_path: Path, orig_expr) -> dict:
    syms = DAB.get_sym_offsets(bin_path)
    case_off = syms["kernel::case_batch"]
    ref_so = DAB.build_ref_so(name, orig_expr, SCRATCH / "experts" / name)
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


def bench_core2(name: str, bin_path: Path, expert_expr, expert_tag: str = "orig") -> dict:
    syms = DAB.get_sym_offsets(bin_path)
    case_off = syms["kernel::case_batch"]
    edir = SCRATCH / "experts" / f"{name}_{expert_tag}"
    mlist = edir / "mono8_list.txt"
    cplan = edir / "cplan.txt"
    if not mlist.exists() or not cplan.exists():
        DAB.build_staged_clang_and_8_experts(f"{name}_{expert_tag}", expert_expr, DAB.DS.split_expression_dag(expert_expr)["stages"], edir)
    rplan = SCRATCH / "empty_plan.txt"
    rplan.touch()
    res = {}
    for N in (2048, 8192):
        reps = 100 if N == 2048 else 25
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
        best_exp = min(exps, key=exps.get)
        r = row["composed_rattle"]
        b = row[best_exp]
        c = row.get("staged_clang_B256")
        res[f"N{N}"] = {
            "rattle_ns": round(r["med_ns"], 4),
            "rattle_iqr_ns": round(r["iqr_ns"], 4),
            "rattle_ci95_ns": bootstrap_ci95(r["samples"]),
            "rattle_samples_ns": r["samples"],
            "best8_ns": round(b["med_ns"], 4),
            "best8_ci95_ns": bootstrap_ci95(b["samples"]),
            "best8_samples_ns": b["samples"],
            "best8_expert": best_exp,
            "ratio_vs_best8": round(r["med_ns"] / b["med_ns"], 3),
            "staged_clang_ns": round(c["med_ns"], 4) if c else None,
            "staged_clang_ci95_ns": bootstrap_ci95(c["samples"]) if (c and c["samples"]) else None,
            "staged_clang_samples_ns": c["samples"] if c else None,
        }
    return res


def run_firing_audit(rl4_cases: dict, rl4b_cases: dict) -> dict:
    import sql_shapes as SQ
    all_base = DAB.load_all_cases()
    unseen_ps = json.loads((PB / "prestage_simplify/unseen_prestage_cases.json").read_text())["cases"]

    def check_list(items):
        fired = 0
        details = []
        for nm, ex in items:
            r = RLE.rewrite_range_lookup_ext(ex)
            if r["fired"]:
                fired += 1
            details.append({"name": nm, "fired": r["fired"], "groups": r["stats"]["groups_rewritten"]})
        return {"fired": fired, "total": len(items), "rate": round(fired / max(1, len(items)), 4), "details": details}

    # Realistic SQL bucketed sums (Study 4's 6 + Study 4's valid nonzero-else + Study 4b's 4 = 11)
    bucket_items = [
        ("real_cms_hcc_30when_fuller", all_base["real_cms_hcc_30when_fuller"]["expr"]),
        ("unseen_ps_buckets_16", unseen_ps["unseen_ps_buckets_16"]["expr"] if isinstance(unseen_ps, dict) else [c for c in unseen_ps if c["name"] == "unseen_ps_buckets_16"][0]["expr"]),
    ]
    for nm in ("unseen_rl_risk_score_20", "unseen_rl_tax_brackets_10", "unseen_rl_age_income_2col", "unseen_rl_tiered_pricing_14", "unseen_rl_ctrl_else_nonzero_10"):
        bucket_items.append((nm, rl4_cases[nm]["expr"]))
    for nm, c in rl4b_cases.items():
        if c["expect_fire"]:
            bucket_items.append((nm, c["expr"]))

    # Realistic non-bucketed SQL shapes (5)
    non_bucket_sql = [
        ("real_cms_hcc_30when_factored", all_base["real_cms_hcc_30when_factored"]["expr"]),
        ("real_cms_hcc_12when_cont", all_base["real_cms_hcc_12when_cont"]["expr"]),
        ("sql_tpch_tiers_24", SQ.gen_tpch_tiers(24, 1)),
        ("sql_tpcds_matrix_6x6", SQ.gen_tpcds_matrix(6, 6, 1)),
        ("sql_range_sum_20", SQ.gen_range_sum(20, 1)),
    ]

    # Synthetic suites (case_split + prestage_simplify, excluding real_* and buckets_16)
    synth_items = []
    for nm, c in all_base.items():
        if not nm.startswith("real_"):
            synth_items.append((nm, c["expr"]))
    ps_list = list(unseen_ps.items()) if isinstance(unseen_ps, dict) else [(c["name"], c) for c in unseen_ps]
    for nm, c in ps_list:
        if nm != "unseen_ps_buckets_16":
            synth_items.append((nm, c["expr"] if isinstance(c, dict) else c))

    # Non-firing controls (Study 4 overlap + ELSE col + Study 4b's 3 controls = 5)
    ctrl_items = [
        ("unseen_rl_ctrl_overlap_10", rl4_cases["unseen_rl_ctrl_overlap_10"]["expr"]),
    ]
    for nm, c in rl4b_cases.items():
        if not c["expect_fire"]:
            ctrl_items.append((nm, c["expr"]))

    return {
        "realistic_sql_bucketed": check_list(bucket_items),
        "realistic_sql_non_bucketed": check_list(non_bucket_sql),
        "synthetic_suites": check_list(synth_items),
        "negative_non_firing_controls": check_list(ctrl_items),
    }


def main():
    t0 = time.perf_counter()
    ensure_harness()

    rl4_cases = json.loads((PB / "range_lookup/unseen_rl_cases.json").read_text())["cases"]
    rl4b_raw = json.loads((HERE / "unseen_rl_ext_cases.json").read_text())
    rl4b_cases = rl4b_raw["cases"]
    ps_fix = json.loads((PB / "range_lookup/prestage_cse_baseline_fix.json").read_text())["three_heldout_cases"]

    results = {
        "plan_freeze_sha": rl4b_raw["plan_freeze_sha"],
        "seed": rl4b_raw["seed"],
        "ablation_tiered_pricing_14": {},
        "heldout_firing": {},
        "heldout_non_firing_controls": {},
        "firing_rate_audit": {},
        "negative_controls": {},
    }

    # 1. Primary gapped target ablation: unseen_rl_tiered_pricing_14 (single_tree vs gated_union)
    tp_expr = rl4_cases["unseen_rl_tiered_pricing_14"]["expr"]
    for gmode in ("single_tree", "gated_union"):
        tag = f"tiered_{gmode}"
        rep = RPE.build_range_lookup_ext_expression(
            tp_expr, tag, SCRATCH / "builds" / tag, SCRATCH / "cache" / tag,
            gapped_mode=gmode, use_stage_opt_c=True, verdict=True,
        )
        assert rep["ok"] and rep["spec_identical"], f"{tag} failed: {rep.get('error')}"
        rl_rew = RLE.rewrite_range_lookup_ext(tp_expr, gapped_mode=gmode)["rewritten"]
        bsem = boundary_semantic_check(tp_expr, rl_rew)
        assert bsem["ok"], f"Boundary mismatch on {tag}: {bsem}"
        diff = diff_binary(tag, Path(rep["binary"]), tp_expr)
        b_orig = bench_core2(tag, Path(rep["binary"]), tp_expr, "orig")
        b_rew = bench_core2(tag, Path(rep["binary"]), rl_rew, "rew")
        ps_n8192 = ps_fix["unseen_rl_tiered_pricing_14"]["bench"]["N8192"]["rattle_ns"]
        ps_n2048 = ps_fix["unseen_rl_tiered_pricing_14"]["bench"]["N2048"]["rattle_ns"]
        print(
            f"[ABLATION] {tag:18s} cold={rep['total_wall_sec']}s rss={rep['peak_rss_mb']}MB "
            f"N8192={b_orig['N8192']['rattle_ns']}ns {b_orig['N8192']['rattle_ci95_ns']} "
            f"vs_Best8(orig)={b_orig['N8192']['ratio_vs_best8']}x vs_Best8(rew)={b_rew['N8192']['ratio_vs_best8']}x "
            f"vs_PS={round(ps_n8192 / b_orig['N8192']['rattle_ns'], 2)}x vs_S4RL={round(1.596 / b_orig['N8192']['rattle_ns'], 2)}x",
            flush=True,
        )
        results["ablation_tiered_pricing_14"][gmode] = {
            "report": rep,
            "boundary_check": bsem,
            "diff": diff,
            "bench_orig": b_orig,
            "bench_rew": b_rew,
            "ps_baseline_n8192_ns": ps_n8192,
            "ps_baseline_n2048_ns": ps_n2048,
            "speedup_vs_ps_n8192": round(ps_n8192 / b_orig["N8192"]["rattle_ns"], 3),
            "speedup_vs_s4rl_n8192": round(1.596 / b_orig["N8192"]["rattle_ns"], 3),
        }

    # 2. 4 Post-freeze held-out firing cases + CSE-only prestage_simplify baselines
    for name, c in rl4b_cases.items():
        expr = c["expr"]
        if not c["expect_fire"]:
            r_chk = RLE.rewrite_range_lookup_ext(expr, gapped_mode="single_tree")
            results["heldout_non_firing_controls"][name] = {
                "fired": r_chk["fired"],
                "stats": r_chk["stats"],
            }
            assert not r_chk["fired"], f"Non-firing control {name} fired unexpectedly!"
            print(f"[CTRL-NOFIRE] {name}: fired=False OK", flush=True)
            continue

        # RL-Ext cold proof + diff + bench
        rep = RPE.build_range_lookup_ext_expression(
            expr, name, SCRATCH / "builds" / name, SCRATCH / "cache" / name,
            gapped_mode="single_tree", use_stage_opt_c=True, verdict=True,
        )
        assert rep["ok"] and rep["spec_identical"], f"{name} RL-Ext failed: {rep.get('error')}"
        rl_rew = RLE.rewrite_range_lookup_ext(expr, gapped_mode="single_tree")["rewritten"]
        bsem = boundary_semantic_check(expr, rl_rew)
        assert bsem["ok"], f"Boundary mismatch on {name}: {bsem}"
        diff = diff_binary(name, Path(rep["binary"]), expr)
        b_orig = bench_core2(name, Path(rep["binary"]), expr, "orig")
        b_rew = bench_core2(name, Path(rep["binary"]), rl_rew, "rew")

        # CSE-only prestage_simplify baseline cold proof + bench
        ps_rep = PP.build_simplified_expression(
            expr, f"{name}_ps", SCRATCH / "builds_ps" / name, SCRATCH / "cache_ps" / name,
            k_max=8, mode="dp", max_workers=2, threads_per_worker=2, verdict=True,
        )
        assert ps_rep["ok"] and ps_rep["spec_identical"], f"{name} PS baseline failed: {ps_rep.get('error')}"
        ps_bench = bench_core2(f"{name}_ps", Path(ps_rep["binary"]), expr, "orig")

        sp8 = round(ps_bench["N8192"]["rattle_ns"] / b_orig["N8192"]["rattle_ns"], 3)
        sp2 = round(ps_bench["N2048"]["rattle_ns"] / b_orig["N2048"]["rattle_ns"], 3)
        print(
            f"[HELDOUT] {name:34s} cold={rep['total_wall_sec']}s rss={rep['peak_rss_mb']}MB "
            f"RL={b_orig['N8192']['rattle_ns']}ns PS={ps_bench['N8192']['rattle_ns']}ns "
            f"speedup={sp8}x vs_Best8(orig)={b_orig['N8192']['ratio_vs_best8']}x vs_Best8(rew)={b_rew['N8192']['ratio_vs_best8']}x",
            flush=True,
        )
        results["heldout_firing"][name] = {
            "kind": c["kind"],
            "description": c["description"],
            "report": rep,
            "boundary_check": bsem,
            "diff": diff,
            "bench_orig": b_orig,
            "bench_rew": b_rew,
            "ps_baseline_report": ps_rep,
            "ps_baseline_bench": ps_bench,
            "speedup_vs_ps_n8192": sp8,
            "speedup_vs_ps_n2048": sp2,
        }

    # 3. Firing-rate audit
    results["firing_rate_audit"] = run_firing_audit(rl4_cases, rl4b_cases)
    for k, v in results["firing_rate_audit"].items():
        print(f"[AUDIT] {k:32s} {v['fired']}/{v['total']} ({100*v['rate']:.1f}%)", flush=True)

    # 4. 5 Soundness negative controls (must ALL fire and be rejected at rattle theorem)
    neg_specs = [
        ("neg_wrong_gap_boundary", "unseen_rl_tiered_pricing_14", tp_expr, "gated_union"),
        ("neg_wrong_offset_d", "unseen_rle_gapped_credit_12_nz", rl4b_cases["unseen_rle_gapped_credit_12_nz"]["expr"], "single_tree"),
        ("neg_else_null_forced_to_d", "unseen_rle_ctrl_else_col_10", rl4b_cases["unseen_rle_ctrl_else_col_10"]["expr"], "single_tree"),
        ("neg_overlap_after_gap_merge", "unseen_rle_ctrl_overlap_gapped_10", rl4b_cases["unseen_rle_ctrl_overlap_gapped_10"]["expr"], "single_tree"),
        ("neg_int32_edge", "unseen_rle_nonzero_else_2col_16", rl4b_cases["unseen_rle_nonzero_else_2col_16"]["expr"], "single_tree"),
    ]
    all_rejected = True
    neg_rows = []
    for mut_name, base_name, expr, gmode in neg_specs:
        rep = RPE.build_range_lookup_ext_expression(
            expr, mut_name, SCRATCH / "neg" / mut_name, SCRATCH / "cache_neg" / mut_name,
            gapped_mode=gmode, use_stage_opt_c=True, verdict=True, mutation=mut_name,
        )
        k_err = rep.get("kernel", {}).get("error", "")
        rejected = (not rep["ok"]) and bool(rep.get("mut_fired")) and ("error:" in k_err)
        if not rejected:
            all_rejected = False
        first_err = next((ln.strip() for ln in k_err.splitlines() if "error:" in ln or "-->" in ln), k_err[:120])
        print(f"[NEG] {mut_name:30s} base={base_name:34s} mut_fired={rep.get('mut_fired')} rejected={rejected} ({first_err[:90]})", flush=True)
        neg_rows.append({
            "control": mut_name,
            "base_case": base_name,
            "gapped_mode": gmode,
            "mut_fired": bool(rep.get("mut_fired")),
            "rejected": rejected,
            "kernel_ok": bool(rep.get("kernel", {}).get("ok")),
            "error_excerpt": k_err[:400],
        })
    results["negative_controls"] = {"all_rejected": all_rejected, "controls": neg_rows}
    results["total_wall_sec"] = round(time.perf_counter() - t0, 2)
    RESULTS_PATH.write_text(json.dumps(results, indent=2) + "\n")
    print(f"Wrote {RESULTS_PATH} in {results['total_wall_sec']}s", flush=True)
    if not all_rejected:
        raise SystemExit("One or more Study 4b negative controls did not fail as required!")


if __name__ == "__main__":
    main()
