# Literature Survey — Verified Range-Lookup & Bucket-Dispatch Compilation

## 1. Prior Art Survey

### Switch Lowering, Jump Tables, and Decision Trees
- **Bernstein (1985)**, *"Producing Good Code for the Case Statement"*, Software: Practice and Experience 15(10), pp. 1021–1024; and **Kannan & Proebsting (1994)**, *"Correction to 'Producing Good Code for the Case Statement'"*, Software: Practice and Experience 24(2), p. 233.
  - *Core idea:* Partition sparse switch case values into dense clusters for jump tables and dispatch between clusters using balanced binary search trees; Kannan & Proebsting corrected Bernstein's dynamic-programming clustering recurrence to find optimal minimum-table partitions.
  - *Mapping to this study:* Our additive range-guarded SQL terms form a sparse or contiguous set of integer intervals `[lo_i, hi_i]` over a column `c`. Rather than emitting `O(k)` independent range checks and additions, we sort and partition the intervals into contiguous segments and lower them into a balanced binary threshold tree (with explicit outer bounds and gap handling).
- **LLVM SimplifyCFG `SwitchToLookupTable`** (LLVM commit `8a62fc52942f`, *"Build lookup tables for switches (PR884)"*, 2012; Hans Wennborg / LLVM Project).
  - *Core idea:* When a `switch` only selects constant values into PHI nodes in a common successor block, SimplifyCFG replaces the branch/jump-table dispatch with a constant lookup table (or bitmask/linear formula), removing branch mispredictions and shrinking CFG size.
  - *Mapping to this study:* In nullable SQL expressions such as CMS-HCC risk-score tables and bucketed sums, each bucket arm frequently computes `const(code_i) + shared_adj`. Factoring `shared_adj` out of the dispatch turns the inner bucket selection into a pure constant-leaf dispatch tree, which also allows `emit_nullable.py`'s static validity analysis to eliminate all per-bucket validity mask operations.

### Branch-Free SIMD Dispatch and Vectorized Binning
- **Lebbink (2023)**, *"Branchless Code With AVX-512"* (Sneller engineering blog, May 2023).
  - *Core idea:* Replace data-dependent control flow with AVX-512 predicated vector comparisons (`vpcmpgtd`/`vpcmpltd`), opmask logic (`kandq`), and masked blends (`vpblendmd`) over 16-lane 32-bit vectors.
  - *Mapping to this study:* Released Rattle's verified `CaseBlocks` assembly library (`lib/fragments.py`, `lib/logic/Blocks.antt`) provides machine-checked AVX-512 `vpcmpgtd`, `vpcmpltd`, `vpcmpltud`, `kandq`, and `vpblendmd` primitives (it does not currently include `vpermd`/`vpermi2d`/`vpgatherdd` mnemonics in `RattleAssembly.Mnemonics`). Lowering disjoint range sums to a balanced binary threshold-blend tree with factored common additive terms targets the exact verified AVX-512 instruction set already proved in `CaseBlocks`, reducing dependency depth from `O(k)` serial blends/adds to `O(log k)` and shrinking 347-node / 4-stage CMS-HCC kernels into a single wide stage with zero scratch-buffer traffic.

### Translation Validation and Verified Switch / Lookup Transformations
- **CompCert `Switch.v`** (Leroy, *CompCert C Verified Compiler*, `compcert.common.Switch`):
  - *Core idea:* Multi-way `switch` statements are lowered by untrusted OCaml heuristics into comparison trees (`comptree`) and jump tables; a verified Coq validator checks that every integer key maps to the exact same target action as the source `switch`.
  - *Mapping to this study:* We follow the exact same untrusted-rewriter + machine-checked validator/certificate pattern. An untrusted Python pass detects disjoint range-sum groups, factors common additive terms, and emits a balanced threshold dispatch tree, while a proof emitter generates AnTT equivalence lemmas (`rl_eq_orig_val` and `rl_eq_orig_valid`) over all `ℤ` values and `Bool` validity bits with exact Spark/Arrow NULL semantics, chained into the top-level `case_batch_post` theorem against the unmodified whole-expression specification.
- **Lopes, Lee, Hur, Liu, & Regehr (PLDI 2021)**, *"Alive2: Bounded Translation Validation for LLVM"*, Proc. ACM PLDI 2021, pp. 65–79.
  - *Core idea:* Validate LLVM IR transformations automatically via SMT under exact poison/undef semantics.
  - *Mapping to this study:* Whereas Alive2 performs bounded SMT validation, our pass emits explicit universally-quantified AnTT proofs checked by released `rattle verdict` (0 axioms, 0 admits, 0 escapes) under exact nullable Arrow/Spark validity semantics (distinguishing `ELSE 0` from `ELSE NULL` and preserving exact value and validity bits on NULL inputs).

## 2. License & Code Reuse Check

No third-party code is copied. All new code is written from scratch in Python and AnTT, reusing only existing in-repo modules (`experiments/proved_blocks/{scalable_pipeline,prestage_simplify,case_split,lib}` and `experiments/verified_compiler/emit_nullable.py`).

## 3. Novelty Policy

We make **no broad novelty claims**. Disjoint range-sum rewriting, threshold decision trees, common-term factoring, branchless AVX-512 blend dispatch, and translation validation are established techniques. The engineering contribution is a proof-producing range-lookup / bucket-dispatch pass in Rattle that handles exact nullable Spark/Arrow validity semantics, proves end-to-end equivalence to the unmodified whole-expression specification, and closes the 3.1–3.6× runtime gap on CMS-HCC and bucketed-sum SQL expressions.
