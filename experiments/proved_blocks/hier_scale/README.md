# Hierarchical proof composition scaling

Write-up: [`RESULTS.md`](RESULTS.md). Frozen plan: [`PLAN.md`](PLAN.md). Figure: [`scaling.png`](scaling.png).

This study asks whether recursive multi-level hierarchical composition can prove expressions that hit released Rattle's default 50M-step elaboration limit under flat composition. It did: the exact 20,015-node `scale_20k_wide_shared_dag` case that failed flat at `e6783d24` proves end-to-end hierarchically in 185.2 s cold / 57.6 s warm at 2.12 GB peak RSS. The high-reuse ladder proves through 50,166 nodes; the post-freeze low-reuse ladder (100% distinct stages) proves through 28,917 nodes at 6.90 GB.

All recorded proofs used released [Rattle](https://github.com/anthropics/rattle) at `3237c1496` (binary SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`) with the default 50M-step limit, 0 axioms/admits/escapes.

Flat-composition wall and supporting pipeline: [`../scalable_pipeline/RESULTS.md`](../scalable_pipeline/RESULTS.md). Diagnosis that released rattle has no flag to raise the 50M-step limit: [`../wide_steplimit/RESULTS.md`](../wide_steplimit/RESULTS.md).

## What is here

| Path | Role |
|---|---|
| [`RESULTS.md`](RESULTS.md) | Verdicts, intervals, fits, caveats, and limits |
| [`PLAN.md`](PLAN.md) | Analysis plan, frozen before implementation |
| [`scaling.png`](scaling.png) | 2-panel figure: proof wall time and peak RSS vs raw SQL AST node count, flat vs hierarchical |
| [`plot_scaling.py`](plot_scaling.py) | Regenerates `scaling.png` from the published JSON (no Rattle needed) |
| [`study2_results.json`](study2_results.json) | Study 2 measurements (merged at `9bc9ce57`; unseen shapes `cd9aa514`) |
| [`multi_hier.py`](multi_hier.py) | Recursive multi-level hierarchical composer |
| [`run_study2.py`](run_study2.py) | Study 2 driver (cold/warm, unseen suite, negative controls, fits) |
| [`../scalable_pipeline/`](../scalable_pipeline/) | Flat pipeline, 20,015-node failure, and the modules `multi_hier.py` imports from this tree |

Regenerate the figure from the published measurements (does not need Rattle; needs matplotlib):

```bash
python3 plot_scaling.py
```

## Reproduction

Exact released rattle build: `3237c1496`, binary SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`. Default 50M-step limit (released rattle has no option to raise it). Host RAM: about 7 GB peak for the largest recorded cases (6.90 GB at 28,917 nodes; 6.57 GB at 50,166 nodes).

```bash
export RATTLE_BIN=/path/to/rattle          # must match the SHA-256 above
export BLOCKS_CACHE=/path/to/caseblocks    # CaseBlocks logic cache
export HIER_SCALE_SCRATCH=/path/to/scratch # work directory for generated crates
python3 run_study2.py                      # full Study 2 (needs unpublished modules; see below)
```

`run_study2.py wall20k|ladder|low_reuse|unseen|neg` runs a subset. The recorded numbers are in `study2_results.json`; do not replace them with a new run unless you are reproducing, not republishing.

## What is not included

The proved-blocks library and composer (`lib/tool.py`, `fragments.py`, `rule.py`, `compose.py`), the nullable-CASE emitter (`emit_nullable.py` and its `verified_compiler` stack), wide-stage backends (`gpr`, `simp`, `opt`, `improved_opt`), the pre-stage DAG simplifier (`simplify_dag.py`), and the C differential/timing harness (`diff_and_bench.py` plus its `dag_split` / `staged_c_expert` helpers). Generated kernel sources, proof artifacts, and ELF binaries are not published.

Without those, `run_study2.py` and `multi_hier.py` cannot be re-run. `plot_scaling.py` uses only the JSON in this dump.

`PLAN.md` refers to `simplify_dag.py` for retention measurement; those recorded `raw_nodes` / `simp_nodes` / `retention` values are in `study2_results.json`. Sibling folders named in the frozen plan (`prestage_simplify/`, `gpr_spill/`) are not published here.

## Redactions

Local machine paths (`/workspace/proved-blocks-work/...`, `/workspace/rattle-eval/...`) in `run_study2.py`, `study2_results.json`, and one `$BLOCKS_CACHE` mention in `RESULTS.md` were replaced with environment variables so this tree does not contain host filesystem layout. One relative path in `PLAN.md` that pointed at unpublished `prestage_simplify/simplify_dag.py` was rewritten. Measurements, verdicts, intervals, caveats, and limitations text are otherwise unchanged.
