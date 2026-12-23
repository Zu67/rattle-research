# Final Verdict — Rattle Research

**Toolchain:** upstream [`anthropics/rattle`](https://github.com/anthropics/rattle) pinned at `3237c1496` (unmaintained research preview).
**Scope:** Core empirical claims below cover Phases 1–4. Experimental extensions (native-language baselines, multi-language frontends, hardware dispatch, verified optimization search, and the trillion-row harness) are included in [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) and [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) as exploratory artifacts outside the core headline claims.

---

## One-paragraph verdict

The original hypothesis — *automatically generate formally verified, hardware-optimized machine code from high-level data transformations that **consistently matches or outperforms** expert-written native implementations* — **fails as stated**. The correctness half holds for kernels that pass `rattle theorem` + `rattle verdict -O3` and live PySpark 4.0.1 differential checks: **0 wrong answers** on a frozen 120-query unseen suite. Completeness fails the pre-registered >=95% target (**66/120 = 55.0%**). All **54** failures fall into **8 distinct failure codes** in the extraction driver and code/proof generator; because **35/39 (89.7%)** of post-extraction SIMD (Variant E) theorem failures prove under scalar Variant A, the shortfall appears driven by localized generator/driver bugs rather than an AnTT scalability wall (a hypothesis that still requires fixing those bugs and re-running on a fresh suite to confirm). Performance is mixed and must be quoted with the competitor named: verified fused Rattle vs `zlib-ng` and stock `zlib` with C AVX-512 is a consistent win, **loses most cells to fused `libdeflate` + inline C AVX-512** because per-tile `asm fn` call-marshaling is 8.6x slower than an inlined C kernel, and Phase 3 FIFO-vs-C-file-I/O timings are **descriptive only** (not an apples-to-apples comparison; high run-to-run variance), not a kernel win over in-process C. Databricks Free Edition (ARM64) could not run x86-64 verified Rattle. A rigorous mixed/negative result is the deliverable.

---

## What is proven today

### Soundness (Phase 1 — frozen 120-query unseen Spark SQL suite)

| Claim | Number | Notes |
|---|---|---|
| Wrong answers vs live Spark | **0** | Evaluated on frozen 120-query suite ([`benchmarks/generalization_120/`](../benchmarks/generalization_120/)) |
| Live PySpark 4.0.1 lossless parity | **1,026/1,026** batches (142 ANSI overflow matches) | Exact value, nullability, and width parity |
| Out-of-grammar boundary probes | **20/20** PASS, fail-closed | Unsupported SQL falls back or rejects cleanly |
| Public API cold+warm (eligible queries) | **12/12** | 8/20 never reached Stage 6b |
| Fail-closed on proof failure | **yes** — no binary emitted | 0 contracts failures, 0 verdict failures, 0 180 s timeouts |
| Identifier-collision stratum | **15/15** | Unseen column/identifier names handled cleanly |

A proved static-PIE implements its **generated pre-optimization specification** down to x86-64 machine code under Rattle's TCB. Agreement with Spark SQL is **tested**, not proved. The extractor, host marshaling, IPC, fallback, and comparators remain trusted ([`PROOF_BOUNDARIES.md`](PROOF_BOUNDARIES.md)).

### Completeness, honestly (same frozen 120-query suite)

| Claim | Number | vs target |
|---|---|---|
| End-to-end Variant E proved | **66/120 (55.0%)** | **FAILS** >=95% (114/120) |
| Post-extraction theorem | **66/105 (62.9%)** | — |
| Extraction | **105/120 (87.5%)**; 15 extraction OOMs | Driver Cartesian product, not AnTT |
| SIMD lowering, no silent E->A | **105/105** | — |
| Verdict of theorems | **66/66** | — |
| Variant E failures that prove as Variant A | **35/39 (89.7%)** | Only 4 LEGACY split-helper cases fail both |

**Failure-code breakdown (8 distinct codes, 54 total failures):**
- Extraction domain Cartesian-product OOM (15)
- Nested `CASE` proof-script failure (11)
- Missing `negsuc` import in generated proof (6)
- `CASE` edge-case proof failure (6)
- Multi-`WHEN` `CASE` lowering/proof failure (5)
- `BOOL` nested `CASE` comma syntax bug (5)
- LEGACY split-helper proof failure (4)
- `rw` literal rewrite mismatch (2)

Queries with 8–10 columns went **0/10** because `check.py:_domain` ignores `DOMAIN_CAP=4096`. Queries with 21–50 operations went **0/15** under the generator bugs above, not a `grind` step-limit. Passing kernels: theorem p50 **10.000 s**, verdict p50 **4.196 s**, total cold p50 **15.000 s**.

### Fused pipeline (Phase 2 — [`columnar/rattle_fused_sota/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_fused_sota))

| Claim | Number | Source |
|---|---|---|
| Level-5 proof of streaming fused zlib + filter + project | **Proved** (exact equality to `Zlib.decode` + filter/project spec) | [`columnar/rattle_fused_sota/PHASE2_SOTA_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/rattle_fused_sota/PHASE2_SOTA_REPORT.md) |
| vs `zlib-ng 2.2.4` + C AVX-512 | **25/25 wins** (**1.26x–1.98x** committed; **1.29x–2.14x** quiet-box) | same |
| vs stock `zlib 1.3.1` + C AVX-512 | **25/25 wins** (**2.73x–3.19x** committed; **2.52x–3.26x** quiet-box) | same |
| Peak RSS vs unfused materialize | **2.80x** reduction | same |
| Upstream `zip::decompress` vs `libdeflate` | **1.21x** committed (`204.0 vs 247.8 ms`); **1.10x** quiet-box | ablation (a) |

Zero `axiom`/`admit`/`sorry`/`unsafe`/`--unproved` on the fused pipeline.

### Verified-executable projections (Phase 3 — [`spark/docs/phase3_bottleneck_analysis.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/docs/phase3_bottleneck_analysis.md))

| Claim | Number | Source |
|---|---|---|
| Output-validation gate | **Closed** | [`spark/docs/phase3_bottleneck_analysis.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/docs/phase3_bottleneck_analysis.md) |
| Full-toolchain pytest (Phase 3 snapshot) | **368/368**, **0 skipped** | same |
| `execute_sql` differential | **18/18** | same |
| `test_phase3_bench.py` | **20/20** | same |
| 1M `int32_ansi_add` FIFO `--worker` vs C file-I/O | **Descriptive only** (not apples-to-apples vs C). Recorded table: E 11.311 ms, C 15.260 ms. Symmetric rerun of the same code: C 15.275 ms, scalar A 11.000 ms, SIMD E 12.121 ms. Earlier run: C 13.776 ms, E 15.260 ms. | [`spark/docs/phase3_bottleneck_analysis.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/docs/phase3_bottleneck_analysis.md) |
| 1M `g1_case_gt100` Variant E FIFO vs C file-I/O | 13.540 ms vs 13.800 ms — **descriptive only**, within noise on a loaded box | same |

The Phase 3 harness refuses `.so` artifacts. `--stream` proved and was slower than FIFO (documented negative). `mmap` is rejected by the theorem prover.

### Databricks (Phase 4 — `benchmarks/phase4_databricks/`)

Live run on ARM Neoverse-V1 (`aarch64`): Photon locked ON (110/110), 0 correctness failures across Photon / DuckDB / PyArrow / native C. **Verified Rattle was NOT RUN** because x86-64 static-PIE executables cannot run on ARM64. See [`benchmarks/phase4_databricks/README.md`](../benchmarks/phase4_databricks/README.md).

---

## What fell short

### 1. Completeness 55% vs 95% (Phase 1)

The target was >=95% end-to-end Variant E proof+verdict on a frozen unseen suite with **zero query-specific fixes**. We scored **66/120**. Do not reframe this as "62.9% of extractable queries" in a headline: the pre-registered denominator is 120.

The evidence does **not** point to an AnTT scalability wall (compositional per-node proofs already closed the earlier step-count cliff, and 35/39 post-extraction SIMD failures prove under scalar Variant A), but confirming that all 8 failure classes are purely localized engineering bugs requires fixing them and re-running on a fresh unseen suite. Until then, the published completeness number stays **55.0%**.

### 2. `asm fn` call-marshaling vs fused `libdeflate` (Phase 2)

Against the strongest competitor — fused `libdeflate 1.23` + inline C AVX-512 — Rattle **lost 15/25 committed cells (17/25 quiet-box)**. Axis-1 all sizes: `libdeflate` **1.10x–1.12x**. Zipf L1 flipped from a claimed Rattle win to a **1.219x C win** on the quiet-box rerun. Robust Rattle wins vs `libdeflate` are high-entropy SplitMix64 (**1.15x–1.25x**).

Root cause, from the controlled ablation:

1. Upstream `zip::decompress` is **faster** than `libdeflate` (1.21x / 1.10x). The inflate engine is not the bottleneck.
2. Our AVX-512 filter+project is **8.6x slower** than inline C (`82.5 vs 9.6 ms`) because each 8-row tile pays **5 `asm fn` ABI calls + `vzeroupper` + stack `[i64; 8]` gather/scatter**. Rattle `3237c1496` emits a stub on every `asm fn` and does not inline it.
3. L2-streaming fusion is a real **2.80x RSS** win and a modest compute win vs unfused Rattle.

Do not attribute the `zlib-ng`/`zlib` wins solely to our codegen: ablation (a) assigns the inflate advantage to **upstream** Rattle.

### 3. Verified projections vs in-process C (Phase 3)

FIFO `--worker` vs C **file-I/O** is **descriptive only**, not an apples-to-apples speed comparison against C (different process and I/O boundary). The recorded 1M `a + b` table row (E 11.311 ms vs C 15.260 ms) is one noisy sample: a symmetric rerun of the same code gave C 15.275 ms, scalar A 11.000 ms, SIMD E 12.121 ms, and an earlier run of the same code gave C 13.776 ms and E 15.260 ms. On the recorded table, C is faster on 1M `a*b+c` (13.714 vs 19.961 ms) and five-col CASE (28.143 vs 34.440 ms); CASE `a>100` is within noise (13.540 vs 13.800). These timings are process+I/O-bound. In-process unproved C kernels are **1.086–5.762 ms** at 1M — roughly 10x faster. Historical G1-B `unproved-so` E/C is **116.3%–224.3%**. Variant E **trails Variant A** on the verified FIFO worker in **8/8** cells for the same `asm fn` reason. Closing the kernel gap requires an upstream Rattle inliner or a fused tile, not more Python harness work. A known worker-mode edge case (overflow exit code 0 vs expected 10) remains open and fails closed.

### 4. No verified-Rattle-vs-Photon number (Phase 4)

Databricks Free Edition serverless is ARM64. x86-64 `rattle verdict` PIEs cannot execute there, and Photon cannot be turned off. A future x86-64 Databricks or controlled same-host comparison would be a separate experiment.

### 5. Novelty, bounded

We have demonstrated per-query Spark-dialect projection -> `rattle verdict -O3` SIMD machine code, with fail-closed unsupported SQL and a public API that runs the proved Variant E PIE. We have **not** demonstrated a new proof engine, a verified Spark extractor, in-process verified `.so`s, or a faster engine than expert fused `libdeflate` + C. DBCert/Q*cert already compile SQL with proofs to imperative code; GenDB-V synthesizes verified engines at source level; upstream Rattle already verifies SIMD zlib to machine code.

---

## Answers to the three core research questions

**Q1. What have we demonstrated that existing systems have not already demonstrated?**
Per-query, proof-producing compilation of a restricted Spark SQL projection dialect (ANSI/LEGACY overflow, Kleene 3VL, left-first NULL gating) to 8-row SIMD kernels whose contracts are checked to x86-64 executable bytes, with **0 wrong answers** on 1,026 live Spark batches and fail-closed incompleteness. Integration and dialect fidelity, not a new verifier.

**Q2. Where, specifically, are we faster than the strongest competing implementations?**
- **Yes:** `zlib-ng 2.2.4` + C AVX-512 (25/25, 1.26x–1.98x / 1.29x–2.14x).
- **Yes:** stock `zlib 1.3.1` + C AVX-512 (2.73x–3.19x / 2.52x–3.26x).
- **Yes:** memory vs unfused materialize (2.80x peak RSS).
- **Mixed / mostly no:** fused `libdeflate` + inline C AVX-512 (10/25 committed, 8/25 quiet-box; Axis-1 and Zipf L6/L9 are losses).
- **Descriptive only / kernel no:** FIFO vs C file-I/O is not an apples-to-apples comparison (high 1M `a + b` variance); **no** vs in-process `clang -O3`.
- **No:** Photon (not run on ARM64).

**Q3. What mathematical guarantees do we provide that those implementations do not?**
For kernels that pass theorem+verdict: memory safety and functional agreement with the generated pre-optimization spec, checked to x86-64 machine code, including exact fused-stream equality to `Zlib.decode`. This does **not** cover SQL->spec. Failed proofs emit no binary.

---

## Experimental extensions included in this repository

The following modules are shipped in [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) and [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) as exploratory extensions beyond the core Phases 1–4 claims above:

| Extension | Path in this repo | Note |
|---|---|---|
| Native-language baselines (C, C++, Rust, DuckDB, Polars, PyArrow) | [`columnar/rattle_native_bench/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_native_bench) | Exploratory benchmark suite |
| Multi-language core (Python, JS, C-like frontends) | [`spark/rattle_core/`](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd/rattle_core) | Exploratory frontend extension |
| Hardware dispatch (CPUID AVX-512 / AVX2 / scalar) | [`columnar/rattle_hw_dispatch/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_hw_dispatch) | Exploratory runtime dispatch |
| Verified optimization search | [`columnar/rattle_verified_search/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_verified_search) | Exploratory search harness |
| Trillion-row benchmark harness | [`columnar/rattle_trillion_row/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_trillion_row) | Exploratory scale benchmark |

---

## Summary sentence

> We compiled a restricted Spark SQL projection dialect into x86-64 SIMD kernels whose contracts are machine-checked by Rattle. On a frozen 120-query unseen suite the kernels that proved were never wrong against live Spark (1,026/1,026 batches), but only 55% proved across 8 distinct extractor/generator failure codes. A Level-5 fused zlib decompress+filter+project pipeline beats zlib-ng and stock zlib, cuts peak RSS 2.80x versus unfused materialize, and loses most cells to fused libdeflate plus inline C AVX-512 because Rattle does not inline `asm fn` tiles. Databricks Free Edition (ARM64) could not run the verified x86-64 binaries.
