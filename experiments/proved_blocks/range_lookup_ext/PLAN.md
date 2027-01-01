# Study 4b Plan — Extended Verified Range-Lookup Pass (Gapped Ranges + Non-Zero Constant ELSE)

**Branch:** `study/range-lookup-ext` (stacked on the single-stage CSE fix)
**Status:** FROZEN before implementation and before post-freeze held-out generation.
**Post-freeze held-out seed:** `2026123111` (new seed, never used in Studies 1–4).
**Verifier:** Released `rattle` (`sha256: f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`, default 50M step limit, 0 axioms/admits/escapes, `BLOCKS_CACHE=$BLOCKS_CACHE`). No new instructions (e.g. `vpermd`) and no modifications to the verifier or `.antt` libraries.

---

## 1. Research Questions

1. **Gapped / non-contiguous ranges:** In Study 4, `unseen_rl_tiered_pricing_14` (14 disjoint buckets with 7 explicit gaps, all sharing a common additive adjustment `adj`) ran at **1.90×** vs Best8(orig) (**1.59×** speedup over CSE-only `prestage_simplify`), versus **0.95–1.24×** on contiguous tables. Can we close the gapped-range penalty by:
   - (a) factoring `adj` across gapped runs (comparing gated in-union lowering `add(inner_base, gated_adj)` vs single-tree lowering with verified in-stage CSE `opt_c=True` in `ImprovedOptC`/`wide_stage`), and
   - (b) proving equivalence against the unmodified original whole-expression spec with 0 axioms?
2. **Non-zero constant `ELSE d`:** Can we extend the range-lookup rewriter and AnTT proof emitter to handle arbitrary constant `ELSE d_i` (including mixed `d_i` across terms and `INT32_MIN`/`INT32_MAX` wrap-around) via exact `wrap32` constant-offset adjustment `D = wrap32(sum d_i)`, `delta_k = wrap32(D - d_k)`, preserving exact Spark/Arrow NULL semantics while strictly rejecting `ELSE NULL` and `ELSE col`?

---

## 2. Architecture (Untrusted Rewriter + Machine-Checked Equivalence Proofs)

1. **Untrusted rewriter (`range_lookup_ext.py`):**
   - Recognizes disjoint single-column range-guarded terms with any constant `ELSE const(d_i)` (for bounded `gt_lt`/`lt_gt`, both outer and inner `ELSE` must be identical `const(d_i)`). Strictly rejects non-constant `ELSE` (`col`, `add`, etc.) and overlapping ranges.
   - Computes `D = wrap32(sum d_i)` and per-term `delta_k = wrap32(D - d_k)`, folding `delta_k` into `const` bases so common `+ adj` terms still factor cleanly.
   - Supports two gapped-range lowerings for ablation:
     - `single_tree_cse`: single balanced threshold dispatch tree over contiguous runs + gaps (minimum `B + G - 1` compares), compiled with verified in-stage CSE (`opt_c=True` in `ImprovedOptC`) so shared `adj` is evaluated once per tile.
     - `gated_union`: factors `adj` across a gapped span as `add(inner_base, gated_adj)` where `gated_adj` dispatches `adj` on merged non-gap runs and `const(0)` on gaps (with `opt_c=True` so `adj` is evaluated once).
   - Emits a structured proof certificate DAG consumed by `emit_range_proof_ext.py`.
2. **Proof emitter (`emit_range_proof_ext.py`):**
   - Emits `kernel/specs.antt` byte-identical to `emit_nullable.emit_specs(orig_expr)`.
   - Proves `rl_case_row == S.case_row` and `rl_valid_row == S.valid_row` by partitioning `ℤ` at all sorted finite thresholds, handling `b_col == false` (evaluating both sides to `wrapped 32 D` and `true`), gap intervals (`wrapped 32 D` and `true`), and bucket intervals (folding `m - 1` constant `d_j` leaves into `delta_k` via pure `ℤ` `wrapped 32` associativity/commutativity lemmas).
3. **Verified in-stage CSE in `ImprovedOptC` (`wide_stage.py` / `improved_opt.py`):**
   - Restores `OptC`'s existing verified `opt_c=True` CSE eligibility scan inside `ImprovedOptC._plan_body` (opt-in via `opt_c=True`, with automatic fallback to `opt_c=False` if register allocation declines), keeping 100% of existing `opt_c=False` behavior unchanged.

---

## 3. Preregistered Predictions & Kill Criteria

| ID | Prediction | Pass Criterion | Kill Criterion |
|---|---|---|---|
| **P1 (End-to-End Soundness)** | Every firing target + held-out case proves cold E2E via released `rattle verdict` against byte-identical original `specs.antt`, with 0 diff mismatches (31,360 rows each) + `SIGTRAP` + boundary NumPy diff (0 mismatches). | 100% pass rate on all firing cases. | Any spec mismatch, verifier escape, or differential mismatch. |
| **P2 (Gapped-Range Closing)** | On `unseen_rl_tiered_pricing_14`, the extended lowering reduces runtime vs Study 4's `1.596 ns/row` (`1.90×` vs Best8(orig)) to `<= 1.25 ns/row` (`<= 1.50×` vs Best8(orig), `>= 1.25×` faster than Study 4 RL, `>= 2.0×` faster than CSE-only `prestage_simplify` at `2.543 ns/row`). | Ratio vs Best8(orig) `<= 1.50×` and speedup vs Study 4 RL `>= 1.25×` at `N=8192`. | Ratio vs Best8(orig) `> 1.65×` or speedup vs Study 4 RL `< 1.10×`. |
| **P3 (Post-Freeze Held-Out Generalization, seed `2026123111`)** | All 4 realistic post-freeze held-out shapes (2 gapped with shared `adj`, 2 non-zero constant `ELSE d`, including mixed `d_i` and `INT32` edge thresholds) fire, prove cold in `<= 60 s` / `<= 2.0 GB` RSS, and achieve `>= 1.8×` speedup over CSE-only `prestage_simplify` at `N=8192`; all 3 non-firing controls (`ELSE col`, `ELSE NULL`-equivalent nullable expr, overlapping gapped ranges) have 0 groups rewritten. | 4/4 firing cases prove cold & `>= 1.8×` vs PS; 0/3 non-firing controls fire. | Any firing case fails proof or `< 1.3×` vs PS, or any non-firing control fires. |
| **P4 (Firing-Rate Audit)** | Fires on 100% of realistic bucketed-sum shapes (Study 4 + Study 4b, including gapped and non-zero constant `ELSE d`), 0% on non-bucketed SQL shapes, 0% on synthetic suites (`case_split` + `prestage_simplify`), and 0% on non-firing controls. | 0 false positives on non-bucketed SQL, synthetic suites, and controls. | Any false positive on synthetic suites or non-firing controls. |
| **P5 (Negative Controls)** | 5/5 soundness negative controls (`neg_wrong_gap_boundary`, `neg_wrong_offset_d`, `neg_else_null_forced_to_d`, `neg_overlap_after_gap_merge`, `neg_int32_edge`) fire and are rejected at `rattle theorem`. | 5/5 rejected at `rattle theorem`. | Any negative control accepted by `rattle verdict`. |

---

## 4. Benchmarking & Reporting Protocol

- Core-2 timing (`taskset -c 2`), 41 samples at `N=2048` and `N=8192`.
- Save all raw 41-sample arrays in `study4b_results.json` and compute 2000-resample percentile bootstrap 95% CIs (fixed seed `20261231`).
- Compare every firing case against: (1) CSE-only `prestage_simplify` baseline, (2) Study 4 RL baseline (where applicable), (3) Staged Clang (orig), (4) Best-of-8 monolithic C experts compiled from **original** expression, and (5) Best-of-8 monolithic C experts compiled from **rewritten** expression (apples-to-apples codegen ratio).
