# Range-lookup extension: gapped ranges and non-zero ELSE

Write-up: [`RESULTS.md`](RESULTS.md). Frozen plan: [`PLAN.md`](PLAN.md). Builds on [`../range_lookup/`](../range_lookup/README.md).

Extends the verified range-lookup pass to gapped ranges and non-zero constant ELSE, paired with verified in-stage CSE (`opt_c`). Recorded proofs used released [Rattle](https://github.com/anthropics/rattle) at `3237c1496`.

## What is here

| Path | Role |
|---|---|
| [`PLAN.md`](PLAN.md), [`RESULTS.md`](RESULTS.md) | Plan and results |
| [`range_lookup_ext.py`](range_lookup_ext.py) | The extended rewrite pass |
| [`emit_range_proof_ext.py`](emit_range_proof_ext.py) | Equivalence-proof emitter for the extended rewrite |
| [`range_pipeline_ext.py`](range_pipeline_ext.py) | Rewrite, stage, prove and emit the verified executable |
| [`run_study4b.py`](run_study4b.py) | Full study driver; rewrites `study4b_results.json` |
| [`run_attribution_2x2.py`](run_attribution_2x2.py) | Post-study 2x2 attribution ablation of the rewrite and in-stage CSE |
| [`gen_unseen_rl_ext.py`](gen_unseen_rl_ext.py), [`unseen_rl_ext_cases.json`](unseen_rl_ext_cases.json) | Post-freeze held-out suite generator and cases |
| [`study4b_results.json`](study4b_results.json), [`study4b_attribution_2x2.json`](study4b_attribution_2x2.json) | Recorded results, including raw timing samples |

## Reproduction

Set up the toolchain and the CaseBlocks cache as in [`paper/REPRODUCIBILITY.md`](../../../paper/REPRODUCIBILITY.md) (hierarchical study, steps 1 and 2). Then, from this folder, prove one held-out case cold, without rewriting the recorded results:

```bash
export RATTLE_BIN=/path/to/rattle/build/rattle
export RATTLE_ROOT=/path/to/rattle
export BLOCKS_CACHE="$PWD/../hier_scale/blocks_cache"
export RL_EXT_SCRATCH="$PWD/work"
python3 - <<'EOF'
import json, shutil, sys
sys.path.insert(0, ".")
import run_study4b as S
name = "unseen_rle_gapped_credit_12_nz"
expr = json.loads((S.HERE / "unseen_rl_ext_cases.json").read_text())["cases"][name]["expr"]
cache = S.SCRATCH / "cache" / name
shutil.rmtree(cache, ignore_errors=True)
out = S.SCRATCH / "builds" / name
shutil.rmtree(out, ignore_errors=True)
r = S.RPE.build_range_lookup_ext_expression(expr, name, out, cache, gapped_mode="single_tree", use_stage_opt_c=True, verdict=True)
print(name, "ok", r["ok"], "spec_identical", r["spec_identical"], "wall_s", r["total_wall_sec"], "peak_rss_mb", r["peak_rss_mb"], "stage_opt_c", r["toolchain"].get("stage_opt_c"))
EOF
```

Expect `ok True spec_identical True` and `stage_opt_c True`. Recorded for this case: `total_wall_sec` 15.805, `peak_rss_mb` 949.3. A run on a shared machine measured 16.1 s and 950.5 MB.

The full study is `python3 run_study4b.py`; it rewrites `study4b_results.json`, so copy it aside first. The attribution ablation is `python3 run_attribution_2x2.py`, which writes `study4b_attribution_2x2.json`.

This study needs the in-stage CSE option added to `../register_pressure_review/improved_opt.py`, `../scalable_pipeline/wide_stage.py` and `../scalable_pipeline/proof_cache.py`. With `RATTLE_STAGE_OPT_C` unset, those modules behave as before: CSE stays off and the cache key is unchanged.

## What is not included

Generated kernel sources, proof artifacts, ELF binaries and caches are not published; the commands above regenerate them.

## Redactions

Host-specific absolute paths in the drivers, `PLAN.md`, `RESULTS.md` and `study4b_results.json` were replaced with `RL_EXT_SCRATCH`, `$RATTLE_BIN`, `$BLOCKS_CACHE` or a `work/` default. Private branch and plan-freeze commit identifiers in `PLAN.md` and `RESULTS.md` were replaced with neutral wording; the `plan_freeze_sha` recorded in `unseen_rl_ext_cases.json` and `study4b_results.json`, and the `source_head` recorded in `study4b_attribution_2x2.json`, are kept as recorded. Measurements, verdicts, intervals, caveats and limitations are unchanged.

The `plan_freeze_sha`, `freeze` and `source_head` fields record non-public planning commits; they are kept so regenerated files match the recorded ones.
