#!/usr/bin/env python3
"""Run composed proofs across tier_10x, tier_100x, real_cms_hcc_30when_fuller, and unseen suites.

Supports parallel stage proving (2 workers) and incremental JSONL checkpointing.
Checks free disk space on the work directory's filesystem before every case and pauses if < 8 GB free.
"""
import argparse
import concurrent.futures
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(HERE))
import compose_dag as CD
import dag_split as DS


def check_disk_gb(path=None):
    st = os.statvfs(path or HERE)
    return (st.f_bavail * st.f_frsize) / (1024 ** 3)


def build_case_parallel(name, expr, workroot: Path, share_subexprs=True, workers=2, verdict=True):
    free_gb = check_disk_gb()
    if free_gb < 8.0:
        raise RuntimeError(f"Disk space below 8 GB free ({free_gb:.2f} GB) — pausing!")

    t0 = time.perf_counter()
    plan = DS.split_expression_dag(expr, share_subexprs=share_subexprs, reuse_slots=True)
    emit_plan_s = round(time.perf_counter() - t0, 3)
    stages = plan["stages"]
    workdir = workroot / name
    workdir.mkdir(parents=True, exist_ok=True)

    # Prove all stages in parallel (each stage crate is independent)
    stage_results = [None] * len(stages)
    if workers <= 1 or len(stages) <= 1:
        for i, st in enumerate(stages):
            sr = CD.CS.build_stage_crate(st["name"], st["expr"], workdir, force=False)
            stage_results[i] = sr
            if not sr["ok"]:
                return {"name": name, "ok": False, "failed": st["name"], "error": sr.get("error", "")[:500]}
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(CD.CS.build_stage_crate, st["name"], st["expr"], workdir, False): i for i, st in enumerate(stages)}
            for fut in concurrent.futures.as_completed(futs):
                i = futs[fut]
                sr = fut.result()
                stage_results[i] = sr
        for i, sr in enumerate(stage_results):
            if not sr["ok"]:
                return {"name": name, "ok": False, "failed": stages[i]["name"], "error": sr.get("error", "")[:500]}

    # Compute instruction count from emitted stage main.rt / lib.rt (or steps)
    CD.generate_dag_kernel_crate(expr, stages, workdir)
    kr = CD.CS.prove_kernel_crate(stages, workdir, verdict=verdict)

    # Verify whole-expression spec identity against emit_nullable.emit_specs
    N = CD.N
    N.NCOL = N.gen.NCOL = 4; N.SHIFT = 0
    wo, wi = N.gen.dag_nodes(expr)
    ws = N.Validity(expr)
    expected_sp = N.emit_specs(expr, CD.SimpleNamespace(spec_order=wo, spec_index=wi, sval=ws, steps=[]))
    actual_sp = (workdir / "kernel/specs.antt").read_text()
    spec_identical = (expected_sp == actual_sp)

    # Prune large intermediate logs/rtg to save disk, keeping .theorem/.bodies/.rti/.rtc/specs.antt/kernel ELF
    for st in stages:
        sd = workdir / st["name"]
        for p in sd.glob("*.rtg"):
            p.unlink(missing_ok=True)

    return {
        "name": name,
        "ok": kr["ok"] and spec_identical,
        "spec_identical": spec_identical,
        "share_subexprs": share_subexprs,
        "n_stages": len(stages),
        "n_vbufs": plan["n_vbufs"],
        "n_slots": plan["n_slots"],
        "max_stage_steps": plan["max_stage_steps"],
        "total_steps": plan["total_steps"],
        "emit_plan_s": emit_plan_s,
        "stage_wall_sum_s": round(sum(s.get("total_sec", 0) for s in stage_results), 3),
        "max_stage_sec": round(max((s.get("total_sec", 0) for s in stage_results), default=0), 3),
        "max_stage_rss_mb": max((s.get("peak_rss_mb", 0) for s in stage_results), default=0),
        "kernel_theorem_s": kr.get("steps", {}).get("theorem", {}).get("sec", 0),
        "kernel_verdict_s": kr.get("steps", {}).get("verdict", {}).get("sec", 0),
        "kernel_wall_s": kr.get("total_sec", 0),
        "kernel_rss_mb": kr.get("peak_rss_mb", 0),
        "run_rc": kr.get("run_rc"),
        "elf_path": str(workdir / "kernel/kernel") if (verdict and kr["ok"]) else None,
        "failed_step": kr.get("failed_step"),
        "error": kr.get("error", "")[:500] if not kr["ok"] else None,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", choices=["tier_10x", "tier_100x", "real_extra", "unseen_med", "unseen_lrg", "all"], required=True)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--workroot", default=str(Path(os.environ.get("CASE_SPLIT_SCRATCH", str(HERE / "work"))) / "builds"))
    ap.add_argument("--out", default=str(HERE / "build_results.jsonl"))
    args = ap.parse_args()

    scale_data = json.loads((BASE / "scale/results/cases.json").read_text())
    unseen_data = json.loads((HERE / "unseen_cases.json").read_text())

    selected = []
    if args.suite in ("tier_10x", "all"):
        # Only stage the 8 failing tier_10x cases (2 passing ones verified monolithically)
        for c in scale_data["cases"]:
            if c["group"] == "tier_10x" and DS.try_monolithic(c["expr"]) is None:
                selected.append((c["name"], "tier_10x", c["expr"]))
    if args.suite in ("real_extra", "all"):
        c = unseen_data["cms_hcc_30_fuller"]
        selected.append((c["name"], "real_extra", c["expr"]))
    if args.suite in ("tier_100x", "all"):
        for c in scale_data["cases"]:
            if c["group"] == "tier_100x":
                selected.append((c["name"], "tier_100x", c["expr"]))
    if args.suite in ("unseen_med", "all"):
        for c in unseen_data["cases"]:
            if c["group"] == "unseen_med":
                selected.append((c["name"], "unseen_med", c["expr"]))
    if args.suite in ("unseen_lrg", "all"):
        for c in unseen_data["cases"]:
            if c["group"] == "unseen_lrg":
                selected.append((c["name"], "unseen_lrg", c["expr"]))

    workroot = Path(args.workroot)
    out_path = Path(args.out)
    done = set()
    if out_path.exists():
        for line in out_path.read_text().splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec.get("ok"):
                    done.add(rec["name"])

    print(f"Suite={args.suite}: {len(selected)} cases ({len(done)} already ok), workers={args.workers}, free={check_disk_gb():.1f}GB", flush=True)
    for name, grp, expr in selected:
        if name in done:
            print(f"  [SKIP] {name} (already ok)", flush=True)
            continue
        t0 = time.perf_counter()
        r = build_case_parallel(name, expr, workroot, share_subexprs=True, workers=args.workers, verdict=True)
        r["group"] = grp
        r["wall_total_s"] = round(time.perf_counter() - t0, 2)
        with out_path.open("a") as f:
            f.write(json.dumps(r) + "\n")
        print(
            f"  [{'OK' if r['ok'] else 'FAIL'}] {name:28s} {r.get('n_stages',0):3d}st {r.get('n_slots',0):2d}sl "
            f"tot_steps={r.get('total_steps',0):4d} k_thm={r.get('kernel_theorem_s',0):5.2f}s k_rss={r.get('kernel_rss_mb',0):6.1f}MB "
            f"wall={r['wall_total_s']:6.1f}s free={check_disk_gb():.1f}GB",
            flush=True,
        )


if __name__ == "__main__":
    main()
