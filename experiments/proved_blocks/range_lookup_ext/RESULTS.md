# Study 4b Results — Extended Verified Range-Lookup Pass (Gapped Ranges + Non-Zero Constant ELSE)

**Branch:** `study/range-lookup-ext` (stacked on the single-stage CSE fix)  
**Frozen plan:** `experiments/proved_blocks/range_lookup_ext/PLAN.md` as frozen before the study ran  
**Post-freeze held-out seed:** `2026123111` (`unseen_rl_ext_cases.json`)  
**Verifier:** Released `rattle` binary (`sha256: f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`), unmodified, default 50M step limit, 0 axioms/admits/escapes.  
**Timing protocol:** `taskset -c 2`, 41 samples per run at `N=2048` and `N=8192`; all raw 41-sample arrays saved in `study4b_results.json` (original study) and `study4b_attribution_2x2.json` (follow-up ablation); all 95% CIs are 2,000-resample percentile bootstrap CIs over the saved raw samples.

---

## 1. Executive Summary (Conclusion-First)

Extending the verified range-lookup pass to **gapped ranges** (via `single_tree` + verified stage-level `opt_c`/`opt_r` CSE/DCE) and **non-zero constant `ELSE d_i`** (via `wrap32` constant-offset folding `D = wrap32(sum d_i)`, `delta_k = wrap32(D - d_k)`) proves end-to-end against byte-identical original specifications on **5/5** firing targets (1 primary gapped target + 4 post-freeze held-out shapes) in **13.0–18.4 s** cold and **928–1,022 MB** peak RSS, with **0** differential mismatches across **188,160** harness rows (`diff` + `diff-fast`), **6/6** `SIGTRAP` stack-guard checks, and **7,362** exhaustive Python boundary checks (every threshold `±1`, `INT32_MIN`/`INT32_MAX`, and NULL masks).

In the follow-up 2×2 ablation (Section 2.1), both the range-lookup pass and `opt_c+opt_r` contribute to the gapped-range speedup. At `N=8192` on core 4, RL-Ext with `opt_c+opt_r` is 1.52× (`tiered_pricing_14`) and 1.56× (`gapped_shipping_16`) faster than CSE-only PS with the same `opt_c+opt_r` enabled; the larger ratios against PS with this cleanup disabled combine both changes. On core 2, the corresponding values are 1.52× and 1.72×; the core-2 shipping value is noisy because PS(`opt_c=1`) measured 2.1371 ns [95% CI 1.9661–2.2003] (incremental speedup 95% CI 1.58×–1.77×), and the same core-2 comparison at `N=2048` gives 1.56×. On the two non-gapped non-zero-`ELSE` cases, the speedup comes from the range-lookup pass. The combined gapped result on `tiered_pricing_14` (**1.494×** vs `Best8(orig)`) **misses** the preregistered `≤ 1.35×` P1 target.

**Key empirical findings:**
1. **Gapped ranges — `single_tree + opt_c/opt_r` beats `gated_union`:** On `unseen_rl_tiered_pricing_14` (`N=8192`), enabling verified stage-level `opt_c + opt_r` on the single-tree lowering cuts runtime from Study 4's `1.596 ns` (`1.90×` vs `Best8(orig)`) to **`1.2527 ns`** (`[1.2377, 1.2536]`, **`1.494×` vs `Best8(orig)`**, **`0.987×` vs Staged Clang**, **`2.03×` vs CSE-only `prestage_simplify` with `RATTLE_STAGE_OPT_C=0`**, **`1.27×` vs Study 4 RL**). The `2.03×` combines the range-lookup pass and `opt_c+opt_r`; in the follow-up core-2 ablation, enabling `opt_c+opt_r` alone speeds up PS by 1.34×, RL-Ext alone speeds up PS (`opt_c=0`) by 1.59×, and the incremental speedup of RL-Ext over PS with `opt_c=1` is 1.52×. The reduction from Study 4's `1.90×` to `1.494×` is due to `opt_c+opt_r` on the single-tree lowering. By contrast, factoring `adj` out via a separate `in_union` predicate (`gated_union`) regresses to **`1.6586 ns`** (`1.978×` vs `Best8(orig)`) because evaluating `in_union` adds a second comparison tree over `c0`.
   - *Honest P1 check:* `1.494×` clears the `1.65×` kill criterion and improves Study 4 by `1.27×`, but **misses** the preregistered `≤ 1.35×` P1 target by `0.14×`.
2. **Non-zero constant `ELSE d_i`:** Works cleanly with exact NULL validity semantics and `wrap32` arithmetic. On the two non-gapped non-zero-`ELSE` held-out shapes, RL-Ext reaches **`0.980×`** (`unseen_rle_nonzero_else_mixed_14`, **beats `Best8(orig)`**) and **`1.037×`** (`unseen_rle_nonzero_else_2col_16`), speeding up over CSE-only `prestage_simplify` (`opt_c=0`) by **`3.14×`** and **`2.60×`** and beating Staged Clang by **`0.747×`** and **`0.849×`**. On the combined gapped + non-zero-`ELSE` shape (`unseen_rle_gapped_credit_12_nz`), RL-Ext reaches **`1.342×`** vs `Best8(orig)` (**`2.41×`** vs PS `opt_c=0`, **`0.994×`** vs Staged Clang). In the follow-up ablation against PS with `opt_c=1`, the incremental speedups are 3.13×, 2.61× and 1.70×, respectively.
3. **Algorithmic vs opt_c+opt_r codegen attribution:** A 2×2 ablation ({PS, RL-Ext} × {opt_c=0, opt_c=1}) shows that on gapped shapes, opt_c+opt_r alone speeds up PS by 1.34×–1.39× and speeds up RL-Ext by 1.24×–1.37× (shrinking vs Best8(rew) from 1.77×–1.93× down to 1.40×–1.53×), so the incremental speedup of RL-Ext over PS(opt_c=1) is 1.52× on tiered_pricing_14 and 1.57× on gapped_shipping_16 (versus 2.03× and 2.15× against PS(opt_c=0)). On non-gapped nonzero_else_mixed_14, opt_c+opt_r has ~0% effect (1.00× on PS, 1.005× on RL-Ext, 1.514× vs Best8(rew) with or without opt_c), so the entire 3.14× speedup comes from the range-lookup pass.
   - *Measurement sources:* Item 3 uses the independent reviewer's core-4 measurements at `N=8192` (together with the original study's ratios against `PS(opt_c=0)`). The follow-up core-2 ablation in Section 2.1 shows the same qualitative split, with somewhat different ratios; on `tiered_pricing_14` and `gapped_shipping_16`, `opt_c+opt_r` alone speeds up PS by 1.34× and 1.25×, and RL-Ext over `PS(opt_c=1)` is 1.52× and 1.72×. The shipping PS(`opt_c=1`) measurement at `N=8192` had a wide spread (95% CI [1.9661, 2.2003] ns).
4. **Firing selectivity & soundness controls:** The pass fires on **`11/11` (100%)** realistic SQL bucketed-sum shapes, **`0/5` (0%)** realistic non-bucketed SQL shapes, **`2/76` (2.6%)** synthetic shapes (`t100x_chain_03`, `unseen_lrg_ladder_00`), and **`0/4` (0%)** negative non-firing controls (including **`0/3`** post-freeze controls for `ELSE col`, `ELSE nullable expr`, and overlapping gapped ranges). All **`5/5`** soundness negative controls fire and are rejected at `rattle theorem`.

---

## 2. Primary Gapped Target Ablation (`unseen_rl_tiered_pricing_14`)

All runs on `taskset -c 2`, 41 samples, bootstrap 95% CIs. Study 4 RL baseline: `1.596 ns` (`1.90×` vs `Best8(orig)`). CSE-only `prestage_simplify` baseline (from Part 1 `fix/prestage-single-stage`): `2.5427 ns` at `N=8192`, `2.5438 ns` at `N=2048`. The original CSE-only `prestage_simplify` baseline uses `RATTLE_STAGE_OPT_C=0`, so `vs CSE-only PS` for the `opt_c+opt_r` rows combines both changes; Section 2.1 separates them.

| Variant | Cold Proof (s) | Peak RSS (MB) | N | RL-Ext ns [95% CI] | Best8(orig) ns | vs Best8(orig) | vs Best8(rew)† | vs Staged Clang | vs CSE-only PS (original, `opt_c=0`) | vs Study 4 RL |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `single_tree` (`opt_c+opt_r`) | 17.79 | 979.9 | 8192 | **1.2527** [1.2377, 1.2536] | 0.8385 | **1.494×** | 1.414× (1.508×) | **0.987×** | **2.03×** | **1.27×** |
| `single_tree` (`opt_c+opt_r`) | 17.79 | 979.9 | 2048 | **1.2596** [1.2470, 1.2609] | 0.8370 | **1.505×** | 1.426× | **0.996×** | **2.02×** | — |
| `gated_union` (`opt_c+opt_r`) | 18.44 | 1021.6 | 8192 | 1.6586 [1.6214, 1.6602] | 0.8386 | 1.978× | 1.480× (1.576×) | 1.336× | 1.53× | 0.96× |
| `gated_union` (`opt_c+opt_r`) | 18.44 | 1021.6 | 2048 | 1.6639 [1.6245, 1.6666] | 0.8371 | 1.988× | 1.461× | 1.311× | 1.53× | — |
| CSE-only PS (`opt_c=1`, follow-up) | 26.25 | 1092.2 | 8192 | 1.9032 [1.9014, 1.9302] | 0.8395 | 2.267× | 2.136× (2.265×) | 1.492× | 1.34× | — |
| CSE-only PS (`opt_c=1`, follow-up) | 26.25 | 1092.2 | 2048 | 1.9024 [1.8632, 1.9064] | 0.8371 | 2.273× | 2.177× | 1.499× | 1.32× | — |
| `single_tree` RL-Ext (`opt_c=0`, follow-up) | 20.42 | 1063.3 | 8192 | 1.6015 [1.6001, 1.6355] | 0.8389 | 1.909× | 1.798× (1.862×) | 1.255× | 1.59× | — |
| `single_tree` RL-Ext (`opt_c=0`, follow-up) | 20.42 | 1063.3 | 2048 | 1.6048 [1.5620, 1.6056] | 0.8371 | 1.917× | 1.812× | 1.264× | 1.57× | — |

† First figure is the paired same-process ratio `rattle_ns(rew_run) / Best8(rew)` (`1.1744 / 0.8308 = 1.414×` for `single_tree`; `1.5581 / 1.0525 = 1.480×` for `gated_union`); parenthetical figure at `N=8192` uses `rattle_ns(orig_run) / Best8(rew)`. On `tiered_pricing_14`, the 6.2% gap between `orig_run` (1.2527 ns) and `rew_run` (1.1744 ns) is run-to-run variance on the same binary. Both `single_tree` and `gated_union` pass 31,360 harness diff rows (0 mismatches), `SIGTRAP=True`, and 1,206/1,206 boundary checks.

**Why `single_tree + opt_c/opt_r` wins over `gated_union`:** In Study 4, `ImprovedOptC` hardcoded `cse_elig = set()` and omitted `opt_r`, causing the shared compound adjustment `adj = if (c2 > 0) then (c3 + 5) else c3` to be recomputed across 8 range leaves (219 IR steps, 10 `vpcmpgtd` ops). Enabling `OptC`'s verified `opt_c + opt_r` deduplicates `adj` inside the single comparison tree (161 IR steps, 3 `vpcmpgtd` ops, `c_hits=7`, `r_drop=1`, `cse_v=True`) without paying for a second comparison tree to compute `in_union`.

### 2.1 Follow-Up 2×2 Attribution Ablation (Core 2)

This post-study ablation was run after the original results to separate the range-lookup pass from stage-level `opt_c+opt_r`; it does not change the preregistered scorecard. All 20 binaries (5 firing cases × 4 variants) were built with fresh caches and checked with released `rattle` verdicts against byte-identical original specifications. All 20 passed 627,200 harness differential rows in total (0 mismatches; any mismatch aborts the harness) and `SIGTRAP`.

Timing used `taskset -c 2`, 41 samples per run at `N=2048` and `N=8192`, after all builds finished. Raw samples are saved in `study4b_attribution_2x2.json`; `run_attribution_2x2.py` reproduces the run. All RL-Ext variants here use `single_tree`. Times are `bench_orig` medians; speedup ratios use those medians from this same follow-up run. These 95% CIs reflect samples within a single benchmark process. The separate `bench_rew` runs of the same binaries give different incremental speedups (core 2: 1.90× for `gapped_shipping_16` at both sizes; 1.38× and 1.58× for `tiered_pricing_14` at `N=8192` and `N=2048`), so the reported intervals understate run-to-run variation on core 2.

**`N=8192`**

| Case | PS `opt_c=0` ns [95% CI] | PS `opt_c=1` ns [95% CI] | RL-Ext `opt_c=0` ns [95% CI] | RL-Ext `opt_c=1` ns [95% CI] | `opt_c` speedup on PS | `opt_c` speedup on RL-Ext | RL-Ext speedup, `opt_c=0` | RL-Ext speedup, `opt_c=1` | RL-Ext `opt_c=1` vs PS `opt_c=0` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `unseen_rl_tiered_pricing_14` | 2.5457 [2.5040, 2.5578] | 1.9032 [1.9014, 1.9302] | 1.6015 [1.6001, 1.6355] | 1.2539 [1.2521, 1.2549] | 1.34× | 1.28× | 1.59× | 1.52× | 2.03× |
| `unseen_rle_gapped_shipping_16` | 2.6634 [2.6194, 2.7036] | 2.1371 [1.9661, 2.2003] | 1.5415 [1.5265, 1.5583] | 1.2458 [1.2080, 1.2467] | 1.25× | 1.24× | 1.73× | 1.72× | 2.14× |
| `unseen_rle_gapped_credit_12_nz` | 2.1432 [2.1342, 2.2621] | 1.5952 [1.5830, 1.6369] | 1.0716 [1.0712, 1.0725] | 0.9374 [0.9324, 0.9552] | 1.34× | 1.14× | 2.00× | 1.70× | 2.29× |
| `unseen_rle_nonzero_else_mixed_14` | 1.8952 [1.8944, 1.9027] | 1.8950 [1.8946, 1.8957] | 0.6044 [0.6039, 0.6068] | 0.6053 [0.6049, 0.6075] | 1.00× | 1.00× | 3.14× | 3.13× | 3.13× |
| `unseen_rle_nonzero_else_2col_16` | 1.8919 [1.8909, 1.8936] | 1.8907 [1.8636, 1.8916] | 0.7256 [0.7255, 0.7257] | 0.7252 [0.7250, 0.7253] | 1.00× | 1.00× | 2.61× | 2.61× | 2.61× |

**`N=2048`**

| Case | PS `opt_c=0` ns [95% CI] | PS `opt_c=1` ns [95% CI] | RL-Ext `opt_c=0` ns [95% CI] | RL-Ext `opt_c=1` ns [95% CI] | `opt_c` speedup on PS | `opt_c` speedup on RL-Ext | RL-Ext speedup, `opt_c=0` | RL-Ext speedup, `opt_c=1` | RL-Ext `opt_c=1` vs PS `opt_c=0` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `unseen_rl_tiered_pricing_14` | 2.5151 [2.4935, 2.5471] | 1.9024 [1.8632, 1.9064] | 1.6048 [1.5620, 1.6056] | 1.2785 [1.2644, 1.3174] | 1.32× | 1.26× | 1.57× | 1.49× | 1.97× |
| `unseen_rle_gapped_shipping_16` | 2.7107 [2.6858, 2.7551] | 1.9568 [1.9558, 1.9768] | 1.5706 [1.5448, 1.5833] | 1.2519 [1.2190, 1.2549] | 1.39× | 1.25× | 1.73× | 1.56× | 2.17× |
| `unseen_rle_gapped_credit_12_nz` | 2.1389 [2.1380, 2.1450] | 1.5845 [1.5839, 1.5850] | 1.0776 [1.0767, 1.0782] | 0.9429 [0.9395, 0.9513] | 1.35× | 1.14× | 1.98× | 1.68× | 2.27× |
| `unseen_rle_nonzero_else_mixed_14` | 1.9010 [1.8987, 1.9199] | 1.9054 [1.9046, 1.9093] | 0.6116 [0.6116, 0.6118] | 0.6116 [0.6116, 0.6117] | 1.00× | 1.00× | 3.11× | 3.12× | 3.11× |
| `unseen_rle_nonzero_else_2col_16` | 1.8937 [1.8931, 1.8948] | 1.8931 [1.8624, 1.8938] | 0.7330 [0.7329, 0.7333] | 0.7324 [0.7323, 0.7326] | 1.00× | 1.00× | 2.58× | 2.58× | 2.59× |

**Gap vs `Best8(rew)` at `N=8192` (paired `bench_rew` ratio)**

| Case | RL-Ext `opt_c=0` vs `Best8(rew)` | RL-Ext `opt_c=1` vs `Best8(rew)` |
|---|---:|---:|
| `unseen_rl_tiered_pricing_14` | 1.798× | 1.373× |
| `unseen_rle_gapped_shipping_16` | 1.886× | 1.538× |
| `unseen_rle_gapped_credit_12_nz` | 1.895× | 1.555× |
| `unseen_rle_nonzero_else_mixed_14` | 1.563× | 1.563× |
| `unseen_rle_nonzero_else_2col_16` | 1.587× | 1.577× |

On `tiered_pricing_14`, the follow-up RL-Ext(`opt_c=1`) `bench_rew` run measured `Best8(rew)` at 0.9501 ns (0.8308 ns in the original study), which lowers its ratio to 1.373×.

On `gapped_shipping_16` at `N=8192`, PS(`opt_c=1`) measured 2.1371 ns [1.9661, 2.2003], slower than the same variant at `N=2048` (1.9568 ns) and than the reviewer's core-4 measurement (1.9496 ns); this makes the core-2 incremental RL-Ext speedup of 1.72× larger than the reviewer's 1.57×. The observation is retained as measured. On `gapped_credit_12_nz` at `N=8192`, the new RL-Ext(`opt_c=1`) binary measured 0.9374 ns, compared with 0.8841 ns in the original study; its paired ratio to `Best8(orig)` remained 1.342×.

**Independent reviewer's core-4 measurements (`N=8192`, not measured in the core-2 run above):**

| Case | PS `opt_c=0` ns | PS `opt_c=1` ns | RL-Ext `opt_c=0` ns | RL-Ext `opt_c=1` ns |
|---|---:|---:|---:|---:|
| `unseen_rl_tiered_pricing_14` | 2.540 | 1.900 | 1.714 | 1.253 |
| `unseen_rle_gapped_shipping_16` | 2.704 | 1.950 | 1.540 | 1.246 |
| `unseen_rle_nonzero_else_mixed_14` | 1.893 | 1.894 | 0.607 | 0.604 |

---

## 3. Post-Freeze Held-Out Evaluation (Seed `2026123111`, `single_tree + opt_c/opt_r`)

All 4 firing shapes proved cold end-to-end with `verdict=True`, `spec_identical=True`, 0 axioms, 31,360 harness diff rows (0 mismatches), `SIGTRAP=True`, and 0 mismatches across 1,134–1,386 exhaustive boundary checks each.

### 3.1 Proof Cost & Verification

| Case | Kind | Orig Nodes | Cold Proof (s) | Peak RSS (MB) | Harness Diff Rows | Boundary Checks | Spec Identical |
|---|---|---:|---:|---:|---:|---:|:---:|
| `unseen_rle_gapped_shipping_16` | gapped (16 ranges, 6 gaps, `ELSE 0`) | 239 | 17.11 | 982.7 | 31,360 (0 err, SIGTRAP) | 1,386 (0 err) | Yes |
| `unseen_rle_gapped_credit_12_nz` | gapped + non-zero `ELSE 3` (`D=36`) | 179 | 15.81 | 949.3 | 31,360 (0 err, SIGTRAP) | 1,224 (0 err) | Yes |
| `unseen_rle_nonzero_else_mixed_14` | mixed `±d_i` non-zero `ELSE` (`D=55`) | 167 | 13.02 | 927.9 | 31,360 (0 err, SIGTRAP) | 1,134 (0 err) | Yes |
| `unseen_rle_nonzero_else_2col_16` | 2-col non-zero `ELSE 5` & `ELSE -2` | 153 | 13.74 | 941.6 | 31,360 (0 err, SIGTRAP) | 1,206 (0 err) | Yes |

### 3.2 Core-2 Timing at `N=8192` (41 Samples, Bootstrap 95% CIs)

RL-Ext in this table uses `RATTLE_STAGE_OPT_C=1`; CSE-only PS uses `RATTLE_STAGE_OPT_C=0`, so on the gapped cases these speedups combine the range-lookup pass and `opt_c+opt_r`. In the separate follow-up ablation (Section 2.1), the incremental RL-Ext speedups over PS with `RATTLE_STAGE_OPT_C=1` at the same `N` are 1.72× (`gapped_shipping_16`, noisy; 95% CI of the speedup 1.58×–1.77×, versus 1.56× on core 4 and at N=2048), 1.70× (`gapped_credit_12_nz`), 3.13× (`nonzero_else_mixed_14`), 2.61× (`nonzero_else_2col_16`).

| Case | RL-Ext ns [95% CI] | CSE-only PS (`opt_c=0`) ns [95% CI] | Speedup vs PS (`opt_c=0`) | Best8(orig) ns | vs Best8(orig) | Best8(rew) ns | vs Best8(rew)† | Staged Clang ns | vs Staged Clang |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `unseen_rle_gapped_shipping_16` | **1.2456** [1.2078, 1.2465] | 2.6735 [2.6190, 2.7047] | **2.15×** | 0.8741 | **1.425×** | 0.7617 | 1.536× (1.635×) | 1.1491 | 1.084× |
| `unseen_rle_gapped_credit_12_nz` | **0.8841** [0.8837, 0.8844] | 2.1346 [2.1337, 2.1365] | **2.41×** | 0.6589 | **1.342×** | 0.5374 | 1.552× (1.645×) | 0.8892 | **0.994×** |
| `unseen_rle_nonzero_else_mixed_14` | **0.6037** [0.6037, 0.6038] | 1.8934 [1.8928, 1.8950] | **3.14×** | 0.6163 | **0.980×** | 0.3738 | 1.514× (1.615×) | 0.8080 | **0.747×** |
| `unseen_rle_nonzero_else_2col_16` | **0.7255** [0.7254, 0.7256] | 1.8895 [1.8671, 1.8900] | **2.60×** | 0.6997 | **1.037×** | 0.4287 | 1.585× (1.692×) | 0.8545 | **0.849×** |

### 3.3 Core-2 Timing at `N=2048` (41 Samples, Bootstrap 95% CIs)

RL-Ext in this table uses `RATTLE_STAGE_OPT_C=1`; CSE-only PS uses `RATTLE_STAGE_OPT_C=0`, so on the gapped cases these speedups combine the range-lookup pass and `opt_c+opt_r`. In the separate follow-up ablation (Section 2.1), the incremental RL-Ext speedups over PS with `RATTLE_STAGE_OPT_C=1` at the same `N` are 1.56× (`gapped_shipping_16`), 1.68× (`gapped_credit_12_nz`), 3.12× (`nonzero_else_mixed_14`), 2.58× (`nonzero_else_2col_16`).

| Case | RL-Ext ns [95% CI] | CSE-only PS (`opt_c=0`) ns [95% CI] | Speedup vs PS (`opt_c=0`) | Best8(orig) ns | vs Best8(orig) | Best8(rew) ns | vs Best8(rew)† | Staged Clang ns | vs Staged Clang |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `unseen_rle_gapped_shipping_16` | **1.2518** [1.2236, 1.2520] | 2.6677 [2.6290, 2.7094] | **2.13×** | 0.8719 | **1.436×** | 0.7602 | 1.544× | 1.1768 | 1.064× |
| `unseen_rle_gapped_credit_12_nz` | **0.8908** [0.8904, 0.8918] | 2.1380 [2.1377, 2.1390] | **2.40×** | 0.6580 | **1.354×** | 0.5460 | 1.577× | 0.8816 | 1.010× |
| `unseen_rle_nonzero_else_mixed_14` | **0.6117** [0.6116, 0.6120] | 1.8992 [1.8985, 1.9002] | **3.11×** | 0.6153 | **0.994×** | 0.3525 | 1.626× | 0.8054 | **0.759×** |
| `unseen_rle_nonzero_else_2col_16` | **0.7327** [0.7323, 0.7329] | 1.8932 [1.8732, 1.8938] | **2.58×** | 0.6987 | **1.049×** | 0.4281 | 1.606× | 0.8494 | **0.863×** |

† Paired same-run ratio `rattle_ns(rew_run) / Best8(rew)`; parenthetical values at `N=8192` show `rattle_ns(orig_run) / Best8(rew)`.

---

## 4. Firing-Rate Audit (Realistic vs Synthetic vs Controls)

| Suite | Fired / Total | Rate | Notes |
|---|---:|---:|---|
| Realistic SQL bucketed sums (Study 4 + Study 4b + `ctrl_else_nonzero_10`) | **11 / 11** | **100.0%** | Includes CMS-HCC, `buckets_16`, Study 4's 4 firing + `ctrl_else_nonzero_10` (valid `ELSE 5`), and all 4 Study 4b firing shapes |
| Realistic SQL non-bucketed (`cms_hcc_factored`, `12when_cont`, `tpch_tiers`, `tpcds_matrix`, `range_sum`) | **0 / 5** | **0.0%** | No false positives |
| Synthetic suites (`case_split` + `prestage_simplify`, excl. `real_*` & `buckets_16`) | **2 / 76** | **2.6%** | Fires only on `t100x_chain_03` and `unseen_lrg_ladder_00` (both contain valid disjoint constant-ELSE range terms) |
| Negative non-firing controls (Study 4 overlap + Study 4b's 3 post-freeze controls) | **0 / 4** | **0.0%** | `unseen_rle_ctrl_else_col_10`, `unseen_rle_ctrl_else_nullable_expr_10`, `unseen_rle_ctrl_overlap_gapped_10`, `unseen_rl_ctrl_overlap_10` all rejected |

---

## 5. Soundness Negative Controls (5 / 5 Rejected at `rattle theorem`)

Every mutation fires (`mut_fired=True`) and fails verification at `rattle theorem` (`rejected=True`). `run_study4b.py` raises `SystemExit` if `not all_rejected`.

| Control | Base Case | Mode | Fired | Rejected at `theorem` | Verifier Diagnostic (excerpt) |
|---|---|---|:---:|:---:|---|
| `neg_wrong_gap_boundary` | `unseen_rl_tiered_pricing_14` | `gated_union` | Yes | **Yes** | `grind` found no proof (gap shifted by +1) |
| `neg_wrong_offset_d` | `unseen_rle_gapped_credit_12_nz` | `single_tree` | Yes | **Yes** | `grind` counterexample (wrong constant offset `D+1`) |
| `neg_else_null_forced_to_d` | `unseen_rle_ctrl_else_col_10` | `single_tree` | Yes | **Yes** | `grind` found no proof (nullable `ELSE col` forced to constant) |
| `neg_overlap_after_gap_merge` | `unseen_rle_ctrl_overlap_gapped_10` | `single_tree` | Yes | **Yes** | `grind` found no proof (overlapping ranges bypassed) |
| `neg_int32_edge` | `unseen_rle_nonzero_else_2col_16` | `single_tree` | Yes | **Yes** | `grind` found no proof (`INT32_MAX` bound dropped) |

---

## 6. Preregistered Predictions (P1–P5) & Kill Criteria Scorecard

| Criterion (as frozen in `PLAN.md`) | Target | Observed | Outcome |
|---|---|---|---|
| **P1** (Gapped target `tiered_pricing_14`) | `≤ 1.35×` vs `Best8(orig)` (kill: `> 1.65×`) | **`1.494×`** (`single_tree + opt_c/opt_r`); `gated_union` was `1.978×` | **Missed P1 target** (cleared `1.65×` kill criterion; `1.27×` faster than Study 4's `1.90×`) |
| **P2** (Non-zero constant `ELSE d_i`) | `≤ 1.20×` vs `Best8(orig)`, `≥ 1.8×` vs PS | **`0.980×`** & **`1.037×`** (non-gapped); **`1.342×`** (gapped+nz); **`2.41×–3.14×`** vs PS (`opt_c=0`, as measured in the original study) | **Met** on non-gapped non-zero-`ELSE` shapes; `1.342×` on combined gapped+nz |
| **P3** (Proof & memory budget) | `≤ 45 s` cold, `≤ 1.8 GB` RSS, `spec_identical=True` | **13.0–18.4 s** cold, **928–1,022 MB** RSS, 100% `spec_identical` | **Met** |
| **P4** (Negative controls) | `5/5` rejected at `rattle theorem`, `0/3` non-firing controls fire | **`5/5` rejected**, **`0/3` non-firing** | **Met** |
| **P5** (Firing selectivity) | `100%` bucketed SQL, `0%` non-bucketed SQL, low synthetic | **`11/11` (100%)**, **`0/5` (0%)**, **`2/76` (2.6%)** synthetic | **Met** |

The P2 speedup criterion (`≥ 1.8×` vs PS) was evaluated in the original study against CSE-only PS with `RATTLE_STAGE_OPT_C=0`. Against PS(`opt_c=1`) in the follow-up core-2 ablation at `N=8192`, the two non-gapped non-zero-`ELSE` cases still reach 3.13× and 2.61×; the combined gapped + non-zero-`ELSE` case reaches 1.70×.

---

## 7. Limitations & Reproducibility

- **Remaining codegen gap (`1.41×–1.59×` vs `Best8(rew)`):** Released Rattle lacks `vpermd`/`vpgatherdd` and relies on compare-and-blend trees. Closing that remaining gap would require extending Rattle's ISA/verifier, which is intentionally out of scope here.
- **`ELSE` scope:** Only constant `ELSE d_i` is supported; `ELSE col` and nullable `ELSE expr` remain non-firing by design (and attempting to force them is rejected at `theorem`).
- **Proof-emitter completeness:** `emit_range_proof_ext.py` fails to produce an accepted proof for some synthetic 2-term gapped non-zero-`ELSE` cases: constant branches can emit `rw hbf refl` on `true ≡ true`, and a column-branch gap can miss an unfolding list. Rattle rejects these cleanly at `rattle theorem`, so there is no soundness impact, and no benchmarked case is affected.
- **Reproduce:** `export RATTLE_BIN=/path/to/rattle && export BLOCKS_CACHE=$BLOCKS_CACHE && python3 experiments/proved_blocks/range_lookup_ext/run_study4b.py`. Raw 41-sample arrays are saved in `experiments/proved_blocks/range_lookup_ext/study4b_results.json`. The follow-up ablation is reproduced with `python3 experiments/proved_blocks/range_lookup_ext/run_attribution_2x2.py`, which writes `study4b_attribution_2x2.json`.
