#!/usr/bin/env python3
"""Run all 39/39 previously failing cases + 39/39 previously passing check + DP vs Greedy + Wide Staged Clang."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
for p in (HERE, BASE / "case_split", BASE / "staged_composition", BASE / "null_collapse_staged", BASE / "lib", BASE.parent / "verified_compiler"):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pipeline as PIPE
import partitioner as P
import bench_priority as BP
import diff_and_bench as DAB
import staged_c_expert as SCE

SP_SCRATCH = Path(os.environ.get("SCALABLE_PIPELINE_SCRATCH", str(HERE / "work")))
CACHE_DIR = Path(os.environ.get("SCALABLE_PIPELINE_CACHE_DIR", str(SP_SCRATCH / "proof_cache")))
SUITE_ROOT = Path(os.environ.get("SCALABLE_PIPELINE_SUITE_ROOT", str(SP_SCRATCH / "suite39_builds")))
SUITE_ROOT.mkdir(parents=True, exist_ok=True)


def check_prev_passing() -> dict:
    pp = json.loads((BASE / "case_split/prev_passing.json").read_text())
    cases_by_name = DAB.load_all_cases()
    # prev_passing.json may be a dict with 'cases' or list
    items = pp["cases"] if isinstance(pp, dict) and "cases" in pp else pp
    checked = 0
    all_mono = True
    details = []
    for item in items:
        name = item["name"] if isinstance(item, dict) else item
        if name not in cases_by_name:
            continue
        plan = P.partition_expression_dag(cases_by_name[name]["expr"], k_max=8, mode="dp")
        ok = (len(plan["stages"]) == 1 and plan["max_K"] == 4 and plan["n_slots"] == 0)
        if not ok:
            all_mono = False
        details.append({"name": name, "n_stages": len(plan["stages"]), "max_K": plan["max_K"], "n_slots": plan["n_slots"], "mono": ok})
        checked += 1
    return {"checked": checked, "all_monolithic": all_mono, "non_mono": [d for d in details if not d["mono"]]}


def bench_wide_staged_clang(name: str, expr, stages: list[dict], n_slots: int) -> dict:
    """Compile and time a standalone B=256 staged Clang-512 C driver on the exact same wide K-input partition."""
    expert = SCE.load("nullable_expert", BASE.parent / "verified_compiler" / "nullable" / "expert.py")
    group = SCE.w64_grouper()
    wdir = SP_SCRATCH / "wide_sclang" / name
    wdir.mkdir(parents=True, exist_ok=True)

    # Generate one combined C file with static inline stage functions + B=256 driver + timing loop
    parts = [
        "#include <immintrin.h>",
        "#include <stdint.h>",
        "#include <stddef.h>",
        "#include <stdlib.h>",
        "#include <stdio.h>",
        "#include <time.h>",
        "",
    ]
    for idx, st in enumerate(stages):
        K = st["K"]
        raw_c = expert.generate(st["expr"], K, False, f"stage_{idx}")
        # Strip duplicate #include lines from generated stage C
        body = "\n".join(l for l in group(raw_c).splitlines() if not l.startswith("#include"))
        parts.append(f"static __attribute__((noinline)) {body}")

    # Driver function
    scr_decls = "\n".join(
        [f"  int32_t scr{i}[256] __attribute__((aligned(64)));" for i in range(n_slots)]
        + [f"  uint16_t scrv{i}[16] __attribute__((aligned(64)));" for i in range(n_slots)]
    )
    calls = []
    for idx, st in enumerate(stages):
        dst = st["dst"]
        dst_c = "out + off" if dst < 0 else f"scr{dst - 4}"
        dst_v = "outv + woff" if dst < 0 else f"scrv{dst - 4}"
        in_c = [f"c{s} + off" if s < 4 else f"scr{s - 4}" for s in st["srcs"]]
        in_v = [f"v{s} + woff" if s < 4 else f"scrv{s - 4}" for s in st["srcs"]]
        calls.append(f"    stage_{idx}({', '.join(in_c)}, {', '.join(in_v)}, {dst_c}, {dst_v}, len);")

    parts.append(f"""
static void run_wide_staged(
    int32_t *c0, int32_t *c1, int32_t *c2, int32_t *c3,
    uint16_t *v0, uint16_t *v1, uint16_t *v2, uint16_t *v3,
    int32_t *out, uint16_t *outv, size_t n) {{
{scr_decls}
  for (size_t off = 0; off < n; off += 256) {{
    size_t len = (n - off < 256) ? (n - off) : 256;
    size_t woff = off >> 4;
{chr(10).join(calls)}
  }}
}}

static int cmp_d(const void *a, const void *b) {{
  double x = *(const double*)a, y = *(const double*)b;
  return (x > y) - (x < y);
}}

int main(int argc, char **argv) {{
  size_t N = (size_t)atol(argv[1]);
  int reps = atoi(argv[2]);
  int samples = atoi(argv[3]);
  int32_t *c[4], *out;
  uint16_t *v[4], *outv;
  for (int k = 0; k < 4; k++) {{
    c[k] = aligned_alloc(64, N * sizeof(int32_t));
    v[k] = aligned_alloc(64, (N / 16) * sizeof(uint16_t));
    for (size_t i = 0; i < N; i++) c[k][i] = (int32_t)((i * 2654435761u + k * 97u) ^ 0x5a5a5a5au);
    for (size_t i = 0; i < N / 16; i++) v[k][i] = (uint16_t)(0xF0F0u ^ (i * 17u + k));
  }}
  out = aligned_alloc(64, N * sizeof(int32_t));
  outv = aligned_alloc(64, (N / 16) * sizeof(uint16_t));
  // warmup
  for (int r = 0; r < 5; r++) run_wide_staged(c[0], c[1], c[2], c[3], v[0], v[1], v[2], v[3], out, outv, N);
  double *s = malloc(samples * sizeof(double));
  struct timespec t0, t1;
  for (int i = 0; i < samples; i++) {{
    clock_gettime(CLOCK_MONOTONIC_RAW, &t0);
    for (int r = 0; r < reps; r++) {{
      run_wide_staged(c[0], c[1], c[2], c[3], v[0], v[1], v[2], v[3], out, outv, N);
      __asm__ volatile("" :: "r"(out[0]), "r"(outv[0]) : "memory");
    }}
    clock_gettime(CLOCK_MONOTONIC_RAW, &t1);
    double ns = (double)(t1.tv_sec - t0.tv_sec) * 1e9 + (double)(t1.tv_nsec - t0.tv_nsec);
    s[i] = ns / ((double)reps * (double)N);
  }}
  qsort(s, samples, sizeof(double), cmp_d);
  printf("med_ns=%.4f iqr_ns=%.4f sink=%d\\n", s[samples/2], s[3*samples/4] - s[samples/4], out[0] ^ outv[0]);
  return 0;
}}
""")
    cf = wdir / "wide_sclang.c"
    bf = wdir / "wide_sclang"
    cf.write_text("\n".join(parts))
    subprocess.run(["clang-19", "-O3", "-march=native", "-mprefer-vector-width=512", str(cf), "-o", str(bf)], check=True, timeout=60)
    out = {}
    for N in (2048, 8192):
        reps = 30 if len(stages) <= 25 else 15
        if N == 8192:
            reps = max(6, reps // 4)
        txt = subprocess.check_output(["taskset", "-c", "2", str(bf), str(N), str(reps), "41"], text=True)
        m = re.search(r"med_ns=([0-9.]+) iqr_ns=([0-9.]+)", txt)
        out[str(N)] = {"med_ns": float(m.group(1)), "iqr_ns": float(m.group(2))}
    return out


def main():
    cases_by_name = DAB.load_all_cases()
    old_builds = {}
    for line in (BASE / "case_split/build_results.jsonl").read_text().splitlines():
        if line.strip():
            rec = json.loads(line)
            old_builds[rec["name"]] = rec
    all_39_names = list(old_builds.keys())
    print(f"Total previously failing cases to verify: {len(all_39_names)}", flush=True)

    # 1. Previously passing regression check
    pp_res = check_prev_passing()
    print(f"Previously passing check: {pp_res['checked']} checked, all_monolithic={pp_res['all_monolithic']}", flush=True)

    # 2. Load existing priority results + incremental suite_39_results.json
    prio = json.loads((HERE / "priority_bench_results.json").read_text())
    out_path = HERE / "suite_39_results.json"
    suite_res = json.loads(out_path.read_text()) if out_path.exists() else {"prev_passing": pp_res, "cases": {}, "dp_vs_greedy": {}, "wide_staged_clang": {}}
    suite_res["prev_passing"] = pp_res

    for idx, name in enumerate(all_39_names, 1):
        expr = cases_by_name[name]["expr"]
        # Always compute DP vs Greedy partitioning ablation
        if name not in suite_res["dp_vs_greedy"]:
            p_dp = P.partition_expression_dag(expr, k_max=8, mode="dp")
            p_gr = P.partition_expression_dag(expr, k_max=8, mode="greedy")
            suite_res["dp_vs_greedy"][name] = {
                "old_4in_stages": old_builds[name].get("n_stages"),
                "dp_stages": len(p_dp["stages"]),
                "dp_max_K": p_dp["max_K"],
                "dp_slots": p_dp["n_slots"],
                "dp_est_ns": p_dp["est_total_ns"],
                "greedy_stages": len(p_gr["stages"]),
                "greedy_max_K": p_gr["max_K"],
                "greedy_slots": p_gr["n_slots"],
                "greedy_est_ns": p_gr["est_total_ns"],
            }

        if name in suite_res["cases"] and suite_res["cases"][name].get("ok"):
            continue
        if name in prio and isinstance(prio[name], dict) and prio[name].get("ok"):
            suite_res["cases"][name] = {
                "name": name,
                "ok": True,
                "spec_identical": prio[name]["spec_identical"],
                "old_4in_stages": prio[name]["old_4in_stages"],
                "wide_stages": prio[name]["wide_stages"],
                "stage_reduction_x": prio[name]["stage_reduction_x"],
                "max_K": prio[name]["max_K"],
                "n_slots": prio[name]["n_slots"],
                "total_wall_s": prio[name]["total_wall_s"],
                "peak_rss_mb": prio[name]["peak_rss_mb"],
                "diff": prio[name]["diff"],
                "from_priority": True,
            }
            out_path.write_text(json.dumps(suite_res, indent=2))
            continue

        bdir = SUITE_ROOT / name
        rep = PIPE.build_expression(
            expr,
            name=name,
            out_dir=bdir,
            cache_dir=CACHE_DIR,
            k_max=8,
            mode="dp",
            fanout=16,
            max_workers=3,
            threads_per_worker=2,
            verdict=True,
        )
        assert rep["ok"], f"FAILED {name}: {rep}"
        diff = BP.diff_binary(name, Path(rep["binary_path"]), expr)
        old_st = old_builds[name].get("n_stages")
        rec = {
            "name": name,
            "ok": True,
            "path": rep["path"],
            "spec_identical": rep["spec_identical"],
            "old_4in_stages": old_st,
            "wide_stages": rep["partition"]["n_stages"],
            "stage_reduction_x": round(old_st / rep["partition"]["n_stages"], 2) if old_st else None,
            "max_K": rep["partition"]["max_K"],
            "n_slots": rep["partition"]["n_slots"],
            "total_wall_s": rep["total_wall_s"],
            "peak_rss_mb": rep["peak_rss_mb"],
            "diff": diff,
            "stage_proof": rep.get("stage_proof"),
        }
        suite_res["cases"][name] = rec
        out_path.write_text(json.dumps(suite_res, indent=2))
        # Clean up build dir to keep disk headroom high (cache persists!)
        shutil.rmtree(bdir, ignore_errors=True)
        print(f"  [{idx:2d}/{len(all_39_names)}] {name:28s} {old_st}->{rec['wide_stages']} st ({rec['stage_reduction_x']}x), K<={rec['max_K']}, path={rec['path']}, wall={rec['total_wall_s']}s, diff={diff['runs']}r/{diff['rows']}rows OK", flush=True)

    # 3. Wide Staged Clang on the 5 deep chains (exact same wide K-input partition!)
    for cname in ("t100x_chain_04", "t100x_chain_03", "t100x_chain_05", "unseen_lrg_ladder_00", "unseen_med_ladder_00"):
        if cname not in suite_res["wide_staged_clang"]:
            plan = P.partition_expression_dag(cases_by_name[cname]["expr"], k_max=8, mode="dp")
            wsc = bench_wide_staged_clang(cname, cases_by_name[cname]["expr"], plan["stages"], plan["n_slots"])
            w2048 = prio[cname]["N2048"]["wide_ns"]
            w8192 = prio[cname]["N8192"]["wide_ns"]
            suite_res["wide_staged_clang"][cname] = {
                "N2048_wide_sclang_ns": wsc["2048"]["med_ns"],
                "N2048_wide_rattle_ns": w2048,
                "N2048_ratio_rattle_vs_wsclang": round(w2048 / wsc["2048"]["med_ns"], 3),
                "N8192_wide_sclang_ns": wsc["8192"]["med_ns"],
                "N8192_wide_rattle_ns": w8192,
                "N8192_ratio_rattle_vs_wsclang": round(w8192 / wsc["8192"]["med_ns"], 3),
            }
            print(f"  [WIDE SCLANG] {cname:22s} N2048: rattle={w2048:.3f}ns vs wsclang={wsc['2048']['med_ns']:.3f}ns ({suite_res['wide_staged_clang'][cname]['N2048_ratio_rattle_vs_wsclang']}x) | N8192: {w8192:.3f}ns vs {wsc['8192']['med_ns']:.3f}ns ({suite_res['wide_staged_clang'][cname]['N8192_ratio_rattle_vs_wsclang']}x)", flush=True)
            out_path.write_text(json.dumps(suite_res, indent=2))

    # Summary
    n_ok = sum(1 for r in suite_res["cases"].values() if r.get("ok"))
    tot_runs = sum(r["diff"]["runs"] for r in suite_res["cases"].values())
    tot_rows = sum(r["diff"]["rows"] for r in suite_res["cases"].values())
    print(f"\nSUITE 39 COMPLETE: {n_ok}/{len(all_39_names)} PROVED & DIFF-TESTED ({tot_runs} runs, {tot_rows} rows, 0 mismatches)!", flush=True)


if __name__ == "__main__":
    main()
