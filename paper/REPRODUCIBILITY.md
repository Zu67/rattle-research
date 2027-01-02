# Reproducibility Guide

This guide explains how to reproduce the tests, proofs, and benchmarks for this study on a clean Linux x86-64 machine. Implementation code is not vendored in this hub; clone the pinned standalone repositories:

- **rattle-spark** at [`02d985e7be6f8fe6c68094d9729a95210ea4abbd`](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd)
- **rattle-columnar** at [`d967723a6575563e3757828e3d8c39629a11928c`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c)

The frozen 120-query evaluation corpus remains in this hub under [`benchmarks/generalization_120/`](../benchmarks/generalization_120/).

## Environment requirements

- **OS / CPU:** Linux x86-64; AVX-512 (`avx512f/dq/cd/bw/vl/vbmi/vbmi2/vnni/vpopcntdq`) is required for AVX-512 `asm fn` kernels and SIMD benchmarks.
- **Python:** Python 3.11+ with `numpy`, `pyarrow`, `pytest`, and (for live Spark differential tests) `pyspark` + Java 17+.
- **Native compilers:** GCC 13+ (or Clang 17+) for C/C++ baselines; `zlib`, `zlib-ng`, and `libdeflate` development headers for Phase 2 SOTA decompression benchmarks.
- **Rattle toolchain (only for re-running proofs/verdict builds):** Clone and build [`anthropics/rattle`](https://github.com/anthropics/rattle) at commit `3237c1496`, then export `RATTLE_ROOT` to the checkout directory:

```bash
export RATTLE_ROOT=/path/to/rattle
export PATH="$RATTLE_ROOT/bazel-bin/rattle:$PATH"
```

> **Note:** For the hierarchical study, use the setup in the [hierarchical section](#hierarchical-proof-composition-scaling-study) below.

> **Note:** Upstream `anthropics/rattle` is an unmaintained research preview. Unit tests, manifest checks, and Python-level compiler tests run without a Rattle installation; `rattle theorem` and `rattle verdict -O3` builds require `RATTLE_ROOT`.

## Checkout the pinned implementation repositories

```bash
git clone https://github.com/Zu67/rattle-spark.git
git -C rattle-spark checkout 02d985e7be6f8fe6c68094d9729a95210ea4abbd

git clone https://github.com/Zu67/rattle-columnar.git
git -C rattle-columnar checkout d967723a6575563e3757828e3d8c39629a11928c
```

## Offline checks (no Rattle toolchain required)

```bash
# 1. Spark SQL compiler tests & bounded semantic checks
cd rattle-spark
python3 -m unittest discover -s tests
python3 -m rattle_spark.check
python3 -m rattle_spark.gate

# 2. Columnar proof-manifest lock check & unit tests
cd ../rattle-columnar
python3 -m rattle_verified_search verify-lock
pytest rattle_verified_search/tests rattle_hw_dispatch/tests rattle_native_bench/tests

# 3. Verify deterministic regeneration of the frozen 120-query suite
cd /path/to/rattle-research/benchmarks/generalization_120
python3 generate_suite.py

# 4. Existing-software spec-extraction toy demo
cd /path/to/rattle-research/experiments/existing_software_spec_demo
python3 -m unittest test_feasibility.py
```

## Re-running proofs and benchmarks (requires `RATTLE_ROOT`)

| Component | Command | Recorded output |
|---|---|---|
| Spark end-to-end demo (scalar & SIMD) | `cd rattle-spark && python3 -m rattle_spark.demo` | [`benchmarks/G1B_BENCHMARK_REPORT.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/benchmarks/G1B_BENCHMARK_REPORT.md) |
| Columnar Phase 1 transport (Q4) | `cd rattle-columnar && python3 phase1/bench_q4_transport.py` | [`phase1/q4_results.json`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase1/q4_results.json) |
| Columnar Phase 2 primitives & A–E | `cd rattle-columnar && python3 phase2/bench/bench_ae.py` | [`phase2/results/bench_ae.json`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase2/results/bench_ae.json) |
| Columnar Phase 2 fused decode/zlib (3A/3B) | `cd rattle-columnar && python3 phase2/fused/bench_3a.py && python3 phase2/fused/bench_3b.py` | [`phase2/results/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/phase2/results) (`fused_*.json`) |
| Columnar Phase 2 SOTA fused zlib | `cd rattle-columnar/rattle_fused_sota && python3 bench/bench_phase2_sota.py` | [`rattle_fused_sota/PHASE2_SOTA_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/rattle_fused_sota/PHASE2_SOTA_REPORT.md) |
| Columnar Phase 3 superopt & templates | `cd rattle-columnar && python3 phase3/bench_pass2.py` | [`phase3/results/pass2b_results.json`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase3/results/pass2b_results.json) |
| EXP-008 unchecked RSO1 proof artifact | `cd experiments/EXP-008 && python3 generate_batches.py` | `experiments/EXP-008/README.md` |
| Phase 4 Databricks benchmark | Upload `benchmarks/phase4_databricks/rattle_databricks_benchmark.py` to Databricks | `benchmarks/phase4_databricks/phase4_results_table.json` |

## Verification boundary reminder

- Only standalone static-PIE executables produced by `rattle verdict -O3` (without `--unproved`) carry machine-checked x86-64 proofs.
- In-process `.so` shared objects built with `rattle build --unproved` check the source crate with AnTT but do **not** verify the linked shared object.
- See [`PROOF_BOUNDARIES.md`](PROOF_BOUNDARIES.md) for the complete trusted computing base.

## Hierarchical proof composition scaling study

Study: [`experiments/proved_blocks/hier_scale/`](../experiments/proved_blocks/hier_scale/README.md). The modules imported by its driver are included in this repository, so a clean clone plus released rattle is enough to re-run the proofs and differential tests.

### Hardware and software

- Linux x86-64 with AVX-512. 8 GB or more of free RAM is recommended. Recorded peak RSS is about 6.6 GB for `irred_chain_50000` and 6.9 GB for `low_reuse_chain_20000`, the largest recorded case by memory use. The small representative case `irred_chain_2500` recorded 1.04 GB.
- Python 3.11+ (standard library only), GCC, `nm` (binutils), Bash.
- Disk: Keep more than 8 GB of free disk space for the work directory. The driver checks free space in `$HIER_SCALE_SCRATCH` and refuses to run or skips the remaining cases of a ladder when less than 8 GB is free. In an independent run, the CaseBlocks cache took 315 MB and the 50,166-node working directory reached 1.7 GB.
- Released [Rattle](https://github.com/anthropics/rattle) at commit `3237c1496`, binary SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`. Building it from source needs considerably more resources than running the study with an existing build. According to [upstream's README at this commit](https://github.com/anthropics/rattle/blob/3237c1496/rattle/README.md), bootstrapping takes four to six hours on 12 cores with 32 GiB of memory, and needs rustup, network access, Bash 4.4 or later, GNU coreutils 8.31 or later, and the x86 model in `../x86-model`. Upstream also lists x86-64 Linux with AVX2, gcc, and Bazelisk installed as `bazel`; the library proofs and checked logic are Bazel outputs. Upstream's general requirements are 16 GiB of memory and about 10 GB of disk.

### 1. Build released rattle

```bash
git clone https://github.com/anthropics/rattle.git
cd rattle
git checkout 3237c1496
# Build the compiler as described in the upstream README ("Building from source").
# This produces build/rattle.
sha256sum build/rattle    # expect f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0
# Build the library proofs and checked logic that the proof commands load:
bazel build //bazel:checked_logic //bazel:checked_linux_logic //library/core //library/os //library/access //library/heap //library/global //library/alloc //library/std
export RATTLE_ROOT="$PWD"
export RATTLE_BIN="$PWD/build/rattle"
cd ..
```

### 2. Clone this repository and build the CaseBlocks cache

```bash
git clone https://github.com/Zu67/rattle-research.git
cd rattle-research
git checkout main
cd experiments/proved_blocks/hier_scale
export BLOCKS_CACHE="$PWD/blocks_cache"
export HIER_SCALE_SCRATCH="$PWD/work"
python3 build_blocks_cache.py             # checks the CaseBlocks logic once (about 10 s here)
```

### 3. Re-run a representative subset

`run_study2.py` skips cases already recorded in its results file, so write reproduction results to a new file:

```bash
export HIER_SCALE_RESULTS="$PWD/work/repro_results.json"
python3 run_study2.py irred_chain_2500        # 2,508 nodes, depth 1
python3 run_study2.py wall20k                    # the 20,015-node case that failed flat composition
python3 run_study2.py neg                     # two spec-mismatch negative controls, both must be rejected
```

Each case runs cold from an empty cache, then warm, then a differential test of the produced `rattle verdict` executable against an independent scalar C evaluator (31,360 rows) plus a stack-guard check that must end in `SIGTRAP`. Recorded values: `irred_chain_2500` 44.0 s cold / 19.3 s warm, 1,040.5 MB peak RSS; `scale_20k_wide_shared_dag` 185.2 s cold / 57.6 s warm, 2,119.5 MB.

After each case finishes, the driver deletes that case's generated sources, proof artifacts, cache and executables, as well as its differential-test libraries. Negative-control artifacts are also deleted. There is no command-line option to keep them. The results file, the separate `BLOCKS_CACHE` CaseBlocks cache, and the compiled differential harness (`$HIER_SCALE_SCRATCH/harness_hier`) remain.

### Parallelism and timing

`run_study2.py` uses fixed parallelism: its cold, warm and negative-control runs pass `max_workers=3` and `threads_per_worker=2`, so up to 3 stage workers prove stages in parallel with 2 threads each. `multi_hier.py` passes `threads=4` for both sub-kernels and the top kernel (the `bodies` step itself uses 1 thread). There is no command-line option or environment variable for these settings. Do not restrict the driver to one CPU. Wall times vary with the number of cores available and with machine load. In an independent fresh-clone run, the whole driver was restricted to one CPU while other jobs were running: `wall20k` took 522.0 s cold, about 2.8× the recorded 185.2 s. In the same run, peak RSS for `irred_chain_2500`, `wall20k` and `irred_chain_50000` was within 0.7% of the recorded values.

### 4. Re-run the largest case

```bash
python3 run_study2.py low_reuse_chain_20000   # 28,917 nodes, recorded 6.90 GB peak RSS
```

Recorded: 2,495.5 s cold / 431.4 s warm, 6,895.5 MB peak RSS. The largest case by node count is `irred_chain_50000` (50,166 nodes; recorded 954.1 s cold / 920.6 s warm, 6,567.7 MB):

```bash
python3 run_study2.py irred_chain_50000
```

The full recorded study is `python3 run_study2.py` with no arguments. It runs only the cases and negative controls recorded in `study2_results.json`.

Two additional cases that the driver supports were not run in the recorded study: `irred_chain_100000` and `low_reuse_chain_50000`. To run them explicitly, use a separate results file:

```bash
HIER_SCALE_RESULTS="$PWD/work/unrecorded_results.json" python3 run_study2.py unrecorded   # not run in the recorded study
```

Either case can also be named individually. The 100,000-node projection is about 13 GB for the top-level `theorem` step, so that case may need more than the recommended 8 GB of RAM.

Compare `cold.ok`, `spec_identical`, `diff.rows`, and `diff.stack_trap_sigtrap` in the reproduction results with `study2_results.json`; wall times and RSS vary between machines.

## Later proved-blocks studies

The case-splitting, pre-stage simplification, joint partitioner, range-lookup and range-lookup extension studies are published under [`experiments/proved_blocks/`](../experiments/proved_blocks/), and the remaining flat-pipeline files are in [`scalable_pipeline/`](../experiments/proved_blocks/scalable_pipeline/README.md). Each study README gives a representative command, the expected outcome, and recorded time and memory:

| Study | README | Representative case |
|---|---|---|
| Case splitting | [`case_split/README.md`](../experiments/proved_blocks/case_split/README.md) | `t10x_tree_01`, plus the `mut_wrong_cut_val` negative control |
| Pre-stage simplification | [`prestage_simplify/README.md`](../experiments/proved_blocks/prestage_simplify/README.md) | `unseen_ps_ladder_60` |
| Joint partitioner | [`joint_partitioner/README.md`](../experiments/proved_blocks/joint_partitioner/README.md) | baseline partition of `unseen_range_sum_20` |
| Range lookup | [`range_lookup/README.md`](../experiments/proved_blocks/range_lookup/README.md) | `unseen_rl_tax_brackets_10`, plus the `neg_wrong_table_entry` negative control |
| Range-lookup extension | [`range_lookup_ext/README.md`](../experiments/proved_blocks/range_lookup_ext/README.md) | `unseen_rle_gapped_credit_12_nz` |

Use the same released rattle build and CaseBlocks cache as the hierarchical study above (steps 1 and 2). The representative cases are small: each recorded peak RSS is about 0.9–1.1 GB, and each takes well under a minute on an unloaded machine. The full study drivers rewrite their recorded result files, so copy those files aside before running a full study. Scratch output goes to a `work/` directory inside each study folder unless the study's scratch variable is set.

The `plan_freeze_sha`, `freeze` and `source_head` fields record non-public planning commits; they are kept so regenerated files match the recorded ones.

These studies use parallel workers and multi-threaded proofs. Do not take timing measurements with the process restricted to one CPU; use multiple CPUs on an otherwise unloaded machine.
