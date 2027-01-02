#!/usr/bin/env python3
"""Study 4: End-to-End Verified Range-Lookup + Scalable Pipeline.

Flow:
  1. Untrusted range-lookup pass: orig_expr -> rl_expr (+ proof certificate DAG).
     (If range-lookup does not fire, delegates directly to prestage_pipeline.)
  2. Partition & prove rl_expr via scalable_pipeline (wide stages + verified proof cache).
     - If rl_expr fits in 1 stage with K=4 and srcs=[0,1,2,3]: that single proved AVX-512
       stage crate IS the Simp crate directly (zero scratch buffers, zero chunk-loop overhead).
     - If rl_expr needs >=2 stages (or K<4): compose them into a proved library crate rl_k.
  3. Top-level binary crate kernel:
     - kernel/specs.antt is BYTE-IDENTICAL to emit_nullable.emit_specs(orig_expr).
     - kernel/proofs.antt proves Simp.case_row == S.case_row and Simp.valid_row == S.valid_row
       and chains them into case_batch-returns.
  4. Released rattle verdict (default 50M step limit, 0 axioms/admits/escapes).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (
    HERE,
    PB / "prestage_simplify",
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
import proof_cache as PC
import hierarchical_compose as HC
import prestage_pipeline as PP
import range_lookup_ext as RL
import emit_range_proof_ext as ERP


def generate_rl_wrapper_kernel_crate(
    orig_expr,
    rl_res: dict,
    simp_crate_name: str,
    out_dir: Path,
):
    """Generate top-level kernel crate proving Simp == Orig against byte-identical orig specs."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "src").mkdir(parents=True, exist_ok=True)

    N.NCOL = N.gen.NCOL = 4
    N.SHIFT = 0
    orig_order, orig_index = N.gen.dag_nodes(orig_expr)
    orig_sval = N.Validity(orig_expr)
    orig_sp = N.emit_specs(
        orig_expr,
        SimpleNamespace(spec_order=orig_order, spec_index=orig_index, sval=orig_sval, steps=[]),
    )
    (out_dir / "specs.antt").write_text(orig_sp)

    rl_expr = rl_res["rewritten"]
    rl_order, rl_index = N.gen.dag_nodes(rl_expr)
    rl_sval = N.Validity(rl_expr)

    rt_src = f"""#![dialect(Rust)]
#![targets("x86_64-linux")]

ghost {{ from native.List use length }};
ghost {{ from Prim.Native.Nat use ℕ }};
ghost {{ from std.Path use ◌≡◌ }};

#[total]
#[never_panics]
#[inline(never)]
pub fn case_batch(
    out: &mut [i32],
    c0: &[i32], c1: &[i32], c2: &[i32], c3: &[i32],
    outv: &mut [u16],
    v0: &[u16], v1: &[u16], v2: &[u16], v3: &[u16],
)
    requires {{
        (length out.old ≡ length c0.now)
        × (length c0.now ≡ length c1.now)
        × (length c1.now ≡ length c2.now)
        × (length c2.now ≡ length c3.now)
        × (length out.old % 16 ≡ 0)
        × (length outv.old * 16 ≡ length out.old)
        × (length v0.now * 16 ≡ length out.old)
        × (length v1.now * 16 ≡ length out.old)
        × (length v2.now * 16 ≡ length out.old)
        × (length v3.now * 16 ≡ length out.old)
    }}
    ensures {{ specs.case_batch_post c0.now c1.now c2.now c3.now v0.now v1.now v2.now v3.now out.new outv.new }}
{{
    {simp_crate_name}::case_batch(out, c0, c1, c2, c3, outv, v0, v1, v2, v3);
}}

fn main() -> u8 {{
    let c0 = [1i32; 32];
    let c1 = [2i32; 32];
    let c2 = [3i32; 32];
    let c3 = [4i32; 32];
    let v0 = [65535u16; 2];
    let v1 = [65535u16; 2];
    let v2 = [65535u16; 2];
    let v3 = [65535u16; 2];
    let mut out = [0i32; 32];
    let mut outv = [0u16; 2];
    case_batch(&mut out, &c0, &c1, &c2, &c3, &mut outv, &v0, &v1, &v2, &v3);
    0
}}
"""
    (out_dir / "src" / "main.rt").write_text(rt_src)

    equiv_code, mod_imports = ERP.emit_direct_rl_proof(
        rl_res,
        orig_order, orig_index, orig_sval,
        rl_order, rl_index, rl_sval,
        simp_alias="Simp",
    )
    mod_import_line = ""
    if mod_imports:
        mod_import_line = f"from RattleIntegers.Integer use modulo\nfrom RattleIntegers.Proofs.Modulo use {', '.join(sorted(mod_imports))}\nfrom Prim.Native.Nat use ◌^◌\n"

    inv_antt = """from RattleGenerated.Prelude use ThisTarget
mod invariants ⦃this_target : ThisTarget⦄ where
"""
    (out_dir / "invariants.antt").write_text(inv_antt)

    proofs_antt = f"""from RattleGenerated.Prelude use ThisTarget
mod proofs ⦃this_target : ThisTarget⦄ where

from Prim.Native.Nat use ℕ, ◌<◌, ◌%◌, ◌*◌
from RattleGenerated.Prelude use Bool, List, ℤ, pos, ◌+ℤ◌, ◌-ℤ◌, ◌*ℤ◌
from Rattle.core.specs.Numbers.Int use wrapped
from RattleIntegers.Integer use ltb_ℤ, negsuc, neg_ℤ
{mod_import_line}from native.List use length
from std.Bool use cond, true, false, ◌&&◌
from std.Logic use inl, inr, ◌⊎◌
from std.Path use ap, refl, subst, sym, ◌∙◌, ◌≡◌
from CaseBlocks.Simp use wrap32_idem
from Rattle.kernel.crate.needs use case_batch-returns-goal
use Rattle.kernel.specs as S
use Rattle.{simp_crate_name}.specs as Simp

pub from Rattle.core.specs.Lemmas.Auto use with_lists as default_tactic

wrap32_cond : (p : Bool) (a b : ℤ)
    → wrapped 32 a ≡ a → wrapped 32 b ≡ b
    → wrapped 32 (cond p a b) ≡ cond p a b
wrap32_cond true  a b ha hb = ha
wrap32_cond false a b ha hb = hb

{equiv_code}

pub case_batch-returns {{𝓁}} : case_batch-returns-goal {{𝓁}}
unfolding S.case_batch_post Simp.case_batch_post
case_batch-returns it =
    let p = it.case_batch.ensures.value in
    let l0 : length it.borrow-case_batch.new ≡ length it.args.out.new =
        omega only (it.borrow-case_batch.length, it.ranges.out-last_length) in
    ( (λ k hk.
        let lc0 = S.lane it.args.c0.now k in
        let lc1 = S.lane it.args.c1.now k in
        let lc2 = S.lane it.args.c2.now k in
        let lc3 = S.lane it.args.c3.now k in
        let lb0 = S.nb it.args.v0.now k in
        let lb1 = S.nb it.args.v1.now k in
        let lb2 = S.nb it.args.v2.now k in
        let lb3 = S.nb it.args.v3.now k in
        ap (λ xs. S.lane xs k) it.end-out
        ∙ p.0 k (subst (λ m. k < m) (sym l0) hk)
        ∙ simp_eq_orig_val lc0 lc1 lc2 lc3 lb0 lb1 lb2 lb3)
    , (λ k hk.
        let lc0 = S.lane it.args.c0.now k in
        let lc1 = S.lane it.args.c1.now k in
        let lc2 = S.lane it.args.c2.now k in
        let lc3 = S.lane it.args.c3.now k in
        let lb0 = S.nb it.args.v0.now k in
        let lb1 = S.nb it.args.v1.now k in
        let lb2 = S.nb it.args.v2.now k in
        let lb3 = S.nb it.args.v3.now k in
        ap (λ xs. S.nb xs k) it.end-outv
        ∙ p.1 k (subst (λ m. k < m) (sym l0) hk)
        ∙ simp_eq_orig_valid lc0 lc1 lc2 lc3 lb0 lb1 lb2 lb3) )
"""
    (out_dir / "proofs.antt").write_text(proofs_antt)


def _build_inner(
    expr,
    name: str,
    out_dir: Path,
    cache_dir: Path,
    k_max: int = 8,
    mode: str = "dp",
    max_workers: int = 3,
    threads_per_worker: int = 2,
    verdict: bool = True,
    gapped_mode: str = "single_tree",
    mutation: str | None = None,
) -> dict:
    """Run verified range-lookup + scalable_pipeline compilation."""
    t0 = time.perf_counter()
    out_dir = Path(out_dir)
    cache_dir = Path(cache_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    st = os.statvfs(str(out_dir))
    free_gb = round((st.f_bavail * st.f_frsize) / (1024 ** 3), 2)
    if free_gb < 8.0:
        raise RuntimeError(f"Low disk space ({free_gb} GB free < 8.0 GB threshold)")

    # Step 1: Range-lookup pass
    t_rl = time.perf_counter()
    rl_res = {"fired": False, "stats": {}, "rewritten_nodes": RL.count_dag_nodes(expr), "orig_nodes": RL.count_dag_nodes(expr), "mut_fired": False} if mutation == "disable_rl_noop" else RL.rewrite_range_lookup_ext(expr, gapped_mode=gapped_mode, mutation=mutation)
    rl_sec = round(time.perf_counter() - t_rl, 4)

    if not rl_res["fired"]:
        # Pass did not fire: compile unmodified orig_expr directly via scalable_pipeline
        # (guaranteed spec-identical and immune to CSE object-sharing issues on K<4 single stages)
        t_p = time.perf_counter()
        plan = P.partition_expression_dag(expr, k_max=k_max, mode=mode)
        stages = plan["stages"]
        pr = PC.prove_stages_parallel(
            stages, cache_dir, max_workers=max_workers, threads_per_worker=threads_per_worker,
        )
        dep_dirs = {cid: Path(r["entry_dir"]) for cid, r in pr["crates"].items()}
        kdir = out_dir / "kernel"
        HC.generate_wide_kernel_crate("kernel", expr, 4, stages, kdir, is_lib=False)
        kr = HC.prove_crate("kernel", kdir, dep_dirs, is_lib=False, verdict=verdict, threads=4)
        expected_sp = PP._whole_spec_text(expr)
        actual_sp = (kdir / "specs.antt").read_text()
        spec_identical = (expected_sp == actual_sp)
        peak_rss = max(pr.get("max_stage_rss_mb", 0.0), kr.get("peak_rss_mb", 0.0))
        rep = {
            "name": name,
            "mutation": mutation,
            "mut_fired": rl_res["mut_fired"],
            "rl_fired": False,
            "rl_stats": rl_res["stats"],
            "orig_nodes": rl_res["orig_nodes"],
            "rl_nodes": rl_res["rewritten_nodes"],
            "node_reduction_x": 1.0,
            "rl_sec": rl_sec,
            "toolchain": PC.get_toolchain_hashes(),
            "partition": {
                "sec": round(time.perf_counter() - t_p, 4),
                "n_stages": len(stages),
                "max_K": plan["max_K"],
                "n_slots": plan["n_slots"],
                "est_total_ns": plan["est_total_ns"],
            },
            "stages": {k: pr[k] for k in ("ok", "n_stages", "n_distinct", "cache_hits_unique", "cache_misses_unique", "wall_s", "max_stage_rss_mb", "failed")},
            "simp_path": "passthrough_wide",
            "kernel": {
                "ok": kr["ok"],
                "total_sec": kr.get("total_sec", 0.0),
                "peak_rss_mb": kr.get("peak_rss_mb", 0.0),
                "failed_stage": kr.get("failed_stage"),
                "run_rc": kr.get("run_rc"),
                "error": kr.get("error", "")[:1500] if not kr["ok"] else "",
            },
            "spec_identical": spec_identical,
            "ok": bool(pr["ok"] and kr["ok"] and spec_identical),
            "total_wall_sec": round(time.perf_counter() - t0, 3),
            "peak_rss_mb": round(peak_rss, 1),
            "binary": str(kdir / "kernel") if (kdir / "kernel").exists() else None,
        }
        (out_dir / "report.json").write_text(json.dumps(rep, indent=2))
        return rep

    rl_expr = rl_res["rewritten"]
    report = {
        "name": name,
        "mutation": mutation,
        "mut_fired": rl_res["mut_fired"],
        "rl_fired": True,
        "rl_stats": rl_res["stats"],
        "orig_nodes": rl_res["orig_nodes"],
        "rl_nodes": rl_res["rewritten_nodes"],
        "node_reduction_x": round(rl_res["orig_nodes"] / max(1, rl_res["rewritten_nodes"]), 3),
        "rl_sec": rl_sec,
        "toolchain": PC.get_toolchain_hashes(),
        "ok": False,
    }

    # Step 2: Partition rewritten expression
    t_p = time.perf_counter()
    plan = P.partition_expression_dag(rl_expr, k_max=k_max, mode=mode)
    stages = plan["stages"]
    report["partition"] = {
        "sec": round(time.perf_counter() - t_p, 4),
        "n_stages": len(stages),
        "max_K": plan["max_K"],
        "n_slots": plan["n_slots"],
        "est_total_ns": plan["est_total_ns"],
    }

    # Step 3: Prove stage crates via verified proof cache
    pr = PC.prove_stages_parallel(
        stages,
        cache_dir,
        max_workers=max_workers,
        threads_per_worker=threads_per_worker,
    )
    report["stages"] = {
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
        report["error"] = str(pr.get("failed", "stage proof failed"))
        report["total_wall_sec"] = round(time.perf_counter() - t0, 3)
        return report

    dep_dirs = {cid: Path(r["entry_dir"]) for cid, r in pr["crates"].items()}
    peak_rss = pr["max_stage_rss_mb"]

    # Step 4: Single stage direct if K=4 & srcs=[0,1,2,3] & e_i/ve_i match rl_expr; else rl_k
    use_single = False
    if len(stages) == 1 and stages[0]["K"] == 4 and list(stages[0]["srcs"]) == [0, 1, 2, 3]:
        # Compare e_i / ve_i / case_row / valid_row definitions (ignoring label names like wide vs cut0)
        st_dir = dep_dirs[stages[0]["crate_name"]]
        st_lines = [l for l in (st_dir / "specs.antt").read_text().splitlines() if l.startswith(("e_", "ve_", "case_row ", "valid_row "))]
        rl_lines = [l for l in PP._whole_spec_text(rl_expr).splitlines() if l.startswith(("e_", "ve_", "case_row ", "valid_row "))]
        if st_lines == rl_lines:
            use_single = True

    if use_single:
        simp_crate_name = stages[0]["crate_name"]
        report["simp_path"] = "single_stage"
    else:
        simp_crate_name = "rl_k"
        rl_k_dir = out_dir / "rl_k"
        HC.generate_wide_kernel_crate(
            "rl_k", rl_expr, 4, stages, rl_k_dir, is_lib=True,
        )
        sr = HC.prove_crate("rl_k", rl_k_dir, dep_dirs, is_lib=True, verdict=False, threads=4)
        peak_rss = max(peak_rss, sr.get("peak_rss_mb", 0.0))
        report["rl_k"] = {
            "ok": sr["ok"],
            "total_sec": sr.get("total_sec", 0.0),
            "peak_rss_mb": sr.get("peak_rss_mb", 0.0),
            "failed_stage": sr.get("failed_stage"),
        }
        if not sr["ok"]:
            report["error"] = sr.get("error", "rl_k proof failed")
            report["total_wall_sec"] = round(time.perf_counter() - t0, 3)
            return report
        dep_dirs["rl_k"] = rl_k_dir
        report["simp_path"] = "multi_stage"

    # Step 5: Top-level wrapper kernel crate proved against unmodified original spec
    kdir = out_dir / "kernel"
    generate_rl_wrapper_kernel_crate(expr, rl_res, simp_crate_name, kdir)
    kr = HC.prove_crate("kernel", kdir, dep_dirs, is_lib=False, verdict=verdict, threads=4)
    peak_rss = max(peak_rss, kr.get("peak_rss_mb", 0.0))

    expected_sp = PP._whole_spec_text(expr)
    actual_sp = (kdir / "specs.antt").read_text()
    spec_identical = (expected_sp == actual_sp)

    report["kernel"] = {
        "ok": kr["ok"],
        "total_sec": kr.get("total_sec", 0.0),
        "peak_rss_mb": kr.get("peak_rss_mb", 0.0),
        "failed_stage": kr.get("failed_stage"),
        "run_rc": kr.get("run_rc"),
        "error": kr.get("error", "")[:1500] if not kr["ok"] else "",
    }
    report["spec_identical"] = spec_identical
    report["ok"] = bool(kr["ok"] and spec_identical)
    report["total_wall_sec"] = round(time.perf_counter() - t0, 3)
    report["peak_rss_mb"] = round(peak_rss, 1)
    report["binary"] = str(kdir / "kernel") if (kdir / "kernel").exists() else None
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    return report

def build_range_lookup_ext_expression(
    expr,
    name: str,
    out_dir: Path,
    cache_dir: Path,
    k_max: int = 8,
    mode: str = "dp",
    max_workers: int = 3,
    threads_per_worker: int = 2,
    verdict: bool = True,
    gapped_mode: str = "single_tree",
    use_stage_opt_c: bool = True,
    mutation: str | None = None,
) -> dict:
    prev = os.environ.get("RATTLE_STAGE_OPT_C")
    os.environ["RATTLE_STAGE_OPT_C"] = "1" if use_stage_opt_c else "0"
    try:
        return _build_inner(
            expr, name, out_dir, cache_dir,
            k_max=k_max, mode=mode, max_workers=max_workers,
            threads_per_worker=threads_per_worker, verdict=verdict,
            gapped_mode=gapped_mode, mutation=mutation,
        )
    finally:
        if prev is None:
            os.environ.pop("RATTLE_STAGE_OPT_C", None)
        else:
            os.environ["RATTLE_STAGE_OPT_C"] = prev
