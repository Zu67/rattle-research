# EXP-009: Pass 2 Superoptimization, Multi-ISA Level-5 Kernels, Architecture B Templates & Pillar 5 Adversarial Benchmarks (Updated for EXT-03)

- **Experiment ID:** `EXP-009`
- **Responsible track:** `rattle-native`
- **Research Question:** Can we extend the columnar benchmark suite ([rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c)) with multi-ISA **Level-5** formally verified kernels (Scalar, AVX2 `asm fn`, AVX-512 `asm fn`, verified runtime dispatch), verified **direct-on-encoded** Dictionary and RLE kernels, in-worker sequential decode→scan ops (`EXT-03`), and a parameterized **Architecture B template emitter** for [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd), and how do these kernels perform under Pillar 5 adversarial benchmarks (non-periodic PCG64 signed `int64` data, 1M & 4M rows, 1%–90% selectivity, paired alternating-order timing) against GCC 14.2.0 (`-O3 -march=native` scalar, auto-vec, hand-tuned AVX2, hand-tuned AVX-512 `vpcompressq`), PyArrow 26.0.1, and single-threaded DuckDB 2.0.1?
- **Hypothesis:** Multi-ISA verified `asm fn` predicate tiles + verified direct-on-encoded RLE/Dictionary kernels will substantially beat PyArrow and single-threaded DuckDB, beat GCC auto-vec at low-to-medium selectivity, and direct RLE will beat single-clock in-worker RLE decode→scan by avoiding materialization; however, hand-tuned C AVX-512 with hardware `vpcompressq` will still beat Rattle's scalar byte-mask compaction at mid-to-high selectivity.
- **Source Code Commit:** [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) (historical workspace SHA `d9488351d47a2c83a3d39ac1c85661572f76ee9e`; Pass 2A `ba6e297`, Pass 2B `89dd213`, Pass 2A P3s `e9db57b`, `EXT-03` + Pass 2B P3s `d948835`); Rattle compiler: prebuilt `anthropics/rattle@3237c1496`
- **Hardware Specifications:** 8-vCPU Intel Xeon x86-64 with AVX2 + full AVX-512 (`avx512f/dq/cd/bw/vl/vbmi/vbmi2/vnni/vpopcntdq`), 15 GiB RAM, Linux 6.12
- **Software Versions:** Prebuilt `rattle` + AnTT (`anthropics/rattle@3237c1496`), GCC 14.2.0 (`-O3 -march=native`, plus `-fno-tree-vectorize` scalar target), PyArrow 26.0.1, DuckDB 2.0.1 (`SET threads=1`, zero-copy `con.sql(...).to_arrow_table()`). `clang` and `g++` are **not installed** on this host (documented honestly; no workaround used).
- **Execution Commands:** Checkout-relative (zero hardcoded machine-local paths):
  - `python3 phase3/verify_pass2.py --mutations` (compiles & `rattle verdict -O3` verifies `phase3/superopt_worker`, checks `objdump -d` for `vpcmpgtq`/`vpcmpltq`/`vmovmskpd` and absence of `vpcmpltuq`, tests all kernels including `EXT-03` ops `7/17` & `8/18`, template emitter, and all 6 Level-5 negative mutations)
  - `python3 phase3/bench_pass2.py` (compiles `phase3/c_baselines.c`, runs Suites 1–4 with SHA-256 bit-for-bit verification outside timing and **paired alternating-order single-clock** measurements for Suites 2 & 3, writes `phase3/results/pass2b_results.json`)
- **Input Dataset Description:** Non-periodic **PCG64** (XSL-RR-128/64) signed `int64` columns `a`, `b`, `c` with negative values and Arrow LSB-first validity bitmap `b` (~5–10% nulls); query `SELECT (a * 3 + b) WHERE a > 100 AND c < 500 AND b IS NOT NULL`.
  - Suite 1: 1M (1,048,576) & 4M (4,194,304) rows at ~1%, ~10%, ~50%, ~90% selectivity.
  - Suite 2 (Direct Dictionary vs Single-Clock Decode→Scan): 4M rows, dictionary sizes 64 & 1024, ~10% & ~50% selectivity (paired alternating order).
  - Suite 3 (Direct RLE vs Single-Clock Decode→Scan): 4M rows, average run lengths 16, 256, 4096, ~10% & ~50% selectivity (paired alternating order).
  - Suite 4 (`VmHWM`): standalone `/proc/<pid>/status` peak RSS at 1M & 4M rows.
- **Baselines:** GCC 14.2.0 `c_scalar_novec` (`-O3 -march=native -fno-tree-vectorize`), `c_autovec` (`-O3 -march=native`), `c_hand_avx2` (`_mm256_cmpgt_epi64` + `_mm256_movemask_pd` + `__builtin_ctz`), `c_hand_avx512` (`_mm512_cmpgt_epi64_mask` + `_mm512_mask_compressstoreu_epi64` `vpcompressq`), `c_dict_decode_then_filter`, `c_dict_direct`, `c_rle_decode_then_filter`, `c_rle_direct`, PyArrow 26.0.1, DuckDB 2.0.1 (`SET threads=1`).
- **Raw Measurements / Artifacts:** In [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) (historical SHA `d948835`): [`PHASE3_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/PHASE3_REPORT.md), [`phase3/results/pass2b_results.json`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase3/results/pass2b_results.json) (includes `paired_ext03` per-iteration samples), [`phase3/verify_pass2.py`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase3/verify_pass2.py), [`phase3/bench_pass2.py`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase3/bench_pass2.py), [`phase3/c_baselines.c`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase3/c_baselines.c), [`phase3/superopt_worker/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/phase3/superopt_worker), [`phase3/templates/emitter.py`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase3/templates/emitter.py). Median of 7 timed runs after 2 warmups (warm compute-only):

  **Suite 1 — Uncompressed Filter + Project (4M rows, PCG64, median ms):**

  | Selectivity | C novec | C auto-vec | C hand AVX2 | C hand AVX-512 (`vpcompressq`) | Rattle scalar | Rattle AVX2 | Rattle AVX-512 | PyArrow 26.0.1 | DuckDB 2.0.1 (1t) |
  |---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
  | ~1% (1.00%) | 21.04 | 21.07 | 2.40 | **2.53** | 4.38 | 3.39 | **3.54** | 8.11 | 9.86 |
  | ~10% (9.99%) | 25.10 | 25.11 | 8.90 | **4.92** | 16.97 | 10.73 | **10.64** | 22.44 | 22.79 |
  | ~50% (49.99%) | 22.46 | 22.44 | 9.46 | **4.24** | 23.29 | 20.68 | **21.14** | 59.31 | 37.62 |
  | ~90% (89.97%) | 10.35 | 11.37 | 10.65 | **4.62** | 9.23 | 9.79 | **10.56** | 46.34 | 47.30 |

  *(1M rows median ms for Rattle AVX-512 vs C hand AVX-512 vs PyArrow vs DuckDB 1t: 1% 0.84 vs 0.63 vs 2.23 vs 3.47; 10% 2.04 vs 1.29 vs 4.43 vs 6.40; 50% 4.63 vs 1.09 vs 12.76 vs 7.91; 90% 1.93 vs 1.15 vs 8.54 vs 8.99.)*

  **Suite 2 — Direct Dictionary-Encoded vs Single-Clock Decode→Scan (`EXT-03` Paired Alternating Order, 4M rows, median ms):**

  | Config | C dec+AVX-512 | C direct-dict | Rattle dec→AVX-512 (1-clock) | Rattle direct-dict | RT Direct vs RT Dec→Scan |
  |---|---:|---:|---:|---:|---:|
  | `d64_sel_10pct` (9.85%) | 10.21 | 20.59 | 17.28 | 19.45 | 0.89x |
  | `d64_sel_50pct` (49.53%) | 12.01 | 25.88 | 28.74 | 27.65 | 1.04x |
  | `d1024_sel_10pct` (10.00%) | 10.34 | 20.76 | 16.36 | 18.87 | 0.87x |
  | `d1024_sel_50pct` (49.98%) | 10.93 | 25.70 | 28.20 | 28.11 | 1.00x |

  **Suite 3 — Direct RLE-Encoded vs Single-Clock Decode→Scan (`EXT-03` Paired Alternating Order, 4M rows, median ms):**

  | Config | Runs | C dec+AVX-512 | C direct-RLE | Rattle dec→AVX-512 (1-clock) | Rattle direct-RLE | RT Direct vs RT Dec→Scan |
  |---|---:|---:|---:|---:|---:|---:|
  | `run16_sel_10pct` (9.96%) | 262,069 | 8.05 | 6.55 | 11.24 | **6.87** | **1.64x** |
  | `run16_sel_50pct` (49.98%) | 261,864 | 9.20 | 11.97 | 19.01 | **12.88** | **1.48x** |
  | `run256_sel_10pct` (10.02%) | 16,400 | 4.65 | 5.12 | 10.32 | **5.11** | **2.02x** |
  | `run256_sel_50pct` (50.68%) | 16,377 | 6.80 | 10.08 | 14.51 | **10.53** | **1.38x** |
  | `run4096_sel_10pct` (11.57%) | 1,025 | 4.25 | 5.72 | 8.76 | **5.63** | **1.56x** |
  | `run4096_sel_50pct` (49.87%) | 1,026 | 6.30 | 9.62 | 12.98 | **9.97** | **1.30x** |

  **Suite 4 — Standalone Peak Memory (`/proc/<pid>/status` `VmHWM`):** 1M rows: C standalone **28,280 KB** (27.6 MiB) vs Rattle `superopt_worker` **65,868 KB** (64.3 MiB, 2.33x). 4M rows: C standalone **108,444 KB** (105.9 MiB) vs Rattle `superopt_worker` **262,832 KB** (256.7 MiB, 2.42x).
- **Correctness Validation:** Every benchmarked variant across Suites 1–3 passed bit-for-bit **SHA-256** output verification outside timing. `verify_pass2.py --mutations` tests out-of-bounds dictionary code rejection, zero-length & bad-sum RLE rejection, `EXT-03` ops `7/17` & `8/18`, verifies `objdump -d` disassembly (`vpcmpgtq` + `vpcmpltq` + `vmovmskpd` present; unsigned `vpcmpltuq` absent), and rejects all 6 Level-5 negative mutations (including semantic `mut3_compact_proj_plus_1`).
- **Formal Verification Status:** **Level-5 functional equality** (`result ≡ length (expected ...)` ∧ `take result out.new ≡ expected ...`) proved under `rattle verdict -O3` (4.66 s total, zero `--unproved`, zero glibc, zero foreign axioms) for all 6 core kernels in `phase3/superopt_worker/`: `fused_scalar_i64`, `fused_avx2_i64`, `fused_avx512_i64`, `fused_dispatch_i64`, `dict_filter_project_i64`, and `rle_filter_project_i64`, plus machine-code equivalence for `avx2_pred_tile` and `avx512_pred_tile`. In-worker decode helpers `dict_decode_a_i64` and `rle_decode_a_i64` are Level-3 (`#[total]`, `#[never_panics]`, bounds/length safety) composed with Level-5 `fused_avx512_i64`.
- **Interpretation:**
  - **Measured wins:** Verified Rattle AVX-512 beats PyArrow 26.0.1 by **2.11x–4.39x** and single-threaded DuckDB 2.0.1 by **1.78x–4.48x** across every selectivity at 4M rows, and beats GCC 14.2.0 `-O3 -march=native` auto-vec by **5.95x** (1%) and **2.36x** (10%).
  - **`EXT-03` Paired Crossover (Single-Clock, Alternating Order, Matching Encoded Inputs):**
    - **RLE within Rattle:** `rattle_rle_direct` (`op 16`) beats single-clock `rattle_rle_decode_then_scan` (`op 18`) on **all 6 of 6 configs** by **1.30x–2.02x** with zero decoded-`a` materialization.
    - **RLE vs C:** `rattle_rle_direct` is at **near-parity** with `c_rle_direct` (0.98x–1.08x: slightly faster on 2/6 configs, within 3–8% on 4/6), and beats `c_rle_decode_then_filter` (`vpcompressq`) on **1 of 6 configs** (`run16_sel_10pct`: 6.87 vs 8.05 ms), losing on the other 5/6 where C's sequential fill + `vpcompressq` is faster.
    - **Dictionary within Rattle:** At 10% sel, single-clock `rattle_dict_decode_then_scan` beats `rattle_dict_direct` by **1.13x–1.15x** (16.36–17.28 vs 18.87–19.45 ms); at 50% sel they tie within noise (28.20–28.74 vs 27.65–28.11 ms). Against C `c_dict_decode_then_filter` (10.21–12.01 ms), both Rattle dict paths and C direct lose across all 4 configs.
  - **Measured losses (strict Pillar 5 disclosure):** Hand-tuned C AVX-512 beats Rattle AVX-512 across all selectivities (1.40x at 1% up to 4.99x at 50%) because C uses hardware `vpcompressq` while Rattle currently compacts the verified AVX-512 byte mask with a scalar 8-bit loop (we confirmed `anthropics/rattle` natively defines `vpcompressq` in `logic/assembly/src/Mnemonics/Avx512.antt:223`, scheduled for Milestone G2). `superopt_worker` `VmHWM` is 2.42x standalone C due to `memfd` staging.
  - **Architecture B Handoff for Project B (`rattle-spark`):** `phase3/templates/emitter.py` exposes `TemplateSpec`, `TEMPLATES`, `emit_pred_tile_avx512(crate_name, a_lo, c_hi)`, `emit_pred_tile_avx2(crate_name, a_lo, c_hi)`, and `select_variant(n_rows, has_avx512, has_avx2)`.
- **Limitations:** (1) Verified `vpcompressq` compaction deferred to Milestone G2 (main bottleneck vs C AVX-512 at 10–90% selectivity). (2) `clang` not installed on this host. (3) Single-threaded comparison only (DuckDB pinned to `SET threads=1`). (4) `memfd` copy overhead applies to end-to-end IPC calls because `std::os::linux` omits `mmap`.
- **Reproduction Instructions:** Clone [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) (`git checkout d967723a6575563e3757828e3d8c39629a11928c`; historical measurement SHA `d9488351d47a2c83a3d39ac1c85661572f76ee9e`); set `RATTLE_ROOT` to a built `anthropics/rattle` toolchain; run `python3 phase3/verify_pass2.py --mutations && python3 phase3/bench_pass2.py`.
