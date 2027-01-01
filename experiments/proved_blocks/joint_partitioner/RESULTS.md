# Study 3 Results — Joint Proof-Cost & Runtime DAG Partitioner

**Branch:** `study/joint-partitioner`
**Plan freeze:** the frozen `PLAN.md` in this folder | **Held-out post-freeze seed:** `2026123105`
**Verifier:** Released `rattle` (`sha256: f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`, default 50M step limit, 0 axioms/admits/escapes)
**Timing:** `taskset -c 2`, 41 samples at `N=2048` and `N=8192`

---

## 1. Conclusion First

The joint partitioner produces correctly verified binaries, but its measured performance benefit is limited. Splitting tiers and the matrix reduces proof wall time only when at least three workers are available, and increases total proof work. The cost model predicts stage-level costs reasonably well, but held-out expression cold-wall prediction (**R² = 0.5941**) is below the preregistered 0.60 kill floor, so that criterion fires when applied to the held-out results.

### Proved (Mechanically Verified via Released `rattle verdict`)
- **12/12** held-out partitions across four SQL-style CASE expressions (`unseen_tpch_tiers_24`, `unseen_tpcds_matrix_6x6`, `unseen_range_sum_20`, `unseen_cms_hcc_30`) proved end-to-end against **byte-identical unmodified whole-expression `specs.antt`** (`spec_identical=True`, `run_rc=0`, default 50M step limit).
- **Soundness negative controls (6/6 rejected):** Mutating a single integer constant in `kernel/specs.antt` (`mut_stage_spec_mismatch` on `unseen_tpch_tiers_24`) passed `rattle contracts` and was rejected by `rattle theorem`. Five additional partitioner-specific mutations all fired and were rejected by released `rattle`: dropping the stage 0 call, wrong slot wiring, swapped stage order, and a skipped tail chunk were rejected at `theorem`; substituting stage 0's proved crate for stage 1 was rejected at `contracts` (Section 5).

### Tested (Measured Empirically)
- **Stage-level proof-cost and runtime calibration is accurate on row-level CV, but that CV is optimistic because of leakage:** On 80 training stages and 21 training partitions, Leave-One-Row-Out Cross-Validation (LOO-CV) achieved:
  - Per-stage proof wall time: **R² = 0.9887**, **MAPE = 1.87%** (MAE 0.16 s)
  - Per-stage peak RSS: **R² = 0.9824**, **MAPE = 1.15%** (MAE 9.4 MB)
  - Expression runtime (`N=8192`): **R² = 0.9727**, **MAPE = 4.02%** (MAE 0.07 ns/row)
  - Expression cold proof wall time: **R² = 0.7666**, **MAPE = 9.06%** (MAE 1.73 s)
- **Leakage in calibration and evaluation:** 17/80 training stage rows share an exact `crate_name` with another row (71 unique), and 59/80 share an identical feature vector (37 unique), across 6 training expressions from 3 shape families. Three of the four held-out shapes (`unseen_tpch_tiers_24`, `unseen_tpcds_matrix_6x6`, `unseen_range_sum_20`) come from the same generator functions as the training data (`sql_shapes.py:104-123`), only with larger sizes and different seeds. Only `unseen_cms_hcc_30` is a new family.
- **Generalization is weaker than row-level LOO-CV:** Leave-one-shape-out CV gives `stage_proof_s` R² = 0.9496 (MAPE 4.03%), `stage_rss_mb` R² = 0.8353 (MAPE 3.96%), `run_ns_n8192` R² = 0.9500 (MAPE 5.93%), and `kernel_rss_mb` R² = −1.1053. On the 12 held-out points, the frozen model's accuracy is **expression cold wall R² = 0.5941** (MAPE 8.14%; 16.15% on CMS-HCC), **runtime R² = 0.7377** (MAPE 9.52%; 20.77% on CMS-HCC), and **peak RSS R² = −0.3023** (MAPE 3.24%).
- **Held-out expression cold-wall prediction misses the preregistered 0.60 kill floor:** R² = 0.5941 < 0.60. Applying the preregistered P1 kill criterion to the held-out set, **it fires**: the unmodeled variance is documented here, and the model was not refit after calibration. `PLAN.md` words this criterion in terms of LOO-CV; the training row-level LOO-CV R² (0.7666) is above 0.60, but that measure does not establish accuracy on held-out expressions. Held-out MAPE (8.14%) remains below the 40% MAPE threshold.
- **Additional splits can reduce parallel proof wall time, but the held-out data do not establish a robust runtime trade-off.** Nominal non-dominated points (10/12) were computed from single cold proofs and median runtimes, without regard to timing noise:
  - `unseen_tpch_tiers_24`: splitting from 2 stages (`cap=250`) to 3 stages (`cap=125`) cut cold proof wall time by 21.4% (`21.55 s -> 16.94 s`, RSS `1092.6 -> 1052.4 MB`) with `max_workers=3`. At `N=8192`, runtime changed by **+1.48%** (`2.237 -> 2.270 ns/row`; difference +0.0331 ns, 95% CI [+0.0018, +0.0644] ns), a borderline difference that flips to **−1.62%** at `N=2048` and flipped to **−1.75%** on an independent core-4 re-timing at `N=8192` (`2.2750 -> 2.2351 ns/row`). An intermediate 2-stage cut (`cap=165`) cut proof time 17.2% (`17.83 s`) with **+0.71%** runtime (`2.253 ns/row`; +0.0159 ns, 95% CI [−0.0062, +0.0380] ns, includes zero), which flips to **−1.95%** at `N=2048`.
  - `unseen_tpcds_matrix_6x6`: splitting from 2 stages (`cap=250`) to 3 stages (`cap=165`) cut cold proof wall time by 16.6% (`23.95 s -> 19.98 s`, RSS `1114.7 -> 1068.8 MB`) with `max_workers=3`. At `N=8192`, runtime changed by **+0.89%** (`3.903 -> 3.938 ns/row`; +0.0347 ns, 95% CI [−0.0848, +0.1542] ns, includes zero), which flips to **−2.05%** at `N=2048`.
  - `unseen_range_sum_20`: finer partitioning (`cap=70`, 5 stages) is **the only consistent runtime win**, at **−2.4%** for `N=8192` (`2.985 -> 2.914 ns/row`; −0.0709 ns, 95% CI [−0.0809, −0.0609] ns) and −2.49% at `N=2048`. Its cold proof time changed by **+1.6%** (`22.35 -> 22.71 s`, +0.37 s), which is comparable to cold-proof jitter.
  - `unseen_cms_hcc_30`: narrow trade-off (**-0.6%** `N=8192` runtime / **-4.1%** `N=2048` for **+4.6%** cold proof time).
- **Proof-time savings depend on parallelism:** The 16.6–21.4% cold proof wall-time reductions on tiers and the matrix occur only with `max_workers >= 3`, where three stages fit into one parallel wave. In new cold measurements with `max_workers=3`, splitting increased the sum of stage proof times by **19.0%** on tiers and **23.5%** on the matrix. With `max_workers=2`, the same 3-stage plan was **13.3% slower** on tiers and **35.7% slower** on the matrix (Section 4).
- **Differential testing (12/12 clean):** Every proved ELF passed 112 runs / **31,360 rows** (`diff` + `diff-fast`, 0 mismatches) plus the `SIGTRAP` stack-guard trap (**376,320 rows** total across all 12 binaries).

### Uncertain / Limitations / Falsified Parts
- **Expression-level cold proof prediction fails to generalize well:** Training row-level LOO-CV R² = 0.7666 (MAPE 9.06%) missed the preregistered 0.85 target. True held-out R² across the 12 held-out points is **0.5941**, below the preregistered 0.60 kill floor. CMS-HCC has the largest error (16.15% MAPE), but it is not the only source: the 9 held-out points from the training generator families alone have R² = 0.5688 (MAPE 5.48%). Peak RSS prediction is worse than predicting the mean (held-out R² = −0.3023), although absolute errors are small relative to total memory (MAPE 3.24%). Parallel makespan quantization and OS scheduling jitter are not captured by a linear additive model. The training expression-level CV fits an auxiliary direct linear regression, whereas the partitioner uses the composed stage-plus-kernel model; the held-out numbers evaluate the composed model actually used.
- **Budget enforcement (P3) did not meet its target:** The 65% budget was infeasible on 4/4 shapes. The fallback minimum-predicted-proof plans cut measured cold proof wall time by 21.4% and 16.6% on `unseen_tpch_tiers_24` and `unseen_tpcds_matrix_6x6` only under `max_workers=3`, at higher total serial proof work. On `unseen_range_sum_20` and `unseen_cms_hcc_30`, the baseline already had 4 balanced stages; predicted savings (<0.7%) were inside model noise, and measured proof times were +0.6% and +4.6% higher.
- **Kernel RSS LOO-CV R² = 0.019 (MAPE 1.66%; leave-one-shape-out R² = −1.105):** Across 2–6 stage SQL shapes, kernel peak RSS is nearly constant (~1,030–1,150 MB), so variance is noise-dominated rather than driven by stage count.
- **Re-partitioning does not close the CMS-HCC 3.1× gap:** All `unseen_cms_hcc_30` partitions remain at **3.09–3.16×** vs best-of-8 monolithic C experts; closing that gap requires a range-lookup/dispatch transformation, not partitioning.

---

## 2. Predictions vs Outcomes (`PLAN.md` as frozen)

| ID | Preregistered Prediction | Outcome | Verdict |
|---|---|---|---|
| **P1 (Calibration)** | LOO-CV `R² >= 0.80` (stage proof) and `>= 0.85` (expr cold proof) | Stage proof row-level LOO `R² = 0.9887`, leave-one-shape-out `0.9496`; expr cold proof row-level LOO `R² = 0.7666` (MAPE 9.06%); held-out expr cold proof `R² = 0.5941` (MAPE 8.14%), runtime `R² = 0.7377`, peak RSS `R² = −0.3023` | **Not met on held-out expressions; preregistered kill criterion fires for held-out expression cold-wall prediction** (`R² < 0.60`). Literal training LOO-CV: stage met, expr below 0.85. Unmodeled variance documented; no refitting. |
| **P2 (Pareto Frontier)** | `>= 2` distinct verified Pareto points on `>= 3/4` held-out SQL shapes | **4/4** shapes yielded 2–3 nominally non-dominated verified points. On tiers and the matrix, runtime differences are within noise or change sign; the 16.6–21.4% proof wall-time savings require `max_workers >= 3` and increase total serial proof work. Only `range_sum_20` shows a consistent runtime gain (−2.4%) | **Nominal only** (not established as robust runtime/proof-cost trade-offs) |
| **P3 (Budget Enforcement)** | Tighter `budget_proof_s` (65% of baseline) strictly lowers measured proof time | 0/4 shapes met the infeasible 65% budget target; fallback min-predicted-proof pick lowered wall time on 2/4 shapes (-21.4%, -16.6% under `max_workers=3`, at higher total CPU proof work) and was flat/+4.6% on 2/4 already-balanced 4-stage shapes. | **Not met** (0/4 within budget) |
| **P4 (Soundness)** | 100% verdict + byte-identical spec + 31,360-row diff + SIGTRAP; neg control rejected at `theorem` | **12/12** proved & diff-clean; 6/6 negative controls rejected (5 at `rattle theorem`, cache substitution at `rattle contracts`) | **Met** |

---

## 3. Calibration & Cross-Validation Summary (`calibration_results.json`, `study3_results.json`)

| Target | n | In-sample R² | In-sample MAPE | LOO-CV R² | LOO-CV MAPE | LOO-CV MAE |
|---|---:|---:|---:|---:|---:|---:|
| `stage_proof_s` | 80 | 0.9930 | 1.66% | **0.9887** | **1.87%** | 0.164 s |
| `stage_rss_mb` | 80 | 0.9901 | 1.00% | **0.9824** | **1.15%** | 9.38 MB |
| `kernel_proof_s` | 18 | 0.8339 | 1.35% | 0.7017 | 1.78% | 0.094 s |
| `kernel_rss_mb` | 18 | 0.6414 | 1.12% | 0.0190 | 1.66% | 17.04 MB |
| `run_ns_n8192` | 21 | 0.9852 | 3.03% | **0.9727** | **4.02%** | 0.070 ns |
| `expr_cold_wall_s` | 21 | 0.8325 | 7.55% | **0.7666** | **9.06%** | 1.726 s |

### Grouped Cross-Validation (recomputed from the same calibration data)

Same ridge (`1e-2`) and clamping as the original calibration; refits are for evaluation only. Every row-level result reproduces the recorded LOO-CV values. Cells are R² / MAPE.

| Target | n | Leave-one-row-out | Leave-one-expression-out (6) | Leave-one-shape-out (3) |
|---|---:|---:|---:|---:|
| `stage_proof_s` | 80 | 0.9887 / 1.87% | 0.9851 / 2.14% | 0.9496 / 4.03% |
| `stage_rss_mb` | 80 | 0.9824 / 1.15% | 0.9831 / 1.17% | 0.8353 / 3.96% |
| `kernel_proof_s` | 18 | 0.7017 / 1.78% | 0.7483 / 1.66% | 0.7448 / 1.71% |
| `kernel_rss_mb` | 18 | 0.0190 / 1.66% | −0.0590 / 1.75% | −1.1053 / 2.44% |
| `run_ns_n8192` | 21 | 0.9727 / 4.02% | 0.9683 / 4.44% | 0.9500 / 5.93% |
| `expr_cold_wall_s` (auxiliary direct fit) | 21 | 0.7666 / 9.06% | 0.6976 / 9.82% | 0.6576 / 10.46% |

An independent review reported slightly different grouped-CV values: leave-one-expression-out / leave-one-shape-out R² of 0.985 / 0.949 (`stage_proof_s`), 0.983 / 0.834 (`stage_rss_mb`), 0.968 / 0.950 (`run_ns_n8192`), and −0.074 / −1.17 (`kernel_rss_mb`; its row-level kernel RSS R² was 0.016). That calculation used ridge `1e-4` without clamping. The values above use the calibration settings (`ridge = 1e-2` with clamping). The conclusion is the same.

### Held-Out Prediction Accuracy (12 points, frozen model)

| Target | All 12 held-out: R² | All 12: MAPE | Same generator families (9): R² / MAPE | CMS-HCC, new family (3): MAPE |
|---|---:|---:|---:|---:|
| `expr_cold_wall_s` | **0.5941** (below 0.60) | 8.14% | 0.5688 / 5.48% | 16.15% |
| `run_ns_n8192` | 0.7377 | 9.52% | 0.9344 / 5.77% | 20.77% |
| `peak_rss_mb` | −0.3023 | 3.24% | −0.9009 / 2.21% | 6.32% |

---

## 4. Held-Out Post-Freeze Pareto Evaluation (`seed = 2026123105`)

All binaries verified with `spec_identical=True`, `run_rc=0`, 31,360 differential rows (0 mismatches), and `SIGTRAP` stack-guard trap. Baseline = runtime-only partitioner (`max_stage_steps=250, k_max=8`).

| Expression (raw / simp / ret) | Point (Role) | Stages / K / Cap | Pred Cold (s) | Meas Cold (s) | Stage / Kern (s) | Peak RSS (MB) | N=2048 (ns/row) | N=8192 (ns/row) | vs Best-8 C (N=8192) | Meas Pareto? |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `unseen_tpch_tiers_24` (197 / 176 / 0.893) | `13334f` (Baseline) | 2 / 5 / 250 | 20.65 | **21.55** | 16.27 / 5.27 | 1,092.6 | 2.304 | **2.237** | 1.628× | Yes |
| | `d9aeef` (Joint) | 2 / 5 / 165 | 19.63 | **17.83** (-17.2%) | 12.65 / 5.17 | 1,049.5 | 2.259 | **2.253** (+0.7%) | 1.616× | Yes |
| | `0080ea` (Joint) | 2 / 5 / 210 | 19.62 | 19.23 (-10.8%) | 14.04 / 5.18 | 1,086.1 | 2.261 | 2.256 (+0.8%) | 1.627× | No |
| | `c30a64` (Budget) | 3 / 5 / 125 | 17.07 | **16.94** (-21.4%) | 11.60 / 5.33 | 1,052.4 | 2.267 | **2.270** (+1.5%) | 1.624× | Yes |
| `unseen_tpcds_matrix_6x6` (347 / 180 / 0.519) | `f4ed17` (Baseline) | 2 / 5 / 250 | 24.42 | **23.95** | 18.18 / 5.76 | 1,114.7 | 4.035 | **3.903** | 3.834× | Yes |
| | `154e62` (Budget) | 3 / 5 / 165 | 20.52 | **19.98** (-16.6%) | 14.22 / 5.74 | 1,068.8 | 3.953 | **3.938** (+0.9%) | 3.930× | Yes |
| `unseen_range_sum_20` (199 / 196 / 0.985) | `b31e58` (Baseline) | 4 / 6 / 250 | 19.79 | **22.35** | 17.07 / 5.27 | 1,071.8 | 3.004 | **2.985** | 1.637× | Yes |
| | `f7cea8` (Budget) | 4 / 6 / 165 | 19.66 | **22.49** (+0.6%) | 17.25 / 5.23 | 1,073.1 | 2.985 | **2.952** (-1.1%) | 1.608× | Yes |
| | `4b2ac0` (Joint) | 5 / 6 / 70 | 21.92 | **22.71** (+1.6%) | 17.57 / 5.14 | 1,068.5 | 2.930 | **2.914** (-2.4%) | 1.631× | Yes |
| `unseen_cms_hcc_30` (347 / 212 / 0.611) | `681ede` (Baseline) | 4 / 6 / 250 | 24.84 | **28.49** | 22.93 / 5.55 | 1,149.5 | 5.014 | **4.820** | 3.138× | Yes |
| | `baba5a` (Budget) | 4 / 6 / 210 | 24.74 | **29.80** (+4.6%) | 24.11 / 5.68 | 1,139.6 | 4.808 | **4.792** (-0.6%) | 3.158× | Yes |
| | `0f66d0` (Joint) | 4 / 7 / 210 | 24.94 | 30.65 (+7.6%) | 25.00 / 5.64 | 1,170.6 | 4.912 | 4.841 (+0.4%) | 3.093× | No |

### Runtime Differences and 95% Confidence Intervals

The original run stored only medians and IQRs from 41 samples. The intervals below are approximate 95% CIs for the difference between medians, derived from those IQRs: `SE(median) = 1.2533 × (IQR / 1.349) / sqrt(41)`, combined as independent measurements. They describe variation within a benchmark run, not variation between builds or across machines.

| Expression | Point | N=8192 change | N=8192 difference (ns), 95% CI | N=2048 change | N=2048 change 95% CI |
|---|---|---:|---:|---:|---:|
| `tpch_tiers_24` | `c30a64` | +1.48% | +0.0331 [+0.0018, +0.0644] | -1.62% | [-2.48%, -0.76%] |
| `tpch_tiers_24` | `0080ea` | +0.82% | +0.0183 [-0.0041, +0.0407] | -1.85% | [-3.19%, -0.51%] |
| `tpch_tiers_24` | `d9aeef` | +0.71% | +0.0159 [-0.0062, +0.0380] | -1.95% | [-3.33%, -0.58%] |
| `tpcds_matrix_6x6` | `154e62` | +0.89% | +0.0347 [-0.0848, +0.1542] | -2.05% | [-5.40%, +1.31%] |
| `range_sum_20` | `f7cea8` | -1.11% | -0.0332 [-0.0469, -0.0195] | -0.65% | [-1.25%, -0.05%] |
| `range_sum_20` | `4b2ac0` | -2.37% | -0.0709 [-0.0809, -0.0609] | -2.49% | [-2.66%, -2.32%] |
| `cms_hcc_30` | `baba5a` | -0.57% | -0.0276 [-0.0488, -0.0064] | -4.12% | [-6.29%, -1.95%] |
| `cms_hcc_30` | `0f66d0` | +0.44% | +0.0211 [-0.0422, +0.0844] | -2.04% | [-4.51%, +0.43%] |

The `N=8192` differences for `tpcds_matrix_6x6` `154e62` (**+0.89%**) and `tpch_tiers_24` `d9aeef` (**+0.71%**) are within the 95% CI of zero. `tpch_tiers_24` `c30a64` (**+1.48%**) is just outside its CI, but also flips sign at `N=2048` (**−1.62%**) and flipped to **−1.75%** on an independent reviewer's core-4 re-timing at `N=8192`. All four tiers and matrix alternatives reverse sign between `N=8192` and `N=2048`. Of the highlighted comparisons, only `unseen_range_sum_20` `4b2ac0` (**−2.4%**) is a consistent runtime win; its smaller `-1.11%` sibling `f7cea8` has the same direction at both sizes. CMS-HCC `baba5a` is slightly faster in the original measurements (−0.57%) but needed +4.6% cold proof time.

### Follow-up Re-Timing on Core 2

All 12 held-out partitions were re-timed with `taskset -c 2` and 41 samples at each size. Intervals are percentile bootstrap 95% CIs (2,000 resamples) from the recorded samples. Another study's proof checks were running on the same machine during part of this re-timing.

| Expression | Point | N=8192 change [95% CI] | N=2048 change [95% CI] |
|---|---|---:|---:|
| `tpch_tiers_24` | `c30a64` | -2.21% [-3.48%, -0.16%] | -1.94% [-2.93%, -1.07%] |
| `tpch_tiers_24` | `0080ea` | -4.71% [-4.87%, -2.50%] | -1.81% [-1.85%, -1.78%] |
| `tpch_tiers_24` | `d9aeef` | -2.02% [-2.07%, -1.02%] | -1.61% [-1.68%, -1.54%] |
| `tpcds_matrix_6x6` | `154e62` | +3.01% [+2.81%, +3.33%] | +1.70% [+1.02%, +2.77%] |
| `range_sum_20` | `f7cea8` | -1.89% [-2.90%, -0.54%] | -28.04% [-32.20%, -26.81%] |
| `range_sum_20` | `4b2ac0` | -3.32% [-4.31%, -2.59%] | -29.17% [-33.27%, -27.97%] |
| `cms_hcc_30` | `baba5a` | -1.57% [-2.49%, -0.42%] | -1.50% [-2.82%, -0.36%] |
| `cms_hcc_30` | `0f66d0` | -1.92% [-2.74%, -0.74%] | -0.59% [-2.20%, +1.83%] |

All three `tpch_tiers_24` alternatives were faster than the baseline in this re-timing, reversing the sign of the original `N=8192` measurements. The `tpcds_matrix_6x6` split was slower at both sizes. The `range_sum_20` baseline was anomalously slow at `N=2048` in this re-timing (4.138 ns/row, IQR 0.760 ns). That measurement is retained; an additional measurement of the same baseline gave 3.006 ns/row at `N=2048` and 2.988 ns/row at `N=8192`, against which `4b2ac0` was −2.50% (95% CI [−2.63%, −2.34%]) and −2.51% (95% CI [−2.89%, −2.28%]), respectively. Thus `range_sum_20` `4b2ac0` remains the consistent runtime improvement across the highlighted comparisons.

### Worker-Count Sensitivity (cold proofs)

Each run started with an empty stage cache. Values are means of 2 cold runs per plan and worker count, with the order reversed on the second repetition. "Sum of stage proof times" adds the wall time of each stage proof; it is not an OS CPU-time counter.

| Expression | Workers | 2-stage baseline wall (s) | 3-stage split wall (s) | Wall change | Sum of stage proof times, baseline → split (s) | Stage + kernel proof times, baseline → split (s) |
|---|---:|---:|---:|---:|---:|---:|
| `unseen_tpch_tiers_24` | 3 | 21.67 | 16.52 | −23.8% | 25.51 → 30.35 (**+19.0%**) | 30.98 → 35.47 (+14.5%) |
| `unseen_tpch_tiers_24` | 2 | 21.99 | 24.93 | **+13.3%** | 25.63 → 30.91 (+20.6%) | 31.18 → 36.45 (+16.9%) |
| `unseen_tpcds_matrix_6x6` | 3 | 23.80 | 20.82 | −12.5% | 33.92 → 41.90 (**+23.5%**) | 39.68 → 48.15 (+21.3%) |
| `unseen_tpcds_matrix_6x6` | 2 | 23.78 | 32.27 | **+35.7%** | 33.70 → 39.22 (+16.4%) | 39.60 → 45.45 (+14.8%) |

The direction agrees with the independent review. The review reported, for tiers with 3 workers, −17.3% wall time and +29.3% summed stage proof time (here −23.8% and +19.0%); with 2 workers, +12.6% wall time on tiers and +33.4% on the matrix (here +13.3% and +35.7%).

---

## 5. Negative Controls & Artifacts

- **Control:** `mut_stage_spec_mismatch` on `unseen_tpch_tiers_24` (mutates an integer constant `(pos N)` to `(pos N+1)` in `kernel/specs.antt`).
- **Outcome:** `contracts` succeeded; **rejected at `rattle theorem`** (`ok=False, rejected=True, failed_phase="theorem"`).
- **Partitioner-specific controls:** `unseen_tpch_tiers_24`, 3-stage plan `c30a64`, identical stages proved once. The unmodified kernel passed the full released `rattle verdict`. Every mutated kernel retained byte-identical `specs.antt`. The cache control substitutes the crate supplied to the top-level verifier; rejection occurred because the substituted contract file still identifies stage 0, producing a duplicate-crate error.

| Control | Mutation | Fired | Outcome |
|---|---|---|---|
| `mut_stage_spec_mismatch` | Changes an integer constant in `kernel/specs.antt` | Yes | Rejected at `theorem` |
| `adv_drop_stage_output` | Drops the stage 0 call | Yes | Rejected at `theorem` |
| `adv_wrong_slot_wiring` | Final stage reads `scr0`/`scrv0` instead of `scr1`/`scrv1` | Yes | Rejected at `theorem` |
| `adv_swapped_stage_order` | Swaps execution order of stage 0 and stage 1 | Yes | Rejected at `theorem` |
| `adv_stage_contract_tail` | Changes chunk loop `while off < n` to `while off + 16 < n` | Yes | Rejected at `theorem` |
| `adv_cache_poisoned_stage` | Substitutes stage 0's proved crate for stage 1 | Yes | Rejected at `contracts` |

- **Data files:** `calibration_results.json`, `study3_results.json`, `LITERATURE.md`, `PLAN.md`, `joint_partitioner.py`, `sql_shapes.py`, `run_study3.py`, `analyze_generalization.py`, `worker_sensitivity.py`, `retime_heldout.py`.

Reproduction from this directory: `python analyze_generalization.py`, `python run_study3.py neg`, `python worker_sensitivity.py 2`, `python retime_heldout.py`. The last two retain or reuse proved binaries under the joint-partitioner scratch directory; `retime_heldout.py` proves any missing binary itself.
