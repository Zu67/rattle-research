# Phase 4: Real-World Validation on Databricks Free Edition

Research charter, Phase 4.

> Compare equivalent workloads against Spark, Photon where independently confirmed available, DuckDB, PyArrow and optimized native C. Clearly distinguish local benchmarks from Databricks measurements. Do not make cross-hardware performance claims without appropriate controls.

**Scope note (important):** This package measures the *baseline engines* against each other on Databricks Free Edition. It does **not** measure verified Rattle code on Databricks, because the verified Rattle binaries are x86-64 + AVX-512 static-PIE executables and cannot run on the ARM host Free Edition provisioned. Nothing here supports or refutes a Rattle-vs-baseline performance claim. All numbers below are **Databricks ARM Neoverse-V1 measurements only**.

## Live run

| Item | Value |
|---|---|
| Run | Databricks job run (workspace URL and run IDs redacted) |
| Result | `SUCCESS`, execution 494 s, notebook wall time 486.6 s |
| Finished | Mon Dec 21, 2026, about 6:43 AM ET |
| Notebook | `/Users/<REDACTED>/rattle-databricks-bench/rattle_databricks_benchmark` (source copy: `rattle_databricks_benchmark.py`, bench version `0.2.0-phase4`) |
| Submit spec | `run_submit_phase4.json` (serverless env version 4; N=1,000,000; warmup 1; 5 iters; seed 20261220; Delta storage) |
| Correctness | **0 failures**; every engine output matched on every workload (exact row counts, canonical SHA-256 of values+NULLs, exact Arrow result dtype for DuckDB/PyArrow) |
| Photon plan checks | 110/110 `PASS` |
| Previous run (for reference) | Earlier v0.1.0 Databricks job run (workspace URL redacted) measured only Photon and native C; DuckDB and PyArrow were **not** included, which is why this fresh run was needed |

Raw evidence: `phase4_live_results.json` (full structured notebook results), `phase4_live_run_output.json` (Jobs API run output), `phase4_live_run_metadata.json` (run metadata), `phase4_results_table.json` (machine-readable table below).

## What can actually execute in Databricks Free Edition

Probed live at the start of the run:

| Capability | Observed |
|---|---|
| Compute | Serverless, `IS_SERVERLESS=TRUE`, client `4.10`, Spark 4.2.0 (Spark Connect), ANSI mode on |
| CPU | **ARM Neoverse-V1 (`aarch64`)**, 4 cores, NEON/ASIMD + SVE; **no AVX2 / AVX-512** |
| Memory | 15.28 GB |
| Photon | **Independently confirmed live**: physical plans show `PhotonScan`, `PhotonProject`, `PhotonColumnarToRow`, `PhotonResultStage`; 110/110 plan checks pass. **Locked ON**: reading or setting `spark.databricks.photon.enabled` is rejected with `CONFIG_NOT_AVAILABLE` |
| Standard (non-Photon) Spark | **Not available** on this serverless compute, so "Spark" and "Photon" are the same engine here |
| DuckDB | Not preinstalled; `pip install duckdb` succeeded at runtime (DuckDB 2.0.1); `delta_scan` read the Spark Delta tables directly |
| PyArrow | Preinstalled 19.0.1 (compute kernels + parquet) |
| Native C | gcc 13.3.0 available, `ctypes` shared-library loading works; **clang not installed** |
| Verified Rattle (x86-64 AVX-512) and AVX-512 C | **Cannot run** (ARM host); reported as NOT RUN, never substituted |
| Storage | Unity Catalog volume `/Volumes/rattle_bench_vol/data` |

## Workloads (identical inputs for every engine)

Seed `20261220`, NumPy PCG64, N = 1,000,000 rows. Data is written to Parquet, loaded by Spark into Delta tables, and read back; the read-back was byte-identical to the generated data for all 6 datasets.

- **Projections** (nullable INT32 / INT64; `a` 10% NULL, `b` 5% NULL): `P_ADD: a + b`, `P_SUB: a - (b + 1)`, `P_CASE: CASE WHEN a IS NULL OR b IS NULL THEN NULL WHEN a > 100 AND b < 50 THEN a + b ELSE a - b END`.
- **Filters** `SELECT a FROM t WHERE a > thresh` at 1%, 10%, 50%, 90% selectivity, on non-null columns and on columns with 5% NULLs (SQL `WHERE` drops NULLs).

## Engines and timing scopes

Medians in milliseconds over 5 samples after 1 warmup.

- **Photon**: `warm exec` = warm SQL execution into a noop sink (no rows returned to the client); `end-to-end .toArrow()` = SQL on the Delta table plus transfer of the result to the driver as Arrow. Both include Spark Connect round-trip overhead.
- **DuckDB** (in-process, same Python driver): `table to Arrow` = `delta_scan` of the same Delta table + query + Arrow result; `in-memory` = same query on the registered Arrow input. Default 2 threads; also run with `threads=1`.
- **PyArrow**: `Parquet to Arrow` = read the snappy Parquet source that Spark loaded into the Delta table + compute; `in-memory` = compute on the materialized Arrow input. Uses checked arithmetic (`add_checked`, `subtract_checked`) so overflow raises.
- **Native C**: gcc `-O3 -march=native` (and `-fno-tree-vectorize`, branchless/branchy filter variants), called through `ctypes` on decoded arrays. `kernel (cached)` excludes input decode and any Spark transfer.

**These scopes are not identical.** Compare within a scope: table-to-Arrow columns (Photon end-to-end, DuckDB table to Arrow, PyArrow Parquet to Arrow) are the closest like-for-like end-to-end comparison; in-memory and cached-kernel columns measure compute only.

## Results (Databricks Free Edition, ARM Neoverse-V1, live run <REDACTED>)

| Workload (N=1,000,000) | Photon warm exec (noop sink) | Photon end-to-end .toArrow() | DuckDB (2 thr) table to Arrow | DuckDB (2 thr) in-memory Arrow | DuckDB (1 thr) table to Arrow | PyArrow Parquet to Arrow | PyArrow in-memory | Best native C kernel (cached) | Best C variant | Parity (all engines) |
|---|---|---|---|---|---|---|---|---|---|---|
| P_ADD_i32 | 401.24 | 550.71 | 204.03 | 6.88 | 168.38 | 31.31 | 3.34 | 1.28 | c_O3_native | 9/9 match, 0 fail |
| P_SUB_i32 | 381.49 | 524.81 | 166.11 | 8.71 | 179.44 | 31.22 | 5.25 | 1.62 | c_scalar_novec | 9/9 match, 0 fail |
| P_CASE_i32 | 389.86 | 535.20 | 216.58 | 10.82 | 203.67 | 34.95 | 12.26 | 3.34 | c_O3_native | 9/9 match, 0 fail |
| P_ADD_i64 | 384.00 | 732.14 | 170.41 | 7.04 | 171.41 | 41.07 | 3.54 | 1.37 | c_O3_native | 9/9 match, 0 fail |
| P_SUB_i64 | 367.70 | 703.86 | 192.12 | 9.63 | 188.51 | 30.75 | 5.37 | 1.75 | c_O3_native | 9/9 match, 0 fail |
| P_CASE_i64 | 381.91 | 750.21 | 226.64 | 11.46 | 210.52 | 40.04 | 11.95 | 3.35 | c_scalar_novec | 9/9 match, 0 fail |
| F_nonnull_i32_1pct | 364.52 | 396.74 | 189.10 | 2.21 | 138.24 | 24.20 | 1.85 | 0.63 | c_scalar_branchless | 9/9 match, 0 fail |
| F_nonnull_i32_10pct | 352.75 | 423.69 | 146.00 | 2.46 | 163.54 | 23.63 | 1.75 | 0.63 | c_scalar_branchless | 9/9 match, 0 fail |
| F_nonnull_i32_50pct | 344.79 | 455.01 | 158.35 | 2.92 | 151.69 | 27.64 | 2.70 | 0.65 | c_scalar_branchless | 9/9 match, 0 fail |
| F_nonnull_i32_90pct | 355.26 | 481.50 | 158.98 | 3.54 | 205.72 | 24.20 | 2.21 | 0.63 | c_scalar_branchless | 9/9 match, 0 fail |
| F_nullable_i32_1pct | 345.76 | 397.20 | 188.78 | 2.74 | 169.30 | 24.14 | 2.50 | 0.78 | c_nullable_scalar | 8/8 match, 0 fail |
| F_nullable_i32_10pct | 345.32 | 391.01 | 202.52 | 3.10 | 202.28 | 27.68 | 3.96 | 0.78 | c_nullable_scalar | 8/8 match, 0 fail |
| F_nullable_i32_50pct | 346.18 | 434.83 | 195.10 | 3.28 | 151.98 | 28.67 | 7.27 | 0.79 | c_nullable_scalar | 8/8 match, 0 fail |
| F_nullable_i32_90pct | 350.45 | 478.35 | 157.87 | 4.20 | 177.83 | 26.88 | 5.58 | 0.85 | c_nullable_scalar | 8/8 match, 0 fail |
| F_nonnull_i64_1pct | 373.79 | 406.17 | 191.73 | 2.18 | 162.32 | 23.20 | 1.01 | 0.63 | c_scalar_branchless | 9/9 match, 0 fail |
| F_nonnull_i64_10pct | 377.94 | 437.86 | 170.72 | 2.57 | 182.14 | 24.12 | 1.66 | 0.65 | c_scalar_branchless | 9/9 match, 0 fail |
| F_nonnull_i64_50pct | 378.48 | 487.48 | 186.78 | 3.22 | 145.39 | 23.94 | 2.31 | 0.69 | c_scalar_branchless | 9/9 match, 0 fail |
| F_nonnull_i64_90pct | 379.49 | 731.02 | 184.12 | 3.52 | 173.95 | 25.12 | 2.40 | 0.64 | c_scalar_branchless | 9/9 match, 0 fail |
| F_nullable_i64_1pct | 358.24 | 401.16 | 155.97 | 2.88 | 156.05 | 27.61 | 1.92 | 0.76 | c_nullable_scalar | 8/8 match, 0 fail |
| F_nullable_i64_10pct | 348.58 | 403.94 | 162.15 | 3.07 | 184.13 | 26.17 | 3.42 | 0.79 | c_nullable_scalar | 8/8 match, 0 fail |
| F_nullable_i64_50pct | 360.19 | 463.48 | 169.23 | 3.79 | 165.69 | 33.18 | 6.93 | 0.83 | c_nullable_scalar | 8/8 match, 0 fail |
| F_nullable_i64_90pct | 343.88 | 652.32 | 165.98 | 4.36 | 257.02 | 28.63 | 5.29 | 0.84 | c_nullable_scalar | 8/8 match, 0 fail |

Parity column counts every checked engine output for that workload (Photon, DuckDB default and 1-thread in both scopes, PyArrow in both scopes, each C variant). Verified Rattle rows are NOT RUN and excluded.

## Hardware separation: local vs Databricks

- **Databricks numbers (this folder)** come from ARM Neoverse-V1 serverless compute.
- **Local numbers** elsewhere in research repo (G1-B, G2-B, and the [`columnar/rattle_simd_perf/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_simd_perf) gap study) come from x86-64 hosts with AVX-512, where the verified Rattle executables and hand-tuned AVX-512 C run.
- **No cross-hardware comparison is made or implied.** A Databricks-vs-local ratio would confound CPU architecture, SIMD width, core count, memory, and Spark Connect overhead. Any such claim needs the same binary and workload on controlled hardware.

## Honest interpretation

1. **No verified Rattle measurement exists on Databricks.** Phase 4 as run validates the baseline landscape and the environment, not Rattle's speed. Measuring verified Rattle here would require an aarch64 build of the verified executable (not in scope of current artifacts) or x86-64 compute, which Free Edition serverless did not provide.
2. **Native C is the fastest compute baseline on this ARM host** (0.63–3.36 ms cached kernels), but the C kernels here are scalar: `objdump` shows 0 NEON/SVE instructions in every C library, and the projection `-O3 -march=native` library is byte-identical to the `-fno-tree-vectorize` build. GCC does not auto-vectorize these overflow-checked, NULL-aware loops. So "optimized native C" on ARM means well-compiled scalar C, not SIMD C.
3. **Photon times are dominated by fixed overhead.** Warm Photon execution is about 344–401 ms for 1M rows regardless of workload, consistent with Spark Connect round-trip cost rather than compute; this is not a statement about Photon's engine speed on large data.
4. **DuckDB and PyArrow** sit between C and Photon on end-to-end table reads, and are close to C in-memory. DuckDB default used 2 threads on the 4-core host.
5. Results are single-run medians on shared serverless hardware; run-to-run variance across serverless allocations was not characterized.

## Free Edition limitations encountered

- ARM-only allocation in all runs so far; x86-64 verified Rattle and AVX-512 C cannot execute.
- Photon cannot be disabled, so there is no standard-Spark leg.
- clang is not installed, so no Clang-built C baseline.
- DuckDB is not preinstalled (runtime `pip install` worked).
- An earlier submission of this notebook (run `<REDACTED>`) failed in 14 s with `NameError: name 're' is not defined` because `re` was imported in a later cell; fixed by importing `re` at the top, then rerun as `<REDACTED>`.

## Reproduce

```bash
databricks workspace import /Users/<REDACTED>/rattle-databricks-bench/rattle_databricks_benchmark \
  --profile rattle-free --format SOURCE --language PYTHON --overwrite --file rattle_databricks_benchmark.py
databricks jobs submit --profile rattle-free --json @run_submit_phase4.json
databricks jobs get-run-output <task_run_id> --profile rattle-free
```
