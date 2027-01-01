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
| [`build_blocks_cache.py`](build_blocks_cache.py) | Builds the pre-checked CaseBlocks logic cache into `$BLOCKS_CACHE` |

Regenerate the figure from the published measurements (does not need Rattle; needs matplotlib):

```bash
python3 plot_scaling.py
```

## Reproduction

Exact released rattle build: `3237c1496`, binary SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`. Default 50M-step limit (released rattle has no option to raise it). Host: Linux x86-64 with AVX-512; 8 GB or more of free RAM is recommended; recorded peak RSS is about 6.6 GB at 50,166 nodes and 6.9 GB at 28,917 nodes, the largest recorded case by memory use. The modules `run_study2.py` and `multi_hier.py` import are published in this repository (see "Published modules" below). Full clean-clone instructions are in [`../../../paper/REPRODUCIBILITY.md`](../../../paper/REPRODUCIBILITY.md#hierarchical-proof-composition-scaling-study).

- **Building Rattle:** According to [upstream's README](https://github.com/anthropics/rattle/blob/3237c1496/rattle/README.md), building from source takes four to six hours on 12 cores with 32 GiB of memory, and needs rustup, network access, Bash 4.4 or later, GNU coreutils 8.31 or later, and the x86 model in `../x86-model`. The library proofs and checked logic also need Bazelisk installed as `bazel`, and the toolchain uses gcc. Upstream's general requirements are 16 GiB of memory and about 10 GB of disk.
- **Disk:** Keep more than 8 GB of free disk space for the work directory. The driver checks free space in `$HIER_SCALE_SCRATCH` and refuses to run or skips the remaining cases of a ladder when less than 8 GB is free. In an independent run, the CaseBlocks cache took 315 MB and the 50,166-node working directory reached 1.7 GB.
- **Artifacts:** After each case finishes, the driver deletes that case's generated sources, proof artifacts, cache and executables, as well as its differential-test libraries. Negative-control artifacts are also deleted. There is no command-line option to keep them. The results file, the separate `BLOCKS_CACHE` CaseBlocks cache, and the compiled differential harness (`$HIER_SCALE_SCRATCH/harness_hier`) remain.
- **Parallelism and timing:** `run_study2.py` uses fixed parallelism: its cold, warm and negative-control runs pass `max_workers=3` and `threads_per_worker=2`, so up to 3 stage workers prove stages in parallel with 2 threads each. `multi_hier.py` passes `threads=4` for both sub-kernels and the top kernel (the `bodies` step itself uses 1 thread). There is no command-line option or environment variable for these settings. Do not restrict the driver to one CPU. Wall times vary with the number of cores available and with machine load. In an independent fresh-clone run, the whole driver was restricted to one CPU while other jobs were running: `wall20k` took 522.0 s cold, about 2.8× the recorded 185.2 s. In the same run, peak RSS for `irred_chain_2500`, `wall20k` and `irred_chain_50000` was within 0.7% of the recorded values.

### Environment variables

| Variable | Meaning |
|---|---|
| `RATTLE_BIN` | Released `rattle` executable (`<rattle checkout>/build/rattle`). |
| `RATTLE_ROOT` | The `anthropics/rattle` checkout at `3237c1496` that holds the Bazel-built library proofs and checked logic (`bazel-bin/library/...`, `bazel-bin/bazel/checked_logic`). Optional when `RATTLE_BIN` is `<checkout>/build/rattle`. |
| `BLOCKS_CACHE` | Directory of the pre-checked CaseBlocks logic cache, written by `build_blocks_cache.py`. |
| `HIER_SCALE_SCRATCH` | Work directory for generated crates, caches and the differential harness. Default: `hier_scale/work/`. |
| `HIER_SCALE_RESULTS` | Where `run_study2.py` reads and writes its results. Default: `study2_results.json`. The driver skips any case already present in that file, so point this at a new file to re-run recorded cases without overwriting the recorded measurements. |
| `CASE_SPLIT_SCRATCH` | Optional work directory used by `diff_and_bench.py` defaults. Default: `case_split/work/`. |

### Short form (after building rattle as described in `paper/REPRODUCIBILITY.md`)

```bash
cd experiments/proved_blocks/hier_scale
export RATTLE_BIN=/path/to/rattle/build/rattle
export RATTLE_ROOT=/path/to/rattle
export BLOCKS_CACHE="$PWD/blocks_cache"
export HIER_SCALE_SCRATCH="$PWD/work"
python3 build_blocks_cache.py
export HIER_SCALE_RESULTS="$PWD/work/repro_results.json"
python3 run_study2.py irred_chain_2500     # representative small case
python3 run_study2.py low_reuse_chain_20000 # largest recorded peak RSS (6.90 GB)
```

`run_study2.py wall20k|ladder|low_reuse|unseen|neg` runs a subset; with no argument it runs all cases and negative controls recorded in Study 2. The `ladder` and `low_reuse` groups also run only their recorded cases. `run_study2.py unrecorded` runs `irred_chain_100000` and `low_reuse_chain_50000` (not run in the recorded study); either can also be named individually. The 100,000-node projection is about 13 GB for the top-level `theorem` step. The recorded numbers are in `study2_results.json`; do not replace them with a new run unless you are reproducing, not republishing.

## Published modules

All paths are relative to `experiments/`.

| Path | Role |
|---|---|
| `proved_blocks/lib/tool.py` | Driver for released rattle (contracts, theorem, bodies, verdict) and the CaseBlocks logic cache builder. Locates the toolchain through `RATTLE_BIN` / `RATTLE_ROOT`. |
| `proved_blocks/lib/fragments.py`, `rule.py`, `compose.py`, `logic/*.antt` | Proved-blocks fragment library, matcher, composer, and the CaseBlocks `Base` / `Blocks` logic. |
| `verified_compiler/emit_nullable.py`, `emit_case_batch.py`, `emit_factored.py`, `widen.py`, `mulopt.py`, `fused_s2_batch/proofs.antt` | Nullable-CASE emitter and the generator stack it imports. |
| `proved_blocks/gpr_spill_fix/gpr.py`, `simp.py`, `Gpr.antt`, `Simp.antt`; `proved_blocks/gpr_validity/Gpr.antt` | Wide-stage `gpr` and `simp` backends and their logic (the code imports the `gpr_spill_fix` versions). |
| `proved_blocks/codegen_opts/opt.py`, `Opt.antt`; `proved_blocks/register_pressure_review/improved_opt.py`; `proved_blocks/scale/opt_tail.py` | Wide-stage `opt` and `improved_opt` backends, `opt_tail`, and the `Opt` logic. |
| `proved_blocks/prestage_simplify/simplify_dag.py` | Pre-stage DAG simplifier, used to measure `raw_nodes` / `simp_nodes` / `retention`. |
| `proved_blocks/case_split/diff_and_bench.py`, `dag_split.py`, `harness_case_split.c`; `proved_blocks/null_collapse_staged/staged_c_expert.py`, `staged.py`; `proved_blocks/staged_composition/rattle_call_fast.S` | Differential harness and its helpers. |
| `proved_blocks/hier_scale/build_blocks_cache.py` | Builds the CaseBlocks cache (`Base`, `Blocks`, `Gpr`, `Simp`, `Opt`) into `$BLOCKS_CACHE`. |

`scalable_pipeline/partitioner.py` and `scalable_pipeline/hierarchical_compose.py` are the versions that include the later single-stage CSE node-numbering fix. That fix makes `hierarchical_compose._emit_wide_stage_lemmas` unshare each child expression, which shifts child-lemma numbering on shared sub-kernels (for example `irred_chain_2500` is then rejected at `kernel_theorem` with `` `C0.e_457` is not a definition ``). `multi_hier.py` therefore carries its own copy of the child-lemma emitter as it was when Study 2 ran, and uses it for children at or below its `split_threshold`; `scalable_pipeline/` itself is unchanged from the fixed version.

## What is not included

Generated kernel sources, proof artifacts, ELF binaries, and the built CaseBlocks cache are not published; the commands above regenerate them. Other files of the sibling folders named in the frozen plan (`prestage_simplify/`, `gpr_spill/`) are not published, apart from the modules listed above that the Study 2 driver imports. The 100k-node probe (`irred_chain_100000`) and `low_reuse_chain_50000` were not run in the recorded study (see `RESULTS.md`); `run_study2.py unrecorded` runs both.

## Redactions

Host-specific absolute paths in `run_study2.py`, `study2_results.json`, and one `$BLOCKS_CACHE` mention in `RESULTS.md` were replaced with environment variables so this tree does not contain host filesystem layout. One relative path in `PLAN.md` that pointed at unpublished `prestage_simplify/simplify_dag.py` was rewritten. Measurements, verdicts, intervals, caveats, and limitations text are otherwise unchanged.
