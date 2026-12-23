# Proof-Producing Compilation of Spark SQL Projections to Verified SIMD Machine Code: An Adversarial Evaluation

**Draft — Phase 5B.**
**Toolchain:** upstream `anthropics/rattle` pinned at `3237c1496` (unmaintained research preview). Core evaluation covers Phases 1–4; exploratory extensions are shipped in [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) and [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd).

**Live coordination (does not replace this cutoff):** [`../docs/CLAIMS_REGISTRY.md`](../docs/CLAIMS_REGISTRY.md).

---

## Abstract

We ask whether high-level data transformations can be compiled automatically into formally verified, hardware-optimized machine code that consistently matches or outperforms expert-written native code. We built two systems on Anthropic's Rattle, a dependently typed systems language whose `rattle verdict` checks programs down to x86-64 Linux executable bytes: *rattle-spark*, which translates a restricted fragment of Spark SQL projections into Rattle kernels with generated AnTT proofs, including 8-row SIMD tile lowerings; and *rattle-columnar*, a library of verified columnar kernels and fused (de)compression/decode → filter → projection pipelines.

**Correctness (Phase 1, frozen 120-query unseen Spark SQL suite).** Soundness holds: **0 wrong answers** across **1,026/1,026** live PySpark 4.0.1 parity batches, **20/20** out-of-grammar boundary probes, and **12/12** eligible public-API cold+warm checks. Completeness does **not** meet the pre-registered ≥95% target: **66/120 (55.0%)** Variant E kernels proved end-to-end (**66/105 = 62.9%** post-extraction). All 54 failures are fail-closed. **35/39 (89.7%)** of post-extraction Variant E theorem failures prove cleanly under scalar Variant A. The shortfall is 8 distinct extractor/generator failure codes (54 total failures) plus confirmed `F-088`/`F-089`, not an AnTT scalability wall.

**Fused pipeline vs SOTA (Phase 2, [`columnar/rattle_fused_sota/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_fused_sota)).** The outer streaming zlib decompress + filter + projection pipeline is Level-5 verified (scalar + AVX-512): **7/7** mutation kills plus **6** independent AVX-512 mutant kills, **46/46** differential tests, quiet-box **261/261** row-count + SHA-256 parity PASS. Against fused `zlib-ng 2.2.4` + C AVX-512, Rattle AVX-512 wins **25/25** cells (**1.26×–1.98×** committed JSON; **1.29×–2.14×** quiet-box rerun). Against fused `libdeflate 1.23` + C AVX-512 the split is **10/25 wins / 15/25 losses** committed (**8/25** wins on quiet-box rerun). L2-streaming fusion cuts peak RSS **2.80×** (`600.9 → 214.9 MB`, reproduced identically). The residual loss vs fused `libdeflate` is per-tile `asm fn` call-marshaling (5 ABI calls + `vzeroupper` + stack `[i64; 8]`), not the verified inflate engine.

**Verified-executable projections (Phase 3, [`spark/docs/phase3_bottleneck_analysis.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/docs/phase3_bottleneck_analysis.md)).** `F-090` is closed. Full-toolchain **368/368** pytest (0 skipped), **18/18** `execute_sql` differential, **20/20** `test_phase3_bench.py`. FIFO `--worker` vs C file-I/O is **descriptive only** (different process and I/O boundary; not an apples-to-apples speed comparison against C). The recorded 1M `int32_ansi_add` table row (Variant E **11.311 ms**, C **15.260 ms**) is one noisy sample: a symmetric rerun of the same code gave C 15.275 ms, scalar A 11.000 ms, SIMD E 12.121 ms, and an earlier run of the same code gave C 13.776 ms and E 15.260 ms. Variant E `g1_case_gt100` was 13.540 ms vs C 13.800 ms on the recorded table. In-process unproved C kernels remain ~10× faster (1.086–5.762 ms); Variant E trails Variant A on FIFO `--worker` in **8/8** query/size cells because Rattle `3237c1496` does not inline `asm fn`.

**Real-world (Phase 4, `benchmarks/phase4_databricks/`).** Databricks Free Edition run `<REDACTED>` (ARM Neoverse-V1, Photon locked ON, 0 correctness failures) cannot execute x86-64 verified Rattle. No Rattle-vs-Photon number exists. No cross-hardware claims are made.

The strong form of the hypothesis — *consistently matches or outperforms expert native code* — is **not supported**. The correctness half holds for kernels that pass verification and differential checks, with fail-closed incompleteness. The performance half is mixed: verified fused Rattle vs `zlib-ng` and stock `zlib` is a consistent win, loses most cells to fused `libdeflate` + inline C AVX-512, and Phase 3 FIFO-vs-C-file-I/O timings are **descriptive only**, not a kernel win over in-process C.

## 1. Introduction

Query engines compile or vectorize SQL into native code (HyPer, Umbra, Velox, Photon, DuckDB), but none of them offers a machine-checked guarantee that the emitted code implements the query. Verified compilers (CompCert, CakeML, CertiCoq) and verified cryptographic code generators (Fiat-Crypto, Jasmin, Vale, HACL\*, EverCrypt) show that high-performance code can carry proofs down to assembly or machine code. Verified SQL compilation exists at the level of imperative code (DBCert, Q\*cert). Rattle adds end-to-end verification to x86-64 executable bytes with a verified optimizing backend.

**Research question.** Can we automatically generate formally verified, hardware-optimized machine code from high-level data transformations that consistently matches or outperforms expert-written native implementations?

**Contributions.**
1. A per-query, proof-producing translation from Spark-dialect SQL projections (ANSI and LEGACY overflow, Kleene 3VL, left-first NULL gating) to Rattle kernels whose contracts are checked to x86-64 machine code. Public API `execute_sql(..., proved=True, variant="E")` runs the proved static-PIE (`F-081` closed, an earlier revision).
2. Proof-generation techniques for scalability: pre-optimization root specs, opaque helper boundaries, origin-based helper binding, and compositional per-node SIMD tile proofs.
3. An adversarial evaluation methodology with adversarial testing, fair native baselines, and a public record of silent divergences found in our own stack.
4. A Level-5 fused decompression + filter + projection pipeline with SOTA C baselines (`libdeflate`, `zlib-ng`, stock `zlib`, GCC and Clang AVX-512) and a verified-executable projection harness that refuses unproved `.so` artifacts.
5. An honest negative result on generalization completeness (55% vs 95%) and on beating fused `libdeflate` + inline C AVX-512.

## 2. Threat Model and Proof Boundaries

See `PROOF_BOUNDARIES.md`. Summary:
- A proved artifact is a static-PIE accepted by `rattle verdict -O3`. Its kernel contracts state agreement with the generated **pre-optimization IR specification**.
- The Spark extractor, spec generator, host marshaling, IPC, fallback path and parity comparators are trusted.
- Agreement with Spark SQL is established by differential testing against live PySpark 4.0.1, not by proof.
- In-process `.so` libraries are linked with `--unproved` because `rattle verdict --image` refuses exported `extern "C"` functions. Timings of `.so` kernels are **not** verified-executable timings.
- Rattle's own TCB includes AnTT, the Rattle front end, the x86/Linux models, and the compiler binary.

## 3. System Architecture

See `ARCHITECTURE_DIAGRAMS.md`.

### 3.1 rattle-spark
1. Live Spark analyzes and optimizes the SQL; the driver snapshots `optimizedPlan()`.
2. `extract_sql` produces `rattle-spark-ir/1` or falls back to Spark. Non-leaf operators, views, CTEs and subqueries fail closed.
3. A bounded sampled-row checker compares the frozen Catalyst snapshot with the IR (a regression check, not a proof).
4. The optimizer rewrites IR; the root spec stays on the pre-optimization expression.
5. Code generation emits Variant A (scalar `eval_row` loop) or Variant E (8-row `eval_tile8` SIMD tiles using `rattle_simd_lib`), plus generated specs and proofs.
6. `rattle theorem` + `rattle verdict -O3` produce the proved static-PIE; `rattle link --unproved --image` produces the in-process `.so`.
7. Phase 3 persistent FIFO `--worker` (`main --worker <req.fifo> <resp.fifo>`) keeps the same proved `run_batch` and is the verified execution boundary. Host encode/decode remains TCB.

### 3.2 rattle-columnar
Verified primitives, fused decode on encoded data (3A), fused streaming zlib decompression + filter + project (3B, linking upstream verified `zip::decompress`), G1 SIMD library, G2-A/G2-B compression/filter workers, the an earlier revision AVX-512 gap study, and Phase 2 `rattle_fused_sota/` (Level-5 outer pipeline, scalar + AVX-512, additive tree with 0 diff on existing crates).

## 4. Compositional Proof Scaling

- F-038: leaking callee helper specs into callers made a 50-op add chain unfold 304 names and fail; stopping at helper boundaries dropped it to 25 names and it proved in 12.39 s.
- F-064: monolithic tile proofs hit AnTT's 12.8M-step `grind` limit and 50M-step elaboration limit. Compositional per-node proofs fixed it; profiling measured all 9 G1-B targets at 4.90–9.57 s ().
- A spot check found column count, not IR depth, is the dominant proof-time factor: 2-col add 6.70 s, 3-col 8.20 s, 5-col 12.09 s.

**Phase 1 latency (66 passing Variant E cases on the frozen 120-query suite):**

| Stage | p50 | p90 | p99 | Max |
|---|---:|---:|---:|---:|
| Catalyst extraction (105 extracted) | 0.077 s | 2.000 s | 6.290 s | 8.391 s |
| Lowering + codegen | 0.007 s | 0.013 s | 0.035 s | 0.041 s |
| `rattle contracts` | 0.999 s | 1.262 s | 1.694 s | 1.816 s |
| `rattle theorem` | 10.000 s | 15.111 s | 25.164 s | 25.802 s |
| `rattle verdict -O3` | 4.196 s | 4.815 s | 6.032 s | 6.174 s |
| **Total cold compile** | **15.000 s** | **22.162 s** | **33.851 s** | **36.211 s** |

Scaling by arity (same report §3.2): 1-col 2/2 (100%); 4-col 23/27 (85.2%); 5-col 12/36 (33.3%); 8–10 col **0/10**, all `F-091` extraction OOM/timeout — the driver Cartesian product in `check.py:_domain`, not AnTT. By op-count (§3.3): 02–12 ops 54/64 (84.4%); 13–20 ops 12/26 (46.2%); **21–50 ops 0/15**. Identifier-collision stratum F passed **15/15 (100%)**, so `F-070` is solved on unseen names.

## 5. Evaluation

### 5.1 Setup
Evaluation host: Intel Xeon with AVX-512 (VBMI2/VNNI), 4–8 CPUs, ~15 GiB RAM; PySpark 4.0.1; DuckDB 2.0.1; PyArrow 26.0.1; clang 18.1.3 / 19.1.7; GCC 14.2.0. Rattle pin `3237c1496`. Databricks Free Edition (Phase 4) is a **different** host (ARM Neoverse-V1, Spark 4.2.0, PyArrow 19.0.1, gcc 13.3.0, no clang) and is never mixed into x86-64 ratios.

### 5.2 Generalization (Phase 1)

**Freeze:** frozen 120-query unseen Spark SQL projection suite with zero query-specific fixes during evaluation.

Round-1 historical baseline: 87/87 live PySpark parity on compiled Variant E binaries; 3/20 (15%) of blind unseen queries passed `rattle theorem` + `verdict -O3`. Round-2 on an earlier revision `a21cc840` (research repo `faceb69`): **16/20 (80%)** proved, 231/231 parity. Phase 1 is a **fresh** 120-case suite, not a reuse of those 20.

| Metric | Round 1 (historical) | Phase 1 (frozen 120-query) |
|---|---|---|
| Extraction success | — | **105/120 (87.5%)**; 15 `F-091` OOM/timeout |
| Variant E SIMD lowering | — | **105/105 (100%)**, 0 silent E→A fallbacks |
| Theorem success | 3/20 | **66/105 (62.9%)**; 0 timeouts; 39 proof errors |
| Verdict success | 3/20 | **66/66 (100%)** of theorems; SIMD `objdump` on `kernel::run_batch` |
| End-to-end Variant E proved | 3/20 (15%) | **66/120 (55.0%)** — **fails** ≥95% (114/120) target |
| Proof latency (passing E) | — | theorem p50 **10.000 s** / p90 **15.111 s** / p99 **25.164 s**; total cold p50 **15.000 s** |
| Wrong answers vs live Spark | 0 | **0** (1,026/1,026 batches; 142 ANSI overflow matches) |
| Public API `F-081` cold+warm | — | **12/12** eligible (8/20 never reached Stage 6b) |
| Boundary probes B01–B20 | — | **20/20** PASS (fail-closed; explicit `variant="E"` refuses silent fallback) |

**Root-cause buckets (all 54 failures accounted for):**

| Finding | Severity | Count | Variant A proved? | Cause |
|---|---|---:|---|---|
| `F-091` | P1 | 15 | N/A (extract OOM) | `check.py:_domain` ignores `DOMAIN_CAP=4096` |
| `F-089` | P1/P2 | 11 | 11/11 | Nested CASE `inl hl` / `Prim.⊥` |
| `F-092` | P1 | 6 | 6/6 | Variant E emits `negsuc` without import |
| `F-093` | P1 | 5 | 5/5 | Multi-WHEN `taken` bit-or proof |
| `F-094` | P1 | 5 | 5/5 | BOOL nested CASE `rw` leading comma |
| `F-095` | P2 | 6 | 6/6 | CASE/predicate edge-case proof bugs |
| `F-096` | P2 | 4 | 0/4 | LEGACY 22–40 op split-helper `returns-in-Err` |
| `F-088` | P2 | 2 | 2/2 | `rw (sym rv_hit)` literal mismatch |

**35/39 (89.7%)** of post-extraction Variant E theorem failures prove under scalar Variant A. Only `F-096` (4 cases) fails both. This is a proof-generator / driver bug list, not an AnTT step-limit wall.

Separate regression on the same tree: pytest **348/348** (0 skips); U01–U20 **16/20** Variant E proved with **231/231** parity; standing `execute_sql` E01–E08 **14/14**.

### 5.3 Spark projection performance

#### 5.3.1 Historical G1-B `unproved-so` (fair C) — not a Phase 3 number
Cached kernel times on pre-loaded NumPy buffers; **these are `unproved-so` timings**, not proved static-PIE timings. E/C % = Variant E time as percent of `clang -O3 -march=native` time.

| Query | Rows | E ms | A ms | fair C ms | E/C | DuckDB ms | PyArrow ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| `a + b` (int32) | 1M | 2.236 | 1.390 | 1.113 | 200.8% | 2.207 | 1.076 |
| `row_id - (growth + 1)` | 1M | 2.746 | 1.539 | 1.225 | 224.3% | 2.643 | 1.486 |
| `CASE WHEN a > 100 THEN a + b ELSE a - b END` | 1M | 4.056 | 1.875 | 2.007 | 202.0% | 3.775 | 4.129 |
| 5-col compound CASE | 1M | 6.175 | 5.616 | 3.864 | 159.8% | 4.288 | 4.843 |
| int64 CASE OR/NOT | 1M | 5.488 | 5.992 | 4.514 | 121.6% | 4.711 | 9.685 |
| int64 CASE OR/NOT | 10M | 70.004 | 75.210 | 60.199 | 116.3% | 36.915 | 163.437 |

Fair C beats Variant E on 5/5 queries (E/C 116.3%–224.3%) **in-process**. Compile of the E `.so` took ~330–370 ms; verification took ~7.8–11.9 s where it succeeded.

#### 5.3.2 Phase 3 verified static-PIE ([`spark/docs/phase3_bottleneck_analysis.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/docs/phase3_bottleneck_analysis.md))
`F-090` closed: every timed C / one-shot / worker output is decoded outside the timed region and compared to live PySpark 4.0.1 ANSI (status, shape, type, validity, non-null values, 7/8/9-row tails). Header-only/stale/truncated/flipped-validity/exit-10 probes reject. Harness **refuses** `.so` artifacts. Independent verification: `rattle_spark.check`/`gate` exit 0, **368/368** pytest 0-skip, **20/20** `test_phase3_bench.py`, **18/18** `execute_sql` differential, probes on all 8 proved PIEs.

Live box (pinned Rattle `3237c1496`, medians of 5 after 1 warmup). Source: [`spark/docs/phase3_bottleneck_analysis.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/docs/phase3_bottleneck_analysis.md).

| rows | query | var | cold theorem (s) | verdict (s) | one-shot PIE | FIFO `--worker` PIE | C `-O3` file-I/O | C kernel-only `.so` (unproved, **not** a verified timing) |
|---|---|---|---:|---:|---:|---:|---:|---:|
| 100k | `a + b` | A | 3.491 | 3.115 | 1.715 | 0.982 | 1.888 | 0.1381 |
| 100k | `a + b` | E | 5.229 | 3.635 | 1.873 | 1.220 | 1.888 | 0.1381 |
| 100k | `a * b + c` | A | 3.013 | 2.892 | 2.101 | 1.732 | 2.359 | 0.1962 |
| 100k | `a * b + c` | E | 6.661 | 3.418 | 2.793 | 2.083 | 2.359 | 0.1962 |
| 100k | CASE `a>100` | A | 3.560 | 3.457 | 1.850 | 1.118 | 2.001 | 0.2092 |
| 100k | CASE `a>100` | E | 5.078 | 3.362 | 1.942 | 1.450 | 2.001 | 0.2092 |
| 100k | five-col CASE | A | 3.260 | 2.955 | 2.159 | 2.109 | 3.225 | 0.3811 |
| 100k | five-col CASE | E | 10.006 | 3.478 | 2.482 | 2.911 | 3.225 | 0.3811 |
| 1M | `a + b` (`int32_ansi_add`) | A | 3.090 | 3.877 | 12.740 | 9.323 | 15.260 | 1.0857 |
| 1M | `a + b` (`int32_ansi_add`) | E | 5.705 | 3.183 | 12.977 | 11.311 | 15.260 | 1.0857 |
| 1M | `a * b + c` | A | 3.372 | 4.947 | 18.937 | 17.516 | 13.714 | 2.0204 |
| 1M | `a * b + c` | E | 6.543 | 3.490 | 24.290 | 19.961 | 13.714 | 2.0204 |
| 1M | CASE `a>100` (`g1_case_gt100`) | A | 4.139 | 4.773 | 19.363 | 11.037 | 13.800 | 2.1754 |
| 1M | CASE `a>100` (`g1_case_gt100`) | E | 6.199 | 4.606 | 17.067 | 13.540 | 13.800 | 2.1754 |
| 1M | five-col CASE | A | 3.844 | 3.845 | 26.513 | 29.173 | 28.143 | 5.7618 |
| 1M | five-col CASE | E | 11.222 | 4.294 | 29.982 | 34.440 | 28.143 | 5.7618 |

**Honest reading.**
- FIFO `--worker` vs C **file-I/O** is **descriptive only**, not an apples-to-apples speed comparison against C. The recorded 1M `int32_ansi_add` row (E 11.311 vs C 15.260 ms) is one noisy sample; a symmetric rerun of the same code gave C 15.275 ms, scalar A 11.000 ms, SIMD E 12.121 ms, and an earlier run of the same code gave C 13.776 ms and E 15.260 ms. On the recorded table, 1M CASE is within noise (13.540 vs 13.800 ms); C is faster on 1M `a * b + c` (13.714 vs 19.961) and five-col CASE (28.143 vs 34.440).
- Variant E **trails Variant A** on FIFO `--worker` in 8/8 cells. Real verdict `objdump` shows `call rattle_simd_lib::v_*` + `vzeroupper` + stack-tile gather/scatter; Rattle `3237c1496` puts a stub on every `asm fn` and does not inline it (`compiler/proving/prover/src/link/stubs.rt`).
- C kernel-only (unproved `.so`, decoded buffers) is 1.086–5.762 ms at 1M — most of the file-I/O time is process and I/O, not `vpaddd`. Charter forbids substituting those `.so` times as verified-executable performance.
- Box load average was 6–7; small differences are noise. Non-blocking `F-098` P2: worker overflow replies currently fail closed (exit 0 vs required 10).
- Zero-copy `mmap` is rejected by the theorem prover. A length-prefixed `--stream` worker proved and was **slower** than FIFO on every cell; it was removed (documented negative result).

### 5.4 Columnar AVX-512 filter ([`columnar/rattle_simd_perf/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_simd_perf)) — historical, not Phase 2 SOTA
N = 1,000,000, 15 rotated samples. Retrospective per-selectivity best L0–L4 vs fastest branchless C AVX-512: i64 1.0485×–1.1620×, i32 1.0419×–1.1638×. Best single fixed kernels by worst case: i64 `rattle_b256` 1.1302×, i32 `rattle_b64` 1.1917×. All 14 filter variants Level-5 verified; 5/5 mutations rejected. Residual causes: store-forwarding from register-to-register `vpcompress` + unmasked store (reproduced in C: +14% i64, +24% i32 at 50%), and unisolated pipe-RPC overhead (hypothesis).

Earlier G2-B: verified Rattle 1.54×–1.91× slower than strongest C AVX-512 on i64 and 1.92×–3.24× on i32 (same width), while faster than PyArrow and single-thread DuckDB.

### 5.5 Fused pipelines (Phase 2 — [`columnar/rattle_fused_sota/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_fused_sota))

**Validation.** Level-5 proof and SOTA benchmark suite verified with zero `--unproved` or `unsafe` escapes.

**Level-5 guarantee.** Outer streaming RFC 1950 zlib decompress + signed `i64` filter + wrapping `3*a+b` projection: `result ≡ length (stream_expected …)` and `take result out.new ≡ stream_expected …`, tied to `Rattle.format.specs.Zlib.decode`. Scalar theorem+verdict **7.18 s**; AVX-512 **6.90 s**. `objdump -d` shows `vpcmpltq` / `vpmullq` / `vpaddq` / `vpcompressq` / `kmovq`. **7/7** mutation kills + **6** independent AVX-512 mutant kills; **46/46** bit-for-bit diffs. Zero `axiom`/`admit`/`sorry`/`unsafe`/`--unproved`.

**SOTA (in-memory compute p50; 16M rows = 404.8 MB raw > L3, Zipfian L6 unless noted).** Both committed JSON **and** quiet-box rerun ranges are reported. Near-ties that flip across runs are **not** treated as robust wins.

| Baseline | Result | Citation |
|---|---|---|
| `zlib-ng 2.2.4` + Clang/GCC AVX-512 | Rattle AVX-512 wins **25/25** cells, **1.26×–1.98×** committed (`1.29×–2.14×` quiet-box); 16M **286.6 ms vs 427.0 ms (1.49×)** | F-099-corrected report; research repo / |
| stock `zlib 1.3.1` + AVX-512 C | Wins **13/13** tested cells, **2.73×–3.19×** committed (`2.52×–3.26×` quiet-box); 16M **286.6 vs 886.5 ms (3.09×)** | same |
| fused `libdeflate 1.23` + AVX-512 C | **10/25** Rattle wins / **15/25** losses committed; **8/25** wins on quiet-box. Axis 1 all sizes: `libdeflate` **1.10×–1.12×** (16M **255.3 ms GCC / 257.4 ms Clang vs 286.6 ms Rattle**). Robust Rattle wins: high-entropy SplitMix64 **1.15×–1.25×**. Zipf L1 is **not** a Rattle win (quiet-box **1.219×** C) | F-099 items 1–4 |
| unfused `libdeflate` + AVX-512 at 16M | Rattle **286.6 ms / 214.9 MB** vs unfused C **295.4 ms / 474.3 MB** | ablation §4 |
| Peak RSS fusion | Rattle unfused **600.9 MB** → fused **214.9 MB** = **2.80×** reduction, reproduced identically on quiet-box | F-099 item 3 |
| Run-to-run variance | 3–9 iterations on a shared VM; **37/261** cells moved >10% between committed and quiet-box | F-099 item 4 |

**Controlled ablation (16M, Report §4).**
- **(a) Upstream** `zip::decompress` vs `libdeflate`: **1.21×** committed (`204.0 vs 247.8 ms`); **1.10×** quiet-box (`228.0 vs 250.2 ms`).
- **(b) Our L2-streaming fusion:** 1.11× compute and **2.80× RSS** on Rattle; avoids 809.5 MB DRAM write+read.
- **(c) Our AVX-512 filter+project:** 1.38× vs scalar Rattle (`113.8 → 82.5 ms`) but **8.6× slower** than inline C AVX-512 (`9.6 ms`) because of 5 separate `asm fn` calls + `vzeroupper` + stack `[i64; 8]` marshaling per 8-row tile.
- **(d) Level-5 proof overhead at runtime:** 0 extra instructions vs Level 3 (ghost specs erased).

Historical 3A encoded fusion (`.so` 4.21 ms vs fused C 4.39 ms at 8M) remains an **`unproved-so`**, Level-3-for-most-functions measurement and is **not** this slot. Historical 3B vs Python zlib + PyArrow is a weak baseline (`F-012`) and is superseded.

### 5.6 Real-world validation (Phase 4 — `benchmarks/phase4_databricks/`)

Databricks Free Edition serverless live run **`<REDACTED>`** (job `<REDACTED>`, SUCCESS, 494 s). Host: ARM Neoverse-V1 aarch64, 4 cores, 15.28 GB; Spark 4.2.0 / client 4.10; Photon independently confirmed live (`PhotonScan`/`PhotonProject`, 110/110 plan checks) and **not disableable**; AVX-512 C and x86-64 verified Rattle **NOT RUN**; standard Spark (Photon off) unavailable; **0 correctness failures** (every engine matched on every workload: exact row counts, canonical SHA-256 of values+NULLs). Raw evidence: `benchmarks/phase4_databricks/`.

Consequence: no verified-Rattle-vs-Photon comparison exists on that platform. Native C is the fastest **compute** baseline on that ARM host (0.63–3.36 ms cached kernels) but `objdump` shows **0 NEON/SVE** — scalar C, not SIMD C. Photon warm exec is ~344–401 ms for 1M rows regardless of workload (Spark Connect overhead). **No cross-hardware claims.**

Representative medians (ms, N=1,000,000, 5 samples after 1 warmup). Scopes are **not** identical: Photon includes Spark Connect; DuckDB/PyArrow in-memory and C cached kernels are compute-only.

| Workload | Photon warm exec | Photon e2e `.toArrow()` | DuckDB 2-thr table→Arrow | DuckDB 2-thr in-mem | PyArrow parquet→Arrow | PyArrow in-mem | Best native C kernel (cached) |
|---|---:|---:|---:|---:|---:|---:|---:|
| P_ADD_i32 | 401.24 | 550.71 | 204.03 | 6.88 | 31.31 | 3.34 | 1.28 |
| P_CASE_i32 | 389.86 | 535.20 | 216.58 | 10.82 | 34.95 | 12.26 | 3.34 |
| F_nonnull_i32_50pct | 344.79 | 455.01 | 158.35 | 2.92 | 27.64 | 2.70 | 0.65 |

Full 22-row table: `benchmarks/phase4_databricks/README.md`.

## 6. Silent Divergences Found in Our Own Stack
See `SILENT_CORRUPTION_DEMOS.md`: F-046, F-054, F-058, F-067, F-036/F-086, F-083. Most were caught by differential testing and review, not by proofs, because they lived in the trusted front end or harness. `F-081`/`F-083`/`F-086` are **closed** on `rattle-spark` an earlier revision (). `F-090` is **closed** on an earlier revision. Open completeness findings that still fail closed: `F-088`–`F-096` (Phase 1), `F-097` (Track 2 draft, not merged), `F-098` .

## 7. Prior Art
See `PRIOR_ART_AND_NOVELTY.md`. Key overlaps: upstream Rattle (machine-code verification, verified SIMD zlib — Phase 2 ablation attributes the inflate win to **upstream** `zip::decompress`), DBCert and Q\*cert (verified SQL compilation to imperative code), GenDB-V (AI-synthesized verified SQL engines, source-level Verus proofs, reported speedups over DuckDB and Umbra). Our remaining distinction is per-query Spark-dialect projection → `rattle verdict -O3` SIMD machine code, with an adversarial evidence trail.

## 8. Limitations and Commercial Applicability
- Narrow SQL fragment: single-output projections over leaf relations; BOOL/INT32/INT64 only.
- Generalization completeness **55%**, not 95%. Nested CASE, multi-WHEN, negative literals, and 6–10 column extraction are open generator/driver bugs.
- Proof latency of seconds per query (p50 15 s cold), versus milliseconds of compilation in low-latency query compilers (Flounder/ReSQL).
- Verification is x86-64 Linux only; Databricks Free Edition serverless ran ARM.
- In-process execution is unproved; verified executables pay FIFO/file copy costs. `mmap` is rejected by the prover.
- Generated SIMD projections trail fair in-process C; Variant E trails Variant A on the verified FIFO worker because `asm fn` is not inlined.
- Fused pipeline trails fused `libdeflate` + inline C AVX-512 on most cells for the same marshaling reason.
- Upstream Rattle is a research preview, not security audited, with known holes.
- **Commercial applicability today:** a verification and audit technique for generated data kernels, plus a fused inflate pipeline that is faster than `zlib-ng`/`zlib` and more memory-efficient than unfused materialize. It is **not** a faster engine than expert fused `libdeflate` + C AVX-512, and **not** a drop-in Spark/Photon replacement.

Tier 2 expansion tracks (native-language baselines, multi-language core, hardware dispatch, verified search, independent audit, trillion-row challenge) are **experimental extensions**, not part of this paper's claims. See `DASHBOARD.md` and `FINAL_VERDICT.md`.

## 9. Final Verdict: Three Questions

**Q1. What have we demonstrated that existing systems have not already demonstrated?**
A per-query translation of Spark-dialect projection expressions into kernels that carry machine-checked proofs down to x86-64 SIMD machine code, with fail-closed behavior on unsupported SQL, 100% soundness on a frozen 120-query unseen suite (0 wrong answers in 1,026/1,026 live Spark batches), and a public-API path that actually executes the proved Variant E PIE (`F-081`). This is an integration and dialect-fidelity contribution, not a new proof engine. Completeness is 55%, not 95%: the gap is 8 distinct extractor/generator failure codes (54 total failures), not AnTT. DBCert already compiles SQL with proofs to imperative code; GenDB-V already synthesizes verified engines. Upstream Rattle already verifies SIMD zlib to machine code.

**Q2. Where, specifically, are we faster than the strongest competing implementations?**
- **Yes, vs `zlib-ng 2.2.4` + C AVX-512:** 25/25 cells, 1.26×–1.98× (1.29×–2.14× quiet-box).
- **Yes, vs stock `zlib 1.3.1` + C AVX-512:** 13/13 cells, 2.73×–3.19× (2.52×–3.26× quiet-box).
- **Yes, memory:** 2.80× peak RSS reduction vs unfused Rattle materialize (600.9 → 214.9 MB), reproduced.
- **Mixed, vs fused `libdeflate 1.23` + inline C AVX-512:** 10/25 committed wins (8/25 quiet-box). Robust wins only on high-entropy SplitMix64 (1.15×–1.25×). Axis-1 sizes and Zipf L6/L9 are `libdeflate` wins. Root cause: our AVX-512 filter+project is 8.6× slower than inline C (`82.5 vs 9.6 ms`) due to per-tile `asm fn` marshaling, while upstream `zip::decompress` itself is **faster** than `libdeflate` (1.21× / 1.10×).
- **Descriptive only, vs C file-I/O on the verified PIE:** not apples-to-apples (high 1M `a + b` variance: recorded E 11.311 / C 15.260 ms; symmetric rerun C 15.275 / A 11.000 / E 12.121 ms; earlier run C 13.776 / E 15.260 ms). **No**, vs in-process fair C: G1-B unproved-so E/C 116.3%–224.3%; C kernel-only at 1M is 1.09–5.76 ms.
- **No** vs Photon: Phase 4 could not run verified Rattle.

**Q3. What mathematical guarantees do we provide that those implementations do not?**
For kernels that pass `rattle theorem` and `rattle verdict -O3`: memory safety and functional agreement of the kernel with its generated pre-optimization specification, checked down to x86-64 machine code under Rattle's TCB — including, for Phase 2, exact values, ordering and completeness of the fused stream against `Zlib.decode`. Expert C, DuckDB, Spark and Photon provide no such machine-checked guarantee. The guarantee does **not** cover the SQL-to-spec translation, which is tested, not proved. GenDB-V provides source-level verified SQL correctness; our distinction is reaching machine code. A failed proof emits no binary (fail-closed); it does not emit a slower-but-wrong kernel.

**If the hypothesis fails:** it fails on the **performance-consistency** half and on the **≥95% generalization** half. Soundness (zero wrong answers) holds. Completeness failed because of 8 distinct extractor/generator failure codes (54 total failures) (`F-091`–`F-096` + `F-088`/`F-089`), 89.7% of which prove under scalar Variant A — not because AnTT cannot scale. Performance vs the strongest competitor (fused `libdeflate` + inline C AVX-512, and in-process `clang -O3` projections) fails because Rattle `asm fn` call-marshaling is not fused into one inline kernel. Beating `zlib-ng`/`zlib` and cutting RSS 2.80× are real, attributed partly to upstream inflate. A rigorous mixed/negative result is the deliverable.

## References
See `PRIOR_ART_AND_NOVELTY.md` §7. adversarial evaluation reports: the recorded evaluation results, the recorded evaluation results (entries at research repo , , , ), the recorded evaluation results (`F-090`, `F-091`–`F-099`), `benchmarks/phase4_databricks/README.md` (research repo ).
