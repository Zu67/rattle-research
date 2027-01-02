# Rattle Research

What does it take to compile high-level data transformations into formally verified x86-64 SIMD machine code—and where does it break? This repository is the **public research hub**: the paper draft, proof-boundary write-up, experiment records, Databricks measurements, claims registry, and the frozen 120-query evaluation suite for an empirical study using [Anthropic's Rattle](https://github.com/anthropics/rattle), a Rust-like, dependently typed systems language whose compiler produces machine-checked x86-64 static-PIE executables (pinned at `3237c1496`).

Implementation code lives in two standalone public repositories, pinned here by commit SHA:

| Repository | Pinned commit | Contents |
|---|---|---|
| **[rattle-spark](https://github.com/Zu67/rattle-spark)** | [`02d985e7be6f8fe6c68094d9729a95210ea4abbd`](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) | Spark SQL projection compiler, generated AnTT specs and proofs, scalar or 8-row SIMD kernels, `rattle verdict -O3` static-PIE executables, and Python, JavaScript, and C-like frontends (`rattle_core/`) |
| **[rattle-columnar](https://github.com/Zu67/rattle-columnar)** | [`d967723a6575563e3757828e3d8c39629a11928c`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) | Arrow-compatible columnar primitives, 5-tier filter + project benchmarks (including a `rattle verdict -O3` proved AVX-512 `asm fn` kernel), fused decode/decompress + filter + project pipelines, CPUID hardware dispatch, native-language baselines (C, C++, Rust, DuckDB, Polars, PyArrow), verified optimization search, and a trillion-row benchmark harness |

> **Scope & caveat:** Upstream `anthropics/rattle` is an **unmaintained research preview** with known soundness caveats and an x86-64 Linux target only. In this study, "formally verified" applies **only** to standalone static-PIE executables that pass `rattle theorem` and `rattle verdict -O3`, proving that the emitted x86-64 binary implements its generated AnTT specification under Rattle's trusted computing base. Agreement between Spark SQL and the generated specification is **tested**, not proved, and in-process `.so` shared-library timings come from `rattle build --unproved` (source crate checked by AnTT, binary **not** verdict-verified). See [`paper/PROOF_BOUNDARIES.md`](paper/PROOF_BOUNDARIES.md) for the full trust boundary.

It brings together three components:

- **Columnar execution** ([rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c)): Arrow-compatible columnar primitives, 5-tier filter + project benchmarks (including a `rattle verdict -O3` proved AVX-512 `asm fn` kernel), fused decode/decompress + filter + project pipelines, CPUID hardware dispatch, native-language baselines (C, C++, Rust, DuckDB, Polars, PyArrow), verified optimization search, and a trillion-row benchmark harness.
- **Spark SQL compiler** ([rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd)): a compiler from a restricted Spark SQL projection fragment to Rattle IR, generated AnTT specifications and proofs, scalar or 8-row SIMD kernels, and `rattle verdict -O3` static-PIE executables, plus Python, JavaScript, and C-like frontends (`rattle_core/`).
- **Research write-up** (`paper/`, `experiments/`, `benchmarks/`, `docs/`): the paper draft, final verdict, proof-boundary specification, experiment records, Databricks measurements, claims registry, and the frozen 120-query evaluation corpus.

## Summary of findings

All figures below reflect recorded measurements in this repository; negative and mixed results are reported alongside positive ones. See [`paper/FINAL_VERDICT.md`](paper/FINAL_VERDICT.md) and [`BENCHMARKS.md`](BENCHMARKS.md) for full tables and measurement conditions.

- **Soundness (tested against live Spark):** On a frozen 120-query unseen Spark SQL projection suite, no wrong answers were observed across **1,026/1,026** live PySpark 4.0.1 parity batches (including 142 ANSI overflow matches) and **20/20** fail-closed out-of-grammar boundary probes. Failing proofs fail closed and emit no binary. *(The frozen 120-query corpus, 20 boundary probes, and deterministic generator are bundled in [`benchmarks/generalization_120/`](benchmarks/generalization_120/); full evaluation tables are in [`paper/FINAL_VERDICT.md`](paper/FINAL_VERDICT.md) and [`paper/PAPER_DRAFT.md`](paper/PAPER_DRAFT.md).)*
- **Proof completeness (negative result):** Only **66/120 (55.0%)** queries proved end-to-end as SIMD (Variant E), missing the pre-registered 95% target. All **54** failures fall into **8 distinct failure codes** across extraction and code/proof generation (15 extraction Cartesian-product OOMs, plus 39 SIMD theorem failures across 7 generator/proof-script bug classes). Queries with 8–10 columns went **0/10** and 21–50 operation queries went **0/15**. Because **35/39 (89.7%)** of post-extraction SIMD failures do prove under scalar Variant A, the shortfall appears driven by localized extractor/generator bugs rather than an AnTT scalability wall—though that remains a hypothesis until those bugs are fixed and re-evaluated on a fresh suite.
- **Columnar filter + project (128K rows, L3-resident):**
  - **Verdict-verified AVX-512 `asm fn` executable (compute-only):** **86.1 µs** (**38.79 GB/s**, **6.35×** faster than PyArrow's 546.3 µs, within 3% of hand-written C AVX-512 at 83.6 µs); end-to-end through the persistent `memfd` worker is **545.0 µs** (**1.00×** vs PyArrow) because of IPC buffer copying ([`phase2/PHASE2_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase2/PHASE2_REPORT.md) in rattle-columnar).
  - **In-process `.so` (`--unproved` link, crate AnTT-checked only, zero-copy):** **126.39 µs** (**25.72 GB/s**, **4.6×** vs PyArrow) in Phase 1 ([`phase1/PHASE1_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase1/PHASE1_REPORT.md) in rattle-columnar), **114.0 µs** (**4.79×** vs PyArrow) in Phase 2, and **62.8 µs** (**13.26×** vs PyArrow) when fused directly on RLE/FOR/dictionary-encoded columns ([`phase2/PHASE2_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase2/PHASE2_REPORT.md) in rattle-columnar).
- **Fused decompress + filter + project (verified executable, Level 5):** Verified streaming `zip::decompress` + AVX-512 filter + project beats `zlib-ng` (**1.26×–2.14×**) and stock `zlib` (**2.52×–3.26×**) and cuts peak RSS **2.80×** versus unfused materialization, but **loses 15/25 cells (17/25 on a quiet box)** to fused `libdeflate 1.23` plus inline C AVX-512 because Rattle does not inline `asm fn` tiles (per-tile call/marshaling overhead makes the Rattle filter+project stage 8.6× slower than inline C). See [`rattle_fused_sota/PHASE2_SOTA_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/rattle_fused_sota/PHASE2_SOTA_REPORT.md) in rattle-columnar.
- **Databricks (negative / blocked result):** No verified-Rattle-versus-Photon comparison exists because the available Databricks Free Edition runtime is ARM64 (`aarch64`) and cannot execute x86-64 Rattle binaries ([`benchmarks/phase4_databricks/README.md`](benchmarks/phase4_databricks/README.md)).

## Repository layout

| Path | Contents |
|---|---|
| [rattle-columnar @ `d967723a6575563e3757828e3d8c39629a11928c`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) | Columnar execution library and benchmarks: `phase1/`, `phase2/`, `phase3/`, `rattle_simd_lib/`, `rattle_simd_compress/`, `rattle_simd_perf/`, `rattle_fused_sota/`, `rattle_hw_dispatch/`, `rattle_native_bench/`, `rattle_verified_search/`, `rattle_trillion_row/` |
| [rattle-spark @ `02d985e7be6f8fe6c68094d9729a95210ea4abbd`](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) | Spark SQL projection compiler, multi-language frontends (`rattle_core/`, `rattle_spark/`), tests, benchmarks, and docs |
| [`paper/`](paper/) | Paper draft, final verdict, proof boundaries, prior art and novelty, architecture diagrams, silent-corruption demos, reproducibility guide, figures |
| [`experiments/`](experiments/) | Experiment records EXP-001 through EXP-009, the EXP-008 reproducibility artifacts, a toy existing-software spec-extraction demo, the [grouped-stores study](experiments/proved_blocks/grouped_stores/RESULTS.md) (grouping versus store width), and the [hierarchical proof composition scaling study](experiments/proved_blocks/hier_scale/RESULTS.md) (flat 20,015-node 50M-step wall vs hierarchical proofs through 50k nodes), plus the [case-splitting](experiments/proved_blocks/case_split/README.md), [pre-stage simplification](experiments/proved_blocks/prestage_simplify/README.md), [joint partitioner](experiments/proved_blocks/joint_partitioner/README.md), [range-lookup](experiments/proved_blocks/range_lookup/README.md) and [range-lookup extension](experiments/proved_blocks/range_lookup_ext/README.md) studies |
| [`benchmarks/generalization_120/`](benchmarks/generalization_120/) | Frozen 120-query unseen Spark SQL projection suite, 20 fail-closed boundary probes, and deterministic generator |
| [`benchmarks/phase4_databricks/`](benchmarks/phase4_databricks/) | Databricks Free Edition benchmark script and recorded results |
| [`docs/`](docs/) | Claims registry and existing-software acceleration feasibility study |
| [`BENCHMARKS.md`](BENCHMARKS.md) | Summary of measured benchmark results |
| [`RESEARCH.md`](RESEARCH.md) | Research synthesis on upstream Rattle |
| [`MISSION.md`](MISSION.md) | Research objective and scope |

## Getting started

See [`paper/REPRODUCIBILITY.md`](paper/REPRODUCIBILITY.md) for full reproduction commands and environment requirements.

### Requirements

- Linux x86-64 with AVX2 / AVX-512 for running verified executables and SIMD benchmarks.
- Python 3.11+ with `pyarrow`, `numpy`, `pytest`, and (for live Spark parity tests) `pyspark` + Java 17+.
- Upstream [`anthropics/rattle`](https://github.com/anthropics/rattle) built at `3237c1496` with `RATTLE_ROOT` pointing to the checkout (required to re-run `rattle theorem` / `rattle verdict -O3`; unit tests that do not invoke the Rattle toolchain run without it).

### Quick checks (without a Rattle toolchain)

```bash
# Spark compiler unit tests and semantic checks
git clone https://github.com/Zu67/rattle-spark.git
git -C rattle-spark checkout 02d985e7be6f8fe6c68094d9729a95210ea4abbd
cd rattle-spark
python3 -m unittest discover -s tests
python3 -m rattle_spark.check
python3 -m rattle_spark.gate

# Columnar manifest, verified search, and hardware dispatch tests
git clone https://github.com/Zu67/rattle-columnar.git
git -C rattle-columnar checkout d967723a6575563e3757828e3d8c39629a11928c
cd rattle-columnar
python3 -m rattle_verified_search verify-lock
pytest rattle_verified_search/tests rattle_hw_dispatch/tests rattle_native_bench/tests

# Frozen 120-query suite (this hub)
cd /path/to/rattle-research/benchmarks/generalization_120
python3 generate_suite.py
```

### Key documents

- **Trust boundary:** [`paper/PROOF_BOUNDARIES.md`](paper/PROOF_BOUNDARIES.md)
- **Overall verdict:** [`paper/FINAL_VERDICT.md`](paper/FINAL_VERDICT.md)
- **Paper draft:** [`paper/PAPER_DRAFT.md`](paper/PAPER_DRAFT.md)
- **Claims registry:** [`docs/CLAIMS_REGISTRY.md`](docs/CLAIMS_REGISTRY.md)
- **Reproducibility:** [`paper/REPRODUCIBILITY.md`](paper/REPRODUCIBILITY.md)
- **90-second walkthrough:** [`paper/DEMO_90S.md`](paper/DEMO_90S.md)

## License

MIT License — see [`LICENSE`](LICENSE). Third-party attributions for upstream `anthropics/rattle` (Apache-2.0) are in [`NOTICE`](NOTICE).
