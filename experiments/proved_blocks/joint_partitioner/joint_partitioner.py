#!/usr/bin/env python3
"""Study 3: Joint Proof-Cost & Runtime DAG Partitioner with Calibrated LOO-CV Model and Pareto Frontier.

Extends scalable_pipeline/partitioner.py by jointly modeling:
  1. Runtime cost (est_run_ns, Core-2 ns/row)
  2. Stage proof wall time (est_stage_proof_s) & peak RSS (est_stage_rss_mb)
  3. Top-level kernel composition proof wall time (est_kernel_proof_s) & peak RSS (est_kernel_rss_mb)
  4. Canonical stage deduplication & parallel worker scaling

Supports weighted objective J(P; lambda) and hard proof budgets (budget_proof_s, budget_rss_mb).
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import sys
from pathlib import Path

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

import emit_nullable as N
import partitioner as P
import wide_stage as WS


def count_ifs(e) -> int:
    k = e[0]
    if k in ("col", "const", "vbuf"):
        return 0
    if k in ("add", "sub", "mul"):
        return count_ifs(e[1]) + count_ifs(e[2])
    if k == "if":
        return 1 + count_ifs(e[2]) + count_ifs(e[3])
    return 0


def _solve_linear(A: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for small dense systems."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        M[col], M[piv] = M[piv], M[col]
        if abs(M[col][col]) < 1e-12:
            continue
        inv = 1.0 / M[col][col]
        for j in range(col, n + 1):
            M[col][j] *= inv
        for r in range(n):
            if r != col and abs(M[r][col]) > 1e-15:
                f = M[r][col]
                for j in range(col, n + 1):
                    M[r][j] -= f * M[col][j]
    return [M[i][n] for i in range(n)]


def fit_ridge_ols(X: list[list[float]], y: list[float], ridge: float = 1e-4) -> list[float]:
    """Fit linear model y ~ X @ w with tiny ridge regularization on non-intercept features."""
    p = len(X[0])
    XtX = [[0.0] * p for _ in range(p)]
    Xty = [0.0] * p
    for row, yi in zip(X, y):
        for i in range(p):
            Xty[i] += row[i] * yi
            for j in range(p):
                XtX[i][j] += row[i] * row[j]
    for i in range(1, p):
        XtX[i][i] += ridge
    return _solve_linear(XtX, Xty)


def eval_regression_metrics(y_true: list[float], y_pred: list[float]) -> dict:
    n = len(y_true)
    if n == 0:
        return {"n": 0, "r2": 0.0, "mape_pct": 0.0, "mae": 0.0, "max_abs_err": 0.0}
    mean_y = sum(y_true) / n
    ss_tot = sum((y - mean_y) ** 2 for y in y_true)
    ss_res = sum((y - yp) ** 2 for y, yp in zip(y_true, y_pred))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-12 else 1.0
    apes = [abs(y - yp) / max(1e-9, abs(y)) for y, yp in zip(y_true, y_pred)]
    aes = [abs(y - yp) for y, yp in zip(y_true, y_pred)]
    return {
        "n": n,
        "r2": round(r2, 4),
        "mape_pct": round(100.0 * sum(apes) / n, 2),
        "mae": round(sum(aes) / n, 4),
        "max_abs_err": round(max(aes), 4),
    }


def loocv_linear(X: list[list[float]], y: list[float], ridge: float = 1e-4, clamp_min: float = 0.0) -> tuple[list[float], dict, dict]:
    """Fit full-data weights and compute exact Leave-One-Out CV predictions and metrics."""
    w_full = fit_ridge_ols(X, y, ridge=ridge)
    in_preds = [max(clamp_min, sum(wi * xi for wi, xi in zip(w_full, row))) for row in X]
    loo_preds = []
    n = len(y)
    for i in range(n):
        X_tr = X[:i] + X[i + 1 :]
        y_tr = y[:i] + y[i + 1 :]
        wi = fit_ridge_ols(X_tr, y_tr, ridge=ridge)
        pred = max(clamp_min, sum(wj * xj for wj, xj in zip(wi, X[i])))
        loo_preds.append(pred)
    return w_full, eval_regression_metrics(y, in_preds), eval_regression_metrics(y, loo_preds)


def stage_features(steps: int, n_ops: int, K: int, n_if: int, bcasts: int) -> list[float]:
    # [1, steps, (steps/100)^2, n_ops, K-4, n_if, bcasts]
    return [1.0, float(steps), (steps / 100.0) ** 2, float(n_ops), float(K - 4), float(n_if), float(bcasts)]


def kernel_features(n_stages: int, raw_nodes: int, n_slots: int) -> list[float]:
    # [1, n_stages, raw_nodes/100, n_slots]
    return [1.0, float(n_stages), raw_nodes / 100.0, float(n_slots)]


def run_features(n_stages: int, total_steps: int, total_in: int, total_bcasts: int) -> list[float]:
    return [1.0, float(n_stages), float(total_steps), float(total_in), float(total_bcasts)]


class JointCostModel:
    """Calibrated joint predictor for stage proof time/RSS, kernel proof time/RSS, and Core-2 runtime."""

    def __init__(self, params: dict):
        self.w_stage_s = params["w_stage_s"]
        self.w_stage_rss = params["w_stage_rss"]
        self.w_kernel_s = params["w_kernel_s"]
        self.w_kernel_rss = params["w_kernel_rss"]
        self.w_run_ns = params["w_run_ns"]
        self.parallel_eff = params.get("parallel_eff", 0.85)

    def pred_stage_proof_s(self, steps: int, n_ops: int, K: int, n_if: int, bcasts: int) -> float:
        f = stage_features(steps, n_ops, K, n_if, bcasts)
        return max(0.5, sum(w * x for w, x in zip(self.w_stage_s, f)))

    def pred_stage_rss_mb(self, steps: int, n_ops: int, K: int, n_if: int, bcasts: int) -> float:
        f = stage_features(steps, n_ops, K, n_if, bcasts)
        return max(400.0, sum(w * x for w, x in zip(self.w_stage_rss, f)))

    def pred_kernel_proof_s(self, n_stages: int, raw_nodes: int, n_slots: int) -> float:
        f = kernel_features(n_stages, raw_nodes, n_slots)
        return max(1.0, sum(w * x for w, x in zip(self.w_kernel_s, f)))

    def pred_kernel_rss_mb(self, n_stages: int, raw_nodes: int, n_slots: int) -> float:
        f = kernel_features(n_stages, raw_nodes, n_slots)
        return max(500.0, sum(w * x for w, x in zip(self.w_kernel_rss, f)))

    def pred_run_ns(self, n_stages: int, total_steps: int, total_in: int, total_bcasts: int) -> float:
        f = run_features(n_stages, total_steps, total_in, total_bcasts)
        return max(0.1, sum(w * x for w, x in zip(self.w_run_ns, f)))

    def predict_plan(self, plan: dict, raw_nodes: int, max_workers: int = 3) -> dict:
        """Predict cold proof wall time, peak RSS, and Core-2 ns/row for a partitioned plan."""
        stages = plan["stages"]
        n_stages = len(stages)
        # Monolithic fast-path (1 stage, K=4, 0 slots): no separate stage crate, just kernel
        if n_stages == 1 and stages[0]["K"] == 4 and plan["n_slots"] == 0:
            st = stages[0]
            nif = count_ifs(st["expr"])
            p_s = self.pred_stage_proof_s(st["steps"], st["n_ops"], st["K"], nif, st["bcasts"])
            p_rss = self.pred_stage_rss_mb(st["steps"], st["n_ops"], st["K"], nif, st["bcasts"])
            r_ns = self.pred_run_ns(1, st["steps"], st["n_in"], st["bcasts"])
            return {
                "est_cold_proof_s": round(p_s, 3),
                "est_stage_proof_s": round(p_s, 3),
                "est_kernel_proof_s": 0.0,
                "est_peak_rss_mb": round(p_rss, 1),
                "est_run_ns": round(r_ns, 4),
                "n_distinct_est": 1,
            }

        # Deduplicate canonical stage expressions
        seen = {}
        stage_times = []
        max_st_rss = 0.0
        for st in stages:
            sig = json.dumps([st["K"], st["expr"]], separators=(",", ":"))
            if sig not in seen:
                nif = count_ifs(st["expr"])
                ts = self.pred_stage_proof_s(st["steps"], st["n_ops"], st["K"], nif, st["bcasts"])
                rs = self.pred_stage_rss_mb(st["steps"], st["n_ops"], st["K"], nif, st["bcasts"])
                seen[sig] = (ts, rs)
                stage_times.append(ts)
                if rs > max_st_rss:
                    max_st_rss = rs

        n_dist = len(stage_times)
        # Makespan approximation for max_workers parallel provers
        if n_dist == 0:
            st_wall = 0.0
        else:
            workers = min(max_workers, n_dist)
            st_wall = max(max(stage_times), sum(stage_times) / (workers * self.parallel_eff))

        k_s = self.pred_kernel_proof_s(n_stages, raw_nodes, plan["n_slots"])
        k_rss = self.pred_kernel_rss_mb(n_stages, raw_nodes, plan["n_slots"])
        total_steps = sum(st["steps"] for st in stages)
        total_in = sum(st["n_in"] for st in stages)
        total_bcasts = sum(st["bcasts"] for st in stages)
        r_ns = self.pred_run_ns(n_stages, total_steps, total_in, total_bcasts)

        return {
            "est_cold_proof_s": round(st_wall + k_s, 3),
            "est_stage_proof_s": round(st_wall, 3),
            "est_kernel_proof_s": round(k_s, 3),
            "est_peak_rss_mb": round(max(max_st_rss, k_rss), 1),
            "est_run_ns": round(r_ns, 4),
            "n_distinct_est": n_dist,
        }


def plan_signature(plan: dict) -> str:
    """Stable hash of a partition plan's stage structure (for deduplicating identical Pareto configs)."""
    sig_obj = [
        (st["K"], st["steps"], st["n_ops"], list(st["srcs"]), st["dst"], st["whole_node_idx"])
        for st in plan["stages"]
    ]
    return hashlib.sha256(json.dumps(sig_obj, separators=(",", ":")).encode()).hexdigest()[:16]


def partition_with_config(
    expr,
    max_stage_steps: int = 250,
    k_max: int = 8,
    mode: str = "dp",
    share_subexprs: bool = True,
    weights: dict | None = None,
) -> dict:
    """Run partitioner.partition_expression_dag with explicit (max_stage_steps, k_max, mode, weights)."""
    return P.partition_expression_dag(
        expr,
        k_max=k_max,
        max_stage_steps=max_stage_steps,
        max_mono_steps=max_stage_steps,
        mode=mode,
        share_subexprs=share_subexprs,
        weights=(weights if weights is not None else P.DEFAULT_COST_WEIGHTS),
    )


def explore_pareto(
    expr,
    model: JointCostModel,
    max_workers: int = 3,
    budget_proof_s: float | None = None,
    budget_rss_mb: float | None = None,
) -> dict:
    """Sweep partitioning knobs + weighted runtime/proof-cost objectives and extract the Pareto frontier."""
    N.NCOL = N.gen.NCOL = 4
    raw_nodes = len(N.gen.dag_nodes(expr)[0])

    # Baseline runtime-only partitioner (scalable_pipeline default: dp, max_stage_steps=250, k_max=8)
    base_plan = partition_with_config(expr, max_stage_steps=250, k_max=8, mode="dp", share_subexprs=True)
    base_pred = model.predict_plan(base_plan, raw_nodes, max_workers=max_workers)
    base_sig = plan_signature(base_plan)

    # Sweep grid covering step caps, K caps, modes, and stage-penalty weights (proxy for lambda)
    step_caps = [35, 50, 70, 95, 125, 165, 210, 250]
    k_caps = [4, 6, 8]
    # Weight profiles: emphasize fewer stages (runtime) vs smaller stages (proof cost)
    weight_profiles = [
        ("runtime_default", P.DEFAULT_COST_WEIGHTS),
        ("proof_balanced", {"alpha_stage": 0.045, "alpha_step": 0.012, "alpha_in": 0.008, "alpha_bcast": 0.013}),
        ("proof_heavy", {"alpha_stage": 0.015, "alpha_step": 0.025, "alpha_in": 0.006, "alpha_bcast": 0.010}),
    ]

    candidates_by_sig = {}

    def record(plan, cfg):
        sig = plan_signature(plan)
        if sig in candidates_by_sig:
            return
        pred = model.predict_plan(plan, raw_nodes, max_workers=max_workers)
        candidates_by_sig[sig] = {
            "sig": sig,
            "cfg": cfg,
            "n_stages": len(plan["stages"]),
            "max_K": plan["max_K"],
            "n_slots": plan["n_slots"],
            "max_steps": max(st["steps"] for st in plan["stages"]),
            "total_steps": sum(st["steps"] for st in plan["stages"]),
            "pred": pred,
            "plan": plan,
            "is_baseline": (sig == base_sig),
        }

    record(base_plan, {"max_stage_steps": 250, "k_max": 8, "mode": "dp", "weight_profile": "runtime_default", "share_subexprs": True})

    for sc in step_caps:
        for km in k_caps:
            for mode in ("dp", "greedy"):
                for wp_name, wp in weight_profiles:
                    if mode == "greedy" and wp_name != "runtime_default":
                        continue
                    try:
                        pl = partition_with_config(expr, max_stage_steps=sc, k_max=km, mode=mode, share_subexprs=True, weights=wp)
                    except Exception:
                        continue
                    record(pl, {"max_stage_steps": sc, "k_max": km, "mode": mode, "weight_profile": wp_name, "share_subexprs": True})

    all_cands = list(candidates_by_sig.values())

    # Extract non-dominated Pareto frontier over (est_cold_proof_s, est_run_ns)
    pareto = []
    for c in all_cands:
        cp = c["pred"]["est_cold_proof_s"]
        cr = c["pred"]["est_run_ns"]
        dominated = False
        for o in all_cands:
            if o["sig"] == c["sig"]:
                continue
            op = o["pred"]["est_cold_proof_s"]
            or_ = o["pred"]["est_run_ns"]
            if op <= cp + 1e-6 and or_ <= cr + 1e-6 and (op < cp - 1e-6 or or_ < cr - 1e-6):
                dominated = True
                break
        if not dominated:
            pareto.append(c)

    pareto.sort(key=lambda c: (c["pred"]["est_cold_proof_s"], c["pred"]["est_run_ns"]))

    # Weighted-objective scalarization J(lambda) for lambda in {0.0, 0.25, 0.5, 0.75, 1.0}
    ref_run = max(1e-6, base_pred["est_run_ns"])
    ref_proof = max(1e-6, base_pred["est_cold_proof_s"])
    lambda_picks = {}
    for lam in (0.0, 0.25, 0.5, 0.75, 1.0):
        best = min(
            all_cands,
            key=lambda c: (1.0 - lam) * (c["pred"]["est_run_ns"] / ref_run) + lam * (c["pred"]["est_cold_proof_s"] / ref_proof),
        )
        lambda_picks[str(lam)] = best["sig"]

    # Budget selection if requested
    budget_pick = None
    if budget_proof_s is not None or budget_rss_mb is not None:
        feasible = [
            c for c in all_cands
            if (budget_proof_s is None or c["pred"]["est_cold_proof_s"] <= budget_proof_s)
            and (budget_rss_mb is None or c["pred"]["est_peak_rss_mb"] <= budget_rss_mb)
        ]
        if feasible:
            chosen = min(feasible, key=lambda c: c["pred"]["est_run_ns"])
            budget_pick = {"feasible": True, "sig": chosen["sig"], "cfg": chosen["cfg"], "pred": chosen["pred"]}
        else:
            chosen = min(all_cands, key=lambda c: (c["pred"]["est_cold_proof_s"], c["pred"]["est_run_ns"]))
            budget_pick = {"feasible": False, "sig": chosen["sig"], "cfg": chosen["cfg"], "pred": chosen["pred"]}

    return {
        "raw_nodes": raw_nodes,
        "n_distinct_plans": len(all_cands),
        "baseline_sig": base_sig,
        "baseline_pred": base_pred,
        "pareto": pareto,
        "all_cands": candidates_by_sig,
        "lambda_picks": lambda_picks,
        "budget_pick": budget_pick,
    }
