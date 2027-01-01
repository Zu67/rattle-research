"""Study 4b post-study attribution ablation: {CSE-only PS, RL-Ext single_tree} x {opt_c=0, opt_c=1}.

Fresh builds and verdicts for all four variants on all five firing cases, followed by
core-2 timing at N=2048 and N=8192 (41 raw samples). Does not overwrite study4b_results.json.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_SCRATCH = str(HERE / "work" / "attribution")
os.environ.setdefault("RL_EXT_SCRATCH", DEFAULT_SCRATCH)
os.environ.setdefault("CASE_SPLIT_SCRATCH", os.environ["RL_EXT_SCRATCH"] + "/case_split")
Path(os.environ["CASE_SPLIT_SCRATCH"]).mkdir(parents=True, exist_ok=True)

import run_study4b as S

OUT = HERE / "study4b_attribution_2x2.json"
EXPECTED_RATTLE = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
VARIANTS = (("ps", 0), ("ps", 1), ("rl", 0), ("rl", 1))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check_disk():
    free = shutil.disk_usage(S.SCRATCH).free / 1024**3
    if free < 8:
        raise RuntimeError(f"Low disk space: {free:.2f} GB free")


def save(data):
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(OUT)


def main():
    t0 = time.perf_counter()
    rattle = os.environ["RATTLE_BIN"]
    assert sha(rattle) == EXPECTED_RATTLE
    S.ensure_harness()
    rl4 = json.loads((S.PB / "range_lookup/unseen_rl_cases.json").read_text())["cases"]
    rl4b = json.loads((HERE / "unseen_rl_ext_cases.json").read_text())["cases"]
    cases = {"unseen_rl_tiered_pricing_14": rl4["unseen_rl_tiered_pricing_14"]["expr"]}
    cases.update({n: c["expr"] for n, c in rl4b.items() if c["expect_fire"]})
    data = {
        "source_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=HERE, text=True).strip(),
        "rattle_sha256": EXPECTED_RATTLE,
        "protocol": {"core": 2, "samples": 41, "N": [2048, 8192], "rl_gapped_mode": "single_tree"},
        "cases": {},
        "complete": False,
    }
    binaries = {}
    # Build and verify everything before timing, so builds do not overlap with timing.
    for name, expr in cases.items():
        data["cases"][name] = {"variants": {}}
        specs = []
        for kind, opt in VARIANTS:
            check_disk()
            v = f"{kind}_opt{opt}"
            tag = f"{name}_{v}"
            out = S.SCRATCH / "builds" / tag
            cache = S.SCRATCH / "cache" / tag
            if out.exists() or cache.exists():
                raise RuntimeError(f"Refusing to reuse existing build directory for {tag}")
            os.environ["RATTLE_STAGE_OPT_C"] = str(opt)
            if kind == "rl":
                rep = S.RPE.build_range_lookup_ext_expression(
                    expr, name if name != "unseen_rl_tiered_pricing_14" else "tiered_single_tree",
                    out, cache, gapped_mode="single_tree", use_stage_opt_c=bool(opt), verdict=True,
                )
            else:
                rep = S.PP.build_simplified_expression(
                    expr, f"{name}_ps", out, cache,
                    k_max=8, mode="dp", max_workers=2, threads_per_worker=2, verdict=True,
                )
            assert rep["ok"] and rep["spec_identical"], f"{tag} failed: {rep.get('error')} {rep.get('kernel')}"
            flag = bool(rep.get("toolchain", {}).get("stage_opt_c", False))
            assert flag == bool(opt), f"{tag}: unexpected opt_c flag {flag}"
            binary = Path(rep["binary"])
            diff = S.diff_binary(tag, binary, expr)
            assert diff["ok"] and diff["stack_trap_sigtrap"], f"{tag}: {diff}"
            spec = out / "kernel" / "specs.antt"
            specs.append(spec.read_bytes())
            assert all(s == specs[0] for s in specs), f"{tag}: specs differ across variants"
            binaries[name, v] = binary
            data["cases"][name]["variants"][v] = {
                "pipeline": kind,
                "opt_c": opt,
                "ok": rep["ok"],
                "spec_identical": rep["spec_identical"],
                "spec_sha256": sha(spec),
                "binary_sha256": sha(binary),
                "proof_wall_sec": rep["total_wall_sec"],
                "peak_rss_mb": rep["peak_rss_mb"],
                "cache_hits_unique": rep.get("stages", {}).get("cache_hits_unique"),
                "diff": diff,
            }
            print(f"[BUILD] {tag} {rep['total_wall_sec']}s rows={diff['rows']}", flush=True)
            save(data)
    os.environ.pop("RATTLE_STAGE_OPT_C", None)

    for name, expr in cases.items():
        check_disk()
        rew = S.RLE.rewrite_range_lookup_ext(expr, gapped_mode="single_tree")["rewritten"]
        # Use one shared expert pair per case so every variant is timed against the same C experts.
        shared = name
        for kind, opt in VARIANTS:
            v = f"{kind}_opt{opt}"
            binary = binaries[name, v]
            bo = S.bench_core2(shared, binary, expr, "orig")
            br = S.bench_core2(shared, binary, rew, "rew")
            for bench in (bo, br):
                for n, row in bench.items():
                    assert len(row["rattle_samples_ns"]) == 41 and len(row["best8_samples_ns"]) == 41
            data["cases"][name]["variants"][v].update({"bench_orig": bo, "bench_rew": br})
            print(f"[TIME] {name} {v} " + " ".join(
                f"{n}={bo[n]['rattle_ns']:.4f}/{bo[n]['ratio_vs_best8']} rew={br[n]['rattle_ns']:.4f}/{br[n]['ratio_vs_best8']}"
                for n in ("N2048", "N8192")), flush=True)
            save(data)
        derived = {}
        for n in ("N2048", "N8192"):
            t = {v: data["cases"][name]["variants"][v]["bench_orig"][n]["rattle_ns"] for v in data["cases"][name]["variants"]}
            derived[n] = {
                "rl_speedup_opt0": round(t["ps_opt0"] / t["rl_opt0"], 3),
                "rl_speedup_opt1": round(t["ps_opt1"] / t["rl_opt1"], 3),
                "rl_opt1_speedup_vs_ps_opt0": round(t["ps_opt0"] / t["rl_opt1"], 3),
                "opt_speedup_ps": round(t["ps_opt0"] / t["ps_opt1"], 3),
                "opt_speedup_rl": round(t["rl_opt0"] / t["rl_opt1"], 3),
            }
        data["cases"][name]["derived"] = derived
        print(f"[RATIOS] {name} {json.dumps(derived)}", flush=True)
        save(data)
    data["complete"] = True
    data["total_wall_sec"] = round(time.perf_counter() - t0, 2)
    save(data)


if __name__ == "__main__":
    main()
