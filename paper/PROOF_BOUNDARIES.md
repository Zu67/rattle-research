# Mathematical Proof Boundaries

**Toolchain:** upstream [`anthropics/rattle`](https://github.com/anthropics/rattle) at `3237c1496` (unmaintained research preview).
**Related claim:** [`../docs/CLAIMS_REGISTRY.md`](../docs/CLAIMS_REGISTRY.md) (`C-TCB-01`).

## 1. The guarantee, stated precisely

For a **proved static-PIE** produced by `rattle verdict -O3`, the Rattle toolchain checks:
1. the generated Rattle/MIR program is well-typed and its contracts are proved in AnTT (`rattle contracts`, `rattle theorem`);
2. the verified backend's lowering from MIR to the x86-64 Linux executable preserves MIR semantics (upstream backend refinement);
3. the kernel functions carry the generated contracts, e.g. `eval_row`, `run_batch`, and for Variant E `eval_tile8`: output value, validity bit, and ANSI overflow flag agree with the **pre-optimization IR specification** (`agrees` / `batch_agrees` / `eval_tile8_post`).

So the machine-checked statement is of the form:

> For every well-formed input batch *b*, if `run_batch` returns normally, its output column equals `spec_preopt(b)`, where `spec_preopt` is the AnTT encoding of the **pre-optimization** extracted IR, including ANSI overflow-as-error or LEGACY wrapping, Kleene 3VL, left-first NULL/overflow gating, and dead-branch suppression in `CASE`.

What this does **not** say: that `spec_preopt` equals what Spark computes for the SQL text. That link is established only by differential testing against live PySpark.

## 2. Trusted Computing Base (TCB)

| # | Component | Why trusted | Evidence / mitigation |
|---|---|---|---|
| T1 | AnTT kernel, elaborator, cache | Upstream: "no person has read the kernel line by line"; known soundness caveats | Upstream threat model |
| T2 | Rattle front end (surface Rattle -> MIR) | Proofs are about MIR | Upstream threat model |
| T3 | MIR semantics, program logic, backend theorem statements, stdlib contracts | Definitions | Upstream threat model |
| T4 | x86 and Linux models | Tested, not proved to match real hardware/OS | Upstream threat model |
| T5 | `rattle` executable, bootstrap, Bazel, caches | Compiler binary not itself verified | Upstream threat model; built from `3237c1496` |
| T6 | **Spark plan extractor** (`extract_sql`, Catalyst `optimizedPlan()` snapshot) | Python; not proved | Bounded sampled-row Catalyst-vs-IR checker (`check`, `gate`); live PySpark differential tests (past bugs caught here included analyzed-vs-optimized plan mismatch and expression edge cases) |
| T7 | **Spec and proof generator** (Python `specs.py`, `batch_proofs.py`, `simd_lowering.py`) | Generated specs could encode the wrong semantics | Root spec pinned to pre-opt IR; mutation tests with original-passes controls |
| T8 | Reference semantics document ([`spark/docs/semantics.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/docs/semantics.md)) | Hand-written model of Spark behavior | Measured against live Spark 4.0.1 |
| T9 | **Host marshaling**: Arrow/NumPy <-> RSK1 batch files, RSO1 output decode, Python driver | Outside Rattle | Unit and differential tests |
| T10 | **IPC / process boundary** for columnar workers (pipe RPC, `memfd`, `pread64`/`pwrite64`) | Outside proof; C baselines timed in-process | Residual IPC attribution documented in [`columnar/rattle_simd_perf/PERF_GAP_STUDY.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/rattle_simd_perf/PERF_GAP_STUDY.md) |
| T11 | Spark fallback path (`_spark_fallback`) | Plain PySpark plumbing | Regression tests (including duplicate-alias handling) |
| T12 | Parity comparators in demo/benchmark harness | Test oracle | Strict width-preserving lossless comparison |
| T13 | Hardware and OS at run time | Upstream assumes no CPU/kernel bugs, no debugger, etc. | Upstream threat model |

## 3. What is proved vs. not proved

| Artifact | Proved? | Level | Notes |
|---|---|---|---|
| [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) proved static-PIE (`rattle verdict -O3`) | **Yes** | Functional contract on `eval_row`/`run_batch`/`eval_tile8` vs pre-opt spec; `main` uses unconfined file I/O and has no functional `ensures` | Verified execution path |
| [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) `.so` (`rattle link --unproved --image`) | **No** | Crate-level checks at most | `rattle verdict --image` refuses exported `extern "C"` functions. Labeled `unproved-so`. Demo step 5b times this `.so` |
| [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) `execute_sql` public API | **Yes** when `proved=True` | Runs scalar Variant A by default; explicit `variant='E'` with `proved=True` runs the proved static-PIE Variant E | See [`rattle_spark/`](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd/rattle_spark) |
| Columnar `perf_worker` (gap study) | **Yes** | **Level 5**: `result == length (filter_gt_expected a thresh n)` and `take result out.new == filter_gt_expected a thresh n` | 14 pure-Rattle functions; 5/5 mutations rejected |
| Columnar `superopt_worker` | **Yes** | Level 5 exact output equality (scalar, AVX2, AVX-512, dispatcher, dict, RLE) | See [`columnar/PHASE3_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/PHASE3_REPORT.md) |
| Columnar `fused_zlib_stream` (Phase 2 SOTA) | **Yes** | **Level 5** exact equality to `Zlib.decode` + filter/project spec | Links upstream verified `zip::decompress` |
| Columnar `.so` (`fused_encoded`, `arrow_kernel`, `col_lib`) | **No** (linked `--unproved`) | Source crate AnTT-checked only; binary not verdict-verified | `asm fn` lowers to scalar reference in `.so` builds (0 ZMM instructions) |

### Level definitions used in this project
- **Level 3 (safety):** `#[total]`, `#[never_panics]`, memory safety, slice bounds, count/length bounds (e.g. `result <= n`).
- **Level 5 (functional correctness):** exact output equality with a pure specification, including values, ordering, and completeness.

## 4. Scope of the SQL fragment
Single-output `Project` over a leaf relation; `BOOL`/`INT32`/`INT64`; `+`, `-`, `*`, unary minus, integer comparisons, `IS [NOT] NULL`, `AND`/`OR`/`NOT`, `CASE`; ANSI or LEGACY overflow. Not handled natively: strings, decimals, floats, dates, casts left in the IR (not SIMD-lowerable), filters/joins/aggregates, views/CTEs/subqueries (fail closed to Spark fallback).

## 5. Known gaps that weaken any "verified end-to-end" wording
- Extraction is trusted (T6). The proof starts at the generated spec, not at the SQL text.
- Upstream `anthropics/rattle` is an unmaintained research preview whose AnTT kernel has known caveats (T1).
- Demo step 5b and the G1-B breakdown benchmarks time an `--unproved` `.so`, not a verdict-verified static-PIE.
- Proof completeness on the frozen 120-query unseen suite is 66/120 (55.0%), with 0/10 on 8–10 column queries and 0/15 on 21–50 op queries.
- `main` in the static-PIE wrapper performs file/FIFO I/O outside the functional `ensures` contract on `run_batch`.

## 6. Recommended wording
- Say: "Each generated kernel that passes `rattle theorem` and `rattle verdict -O3` is machine-checked to implement its generated pre-optimization specification at the x86-64 machine-code level, relative to Rattle's TCB."
- Say: "Agreement with Spark SQL is established by differential testing against live PySpark, not by proof."
- Do **not** say: "verified Spark SQL end-to-end", "verified SIMD execution" for any `.so` timing, or "verified demo" for `demo.sh` step 5b.
