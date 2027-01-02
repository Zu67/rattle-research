# Joint proof-cost and runtime partitioner

Write-up: [`RESULTS.md`](RESULTS.md). Frozen plan: [`PLAN.md`](PLAN.md). Literature: [`LITERATURE.md`](LITERATURE.md).

A DAG partitioner that trades predicted proof cost against predicted runtime, evaluated on post-freeze held-out SQL-style shapes. The held-out prediction missed its preregistered floor (see `RESULTS.md`). Recorded proofs used released [Rattle](https://github.com/anthropics/rattle) at `3237c1496`.

## What is here

| Path | Role |
|---|---|
| [`PLAN.md`](PLAN.md), [`RESULTS.md`](RESULTS.md), [`LITERATURE.md`](LITERATURE.md) | Plan, results, related work |
| [`joint_partitioner.py`](joint_partitioner.py) | Joint cost model and partition search |
| [`sql_shapes.py`](sql_shapes.py) | Training and post-freeze held-out SQL-style shapes |
| [`run_study3.py`](run_study3.py) | Driver: `calibrate`, `heldout`, `neg`, or `all`; rewrites `calibration_results.json` / `study3_results.json` |
| [`analyze_generalization.py`](analyze_generalization.py) | Held-out prediction analysis |
| [`retime_heldout.py`](retime_heldout.py) | Core-2 re-timing of held-out binaries |
| [`worker_sensitivity.py`](worker_sensitivity.py) | Worker-count sensitivity |
| [`calibration_results.json`](calibration_results.json), [`study3_results.json`](study3_results.json) | Recorded calibration and held-out results |

## Reproduction

Set up the toolchain and the CaseBlocks cache as in [`paper/REPRODUCIBILITY.md`](../../../paper/REPRODUCIBILITY.md) (hierarchical study, steps 1 and 2). Then, from this folder, prove the baseline (runtime-only) partition of one held-out shape cold, without rewriting the recorded results:

```bash
export RATTLE_BIN=/path/to/rattle/build/rattle
export RATTLE_ROOT=/path/to/rattle
export BLOCKS_CACHE="$PWD/../hier_scale/blocks_cache"
export JOINT_PART_SCRATCH="$PWD/work"
python3 - <<'EOF'
import json, sys
sys.path.insert(0, ".")
import run_study3 as R
name = "unseen_range_sum_20"
expr = dict(R.SS.get_heldout_suite(R.SEED))[name]
plan = R.JP.partition_with_config(expr, max_stage_steps=250, k_max=8, mode="dp")
pr = R.prove_plan_cold(expr, name + "_baseline", plan, R.SCRATCH / "repro" / name)
print(json.dumps({k: pr[k] for k in ("ok", "spec_identical", "n_stages", "total_wall_s", "peak_rss_mb")}))
EOF
```

Expect `"ok": true`, `"spec_identical": true` and `"n_stages": 4`. The recorded baseline point for this shape has `cold_wall_s` 22.347 and `peak_rss_mb` 1071.8. A run on a shared machine measured 24.4 s and 1,090.1 MB.

The full study is `python3 run_study3.py all`; it rewrites the recorded JSON files, so copy them aside first.

## What is not included

Generated kernel sources, proof artifacts, ELF binaries and caches are not published; the commands above regenerate them.

## Redactions

The host-specific scratch default in `run_study3.py` was replaced with a `work/` default next to the driver (override with `JOINT_PART_SCRATCH`). Private branch and plan-freeze commit identifiers in `PLAN.md` and `RESULTS.md` were replaced with neutral wording. Measurements, verdicts, intervals, caveats and limitations are unchanged.
