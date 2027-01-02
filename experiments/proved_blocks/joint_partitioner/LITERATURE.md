# Study 3 Literature Survey — Joint Proof-Cost & Runtime DAG Partitioning

## Scope
We survey prior work relevant to extending a runtime-only DAG partitioner (`scalable_pipeline/partitioner.py`) to jointly model and optimize **formal verification cost** (proof wall time, verifier step pressure, peak RSS) and **generated-code runtime** (Core-2 ns/row) with hard proof budgets and Pareto-frontier exploration.

## 1. Calibrated Cost Models for Fusion & Partitioning
- **Relaxed Operator Fusion** (Menon, Pavlo, & Mowry, PVLDB 2017): combines L1-resident staging buffers with a calibrated runtime cost model to decide fusion boundaries for vectorized query execution. Our baseline `partitioner.py` already uses this runtime-cost structure (`alpha_stage`, `alpha_step`, `alpha_in`, `alpha_bcast`).
- **Halide Autoscheduler** (Adams et al., SIGGRAPH 2019) & **TVM MetaSchedule** (Shao et al., NeurIPS 2022): learned/calibrated cost models over schedule features guiding multi-stage loop/DAG partitioning.
- **Red-Blue Pebbling & Register-Aware Expression Partitioning** (Hong & Kung, STOC 1981; Sethi & Ullman, JACM 1970): theoretical foundation for trading off register pressure (live scratch slots) against recomputation / staging cuts.

## 2. Verification Cost Modeling & Modular Proof Decomposition
- **Fine-Grained Verification Caching** (Leino & Wüstholz, CAV 2015, Dafny/Boogie): caches per-procedure verification obligations so modular boundaries directly govern incremental proof cost.
- **SMT Proof Cost & Instability** (Zhou et al., OOPSLA 2023, Mariposa): documents how verification time scales non-linearly with obligation size and motivates measuring and bounding per-obligation proof cost empirically.
- **Modular Proof-Producing Compilation / Outlining** (Rideau & Leroy, CC 2010; Gokhale et al., ASPLOS 2024, Hydride): separates an untrusted heuristic partitioner/allocator from a verified checker; Hydride uses bounded-window synthesis with split-on-failure when a window exceeds solver/verifier limits.
- **Modular Systems Verification** (Lattuada et al., OOPSLA 2023, Verus; Ho et al., ICFP 2022, Aeneas): relies on developer-chosen function boundaries to keep proof obligations tractable.

## 3. Multi-Objective Compiler Optimization & Pareto Frontiers
- **COLE: Compiler Optimization Level Exploration** (Hoste & Eeckhout, CGO 2008): formulates compiler optimization as a multi-objective search (e.g., execution time vs. compile time / code size) and extracts the Pareto frontier.
- **Multi-Objective Outlining / Code-Size vs. Speed** (Lokuciejewski et al., 2011; LLVM Machine Outliner): trades off function-call overhead against code size / compilation cost.

## 4. Positioning & Novelty Boundaries
- **What is established:** Calibrated fusion cost models (Menon et al. 2017), untrusted-heuristic + verified-checker compilation (Rideau & Leroy 2010), multi-objective compiler Pareto exploration (Hoste & Eeckhout 2008), and modular verification caching (Leino & Wüstholz 2015).
- **What Study 3 tests:** Whether an empirically calibrated joint cost model predicting **both** Rattle proof cost (stage proof wall time, top-level composition time, peak RSS) and AVX-512 runtime exposes a meaningful, verifiable Pareto frontier on realistic non-redundant SQL-style CASE expressions (TPC-H tiers, TPC-DS 2D pricing matrices, range-sum/CMS-HCC expressions), and whether explicit proof budgets steer partitioning predictably compared to the runtime-only baseline.
- **No novelty claim beyond the literature:** This is a concrete systems/compiler engineering combination of known techniques applied to proof-producing SIMD query compilation.
