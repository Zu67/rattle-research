#!/usr/bin/env python3
"""Study 3 Driver: Joint Proof-Cost & Runtime DAG Partitioner.

Phases:
  1. calibrate: Collect cold proof wall time, peak RSS, and Core-2 41-sample timings on 6 realistic
     SQL-style CASE training shapes across multiple step caps, fit JointCostModel, and compute LOO-CV.
  2. heldout: Evaluate on 4 post-freeze held-out SQL shapes (seed=2026123105):
     - Baseline runtime-only partitioner (dp, max_stage_steps=250, k_max=8)
     - Joint partitioner Pareto frontier (all distinct non-dominated operating points, up to 5 per shape)
     - Budget-constrained selection (budget_proof_s = 0.65 * baseline_est_proof_s)
     Every reported operating point is proved cold via released rattle verdict, differentially tested
     (31,360 rows + SIGTRAP), and benchmarked on taskset -c 2 (41 samples, N=2048 & N=8192).
  3. neg: Negative control — tamper a stage spec in a joint-partitioned kernel and verify theorem rejects it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (
    HERE,
    PB / "scalable_pipeline",
    PB / "prestage_simplify",
    PB / "case_split",
    PB / "staged_composition",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import simplify_dag as SD
import partitioner as P
import proof_cache as PC
import hierarchical_compose as HC
import wide_stage as WS
import pipeline as PIPE
import diff_and_bench as DAB
import sql_shapes as SS
import joint_partitioner as JP

SEED = 2026123105
SCRATCH = Path(os.environ.get("JOINT_PART_SCRATCH", str(HERE / "work")))
SCRATCH.mkdir(parents=True, exist_ok=True)
HARNESS = SCRATCH / "harness_jp"
EXPROOT = SCRATCH / "experts"
CALIB_PATH = HERE / "calibration_results.json"
RESULTS_PATH = HERE / "study3_results.json"


def ensure_harness():
    DAB.HARNESS_BIN = HARNESS
    HARNESS.parent.mkdir(parents=True, exist_ok=True)
    if not HARNESS.exists():
        DAB.compile_harness()


def measure_simplification(expr) -> dict:
    N.NCOL = N.gen.NCOL = 4
    raw = len(N.gen.dag_nodes(expr)[0])
    res = SD.simplify_expression(expr)
    simp = len(N.gen.dag_nodes(res["simp"])[0])
    return {
        "raw_nodes": raw,
        "simp_nodes": simp,
        "retention": round(simp / max(1, raw), 4),
        "stats": res.get("stats", {}),
    }


def prove_plan_cold(expr, name: str, plan: dict, work_dir: Path, max_workers: int = 3, threads_per_worker: int = 2, mutation: str | None = None) -> dict:
    """Prove a pre-computed partition plan cold (empty cache) via released rattle verdict."""
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = work_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    stages = plan["stages"]
    expected_sp = PIPE._whole_spec_text(expr)

    out = {
        "name": name,
        "n_stages": len(stages),
        "max_K": plan["max_K"],
        "n_slots": plan["n_slots"],
        "max_steps": max(st["steps"] for st in stages),
        "total_steps": sum(st["steps"] for st in stages),
        "total_in": sum(st["n_in"] for st in stages),
        "total_bcasts": sum(st["bcasts"] for st in stages),
        "ok": False,
        "stage_records": [],
    }

    # Standard proved stage + kernel path (handles 1..N stages uniformly with verified stage cache)
    if False and len(stages) == 1 and stages[0]["K"] == 4 and plan["n_slots"] == 0 and mutation is None:
        mono_dir = work_dir / "kernel"
        s, kp = WS.compile_wide_stage(expr, 4)
        WS.emit_wide_stage(s, kp, mono_dir)
        spec_id = (mono_dir / "specs.antt").read_text() == expected_sp
        kr = HC.prove_crate("kernel", mono_dir, {}, is_lib=False, verdict=True, threads=max(1, max_workers * threads_per_worker))
        out["path"] = "monolithic"
        out["spec_identical"] = spec_id
        out["kernel_sec"] = round(kr["total_sec"], 3)
        out["kernel_rss_mb"] = kr["peak_rss_mb"]
        out["stage_wall_s"] = round(kr["total_sec"], 3)
        out["n_distinct"] = 1
        out["ok"] = bool(kr["ok"] and spec_id)
        out["total_wall_s"] = round(time.perf_counter() - t0, 3)
        out["peak_rss_mb"] = kr["peak_rss_mb"]
        st = stages[0]
        out["stage_records"].append({
            "steps": st["steps"],
            "n_ops": st["n_ops"],
            "K": st["K"],
            "n_if": JP.count_ifs(st["expr"]),
            "bcasts": st["bcasts"],
            "proof_s": round(kr["total_sec"], 3),
            "rss_mb": kr["peak_rss_mb"],
        })
        if out["ok"]:
            out["binary"] = str(mono_dir / "kernel")
        else:
            out["failed_phase"] = kr.get("failed_step")
            out["error"] = (kr.get("error") or "")[-400:]
        return out

    # Multi-stage path
    pr = PC.prove_stages_parallel(stages, cache_dir, max_workers=max_workers, threads_per_worker=threads_per_worker)
    out["n_distinct"] = pr["n_distinct"]
    out["stage_wall_s"] = round(pr["wall_s"], 3)
    out["stage_serial_s"] = round(pr["serial_cpu_s"], 3)
    out["max_stage_rss_mb"] = pr["max_stage_rss_mb"]

    # Map crate_name -> stage features for calibration
    crate_to_st = {}
    for st in stages:
        cid = st.get("crate_name")
        if cid and cid not in crate_to_st:
            crate_to_st[cid] = st
    for cid, cr in pr["crates"].items():
        if cr.get("ok") and not cr.get("cached") and cid in crate_to_st:
            st = crate_to_st[cid]
            out["stage_records"].append({
                "crate_name": cid,
                "steps": st["steps"],
                "n_ops": st["n_ops"],
                "K": st["K"],
                "n_if": JP.count_ifs(st["expr"]),
                "bcasts": st["bcasts"],
                "proof_s": round(cr["total_sec"], 3),
                "rss_mb": cr["peak_rss_mb"],
            })

    if not pr["ok"]:
        out["failed_phase"] = "stage_proof"
        out["total_wall_s"] = round(time.perf_counter() - t0, 3)
        out["error"] = str(pr.get("failed"))
        return out

    stage_dep_dirs = {cid: Path(r["entry_dir"]) for cid, r in pr["crates"].items()}

    # Flat composition (all SQL shapes here have <= 25 stages; if > 16 use hierarchical)
    k_dir = work_dir / "kernel"
    if len(stages) > 16 and mutation is None:
        hier = HC.group_stages_hierarchically(expr, stages, fanout=16, k_sub_max=12)
    else:
        hier = None

    if hier is not None:
        out["path"] = "hierarchical"
        sub_dep_dirs = {}
        sub_peak = 0.0
        for sp in hier["sub_specs"]:
            cname = sp["crate_name"]
            sd = work_dir / f"sub_{cname}"
            HC.generate_wide_kernel_crate(cname, sp["W_sub"], sp["K_sub"], sp["local_stages"], sd, is_lib=True)
            child_deps = {ls["crate_name"]: stage_dep_dirs[ls["crate_name"]] for ls in sp["local_stages"]}
            sr = HC.prove_crate(cname, sd, child_deps, is_lib=True, verdict=False, threads=max(1, max_workers * threads_per_worker))
            sub_peak = max(sub_peak, sr.get("peak_rss_mb", 0.0))
            if not sr["ok"]:
                out["failed_phase"] = f"sub_{cname}_{sr.get('failed_step')}"
                out["total_wall_s"] = round(time.perf_counter() - t0, 3)
                out["error"] = (sr.get("error") or "")[-400:]
                return out
            sub_dep_dirs[cname] = sd
        HC.generate_wide_kernel_crate("kernel", expr, 4, hier["top_stages"], k_dir, is_lib=False)
        deps = sub_dep_dirs
    else:
        out["path"] = "flat"
        HC.generate_wide_kernel_crate("kernel", expr, 4, stages, k_dir, is_lib=False)
        if mutation == "mut_stage_spec_mismatch":
            # Corrupt the first stage's spec assertion in kernel/proofs.antt or stage specs
            pr_file = k_dir / "proofs.antt"
            txt = pr_file.read_text()
            # Tamper the imported stage spec relation by flipping a constant in specs.antt of stage 0?
            # Even cleaner: tamper a constant in the kernel's specs.antt or stage call to break equivalence
            sp_file = k_dir / "specs.antt"
            stxt = sp_file.read_text()
            m = re.search(r"\(pos (\d+)\)", stxt)
            if m:
                old = m.group(0)
                num = int(m.group(1))
                sp_file.write_text(stxt.replace(old, f"(pos {num + 1})", 1))
            else:
                sp_file.write_text(stxt.replace("+ℤ", "-ℤ", 1))
        deps = {st["crate_name"]: stage_dep_dirs[st["crate_name"]] for st in stages}

    spec_id = (k_dir / "specs.antt").read_text() == expected_sp
    kr = HC.prove_crate("kernel", k_dir, deps, is_lib=False, verdict=(mutation is None), threads=max(1, max_workers * threads_per_worker))
    out["spec_identical"] = spec_id
    out["kernel_sec"] = round(kr["total_sec"], 3)
    out["kernel_rss_mb"] = kr["peak_rss_mb"]
    out["ok"] = bool(kr["ok"] and (spec_id or mutation is not None))
    out["total_wall_s"] = round(time.perf_counter() - t0, 3)
    out["peak_rss_mb"] = max(pr["max_stage_rss_mb"], kr["peak_rss_mb"])
    if out["ok"] and mutation is None:
        out["binary"] = str(k_dir / "kernel")
    else:
        out["failed_phase"] = kr.get("failed_step")
        out["error"] = (kr.get("error") or "")[-400:]
    return out


def diff_and_bench_binary(name: str, bin_path: Path, expr, n_stages: int) -> tuple[dict, dict]:
    ensure_harness()
    syms = DAB.get_sym_offsets(bin_path)
    case_off = syms["kernel::case_batch"]
    edir = EXPROOT / name
    edir.mkdir(parents=True, exist_ok=True)
    ref_so = edir / "ref.so"
    if not ref_so.exists():
        ref_so = DAB.build_ref_so(name, expr, edir)

    # 1. Differential test (112 runs, 31,360 rows + SIGTRAP)
    n_list = "0,16,32,48,64,80,96,112,128,240,256,272,528,2048"
    out1 = subprocess.check_output([str(HARNESS), "diff", str(bin_path), hex(case_off), str(ref_so), n_list], text=True).strip()
    out2 = subprocess.check_output([str(HARNESS), "diff-fast", str(bin_path), hex(case_off), str(ref_so), n_list], text=True).strip()
    m1 = re.search(r"DIFF_OK runs=(\d+) rows=(\d+)", out1)
    m2 = re.search(r"DIFF_OK runs=(\d+) rows=(\d+)", out2)
    assert m1 and m2, f"diff failed on {name}: {out1} | {out2}"
    p = subprocess.run([str(HARNESS), "diff-stack-trap", str(bin_path), hex(case_off), str(ref_so), "16"], capture_output=True)
    trapped = (p.returncode == -signal.SIGTRAP) or (p.returncode == 128 + signal.SIGTRAP)
    diff_res = {
        "ok": True,
        "runs": int(m1.group(1)) + int(m2.group(1)),
        "rows": int(m1.group(2)) + int(m2.group(2)),
        "stack_trap_sigtrap": trapped,
    }

    # 2. Build 8 monolithic C experts once per expression
    mlist = edir / "mono8_list.txt"
    cplan = edir / "cplan.txt"
    if not mlist.exists() or not cplan.exists():
        # Pass empty stages list or dummy stages to build_staged_clang_and_8_experts?
        # Let's pass a 1-stage partition if needed; build_staged_clang_and_8_experts builds mono8 regardless.
        dummy_plan = P.partition_expression_dag(expr, k_max=4, mode="dp")
        DAB.build_staged_clang_and_8_experts(name, expr, dummy_plan["stages"], edir)

    rplan = SCRATCH / "empty_plan.txt"
    rplan.touch()

    bench_res = {}
    for N_rows in (2048, 8192):
        reps = 100 if n_stages <= 8 else (30 if n_stages <= 25 else 15)
        if N_rows == 8192:
            reps = max(6, reps // 4)
        out_b = subprocess.check_output(
            ["taskset", "-c", "2", str(HARNESS), "bench",
             str(bin_path), hex(case_off), str(rplan), str(cplan), str(mlist),
             str(N_rows), str(reps), "41"],
            text=True,
        )
        row = {}
        for line in out_b.splitlines():
            mb = re.search(r"side=(\S+) med_ns=([0-9.]+) iqr_ns=([0-9.]+)", line)
            if mb:
                row[mb.group(1)] = {"med_ns": float(mb.group(2)), "iqr_ns": float(mb.group(3))}
        exps = {k: v["med_ns"] for k, v in row.items() if k.startswith("exp_")}
        best_exp_name = min(exps, key=exps.get)
        bench_res[str(N_rows)] = {
            "rattle_ns": row["composed_rattle"]["med_ns"],
            "rattle_iqr": row["composed_rattle"]["iqr_ns"],
            "best8_ns": exps[best_exp_name],
            "best8_name": best_exp_name,
            "ratio_vs_best8": round(row["composed_rattle"]["med_ns"] / exps[best_exp_name], 3),
        }
    return diff_res, bench_res


def run_calibration() -> dict:
    print("=== PHASE 1: CALIBRATION & LOO-CV ===", flush=True)
    train_suite = SS.get_training_suite()
    stage_rows = []
    expr_rows = []

    for name, expr in train_suite:
        sinfo = measure_simplification(expr)
        print(f"\n[Train: {name}] raw={sinfo['raw_nodes']} simp={sinfo['simp_nodes']} ret={sinfo['retention']}", flush=True)
        seen_sigs = set()
        for sc in (45, 90, 150, 250):
            plan = JP.partition_with_config(expr, max_stage_steps=sc, k_max=8, mode="dp")
            sig = JP.plan_signature(plan)
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            tag = f"{name}_sc{sc}"
            wdir = SCRATCH / "calib" / tag
            pr = prove_plan_cold(expr, tag, plan, wdir)
            if not pr["ok"]:
                print(f"  {tag}: FAILED {pr.get('failed_phase')}", flush=True)
                shutil.rmtree(wdir, ignore_errors=True)
                continue
            diff_res, bench_res = diff_and_bench_binary(name, Path(pr["binary"]), expr, pr["n_stages"])
            print(
                f"  {tag}: stages={pr['n_stages']} max_steps={pr['max_steps']} "
                f"cold={pr['total_wall_s']}s (st={pr['stage_wall_s']}s k={pr['kernel_sec']}s) "
                f"rss={pr['peak_rss_mb']}MB N8192={bench_res['8192']['rattle_ns']}ns",
                flush=True,
            )
            for sr in pr["stage_records"]:
                stage_rows.append({"expr": name, "tag": tag, **sr})
            expr_rows.append({
                "expr": name,
                "tag": tag,
                "max_stage_steps_cap": sc,
                "raw_nodes": sinfo["raw_nodes"],
                "n_stages": pr["n_stages"],
                "n_distinct": pr["n_distinct"],
                "n_slots": pr["n_slots"],
                "max_K": pr["max_K"],
                "max_steps": pr["max_steps"],
                "total_steps": pr["total_steps"],
                "total_in": pr["total_in"],
                "total_bcasts": pr["total_bcasts"],
                "cold_wall_s": pr["total_wall_s"],
                "stage_wall_s": pr["stage_wall_s"],
                "kernel_sec": pr["kernel_sec"],
                "kernel_rss_mb": pr["kernel_rss_mb"],
                "peak_rss_mb": pr["peak_rss_mb"],
                "n2048_ns": bench_res["2048"]["rattle_ns"],
                "n8192_ns": bench_res["8192"]["rattle_ns"],
                "best8_n8192_ns": bench_res["8192"]["best8_ns"],
                "diff_ok": diff_res["ok"],
            })
            shutil.rmtree(wdir, ignore_errors=True)

    # Fit models & compute exact LOO-CV
    X_st = [JP.stage_features(r["steps"], r["n_ops"], r["K"], r["n_if"], r["bcasts"]) for r in stage_rows]
    y_st_s = [r["proof_s"] for r in stage_rows]
    y_st_rss = [r["rss_mb"] for r in stage_rows]
    w_stage_s, st_s_in, st_s_loo = JP.loocv_linear(X_st, y_st_s, ridge=1e-2, clamp_min=0.5)
    w_stage_rss, st_r_in, st_r_loo = JP.loocv_linear(X_st, y_st_rss, ridge=1e-2, clamp_min=400.0)

    multi_expr = [r for r in expr_rows if r["n_stages"] > 1 or r["n_slots"] > 0]
    X_k = [JP.kernel_features(r["n_stages"], r["raw_nodes"], r["n_slots"]) for r in multi_expr]
    y_k_s = [r["kernel_sec"] for r in multi_expr]
    y_k_rss = [r["kernel_rss_mb"] for r in multi_expr]
    w_kernel_s, k_s_in, k_s_loo = JP.loocv_linear(X_k, y_k_s, ridge=1e-2, clamp_min=1.0)
    w_kernel_rss, k_r_in, k_r_loo = JP.loocv_linear(X_k, y_k_rss, ridge=1e-2, clamp_min=500.0)

    X_run = [JP.run_features(r["n_stages"], r["total_steps"], r["total_in"], r["total_bcasts"]) for r in expr_rows]
    y_run = [r["n8192_ns"] for r in expr_rows]
    w_run_ns, run_in, run_loo = JP.loocv_linear(X_run, y_run, ridge=1e-2, clamp_min=0.1)

    # Also compute expression-level cold proof time LOO-CV via composed model
    params = {
        "w_stage_s": [round(x, 6) for x in w_stage_s],
        "w_stage_rss": [round(x, 6) for x in w_stage_rss],
        "w_kernel_s": [round(x, 6) for x in w_kernel_s],
        "w_kernel_rss": [round(x, 6) for x in w_kernel_rss],
        "w_run_ns": [round(x, 6) for x in w_run_ns],
        "parallel_eff": 0.85,
    }

    # Check expression-level cold wall time fit directly (leave-one-expression-out)
    X_e = [[1.0, float(r["n_distinct"]), float(r["total_steps"]), float(r["max_steps"]), float(r["n_stages"])] for r in expr_rows]
    y_e = [r["cold_wall_s"] for r in expr_rows]
    _, expr_cold_in, expr_cold_loo = JP.loocv_linear(X_e, y_e, ridge=1e-2, clamp_min=1.0)

    calib = {
        "params": params,
        "loocv": {
            "stage_proof_s": {"in_sample": st_s_in, "loocv": st_s_loo},
            "stage_rss_mb": {"in_sample": st_r_in, "loocv": st_r_loo},
            "kernel_proof_s": {"in_sample": k_s_in, "loocv": k_s_loo},
            "kernel_rss_mb": {"in_sample": k_r_in, "loocv": k_r_loo},
            "run_ns_n8192": {"in_sample": run_in, "loocv": run_loo},
            "expr_cold_wall_s": {"in_sample": expr_cold_in, "loocv": expr_cold_loo},
        },
        "n_stage_rows": len(stage_rows),
        "n_expr_rows": len(expr_rows),
        "stage_rows": stage_rows,
        "expr_rows": expr_rows,
    }
    CALIB_PATH.write_text(json.dumps(calib, indent=2))
    print("\n=== LOO-CV SUMMARY ===", json.dumps(calib["loocv"], indent=2), flush=True)
    return calib


PARTITIONER_CONTROLS = {
    "adv_drop_stage_output": "Drop the stage 0 call",
    "adv_wrong_slot_wiring": "Rewire the final stage to read a different scratch slot (values and validity)",
    "adv_swapped_stage_order": "Swap the execution order of stage 0 and stage 1",
    "adv_stage_contract_tail": "Change the chunk loop to `while off + 16 < n`, skipping the tail",
    "adv_cache_poisoned_stage": "Substitute stage 0's proved crate for stage 1",
}


def apply_partitioner_mutation(mutation: str, k_dir: Path, deps: dict, stages: list[dict]) -> dict:
    """Apply one partitioner-specific mutation to a generated kernel; fail if it does not fire."""
    if mutation not in PARTITIONER_CONTROLS:
        raise ValueError(f"unknown partitioner control: {mutation}")
    c0, c1 = stages[0]["crate_name"], stages[1]["crate_name"]
    if mutation == "adv_cache_poisoned_stage":
        if c0 == c1:
            raise RuntimeError("cache substitution requires two distinct stage crates")
        src, dst = Path(deps[c0]), Path(deps[c1])
        poison = k_dir.parent / "poisoned_crate"
        if poison.exists():
            shutil.rmtree(poison)
        shutil.copytree(src, poison)
        renamed = 0
        for p in list(poison.rglob("*")):
            if p.is_file() and p.name.startswith(c0 + "."):
                p.rename(p.with_name(c1 + p.name[len(c0):]))
                renamed += 1
        if renamed == 0:
            raise RuntimeError("cache substitution renamed no artifacts")
        original = (dst / f"{c1}.contracts").read_bytes()
        substitute = (poison / f"{c1}.contracts").read_bytes()
        if original == substitute:
            raise RuntimeError("cache substitution did not change the stage contracts")
        deps[c1] = poison
        return {
            "mutation_fired": True,
            "changes": [{"before": f"stage 1 crate {c1}", "after": f"stage 0 crate {c0} copied under stage 1's name"}],
        }

    mfile = k_dir / "src" / "main.rt"
    before_txt = mfile.read_text()
    lines = before_txt.splitlines()
    idxs = [i for i, ln in enumerate(lines) if re.match(r"\s*\w+::case_batch\(.*\);\s*$", ln)]
    if len(idxs) != len(stages) or len(idxs) < 3:
        raise RuntimeError(f"expected {len(stages)} stage calls (>= 3), found {len(idxs)}")

    def args_of(i):
        m = re.match(r"(\s*)(\w+)::case_batch\((.*)\);\s*$", lines[i])
        return m.group(1), m.group(2), [a.strip() for a in m.group(3).split(",")]

    if mutation == "adv_drop_stage_output":
        i = idxs[0]
        lines[i] = "    // dropped stage 0 call"
    elif mutation == "adv_wrong_slot_wiring":
        # The final stage reads the scratch slot written by the second-to-last stage.
        # Point it at the scratch slot written by an earlier stage instead.
        _, _, first = args_of(idxs[0])
        _, _, second = args_of(idxs[1])
        last = idxs[-1]
        ind, cname, args = args_of(last)
        bad, good = first[0], second[0]
        m0, m1 = re.fullmatch(r"scr(\d+)", bad), re.fullmatch(r"scr(\d+)", good)
        if not m0 or not m1 or bad == good or args.count(good) != 1:
            raise RuntimeError("could not identify distinct scratch slots for wiring mutation")
        args[args.index(good)] = bad
        good_v, bad_v = f"scrv{m1.group(1)}", f"scrv{m0.group(1)}"
        if args.count(good_v) != 1:
            raise RuntimeError("could not identify validity slot for wiring mutation")
        args[args.index(good_v)] = bad_v
        lines[last] = f"{ind}{cname}::case_batch({', '.join(args)});"
    elif mutation == "adv_swapped_stage_order":
        i, j = idxs[0], idxs[1]
        lines[i], lines[j] = lines[j], lines[i]
    elif mutation == "adv_stage_contract_tail":
        hits = [i for i, ln in enumerate(lines) if ln.strip() == "while off < n {"]
        if len(hits) != 1:
            raise RuntimeError(f"expected one chunk loop, found {len(hits)}")
        lines[hits[0]] = lines[hits[0]].replace("while off < n {", "while off + 16 < n {")

    after_txt = "\n".join(lines) + "\n"
    old = before_txt.splitlines()
    changes = [{"line": i + 1, "before": a.strip(), "after": b.strip()} for i, (a, b) in enumerate(zip(old, lines)) if a != b]
    if not changes or after_txt == before_txt:
        raise RuntimeError(f"mutation {mutation} did not fire")
    mfile.write_text(after_txt)
    return {"mutation_fired": True, "changes": changes}


def run_partitioner_controls(name: str, expr, saved: dict) -> dict:
    """Prove stages once, check the unmodified kernel, then check each mutated composition."""
    calib = json.loads(CALIB_PATH.read_text())
    exp = JP.explore_pareto(expr, JP.JointCostModel(calib["params"]), max_workers=3)
    point = next(p for p in saved["points"] if p["is_budget_pick"])
    if point["sig"] not in exp["all_cands"]:
        raise RuntimeError("saved control plan could not be reconstructed")
    import copy
    import hashlib

    plan = copy.deepcopy(exp["all_cands"][point["sig"]]["plan"])
    stages = plan["stages"]
    root = SCRATCH / "partitioner_neg_ctrl"
    try:
        if root.exists():
            shutil.rmtree(root)
        cache = root / "cache"
        cache.mkdir(parents=True)
        pr = PC.prove_stages_parallel(stages, cache, max_workers=3, threads_per_worker=2)
        if not pr["ok"]:
            raise RuntimeError(f"control stage proofs failed: {pr.get('failed')}")
        base_deps = {st["crate_name"]: Path(pr["crates"][st["crate_name"]]["entry_dir"]) for st in stages}
        expected = PIPE._whole_spec_text(expr)

        def check(label: str, mutated: bool) -> dict:
            k_dir = root / label / "kernel"
            HC.generate_wide_kernel_crate("kernel", expr, 4, stages, k_dir, is_lib=False)
            deps = dict(base_deps)
            info = apply_partitioner_mutation(label, k_dir, deps, stages) if mutated else {}
            spec_id = (k_dir / "specs.antt").read_text() == expected
            kr = HC.prove_crate("kernel", k_dir, deps, is_lib=False, verdict=not mutated, threads=6)
            rec = {
                "name": label,
                "expr": name,
                **info,
                "ok": kr["ok"],
                "spec_identical": spec_id,
                "failed_phase": kr.get("failed_step"),
            }
            if mutated:
                timeout = any(s.get("rc") == 124 for s in kr["steps"].values())
                rec["description"] = PARTITIONER_CONTROLS[label]
                rec["rejected"] = bool(
                    info["mutation_fired"] and spec_id and not kr["ok"] and not timeout
                    and kr.get("failed_step") in ("contracts", "theorem")
                )
                err = (kr.get("error") or "").strip()
                rec["error_snippet"] = err[:600].replace(str(root), "<scratch>")
            shutil.rmtree(root / label, ignore_errors=True)
            print("CONTROL:", json.dumps(rec), flush=True)
            return rec

        positive = check("unmodified", False)
        if not (positive["ok"] and positive["spec_identical"]):
            raise RuntimeError(f"unmodified control kernel failed: {positive}")
        controls = {label: check(label, True) for label in PARTITIONER_CONTROLS}
        rattle = Path(HC.tool.R)
        return {
            "expr": name,
            "plan_sig": point["sig"],
            "n_stages": len(stages),
            "rattle_sha256": hashlib.sha256(rattle.read_bytes()).hexdigest(),
            "positive_control": positive,
            "controls": controls,
            "all_rejected": all(c["rejected"] for c in controls.values()),
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_heldout(calib: dict) -> dict:
    print("\n=== PHASE 2: HELD-OUT POST-FREEZE PARETO EVALUATION (seed=2026123105) ===", flush=True)
    model = JP.JointCostModel(calib["params"])
    heldout = SS.get_heldout_suite(SEED)

    results = {
        "seed": SEED,
        "calibration_loocv": calib["loocv"],
        "heldout": {},
        "negative_control": {},
    }

    for name, expr in heldout:
        sinfo = measure_simplification(expr)
        print(f"\n[Held-out: {name}] raw={sinfo['raw_nodes']} simp={sinfo['simp_nodes']} ret={sinfo['retention']}", flush=True)
        # First explore unconstrained Pareto front
        exp = JP.explore_pareto(expr, model, max_workers=3)
        base_sig = exp["baseline_sig"]
        base_est_proof = exp["baseline_pred"]["est_cold_proof_s"]
        # Budget test: 65% of baseline predicted proof time
        budget_s = round(0.65 * base_est_proof, 2)
        exp_b = JP.explore_pareto(expr, model, max_workers=3, budget_proof_s=budget_s)

        # Select points to prove end-to-end: baseline + up to 5 Pareto points + budget pick
        to_prove_sigs = []
        def add_sig(s):
            if s and s not in to_prove_sigs:
                to_prove_sigs.append(s)

        add_sig(base_sig)
        # Pick evenly spaced points along predicted Pareto frontier (up to 5)
        pf = exp["pareto"]
        if len(pf) <= 5:
            for c in pf:
                add_sig(c["sig"])
        else:
            idxs = sorted(set([0, len(pf) // 4, len(pf) // 2, (3 * len(pf)) // 4, len(pf) - 1]))
            for idx in idxs:
                add_sig(pf[idx]["sig"])
        if exp_b["budget_pick"]:
            add_sig(exp_b["budget_pick"]["sig"])

        proved_points = []
        for i, sig in enumerate(to_prove_sigs):
            cand = exp["all_cands"][sig]
            tag = f"{name}_p{i}_{sig[:6]}"
            wdir = SCRATCH / "heldout" / tag
            pr = prove_plan_cold(expr, tag, cand["plan"], wdir)
            if not pr["ok"]:
                print(f"  {tag} FAILED: {pr.get('failed_phase')}", flush=True)
                shutil.rmtree(wdir, ignore_errors=True)
                continue
            diff_res, bench_res = diff_and_bench_binary(name, Path(pr["binary"]), expr, pr["n_stages"])
            pt = {
                "sig": sig,
                "is_baseline": (sig == base_sig),
                "is_budget_pick": bool(exp_b["budget_pick"] and exp_b["budget_pick"]["sig"] == sig),
                "cfg": cand["cfg"],
                "n_stages": pr["n_stages"],
                "n_distinct": pr["n_distinct"],
                "max_K": pr["max_K"],
                "n_slots": pr["n_slots"],
                "max_steps": pr["max_steps"],
                "pred": cand["pred"],
                "measured": {
                    "cold_wall_s": pr["total_wall_s"],
                    "stage_wall_s": pr["stage_wall_s"],
                    "kernel_sec": pr["kernel_sec"],
                    "peak_rss_mb": pr["peak_rss_mb"],
                    "spec_identical": pr["spec_identical"],
                    "path": pr["path"],
                    "N2048": bench_res["2048"],
                    "N8192": bench_res["8192"],
                },
                "diff": diff_res,
            }
            proved_points.append(pt)
            print(
                f"  {tag} (base={pt['is_baseline']} bud={pt['is_budget_pick']}): "
                f"st={pr['n_stages']} K={pr['max_K']} cap={cand['cfg']['max_stage_steps']} "
                f"cold={pr['total_wall_s']}s (pred={cand['pred']['est_cold_proof_s']}s) "
                f"rss={pr['peak_rss_mb']}MB N8192={bench_res['8192']['rattle_ns']}ns "
                f"(vs best8={bench_res['8192']['ratio_vs_best8']}x) diff=OK",
                flush=True,
            )
            shutil.rmtree(wdir, ignore_errors=True)

        # Compute measured non-dominated Pareto front over (cold_wall_s, N8192.rattle_ns)
        meas_pareto_sigs = []
        for p in proved_points:
            cp = p["measured"]["cold_wall_s"]
            cr = p["measured"]["N8192"]["rattle_ns"]
            dom = False
            for o in proved_points:
                if o["sig"] == p["sig"]:
                    continue
                op = o["measured"]["cold_wall_s"]
                or_ = o["measured"]["N8192"]["rattle_ns"]
                if op <= cp and or_ <= cr and (op < cp or or_ < cr):
                    dom = True
                    break
            if not dom:
                meas_pareto_sigs.append(p["sig"])

        results["heldout"][name] = {
            **sinfo,
            "n_distinct_plans_explored": exp["n_distinct_plans"],
            "n_predicted_pareto": len(exp["pareto"]),
            "budget_proof_s": budget_s,
            "budget_pick": exp_b["budget_pick"],
            "lambda_picks": exp["lambda_picks"],
            "measured_pareto_sigs": meas_pareto_sigs,
            "points": proved_points,
        }
        RESULTS_PATH.write_text(json.dumps(results, indent=2))

    # Phase 3: Negative control
    print("\n=== PHASE 3: NEGATIVE CONTROL ===", flush=True)
    name0, expr0 = heldout[0]
    plan0 = JP.partition_with_config(expr0, max_stage_steps=125, k_max=8, mode="dp")
    wneg = SCRATCH / "neg_ctrl"
    nr = prove_plan_cold(expr0, "neg_mut_spec", plan0, wneg, mutation="mut_stage_spec_mismatch")
    results["negative_control"] = {
        "name": "mut_stage_spec_mismatch",
        "expr": name0,
        "ok": nr["ok"],
        "rejected": not nr["ok"],
        "failed_phase": nr.get("failed_phase"),
        "error_snippet": (nr.get("error") or "")[-300:],
    }
    shutil.rmtree(wneg, ignore_errors=True)
    RESULTS_PATH.write_text(json.dumps(results, indent=2))
    results["partitioner_negative_controls"] = run_partitioner_controls(name0, expr0, results["heldout"][name0])
    import analyze_generalization as AG
    results["generalization_analysis"] = AG.analyze(calib, results)
    RESULTS_PATH.write_text(json.dumps(results, indent=2))
    if not results["partitioner_negative_controls"]["all_rejected"]:
        raise SystemExit("one or more partitioner negative controls did not fail as required")
    print("NEG CTRL:", json.dumps(results["negative_control"], indent=2), flush=True)
    return results


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode == "calibrate":
        run_calibration()
    elif mode == "neg":
        results = json.loads(RESULTS_PATH.read_text())
        name0, expr0 = SS.get_heldout_suite(SEED)[0]
        results["partitioner_negative_controls"] = run_partitioner_controls(name0, expr0, results["heldout"][name0])
        RESULTS_PATH.write_text(json.dumps(results, indent=2))
        if not results["partitioner_negative_controls"]["all_rejected"]:
            raise SystemExit("one or more partitioner negative controls did not fail as required")
    elif mode == "heldout":
        calib = json.loads(CALIB_PATH.read_text())
        run_heldout(calib)
    else:
        calib = json.loads(CALIB_PATH.read_text()) if CALIB_PATH.exists() else run_calibration()
        run_heldout(calib)


if __name__ == "__main__":
    main()
