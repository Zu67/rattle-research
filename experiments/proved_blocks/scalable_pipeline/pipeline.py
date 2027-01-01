#!/usr/bin/env python3
"""Pillar E: One-command scalable proved compilation pipeline.

Usage:
  python3 pipeline.py build <expr.json> [--out-dir DIR] [--cache-dir DIR]
      [--k-max 8] [--mode dp|greedy] [--fanout 16] [--workers 3] [--threads 2]
      [--diff] [--bench] [--force-flat] [--force-hier]

Outputs:
  - <out-dir>/kernel/kernel        (verified ELF binary from released rattle verdict)
  - <out-dir>/report.json          (full structured provenance, timings, RSS, cache stats, diff/bench)

Local toolchain and work-directory paths from the original run are omitted.
Set RATTLE_BIN, BLOCKS_CACHE, and optionally SCALABLE_PIPELINE_SCRATCH /
SCALABLE_PIPELINE_CACHE_DIR. Full rerun needs the unpublished proved-blocks
composer (see README.md).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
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
    PB / "case_split",
    PB / "staged_composition",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import partitioner as P
import proof_cache as PC
import hierarchical_compose as HC
import wide_stage as WS


def _disk_free_gb(path: Path) -> float:
    st = os.statvfs(str(path))
    return round((st.f_bavail * st.f_frsize) / (1024 ** 3), 2)


def _whole_spec_text(expr) -> str:
    N.NCOL = N.gen.NCOL = 4
    N.SHIFT = 0
    wo, wi = N.gen.dag_nodes(expr)
    ws = N.Validity(expr)
    return N.emit_specs(expr, SimpleNamespace(spec_order=wo, spec_index=wi, sval=ws, steps=[]))


def _subkernel_input_hashes(cname: str, sub_dir: Path, sp: dict, child_deps: dict) -> dict:
    """SHA-256 of the emitted sub-kernel sources plus every child stage artifact it links against."""
    inputs = {
        "src/lib.rt": PC.sha256_file(sub_dir / "src/lib.rt"),
        "specs.antt": PC.sha256_file(sub_dir / "specs.antt"),
        "invariants.antt": PC.sha256_file(sub_dir / "invariants.antt"),
        "proofs.antt": PC.sha256_file(sub_dir / "proofs.antt"),
        "K_sub": sp["K_sub"],
        "children": [
            {
                "crate_name": ls["crate_name"],
                "srcs": list(ls["srcs"]),
                "dst": ls["dst"],
            }
            for ls in sp["local_stages"]
        ],
    }
    child_art = {}
    for cn, d in sorted(child_deps.items()):
        d = Path(d)
        child_art[cn] = {
            ext: PC.sha256_file(d / f"{cn}.{ext}")
            for ext in PC.ARTIFACTS
            if (d / f"{cn}.{ext}").exists()
        }
    inputs["child_artifacts"] = child_art
    return inputs


def build_expression(
    expr,
    name: str,
    out_dir: Path,
    cache_dir: Path,
    k_max: int = 8,
    mode: str = "dp",
    fanout: int = 16,
    k_sub_max: int = 12,
    max_workers: int = 3,
    threads_per_worker: int = 2,
    force_flat: bool = False,
    force_hier: bool = False,
    verdict: bool = True,
    mutation: str | None = None,
) -> dict:
    """Run the full proved staged compilation pipeline for a single expression."""
    t0 = time.perf_counter()
    out_dir = Path(out_dir)
    cache_dir = Path(cache_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    free_gb = _disk_free_gb(out_dir)
    if free_gb < 8.0:
        raise RuntimeError(f"Low disk space ({free_gb} GB free < 8.0 GB threshold)")

    report = {
        "name": name,
        "k_max": k_max,
        "mode": mode,
        "fanout": fanout,
        "toolchain": PC.get_toolchain_hashes(),
        "disk_free_gb_start": free_gb,
        "ok": False,
    }

    # Step 1: Partition
    t_part = time.perf_counter()
    plan = P.partition_expression_dag(expr, k_max=k_max, mode=mode)
    stages = plan["stages"]
    report["partition"] = {
        "sec": round(time.perf_counter() - t_part, 4),
        "n_stages": len(stages),
        "max_K": plan["max_K"],
        "n_slots": plan["n_slots"],
        "est_total_ns": plan["est_total_ns"],
        "stages_meta": [
            {
                "name": st["name"],
                "K": st["K"],
                "steps": st["steps"],
                "n_ops": st["n_ops"],
                "bcasts": st["bcasts"],
                "srcs": list(st["srcs"]),
                "dst": st["dst"],
                "est_ns": st["est_ns"],
            }
            for st in stages
        ],
    }

    # Step 2: Monolithic fast-path if 1 stage with K=4 and no scratch
    if len(stages) == 1 and stages[0]["K"] == 4 and plan["n_slots"] == 0 and mutation is None:
        report["path"] = "monolithic"
        mono_dir = out_dir / "kernel"
        kp = WS.k_params(4)
        t_m = time.perf_counter()
        s = WS.compile_wide_stage(expr, kp)
        WS.emit_wide_stage(s, kp, mono_dir)
        expected_sp = _whole_spec_text(expr)
        report["spec_identical"] = (mono_dir / "specs.antt").read_text() == expected_sp
        kr = HC.prove_crate("kernel", mono_dir, {}, is_lib=False, verdict=verdict, threads=max(1, max_workers * threads_per_worker))
        report["kernel"] = kr
        report["ok"] = bool(kr["ok"] and report["spec_identical"])
        report["total_wall_s"] = round(time.perf_counter() - t0, 3)
        report["peak_rss_mb"] = kr["peak_rss_mb"]
        if report["ok"] and verdict:
            report["binary_path"] = str(mono_dir / "kernel")
            report["binary_sha256"] = PC.sha256_file(mono_dir / "kernel")
        (out_dir / "report.json").write_text(json.dumps(report, indent=2))
        return report

    # Step 3: Prove stages (cached + parallel)
    pr = PC.prove_stages_parallel(
        stages,
        cache_dir,
        max_workers=max_workers,
        threads_per_worker=threads_per_worker,
    )
    report["stage_proof"] = {
        k: pr[k]
        for k in (
            "ok",
            "n_stages",
            "n_distinct",
            "cache_hits_unique",
            "cache_misses_unique",
            "wall_s",
            "serial_cpu_s",
            "parallel_speedup",
            "max_stage_s",
            "max_stage_rss_mb",
            "failed",
        )
    }
    if not pr["ok"]:
        report["failed_phase"] = "stage_proof"
        report["path"] = "undetermined"
        report["total_wall_s"] = round(time.perf_counter() - t0, 3)
        (out_dir / "report.json").write_text(json.dumps(report, indent=2))
        return report

    stage_dep_dirs = {cid: Path(r["entry_dir"]) for cid, r in pr["crates"].items()}
    expected_sp = _whole_spec_text(expr)

    # Step 4: Flat vs Hierarchical Composition
    use_hier = (not force_flat) and (force_hier or len(stages) > fanout)
    hier = HC.group_stages_hierarchically(expr, stages, fanout=fanout, k_sub_max=k_sub_max) if use_hier else None
    if force_hier and hier is None:
        raise RuntimeError(
            f"force_hier=True requested but group_stages_hierarchically returned None "
            f"(n_stages={len(stages)}, fanout={fanout}, k_sub_max={k_sub_max})"
        )
    if use_hier and hier is None:
        report["hier_fallback"] = "group_stages_hierarchically returned None; composed flat"

    if hier is not None:
        report["path"] = "hierarchical"
        sub_dep_dirs = {}
        sub_reports = []
        sub_cache_root = cache_dir / "subkernels"
        sub_cache_root.mkdir(parents=True, exist_ok=True)
        for sp in hier["sub_specs"]:
            cname = sp["crate_name"]
            sd = sub_cache_root / cname
            # Emit the sub-kernel sources first so the cache lookup can compare exact input hashes.
            tmp_sd = out_dir / f"_sub_{cname}"
            if tmp_sd.exists():
                shutil.rmtree(tmp_sd)
            HC.generate_wide_kernel_crate(cname, sp["W_sub"], sp["K_sub"], sp["local_stages"], tmp_sd, is_lib=True)
            child_deps = {ls["crate_name"]: stage_dep_dirs[ls["crate_name"]] for ls in sp["local_stages"]}
            sub_inputs = _subkernel_input_hashes(cname, tmp_sd, sp, child_deps)
            if sd.exists() and PC.verify_cache_entry(sd, cname, sub_inputs, strict=False):
                shutil.rmtree(tmp_sd, ignore_errors=True)
                sub_reports.append({"crate_name": cname, "K_sub": sp["K_sub"], "n_local_stages": sp["n_local_stages"], "ok": True, "cached": True, "total_sec": 0.0, "peak_rss_mb": 0.0})
                sub_dep_dirs[cname] = sd
                continue
            sr = HC.prove_crate(cname, tmp_sd, child_deps, is_lib=True, verdict=False, threads=4)
            sub_reports.append({
                "crate_name": cname,
                "K_sub": sp["K_sub"],
                "n_local_stages": sp["n_local_stages"],
                "ok": sr["ok"],
                "cached": False,
                "total_sec": sr["total_sec"],
                "peak_rss_mb": sr["peak_rss_mb"],
                "failed_step": sr.get("failed_step"),
            })
            if not sr["ok"]:
                report["sub_kernels"] = sub_reports
                report["failed_phase"] = "sub_kernel"
                report["error"] = sr.get("error", "")[:2000]
                report["total_wall_s"] = round(time.perf_counter() - t0, 3)
                (out_dir / "report.json").write_text(json.dumps(report, indent=2))
                return report
            outputs = {f"{cname}.{ext}": PC.sha256_file(tmp_sd / f"{cname}.{ext}") for ext in PC.ARTIFACTS}
            manifest = {
                "crate_name": cname,
                "kind": "subkernel",
                "K_sub": sp["K_sub"],
                "toolchain": PC.get_toolchain_hashes(),
                "inputs": sub_inputs,
                "outputs": outputs,
                "steps": {k: v.get("sec") for k, v in sr.get("steps", {}).items()},
                "total_sec": sr["total_sec"],
                "peak_rss_mb": sr["peak_rss_mb"],
            }
            (tmp_sd / "manifest.json").write_text(json.dumps(manifest, indent=2))
            sd = PC.publish_cache_entry(tmp_sd, sd, cname, sub_inputs, sub_cache_root)
            sub_dep_dirs[cname] = sd

        report["sub_kernels"] = sub_reports
        kdir = out_dir / "kernel"
        top_stages = hier["top_stages"]
        if mutation == "mut_subkernel_spec_mismatch" and len(top_stages) >= 2:
            top_stages = [dict(x) for x in top_stages]
            top_stages[0]["crate_name"] = top_stages[1]["crate_name"]
        HC.generate_wide_kernel_crate("kernel", expr, 4, top_stages, kdir, is_lib=False, mutation=mutation)
        report["spec_identical"] = (kdir / "specs.antt").read_text() == expected_sp
        all_trans = {**stage_dep_dirs, **sub_dep_dirs}
        kr = HC.prove_crate("kernel", kdir, sub_dep_dirs, is_lib=False, verdict=verdict, all_transitive_deps=all_trans, threads=4)
    else:
        report["path"] = "flat"
        kdir = out_dir / "kernel"
        HC.generate_wide_kernel_crate("kernel", expr, 4, stages, kdir, is_lib=False, mutation=mutation)
        report["spec_identical"] = (kdir / "specs.antt").read_text() == expected_sp
        kr = HC.prove_crate("kernel", kdir, stage_dep_dirs, is_lib=False, verdict=verdict, threads=4)

    report["kernel"] = kr
    report["ok"] = bool(kr["ok"] and report["spec_identical"])
    report["total_wall_s"] = round(time.perf_counter() - t0, 3)
    sub_rss = max((s["peak_rss_mb"] for s in report.get("sub_kernels", [])), default=0.0)
    report["peak_rss_mb"] = max(pr["max_stage_rss_mb"], sub_rss, kr["peak_rss_mb"])
    if report["ok"] and verdict:
        report["binary_path"] = str(kdir / "kernel")
        report["binary_sha256"] = PC.sha256_file(kdir / "kernel")
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    return report


def main():
    ap = argparse.ArgumentParser(description="Scalable proved staged compilation pipeline")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("expr_json", help="Path to JSON file containing expression or {name, expr}")
    b.add_argument("--out-dir", default="/tmp/scalable_build")
    b.add_argument("--cache-dir", default=os.environ.get("SCALABLE_PIPELINE_CACHE_DIR", str(Path(os.environ.get("SCALABLE_PIPELINE_SCRATCH", str(HERE / "work"))) / "proof_cache")))
    b.add_argument("--k-max", type=int, default=8)
    b.add_argument("--mode", choices=["dp", "greedy"], default="dp")
    b.add_argument("--fanout", type=int, default=16)
    b.add_argument("--workers", type=int, default=3)
    b.add_argument("--threads", type=int, default=2)
    b.add_argument("--force-flat", action="store_true")
    b.add_argument("--force-hier", action="store_true")
    b.add_argument("--no-verdict", action="store_true")
    args = ap.parse_args()

    data = json.loads(Path(args.expr_json).read_text())
    if isinstance(data, dict) and "expr" in data:
        expr = data["expr"]
        name = data.get("name", Path(args.expr_json).stem)
    else:
        expr = data
        name = Path(args.expr_json).stem

    rep = build_expression(
        expr,
        name=name,
        out_dir=Path(args.out_dir),
        cache_dir=Path(args.cache_dir),
        k_max=args.k_max,
        mode=args.mode,
        fanout=args.fanout,
        max_workers=args.workers,
        threads_per_worker=args.threads,
        force_flat=args.force_flat,
        force_hier=args.force_hier,
        verdict=not args.no_verdict,
    )
    print(json.dumps({
        "name": rep["name"],
        "ok": rep["ok"],
        "path": rep.get("path"),
        "spec_identical": rep.get("spec_identical"),
        "n_stages": rep["partition"]["n_stages"],
        "max_K": rep["partition"]["max_K"],
        "n_slots": rep["partition"]["n_slots"],
        "total_wall_s": rep["total_wall_s"],
        "peak_rss_mb": rep.get("peak_rss_mb"),
        "binary_sha256": rep.get("binary_sha256"),
    }, indent=2))
    sys.exit(0 if rep["ok"] else 1)


if __name__ == "__main__":
    main()
