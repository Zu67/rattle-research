# Design: Scalable Proved Expression-Compilation Pipeline

## 1. Architecture Overview

The pipeline compiles an arbitrary nullable `i32` columnar expression DAG (over 4 input columns `c0..c3` with packed `u16` validity bitmasks `v0..v3`) into a single machine-checked x86-64/AVX-512 ELF binary proved by released `rattle@3237c1496` against the **byte-identical unmodified whole-expression specification** (`specs.case_batch_post`), with 0 axioms, 0 admits/sorries, 0 `RattleAssembly` escapes, and default 50M step limit.

```
expr.json
  │
  ▼  [Pillar B] Cost-Model DAG Partitioner (DP + shared-subtree hoisting + greedy fallback)
  │             subject to: K-input ABI (Pillar A), fix_ab register feasibility, MAX_STAGE_STEPS
  ▼
Stage DAG (wide K-input stages, K in 4..K_MAX)
  │
  ▼  [Pillar C] Canonicalize & Content-Address Stages (SHA-256 of crate + logic hashes + RATTLE_BIN)
  │             Cache lookup -> Memory-Bounded Parallel Proof Scheduler (rattle theorem)
  ▼
Proved Stage Crates (.theorem + .bodies)
  │
  ▼  [Pillar D] Hierarchical Composition (balanced tree of sub-kernels, fanout <= F)
  │             Each sub-kernel proved & cached against its intermediate spec;
  │             Top-level kernel proved against unmodified whole-expression specs.antt
  ▼
rattle verdict -> Proved ELF binary
  │
  ▼  [Pillar E] Extracted-Binary Differential Test + Optional Core-2 Benchmark -> report.json
```

---

## 2. Pillar A: Wide Stage ABI (`K`-Input Stages)

### Bottleneck Addressed
In `case_split/`, stages reused the 4-input `opt_tail` ABI (`c0..c3`, `v0..v3`). Whenever a deep chain referenced all 4 original columns plus 1 running accumulator `vbuf`, `len(ext) == 5 > 4` forced an immediate cut every 1–3 ops (69–129 cuts on `tier_100x` chains), causing a 5.5–23x runtime slowdown vs monolithic experts under both Rattle and staged Clang.

### Design
- Generalize stage emission (`wide_stage.py`) to any input width `K >= 4` (target `K_MAX = 8`, testing up to `K = 12` if supported by released Rattle).
- `emit_nullable.py` is already parametric in `NCOL = K`. A `K`-input stage has Rust signature:
  `pub fn case_batch(out: &mut [i32], c0..c{K-1}: &[i32], outv: &mut [u16], v0..v{K-1}: &[u16])`
- **x86-64 SysV stack layout** (with `SHIFT = 64` saved-register frame):
  - `out` in `rdi/rsi`, `c0` in `rdx/rcx`, `c1` in `r8/r9`.
  - `c2..c{K-1}` on stack at `rsp + SHIFT + 8 + 16*(c - 2)`.
  - `outv` on stack at `rsp + SHIFT + 8 + 16*(K - 2)`.
  - `v0..v{K-1}` on stack at `rsp + SHIFT + 8 + 16*(K - 1 + c)`.
- **Zero extra permanent GPRs for `c >= 4`:**
  - `c0..c3` keep their existing pointer registers (`rdx, r8, r10, r11`).
  - `c4..c{K-1}` load their base pointer on demand in `opt_loads` into scratch `r9` (`mov r9 (at rsp {coff(c)})`; `vmovdqu32 zmm{reg} (indexed r9 rax 4 {64*j})`), before `r9` is used by validity loads or body steps.
  - Validity words `v0..v{K-1}` use the existing `gpr_spill_fix` spill/reload pool (`POOL = [r9, rbx, rbp, r12, r13, r14]`) plus on-demand stack-arg loading when `len(s.uses) > 4`.
- **Proof structure:** Reuses the existing `CaseBlocks` logic library (`Base`, `Blocks`, `Gpr`, `Simp`, `Opt`) untouched — zero `.antt` library edits. Each `c >= 4` opens `within 11 {slot}` for the stack-arg pointer and `within {c+1} {o}` for the slice, mirroring the existing `v_c` proof pattern.

---

## 3. Pillar B: Calibrated Cost-Model DAG Partitioner

### Bottleneck Addressed
Ad-hoc greedy top-down cuts ignore the relative cost of boundary materialization vs. per-stage rematerialization/instruction count and cannot trade off cut placement globally across a tree/DAG.

### Design
- **Analytical cost model** (calibrated via OLS on `case_split/bench_results.json` Core-2 timings):
  `T_hat(stage) = alpha_stage + alpha_step * n_steps + alpha_in * n_inputs + alpha_bcast * n_bcasts` (ns/row),
  where `n_inputs` is the number of live columns read by the stage, `n_steps` is the emitted SIMD/GPR body instruction count, and `n_bcasts` is the number of rematerialized constant broadcasts.
- **Shared-subtree hoisting:** Non-trivial subtrees with `refcount >= 2` and `ops >= SHARE_MIN_OPS` are identified in one O(N) bottom-up pass and marked as shared cut roots, decomposing the DAG into a forest of trees.
- **Bottom-up DP partitioner** (with greedy fallback for subtrees exceeding state cap):
  - At each node `u`, compute Sethi–Ullman ZMM/GPR weights and estimated step count in O(1) from children.
  - Maintain Pareto-optimal residual plans (minimizing `(est_cost, n_inputs, est_steps)`) subject to `n_inputs <= K_MAX`, `est_steps <= MAX_STAGE_STEPS`, and register-feasibility check via `try_compile_stage`.
  - Choose between fusing child `v` into `u` vs. cutting at `v` (paying `alpha_stage + alpha_in` boundary cost) to minimize total estimated runtime.
- **Linear-scan scratch-slot reuse:** Assign physical stack slots in topological order, freeing dead input slots strictly *after* allocating `dst` to preserve disjoint mutable borrows.

---

## 4. Pillar C: Content-Addressed Proof Cache & Parallel Proof Scheduler

### Bottleneck Addressed
Previously every stage was proved serially from scratch even when identical stage shapes repeated across a large expression or across builds.

### Design
- **Canonical stage representation:** Each stage's ports are canonically ordered (used original columns first, then `vbuf` inputs in first-use order), and the stage crate is emitted under a content-addressed crate name `st_<sha256[:12]>`.
- **Sound cache key:** `SHA-256` over:
  1. `specs.antt` (exact bytes)
  2. `src/lib.rt` (exact bytes)
  3. `proofs.antt` (exact bytes)
  4. `CaseBlocks` logic-library hashes (`lib_build.json` / `.hashes`)
  5. `RATTLE_BIN` SHA-256 (`f33002fb...`)
  6. Emitter version tag
- **Cache integrity & soundness:**
  - Cache entry stores `manifest.json` (input hash + SHA-256 of `.theorem` and `.bodies`), `st_<h>.theorem`, and `st_<h>.bodies`.
  - On hit, all input hashes and artifact SHA-256s are re-checked before reuse.
  - The final `rattle verdict` ALWAYS checks the linked kernel against the `.theorem` artifacts; a cache hit never bypasses `rattle verdict`.
- **Memory-bounded parallel scheduler:**
  - Proves distinct uncached stages concurrently using a worker pool bounded by `min(max_workers, floor(mem_budget_gb / est_stage_rss_gb))`, checking `/proc/meminfo` `MemAvailable` before dispatching new jobs so aggregate RSS stays safely within the 15 GiB box limit.

---

## 5. Pillar D: Hierarchical Composition

### Bottleneck Addressed
Flat kernel wiring proof cost grew with stage count `S` (13.7 s and 1.46 GB at `S = 129`), which would exceed the 50M step limit or 15 GiB RAM at `S = 500..2,000+` (10k–100k nodes).

### Design
- **Uniform `case_batch` abstraction:** Every proved stage and every proved sub-kernel exports the exact same `case_batch(out, c0..c{K-1}, outv, v0..v{K-1})` interface and `specs.case_batch_post` theorem.
- **Balanced hierarchical grouping (fanout `<= F`, default `F = 16`):**
  - When `S <= F`, emit a single flat kernel (zero extra overhead on small expressions).
  - When `S > F`, recursively partition the expression/stage DAG into sub-kernels of at most `F` children each, where each sub-kernel computes a single-output sub-expression `W_sub` taking `<= K_MAX` external inputs (original columns + upstream sub-kernel outputs).
  - Each sub-kernel is itself content-addressed, cached, and proved in parallel against `W_sub`'s spec!
  - The top-level kernel calls only `<= F` top-level sub-kernels and proves `kernel::case_batch` against the **byte-identical unmodified whole-expression `specs.antt`**.
- **Honest scaling boundary check:** At 10k–100k nodes, the whole-expression `specs.antt` itself grows linearly with node count (~280 B/node -> ~2.8 MB at 10k nodes, ~28 MB at 100k nodes). We will explicitly measure whether released Rattle's AnTT parser/checker handles the unmodified whole-expression `specs.antt` at 1k, 10k, 50k, and 100k nodes, and report the exact empirical boundary honestly without ever weakening the spec.

---

## 6. Pillar E: One-Command Pipeline Driver (`pipeline.py`)

`python3 pipeline.py build <expr.json> [options]` executes:
1. `split` (Pillar B + A) -> stage DAG + cost prediction
2. `emit` -> canonical content-addressed stage crates
3. `prove` (Pillar C) -> cached + memory-bounded parallel `rattle theorem`
4. `compose` (Pillar D) -> flat or hierarchical sub-kernels + top-level kernel
5. `verdict` -> `rattle verdict` producing proved ELF + `spec_identical` check
6. `diff` (optional) -> extracted-binary differential test with poisoned registers & guard pages
7. `bench` (optional) -> Core-2 41-sample timing (`taskset -c 2`) vs staged Clang and monolithic experts
8. Writes a single structured `report.json` with all metrics.

---

## 7. Pillar F (Stretch): Q28 Constant Hoisting / Broadcast Reduction

Only if Pillars A–E succeed cleanly and time/budget remain: investigate whether released Rattle supports memory-operand broadcasts (`vpbroadcastd` from a static constant table or hoisted constants) to reduce Q28's 37-broadcast overhead. If released Rattle's assembly subset does not support the required instruction form, document the evidence and stop cleanly.

---

## 8. Priority Metric & Literature-Grounded Design Mapping

- **Priority metric:** Close the **5.5–23x runtime gap** against best-of-8 monolithic C experts on deep chains (`t100x_chain_03/04/05`, `unseen_med_ladder_00`, `unseen_lrg_ladder_00`) by slashing cut count via Pillar A (wide `K`-input stages + register spilling/on-demand stack loads, inspired by Rideau & Leroy CC 2010) and Pillar B (Menon et al. PVLDB 2017 Relaxed Operator Fusion cost model + Hydride ASPLOS 2024 bounded-window search + CryptOpt PLDI 2023 hardware-measured calibration), while maintaining **39/39 proved** on existing suites and scaling to 10k–100k nodes via Pillars C & D.
- **Spec invariance:** DBCert is cited for reference only; every top-level theorem targets the **byte-identical unmodified original** `specs.case_batch_post`.
