# Study 3 Plan — Joint Proof-Cost & Runtime DAG Partitioner

**Branch:** `study/joint-partitioner` (branched from an earlier revision of `main`)
**Post-freeze held-out seed:** `2026123105`
**Frozen before implementation.**

---

## 1. Problem & Motivation

In `scalable_pipeline/partitioner.py`, the DP/greedy partitioner minimizes **predicted runtime only** (`est_ns`), treating formal verification cost solely as a fixed hard cap (`MAX_STAGE_STEPS = 250`, `K_MAX = 8`). In practice, partitioning decisions strongly affect **both**:
1. **Generated-code runtime (ns/row):** Fewer, wider stages reduce call overhead and L1 scratch traffic, up to register-spill and broadcast penalties.
2. **Proof cost (wall time, peak RSS, step pressure):** Larger stages take super-linearly longer to prove in `rattle theorem` and use more memory per stage, whereas excessive splitting increases stage count `S`, driving up top-level composition `kernel` proof time and RSS (and potentially reducing or increasing canonical stage cache reuse).

Study 3 builds and evaluates a **joint proof-cost + runtime partitioner** that predicts both objectives, enforces explicit proof budgets, and exposes a Pareto frontier.

---

## 2. Architecture (`experiments/proved_blocks/joint_partitioner/`)

1. **Proof-Cost & Runtime Calibration (`calibrate_joint_model.py`):**
   - Collect measured stage-level and expression-level proof metrics (`stage_theorem_s`, `stage_total_s`, `stage_rss_mb`, `kernel_s`, `kernel_rss_mb`) and Core-2 41-sample runtimes (`N=2048`, `N=8192`) across a training set of realistic non-redundant SQL-style CASE expressions partitioned under varying `(max_stage_steps, k_max)` settings.
   - Fit interpretable non-negative regression models:
     - Per-stage proof wall time `est_stage_proof_s(steps, n_ops, K, n_if, bcasts)`
     - Per-stage peak RSS `est_stage_rss_mb(steps, n_ops, K)`
     - Top-level kernel composition proof time `est_kernel_proof_s(n_stages, total_nodes, n_slots)` and peak RSS `est_kernel_rss_mb(n_stages, total_nodes)`
     - Runtime `est_ns` (re-using / checking `scalable_pipeline` weights on the SQL shapes).
   - Validate all models with **Leave-One-Out Cross-Validation (LOO-CV)**, reporting `R^2`, `MAPE`, and worst-case error.

2. **Joint Partitioner (`joint_partitioner.py`):**
   - Extends `partitioner.py` with a weighted multi-objective cost function:
     ```
     J(stage_set; lambda) = (1 - lambda) * (est_run_ns / ref_run_ns)
                          + lambda       * (est_proof_s / ref_proof_s)
     ```
     where `est_proof_s` accounts for canonical stage deduplication (distinct stage proof time / parallel workers + top-level kernel composition time), plus hard constraints `est_proof_s <= budget_proof_s`, `est_peak_rss_mb <= budget_rss_mb`, and `stage.steps <= max_stage_steps`.
   - Generates candidate partitions across `(lambda, max_stage_steps, k_max, cut_proof_weight)` and extracts the non-dominated **Pareto frontier** of `(est_proof_s, est_run_ns)`, then proves and benchmarks the Pareto-optimal candidates end-to-end.

3. **Realistic Non-Redundant SQL-Style Benchmark Suite (Post-Freeze Held-Out, `seed = 2026123105`):**
   - Every expression is checked with `prestage_simplify/simplify_dag.py` to verify non-redundancy (0 dead arms on ladders/matrices, high node retention).
   - Held-out shapes:
     1. `unseen_tpch_tiers_24`: 24-tier descending monotonic TPC-H discount/tax CASE ladder.
     2. `unseen_tpcds_matrix_6x6`: 6x6 2D TPC-DS pricing/region matrix (36 distinct leaves).
     3. `unseen_range_sum_20`: sum of 20 non-overlapping range-guarded CASE terms (CMS-HCC-like).
     4. `unseen_cms_hcc_30`: real `real_cms_hcc_30when_fuller` (30 mutually exclusive WHEN arms).

4. **Verification, Timing & Negative Control:**
   - Every reported Pareto point is proved end-to-end via released `rattle verdict` (default 50M step limit, 0 axioms/admits/escapes) against byte-identical unmodified `specs.antt`.
   - Every proved ELF passes 112-run / 31,360-row differential testing + SIGTRAP stack trap.
   - All runtimes are measured on `taskset -c 2` with 41 samples at `N=2048` and `N=8192`.
   - One negative control verifies that mutating a stage spec in a joint-partitioned kernel is rejected at `rattle theorem`.

---

## 3. Preregistered Predictions & Kill Criteria

| ID | Prediction | Kill / Falsification Criterion |
|---|---|---|
| **P1 (Calibration)** | LOO-CV `R^2 >= 0.80` for per-stage proof wall time and `R^2 >= 0.85` for expression cold proof time. | If LOO-CV `R^2 < 0.60` or MAPE `> 40%`, document the nonlinear / unmodeled variance honestly instead of overfitting. |
| **P2 (Pareto Frontier)** | On at least 3 of 4 held-out realistic SQL shapes, the joint partitioner yields `>= 2` distinct verified Pareto-optimal points (e.g., `>= 20%` lower cold proof time for `<= 10%` runtime cost, or faster runtime than the baseline). | If a single operating point dominates both runtime and proof time on all shapes (zero trade-off), report that degenerate/co-monotonic result honestly. |
| **P3 (Budget Enforcement)** | Setting a tighter `budget_proof_s` selects a strictly lower-proof-cost partition that meets the measured budget within calibration MAPE. | If budget-constrained selection fails to reduce measured proof time relative to the unconstrained baseline, report the failure mode. |
| **P4 (Soundness)** | 100% of reported Pareto points pass released `rattle verdict`, byte-identical `specs.antt`, 31,360-row diff + SIGTRAP; negative control rejected at `theorem`. | Any verdict/diff failure or accepted negative control is a hard blocker. |
