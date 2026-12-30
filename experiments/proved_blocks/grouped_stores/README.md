# Grouping versus store width

Write-up: [`RESULTS.md`](RESULTS.md). Frozen plan: [`PLAN.md`](PLAN.md).

This study asks whether the 8192-row gain from a 64-bit validity-bitmap store is from grouping the writes or from store width. It compares four proved kernels over 50 new nullable integer expressions: the existing compiler (`current`), four interleaved 16-bit stores (`unroll4`), four adjacent 16-bit stores from one address (`grouped16`), and one 64-bit store (`wide`).

All 200 kernels were proved on released [Rattle](https://github.com/anthropics/rattle) at `3237c1496` (binary SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`) for `x86-64-v4+vbmi2+vnni+vpopcntdq`, against the spec the current compiler emits.

## What is here

| Path | Role |
|---|---|
| [`RESULTS.md`](RESULTS.md) | Verdicts, intervals, proofs, assembly confounds, scope and limits |
| [`PLAN.md`](PLAN.md) | Analysis plan, frozen before new data |
| [`FROZEN.sha256`](FROZEN.sha256) | SHA-256 of freeze-time sources (see below) |
| [`grouped.py`](grouped.py) | `grouped16` emitter (needs the unpublished composer to run) |
| [`study.py`](study.py) | Generator, build, timing, and analysis runner |
| [`devtest.json`](devtest.json) | Pre-freeze development proofs, including swapped-store rejection |
| [`results/fresh.json`](results/fresh.json) | The 50 generated expressions |
| [`results/summary.json`](results/summary.json) | Coverage, proof times, speedups, intervals |
| [`results/timing.jsonl`](results/timing.jsonl) | 41 interleaved samples per expression and row count |
| [`results/build.jsonl`](results/build.jsonl) | Per-arm emit and `rattle verdict -O3` records |
| [`results/diff.json`](results/diff.json) | `grouped16` vs `wide` assembly diffs |
| [`results/lib_build.jsonl`](results/lib_build.jsonl) | Library rebuild hash used for the run |

Recompute the summary from the published measurements (does not need Rattle):

```bash
python3 study.py analyze
```

## What is not included

The proved-blocks library and composer, the eval expression generator and its held-out/fuzz backends, the `unroll4` emitter, the C timing harness, earlier expression corpora used only to drop duplicates, and the generated kernel sources. Without those, `study.py gen|build|time|dev|smoke` cannot be re-run. The kernels in the recorded run were proved on released Rattle as above.

## Redactions

Local machine paths in `study.py` and one compiler-error path in `devtest.json` were replaced so this tree does not contain host filesystem layout. Two relative paths in `PLAN.md` and the `grouped.py` docstring that pointed at unpublished sibling files were removed. Measurements, verdicts, intervals, caveats, and the "Scope and limits" section of `RESULTS.md` are unchanged.

`FROZEN.sha256` is the freeze-time file. Its hashes are of the originals (before redaction). The last two lines (`store_vs_unroll/FROZEN.sha256`, `eval/FROZEN.sha256`) are hashes of sibling freeze files that are not published here.
