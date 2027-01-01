# Preregistered Plan: General CASE/IF Expression DAG Splitting & End-to-End Composed Proofs

**Branch:** `study/case-split` (branched from an earlier revision of `main`)
**Toolchain:** Released `rattle@3237c1496` (`$RATTLE_BIN`, SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`), unmodified, default limits.
**Hard Rules:**
- Every proved pipeline is proved against the **unmodified original whole-expression spec** (`specs.case_batch_post`, `case_row`, `valid_row` from `emit_nullable.py`), at default Rattle limits.
- Zero `axiom`, `admit`, `sorry`, `postulate`, or `RattleAssembly` escapes. Fallback execution never counts as proof.
- Timing protocol: `taskset -c 2`, 41 samples (median + IQR reported), `N = 2048` and `N = 8192` rows, 16 GiB RAM / 8 cores.
- Prior art (no novelty claims): Sethi–Ullman (JACM 1970) expression scheduling, Belady (IBM SJ 1966) / Chaitin graph-coloring buffer slot reuse, Vectorwise (Boncz et al., CIDR 2005) / DuckDB (Raasveldt & Muehleisen, SIGMOD 2019) mini-batch staged execution, CompCert / Rideau–Leroy (CC 2010) translation validation, and separation-logic frame rules (O'Hearn et al., CSL 2001; Reynolds, LICS 2002).

---

## 1. Pre-Study Diagnosis of Monolithic Failures (`fix_ab`)

With `fix_ab` (Sethi–Ullman IF-arm scheduling + leaf-constant rematerialization), the 6-GPR pool allocates 4 GPRs (`r9, rbx, rbp, r12`) to the 4 input column validity words `v0..v3`, leaving only **2 GPRs** for intermediate validity words and constant-remat scratch:

- **`tier_10x` (2/10 pass, 8/10 fail):** `t10x_tree_00` (108 steps) and `t10x_chain_06` (171 steps) pass. All 8 failures (`t10x_tree_01..04`, `t10x_chain_05`, `t10x_chain_07..09`) use all 4 columns (`vcols=[0,1,2,3]`), have 16–30 `if` nodes (depth 4–10), and exhaust GPRs at `galloc` (`free_g=0`, 1–3 pinned intermediate validity words).
- **`tier_100x` (0/6 pass, 6/6 fail):** All 6 cases (`t100x_tree_00..02`, `t100x_chain_03..05`) have 1,171–1,185 raw AST nodes (321–809 post-simplification), 243–312 `if` nodes (depth 7–89), 20–32 non-trivial shared structural subtrees, and >30 constants. Without remat, all 6 exhaust 32 vector registers (`free_v=0`); with `remat_all=True`, 4/6 immediately hit `general registers exhausted (no scratch for remat)` and 2/6 hit `general registers exhausted (6 available)` at `galloc`.
- **`real_chains` (6/6 pass) & previously passing tiers (`tier_1x` 10/10, `axis_*` 21/21):** All pass monolithically with `fix_ab`. For CMS-HCC 30-WHEN, the unfactored conjunction-expanded tree has exponential size (2^30) because the IR has no boolean `AND` combinator; we also test a fuller non-factored 30-WHEN form expressible in the IR (independent per-WHEN band checks combined via a staged/nested accumulator) alongside the 6 canonical real chains.

---

## 2. General Automatic DAG Splitter & Composition Design

1. **Bottom-up greedy coarsening partitioner (automatic, zero per-case tuning):**
   - Global parameters: `MAX_STAGE_STEPS = 250` (keeps every stage well below the ~1,300-step monolithic proof wall and under ~1.5 GB proof RSS), `MAX_MONO_STEPS = 400` (expressions that compile monolithically with `fix_ab` and `<= 400` steps are kept monolithic to avoid scratch buffer traffic).
   - Every IR operator has arity `<= 3` (`add/sub/mul`: 2; `if(cmp(col, imm), t, f)`: 3), so any DAG over `c0..c3` can always be partitioned into stages where **every stage has `<= 4` distinct inputs** (original columns + scratch slots), reusing the exact unmodified 4-input `opt_tail.emit_tail` stage ABI.
   - In post-order over the expression DAG, a node merges with its children's un-cut residuals whenever `|inputs| <= 4`, `fix_ab` succeeds, and `steps <= MAX_STAGE_STEPS`. Otherwise, it cuts children one at a time, preferring `if`/CASE boundaries and higher-input/larger children, until feasible. By induction, every residual is feasible and termination is guaranteed.
2. **Shared subexpressions across stages:**
   - We implement both modes: `share_subexprs=True` (materialize once into a scratch slot for non-trivial structurally identical subtrees with `>= 3` ops used `>= 2` times) and `share_subexprs=False` (recompute per stage). We benchmark both on `tier_100x` and select the winning policy.
3. **Buffer liveness & slot reuse:**
   - Linear-scan / live-range register allocation over the topological stage schedule assigns each stage output to the lowest free scratch slot `>= 4`, minimizing stack buffer count `n_scr`.
4. **Generalized `compose_dag.py`:**
   - Extends `staged_composition/compose_staged.py` to arbitrary stage DAGs with arbitrary slot reuse, `if`-rooted cut nodes (via a 2-line 0-axiom pure AnTT lemma `wrap32_cond`), constant-valid cut nodes if any, and structural-equality `refl` bridges for cross-stage shared subtrees.
   - Top-level `kernel::case_batch` calls all stages in topological order over stack-resident `B = 256` (`W = 16`) scratch buffers, proved against the unmodified whole-expression `specs.case_batch_post`, and linked via `rattle verdict`.

---

## 3. Evaluation Matrix

1. **`tier_10x`:** all 10 cases (8 previously failing + 2 previously passing).
2. **`tier_100x`:** all 6 cases (all 6 previously failing).
3. **`real_chains`:** all 6 cases + fuller CMS-HCC 30-WHEN variant.
4. **Unseen CASE-heavy suite (generated AFTER this commit is frozen, seed `20261231`):** 24 fresh unseen CASE-heavy expressions (12 medium ~10x-scale, 12 large ~50x–100x-scale, covering deep IF ladders, balanced IF trees, mixed arithmetic-CASE DAGs, and intentional shared subtrees).
5. **Previously passing regression check:** `tier_1x` (10), `axis_*` (21), `t10x_tree_00`, `t10x_chain_06` — confirm monolithic `fix_ab` still compiles/proves cleanly without regression.

---

## 4. Predictions & Kill Criteria (Preregistered)

### Predictions
- **P1 (Recovery):** `tier_10x` improves from 2/10 to **10/10** fully composed-proved; `tier_100x` improves from 0/6 to **6/6** fully composed-proved; unseen 24-case suite achieves **24/24** (at least 22/24) fully composed-proved.
- **P2 (Proof cost):** Every stage proves in **< 30 s** and **< 2.0 GB RSS**; top-level kernel proof stays **< 60 s** and **< 3.0 GB RSS** even on `tier_100x` (up to ~20–30 stages).
- **P3 (Runtime):** Staged composed `tier_10x` and `tier_100x` ELFs run within **1.5x–3.0x** of staged Clang (`-O3 -march=native -mprefer-vector-width=512`) and competitive with monolithic C experts on large expressions.
- **P4 (Slot reuse):** Live-range slot reuse reduces stack scratch slots on `tier_100x` by **>= 50%** compared to one-slot-per-stage.
- **P5 (Negative controls):** **5/5** mutations rejected at `rattle theorem` (`rc != 0`).
- **P6 (Differential):** **0 mismatches** across all extracted `verdict` ELFs under poisoned ZMM/kmask registers, guard pages, misaligned pointers, tail lengths, and NULL patterns.

### Kill Criteria
- **K1 (Soundness):** Any mutation accepted by `rattle theorem`, any spec divergence from `emit_nullable.emit_specs`, any axiom/escape, or any differential mismatch on an extracted ELF immediately halts and invalidates the design until root-caused and fixed.
- **K2 (Coverage):** If composed proofs recover fewer than 8/10 on `tier_10x`, fewer than 4/6 on `tier_100x`, or fewer than 18/24 on the unseen suite, the splitter design fails its primary goal.
- **K3 (Resource ceiling):** If any `tier_100x` top-level kernel proof exceeds 10 GB RSS or 10 minutes wall time at default Rattle limits, document the exact stage-count scaling limit rather than weakening limits.
