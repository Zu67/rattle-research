#!/usr/bin/env python3
"""Study 3 follow-up analysis: leakage, grouped CV, held-out accuracy, and runtime noise.

Uses the frozen calibration data and the original held-out measurements. Refits below are for
evaluation only; the calibrated model weights are not changed.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

import joint_partitioner as JP

HERE = Path(__file__).resolve().parent
CALIB_PATH = HERE / "calibration_results.json"
RESULTS_PATH = HERE / "study3_results.json"


def shape_of(expr_name: str) -> str:
    for s in ("tpch_tiers", "tpcds_matrix", "range_sum", "cms_hcc"):
        if s in expr_name:
            return s
    raise ValueError(expr_name)


def grouped_cv(X, y, groups, ridge: float = 1e-2, clamp_min: float = 0.0) -> dict:
    preds = [0.0] * len(y)
    for g in sorted(set(groups), key=str):
        tr = [i for i, gg in enumerate(groups) if gg != g]
        w = JP.fit_ridge_ols([X[i] for i in tr], [y[i] for i in tr], ridge=ridge)
        for i, gg in enumerate(groups):
            if gg == g:
                preds[i] = max(clamp_min, sum(wj * xj for wj, xj in zip(w, X[i])))
    return JP.eval_regression_metrics(y, preds)


def runtime_delta(base: dict, point: dict, n: int = 41) -> dict:
    """Approximate 95% CI of the difference between medians, from the recorded IQRs.

    Normal approximation: sigma = IQR / 1.349; SE(median) = 1.2533 * sigma / sqrt(n).
    The original run did not retain individual timing samples.
    """
    b, p = base["rattle_ns"], point["rattle_ns"]
    delta = p - b
    factor = 1.2533 / 1.349 / math.sqrt(n)
    se = factor * math.sqrt(base["rattle_iqr"] ** 2 + point["rattle_iqr"] ** 2)
    half = 1.96 * se
    lo, hi = delta - half, delta + half
    return {
        "delta_ns": round(delta, 4),
        "delta_pct": round(100.0 * delta / b, 2),
        "ci95_ns": [round(lo, 4), round(hi, 4)],
        "ci95_pct": [round(100.0 * lo / b, 2), round(100.0 * hi / b, 2)],
        "ci95_half_width_ns": round(half, 4),
        "includes_zero": lo <= 0.0 <= hi,
    }


def _dups(values) -> dict:
    c = Counter(values)
    return {
        "rows": len(values),
        "unique": len(c),
        "rows_sharing_value": sum(v for v in c.values() if v > 1),
    }


def analyze(calib: dict, results: dict) -> dict:
    srows = calib["stage_rows"]
    erows = calib["expr_rows"]
    krows = [r for r in erows if r["n_stages"] > 1 or r["n_slots"] > 0]
    st = lambda r: JP.stage_features(r["steps"], r["n_ops"], r["K"], r["n_if"], r["bcasts"])
    targets = [
        ("stage_proof_s", srows, st, "proof_s", 0.5),
        ("stage_rss_mb", srows, st, "rss_mb", 400.0),
        ("kernel_proof_s", krows, lambda r: JP.kernel_features(r["n_stages"], r["raw_nodes"], r["n_slots"]), "kernel_sec", 1.0),
        ("kernel_rss_mb", krows, lambda r: JP.kernel_features(r["n_stages"], r["raw_nodes"], r["n_slots"]), "kernel_rss_mb", 500.0),
        ("run_ns_n8192", erows, lambda r: JP.run_features(r["n_stages"], r["total_steps"], r["total_in"], r["total_bcasts"]), "n8192_ns", 0.1),
        ("expr_cold_wall_s", erows, lambda r: [1.0, float(r["n_distinct"]), float(r["total_steps"]), float(r["max_steps"]), float(r["n_stages"])], "cold_wall_s", 1.0),
    ]
    cv = {}
    for name, rows, ff, yk, clamp in targets:
        X = [ff(r) for r in rows]
        y = [r[yk] for r in rows]
        cv[name] = {
            "n": len(rows),
            "leave_one_row_out": grouped_cv(X, y, list(range(len(rows))), clamp_min=clamp),
            "leave_one_expression_out": grouped_cv(X, y, [r["expr"] for r in rows], clamp_min=clamp),
            "leave_one_shape_out": grouped_cv(X, y, [shape_of(r["expr"]) for r in rows], clamp_min=clamp),
        }

    heldout = results["heldout"]
    points = [(n, p) for n, s in heldout.items() for p in s["points"]]
    ho_targets = [
        ("expr_cold_wall_s", "est_cold_proof_s", lambda m: m["cold_wall_s"]),
        ("run_ns_n8192", "est_run_ns", lambda m: m["N8192"]["rattle_ns"]),
        ("peak_rss_mb", "est_peak_rss_mb", lambda m: m["peak_rss_mb"]),
    ]

    def score(sub):
        return {
            name: JP.eval_regression_metrics([mf(p["measured"]) for _, p in sub], [p["pred"][pk] for _, p in sub])
            for name, pk, mf in ho_targets
        }

    train_shapes = sorted({shape_of(r["expr"]) for r in erows})
    same = [(n, p) for n, p in points if shape_of(n) in train_shapes]
    novel = [(n, p) for n, p in points if shape_of(n) not in train_shapes]
    all_ho = score(points)

    deltas = {}
    budgets = {}
    for n, s in heldout.items():
        base = next(p for p in s["points"] if p["is_baseline"])
        deltas[n] = []
        for p in s["points"]:
            if p["is_baseline"]:
                continue
            d2 = runtime_delta(base["measured"]["N2048"], p["measured"]["N2048"])
            d8 = runtime_delta(base["measured"]["N8192"], p["measured"]["N8192"])
            deltas[n].append({
                "sig": p["sig"][:6],
                "n_stages": p["n_stages"],
                "cold_wall_delta_pct": round(100.0 * (p["measured"]["cold_wall_s"] / base["measured"]["cold_wall_s"] - 1.0), 2),
                "N2048": d2,
                "N8192": d8,
                "sign_flip_between_sizes": d2["delta_ns"] * d8["delta_ns"] < 0,
            })
        bp = next((p for p in s["points"] if p["is_budget_pick"]), None)
        budgets[n] = {
            "budget_proof_s": s["budget_proof_s"],
            "feasible": bool(s["budget_pick"]["feasible"]),
            "measured_cold_wall_s": bp["measured"]["cold_wall_s"] if bp else None,
            "measured_within_budget": bool(bp and bp["measured"]["cold_wall_s"] <= s["budget_proof_s"]),
        }

    return {
        "method": {
            "ridge": 1e-2,
            "clamping": "same as calibration in run_study3.py",
            "runtime_ci": "approximate 95% CI from recorded IQRs, 41 samples; normal approximation SE(median) = 1.2533 * (IQR / 1.349) / sqrt(41)",
        },
        "leakage": {
            "stage_crate_name": _dups([r["crate_name"] for r in srows]),
            "stage_feature_vector": _dups([tuple(st(r)) for r in srows]),
            "training_expressions": len({r["expr"] for r in erows}),
            "training_shapes": train_shapes,
            "heldout_same_generator_family": [n for n in heldout if shape_of(n) in train_shapes],
            "heldout_new_family": [n for n in heldout if shape_of(n) not in train_shapes],
        },
        "cross_validation": cv,
        "heldout_accuracy": {
            "all": all_ho,
            "same_generator_family": score(same),
            "new_family": score(novel),
            "per_expression": {n: score([(n, p) for p in s["points"]]) for n, s in heldout.items()},
        },
        "kill_criterion": {
            "floor_r2": 0.60,
            "training_loo_expr_cold_wall_r2": cv["expr_cold_wall_s"]["leave_one_row_out"]["r2"],
            "heldout_expr_cold_wall_r2": all_ho["expr_cold_wall_s"]["r2"],
            "heldout_below_floor": all_ho["expr_cold_wall_s"]["r2"] < 0.60,
            "heldout_mape_pct": all_ho["expr_cold_wall_s"]["mape_pct"],
        },
        "runtime_deltas": deltas,
        "budgets": budgets,
    }


def main():
    calib = json.loads(CALIB_PATH.read_text())
    results = json.loads(RESULTS_PATH.read_text())
    a = analyze(calib, results)
    results["generalization_analysis"] = a
    RESULTS_PATH.write_text(json.dumps(results, indent=2))
    print(json.dumps(a, indent=2))


if __name__ == "__main__":
    main()
