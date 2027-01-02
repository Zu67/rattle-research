# Study 4 Results — Verified Range-Lookup & Bucket-Dispatch Pass

**Branch:** `study/range-lookup`
**Plan freeze:** the frozen `PLAN.md` in this folder | **Post-freeze held-out seed:** `2026123107`
**Verifier:** Released `rattle` (`sha256: f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`, default 50M step limit, 0 axioms/admits/escapes, `BLOCKS_CACHE=$BLOCKS_CACHE`)
**Timing:** `taskset -c 2`, 41 samples at `N=2048` and `N=8192`, approximate 95% CIs computed from IQRs (`± 1.96 × 1.2533 × (IQR / 1.349) / sqrt(41)`); raw 41-sample arrays were not saved in `study4_results.json` (two `N=2048` entries have zero-width intervals because their IQR is `0.0000`). Follow-up runs save raw samples for percentile bootstrap CIs.

---

## 1. Conclusion First

A verified, proof-producing range-lookup / bucket-dispatch pass closes the **3.18×** runtime gap on `real_cms_hcc_30when_fuller` down to **1.10×** vs best-of-8 original-expression monolithic C experts (**1.667 ns/row** vs **1.518 ns/row**, a **2.97×** speedup over prestage-only Rattle at **4.946 ns/row**, and **1.19× faster** than staged Clang at **1.988 ns/row**), and closes `unseen_ps_buckets_16` from **3.62×** down to **1.22×** (**0.940 ns/row** vs **0.772 ns/row**, a **3.00×** speedup over prestage-only Rattle at **2.824 ns/row**, and **1.29× faster** than staged Clang at **1.217 ns/row**).

For apples-to-apples fairness, when monolithic C experts are compiled from the **same rewritten expression**, Clang also speeds up (~1.9–2.0×), leaving an apples-to-apples codegen ratio of **2.09×** on `real_cms_hcc_30when_fuller` (`1.667` vs `0.798 ns/row`) and **2.10×** on `unseen_ps_buckets_16` (`0.940` vs `0.448 ns/row`) — matching the baseline single-stage codegen ratio on the already-factored `real_cms_hcc_30when_factored` (**2.16×**). Thus on contiguous disjoint range sums the pass eliminates the multi-stage/linear-scan algorithmic penalty, leaving Rattle's baseline single-stage AVX-512 codegen gap vs Clang (~2.0–2.2× apples-to-apples).

### Proved (Mechanically Verified via Released `rattle verdict`)
- **8/8** compiled targets and held-out expressions (6 firing bucketed-sum expressions + 2 already-factored CMS-HCC variants) proved end-to-end **cold** against **byte-identical unmodified original whole-expression `specs.antt`** (`spec_identical=True`, `run_rc=0`, default 50M step limit, 0 axioms/admits/escapes).
- **Soundness negative controls (5/5 rejected at `rattle theorem`):** `neg_overlapping_range`, `neg_wrong_table_entry`, `neg_off_by_one_boundary`, `neg_null_mishandling`, and `neg_wrong_else` all fired and were rejected by released `rattle` during equivalence proof checking in `kernel/proofs.antt`.
- **Non-firing controls (3/3 untouched):** `unseen_rl_ctrl_overlap_10`, `unseen_rl_ctrl_else_null_10`, and `unseen_rl_ctrl_else_nonzero_10` all had **0** groups rewritten (`rl_fired=False`).

### Tested (Measured Empirically)
- **Differential verification:** 8/8 extracted ELFs passed `diff` + `diff-fast` (**31,360 rows each**, **250,880 rows total**, **0 mismatches** against the independent C reference compiled from the **original** expression) and triggered `SIGTRAP` under `diff-stack-trap`.
- **Primary targets (`N=8192`, Core 2, 41 samples):**
  - `real_cms_hcc_30when_fuller`: **4 → 1 stage** (0 scratch slots), **2.97×** faster than prestage-only Rattle (`1.667` vs `4.946 ns/row`), **1.10×** vs Best8(orig), **2.09×** vs Best8(rew), **0.84×** vs Staged Clang (`1.988 ns/row`).
  - `unseen_ps_buckets_16`: **2 → 1 stage** (0 scratch slots), **3.00×** faster than prestage-only Rattle (`0.940` vs `2.824 ns/row`), **1.22×** vs Best8(orig), **2.10×** vs Best8(rew), **0.77×** vs Staged Clang (`1.217 ns/row`).
- **Post-freeze held-out suite (seed `2026123107`, `N=8192`):** All 4 realistic bucketed-sum shapes fired, collapsed to **1 stage**, proved cold in **12.2–18.5 s** (`928–1,071 MB` RSS), and sped up **1.92×–3.76×** over the no-range-lookup baseline (including **0.95×** vs original-expr Clang on `unseen_rl_tax_brackets_10`, and **2.82×** on the two-column `unseen_rl_age_income_2col`).
- **Firing-rate audit:** Fires on **6/6 (100.0%)** realistic SQL bucketed-sum shapes, **0/5 (0.0%)** non-bucketed SQL shapes (factored CMS-HCC, TPC-H tiers, TPC-DS matrix, range_sum), **0/80 (0.0%)** synthetic benchmark shapes (`case_split` + `prestage_simplify`), and **0/3 (0.0%)** negative controls.

### Uncertain / Open Risks
- **Gapped (non-contiguous) ranges:** On `unseen_rl_tiered_pricing_14` (explicit gaps on ~half of boundaries), gaps break contiguous runs so fewer common `+ adj` terms factor out; speedup is smaller (**1.92×** at `N=8192`, **1.60×** at `N=2048`) and ratio vs Best8(orig) is **1.90×** (vs **0.95–1.24×** on contiguous tables). A future pass could factor `adj` across gapped runs by gating `adj` with a single in-union predicate.
- **No `vpermd`/`vpermi2d` in released Rattle:** Released Rattle's `CaseBlocks` (`RattleAssembly.Mnemonics`) does not model `vpermd`/`vpermi2d`/`vpgatherdd`, so dispatch lowers to balanced `O(log k)` `vpcmpltd`+`vpblendmd` trees. For very large constant tables (`k > 32`), permute/gather lowering in the assembly model could close the remaining ~2.1× apples-to-apples codegen gap vs Clang.
- **Baseline fallback on `K<4` held-out cases:** On `unseen_rl_tax_brackets_10`, `unseen_rl_age_income_2col`, and `unseen_rl_tiered_pricing_14`, the no-range-lookup `prestage_simplify` baseline hit a pre-existing `simp_k` CSE-object-sharing error on single-stage/low-`K` expressions, so those three rows compare against unmodified `wide_unsimp` (labeled explicitly in Section 3). (Because `wide_unsimp` lacks CSE, those three baseline speedups are upper bounds relative to a CSE-only baseline; ratios vs Best8(orig) and Best8(rew) are unaffected.)
  - **Post-fix CSE-only (`prestage_simplify`) baseline measurements** (with raw 41-sample arrays saved in `prestage_cse_baseline_fix.json`, percentile bootstrap 95% CIs, all 3 proved cold E2E against byte-identical original specs with 31,360 diff rows / 0 mismatches / `SIGTRAP`):
    - `unseen_rl_tax_brackets_10`: `1.6741` ns/row `[1.6712, 1.7202]` at `N=8192` (**3.76×** RL speedup) and `1.6759` ns/row `[1.6738, 1.6784]` at `N=2048` (**3.71×** RL speedup).
    - `unseen_rl_age_income_2col`: `2.7606` ns/row `[2.7042, 2.7618]` at `N=8192` (**2.87×** RL speedup) and `2.7629` ns/row `[2.6851, 2.7644]` at `N=2048` (**2.85×** RL speedup).
    - `unseen_rl_tiered_pricing_14`: `2.5427` ns/row `[2.5220, 2.5449]` at `N=8192` (**1.59×** RL speedup, down from the `1.92×` `wide_unsimp` upper bound) and `2.5438` ns/row `[2.5208, 2.5472]` at `N=2048` (**1.59×** RL speedup).
- **Zero-else restriction:** The pass requires `ELSE const(0)` (sound for Spark/Arrow NULL semantics, where `ELSE NULL` or `ELSE col` behaves completely differently). Non-zero constant `ELSE d` could be added later via constant-offset adjustment.

---

## 2. Preregistered Predictions vs Outcomes (`PLAN.md` as frozen)

| ID | Preregistered Prediction | Measured Outcome | Verdict |
|---|---|---|---|
| **P1 (End-to-End Soundness)** | All firing targets + held-out cases prove cold E2E against byte-identical original `specs.antt`, 0 diff mismatches, `SIGTRAP` clean | **8/8** proved cold E2E (`spec_identical=True`, `run_rc=0`), **31,360** diff rows each (**0 mismatches**), **8/8** `SIGTRAP` | **Met** |
| **P2 (CMS-HCC & Buckets Speedup)** | `>= 2.0×` speedup vs prestage-only Rattle and ratio vs Best8(orig) `< 1.75×` on `real_cms_hcc_30when_fuller` & `unseen_ps_buckets_16` | `real_cms_hcc_30when_fuller`: **2.97×** (`N=8192`) / **2.88×** (`N=2048`), **1.10×** vs Best8(orig); `unseen_ps_buckets_16`: **3.00×** / **2.99×**, **1.22×** vs Best8(orig) *(2.09×–2.10× vs Best8(rew))* | **Met** |
| **P3 (Held-Out Generalization)** | 4/4 realistic held-out shapes fire, prove cold, beat baseline `>= 1.5×`; 3/3 non-firing controls have 0 groups rewritten | 4/4 fired & proved cold, speedups **1.92×–3.76×** (`N=8192`) / **1.60×–3.70×** (`N=2048`); **0/3** non-firing controls fired | **Met** |
| **P4 (Proof Cost)** | Cold proof time `<= 60 s` and peak RSS `<= 2.0 GB` for all targets and held-out cases | Cold wall **11.3–18.5 s** (warm **4.7–6.4 s**), peak RSS **915–1,071 MB** (`<= 1.05 GB`) | **Met** |
| **P5 (Negative Controls)** | 5/5 soundness negative controls rejected at `rattle theorem` | **5/5** fired and rejected at `rattle theorem` | **Met** |

---

## 3. Complete Proof, Runtime & Fairness Results (`study4_results.json`)

### 3.1 Proof Time, Memory & Stage Reduction (Cold vs Warm Labeled Separately)

| Group | Case | Fired | Orig → RL Nodes | Stages (Baseline → RL) | Cold Wall (s) | Warm Wall (s) | Peak RSS (MB) | Spec ID | Diff (31,360r) |
|---|---|---|---:|---|---:|---:|---:|---|---|
| Target | `real_cms_hcc_30when_fuller` | Yes (2 grp, 29 terms, 3 fact.) | 435 → 125 | 4 → **1** | **18.50** *(PS: 32.11)* | 6.42 | 1,043.0 | Yes | 0 err, SIGTRAP |
| Target | `unseen_ps_buckets_16` | Yes (1 grp, 16 terms, 1 fact.) | 247 → 67 | 2 → **1** | **14.07** *(PS: 22.24)* | 5.34 | 951.3 | Yes | 0 err, SIGTRAP |
| Target (ctrl) | `real_cms_hcc_30when_factored` | No | 94 → 94 | 1 → 1 | **14.02** | 4.81 | 932.2 | Yes | 0 err, SIGTRAP |
| Target (ctrl) | `real_cms_hcc_12when_cont` | No | 37 → 37 | 1 → 1 | **11.32** | 4.72 | 914.5 | Yes | 0 err, SIGTRAP |
| Held-out | `unseen_rl_risk_score_20` | Yes (1 grp, 20 terms, 1 fact.) | 307 → 79 | 3 → **1** | **15.67** *(PS: 21.61)* | 5.98 | 963.6 | Yes | 0 err, SIGTRAP |
| Held-out | `unseen_rl_tax_brackets_10` | Yes (1 grp, 10 terms, 1 fact.) | 149 → 41 | 1 → **1** | **12.24** *(W: 19.78)* | 4.82 | 927.9 | Yes | 0 err, SIGTRAP |
| Held-out | `unseen_rl_age_income_2col` | Yes (2 grp, 16 terms, 2 fact.) | 207 → 67 | 1 → **1** | **14.38** *(W: 23.93)* | 5.05 | 953.0 | Yes | 0 err, SIGTRAP |
| Held-out | `unseen_rl_tiered_pricing_14` | Yes (1 grp, 14 terms, 6 gaps) | 212 → 126 | 1 → **1** | **18.54** *(W: 24.14)* | 5.84 | 1,070.8 | Yes | 0 err, SIGTRAP |
| Held-out ctrl | `unseen_rl_ctrl_overlap_10` | **No** (1 overlap rejected) | 99 → 99 | — | — | — | — | — | — |
| Held-out ctrl | `unseen_rl_ctrl_else_null_10` | **No** (0 matched) | 99 → 99 | — | — | — | — | — | — |
| Held-out ctrl | `unseen_rl_ctrl_else_nonzero_10` | **No** (0 matched) | 99 → 99 | — | — | — | — | — | — |

*(Baseline cold proof labels: `PS` = `prestage_simplify`, `W` = `wide_unsimp` fallback where `prestage_simplify`'s `simp_k` fails on `K<4` CSE-shared single stages.)*

### 3.2 Core-2 Runtime Benchmarks (`taskset -c 2`, 41 Samples, Medians + Approximate IQR-Based 95% CIs)

*Note: CIs in this table are approximate normal-IQR intervals computed from the harness's reported IQR (`study4_results.json` did not store raw 41-sample arrays). Two `N=2048` entries (`real_cms_hcc_12when_cont` at `0.421` and `unseen_rl_tax_brackets_10` at `0.452`) have zero-width intervals because their measured IQR was `0.0000`.*

#### `N = 8192`

| Case | RL-Rattle ns [95% CI] | Baseline ns [95% CI] (Mode) | Speedup vs Base | Staged Clang (orig) | Best8 Mono (orig) | Ratio vs Best8(orig) | Best8 Mono (rew) | Ratio vs Best8(rew) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `real_cms_hcc_30when_fuller` | **1.667** [1.666, 1.667] | 4.946 [4.662, 5.230] (PS) | **2.97×** | 1.988 | 1.518 | **1.10×** | 0.798 | 2.09× |
| `unseen_ps_buckets_16` | **0.940** [0.931, 0.949] | 2.824 [2.796, 2.852] (PS) | **3.00×** | 1.217 | 0.772 | **1.22×** | 0.448 | 2.10× |
| `real_cms_hcc_30when_factored` *(no fire)* | 1.127 [1.125, 1.129] | — | 1.00× | 0.590 | 0.522 | 2.16× | — | — |
| `real_cms_hcc_12when_cont` *(no fire)* | 0.418 [0.395, 0.441] | — | 1.00× | 0.349 | 0.282 | 1.48× | — | — |
| `unseen_rl_risk_score_20` | **1.224** [1.199, 1.250] | 3.447 [3.415, 3.480] (PS) | **2.82×** | 1.570 | 1.110 | **1.10×** | 0.550 | 2.23× |
| `unseen_rl_tax_brackets_10` | **0.445** [0.443, 0.448] | 1.672 [1.669, 1.675] (W) | **3.76×** | 0.531 | 0.466 | **0.95×** | 0.297 | 1.50× |
| `unseen_rl_age_income_2col` | **0.962** [0.953, 0.970] | 2.710 [2.684, 2.735] (W) | **2.82×** | 1.017 | 0.777 | **1.24×** | 0.452 | 2.13× |
| `unseen_rl_tiered_pricing_14` | **1.596** [1.582, 1.610] | 3.066 [2.936, 3.196] (W) | **1.92×** | 1.271 | 0.838 | **1.90×** | 0.834 | 1.91× |

#### `N = 2048`

| Case | RL-Rattle ns [95% CI] | Baseline ns [95% CI] (Mode) | Speedup vs Base | Staged Clang (orig) | Best8 Mono (orig) | Ratio vs Best8(orig) | Best8 Mono (rew) | Ratio vs Best8(rew) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `real_cms_hcc_30when_fuller` | **1.679** [1.663, 1.695] | 4.839 [4.815, 4.863] (PS) | **2.88×** | 2.056 | 1.526 | **1.10×** | 0.809 | 2.07× |
| `unseen_ps_buckets_16` | **0.946** [0.937, 0.955] | 2.832 [2.792, 2.871] (PS) | **2.99×** | 1.212 | 0.769 | **1.23×** | 0.446 | 2.12× |
| `real_cms_hcc_30when_factored` *(no fire)* | 1.130 [1.121, 1.140] | — | 1.00× | 0.600 | 0.521 | 2.17× | — | — |
| `real_cms_hcc_12when_cont` *(no fire)* | 0.421 [0.421, 0.421]* | — | 1.00× | 0.348 | 0.280 | 1.50× | — | — |
| `unseen_rl_risk_score_20` | **1.164** [1.150, 1.178] | 3.525 [3.493, 3.556] (PS) | **3.03×** | 1.608 | 1.036 | **1.12×** | 0.568 | 2.05× |
| `unseen_rl_tax_brackets_10` | **0.452** [0.452, 0.452]* | 1.672 [1.657, 1.687] (W) | **3.70×** | 0.527 | 0.462 | **0.98×** | 0.287 | 1.57× |
| `unseen_rl_age_income_2col` | **0.968** [0.959, 0.977] | 2.736 [2.711, 2.761] (W) | **2.83×** | 1.014 | 0.775 | **1.25×** | 0.452 | 2.14× |
| `unseen_rl_tiered_pricing_14` | **1.603** [1.590, 1.616] | 2.570 [2.408, 2.732] (W) | **1.60×** | 1.269 | 0.837 | **1.91×** | 0.831 | 1.93× |

---

## 4. Firing-Rate Audit (Realistic vs Synthetic Shapes)

| Category | Fired / Total | Rate | Notes |
|---|---:|---:|---|
| Realistic SQL bucketed sums | **6 / 6** | **100.0%** | `real_cms_hcc_30when_fuller`, `unseen_ps_buckets_16`, `risk_score_20`, `tax_brackets_10`, `age_income_2col`, `tiered_pricing_14` |
| Realistic non-bucketed SQL shapes | **0 / 5** | **0.0%** | Factored CMS-HCC (2), TPC-H tiers, TPC-DS matrix, range_sum |
| Synthetic suites (`case_split` + `prestage_simplify`) | **0 / 80** | **0.0%** | Confirms the pass is targeted at additive disjoint-range tables, not a synthetic generator artifact |
| Negative non-firing controls | **0 / 3** | **0.0%** | Overlapping ranges, nullable `ELSE col(3)`, non-zero `ELSE const(5)` |

---

## 5. Soundness Negative Controls (5/5 Rejected at `rattle theorem`)

| Control | Base Case | Mut Fired | Rejected? | Failure Location |
|---|---|---:|---:|---|
| `neg_overlapping_range` | `unseen_rl_ctrl_overlap_10` | Yes | **Yes** | `kernel/proofs.antt:584` (`rattle theorem`: `grind` finds no proof on overlap) |
| `neg_wrong_table_entry` | `unseen_ps_buckets_16` | Yes | **Yes** | `kernel/proofs.antt:1047` (`rattle theorem`: corrupted bucket constant rejected) |
| `neg_off_by_one_boundary` | `unseen_ps_buckets_16` | Yes | **Yes** | `kernel/proofs.antt:1074` (`rattle theorem`: shifted threshold rejected) |
| `neg_null_mishandling` | `unseen_ps_buckets_16` | Yes | **Yes** | `kernel/proofs.antt:1026` (`rattle theorem`: dropped NULL guard rejected on `b0 = false`) |
| `neg_wrong_else` | `unseen_rl_ctrl_else_nonzero_10` | Yes | **Yes** | `kernel/proofs.antt:501` (`rattle theorem`: `ELSE 5` vs `ELSE 0` mismatch rejected) |
