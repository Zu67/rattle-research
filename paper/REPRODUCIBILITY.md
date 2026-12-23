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
