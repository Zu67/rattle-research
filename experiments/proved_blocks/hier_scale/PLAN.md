# Study 2 Plan — Multi-Level Hierarchical Scaling Past 20k Nodes

**Branch:** `study/hier-scale`
**Base:** Stacked on unreviewed branch `study/prestage-simplify` (`d3802a0524e8ab501dff35abd30d5a6febc2c2a8`) so that every scaling benchmark can be measured with `simplify_dag.py` (reporting node counts before and after pre-stage simplification).
**Frozen before implementation.**

---

## 1. Problem & Known State

In `scalable_pipeline` (`e6783d2`), flat wide-ABI composition proved end-to-end up to **10,015 nodes** (149 stages, 85.2 s, 2.04 GB RSS) against the unmodified whole-expression `specs.antt`. At **20,015 nodes** (274 flat stages), `rattle theorem` hit released Rattle's default **50M-step elaboration limit** inside `run_chunk-returns` (elaborating 274 sequential stage calls in one proof term). Meanwhile, `rattle contracts` succeeded in 15.2 s at 1.52 GB RSS. Two-level `hierarchical_compose.py` was previously proved on kernels of 17–31 stages.

**Hypothesis:** Generalizing `hierarchical_compose.py` to **recursive multi-level tree composition** (nesting Level-1 sub-kernels into Level-2/Level-3 super-kernels until the top-level `run_chunk-returns` has `<= fanout` calls, with memoized `build_w_sub`, bounded per-lemma emission via per-node congruence lemmas when a child sub-kernel exceeds 150 nodes, and verified manifest/SHA-256 caching at every level) will:
1. Break through the 20,015-node wall and prove **20,015 nodes** end-to-end against its byte-identical unmodified whole-expression `specs.antt` under released `rattle verdict` (default 50M step limit, 0 axioms/admits/escapes).
2. Scale end-to-end proofs on **genuinely irreducible expressions** (where `prestage_simplify` does **not** trivially shrink the DAG; post-simplification node retention `>= 90%`) across **2.5k, 5k, 10k, 20k, 50k, and 100k nodes** — or, if a new wall is reached, characterize the exact failing obligation, step count, peak RSS, and root cause.

---

## 2. Architecture (`experiments/proved_blocks/hier_scale/`)

1. **Recursive Multi-Level Grouper (`multi_hier.py`):**
   - Repeatedly groups the current stage/sub-kernel list by `fanout` (default 16, `k_sub_max=12`) with memoized `build_w_sub` (preserving DAG sharing) until `len(top_stages) <= fanout`.
   - Every internal level `L1, L2, ..., Ld` emits proved library crates (`is_lib=True`: `contracts`, `theorem`, `typing`, `bodies`) cached by content-addressed SHA-256 with full manifest and artifact verification (`verify_cache_entry` + atomic `publish_cache_entry`).
2. **Bounded Per-Lemma Proof Emission:**
   - When a child sub-kernel has `> 150` DAG nodes, emit per-node 1-line congruence lemmas (`st{s}_e_{ui}` / `st{s}_ve_{ui}`) instead of inlining thousands of `let` bindings into a single `st{s}_row` / `st{s}_val` lemma, keeping every single AnTT obligation well under 50M steps.
3. **Non-Collapsible Benchmark Design:**
   - Every benchmark is checked with a DAG simplifier (`simplify_dag.py`; not published here) [Post-publication note: now published at `experiments/proved_blocks/prestage_simplify/simplify_dag.py`], recording `raw_nodes`, `simp_nodes`, and `retention = simp_nodes / raw_nodes`.
   - Primary scaling family (`irreducible_arith_case_tree`): balanced binary tree whose leaves carry distinct constants (preventing global CSE collapse) and whose internal nodes alternate arithmetic and `CASE` guards (preventing dead-branch elimination and constant folding), so `retention >= 0.90` while internal stage shapes exhibit realistic structural reuse.
   - Direct wall-breaker baseline: `scale_20k_wide_shared_dag` (exact 20,015-node expression from `scalable_pipeline`, compiled without simplification).
   - Post-freeze unseen scaling suite (`seed = 2026123103`): two fresh irreducible shapes at ~15k and ~25k nodes (`unseen_irred_sum_15k`, `unseen_irred_tree_25k`), also verified to have `retention >= 0.90`.
4. **Unmodified Spec, Differential Tests & Negative Controls:**
   - Top-level `kernel/specs.antt` is checked byte-identical to `emit_nullable.emit_specs(whole_expr, ...)`.
   - Released `RATTLE_BIN` (`sha256=f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`), default 50M step limit, 0 axioms/admits/escapes, `run_rc=0`.
   - Differential testing (31,360 rows + `SIGTRAP` stack-guard trap) on extracted ELFs.
   - Negative controls: (a) Level-2 sub-kernel spec mismatch (`mut_level2_spec_mismatch`) and (b) Level-1 sub-kernel spec mismatch (`mut_level1_spec_mismatch`), both required to be rejected at `rattle theorem`.

---

## 3. Preregistered Predictions

- **P1 (Break 20k Wall — Direct & Irreducible):** Both `scale_20k_wide_shared_dag` (20,015 nodes, unsimplified) and `irred_tree_20k` (~20k nodes, `retention >= 0.90`) prove end-to-end via released `rattle verdict` with `spec_identical=True`, `run_rc=0`, peak RSS `<= 5 GB`, and 0 differential mismatches.
- **P2 (50k Irreducible End-to-End):** `irred_tree_50k` (~50k nodes, `retention >= 0.90`) proves end-to-end via 2–3 hierarchy levels with `spec_identical=True`, `run_rc=0`, peak RSS `<= 12 GB` (or, if a wall is hit, the exact obligation, step count, and RSS are characterized).
- **P3 (100k Probe & Scaling Exponents):** Probe `irred_tree_100k` (~100k nodes, `retention >= 0.90`); measure cold and warm wall time, peak RSS, and stage/sub-kernel cache reuse across `N in {2.5k, 5k, 10k, 20k, 50k, (100k)}`; fit `T(N) ~ c * N^alpha` and `RSS(N) ~ c' * N^beta`, predicting `alpha <= 1.45` and `beta <= 1.25`.
- **P4 (Post-Freeze Unseen Suite, seed `2026123103`):** Both unseen irreducible benchmarks (~15k and ~25k nodes, `retention >= 0.90`) prove end-to-end and pass differential tests without tuning.
- **P5 (Negative Controls):** 2/2 sub-kernel spec-mismatch controls (L1 and L2) are rejected by `rattle theorem`.

---

## 4. Kill Criteria / Wall Characterization

- **K1:** If 20,015 nodes still fails under multi-level hierarchy, stop and diagnose the exact AnTT obligation and step count before proceeding.
- **K2:** If 50k or 100k hits a hard wall (OOM on 16 GB host, >15 min single step, or 50M step limit in `contracts` / `theorem` / `verdict`), record the exact failing phase, obligation name, step count (from Rattle diagnostics), peak RSS, and reason — never weaken specs or raise limits.
