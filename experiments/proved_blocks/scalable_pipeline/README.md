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

The 20,015-node failure and the 10,015-node success are in `scale_suite_results.json`.

## What is here, continued

The remaining study files are now included: [`DESIGN.md`](DESIGN.md), [`LITERATURE.md`](LITERATURE.md), [`PLAN.md`](PLAN.md), [`suite_39_results.json`](suite_39_results.json), [`priority_bench_results.json`](priority_bench_results.json), [`run_suite_39.py`](run_suite_39.py), [`run_negative_controls.py`](run_negative_controls.py) and [`bench_priority.py`](bench_priority.py). They read the case-split inputs [`../case_split/prev_passing.json`](../case_split/prev_passing.json), [`../case_split/build_results.jsonl`](../case_split/build_results.jsonl) and [`../scale/results/cases.json`](../scale/results/cases.json), which are also included.

The proved-blocks library (`lib/tool.py` and CaseBlocks logic), `emit_nullable.py`, and the wide-stage backends (`fragments`, `rule`, `compose`, `gpr`, `simp`, `opt`, `improved_opt`) that `wide_stage.py` imports are published alongside [`../hier_scale/`](../hier_scale/README.md); see its "Published modules" section.

`wide_stage.py`, `proof_cache.py` and `../register_pressure_review/improved_opt.py` also carry the optional in-stage CSE switch (`RATTLE_STAGE_OPT_C=1`) used by the [range-lookup extension](../range_lookup_ext/README.md). With the variable unset, CSE stays off and the proof-cache key is unchanged.

`run_suite_39.py`, `run_negative_controls.py` and `bench_priority.py` rewrite `suite_39_results.json`, `negative_controls.json` and `priority_bench_results.json`; copy those files aside before re-running them.

## Omitted benchmark cases

The expressions for `real_tpcds_q62_ship_5bucket`, `real_tpcds_q48_demo_price` and `real_tpcds_q28_6bucket` were derived from TPC-DS queries and are omitted from the published [`../scale/results/cases.json`](../scale/results/cases.json) for licensing reasons. The published corpus contains the other 50 of the 53 original cases. The recorded results for these three cases remain summarized in [`../case_split/RESULTS.md`](../case_split/RESULTS.md) and [`RESULTS.md`](RESULTS.md), without the expressions. `run_suite_39.py` skips previously passing cases whose expressions are absent from the published corpus.

## Redactions

Host-specific absolute paths in `RESULTS.md`, `pipeline.py`, `gen_and_run_scale_suites.py`, `scale_suite_results.json`, and `negative_controls.json` were replaced with `$RATTLE_BIN` / `$BLOCKS_CACHE` / `$SCALABLE_PIPELINE_SCRATCH` or relative `work/` defaults. Pointers to unpublished `LITERATURE.md` / `DESIGN.md` were dropped from the literature paragraph; the citations themselves are unchanged. Measurements, verdicts, intervals, caveats, and limitations text are otherwise unchanged.

Later addition: the files listed under "What is not included" in the earlier version of this README are now published here. In those files, host-specific absolute paths were replaced with `SCALABLE_PIPELINE_SCRATCH`, `CASE_SPLIT_SCRATCH` or a `work/` default, the empty plan file used by `bench_priority.py` is written in the scratch directory, and a private branch commit identifier in `PLAN.md` was replaced with neutral wording. Measurements, verdicts and caveats are unchanged.
