# Scalable proved staged compilation pipeline

Write-up: [`RESULTS.md`](RESULTS.md). Hierarchical scaling that breaks the 20,015-node wall: [`../hier_scale/RESULTS.md`](../hier_scale/RESULTS.md).

This folder is the flat-composition pipeline whose 20,015-node end-to-end proof hit released Rattle's default 50M-step elaboration limit inside `run_chunk-returns` (`e6783d24`). The same 20,015-node expression later proved under hierarchical composition. Recorded proofs used released [Rattle](https://github.com/anthropics/rattle) at `3237c1496` (binary SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`).

## What is here

| Path | Role |
|---|---|
| [`RESULTS.md`](RESULTS.md) | Verdicts, pillar scorecard, 1k–100k partition scaling, empirical `N_max` wall |
| [`scale_suite_results.json`](scale_suite_results.json) | Partition scaling and end-to-end `n_max_probe`, including the 20,015-node failure |
| [`negative_controls.json`](negative_controls.json) | 6/6 rejected controls |
| [`pipeline.py`](pipeline.py) | One-command build driver |
| [`hierarchical_compose.py`](hierarchical_compose.py) | Flat and two-level hierarchical composition |
| [`partitioner.py`](partitioner.py) | Cost-model DAG partitioner |
| [`wide_stage.py`](wide_stage.py) | Parametric K-input stage emitter (wide-stage backends published with the hier_scale study) |
| [`proof_cache.py`](proof_cache.py) | Content-addressed stage/sub-kernel proof cache |
| [`gen_and_run_scale_suites.py`](gen_and_run_scale_suites.py) | Scale-suite generator, including `gen_wide_shared_dag` used by Study 2 |

## Reproduction

Same released rattle pin as Study 2 (`3237c1496`, SHA-256 above), default 50M-step limit. The 20,015-node flat failure is the recorded wall; do not raise the step limit.

```bash
export RATTLE_BIN=/path/to/rattle
export BLOCKS_CACHE=/path/to/caseblocks
export SCALABLE_PIPELINE_CACHE_DIR=/path/to/proof_cache
python3 pipeline.py build <expr.json> --out-dir /tmp/my_build --cache-dir "$SCALABLE_PIPELINE_CACHE_DIR"
```

`pipeline.py` and `wide_stage.py` cannot be re-run from this dump alone (see below). The 20,015-node failure and the 10,015-node success are in `scale_suite_results.json`.

## What is not included

`DESIGN.md`, `LITERATURE.md`, `PLAN.md`, `suite_39_results.json`, `priority_bench_results.json`, `run_suite_39.py`, `run_negative_controls.py`, and `bench_priority.py`. The write-up already records the numbers those files produced. They are omitted because they pull in unpublished case corpora, Core-2 timing harnesses, and the 39-case generator.

The proved-blocks library (`lib/tool.py` and CaseBlocks logic), `emit_nullable.py`, and the wide-stage backends (`fragments`, `rule`, `compose`, `gpr`, `simp`, `opt`, `improved_opt`) that `wide_stage.py` imports are published alongside [`../hier_scale/`](../hier_scale/README.md); see its "Published modules" section.

## Redactions

Host paths (`/workspace/rattle-eval/...`, `/workspace/proved-blocks-work/...`, `/workspace/f109-env/env.sh`) in `RESULTS.md`, `pipeline.py`, `gen_and_run_scale_suites.py`, `scale_suite_results.json`, and `negative_controls.json` were replaced with `$RATTLE_BIN` / `$BLOCKS_CACHE` / `$SCALABLE_PIPELINE_SCRATCH` or relative `work/` defaults. Pointers to unpublished `LITERATURE.md` / `DESIGN.md` were dropped from the literature paragraph; the citations themselves are unchanged. Measurements, verdicts, intervals, caveats, and limitations text are otherwise unchanged.
