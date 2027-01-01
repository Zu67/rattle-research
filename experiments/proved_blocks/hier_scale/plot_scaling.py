#!/usr/bin/env python3
"""Regenerate scaling.png from the published JSON in this dump.

Reads:
  - study2_results.json (hierarchical cold proofs)
  - ../scalable_pipeline/scale_suite_results.json (flat n_max_probe, including the 20,015-node wall)

Does not need Rattle. Does not change any recorded numbers.
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
HIER_JSON = HERE / "study2_results.json"
FLAT_JSON = HERE.parent / "scalable_pipeline" / "scale_suite_results.json"
OUT = HERE / "scaling.png"


def _xy(points):
    points = sorted(points, key=lambda p: p[0])
    return [p[0] for p in points], [p[1] for p in points]


def load_flat():
    data = json.loads(FLAT_JSON.read_text())
    proved_t, proved_rss, failed_t, failed_rss = [], [], [], []
    for rec in data["n_max_probe"].values():
        n = rec["raw_nodes"]
        t, rss = rec["total_wall_s"], rec["peak_rss_mb"]
        if rec.get("ok"):
            proved_t.append((n, t))
            proved_rss.append((n, rss))
        else:
            failed_t.append((n, t))
            failed_rss.append((n, rss))
    # 1k wide_shared_dag is the same family as n_max_probe, recorded separately.
    part = data["partition_scaling"]["scale_1k_wide_shared_dag"]
    e2e = data["end_to_end_1k"]["scale_1k_wide_shared_dag"]
    proved_t.append((part["raw_nodes"], e2e["total_wall_s"]))
    proved_rss.append((part["raw_nodes"], e2e["peak_rss_mb"]))
    return proved_t, proved_rss, failed_t, failed_rss


def load_hier():
    data = json.loads(HIER_JSON.read_text())
    families = {
        "wall_breaker": data.get("direct_wall_breaker", {}),
        "high_reuse": data.get("irred_ladder", {}),
        "low_reuse": data.get("low_reuse_ladder", {}),
        "unseen": data.get("unseen_suite", {}),
    }
    out = {}
    for name, entries in families.items():
        times, rss = [], []
        for rec in entries.values():
            cold = rec.get("cold") or {}
            if not cold.get("ok"):
                continue
            n = rec["raw_nodes"]
            times.append((n, cold["total_wall_s"]))
            rss.append((n, cold["peak_rss_mb"]))
        out[name] = (times, rss)
    return out


def main():
    flat_t, flat_rss, fail_t, fail_rss = load_flat()
    hier = load_hier()

    fig, (ax_t, ax_m) = plt.subplots(1, 2, figsize=(10.2, 4.4), constrained_layout=True)

    series = [
        ("Flat (wide_shared_dag, proved)", flat_t, flat_rss, dict(color="#4c4c4c", marker="o", ls="-")),
        ("Hierarchical, high-reuse", *hier["high_reuse"], dict(color="#1f4e79", marker="s", ls="-")),
        ("Hierarchical, low-reuse", *hier["low_reuse"], dict(color="#b85c38", marker="^", ls="-")),
        ("Hierarchical, 20,015-node wall-breaker", *hier["wall_breaker"], dict(color="#2e7d32", marker="*", ls="None", ms=14)),
        ("Hierarchical, unseen", *hier["unseen"], dict(color="#6a3d9a", marker="D", ls="None", ms=6)),
    ]

    for label, times, rss, sty in series:
        x, y = _xy(times)
        ax_t.plot(x, y, label=label, **sty)
        x, y = _xy(rss)
        ax_m.plot(x, y, label=label, **sty)

    if fail_t:
        x, y = _xy(fail_t)
        ax_t.plot(x, y, color="#c62828", marker="x", ls="None", ms=9, mew=1.8, label="Flat 20,015-node wall (50M-step limit)")
        x, y = _xy(fail_rss)
        ax_m.plot(x, y, color="#c62828", marker="x", ls="None", ms=9, mew=1.8, label="Flat 20,015-node wall (50M-step limit)")

    ax_t.set_title("Proof wall time vs raw SQL AST node count")
    ax_t.set_xlabel("Raw SQL AST node count")
    ax_t.set_ylabel("Cold proof wall time (s)")
    ax_m.set_title("Peak RSS vs raw SQL AST node count")
    ax_m.set_xlabel("Raw SQL AST node count")
    ax_m.set_ylabel("Peak RSS (MB)")

    for ax in (ax_t, ax_m):
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.grid(True, which="both", ls=":", alpha=0.5)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    handles, labels = ax_t.get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(0.5, -0.04), fontsize=8)
    fig.savefig(OUT, dpi=140, bbox_inches="tight")
    print(f"wrote {OUT} from {HIER_JSON.name} and {FLAT_JSON.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
