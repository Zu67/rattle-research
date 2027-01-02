#!/usr/bin/env python3
"""Run all 6 mandatory negative controls for the scalable proved pipeline."""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
for p in (HERE, BASE / "case_split", BASE / "staged_composition", BASE / "lib", BASE.parent / "verified_compiler"):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pipeline as PIPE
import proof_cache as PC
import hierarchical_compose as HC
import diff_and_bench as DAB

SP_SCRATCH = Path(os.environ.get("SCALABLE_PIPELINE_SCRATCH", str(HERE / "work")))
CACHE_DIR = Path(os.environ.get("SCALABLE_PIPELINE_CACHE_DIR", str(SP_SCRATCH / "proof_cache")))
NEG_ROOT = Path(os.environ.get("SCALABLE_PIPELINE_NEG_ROOT", str(SP_SCRATCH / "neg_controls")))
if NEG_ROOT.exists():
    shutil.rmtree(NEG_ROOT)
NEG_ROOT.mkdir(parents=True)

cases = DAB.load_all_cases()
expr = cases["t100x_chain_04"]["expr"]  # 21 stages, 3 slots, cached!

results = {}

# 1-4 & 6: Pipeline mutation controls
for mut, use_hier in (
    ("mut_wrong_cut", False),
    ("mut_stale_slot", False),
    ("mut_validity_mixup", False),
    ("mut_subkernel_spec_mismatch", True),
    ("mut_tail_offby1", False),
):
    rep = PIPE.build_expression(
        expr,
        name=f"neg_{mut}",
        out_dir=NEG_ROOT / mut,
        cache_dir=CACHE_DIR,
        k_max=8,
        mode="dp",
        fanout=7,
        max_workers=3,
        threads_per_worker=2,
        force_flat=not use_hier,
        force_hier=use_hier,
        verdict=True,
        mutation=mut,
    )
    rejected = not rep["ok"]
    failed_step = rep.get("kernel", {}).get("failed_step") or rep.get("failed_phase")
    err_snip = (rep.get("kernel", {}).get("error") or rep.get("error") or "")[:300]
    path = rep.get("path")
    results[mut] = {"rejected": rejected, "path": path, "failed_step": failed_step, "error_snippet": err_snip}
    if use_hier:
        results[mut]["sub_kernels"] = [
            {"crate_name": s.get("crate_name"), "ok": s.get("ok"), "cached": s.get("cached")}
            for s in rep.get("sub_kernels", [])
        ]
    print(f"  [NEG] {mut:30s} rejected={rejected} path={path} step={failed_step}", flush=True)
    assert rejected, f"CRITICAL: {mut} WAS NOT REJECTED!"
    expected_path = "hierarchical" if use_hier else "flat"
    assert path == expected_path, f"CRITICAL: {mut} ran on path={path!r}, expected {expected_path!r}"

# 5a: mut_cache_poison (manifest integrity check)
poison_cache = NEG_ROOT / "poison_cache"
poison_cache.mkdir()
# Copy one valid cached stage entry and tamper its .bodies file
sample_entry = next(d for d in CACHE_DIR.iterdir() if d.is_dir() and d.name.startswith("st_") and (d / "manifest.json").exists())
dst_entry = poison_cache / sample_entry.name
shutil.copytree(sample_entry, dst_entry)
bodies_f = dst_entry / f"{sample_entry.name}.bodies"
orig_bytes = bodies_f.read_bytes()
tampered = bytearray(orig_bytes)
tampered[len(tampered) // 2] ^= 0xFF
bodies_f.write_bytes(bytes(tampered))

manifest_caught = False
try:
    PC.verify_cache_entry(dst_entry, sample_entry.name, json.loads((dst_entry / "manifest.json").read_text())["inputs"], strict=True)
except PC.CacheIntegrityError as e:
    manifest_caught = True
    manifest_err = str(e)[:250]

# 5b: mut_cache_poison_verdict (bypass manifest check, feed tampered .theorem directly to rattle verdict!)
kdir = SP_SCRATCH / "priority_builds/t100x_chain_04/kernel"
# Tamper the .theorem of sample_entry and run rattle verdict on t100x_chain_04 with tampered dep
tamper_dep_dir = NEG_ROOT / "tamper_dep"
shutil.copytree(sample_entry, tamper_dep_dir)
thm_f = tamper_dep_dir / f"{sample_entry.name}.theorem"
tbytes = bytearray(thm_f.read_bytes())
tbytes[min(64, len(tbytes) - 1)] ^= 0xFF
thm_f.write_bytes(bytes(tbytes))

# Build a fresh verdict call using tampered theorem
import partitioner as P
plan = P.partition_expression_dag(expr, k_max=8, mode="dp")
pr = PC.prove_stages_parallel(plan["stages"], CACHE_DIR, max_workers=1, threads_per_worker=1)
dep_dirs = {cid: Path(r["entry_dir"]) for cid, r in pr["crates"].items()}
target_cid = next(cid for cid in dep_dirs if cid == sample_entry.name) if sample_entry.name in dep_dirs else next(iter(dep_dirs))
if target_cid != sample_entry.name:
    shutil.rmtree(tamper_dep_dir)
    shutil.copytree(dep_dirs[target_cid], tamper_dep_dir)
    thm_f = tamper_dep_dir / f"{target_cid}.theorem"
    tbytes = bytearray(thm_f.read_bytes())
    tbytes[min(64, len(tbytes) - 1)] ^= 0xFF
    thm_f.write_bytes(bytes(tbytes))
dep_dirs[target_cid] = tamper_dep_dir
vdir = NEG_ROOT / "verdict_tamper"
HC.generate_wide_kernel_crate("kernel", expr, 4, plan["stages"], vdir, is_lib=False)
vr = HC.prove_crate("kernel", vdir, dep_dirs, is_lib=False, verdict=True, threads=4)
verdict_caught = not vr["ok"]

results["mut_cache_poison"] = {
    "rejected": bool(manifest_caught and verdict_caught),
    "manifest_integrity_caught": manifest_caught,
    "manifest_error": manifest_err if manifest_caught else None,
    "rattle_verdict_tampered_theorem_caught": verdict_caught,
    "verdict_failed_step": vr.get("failed_step"),
}
print(f"  [NEG] {'mut_cache_poison':30s} rejected={results['mut_cache_poison']['rejected']} (manifest={manifest_caught}, verdict={verdict_caught})", flush=True)
assert results["mut_cache_poison"]["rejected"]

(HERE / "negative_controls.json").write_text(json.dumps(results, indent=2))
print("\nALL 6/6 NEGATIVE CONTROLS REJECTED!", flush=True)
