# Splitting CASE-Heavy Expression DAGs Into Proved Composed Stages

**Branch:** `study/case-split` (base: an earlier revision of `main`)  
**Preregistered plan:** `PLAN.md` frozen before the study ran (before unseen suite generation and before any timing)  
**Toolchain:** released `rattle@3237c1496` (`sha256: f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`, default 50M step limit, 0 axioms, 0 admits/sorries/postulates, 0 `RattleAssembly` escapes)

---

## 1. Conclusion First

### Proved (End-to-End Formal Verification via `rattle verdict`)
- **39 / 39** CASE-heavy expression DAGs that previously exhausted registers under monolithic `fix_ab` now compile automatically and **prove end-to-end** against their **byte-identical unmodified whole-expression specification** (`specs.case_batch_post`) with `spec_identical=True` and `run_rc=0`:
  - **`tier_10x`:** **10 / 10** (2 monolithic `t10x_tree_00`, `t10x_chain_06` + **8 / 8** previously failing cases composed-proved; previously 2/10 under `fix_ab`, 0/10 under `current`).
  - **`tier_100x`:** **6 / 6** composed-proved (previously **0 / 6** under `fix_ab` and `current`; 1,171–1,185 raw nodes, 243–312 `if`s, depth up to 89; up to 129 stages proved in 13.74 s kernel theorem time and 1,459 MB RSS at default 50M step limit).
  - **`real_cms_hcc_30when_fuller`:** **1 / 1** composed-proved (fuller non-factored 30-WHEN CMS-HCC clinical risk scorer, 173 ops; fails monolithic `fix_ab`, proves in 5 stages / 3 scratch slots, 2.36 s kernel theorem time).
  - **Post-freeze unseen `unseen_med` (seed `20261231`):** **12 / 12** composed-proved (trees, ladders, shared-subtree DAGs; 3–31 stages, 2–7 slots, 2.43–3.69 s kernel theorem time, <1.07 GB RSS).
  - **Post-freeze unseen `unseen_lrg` (seed `20261231`):** **12 / 12** composed-proved (trees, ladders, shared-subtree DAGs; 15–74 stages, 4–10 slots, 3.10–6.10 s kernel theorem time, <1.25 GB RSS).
- **Zero regression on previously passing suites:** **39 / 39** previously passing cases (`tier_1x` 10/10, `axis_*` 21/21, `real_chains` 6/6, `t10x_tree_00`, `t10x_chain_06`) remain single-stage monolithic within `MAX_MONO_STEPS = 400` (`prev_passing.json`), avoiding scratch-buffer overhead.
- **Negative-control mutation kill rate: 5 / 5 (100%)** rejected at `rattle theorem` (`mut_wrong_cut_val`, `mut_validity_mixup`, `mut_wrong_case_arm`, `mut_stale_buf_reuse`, `mut_tail_offby1`; `mutations.json`).
- **Linear-scan scratch-slot reuse** (freeing dead slots only *after* `dst` allocation to prevent mutable-borrow aliasing) cuts stack scratch buffers by **71–96%** on `tier_100x` (e.g., 128 virtual buffers -> 5 physical stack slots on `t100x_chain_04`).

### Tested (Extracted-Binary Differential & Core-2 Runtime Benchmarks)
- **Extracted-binary differential tests:** **39 / 39** composed ELFs passed both `diff` (register-poisoning wrapper: ZMM0–31, k1–k7, callee-saved checks, guard pages) and `diff-fast` against a completely independent `-O0` scalar whole-expression C evaluator across 14 batch sizes (`0..2048`) and 4 NULL patterns: **4,368 runs, 1,223,040 rows, 0 mismatches** (`diff_results.json`).
- **Stack-limit guard verification:** **4 / 4** representative ELFs (`t10x_tree_01`, `t100x_tree_00`, `t100x_chain_04`, `real_cms_hcc_30when_fuller`) triggered `SIGTRAP` (`rc = -5`) under `diff-stack-trap`.
- **Core-2 41-sample timings (`N = 2048` & `N = 8192`, 21 representative composed cases, `bench_results.json`):**
  - **vs `staged_clang_B256` (exact same stage DAG):** composed Rattle is **within 0.92x–1.02x of staged Clang on deep chains/ladders and shared DAGs (7/21 cases ≤1.005x and 11/21 >1.05x at N=8192; CMS-HCC 2.53x)**.
  - **vs best of 8 monolithic C experts (`{lanes, masks} x {raw, w64} x {gcc, clang-19}`):**
    - On `tier_10x` and balanced trees (`t100x_tree_*`, `unseen_*_tree_00`): **1.29x–4.40x** of best monolithic expert.
    - On deep chains/ladders (`t100x_chain_03/04/05`, `unseen_med_ladder_00`, `unseen_lrg_ladder_00`): **5.53x–22.98x** of best monolithic expert — and `staged_clang_B256` shows the *exact same* **5.89x–23.24x** gap, proving the overhead is the 4-input stage-boundary count (69–129 sequential stages), not per-stage Rattle codegen quality.
    - Notably, on `t100x_tree_02`, `clang-19 -O3` hit a >45 s compile-time blowup on 2 monolithic mask experts (`exp_masks_clang`, `exp_masks_clang_w64`) and 1 staged-Clang stage (`cstage_033`, which fell back to `gcc -O3`), whereas Rattle compiled and proved all 39 stages cleanly.

### Uncertain / Out of Scope
- **Monolithic `TPC-DS Q28` 37-broadcast runtime overhead** (`4.53x` vs best-of-8 under `fix_ab` vs `2.01x` under `current`) is unchanged because Q28 already compiles monolithically under `MAX_MONO_STEPS = 400`.
- **Stage ABI width:** Reusing the 4-input `opt_tail.emit_tail` ABI keeps the proof surface minimal and guarantees every arity-<=3 op fits in a stage, but forces deep linear chains with >3 live values to cut frequently (99–129 stages on `tier_100x` chains). Widening the stage ABI to 6–8 inputs or hoisting cross-stage constant tables is future work.
- **Unseen benchmark distribution:** The 24 post-freeze unseen cases (`seed = 20261231`) cover synthetic balanced trees, CASE ladders, and shared-subtree DAGs; real-world SQL queries with >4 input columns or non-int32 types require extending the column ABI.

---

## 2. Diagnosis & Design Summary

### Why Monolithic `fix_ab` Failed on `tier_10x` (8/10) and `tier_100x` (6/6)
Under `opt_tail.emit_tail`, 4 of 6 GPRs (`r9, rbx, rbp, r12`) hold input validity words `v0..v3`, leaving only **2 free GPRs** for intermediate validity words and rematerialization scratch:
- All 8 failing `tier_10x` cases exhaust GPRs at `galloc` (`free_g = 0`, 1–3 pinned validity words).
- All 6 failing `tier_100x` cases (1,171–1,185 raw nodes, 243–312 `if`s, depth 7–89, 20–32 shared subtrees) exhaust 32 vector registers without remat, and exhaust GPRs (`no scratch for remat` on 4/6, `6 available` on 2/6) with remat.

### Automatic DAG Splitter (`dag_split.py`) & Composition Engine (`compose_dag.py`)
- **Bottom-up greedy coarsening + top-down short-circuit** (`MAX_STAGE_STEPS = 250`, `MAX_MONO_STEPS = 400`, zero per-case tuning). Every IR op has arity <= 3, so every stage fits in <= 4 inputs, reusing the unmodified 4-input `opt_tail.emit_tail` ABI. Cuts prefer `if`/CASE boundaries.
- **Shared-subexpression policy (`share_subexprs=True`):** Subtrees referenced >= 2 times with >= 3 ops are materialized once into a virtual scratch buffer and read by consumers. Compared to recomputation (`share_subexprs=False`), this reduces total steps by **2.5–3.5x** on shared-subtree DAGs (e.g., `unseen_lrg_shared_00`: 337 steps with sharing vs >1,000 recomputed).
- **Linear-scan slot reuse:** Virtual buffers are assigned physical stack slots (`i32[256]` + `u16[16]` per slot, tiled at `B = 256` rows) by scanning stages in topological order and freeing dead source slots **after** assigning `dst` (preventing mutable/immutable borrow aliasing in Rattle).
- **O(1)-per-stage AnTT proof composition:**
  - Pure 0-axiom lemma `wrap32_cond` handles IF-rooted cut nodes without unfolding `wrap32` across branches.
  - Structural `refl` bridges (`eq_e_*`, `eq_ve_*`) link shared-subexpression buffers across stages.
  - Per-stage length hints + targeted `omega only (...)` + `subst (λ m. k < m) (sym l_s) hk` avoid `O(N^2)` context scans, proving 129-stage DAGs in 13.74 s at Rattle's default 50M step limit.

---

## 3. Formal Verification Results (39 / 39 Composed + 39 / 39 Monolithic)

### Recovery Summary by Suite

| Suite | `current` | `fix_ab` (mono) | **`case_split` (mono + composed)** | Notes |
|---|---:|---:|---:|---|
| Previously passing (`tier_1x`, `axis_*`, `real_chains`) | 33/37 | 37/37 | **37/37** (all mono) | Zero regression; all <= 400 steps |
| `tier_10x` | 0/10 | 2/10 | **10/10** (2 mono + 8 composed) | 100% recovery |
| `tier_100x` | 0/6 | 0/6 | **6/6** (all composed) | Up to 129 stages, 96% slot reduction |
| `real_cms_hcc_30when_fuller` | 0/1 | 0/1 | **1/1** (composed) | 5 stages, 3 slots, 2.36 s kernel thm |
| `unseen_med` (seed `20261231`) | — | 0/12 | **12/12** (all composed) | Post-freeze synthetic blind generalization (seed 20261231) |
| `unseen_lrg` (seed `20261231`) | — | 0/12 | **12/12** (all composed) | Post-freeze synthetic blind generalization (seed 20261231) |
| **Total composed-proved** | **0/39** | **0/39** | **39/39 (100%)** | All `spec_identical=True`, `run_rc=0` |

### Per-Case Proof Metrics

#### `tier_10x` (8 newly recovered; `t10x_tree_00` & `t10x_chain_06` stay monolithic)
| Case | Stages | VBufs -> Slots | Max Stage Steps | Total Steps | Kernel Thm (s) | Kernel Verdict (s) | Kernel RSS (MB) | Max Stage Wall (s) |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `t10x_tree_01` | 4 | 3 -> 3 (-0%) | 86 | 199 | 2.12 | 2.65 | 973.2 | 8.41 |
| `t10x_tree_02` | 4 | 3 -> 3 (-0%) | 101 | 191 | 2.23 | 2.80 | 991.9 | 8.47 |
| `t10x_tree_03` | 3 | 2 -> 2 (-0%) | 87 | 180 | 2.11 | 2.53 | 978.2 | 8.58 |
| `t10x_tree_04` | 3 | 2 -> 2 (-0%) | 94 | 170 | 2.13 | 2.59 | 958.1 | 8.29 |
| `t10x_chain_05` | 8 | 7 -> 4 (-43%) | 69 | 188 | 2.31 | 2.74 | 988.3 | 8.14 |
| `t10x_chain_07` | 3 | 2 -> 2 (-0%) | 106 | 142 | 2.30 | 2.55 | 965.2 | 9.23 |
| `t10x_chain_08` | 2 | 1 -> 1 (-0%) | 141 | 167 | 2.09 | 2.87 | 975.3 | 10.60 |
| `t10x_chain_09` | 3 | 2 -> 2 (-0%) | 136 | 165 | 2.15 | 2.57 | 954.3 | 10.31 |

#### `tier_100x` (6 / 6 newly recovered)
| Case | Stages | VBufs -> Slots | Max Stage Steps | Total Steps | Kernel Thm (s) | Kernel Verdict (s) | Kernel RSS (MB) | Max Stage Wall (s) |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `t100x_tree_00` | 39 | 38 -> 10 (-74%) | 107 | 1903 | 4.91 | 4.30 | 1195.5 | 8.89 |
| `t100x_tree_01` | 41 | 40 -> 9 (-78%) | 131 | 1840 | 5.13 | 4.40 | 1222.2 | 10.56 |
| `t100x_tree_02` | 39 | 38 -> 11 (-71%) | 116 | 1872 | 5.00 | 4.47 | 1216.1 | 9.57 |
| `t100x_chain_03` | 99 | 98 -> 5 (-95%) | 177 | 1953 | 12.66 | 6.51 | 1379.2 | 12.78 |
| `t100x_chain_04` | 129 | 128 -> 5 (-96%) | 125 | 2032 | 13.74 | 8.36 | 1459.0 | 9.41 |
| `t100x_chain_05` | 104 | 103 -> 5 (-95%) | 150 | 1984 | 15.76 | 7.52 | 1396.3 | 13.28 |

#### `real_cms_hcc_30when_fuller` (1 / 1 newly recovered)
| Case | Stages | VBufs -> Slots | Max Stage Steps | Total Steps | Kernel Thm (s) | Kernel Verdict (s) | Kernel RSS (MB) | Max Stage Wall (s) |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `real_cms_hcc_30when_fuller` | 5 | 4 -> 3 (-25%) | 225 | 692 | 2.35 | 3.02 | 1113.0 | 12.54 |

#### `unseen_med` (12 / 12, seed `20261231`)
| Case | Stages | VBufs -> Slots | Max Stage Steps | Total Steps | Kernel Thm (s) | Kernel Verdict (s) | Kernel RSS (MB) | Max Stage Wall (s) |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `unseen_med_tree_00` | 3 | 2 -> 2 (-0%) | 95 | 183 | 2.43 | 2.99 | 963.5 | 9.66 |
| `unseen_med_tree_01` | 4 | 3 -> 3 (-0%) | 100 | 209 | 2.65 | 2.86 | 977.3 | 10.61 |
| `unseen_med_tree_02` | 6 | 5 -> 5 (-0%) | 60 | 222 | 2.55 | 2.96 | 993.8 | 7.59 |
| `unseen_med_tree_03` | 6 | 5 -> 5 (-0%) | 53 | 194 | 2.68 | 3.01 | 984.1 | 7.46 |
| `unseen_med_ladder_00` | 26 | 25 -> 4 (-84%) | 78 | 514 | 3.00 | 3.76 | 1048.9 | 9.27 |
| `unseen_med_ladder_01` | 23 | 22 -> 4 (-82%) | 141 | 497 | 3.69 | 8.92 | 1042.8 | 12.79 |
| `unseen_med_ladder_02` | 31 | 30 -> 4 (-87%) | 72 | 575 | 3.30 | 7.80 | 1061.9 | 8.68 |
| `unseen_med_ladder_03` | 23 | 22 -> 4 (-82%) | 138 | 499 | 3.25 | 4.18 | 1052.9 | 10.94 |
| `unseen_med_shared_00` | 15 | 14 -> 7 (-50%) | 15 | 117 | 2.90 | 3.39 | 970.0 | 6.69 |
| `unseen_med_shared_01` | 17 | 16 -> 7 (-56%) | 16 | 143 | 2.85 | 3.03 | 985.5 | 6.61 |
| `unseen_med_shared_02` | 15 | 14 -> 5 (-64%) | 21 | 144 | 2.67 | 2.85 | 981.1 | 5.93 |
| `unseen_med_shared_03` | 17 | 16 -> 7 (-56%) | 21 | 164 | 3.00 | 3.18 | 983.0 | 6.17 |

#### `unseen_lrg` (12 / 12, seed `20261231`)
| Case | Stages | VBufs -> Slots | Max Stage Steps | Total Steps | Kernel Thm (s) | Kernel Verdict (s) | Kernel RSS (MB) | Max Stage Wall (s) |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `unseen_lrg_tree_00` | 15 | 14 -> 9 (-36%) | 107 | 802 | 3.10 | 3.07 | 1073.4 | 9.38 |
| `unseen_lrg_tree_01` | 22 | 21 -> 9 (-57%) | 93 | 945 | 3.92 | 3.41 | 1092.0 | 8.74 |
| `unseen_lrg_tree_02` | 22 | 21 -> 10 (-52%) | 95 | 906 | 3.70 | 3.48 | 1074.7 | 10.08 |
| `unseen_lrg_tree_03` | 19 | 18 -> 10 (-44%) | 106 | 874 | 3.93 | 3.27 | 1070.7 | 9.88 |
| `unseen_lrg_ladder_00` | 69 | 68 -> 5 (-93%) | 103 | 1257 | 5.77 | 5.74 | 1243.4 | 8.64 |
| `unseen_lrg_ladder_01` | 74 | 73 -> 4 (-95%) | 93 | 1283 | 5.85 | 6.08 | 1247.0 | 8.62 |
| `unseen_lrg_ladder_02` | 62 | 61 -> 5 (-92%) | 129 | 1240 | 5.99 | 4.89 | 1209.5 | 10.93 |
| `unseen_lrg_ladder_03` | 70 | 69 -> 5 (-93%) | 101 | 1318 | 6.10 | 6.27 | 1230.6 | 9.29 |
| `unseen_lrg_shared_00` | 42 | 41 -> 10 (-76%) | 20 | 337 | 4.42 | 3.94 | 1073.1 | 7.23 |
| `unseen_lrg_shared_01` | 39 | 38 -> 10 (-74%) | 21 | 315 | 4.27 | 4.00 | 1061.3 | 6.32 |
| `unseen_lrg_shared_02` | 41 | 40 -> 10 (-75%) | 16 | 338 | 4.50 | 3.67 | 1067.2 | 6.14 |
| `unseen_lrg_shared_03` | 31 | 30 -> 8 (-73%) | 56 | 341 | 3.72 | 3.42 | 1041.6 | 6.96 |

---

## 4. Negative-Control Mutation Tests (5 / 5 Killed)

Target: `t10x_tree_01` (4 stages, 3 slots), run through `rattle theorem` (`mutations.json`):

| Mutation | Fault Injected | Result | Failed Step | Theorem Time (s) |
|---|---|---|---|---:|
| `mut_wrong_cut_val` | Route original `col 0` instead of cut value across a stage boundary | **KILLED** | `theorem` | 2.33 |
| `mut_validity_mixup` | Route original `col 0` validity instead of cut validity across a cut | **KILLED** | `theorem` | 2.51 |
| `mut_wrong_case_arm` | Swap two scratch inputs routed into a CASE/IF arm stage | **KILLED** | `theorem` | 2.27 |
| `mut_stale_buf_reuse` | Overwrite a live scratch slot before its consumer reads it | **KILLED** | `theorem` | 2.33 |
| `mut_tail_offby1` | Loop condition `off + 16 < n` instead of `off < n` (drops last 16 rows) | **KILLED** | `theorem` | 2.39 |
| **Kill rate** | — | **5 / 5 (100%)** | — | — |

---

## 5. Core-2 Runtime Benchmarks (41 Samples, `taskset -c 2`)

All 21 representative composed cases (all 8 `tier_10x`, all 6 `tier_100x`, `real_cms_hcc_30when_fuller`, and 6 representative unseen cases across tree/ladder/shared topologies) timed on Core 2 (`41` samples, median ns/row with IQR in parentheses) against `staged_clang_B256` (exact same stage DAG) and all 8 monolithic C experts (`{lanes, masks} x {raw, w64} x {gcc, clang-19}`).

Monolithic baselines on previously passing cases (for reference, from `register_pressure_review/RESULTS.md`): `t10x_tree_00` (`fix_a`: `1.104x` vs best-of-8 at N=8192), `t10x_chain_06` (`fix_a`: `1.250x`), `real_cms_hcc_30when_factored` (`fix_ab`: `2.170x`), `real_tpcds_q28_6bucket` (`current`: `2.010x`, `fix_ab`: `4.528x`). All 21 cases below fail monolithic `current` and `fix_ab`.

| Case | St | Sl | Comp @2048 (IQR) | Staged Clang @2048 | Best-of-8 Mono @2048 | Comp @8192 | Staged Clang @8192 | Best-of-8 Mono @8192 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `t10x_tree_01` | 4 | 3 | 2.468 (0.994) | 2.627 (0.94x) | 1.169 (2.11x, `exp_lanes_clang_w64`) | 2.722 | 2.724 (1.00x) | 1.189 (2.29x) |
| `t10x_tree_02` | 4 | 3 | 1.437 (0.110) | 1.384 (1.04x) | 0.797 (1.80x, `exp_lanes_clang`) | 1.482 | 1.349 (1.10x) | 0.773 (1.92x) |
| `t10x_tree_03` | 3 | 2 | 1.574 (0.236) | 1.546 (1.02x) | 1.138 (1.38x, `exp_lanes_clang`) | 1.485 | 1.337 (1.11x) | 1.062 (1.40x) |
| `t10x_tree_04` | 3 | 2 | 1.350 (0.070) | 1.140 (1.18x) | 0.868 (1.56x, `exp_masks_clang_w64`) | 1.335 | 1.120 (1.19x) | 0.869 (1.54x) |
| `t10x_chain_05` | 8 | 4 | 1.722 (0.115) | 1.720 (1.00x) | 0.666 (2.59x, `exp_lanes_clang_w64`) | 1.765 | 1.729 (1.02x) | 0.689 (2.56x) |
| `t10x_chain_07` | 3 | 2 | 1.148 (0.030) | 0.875 (1.31x) | 0.551 (2.08x, `exp_masks_clang_w64`) | 1.131 | 0.876 (1.29x) | 0.566 (2.00x) |
| `t10x_chain_08` | 2 | 1 | 1.202 (0.040) | 1.123 (1.07x) | 0.923 (1.30x, `exp_lanes_clang_w64`) | 1.194 | 1.124 (1.06x) | 0.924 (1.29x) |
| `t10x_chain_09` | 3 | 2 | 1.216 (0.086) | 1.056 (1.15x) | 0.748 (1.63x, `exp_lanes_clang_w64`) | 1.228 | 1.032 (1.19x) | 0.751 (1.63x) |
| `real_cms_hcc_30when_fuller` | 5 | 3 | 5.083 (0.266) | 1.992 (2.55x) | 1.567 (3.24x, `exp_lanes_clang`) | 5.035 | 1.989 (2.53x) | 1.568 (3.21x) |
| `t100x_tree_00` | 39 | 10 | 16.440 (1.003) | 14.777 (1.11x) | 4.832 (3.40x, `exp_lanes_clang_w64`) | 22.574 | 20.872 (1.08x) | 5.129 (4.40x) |
| `t100x_tree_01` | 41 | 9 | 15.443 (0.506) | 13.954 (1.11x) | 3.746 (4.12x, `exp_lanes_clang`) | 15.404 | 13.902 (1.11x) | 3.803 (4.05x) |
| `t100x_tree_02` | 39 | 11 | 16.163 (0.295) | 14.484 (1.12x) | 7.330 (2.21x, `exp_lanes_clang_w64`) | 16.039 | 14.593 (1.10x) | 7.734 (2.07x) |
| `t100x_chain_03` | 99 | 5 | 21.282 (0.465) | 21.362 (1.00x) | 1.394 (15.27x, `exp_lanes_clang_w64`) | 21.260 | 21.334 (1.00x) | 1.399 (15.19x) |
| `t100x_chain_04` | 129 | 5 | 24.442 (0.352) | 24.698 (0.99x) | 1.063 (22.98x, `exp_masks_clang_w64`) | 24.852 | 25.310 (0.98x) | 1.089 (22.82x) |
| `t100x_chain_05` | 104 | 5 | 22.723 (1.009) | 22.349 (1.02x) | 1.658 (13.70x, `exp_lanes_clang_w64`) | 22.488 | 22.338 (1.01x) | 1.691 (13.30x) |
| `unseen_med_tree_00` | 3 | 2 | 1.544 (0.299) | 1.206 (1.28x) | 0.945 (1.63x, `exp_lanes_gcc_w64`) | 1.478 | 1.173 (1.26x) | 0.909 (1.63x) |
| `unseen_med_ladder_00` | 26 | 4 | 10.144 (0.251) | 10.833 (0.94x) | 1.833 (5.53x, `exp_lanes_clang_w64`) | 10.124 | 10.802 (0.94x) | 1.829 (5.54x) |
| `unseen_med_shared_00` | 15 | 7 | 4.046 (0.109) | 4.188 (0.97x) | 0.837 (4.83x, `exp_lanes_clang`) | 3.989 | 4.175 (0.96x) | 0.837 (4.77x) |
| `unseen_lrg_tree_00` | 15 | 9 | 6.773 (0.410) | 6.207 (1.09x) | 4.430 (1.53x, `exp_lanes_clang`) | 6.609 | 6.372 (1.04x) | 4.461 (1.48x) |
| `unseen_lrg_ladder_00` | 69 | 5 | 14.520 (0.317) | 14.709 (0.99x) | 1.733 (8.38x, `exp_lanes_clang_w64`) | 15.532 | 15.840 (0.98x) | 1.867 (8.32x) |
| `unseen_lrg_shared_00` | 42 | 10 | 6.149 (0.642) | 6.441 (0.95x) | 2.550 (2.41x, `exp_lanes_gcc_w64`) | 5.931 | 6.431 (0.92x) | 2.535 (2.34x) |

*Note on `t100x_tree_02`:* `clang-19 -O3` exceeded the 45 s per-file compile timeout on `exp_masks_clang`, `exp_masks_clang_w64`, and `cstage_033` (which fell back to `gcc -O3` for that single stage); the remaining 6 monolithic experts compiled and ran normally.

---

## 6. Exact Theorem Statement & Trust Boundary

Every composed binary proves the **exact unmodified whole-expression postcondition** `specs.case_batch_post` on `kernel::case_batch`:
- **Preconditions:** `length c0 == n`, `length c1 == n`, `length c2 == n`, `length c3 == n`, `length out == n`, `n % 16 == 0`, and validity bitmask slices `v0..v3, outv` have length `n / 16`.
- **Postcondition:** For every row `0 <= k < n`:
  - `out[k] == wrap32(eval_val(E, c0[k], c1[k], c2[k], c3[k], bit(v0, k), ..., bit(v3, k)))`
  - `bit(outv, k) == eval_valid(E, c0[k], c1[k], c2[k], c3[k], bit(v0, k), ..., bit(v3, k))`
  where `E` is the **unmodified original whole expression** (verified byte-for-byte via `spec_identical=True`).
- **Trust boundary:**
  1. Released Rattle compiler/verifier (`rattle@3237c1496`, `sha256: f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`), its x86-64/AVX-512 instruction semantics, and its AnTT kernel.
  2. The original whole-expression specification generator (`specs.case_batch_post`).
  3. Caller ABI obligations: `n % 16 == 0`, non-overlapping output buffers, and Rattle's `%r15` stack-limit convention (empirically verified via 4/4 `SIGTRAP` on `diff-stack-trap`, plus 4,368 differential runs / 1,223,040 rows / 0 mismatches).

---

## 7. Prior Art & Context

This study applies established compiler and verification techniques to Rattle's AVX-512 expression compiler rather than claiming algorithmic novelty:
- **Expression-tree register allocation & scheduling:** Sethi & Ullman (1970); Ershov (1958).
- **Live-range buffer/register reuse:** Belady (1966); Chaitin et al. (1981); Poletto & Sarkar (1999) linear-scan allocation.
- **Tiled vectorized expression evaluation:** Boncz, Zukowski & Nes (Vectorwise / MonetDB/X100, 2005); Raasveldt & Mühleisen (DuckDB).
- **Compositional verified compilation & frame reasoning:** Leroy (CompCert, 2009); Reynolds (Separation Logic, 2002).
