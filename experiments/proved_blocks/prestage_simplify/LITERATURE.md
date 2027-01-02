# Literature Survey — Verified Cross-Branch Simplification Before Staging

## 1. Prior Art Survey

### Equality Saturation & E-Graphs
- **Willsey, Nandi, Wang, Flatt, Tatlock, & Panchekha (POPL 2021)**, *"egg: Fast and Extensible Equality Saturation"*, Proc. ACM Program. Lang. 5, POPL, Article 23.
  - *Core idea:* Represent equivalence classes of expressions compactly in an e-graph, apply rewrite rules non-destructively until saturation, and extract the lowest-cost term. Proof-producing extensions (Flatt et al., FMCAD 2022) emit checkable proof certificates for each rewrite step.
  - *Mapping to this study:* We adopt the untrusted-rewriter + checkable-proof-certificate architecture. For deep nullable `if-else` spines where path-sensitive range/validity contradictions eliminate 70–95% of branches, top-down path-sensitive abstract interpretation + global structural hash-consing directly targets the cross-branch redundancy without e-graph blowup, while emitting a machine-checked AnTT proof certificate checked by released Rattle.

### Bounded & Sound Translation Validation
- **Pnueli, Siegel, & Singerman (TACAS 1998)**, *"Translation Validation"*, LNCS 1384, pp. 151–166.
  - *Core idea:* Validate each compilation run individually by checking that the target program refines/equals the source program, instead of verifying the optimizer.
- **Necula (PLDI 2000)**, *"Translation Validation for an Optimizing Compiler"*, Proc. ACM PLDI 2000, pp. 83–94.
  - *Core idea:* Validate GCC's intraprocedural optimizations (branch elimination, CSE, register allocation) by inferring simulation relations and discharging them with a decision procedure.
- **Lopes, Lee, Hur, Liu, & Regehr (PLDI 2021)**, *"Alive2: Bounded Translation Validation for LLVM"*, Proc. ACM PLDI 2021, pp. 65–79.
  - *Core idea:* Validate LLVM IR peephole and control-flow transformations using SMT over exact LLVM poison/undef semantics.
  - *Mapping to this study:* Our pre-stage simplifier is an **untrusted Python rewriter** that emits an AnTT equivalence proof (`simp_case_row ≡ orig_case_row` and `simp_valid_row ≡ orig_valid_row`). Unlike Alive2's bounded SMT check, Rattle's AnTT kernel machine-checks the full universally-quantified equivalence over all `ℤ` values and `Bool` validity bits (with exact Spark/Arrow NULL semantics) and chains it into the top-level `case_batch_post` theorem against the unmodified whole-expression specification.

### Verified CSE, Value Numbering, and Range Analysis
- **Leroy (CACM 2009 / CompCert `CSE.v`)**, *"Formal Verification of a Realistic Compiler"*, Commun. ACM 52(7), pp. 107–115; and **Tristan & Leroy (POPL 2008)**, *"Formal Verification of Translation Validators: A Case Study on Instruction Scheduling Optimizations"*.
  - *Core idea:* CompCert's `CSE` pass performs value numbering over an abstract domain of value equations, proved sound in Coq; Tristan & Leroy show how untrusted validators can be verified or paired with per-run certificates.
- **Prior in-repo mechanism:** `experiments/verified_compiler/emit_case_batch.py` (`Pruned`) previously demonstrated path-sensitive integer bound pruning on *non-nullable* single-stage expressions. This study extends path-sensitive pruning to *nullable* expressions (tracking per-column validity state `{any, true, false}` coupled with mathematical integer intervals `[lo, hi]`, where `lo > hi` under `any` proves `b_k ≡ false`), adds global structural hash-consing (CSE), identical-arm merging, and validity-preserving constant/identity folding, and integrates the resulting equivalence proof into the staged `scalable_pipeline` composition theorem.

## 2. Novelty Policy

We make **no broad novelty claims**. Translation validation, path-sensitive range/branch pruning, global value numbering / hash-consing, and proof-producing rewriting are all established techniques. The engineering contribution here is combining nullable validity-coupled range propagation and hash-consing as a proof-producing pre-stage pass in Rattle so that cross-branch simplifications—which staging otherwise blocks for both Rattle and staged Clang—are machine-checked against the unmodified whole-expression specification before partitioning.
