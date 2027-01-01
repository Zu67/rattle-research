# Why wide hits the proof step limit

Write-up: [`RESULTS.md`](RESULTS.md).

Diagnosis only: released rattle `3237c1496` (binary SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`) has no option to raise AnTT's default 50,000,000-step limit. The 20,015-node flat-composition failure in [`../scalable_pipeline/RESULTS.md`](../scalable_pipeline/RESULTS.md) is that ceiling; hierarchical composition in [`../hier_scale/RESULTS.md`](../hier_scale/RESULTS.md) works around it by keeping each obligation under the default.

## What is here

| Path | Role |
|---|---|
| [`RESULTS.md`](RESULTS.md) | Which obligation burns the steps, feature predictors, controlled series, and that rattle has no `--step-limit` flag |

## What is not included

`PREDICTIONS.md` and `results/` (`features50.json`, `series.jsonl`, `series_cases.json`, `isolation_series.log`). The write-up already quotes those measurements. They are omitted because they depend on unpublished `gpr_spill` / `wide_perstep` expression corpora and generated proof files that are not in this dump.

## Redactions

None in `RESULTS.md`. Measurements, verdicts, caveats, and the "What could not be measured" section are unchanged.
