#!/usr/bin/env python3
"""Study 3 follow-up: re-time held-out binaries on core 2 and record all 41 samples per measurement."""
from __future__ import annotations

import json
import random
from pathlib import Path
import re
import shutil
import statistics
import subprocess

import run_study3 as R
from analyze_generalization import runtime_delta
from worker_sensitivity import saved_plan


def instrumented_harness():
    src = (R.PB / "case_split" / "harness_case_split.c").read_text().splitlines()
    hits = [i for i, ln in enumerate(src) if 'printf("side=%s med_ns=' in ln]
    assert len(hits) == 1
    extra = '    if (s == 0) for (int q = 0; q < SAMPLES; q++) printf("raw=%.6f' + chr(92) + 'n", all_samp[s][q]);'
    src.insert(hits[0] + 1, extra)
    c = R.SCRATCH / "harness_samples.c"
    c.write_text("\n".join(src) + "\n")
    exe = R.SCRATCH / "harness_samples"
    subprocess.check_call([
        "gcc", "-O2", "-march=native", "-mno-red-zone", f"-I{R.PB / 'case_split'}",
        str(c), str(R.PB / "staged_composition/rattle_call_fast.S"), "-ldl", "-pthread", "-o", str(exe),
    ])
    return exe


def bootstrap_ci(base: list[float], point: list[float], iters: int = 10000) -> dict:
    rng = random.Random(R.SEED)
    mb = statistics.median(base)
    delta = statistics.median(point) - mb
    ds, ps = [], []
    for _ in range(iters):
        b = statistics.median(rng.choices(base, k=len(base)))
        p = statistics.median(rng.choices(point, k=len(point)))
        ds.append(p - b)
        ps.append(100.0 * (p - b) / b)
    ds.sort()
    ps.sort()
    lo, hi = int(0.025 * iters), int(0.975 * iters) - 1
    return {
        "delta_ns": round(delta, 4),
        "delta_pct": round(100.0 * delta / mb, 2),
        "ci95_ns": [round(ds[lo], 4), round(ds[hi], 4)],
        "ci95_pct": [round(ps[lo], 2), round(ps[hi], 2)],
        "includes_zero": ds[lo] <= 0.0 <= ds[hi],
    }

def run() -> dict:
    calib = json.loads(R.CALIB_PATH.read_text())
    results = json.loads(R.RESULTS_PATH.read_text())
    model = R.JP.JointCostModel(calib["params"])
    exe = instrumented_harness()
    root = R.SCRATCH / "retime"
    out = {"core": 2, "samples": 41, "bootstrap_iterations": 2000, "expressions": {}}
    for name, expr in R.SS.get_heldout_suite(R.SEED):
        exp = R.JP.explore_pareto(expr, model, max_workers=3)
        edir = R.EXPROOT / name
        points = {}
        base_sig = None
        for pt in results["heldout"][name]["points"]:
            sig = pt["sig"][:6]
            wdir = root / f"{name}_{sig}"
            retained = R.SCRATCH / "worker_sensitivity"
            role = "baseline" if pt["is_baseline"] else ("split" if pt["is_budget_pick"] else None)
            keep = retained / f"keep_{name}_{role}" / "kernel" / "kernel"
            if role and keep.exists():
                binary, stages = keep, pt["n_stages"]
            else:
                pr = R.prove_plan_cold(expr, f"{name}_{sig}", saved_plan(expr, exp, pt), wdir)
                if not pr["ok"] or not pr.get("spec_identical"):
                    raise RuntimeError(f"{name}_{sig} failed: {pr.get('failed_phase')} {pr.get('error')}")
                binary, stages = Path(pr["binary"]), pt["n_stages"]
            if not (edir / "mono8_list.txt").exists() or not (edir / "cplan.txt").exists():
                edir.mkdir(parents=True, exist_ok=True)
                dummy = R.P.partition_expression_dag(expr, k_max=4, mode="dp")
                R.DAB.build_staged_clang_and_8_experts(name, expr, dummy["stages"], edir)
            syms = R.DAB.get_sym_offsets(binary)
            rplan = R.SCRATCH / "empty_plan.txt"
            rplan.touch()
            rec = {}
            for n_rows, reps in ((2048, 100), (8192, 25)):
                text = subprocess.check_output(
                    ["taskset", "-c", "2", str(exe), "bench", str(binary), hex(syms["kernel::case_batch"]),
                     str(rplan), str(edir / "cplan.txt"), str(edir / "mono8_list.txt"),
                     str(n_rows), str(reps), "41"], text=True)
                m = re.search(r"side=composed_rattle med_ns=([0-9.]+) iqr_ns=([0-9.]+)", text)
                raw = [float(x) for x in re.findall(r"^raw=([0-9.]+)", text, re.M)]
                assert m and len(raw) == 41
                rec[f"N{n_rows}"] = {"rattle_ns": float(m.group(1)), "rattle_iqr": float(m.group(2)), "samples_ns": raw}
            if pt["is_baseline"]:
                base_sig = sig
            points[sig] = rec
            print(name, sig, {k: (v["rattle_ns"], v["rattle_iqr"]) for k, v in rec.items()}, flush=True)
            shutil.rmtree(wdir, ignore_errors=True)
        for sig, rec in points.items():
            if sig == base_sig:
                continue
            for key in ("N2048", "N8192"):
                rec[key]["bootstrap_delta"] = bootstrap_ci(points[base_sig][key]["samples_ns"], rec[key]["samples_ns"], iters=2000)
                rec[key]["iqr_delta"] = runtime_delta(points[base_sig][key], rec[key])
        out["expressions"][name] = points
        (R.SCRATCH / "retime.json").write_text(json.dumps(out, indent=2))
    results = json.loads(R.RESULTS_PATH.read_text())
    results["runtime_retime_core2"] = out
    R.RESULTS_PATH.write_text(json.dumps(results, indent=2))
    return out


if __name__ == "__main__":
    run()
