# Study 1 Plan — Verified Cross-Branch Simplification Before Staging

**Branch:** `study/prestage-simplify`
**Frozen before implementation.**

## 1. Problem & Hypothesis

In `scalable_pipeline`, wide K-input stages closed roughly half the runtime gap to monolithic C experts on deep chains (`t100x_chain_04`: 23.14x → 12.43x vs best-of-8 monolithic Clang at N=8192). Crucially, wide staged Clang suffered nearly the same slowdown as wide Rattle (only 1.2–1.4x faster than wide Rattle), showing that **stage boundaries themselves** block cross-branch simplifications (dominating-condition range pruning, dead-arm elimination, global CSE, and constant/identity folding).

**Hypothesis:** Running an untrusted pre-stage simplifier over the whole nullable expression DAG—combining structural hash-consing (CSE), nullable path-sensitive range/validity propagation, identical-arm merging, and validity-preserving constant/identity folding—and proving `simp_expr ≡ orig_expr` (for both value and validity) inside Rattle's kernel theorem against the byte-identical unmodified whole-expression `specs.antt` will:
1. Collapse deep 100x chains from 16–21 wide stages down to **1–3 stages** (often 1 single stage).
2. Close the Core-2 runtime gap to best-of-8 monolithic C experts on deep chains from **2.2x–12.4x** down to **≤ 2.0x** (and beat wide staged Clang substantially).
3. Reduce CMS-HCC (`real_cms_hcc_30when_fuller`) node count via global CSE across the 30 repeated arms and reduce its stage count and runtime.

## 2. Architecture (Route b: Proved Equivalence Chained in Kernel Theorem)

1. **Untrusted Pre-Stage Simplifier (`simplify_dag.py`):**
   - Operates strictly within the existing nullable AST grammar (`col`, `const`, `add`, `sub`, `mul`, `if (gt|lt col imm) T F`).
   - Abstract domain per column `k`: `(bstate, lo, hi)` with `bstate ∈ {"any", "true", "false"}`:
     - `"false"`: `b_k ≡ false`
     - `"true"`: `b_k ≡ true` and `(lo is None or c_k ≥ lo)` and `(hi is None or c_k ≤ hi)`
     - `"any"`: `b_k ≡ true → (lo is None or c_k ≥ lo) ∧ (hi is None or c_k ≤ hi)`
     - Key nullable contradiction rule: when `bstate == "any"` and `lo > hi`, `b_k ≡ false` is derived.
   - Rewrites: dead/decided branch elimination, identical-arm merging (`if c x x → x`), validity-preserving algebraic identities (`x + 0`, `0 + x`, `x - 0`, `x * 1`, `1 * x`), wrapping constant folding (`const a op const b`), and global structural hash-consing (CSE).
   - Emits a structured proof certificate DAG recording every rewrite step.

2. **AnTT Proof Certificate Emitter (`emit_equiv_proof.py`):**
   - Emits machine-checked AnTT lemmas inside `kernel/proofs.antt`:
     - `simp_eq_orig_val : (c0..c3 : ℤ) (b0..b3 : Bool) → Simp.case_row c0..3 b0..3 ≡ S.case_row c0..3 b0..3`
     - `simp_eq_orig_valid : (c0..c3 : ℤ) (b0..b3 : Bool) → Simp.valid_row c0..3 b0..3 ≡ S.valid_row c0..3 b0..3`
   - Uses only pure mathematical `ℤ` and `Bool` reasoning (`grind`, `omega`, `bool_cases`, `rw`, `modulo-*`) — **0 axioms, 0 admits, 0 escapes, default 50M step limit**.

3. **Composed Kernel Integration (`prestage_pipeline.py`):**
   - `kernel/specs.antt` is **byte-identical** to `emit_nullable.emit_specs(orig_expr, ...)`.
   - `simp_expr` is compiled via `scalable_pipeline` (wide stages + verified proof cache + flat or hierarchical composition; when `n_stages == 1`, `kernel::case_batch` calls the single stage directly without scratch buffers or chunk-loop overhead).
   - `kernel/proofs.antt` chains the stage composition proof with `simp_eq_orig_val` and `simp_eq_orig_valid` to prove `S.case_batch_post`.

## 3. Preregistered Predictions

- **P1 (Stage & Node Reduction):** On `t100x_chain_03/04/05`, `unseen_lrg_ladder_00`, `unseen_med_ladder_00`, node counts shrink by **≥ 3.5x** (≥ 14x on `t100x_chain_03/04/05`), and stage counts drop from 7–21 wide stages to **1–3 stages**.
- **P2 (Core-2 Runtime Gap Closure):** At N=2048 and N=8192 on `taskset -c 2` (41 samples):
  - `t100x_chain_03/04/05` improve from 10.4–13.4 ns/row to **≤ 2.5 ns/row** (within **≤ 2.2x** of best-of-8 monolithic C experts, down from 10–12.4x), beating 4-input `case_split`, unsimplified wide pipeline, and wide staged Clang.
  - `unseen_lrg_ladder_00` and `unseen_med_ladder_00` improve by **≥ 2.5x** over the unsimplified wide pipeline.
  - `real_cms_hcc_30when_fuller` shrinks from 347 → ≤ 160 nodes and improves runtime over unsimplified wide pipeline.
- **P3 (Proof Cost):** End-to-end `rattle verdict` (default 50M step limit, 0 axioms) succeeds on all 6 target cases + post-freeze unseen suite with peak RSS **≤ 2.0 GB** and cold proof time **≤ 120 s** per case.
- **P4 (Negative Controls):** 100% (4/4) of injected unsound rewrites are **rejected** by `rattle theorem`:
  1. `mut_wrong_branch`: flip a pruned branch to take the wrong arm.
  2. `mut_unsound_mul0_nullable`: rewrite `mul x (const 0) → const 0` on a nullable `x` (breaks validity).
  3. `mut_off_by_one_bound`: treat `c > k` false-branch as `c < k` instead of `c ≤ k`, pruning a live `c == k` arm.
  4. `mut_wrong_const_fold`: add +1 to a folded constant.
- **P5 (Differential Testing):** 0 mismatches across ≥ 31,360 rows per binary (both `diff` and `diff-fast`) plus `SIGTRAP` stack-guard trap on every extracted ELF.

## 4. Post-Freeze Unseen Suite

After this plan is frozen and committed, generate a fresh blind suite `unseen_prestage_cases.json` with recorded seed **`2026123101`** containing 6 diverse unseen nullable expressions (deep ladders with mixed ranges, nested diamonds with shared subexpressions, constant-foldable arithmetic chains, and CMS-like multi-bucket sums) and run the full pipeline + differential + Core-2 benchmarks on them without tuning.

## 5. Kill Criteria

We abandon or pivot the approach if:
- **K1:** Equivalence proof elaboration hits Rattle's 50M step limit on any of the 6 target cases.
- **K2:** Any unsound rewrite mutation passes `rattle theorem`.
- **K3:** Simplified wide Rattle fails to achieve at least **2.0x** Core-2 speedup over unsimplified wide Rattle on the 3 `t100x_chain` cases.
