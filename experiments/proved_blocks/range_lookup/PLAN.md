# Study 4 Plan — Verified Range-Lookup & Bucket-Dispatch Pass

**Status:** Frozen before implementation.
**Branch:** `study/range-lookup`
**Verifier:** Released `rattle` (`$RATTLE_BIN`, `sha256: f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`, default 50M step limit, 0 axioms/admits/escapes, `BLOCKS_CACHE=$BLOCKS_CACHE`).
**Post-freeze held-out seed:** `2026123107` (locked here; held-out suite generated only after this plan commit).

---

## 1. Problem Statement

On additive sums of mutually exclusive range-guarded SQL `CASE` terms such as `real_cms_hcc_30when_fuller` (347 raw / 212 CSE nodes, 4 stages) and `unseen_ps_buckets_16` (197 raw / 117 CSE nodes, 2 stages):
- Path-sensitive simplification (`prestage_simplify`) eliminates **0** branches because each range term is an independent summand rather than nested inside an `if-else` spine.
- Staged AVX-512 compilation executes ~29–58 redundant range comparisons, per-term blends, `vpaddd`+`vpandd` validity joins, and multi-stage scratch-buffer loads/stores.
- Result: Rattle runs at **4.83 ns/row** on `real_cms_hcc_30when_fuller` (**3.18×** vs best-of-8 monolithic C experts at 1.52 ns/row) and **2.79 ns/row** on `unseen_ps_buckets_16` (**3.62×** vs 0.77 ns/row).

---

## 2. Architecture & Correctness Route

1. **Untrusted Range-Lookup Rewriter (`range_lookup.py`):**
   - Walks the expression DAG bottom-up. At any `add` tree:
     - Flattens additive summands while recording exact tree structure.
     - Recognizes zero-else range-guarded terms on column `c ∈ {0..3}`:
       - Bounded `[lo, hi]`: `if (c > lo-1) then (if (c < hi+1) then hit else 0) else 0` (either guard order)
       - Half-open `[lo, +∞)` or `(-∞, hi]` with `else const(0)`.
     - Strictly rejects terms whose `else` is not `const(0)` (e.g., `ELSE NULL`, `ELSE col(k)`, `ELSE const(d != 0)`).
     - Groups recognized terms by column `c`. For any group with `k >= 2` terms:
       - Checks `lo_i <= hi_i` and strict pairwise disjointness `hi_i < lo_{i+1}` after sorting.
       - If **any** pair overlaps, **does not fire** on that group.
     - For each provably disjoint group:
       - Partitions sorted intervals into contiguous runs; within any contiguous run where all `hit_j` share a common additive operand `adj` (`hit_j = base_j + adj` or `adj + base_j`), factors `adj` out so the inner dispatch selects over `base_j` (yielding pure constant leaves with zero validity instructions in `emit_nullable.py`).
       - Inserts explicit `const(0)` gap entries between non-contiguous intervals.
       - Emits a balanced binary threshold dispatch tree (`O(log k)` blend depth) wrapped by outer lower/upper bounds on `c` with `else const(0)`.
     - Supports multiple column groups and mixed non-range additive terms in the same sum (via verified AC-reordering).
   - Feeds the rewritten expression into the existing `prestage_simplify` + `scalable_pipeline` (wide stages + verified proof cache).

2. **End-to-End Machine-Checked Equivalence Proof (`emit_range_proof.py`):**
   - Top-level `kernel/specs.antt` is **byte-identical** to `emit_nullable.emit_specs(orig_expr)`.
   - Proves `rl_eq_orig_val` and `rl_eq_orig_valid` over all `(c0..c3 : ℤ) (b0..b3 : Bool)` using pure `ℤ` / `Bool` reasoning (0 axioms, 0 admits, 0 escapes):
     - `b_c = false`: every range term and the dispatch reduce to `const(0)` (`val = 0, valid = true`).
     - `b_c = true`: splits `ℤ` at the sorted thresholds `t_0 < ... < t_r`. On each elementary interval `J`, every comparison in the original terms and the dispatch is statically decided via `ltb_ℤ` transitivity; non-matching terms collapse to `0` (`valid = true`) and vanish via `wrap32` additive identity and `Bool` `&&` identity, leaving exact equality with the unique matching arm (or `0` on gaps/tails).
   - Chains `Simp ≡ RL` (from `prestage_simplify`) with `RL ≡ Orig` via path transitivity (`∙`) into `case_batch-returns`.

---

## 3. Benchmarks & Evaluation Protocol

1. **Primary Targets (4 in-repo expressions):**
   - `real_cms_hcc_30when_fuller` (target; pass fires)
   - `unseen_ps_buckets_16` (target; pass fires)
   - `real_cms_hcc_30when_factored` (in-repo CMS-HCC variant; already nested ladder — non-firing control)
   - `real_cms_hcc_12when_cont` (in-repo CMS-HCC variant; already nested ladder — non-firing control)
2. **Post-Freeze Held-Out Suite (seed `2026123107`):**
   - 4 realistic bucketed-sum shapes (pass fires):
     - `unseen_rl_risk_score_20`: 20-band risk-score table with demographic adjustment
     - `unseen_rl_tax_brackets_10`: 10-band marginal tax bracket lookup sum
     - `unseen_rl_age_income_2col`: two-column group (8 age bands on `c0` + 8 income bands on `c1` summed)
     - `unseen_rl_tiered_pricing_14`: 14 disjoint non-exhaustive quantity bands with gaps
   - 3 negative non-firing controls (pass MUST NOT fire):
     - `unseen_rl_ctrl_overlap_10`: overlapping range guards
     - `unseen_rl_ctrl_else_null_10`: disjoint ranges with nullable `ELSE col(3)`
     - `unseen_rl_ctrl_else_nonzero_10`: disjoint ranges with `ELSE const(5)`
3. **Firing-Rate Audit (Realistic vs Synthetic):**
   - Measure how often the pass fires across realistic bucketed-sum shapes vs existing synthetic suites (`scalable_pipeline` / `case_split` / `prestage_simplify` / `joint_partitioner`).
4. **Baselines & Timing:**
   - Compare: (a) Range-Lookup + Prestage-Simplify Rattle, (b) Prestage-Simplify Rattle (no range-lookup), (c) best-of-8 monolithic C experts compiled from **original** expression, (d) best-of-8 monolithic C experts compiled from **rewritten** expression (fairness), and (e) staged Clang.
   - Timing: `taskset -c 2`, **41 samples** at `N=2048` and `N=8192`, reporting median and 95% bootstrap/order-statistic CIs.
   - Proofs: report **cold** wall time and peak RSS (empty cache), and label **warm** separately.
   - Differential: `diff`, `diff-fast` (31,360 rows, 0 mismatches), and `diff-stack-trap` (`SIGTRAP`).
5. **Soundness Negative Controls (5/5 must be rejected at `rattle theorem`):**
   - `neg_overlapping_range`: force range-lookup rewrite on overlapping ranges
   - `neg_wrong_table_entry`: corrupt one bucket's output constant
   - `neg_off_by_one_boundary`: shift one threshold by +1
   - `neg_null_mishandling`: drop outer NULL/bounds guard so NULL `c0` returns a bucket arm instead of `0`
   - `neg_wrong_else`: rewrite an `ELSE const(5)` / nullable-ELSE term as if `ELSE 0`

---

## 4. Preregistered Predictions & Kill Criteria

| ID | Prediction | Kill / Failure Criterion |
|---|---|---|
| **P1 (End-to-End Soundness)** | All firing targets + held-out cases prove cold E2E against byte-identical original `specs.antt` at default 50M step limit, 0 diff mismatches, `SIGTRAP` clean | Any proof failure, spec drift, or differential mismatch |
| **P2 (CMS-HCC & Buckets Speedup)** | On `real_cms_hcc_30when_fuller` and `unseen_ps_buckets_16`, range-lookup cuts runtime by **>= 2.0×** vs prestage-only Rattle and brings ratio vs best-of-8 original-expr monolithic Clang below **1.75×** (down from 3.18× and 3.62×) | Speedup < 1.5× or ratio vs original-expr Clang remains > 2.2× |
| **P3 (Held-Out Generalization)** | All 4 realistic held-out bucketed-sum shapes fire, prove E2E cold, and beat prestage-only Rattle by **>= 1.5×**; all 3 non-firing controls have **0** groups rewritten | Any non-firing control fires, or median held-out speedup < 1.3× |
| **P4 (Proof Cost)** | Cold proof time for all targets and held-out cases <= **60 s** and peak RSS <= **2.0 GB** | Cold proof time > 120 s or RSS > 4 GB |
| **P5 (Negative Controls)** | **5/5** soundness negative controls rejected by released `rattle theorem` | Any negative control accepted |
