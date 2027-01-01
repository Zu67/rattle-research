# Proof-Producing Compilation of Spark SQL Projections to Verified SIMD Machine Code: An Adversarial Evaluation

**Draft — Phase 5B, updated with studies through January 1, 2027 (Sections 4.1 and 5.7).**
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

**Later studies (Sections 4.1 and 5.7).** Recursive hierarchical composition proved generated expressions of up to 50,166 nodes with released Rattle, including the 20,015-node expression on which flat composition reached the default elaboration limit; partitioning and the top-level proof now limit further scaling. The recorded primary family is a chain, whereas the frozen plan specified balanced trees, and it kept 85.8%–86.4% of its nodes after simplification against a planned 90%. On runtime, proved range-lookup code beat the best of eight C experts compiled from the original expression on two workloads at N=8192, both independently re-timed on core 4 (`unseen_rl_tax_brackets_10`: 0.95× recorded and 0.96× re-timed; `unseen_rle_nonzero_else_mixed_14`: 0.980× recorded and re-timed); it reached 1.10× on CMS-HCC (about 2.1× against experts compiled from the rewritten expression), and missed a preregistered ≤1.35× target on a gapped range case (1.494×). About 1.41×–1.59× remains against equally optimized C on the extension cases.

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

### 4.1 Hierarchical proof composition

The results in this subsection are public in [`experiments/proved_blocks/hier_scale/`](../experiments/proved_blocks/hier_scale/RESULTS.md) and [`experiments/proved_blocks/scalable_pipeline/`](../experiments/proved_blocks/scalable_pipeline/RESULTS.md). The earlier results in Section 4 are kept as historical measurements.

**From flat to hierarchical composition.** The staged pipeline splits a nullable CASE/arithmetic expression DAG into proved stages and composes the stage proofs into one kernel proof against the byte-identical, unmodified whole-expression specification (`specs.antt`). Under *flat* composition, that kernel proof elaborates every stage call in one proof term. Flat composition proved a 10,015-node shared expression (149 stages) in 85.2 s at 2.04 GB peak RSS, but the 20,015-node expression of the same family (274 stages) reached released Rattle's default 50-million-step elaboration limit inside `run_chunk-returns` (observed resource-limit failure of the flat path; recorded in `scalable_pipeline`). *Hierarchical* composition groups proved stages into proved sub-kernels and repeats the grouping until the top-level kernel has at most `fanout` calls (default 16). For sub-kernels larger than 150 nodes it emits one congruence lemma per node instead of one large lemma. Intermediate stage and sub-kernel proofs are stored in a content-addressed cache whose entries are checked against a manifest and SHA-256 hashes before reuse. This follows the established pattern of an untrusted generator checked by a verified tool (translation validation; Rideau and Leroy's validated register allocation in CompCert) and of modular, cached verification obligations (Leino and Wüstholz).

**Proof boundary.** All recorded proofs used released Rattle at `3237c1496` (binary SHA-256 `f33002fb…47e0`) with its default step limit and no added axioms, admitted statements or escapes. The partitioner, the hierarchy grouper, the stage emitters and the cache are untrusted: a wrong stage, a wrong wiring or a stale cache entry has to be rejected by `rattle theorem` or `rattle verdict`. The proof target is the specification emitted from the whole original expression; the driver checks that the kernel's `specs.antt` is byte-identical to it. The differential harness, the C reference evaluator and all timings are outside the proof. The generator that emits the specification from the original expression, and the host that calls the kernel, are trusted, as described in Section 2; agreement between that specification and Spark SQL is tested, not proved.

**Recorded results (proved).** Hierarchical composition proved the same 20,015-node expression that flat composition could not, in 185.2 s cold and 57.6 s warm, at 2.12 GB peak RSS. That expression is highly simplifiable: a separate simplification pass reduces it to 717 nodes (retention 0.036). The study therefore also ran generated expressions designed to keep most of their nodes. Each of the 12 resulting binaries was checked against the unchanged specification of its whole expression. **Tested:** differential testing compared each binary with an independent scalar C evaluator on 31,360 rows (376,320 rows in total) with no mismatches, and each triggered the `SIGTRAP` stack-guard check. Both negative controls, which introduced a mismatched specification at the first and at the second level of the hierarchy, were rejected by `rattle theorem`.

| Family | Case | Nodes | Distinct stages | Cold (s) | Warm (s) | Peak RSS (MB) |
|---|---|---:|---:|---:|---:|---:|
| Shared DAG (wall-breaker) | `scale_20k_wide_shared_dag` | 20,015 | 28 | 185.2 | 57.6 | 2,119.5 |
| High reuse | `irred_chain_2500` | 2,508 | 3 | 44.0 | 19.3 | 1,040.5 |
| High reuse | `irred_chain_5000` | 5,016 | 3 | 56.4 | 35.2 | 1,076.2 |
| High reuse | `irred_chain_10000` | 10,033 | 3 | 131.4 | 91.4 | 1,785.1 |
| High reuse | `irred_chain_20000` | 20,066 | 3 | 293.5 | 240.2 | 3,253.5 |
| High reuse | `irred_chain_50000` | 50,166 | 3 | 954.1 | 920.6 | 6,567.7 |
| Zero reuse (post-freeze) | `low_reuse_chain_2500` | 3,601 | 77 | 362.8 | 33.7 | 1,651.4 |
| Zero reuse (post-freeze) | `low_reuse_chain_5000` | 7,217 | 140 | 619.7 | 62.1 | 2,240.0 |
| Zero reuse (post-freeze) | `low_reuse_chain_10000` | 14,451 | 288 | 1,203.6 | 165.7 | 3,696.2 |
| Zero reuse (post-freeze) | `low_reuse_chain_20000` | 28,917 | 580 | 2,495.5 | 431.4 | 6,895.5 |
| Unseen sum | `unseen_irred_sum_15k` | 15,255 | 38 | 358.8 | 113.7 | 2,429.9 |
| Unseen tree | `unseen_irred_tree_25k` | 25,287 | 13 | 408.5 | 269.4 | 3,987.5 |

Source: `hier_scale/study2_results.json` and `hier_scale/RESULTS.md`. Cold means an empty stage and sub-kernel cache; warm reuses the cache.

The high-reuse family has three distinct stages per expression and was proved through 50,166 nodes. The zero-reuse family, in which every stage is distinct, was added after the plan was frozen; all four of its expressions were proved, up to 28,917 nodes. The two unseen expressions, generated after the plan was frozen (seed `2026123103`), were also proved and had no differential mismatches.

The bottleneck depends on stage reuse (**measured**). With no reuse, stage proving took 74.5%–83.6% of cold time, and a warm cache reduced total time by 5.8×–10.8×. At 50,166 nodes with high reuse, a warm cache reduced time only from 954.1 s to 920.6 s; in the cold run, partitioning took 404.2 s and the top-level kernel proof 394.9 s. The largest zero-reuse case used 6.90 GB, more than the 6.57 GB used by the largest high-reuse case.

**Scaling estimates (measured; small samples).** Fitting each measure to a power of the node count, cold time grew with exponent 1.064 on the high-reuse family (five points) and 0.929 on the zero-reuse family (four points); warm time grew with exponents 1.312 and 1.243. These fits describe the measured range only, and their 95% confidence intervals are wide (for example, high-reuse cold [0.75, 1.38]). Growth increased at the large end of the zero-reuse family: from 14,451 to 28,917 nodes, cold time rose 2.07× and top-level kernel time 2.73×.

**Plan versus recorded experiments.** The frozen plan (`hier_scale/PLAN.md`) and the recorded study differ in three ways, stated here rather than reconciled after the fact.
1. *Shape of the primary family.* The plan defines the primary scaling family (`irreducible_arith_case_tree`) as a "balanced binary tree whose leaves carry distinct constants … and whose internal nodes alternate arithmetic and CASE guards", and names its cases `irred_tree_20k`, `irred_tree_50k` and `irred_tree_100k` (predictions P1–P3). The recorded primary ladder is instead a chain: `irred_chain_2500` through `irred_chain_50000`. Its generator (`gen_irred_case_chain`) builds a single spine in which every step combines the running result with a leaf column, a constant or a small CASE, using four shared leaf columns and eight constants, which is why each expression has only three distinct stages. The chain generator is present from the earliest implementation commit after the freeze. Neither the plan, the results nor the commit messages record why the tree family was replaced, so we cannot give a reason; we report the recorded chain family as a deviation from the preregistered family. The only recorded tree-shaped case is the post-freeze unseen `unseen_irred_tree_25k`, a 4-way tree of chains.
2. *Retention.* The plan required expressions meant to be irreducible to keep at least 90% of their nodes after simplification, including both unseen expressions. The high-reuse chain family kept 85.8%–86.4%, and the unseen expressions kept 75.8% and 85.9%. Only the post-freeze zero-reuse family met the target, keeping 99.99%–100%. P1, P2 and P4 were met on proof success, memory and differential tests, but not on the retention condition.
3. *100k probe.* The plan's P3 included a probe at about 100,000 nodes. It was not run: extrapolating the 50,166-node measurements suggested that the top-level `theorem` step would approach the 16 GB memory of the host and exceed the plan's 15-minute limit for a single step. That boundary is an estimate, not an observed failure.

These experiments use generated expressions and measure proof construction. They do not establish the same scaling for real database queries, and they do not evaluate the runtime performance of the generated code.

**Independent reproduction.** An independent run from a fresh clone of this repository, following only the public instructions and using the released Rattle binary, proved `irred_chain_2500`, `wall20k` (20,015 nodes) and `irred_chain_50000` from a cold cache and rejected both negative controls. Peak RSS was within 0.7% of the recorded values. Wall times were slower: the run restricted the whole driver to one CPU while other jobs were running (for example, `wall20k` took 522.0 s cold against 185.2 s recorded). The 50,166-node warm run and its differential test were not completed in that run, and Rattle was not built from source. The other recorded cases were not re-run in that fresh-clone reproduction; an earlier independent audit re-proved five cases cold (`scale_20k`, `irred_chain_10000`, `unseen_irred_sum_15k`, `low_reuse_chain_2500`, `low_reuse_chain_5000`). Reproduction needs Linux on x86-64 with AVX-512 and at least 8 GB of RAM is recommended.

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
| `zlib-ng 2.2.4` + Clang/GCC AVX-512 | Rattle AVX-512 wins **25/25** cells, **1.26×–1.98×** committed (`1.29×–2.14×` quiet-box); 16M **286.6 ms vs 427.0 ms (1.49×)** | F-099-corrected report |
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

### 5.7 Later studies: proved blocks, staged composition and runtime

This subsection summarizes studies run after the December 23 draft. **Availability.** The grouped-stores study (§5.7.1), the flat staged pipeline (§5.7.2) and the hierarchical scaling study (§4.1) are published in this repository under [`experiments/proved_blocks/`](../experiments/proved_blocks/). The case-split, pre-stage simplification, joint partitioner, range-lookup and range-lookup extension studies (§5.7.3–§5.7.7) are described from their recorded results, but, apart from a few shared modules (`case_split/dag_split.py`, `case_split/diff_and_bench.py`, `case_split/harness_case_split.c` and `prestage_simplify/simplify_dag.py`), **their code, plans and result files are not yet in this public repository**, so a reader cannot yet reproduce them from a clean clone.

**Evidence labels.** *Proved* means accepted by released Rattle `3237c1496` (`rattle theorem` and `rattle verdict`) against the byte-identical specification emitted from the original whole expression, at the default step limit, with no axioms or admits. *Tested* means differential testing of the extracted executable against an independent C evaluator of the original expression, usually 31,360 rows per binary plus a `SIGTRAP` stack-guard check. *Measured* means a timing. Unless noted, timings are medians of 41 samples pinned to core 2 (the grouped-stores study in §5.7.1 uses the 10th percentile of 41 interleaved samples); some independent checks were re-timed on core 4, and core-2 and core-4 results differ in places, as noted below. "Not independently re-run" marks a result that no independent reviewer re-executed.

**Proof boundary for these studies.** The checker is released Rattle `3237c1496`, including its x86-64 model and its `contracts`/`theorem`/`bodies`/`verdict` pipeline. The expression generators, partitioners, simplifiers, rewriters, stage emitters and proof emitters are untrusted Python; their output is checked, not assumed. The specification emitted from the original expression is the proof target, so a rewrite is accepted only if the rewritten program is proved equivalent to the original specification. If a proof fails, the pipeline fails closed and produces no proved binary; a fallback, where one exists, is not verification. The C harness, the reference evaluator and all timing are outside the proof. The generator that emits the specification from the original expression, and the host that calls the kernel, are trusted, as described in Section 2; agreement between that specification and Spark SQL is tested, not proved.

#### 5.7.1 Grouped stores (public)

An earlier change replaced four interleaved 16-bit validity-bitmap stores with one grouped 64-bit store. This study separates the two effects on 50 new nullable integer expressions with four proved arms: the existing compiler (`current`), four interleaved 16-bit stores (`unroll4`), four adjacent 16-bit stores from one address (`grouped16`), and one 64-bit store (`wide`). **Proved:** all 200 kernels. **Measured** (geometric-mean speedups; primary comparisons use Bonferroni-adjusted 98.75% intervals):

| Comparison | 2048 rows | 8192 rows |
|---|---|---|
| Grouping: `grouped16` over `unroll4` | 1.018 (1.012–1.026) | 1.143 (1.079–1.217) |
| Width: `wide` over `grouped16` | 1.012 (1.006–1.018) | 1.012 (1.007–1.018) |
| `wide` over `unroll4` | 1.030 (1.022–1.039) | 1.157 (1.103–1.217) |

The 8192-row gain comes mainly from grouping the bitmap writes; store width adds about 1%, inside the preset ±3% equivalence margin. At 2048 rows the grouping gain is below the 3% bar, so grouping is mixed overall. At 8192 the median grouping gain is only 2.2%, and the gain is almost entirely in the cheaper half of the kernels (1.295 vs 1.009). The grouping effect includes computing the bitmap address once instead of four times, and the width effect includes three shifts that unpack the masks. Source: [`grouped_stores/RESULTS.md`](../experiments/proved_blocks/grouped_stores/RESULTS.md). These timings are a single recorded measurement and were **not independently re-run**.

#### 5.7.2 Flat staged pipeline (public write-up)

**Proved:** 39/39 CASE-heavy expressions that had exhausted registers under monolithic compilation proved end-to-end with wide (up to 8-input) stages; a 10,015-node expression proved in 85.2 s at 2.04 GB; the 20,015-node case hit the 50-million-step limit (§4.1). The 39 previously passing cases were checked only for routing to the monolithic path, not re-proved. Six of six negative controls were rejected. **Tested:** 39/39 composed executables passed 1,223,040 differential rows in total with no mismatches (an earlier run, not repeated at the review-fix head). **Measured (core 2):** wide stages sped up the five deep chains by 1.82×–2.78× over 4-input stages, but those chains remained 2.16×–12.43× slower than the best of eight monolithic C experts compiled from the original expression. An independent review re-proved the 10,015-node case and, after a truncated hierarchical composer was restored, the three hierarchical cases and the controls. An independent core-4 re-timing of one deep chain, `t100x_chain_04`, measured 1.85× over 4-input stages at N=2048 and gaps of 11.50× (N=2048) and 11.55× (N=8192) to the best of eight monolithic C experts; the other four deep chains were **not independently re-run**. Source: [`scalable_pipeline/RESULTS.md`](../experiments/proved_blocks/scalable_pipeline/RESULTS.md).

#### 5.7.3 Case splitting (not yet public)

Splitting CASE-heavy DAGs into proved 4-input stages let 39/39 previously failing expressions prove end-to-end against their unmodified specifications, with 5/5 negative controls rejected (**proved**) and 1,223,040 differential rows with no mismatches (**tested**). **Measured (core 2, N=8192):** on deep chains and ladders the composed code ran at 5.53×–22.98× the best of eight monolithic C experts, and staged Clang on the same stage DAG showed the same 5.89×–23.24× gap, which attributes the overhead to the number of stage boundaries rather than to per-stage code quality. On `tier_10x` and balanced trees the ratio was 1.29×–4.40×. An independent review re-proved 4 of the 39 cases, including the largest 129-stage case, plus 3 reviewer-generated expressions; the other 35 proofs were **not independently re-run**. On core 4, that review re-timed four cases; for the largest, `t100x_chain_04`, it measured 22.82×–22.93× the time of monolithic Clang. Timings for the other 17 of 21 benchmark cases were **not independently re-run**.

#### 5.7.4 Pre-stage simplification (not yet public)

A simplification pass before staging applies path-sensitive range and validity propagation, dead-arm elimination, identical-arm merging, constant folding and CSE. The simplified program is proved equivalent to the original specification (**proved**: 6/6 target and 6/6 post-freeze synthetic cases; 4/4 unsound-rewrite controls rejected, plus 5 more in review). **Tested:** 12/12 binaries, 376,320 rows, no mismatches. An independent review cold-proved all 12.

**Measured (core 2, N=8192):** on five synthetic deep chains and ladders, simplified proved code ran at 1.06×–1.35× the best of eight monolithic C experts compiled from the *original* expression, down from 2.16×–12.43× for unsimplified wide stages.

**Measured (independent core-4 timing, N=8192):** against experts compiled from the *same simplified* expression, the like-for-like ratio is 1.44×–1.60×, because simplification also speeds up Clang and GCC (by 1.19×–1.46×).

**Measured (core 2, N=8192):** the large shrinks on the synthetic chains (10.1×–12.4× on `t100x_chain_03/04/05`) come mostly from dead arms: 81–84 of about 100 branches were shadowed. On non-redundant SQL CASE ladders, dead-arm elimination fires 0 times and the shrink is only 1.00×–1.64× (via CSE), with flat runtime; for example, CMS-HCC 30-WHEN shrank 1.64× (347 → 212 nodes) and stayed at 4.83 ns/row, 3.18× the best original-expression expert. The speedups therefore measure removal of redundancy in over-specified generated expressions, not a general gain on already-minimal SQL CASE trees.

#### 5.7.5 Joint proof-cost and runtime partitioner: a negative result (not yet public)

A partitioner that models both proof cost and runtime was calibrated on training stages. **Proved:** 12/12 held-out partitions proved; 6/6 negative controls rejected. **Tested:** 376,320 differential rows, no mismatches. **Measured:** row-level leave-one-out cross-validation looked accurate (expression cold proof wall R² = 0.7666), but it is optimistic because of duplicated rows, and three of the four held-out shapes come from the training generators. On the 12 held-out points, expression cold-wall prediction reached **R² = 0.5941**, below the preregistered 0.60 kill floor, so that criterion fires; held-out peak-RSS prediction was worse than predicting the mean (R² = −0.3023). Splitting reduced cold proof wall time by 16.6%–21.4% on two shapes only with at least three workers, while increasing total proof work. The nominal runtime/proof-cost trade-offs are not robust: runtime differences are within noise or change sign with input size, and one changed sign on a core-4 re-timing. Re-partitioning did not close the CMS-HCC gap (3.09×–3.16×). An independent review re-proved 7 of the 12 partitions; the held-out statistics were recomputed from recorded data.

#### 5.7.6 Range lookup (not yet public)

A range-lookup pass rewrites sums of mutually exclusive range-guarded terms into a branchless compare-and-blend dispatch. Because released Rattle's assembly model has no `vpermd`/`vpgatherdd`, dispatch lowers to balanced compare-and-blend trees. **Proved:** 8/8 cases cold against the original specifications; 5/5 soundness controls rejected. **Tested:** 250,880 differential rows, no mismatches. An independent review cold-proved all 8 and re-timed 3 cases on core 4.

**Measured (core 2, N=8192):** on CMS-HCC 30-WHEN, the pass cut the runtime from 4.946 to 1.667 ns/row, **1.10×** the best of eight original-expression C experts (down from 3.18×), and 1.19× faster than staged Clang. Against experts compiled from the *rewritten* expression, the like-for-like ratio is **2.09×** (core 4: 1.10× and 2.10×). `unseen_ps_buckets_16` went from 3.62× to 1.22× against original-expression experts, and 2.10× like-for-like. On contiguous disjoint range sums, the pass removes the multi-stage penalty and leaves the baseline single-stage code-generation gap.

**Meeting the original-expression C baseline.** One workload ran faster than the best of eight monolithic C experts compiled from the original expression: the held-out `unseen_rl_tax_brackets_10`, at **0.95×** at N=8192 (0.445 vs 0.466 ns/row) and 0.98× at N=2048 (core 2, recorded). An independent core-4 re-timing measured **0.96×** (0.445 vs 0.464 ns/row). Like-for-like against rewritten-expression experts it is 1.50×. This is one held-out case, and the margin is small.

#### 5.7.7 Range-lookup extension: gapped ranges and non-zero ELSE (not yet public)

The extension handles gapped ranges and non-zero constant `ELSE` values. **Proved:** 5/5 firing targets against the original specifications, 13.0–18.4 s cold, 928–1,022 MB; 5/5 soundness controls rejected. **Tested:** 188,160 differential rows with no mismatches, plus 7,362 exhaustive boundary checks.

**Measured (core 2, N=8192):**
- The gapped `unseen_rl_tiered_pricing_14` reached **1.494×** the best original-expression C experts, which **misses** the preregistered target of ≤1.35× (it clears the 1.65× kill criterion).
- The two non-gapped non-zero-`ELSE` cases reached **0.980×** (`unseen_rle_nonzero_else_mixed_14`) and **1.037×** (`unseen_rle_nonzero_else_2col_16`) of original-expression C, and beat staged Clang (0.747× and 0.849×). An independent core-4 re-timing of `unseen_rle_nonzero_else_mixed_14` at N=8192 also measured **0.980×** of original-expression C (0.6038 vs 0.6163 ns/row). The timing of `unseen_rle_nonzero_else_2col_16` and both comparisons with staged Clang were **not independently re-run**.
- The combined gapped and non-zero-`ELSE` case reached 1.342×.

**Attribution.** On gapped ranges, both the range-lookup pass and a later stage-level cleanup (`opt_c+opt_r`) contribute. On core 4 at N=8192, the cleanup alone speeds up the pre-stage baseline by **1.34×** (`tiered_pricing_14`) and **1.39×** (`gapped_shipping_16`). With the cleanup enabled on both sides, the pass alone is **1.52×** (`tiered_pricing_14`) and **1.56×** (`gapped_shipping_16`) faster than the cleanup-matched baseline at N=8192 on core 4. On core 2 the corresponding values are 1.52× and 1.72×; the core-2 shipping value is noisy (the baseline measured 2.1371 ns, 95% CI 1.9661–2.2003), and the same core-2 comparison at N=2048 gives 1.56×. On the non-gapped non-zero-`ELSE` cases the cleanup has no effect, so the speedup comes from the pass. An independent review re-proved 8 of 20 ablation variants (the `tiered_pricing_14` and `gapped_shipping_16` variants) and re-timed the core-4 comparisons; an earlier independent review also cold-proved the six initial extension targets, with 188,160 differential rows, and measured all four `unseen_rle_nonzero_else_mixed_14` variants on core 4. Core-2 timing was **not independently re-run**.

**Remaining gap.** Against the best of eight C experts compiled from the rewritten expression ("equally optimized" C), the extended pass leaves about **1.41×–1.59×** (paired ratios at N=8192 in the original extension study). Closing it would need instructions such as `vpermd`/`vpgatherdd` that released Rattle's assembly model does not provide.

#### 5.7.8 Summary of runtime against C

Across these studies, proved staged code moved from several times slower than monolithic C on deep CASE chains toward parity on specific range-sum workloads, but only two independently re-timed workloads beat the original-expression C baseline (`unseen_rl_tax_brackets_10` at 0.95× recorded and 0.96× re-timed, §5.7.6; `unseen_rle_nonzero_else_mixed_14` at 0.980× recorded and re-timed, §5.7.7), and the like-for-like gap to equally optimized C remains about 1.41×–1.59× on the range-lookup extension cases. The strong form of the hypothesis in the abstract is still not supported.

## 6. Silent Divergences Found in Our Own Stack
See `SILENT_CORRUPTION_DEMOS.md`: F-046, F-054, F-058, F-067, F-036/F-086, F-083. Most were caught by differential testing and review, not by proofs, because they lived in the trusted front end or harness. `F-081`/`F-083`/`F-086` are **closed** on an earlier revision of `rattle-spark`. `F-090` is **closed** on an earlier revision. Open completeness findings that still fail closed: `F-088`–`F-096` (Phase 1), `F-097` (Track 2 draft, not merged), `F-098`.

## 7. Prior Art
See `PRIOR_ART_AND_NOVELTY.md`. Key overlaps: upstream Rattle (machine-code verification, verified SIMD zlib — Phase 2 ablation attributes the inflate win to **upstream** `zip::decompress`), DBCert and Q\*cert (verified SQL compilation to imperative code), GenDB-V (AI-synthesized verified SQL engines, source-level Verus proofs, reported speedups over DuckDB and Umbra). Our remaining distinction is per-query Spark-dialect projection → `rattle verdict -O3` SIMD machine code, with an adversarial evidence trail.

**Prior work related to the later studies (Sections 4.1 and 5.7).** We make no novelty claim for these studies; each mechanism builds on established work.
- *Checking generated artifacts.* Translation validation (Pnueli, Siegel and Singerman, TACAS 1998; Necula, PLDI 2000) and Alive2 (Lopes et al., PLDI 2021) check compiler outputs after the fact. Our pipeline likewise treats its generators and rewriters as untrusted and relies on the checker. Rideau and Leroy (CC 2010) validate untrusted register allocation and spilling inside CompCert (Leroy, CACM 2009); our wide stages use the same untrusted-generator/verified-checker split for spilling and stack-passed inputs.
- *Per-program proofs and verified low-level code.* Rupicola (Pit-Claudel et al., PLDI 2022) produces a fresh proof for each compiled program. Fiat Cryptography (Erbsen et al., IEEE S&P 2019) and s2n-bignum generate or verify high-performance low-level code with machine-checked proofs. CryptoLine (Fu et al., ACM CCS 2019) verifies cryptographic assembly. These target chosen routines or algebraic programs rather than generated analytical expressions.
- *Verified SQL.* DBCert (Benzaken et al., OOPSLA 2022) compiles canonical SQL, including NULL semantics, to imperative code with proofs; it is the reference for the NULL semantics our specifications encode.
- *Optimization discovery and simplification.* LPO (Xu et al., ASPLOS 2026) and LPG (Liao et al., arXiv:2603.18477, 2026) use language models to discover or generalize LLVM peephole optimizations and check candidates with Alive2. They produce no proof terms for the compiled program. Our pre-stage simplification instead emits equivalence lemmas checked by Rattle against the original specification. Equality saturation (egg, Willsey et al., POPL 2021) and verified CSE in CompCert are established simplification techniques.
- *Partitioning and proof cost.* DAG partitioning and pebbling (Sethi and Ullman, JACM 1970; Hong and Kung, STOC 1981), calibrated fusion cost models (Menon et al., PVLDB 2017), and modular verification caching (Leino and Wüstholz, CAV 2015) underlie the staged pipeline and the joint partitioner.
- *Range dispatch.* Decision-tree and lookup-table lowering of switches (Bernstein, Software: Practice and Experience 1985; CompCert `Switch.v`) is established; the range-lookup pass applies a branchless compare-and-blend form and proves it against the original specification.

## 8. Limitations and Commercial Applicability
- Narrow SQL fragment: single-output projections over leaf relations; BOOL/INT32/INT64 only.
- Generalization completeness **55%**, not 95%. Nested CASE, multi-WHEN, negative literals, and 6–10 column extraction are open generator/driver bugs.
- Proof latency of seconds per query (p50 15 s cold), versus milliseconds of compilation in low-latency query compilers (Flounder/ReSQL).
- Verification is x86-64 Linux only; Databricks Free Edition serverless ran ARM.
- In-process execution is unproved; verified executables pay FIFO/file copy costs. `mmap` is rejected by the prover.
- Generated SIMD projections trail fair in-process C; Variant E trails Variant A on the verified FIFO worker because `asm fn` is not inlined.
- Fused pipeline trails fused `libdeflate` + inline C AVX-512 on most cells for the same marshaling reason.
- Upstream Rattle is a research preview, not security audited, with known holes.
- Later studies (§4.1, §5.7): hierarchical scaling was measured on generated expressions, the recorded primary family differs from the preregistered tree family, and the 100,000-node probe was not run. Pre-stage simplification helps mainly on redundant generated expressions (1.00×–1.64× shrink on non-redundant SQL ladders). The joint partitioner's held-out prediction missed its preregistered floor. Proved range-lookup code remains about 1.41×–1.59× slower than equally optimized C on the extension cases, and the gapped-range target was missed. The case-split, pre-stage, joint-partitioner and range-lookup studies are not yet reproducible from this public repository.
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
- **Later studies (§5.7):** on one held-out range-sum workload (`unseen_rl_tax_brackets_10`), proved range-lookup code ran at 0.95× the best of eight C experts compiled from the original expression (0.96× on an independent core-4 re-timing). On a second workload, from the range-lookup extension (`unseen_rle_nonzero_else_mixed_14`, §5.7.7), it ran at 0.980× of original-expression C at N=8192, both as recorded on core 2 and in an independent core-4 re-timing. On the range-lookup extension cases it remains about 1.41×–1.59× slower than C experts compiled from the rewritten expression, and the gapped `tiered_pricing_14` case missed its preregistered ≤1.35× target at 1.494×.

**Q3. What mathematical guarantees do we provide that those implementations do not?**
For kernels that pass `rattle theorem` and `rattle verdict -O3`: memory safety and functional agreement of the kernel with its generated pre-optimization specification, checked down to x86-64 machine code under Rattle's TCB — including, for Phase 2, exact values, ordering and completeness of the fused stream against `Zlib.decode`. Expert C, DuckDB, Spark and Photon provide no such machine-checked guarantee. The guarantee does **not** cover the SQL-to-spec translation, which is tested, not proved. GenDB-V provides source-level verified SQL correctness; our distinction is reaching machine code. A failed proof emits no binary (fail-closed); it does not emit a slower-but-wrong kernel.

**If the hypothesis fails:** it fails on the **performance-consistency** half and on the **≥95% generalization** half. Soundness (zero wrong answers) holds. Completeness failed because of 8 distinct extractor/generator failure codes (54 total failures) (`F-091`–`F-096` + `F-088`/`F-089`), 89.7% of which prove under scalar Variant A — not because AnTT cannot scale. Performance vs the strongest competitor (fused `libdeflate` + inline C AVX-512, and in-process `clang -O3` projections) fails because Rattle `asm fn` call-marshaling is not fused into one inline kernel. Beating `zlib-ng`/`zlib` and cutting RSS 2.80× are real, attributed partly to upstream inflate. A rigorous mixed/negative result is the deliverable.

## References
The references below cover Sections 4.1 and 5.7. Earlier references are listed in `PRIOR_ART_AND_NOVELTY.md` §7.

- X. Leroy. Formal verification of a realistic compiler. Communications of the ACM 52(7), 2009.
- S. Rideau, X. Leroy. Validating register allocation and spilling. CC 2010 (LNCS 6011).
- A. Pnueli, M. Siegel, E. Singerman. Translation validation. TACAS 1998 (LNCS 1384).
- G. Necula. Translation validation for an optimizing compiler. PLDI 2000.
- N. P. Lopes, J. Lee, C.-K. Hur, Z. Liu, J. Regehr. Alive2: bounded translation validation for LLVM. PLDI 2021.
- C. Pit-Claudel, J. Philipoom, D. Jamner, A. Erbsen, A. Chlipala. Relational compilation for performance-critical applications (Rupicola). PLDI 2022.
- A. Erbsen, J. Philipoom, J. Gross, R. Sloan, A. Chlipala. Simple high-level code for cryptographic arithmetic — with proofs, without compromises. IEEE S&P 2019.
- Amazon Web Services. s2n-bignum: formally verified bignum routines for ARM and x86-64. https://github.com/awslabs/s2n-bignum
- Y.-F. Fu, J. Liu, X. Shi, M.-H. Tsai, B.-Y. Wang, B.-Y. Yang. Signed cryptographic program verification with typed CryptoLine. ACM CCS 2019.
- V. Benzaken, É. Contejean, M. H. Hachmaoui, C. Keller, L. Mandel, A. Shinnar, J. Siméon. Translating canonical SQL to imperative code in Coq (DBCert). OOPSLA 2022 (PACMPL 6).
- Z. Xu, H. Xu, Y. Tian, X. Zhou, C. Sun. LPO: discovering missed peephole optimizations with large language models. ASPLOS 2026.
- C. Liao, H. Xu, X. Zhou, Z. Xu, C. Sun. Leveraging large language models for generalizing peephole optimizations (LPG). arXiv:2603.18477, 2026.
- M. Willsey, C. Nandi, Y. R. Wang, O. Flatt, Z. Tatlock, P. Panchekha. egg: fast and extensible equality saturation. POPL 2021.
- K. R. M. Leino, V. Wüstholz. Fine-grained caching of verification results. CAV 2015.
- R. Sethi, J. D. Ullman. The generation of optimal code for arithmetic expressions. Journal of the ACM 17(4), 1970.
- J.-W. Hong, H. T. Kung. I/O complexity: the red-blue pebble game. STOC 1981.
- P. Menon, A. Pavlo, T. C. Mowry. Relaxed operator fusion for in-memory databases: making compilation, vectorization, and prefetching work together at last. PVLDB 11(1), 2017.
- R. Bernstein. Producing good code for the case statement. Software: Practice and Experience 15(10), 1985.
See `PRIOR_ART_AND_NOVELTY.md` §7 for earlier references. Recorded evaluation results for findings `F-090` and `F-091`–`F-099` and the Databricks benchmarks in `benchmarks/phase4_databricks/README.md` supplement the studies above.
