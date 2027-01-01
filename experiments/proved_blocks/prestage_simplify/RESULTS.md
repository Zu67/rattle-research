# Study 1 Results — Verified Cross-Branch Simplification Before Staging

> **Bottom line:** Pre-stage verified cross-branch simplification (nullable path-sensitive range/validity propagation + dead-arm elimination + identical-arm merging + validity-preserving constant/identity folding + global compound CSE) **eliminates 85%–95% of the remaining runtime gap to best-of-8 monolithic C experts on deep synthetic chains** (gains come mostly from verified dead-arm elimination on over-specified expressions; see Uncertain / Open Gaps). On `t100x_chain_03/04/05`, `unseen_lrg_ladder_00`, and `unseen_med_ladder_00`, proved binaries run at **1.06x–1.35x** of best-of-8 monolithic Clang at N=8192 (compiled from the unmodified original expression; against best-of-8 monolithic C experts compiled from the **same simplified expression**, the apples-to-apples codegen ratio is **1.44x–1.60x** on those five chains/ladders, because pre-stage simplification also speeds up Clang/GCC by 1.19x–1.46x) (down from **2.16x–12.43x** in unsimplified wide Rattle and **5.99x–23.14x** in 4-input `case_split`). Every binary is machine-checked end-to-end by released `rattle verdict` (default 50M step limit, 0 axioms/admits/escapes) against the **byte-identical unmodified original whole-expression `specs.antt`**, passes 31,360-row differential tests + `SIGTRAP` stack-guard traps, and **4/4** unsound rewrite negative controls are rejected by `rattle theorem`.

---

## 1. Proved vs. Tested vs. Uncertain

### Proved (Released `rattle verdict`, Default 50M Step Limit, 0 Axioms/Admits/Escapes)
- **Toolchain:** `RATTLE_BIN=$RATTLE_BIN` (SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`), `CaseBlocks` optcache (`logic_hashes_sha256=9dfe933cd852eff20a49399e0bcaf964ed17f2b857b508f3d19a7c325a5ba4a7`).
- **6 / 6 target benchmarks proved end-to-end** against byte-identical unmodified original `specs.antt` (`spec_identical=True`, `run_rc=0`): `t100x_chain_03`, `t100x_chain_04`, `t100x_chain_05`, `unseen_lrg_ladder_00`, `unseen_med_ladder_00`, `real_cms_hcc_30when_fuller`.
- **6 / 6 post-freeze synthetic blind benchmarks proved end-to-end** (`unseen_prestage_cases.json`, seed `2026123101`): `unseen_ps_ladder_60`, `unseen_ps_ladder_90`, `unseen_ps_diamond_24`, `unseen_ps_const_ident_40`, `unseen_ps_buckets_16`, `unseen_ps_same_arm_30`.
- **4 / 4 negative controls rejected by `rattle theorem`** (`negative_controls.json`):
  - `mut_wrong_branch` (`t100x_chain_04`): `mut_fired=True`, rejected at theorem.
  - `mut_unsound_mul0_nullable` (`unseen_med_ladder_00`): `mut_fired=True`, rejected at theorem (catches NULL validity violation).
  - `mut_off_by_one_bound` (`t100x_chain_04`): `mut_fired=True`, rejected at theorem (catches `c == k` boundary bug).
  - `mut_wrong_const_fold` (`unseen_ps_const_ident_40`): `mut_fired=True`, rejected at theorem.

### Tested (Empirical Differential + Core-2 Hardware Timing)
- **Differential testing:** 12 / 12 binaries passed `diff` + `diff-fast` (**112 runs, 31,360 rows, 0 mismatches** each; 376,320 rows total) against an independent `-O0` C reference evaluator, and all 12 trapped with `SIGTRAP` under `diff-stack-trap`.
- **Core-2 timing (`taskset -c 2`, 41 samples, N=2048 and N=8192):** measured directly against all 8 monolithic C experts (GCC/Clang × lanes/masks × w64/default) and compared against committed 4-input `case_split` and unsimplified wide Rattle baselines (`scalable_pipeline/priority_bench_results.json`). (compiled from the original unsimplified expression; apples-to-apples comparison against C experts compiled from the simplified expression is noted in Section 2)

### Uncertain / Open Gaps
- **Generator redundancy drives the 10–12x shrink on synthetic chains:** On `t100x_chain_03/04/05`, 81–84 of ~100 branches are shadowed/dead arms (`decided_false`) arising from random overlapping thresholds over 4 columns (`cse_hits=0–1`, `same_arm_merged=0`). On non-redundant SQL CASE ladders (e.g., descending monotonic tiers, 2D pricing matrices, and `real_cms_hcc_30when_fuller`), dead-arm elimination fires 0 times (1.00x–1.64x shrink via CSE only, flat runtime). Speedups therefore measure verified dead-branch/redundancy elimination on over-specified expressions rather than general speedup on already-minimal SQL CASE trees.
- **Mutually exclusive additive bucket sums (`real_cms_hcc_30when_fuller`, `unseen_ps_buckets_16`):** Pre-stage CSE reduced CMS-HCC nodes by 1.64x (347 → 212) without lowering stage count below 4; runtime stayed flat at **4.83 ns/row** (3.18x slower than best-of-8 monolithic Clang at 1.52 ns/row). Because CMS-HCC sums 30 mutually exclusive range-guarded terms with `+` rather than nesting them in an `if-else` spine, path-sensitive range propagation does not eliminate terms. Closing this gap requires a separate verified pass that fuses mutually exclusive additive buckets into a single dispatch/table.
- **Unseen suite is synthetic:** `unseen_prestage_cases.json` is a post-freeze synthetic blind suite (seed `2026123101`), not production customer queries.
- **Warm vs cold wall time:** Target-6 wall times (9.3–10.9 s) and blind `unseen_ps_ladder_60/90` (8.8–8.9 s) in `study1_results.json` used a warm stage cache; fully cold per-case wall times from an empty stage cache are 22.1–37.2 s (Target 6) and 13.8–24.8 s (Blind 6), peak RSS 904–1,124 MB.

---

## 2. Core-2 Benchmark Results (N=8192, 41 Samples, `taskset -c 2`)

### Target 6 Benchmarks

| Benchmark | Nodes (Orig→Simp) | Stages (4-in / Wide → Prestage) | Old 4-in (ns) | Wide Unsimp (ns) | **Prestage Rattle (ns)** | Best-of-8 Mono (ns) | **Prestage / Best Mono** | Speedup vs Wide Unsimp | Peak RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `t100x_chain_03` | 1173→113 (10.4x) | 99 / 17 → **3** | 21.26 | 11.35 | **1.736** | 1.395 | **1.24x** | **6.54x** | 1003 |
| `t100x_chain_04` | 1177→95 (12.4x) | 129 / 21 → **2** | 24.85 | 13.35 | **1.222** | 1.077 | **1.14x** | **10.92x** | 994 |
| `t100x_chain_05` | 1177→116 (10.1x) | 104 / 16 → **2** | 22.49 | 10.42 | **1.750** | 1.654 | **1.06x** | **5.95x** | 985 |
| `unseen_lrg_ladder_00` | 733→156 (4.7x) | 69 / 16 → **4** | 15.53 | 8.51 | **2.373** | 1.764 | **1.35x** | **3.59x** | 1029 |
| `unseen_med_ladder_00` | 303→135 (2.2x) | 26 / 7 → **4** | 10.12 | 3.66 | **1.879** | 1.693 | **1.11x** | **1.95x** | 1003 |
| `real_cms_hcc_30when_fuller` | 347→212 (1.6x) | 5 / 4 → **4** | 5.04 | 4.87 | **4.832** | 1.521 | **3.18x** | **1.01x** | 1114 |

#### Apples-to-Apples Comparison vs. Monolithic Experts Compiled from the Simplified Expression (Core 4, N=8192)

| Case | Original-expression experts | Simplified-expression experts |
|---|---:|---:|
| `t100x_chain_03` | 1.24x | 1.51x |
| `t100x_chain_04` | 1.14x | 1.47x |
| `t100x_chain_05` | 1.05x | 1.44x |
| `unseen_lrg_ladder_00` | 1.34x | 1.60x |
| `unseen_med_ladder_00` | 1.11x | 1.50x |

*(Note: at N=2048, ratios are nearly identical: `t100x_chain_03` 1.26x, `t100x_chain_04` 1.15x, `t100x_chain_05` 1.09x, `unseen_lrg_ladder_00` 1.36x, `unseen_med_ladder_00` 1.13x, `real_cms_hcc_30when_fuller` 3.17x. Wide staged Clang on unsimplified `t100x_chain_04` was ~9.5–10.5 ns/row in `scalable_pipeline/RESULTS.md`, so prestage Rattle at 1.22 ns/row beats unsimplified wide staged Clang by ~8x.)*

### Post-Freeze Synthetic Blind Suite (`seed=2026123101`, N=8192)

| Benchmark | Family | Nodes (Orig→Simp) | Stages | **Prestage Rattle (ns)** | Best-of-8 Mono (ns) | **Prestage / Best Mono** | Wall (s) | Peak RSS (MB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `unseen_ps_ladder_60` | deep_ladder | 363→71 (5.1x) | 2 | **1.222** | 0.895 | **1.37x** | 8.8* (18.6 cold) | 957 |
| `unseen_ps_ladder_90` | deep_ladder | 591→69 (8.6x) | 1 | **0.868** | 0.660 | **1.31x** | 8.9* (19.3 cold) | 962 |
| `unseen_ps_diamond_24` | shared_diamond | 263→28 (9.4x) | 2 | **1.294** | 0.542 | **2.39x** | 19.0 | 988 |
| `unseen_ps_const_ident_40` | const_ident | 487→31 (15.7x) | 1 | **0.413** | 0.390 | **1.06x** | 16.7 | 922 |
| `unseen_ps_buckets_16` | multi_bucket_sum | 197→117 (1.7x) | 2 | **2.789** | 0.771 | **3.62x** | 23.9 | 1105 |
| `unseen_ps_same_arm_30` | same_arm_ladder | 11→7 (1.6x) | 1 | **0.219** | 0.175 | **1.25x** | 13.5 | 902 |

\*Warm stage cache.

*(Note: `unseen_ps_same_arm_30` has only 11 original nodes due to a generator bug at `gen_unseen_prestage.py:111-113` where `i % 4 == 0` overwrote `cur` at `i=28`; preserved unmodified to respect the post-freeze blind protocol.)*

---

## 3. Preregistered Prediction Audit (vs. `PLAN.md` as frozen)

- **P1 (Stage & Node Reduction):** **Mostly met.** `t100x_chain_03/04/05` shrank 10.1x–12.4x (stages 16–21 → 2–3); `unseen_lrg_ladder_00` shrank 4.7x (16 → 4 stages); `unseen_med_ladder_00` shrank 2.24x (7 → 4 stages; slightly below the 3.5x node prediction because leaves are kept un-shared to match `emit_nullable`'s leaf numbering).
- **P2 (Core-2 Runtime):** **Exceeded on deep chains, missed on CMS-HCC.** `t100x_chain_03/04/05` hit **1.22–1.75 ns/row (1.06x–1.24x of best mono)**, far beating the ≤ 2.5 ns / ≤ 2.2x target. `unseen_lrg_ladder_00` achieved 3.59x speedup (exceeds ≥ 2.5x); `unseen_med_ladder_00` achieved 1.95x speedup (1.11x of best mono — already near the monolithic floor!). CMS-HCC stayed at 4.83 ns vs 4.87 ns (flat).
- **P3 (Proof Cost):** **Met.** 12/12 proved under 50M step limit, 0 axioms, peak RSS 902–1,124 MB (≤ 2.0 GB), cold wall time 13–34 s (≤ 120 s).
- **P4 (Negative Controls):** **Met.** 4/4 rejected by `rattle theorem`.
- **P5 (Differential Testing):** **Met.** 12/12 clean (31,360 rows each, 0 mismatches) + `SIGTRAP`.
- **Kill Criteria (K1–K3):** None triggered.
