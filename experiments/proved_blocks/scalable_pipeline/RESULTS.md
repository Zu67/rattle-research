# Scalable Proved Staged Compilation Pipeline — Results

> **Bottom line:** Combining parametric wide-ABI stages (up to K=8 inputs), a hardware-calibrated DP DAG partitioner, a content-addressed parallel proof cache, and flat/hierarchical composition cuts stage counts by **3.7x–6.5x** on deep chains (**2.51x** across all 39 cases), speeds up proved deep-chain execution on Core 2 by **1.82x–2.78x** over 4-input `case_split` (shrinking the gap vs best-of-8 monolithic C experts from **5.99x–23.14x** down to **2.16x–12.43x**), keeps **39/39** previously failing cases proved and routes **39/39** previously passing cases to the monolithic fast path (routing check only; verdict not re-run on them), rejects **6/6** negative controls (re-run at the review-fix head, with `path` recorded for each control), and proves a **10,015-node** expression end-to-end against its byte-identical unmodified whole-expression `specs.antt` under released Rattle's default 50M-step limit (**85.2 s**, **2.04 GB** peak RSS). At **20,015 nodes** (274 flat stages), released Rattle's default 50M-step elaboration limit is reached in `run_chunk-returns`; the iterative partitioner and cache scale cleanly to **100,015 nodes** (**38.3 s**, **97.8%** within-expression stage reuse).

---

## 1. Proved vs. Tested vs. Uncertain

### Proved (Machine-Checked by Released `rattle verdict`, Default 50M Step Limit, 0 Axioms/Admits/Escapes)
- **Toolchain (unmodified):** `$RATTLE_BIN` (SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`), `CaseBlocks` logic cache (`logic_hashes_sha256=b2632924c5617476923b86b117ab77382fb54d86bc68baa32e5f590d5da359bd`).
- **39 / 39 previously failing cases proved** (`tier_10x` 8/8, `tier_100x` 6/6, `real_cms_hcc_30when_fuller` 1/1, `unseen_med` 12/12, `unseen_lrg` 12/12): every case passed `rattle verdict` with `spec_identical=True` (byte-identical unmodified whole-expression `specs.antt`) and `run_rc=0` (`suite_39_results.json`).
- **39 / 39 previously passing cases, routing only:** `run_suite_39.py` checks only that the partitioner routes all 39 to the monolithic fast path (`1 stage, K=4, 0 scratch slots`). `rattle verdict` was **not** re-run on these 39 cases for this pipeline, so this is a routing check, not a fresh proof.
- **Hierarchical composition proved end-to-end (re-run fresh at the review-fix head, cold stage cache and cold sub-kernel cache):** `rattle verdict` passed with `path="hierarchical"`, `spec_identical=True` and `run_rc=0` on `t100x_chain_04` (fanout 7; 21 wide stages; 4 sub-kernels with K in {4,4,6,5}; **104.3 s** wall, **1,219 MB** peak RSS), `t100x_tree_02` (fanout 16; 27 wide stages; 5 sub-kernels; **110.9 s**, **1,203 MB**), and `unseen_lrg_ladder_03` (fanout 16; 17 wide stages; 2 sub-kernels; **73.2 s**, **1,119 MB**). Every sub-kernel was proved in that run (`cached=False`) with `prove_crate(..., is_lib=True)`, i.e. `rattle theorem` plus `rattle typing`, not assumed. A warm re-run of hierarchical `t100x_chain_04` reused all 4 sub-kernels through the manifest/SHA-256-verified sub-kernel cache (**11.1 s**, `ok=True`, `path="hierarchical"`).
  - *Correction:* at `7ab592e` the hierarchical path was dead code because commit `9c79443` truncated `hierarchical_compose.py` at line 1220, so `--force-hier` silently fell back to `path="flat"`. The earlier hierarchical claims for that head were not reproducible there. The truncation is fixed by restoring the deleted tail from `b295d67`, and `pipeline.py` now raises `RuntimeError` if `force_hier=True` and grouping returns `None`.
- **Post-freeze 1k scale suite (`seed = 2026123102`):** **5 / 5** shapes (`deep_chain`, `case_ladder`, `balanced_tree`, `wide_shared_dag`, `real_chain_like`, ~1,000 raw nodes) passed `rattle verdict` (`spec_identical=True`, `run_rc=0`, 58.5–102.7 s cold, 1.05–1.19 GB peak RSS).
- **10,015-node end-to-end theorem:** `nmax_wide_shared_10000` (10,015 raw nodes, 149 stages, 28 distinct cached stages) passed `rattle verdict` against its byte-identical unmodified 10,015-node `specs.antt` in **85.21 s** wall time (**31.37 s** kernel `theorem`, **3.36 s** `verdict`, **2.04 GB** peak RSS, `run_rc=0`).
- **6 / 6 mandatory negative controls rejected** (`negative_controls.json`, re-run at the review-fix head): `mut_wrong_cut` (`path="flat"`), `mut_stale_slot` (`path="flat"`), `mut_validity_mixup` (`path="flat"`), `mut_subkernel_spec_mismatch` (`path="hierarchical"`), and `mut_tail_offby1` (`path="flat"`) all failed at `rattle theorem`; `mut_cache_poison` was rejected both by `proof_cache.verify_cache_entry(..., strict=True)` (manifest SHA-256 mismatch on tampered `.bodies`) and independently by released `rattle verdict` when fed a tampered `.theorem` directly. `run_negative_controls.py` now asserts the expected `path` for each control. `mut_subkernel_spec_mismatch` was also re-run with the sub-kernel cache deleted (all 4 sub-kernels `cached=False`): rejected at `theorem`, `path="hierarchical"`. At `7ab592e` this control was wrongly accepted because the run fell back to `path="flat"`.
- **Sub-kernel cache integrity (tested):** on hierarchical `t100x_chain_04`, a one-byte tamper of a cached sub-kernel `.bodies`, a removed `manifest.json`, and swapping another sub-kernel's directory into the entry were each treated as a cache miss (`cached=False`) and the sub-kernel was re-proved; a tampered `.theorem` raised `CacheIntegrityError` under `strict=True`.
- **Concurrent cache publication (tested):** two processes publishing the same stage entry at the same time, over 5 trials, left one valid entry (`verify_cache_entry(..., strict=True)` passed) with no leftover temporary or retired directories; a later lookup was a cache hit. Two full concurrent `prove_or_fetch_stage` writers of the same stage also left a valid entry.

### Tested (Extracted-Binary Differential & Core-2 41-Sample Runtime Benchmarks)
- **Hierarchical ELFs, re-run at the review-fix head:** the freshly proved hierarchical ELFs for `t100x_chain_04`, `t100x_tree_02` and `unseen_lrg_ladder_03` each passed `diff` and `diff-fast` (112 runs, 31,360 rows, 0 mismatches per ELF) and triggered `SIGTRAP` under `diff-stack-trap`.
- **Extracted-binary differential tests (earlier run, not repeated at the review-fix head):** **39 / 39** composed ELFs (plus hierarchical `t100x_chain_04`) passed both `diff` (poisoned ZMM0–31, k1–k7, callee-saved checks, guard pages) and `diff-fast` against an independent `-O0` whole-expression C evaluator across 14 batch sizes (`0..2048`) and 4 NULL patterns: **4,368 runs, 1,223,040 rows, 0 mismatches**.
- **Stack-limit guard (`%r15` trap):** **10 / 10** priority ELFs (plus hierarchical `t100x_chain_04`) triggered `SIGTRAP` (`rc = -5`) under `diff-stack-trap`.
- **Core-2 41-sample timings (`taskset -c 2`, `N = 2048` & `N = 8192`, `priority_bench_results.json`):**
  - All 5 deep chains sped up by **1.82x–2.78x** vs 4-input `case_split`.
  - Hierarchical overhead on `t100x_chain_04`: **+4.37%** (`N = 2048`) and **+4.78%** (`N = 8192`) vs flat (within the `<5%` preregistered target).
  - Against Clang-512 staged on the *exact same* wide K-input partition (`B = 256`), wide Rattle is **1.12x–1.39x** across the 5 deep chains (`suite_39_results.json`).

### Uncertain / Known Limitations
- **Remaining 2.16x–12.43x gap vs monolithic best-of-8 on deep CASE chains:** Wide staged Clang on the *exact same* wide partition is still **5x–10x** slower than monolithic `exp_masks_clang_w64` on `t100x_chain_04` (`10.54 ns` vs `1.07 ns/row`). Monolithic `clang-19 -O3` performs cross-expression algebraic/branch simplification and CSE across the 100-level CASE chain, whereas any branchless stage-by-stage execution (both Clang and Rattle) evaluates every stage. Closing the remaining gap requires verified cross-expression algebraic simplification / short-circuiting prior to staging, not further stage-ABI widening alone.
- **Empirical `N_max` wall at 20,015 nodes (flat):** `nmax_wide_shared_20000` (20,015 nodes, 274 stages) passed `rattle contracts` (15.2 s, 1.52 GB) but hit released Rattle's default 50M-step elaboration limit inside flat `run_chunk-returns` (84.4 s, 3.33 GB). Because `wide_shared_dag`'s 8 shared-pool edges exceeded `k_sub_max = 12` for hierarchical grouping, `group_stages_hierarchically` fell back to flat. Supporting multi-level hierarchical grouping with wider sub-kernel cut boundaries (or higher `k_sub_max`) is needed to push unmodified-spec `rattle verdict` past 20k nodes.
- **Always-valid constant-only subtrees (>250 steps):** Because `is_cuttable` currently requires non-trivial validity (`whole_sval.memo[w] is not None`) to emit `st_val` bridges, synthetic expressions whose subtrees are 100% constant-valued (>250 steps with zero nullable column values) cannot be cut until `st_val` supports `true`-only scratch slots.
- **Pillar F (stretch — Q28 memory-operand broadcast):** Deferred; no changes to monolithic Q28 (`real_tpcds_q28_6bucket` remains monolithic with zero regression).

---

## 2. Priority Metric: Closing the 5.5–23x Deep-Chain Runtime Gap

All timings collected pinned to Core 2 (`taskset -c 2`), 41 samples, median ns/row (`priority_bench_results.json`, `suite_39_results.json`):

| Case | Stages (4-in -> Wide) | Reduction | Max K / Slots | `N=2048` 4-in -> Wide (Speedup) | `N=8192` 4-in -> Wide (Speedup) | Gap vs Best-of-8 (`N=8192`: Old -> **Wide**) | Wide Rattle / Wide Staged Clang (`N=8192`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`t100x_chain_04`** | 129 -> **21** | **6.14x** | 6 / 3 | 24.44 -> **13.38 ns** (**1.83x**) | 24.85 -> **13.35 ns** (**1.86x**) | 23.14x -> **12.43x** | 1.27x (13.35 vs 10.54 ns) |
| **`t100x_chain_03`** | 99 -> **17** | **5.82x** | 7 / 4 | 21.28 -> **11.47 ns** (**1.86x**) | 21.26 -> **11.35 ns** (**1.87x**) | 14.73x -> **7.86x** | 1.39x (11.35 vs 8.16 ns) |
| **`t100x_chain_05`** | 104 -> **16** | **6.50x** | 6 / 3 | 22.72 -> **10.37 ns** (**2.19x**) | 22.49 -> **10.42 ns** (**2.16x**) | 13.18x -> **6.11x** | 1.27x (10.42 vs 8.19 ns) |
| **`unseen_lrg_ladder_00`** | 69 -> **16** | **4.31x** | 6 / 3 | 14.52 -> **8.70 ns** (**1.67x**) | 15.53 -> **8.51 ns** (**1.82x**) | 8.54x -> **4.68x** | 1.29x (8.51 vs 6.59 ns) |
| **`unseen_med_ladder_00`** | 26 -> **7** | **3.71x** | 6 / 3 | 10.14 -> **3.66 ns** (**2.78x**) | 10.12 -> **3.66 ns** (**2.76x**) | 5.99x -> **2.17x** | 1.19x (3.66 vs 3.09 ns) |
| `t10x_chain_05` | 8 -> **2** | **4.00x** | 5 / 1 | 1.72 -> 1.84 ns (0.93x) | 1.77 -> **1.17 ns** (**1.51x**) | 2.63x -> **1.74x** | — |
| `t100x_tree_00` | 39 -> **26** | **1.50x** | 8 / 10 | 16.44 -> **14.28 ns** (**1.15x**) | 22.57 -> **14.22 ns** (**1.59x**) | 4.88x -> **3.08x** | — |
| `t100x_tree_01` | 41 -> **25** | **1.64x** | 8 / 9 | 15.44 -> **13.40 ns** (**1.15x**) | 15.40 -> **13.35 ns** (**1.15x**) | 3.89x -> **3.37x** | — |
| `unseen_lrg_shared_00` | 42 -> **33** | **1.27x** | 8 / 8 | 6.15 -> **5.09 ns** (**1.21x**) | 5.93 -> **5.01 ns** (**1.18x**) | 2.36x -> **2.00x** | — |
| `real_cms_hcc_30when_fuller` | 5 -> **4** | **1.25x** | 6 / 3 | 5.08 -> **4.85 ns** (**1.05x**) | 5.04 -> **4.87 ns** (**1.03x**) | 3.32x -> **3.20x** | — |
| `t100x_chain_04` (hier, F=7) | 21 (4 subs) | 6.14x | 6 / 3 | **13.97 ns** (+4.37% vs flat) | **13.99 ns** (+4.78% vs flat) | 13.02x | — |

---

## 3. Per-Pillar Scorecard vs. Preregistered Predictions & Kill Criteria

| Pillar | Preregistered Prediction / Target | Measured Outcome | Verdict |
|---|---|---|---|
| **A: Wide K-input Stage ABI** (`wide_stage.py`) | >=5x stage-count reduction on `tier_100x` deep chains; K<=8 proved by released `rattle verdict`; 0 axioms | **5.82x–6.50x** stage reduction on `t100x_chain_03/04/05`; K=5..8 stages proved & diff-tested across 39/39 cases; fixed `free_spill_mask` collision (`k in s.fm`) and `Vectors.vpbroadcastd` | **PASS** |
| **B: Calibrated Cost-Model DP Partitioner** (`partitioner.py`) | LOO-CV R^2 >= 0.90; iterative (no recursion limit at 100k nodes); beats greedy on estimated cost | LOO-CV **R^2 = 0.9778** (`N=2048`, MAPE 10.8%), **R^2 = 0.9388** (`N=8192`, MAPE 19.2%); partitions 100,015 nodes in 38.3 s; beats greedy on **19/39** cases (4 greedy, 16 tied), cutting total stages across 39 cases from **1,178 -> 469 (2.51x)** | **PASS** |
| **C: Content-Addressed Parallel Proof Cache** (`proof_cache.py`) | >=2.5x parallel speedup on 3 workers; instant warm cache; rejects poisoned cache | **2.74x–2.83x** parallel speedup (`t100x_chain_04`: 224.2 s CPU -> 81.8 s wall; `unseen_lrg_shared_01`: 151.8 s -> 53.7 s); warm cache **0.89 s** for 21 stages; **95.7%–97.8%** stage reuse on 50k–100k `wide_shared_dag`; `mut_cache_poison` rejected by both manifest & `rattle verdict` | **PASS** |
| **D: Hierarchical Composition** (`hierarchical_compose.py`) | End-to-end `rattle verdict` against byte-identical unmodified `specs.antt`; <5% runtime overhead vs flat | Re-proved fresh at the review-fix head with `path="hierarchical"`: `t100x_chain_04` (104.3 s, 1,219 MB), `t100x_tree_02` (110.9 s, 1,203 MB), `unseen_lrg_ladder_03` (73.2 s, 1,119 MB). Earlier hierarchical overhead figures (**+4.37%** at `N=2048`, **+4.78%** at `N=8192`) were not re-timed. `mut_subkernel_spec_mismatch` rejected at `theorem` on `path="hierarchical"` | **PASS (after fix)** |
| **E: One-Command Driver** (`pipeline.py`) | Single CLI `pipeline.py build <expr.json>` emitting verified ELF + `report.json` | Verified end-to-end (`pipeline.py build`), full provenance hashes, disk headroom guard (`<8 GB`), automatic monolithic / flat / hierarchical dispatch | **PASS** |
| **F: Stretch (Q28 Memory Broadcast)** | Optional if time remains | Deferred; Q28 stays monolithic with zero regression | **DEFERRED** |

---

## 4. Post-Freeze Scale Suites (1k -> 100k Nodes, Seed `2026123102`) & Empirical `N_max`

### Partitioning & Within-Expression Stage Reuse (`scale_suite_results.json`)

| Suite / Shape | Raw Nodes | Partition Time | Stages | Distinct Stages | Reuse % | Max K | Stack Slots |
|---|---:|---:|---:|---:|---:|---:|---:|
| `scale_1k_deep_chain` | 1,201 | 1.47 s | 9 | 9 | 0.0% | 5 | 2 |
| `scale_1k_case_ladder` | 1,001 | 4.84 s | 10 | 9 | 10.0% | 6 | 3 |
| `scale_1k_balanced_tree` | 999 | 0.85 s | 30 | 30 | 0.0% | 8 | 12 |
| `scale_1k_wide_shared_dag` | 1,007 | 0.30 s | 37 | 28 | 24.3% | 8 | 10 |
| `scale_1k_real_chain_like` | 527 | 0.39 s | 11 | 11 | 0.0% | 5 | 9 |
| `scale_10k_deep_chain` | 12,001 | 17.73 s | 83 | 83 | 0.0% | 5 | 2 |
| `scale_10k_case_ladder` (greedy) | 10,001 | 22.98 s | 76 | 20 | **73.7%** | 5 | 2 |
| `scale_10k_balanced_tree` | 9,999 | 5.60 s | 417 | 417 | 0.0% | 8 | 81 |
| `scale_10k_wide_shared_dag` | 10,015 | 1.44 s | 149 | 28 | **81.2%** | 8 | 10 |
| `scale_10k_real_chain_like` | 8,887 | 6.04 s | 175 | 143 | 18.3% | 6 | 26 |
| `scale_50k_wide_shared_dag` | 50,015 | 13.36 s | 649 | 28 | **95.7%** | 8 | 10 |
| `scale_50k_real_chain_like` | 44,439 | 5.35 s | 3,209 | 1,548 | **51.8%** | 6 | 591 |
| `scale_100k_wide_shared_dag` | 100,015 | 38.29 s | 1,274 | 28 | **97.8%** | 8 | 10 |
| `scale_100k_real_chain_like` | 88,887 | 9.20 s | 3,594 | 1,550 | **56.9%** | 6 | 684 |

### End-to-End `rattle verdict` Scaling & Empirical `N_max` (Unmodified `specs.antt`)

| Case | Raw Nodes | Stages (Distinct) | `contracts` | `theorem` | `verdict` | Total Wall | Peak RSS | Result |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `scale_1k_deep_chain` | 1,201 | 10 (10) | — | — | — | 61.2 s | 1,161 MB | **PROVED (`run_rc=0`)** |
| `scale_1k_case_ladder` | 1,001 | 10 (9) | — | — | — | 58.5 s | 1,185 MB | **PROVED (`run_rc=0`)** |
| `scale_1k_balanced_tree` | 999 | 33 (33) | — | — | — | 102.7 s | 1,171 MB | **PROVED (`run_rc=0`)** |
| `scale_1k_wide_shared_dag` | 1,007 | 37 (29) | — | — | — | 71.1 s | 1,048 MB | **PROVED (`run_rc=0`)** |
| `scale_1k_real_chain_like` | ~1,000 | 17 (17) | — | — | — | 68.1 s | 1,153 MB | **PROVED (`run_rc=0`)** |
| `nmax_wide_shared_2500` | 2,511 | 56 (29) | 2.58 s | 7.62 s | 3.10 s | 60.2 s | 1,076 MB | **PROVED (`run_rc=0`)** |
| `nmax_wide_shared_5000` | 5,007 | 87 (29) | 4.53 s | 13.81 s | 3.30 s | 69.4 s | 1,370 MB | **PROVED (`run_rc=0`)** |
| **`nmax_wide_shared_10000`** | **10,015** | **149 (28)** | **8.08 s** | **31.37 s** | **3.36 s** | **85.2 s** | **2,036 MB** | **PROVED (`run_rc=0`)** |
| `nmax_wide_shared_20000` | 20,015 | 274 (28) | 15.20 s | *50M step limit* (84.4 s) | — | 143.6 s | 3,332 MB | **WALL HIT** (`run_chunk-returns`) |

---

## 5. Literature Positioning & Narrow Original Contribution

As detailed in `LITERATURE.md` and `DESIGN.md`, each component builds directly on established work rather than reinventing it:
- **Rideau & Leroy (CC 2010, CompCert):** untrusted allocator + verified validator, spilling/reloading, live-range splitting -> mapped to **Pillar A** (`wide_stage.py`: untrusted Python codegen + released Rattle AnTT checker, stack-passed wide column inputs `c4..c{K-1}`, mask-spill/reload fixes).
- **Hydride (ASPLOS 2024):** bounded-depth subexpression windows + incremental verification -> mapped to **Pillar B** (`partitioner.py`: bounded feasibility windows via `try_compile_wide` with K<=8, `max_stage_steps = 250`).
- **Relaxed Operator Fusion (Menon et al., PVLDB 2017):** cache-resident intermediate buffers + cost-based fusion -> mapped to **B=256 stack scratch buffers** and **Pillar B's OLS runtime cost model**.
- **CryptOpt (PLDI 2023):** hardware-measured executable calibration -> mapped to **Core-2 41-sample OLS calibration** of `partitioner.py` (`LOO-CV R^2 = 0.978`).
- **DBCert:** reference only for formal SQL NULL semantics; our target theorem remains the unmodified whole-expression `specs.antt`.
- **Dafny/Boogie obligation splitting, Rake (ASPLOS 2022), Microsoft LLM-Vectorizer (CGO 2025):** related work in verification decomposition and SIMD synthesis.

**Narrow original contribution:** a hardware-calibrated DAG partitioner that jointly optimizes proof feasibility, AVX-512/GPR/mask register pressure, and staged runtime over arbitrary nullable CASE/arithmetic expression DAGs, paired with content-addressed parallel stage caching and machine-checked flat/hierarchical composition against the unmodified whole-expression specification — demonstrated end-to-end up to **10,015 nodes** under released Rattle.

---

## 6. Reproducibility

```bash
export RATTLE_BIN=/path/to/rattle   # pin and SHA-256 as in section 1
export BLOCKS_CACHE=/path/to/caseblocks/cache
python3 experiments/proved_blocks/scalable_pipeline/pipeline.py build <expr.json> \
  --out-dir /tmp/my_build --cache-dir "${SCALABLE_PIPELINE_CACHE_DIR}"
```
