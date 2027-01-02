#!/usr/bin/env python3
"""Study 3 follow-up: cold proofs of the 2-stage baseline and 3-stage budget plan with 2 and 3 workers.

usage: worker_sensitivity.py [repeats]
"""
from __future__ import annotations

import copy
import json
import shutil
import statistics
import sys

import run_study3 as R


def saved_plan(expr, exp: dict, point: dict) -> dict:
    sig = point["sig"]
    if sig not in exp["all_cands"]:
        raise RuntimeError(f"saved plan {sig} could not be reconstructed")
    return copy.deepcopy(exp["all_cands"][sig]["plan"])


def run(repeats: int = 2) -> dict:
    calib = json.loads(R.CALIB_PATH.read_text())
    results = json.loads(R.RESULTS_PATH.read_text())
    model = R.JP.JointCostModel(calib["params"])
    exprs = dict(R.SS.get_heldout_suite(R.SEED))
    root = R.SCRATCH / "worker_sensitivity"
    out = {
        "repeats": repeats,
        "cache": "empty stage cache for every run",
        "threads_per_worker": 2,
        "serial_definition": "stage_serial_s is the sum of per-stage proof times; total_serial_s adds the top-level kernel proof time",
        "comparisons": [],
    }
    for name in ("unseen_tpch_tiers_24", "unseen_tpcds_matrix_6x6"):
        expr = exprs[name]
        exp = R.JP.explore_pareto(expr, model, max_workers=3)
        pts = results["heldout"][name]["points"]
        base = next(p for p in pts if p["is_baseline"])
        alt = next(p for p in pts if p["is_budget_pick"])
        plans = {"baseline": saved_plan(expr, exp, base), "split": saved_plan(expr, exp, alt)}
        for mw in (3, 2):
            runs = {"baseline": [], "split": []}
            for rep in range(repeats):
                order = ("baseline", "split") if rep % 2 == 0 else ("split", "baseline")
                for role in order:
                    tag = f"{name}_{role}_mw{mw}_r{rep}"
                    wdir = root / tag
                    pr = R.prove_plan_cold(expr, tag, copy.deepcopy(plans[role]), wdir, max_workers=mw)
                    if not pr["ok"] or not pr.get("spec_identical"):
                        raise RuntimeError(f"{tag} failed: {pr.get('failed_phase')} {pr.get('error')}")
                    rec = {
                        "rep": rep,
                        "cold_wall_s": pr["total_wall_s"],
                        "stage_wall_s": pr["stage_wall_s"],
                        "stage_serial_s": pr["stage_serial_s"],
                        "stage_proof_s": [s["proof_s"] for s in pr["stage_records"]],
                        "kernel_sec": pr["kernel_sec"],
                        "total_serial_s": round(pr["stage_serial_s"] + pr["kernel_sec"], 3),
                        "peak_rss_mb": pr["peak_rss_mb"],
                        "ok": pr["ok"],
                        "spec_identical": pr["spec_identical"],
                    }
                    runs[role].append(rec)
                    print(tag, json.dumps(rec), flush=True)
                    # Keep one binary of each plan for re-timing and later controls.
                    if mw == 3 and rep == 0:
                        keep = root / f"keep_{name}_{role}"
                        if keep.exists():
                            shutil.rmtree(keep)
                        shutil.move(str(wdir), str(keep))
                    else:
                        shutil.rmtree(wdir, ignore_errors=True)
            comp = {"expr": name, "max_workers": mw}
            for role, pt in (("baseline", base), ("split", alt)):
                comp[role] = {"sig": pt["sig"][:6], "n_stages": pt["n_stages"], "runs": runs[role]}
                for k in ("cold_wall_s", "stage_serial_s", "total_serial_s"):
                    comp[role][f"mean_{k}"] = round(statistics.mean(x[k] for x in runs[role]), 3)
            comp["delta_pct"] = {
                k: round(100.0 * (comp["split"][f"mean_{k}"] / comp["baseline"][f"mean_{k}"] - 1.0), 2)
                for k in ("cold_wall_s", "stage_serial_s", "total_serial_s")
            }
            out["comparisons"].append(comp)
            print("SUMMARY", name, mw, json.dumps(comp["delta_pct"]), flush=True)
            (R.SCRATCH / "worker_sensitivity.json").write_text(json.dumps(out, indent=2))
    results = json.loads(R.RESULTS_PATH.read_text())
    results["worker_sensitivity"] = out
    R.RESULTS_PATH.write_text(json.dumps(results, indent=2))
    return out


if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 2)
