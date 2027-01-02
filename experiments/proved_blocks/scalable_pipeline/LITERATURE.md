# Literature Survey & Design Positioning for Scalable Proved Expression Compilation

This survey grounds the design of the scalable proved expression-compilation pipeline in five areas of compiler, database, and formal-verification literature, states what each area implies for our architecture, and classifies each mechanism we adopt as **prior art** or **possibly new (with closest prior art named)**.

---

## 1. Operator Fusion and Execution Partitioning

- **MonetDB/X100 (Vectorwise)** — Boncz, Zukowski, & Nes, *"MonetDB/X100: Hyper-Pipelining Query Execution"*, CIDR 2005.
  - *Core idea:* Execute columnar expressions in fixed-size L1-resident vectors (e.g., 1024–2048 tuples) rather than materializing full columns between operators, keeping intermediate buffers in L1/L2 cache while amortizing interpretation overhead.
  - *Design implication:* Our chunked execution (`B_CHUNK = 256` rows = 1 KiB of `i32` + 32 B of `u16` validity per scratch slot) is directly the X100 L1-resident mini-batch model. Even with 8–16 scratch slots, the entire working set stays under 18 KiB (well inside L1d = 32–48 KiB), so boundary cost is dominated by L1 store-to-load forwarding, function-call/prologue overhead, and redundant column reloads rather than DRAM bandwidth.
- **HyPer Data-Centric Query Compilation** — Neumann, *"Efficiently Compiling Efficient Query Plans for Modern Hardware"*, PVLDB 2011.
  - *Core idea:* Fuse pipeline-breaking-free operators into tight register-resident loops via LLVM codegen, avoiding memory materialization between operators whenever registers suffice.
  - *Design implication:* Maximize work per stage (fusing as many ops as register pressure and proof budget allow) so we approach HyPer's register-resident execution inside each stage and only cross memory boundaries when hardware registers or verifier limits force a cut.
- **DuckDB** — Raasveldt & Mühleisen, *"DuckDB: an Embeddable Analytical Database"*, SIGMOD 2019.
  - *Core idea:* Vectorized execution over fixed-size chunks with validity bitmasks and selection vectors; balances L1 cache locality against code-size / compile-time simplicity.
  - *Design implication:* Confirms our nullable representation (packed 16-bit/64-bit validity bitmasks alongside 32-bit data lanes) and motivates keeping per-stage instruction footprints small enough to avoid I-cache thrashing.
- **Tupleware** — Crotty, Galakatos, Dursun, Kraska, Ugur Cetintemel, & Zdonik, *"An Architecture for Compiling UDF-Centric Workflows"*, PVLDB 2015.
  - *Core idea:* Compile UDF/expression pipelines with LLVM using SIMD vectorization and pipeline fusion, choosing between register-pipelined and cache-buffered execution based on working-set size.
  - *Design implication:* Supports a cost-model-driven cut policy that weighs register pressure and spill/remat cost against L1 buffer-handoff cost.
- **Weld** — Palkar, Thomas, Shanbhag, Narayanan, Pirk, Schwarzkopf, Amarasinghe, & Zaharia, *"Weld: A Common Runtime for High Performance Data Analytics"*, CIDR 2017.
  - *Core idea:* A common IR for data-parallel loops that fuses across operator and library boundaries to eliminate intermediate materialization.
  - *Design implication:* Reinforces that cross-stage materialization is the primary runtime tax (confirmed by our earlier 5.5–23x gap on 129-stage chains under both Rattle and staged Clang).
- **Halide** — Ragan-Kelley, Barnes, Adams, Paris, Durand, & Amarasinghe, *"Halide: A Language and Compiler for Optimizing Parallelism, Locality, and Recomputation in Image Processing Pipelines"*, PLDI 2013.
  - *Core idea:* Separate algorithm specification from schedule (tiling, fusion, `compute_at`, recomputation vs. buffering), trading off locality, parallelism, and recomputation.
  - *Design implication:* Our pipeline separates the unmodified whole-expression AnTT specification (`specs.case_batch_post`) from the execution schedule (stage partition, input width, chunk size, hierarchical composition).
- **TVM** — Chen, Moreau, Jiang, Zheng, Yan, Cowan, Shen, Wang, Hu, Ceze, Guestrin, & Krishnamurthy, *"TVM: An Automated End-to-End Optimizing Compiler for Deep Learning"*, OSDI 2018.
  - *Core idea:* Automated operator fusion over computation DAGs using rule- and cost-model-guided partitioning.
  - *Design implication:* Motivates pairing a calibrated cost model with automated DAG fusion rather than ad-hoc greedy cuts.
- **XLA Fusion & MLIR** — Sabne, *"XLA: Compiling Machine Learning for Peak Performance"*, 2020; Lattner et al., *"MLIR: Scaling Compiler Infrastructure for Domain Specific Computation"*, CGO 2021.
  - *Core idea:* Multi-level IRs and cost-guided multi-output/loop fusion passes that respect hardware resource limits (registers, shared memory) and avoid exponential compile-time blowup (note: Clang 19 hung >45 s on a single large monolithic mask expression in our prior study).
  - *Design implication:* Bounded-size stages not only keep formal proofs within the 50M step limit, they also bound compile time linearly in expression size.

---

## 2. DAG Partitioning and Pebbling

- **Sethi–Ullman Tree Scheduling** — Sethi & Ullman, *"The Generation of Optimal Code for Arithmetic Expressions"*, JACM 1970.
  - *Core idea:* Bottom-up Ershov/Sethi–Ullman numbers determine the minimum registers required to evaluate an expression tree by evaluating the heavier subtree first.
  - *Design implication:* Already used inside each stage (`ImprovedOptC` Fix A, `sched_v2`) for both ZMM and GPR validity weights; also gives a fast O(n) lower bound on register pressure during partitioning.
- **Hong–Kung Red-Blue Pebble Game** — Hong & Kung, *"I/O Complexity: The Red-Blue Pebble Game"*, STOC 1981 (and extensions: Elango et al., *ACM TACO* 2015; Demaine & Liu, *STACS* 2018).
  - *Core idea:* Models two-level memory (red pebbles = fast registers, blue pebbles = slower memory/cache) on a computation DAG; minimizing red-blue transitions minimizes memory traffic across cuts.
  - *Design implication:* Our staged execution is literally a red-blue pebbling of the expression DAG where red pebbles are AVX-512 ZMM/k/GPR registers (plus the verifier's per-stage step budget) and blue pebbles are L1 stack scratch slots (`scr_i`, `scrv_i`). Widening the stage ABI from 4 to `K` inputs lets a single red-pebble phase consume up to `K` blue pebbles without forced intermediate blue-pebble materializations.
- **DAG Partitioning (Min-Cut / DP / Multilevel)** — Kernighan & Lin, *Bell Syst. Tech. J.* 1970; Herrmann, Kho, Uçar, Kaya, & Çatalyürek, *"Acyclic Partitioning of Large Directed Acyclic Graphs"* (dagP), CCGrid 2017.
  - *Core idea:* Acyclic DAG partitioning minimizes edge-cut weight subject to per-part size/resource constraints; on trees and series-parallel / low-treewidth DAGs, bottom-up dynamic programming finds optimal or near-optimal cuts in linear/near-linear time.
  - *Design implication:* Most SQL expression DAGs are trees or near-trees (shared subexpressions create bounded treewidth). Bottom-up DP over the expression tree (with shared subexpressions hoisted as explicit cut roots) directly minimizes total estimated runtime (boundary traffic + per-stage call/load overhead) subject to register feasibility and proof step budget.
- **Treewidth** — Robertson & Seymour, *J. Algorithms* 1986; Bodlaender, *SIAM J. Comput.* 1996.
  - *Core idea:* Bounded-treewidth graphs admit linear-time DP for cut and register-allocation problems; live-value width across a topological cut bounds the number of scratch slots (`n_scr`).
  - *Design implication:* Linear-scan slot reuse over a Sethi–Ullman-ordered topological traversal keeps physical scratch slots `n_scr` proportional to treewidth/pathwidth rather than stage count (e.g., 5 slots for 129 stages in prior work).

---

## 3. Register Allocation and Rematerialization

- **Graph-Coloring Register Allocation** — Chaitin, *"Register Allocation & Spilling via Graph Coloring"*, PLDI 1982.
  - *Core idea:* Model live-range interference as a graph; color with `R` registers or spill to memory.
  - *Design implication:* Applied to both in-stage ZMM/GPR allocation and inter-stage scratch-slot assignment.
- **Rematerialization** — Briggs, Cooper, & Torczon, *"Rematerialization"*, PLDI 1992; *"Improvements to Graph Coloring Register Allocation"*, TOPLAS 1994.
  - *Core idea:* Recompute cheap constant/invariant values on demand instead of occupying a register across a long live range or spilling to memory.
  - *Design implication:* Already implemented in `ImprovedOptC` Fix B (`remat_all`) for cold constants/thresholds. For wide stages (`K > 4`), on-demand loading of `c4..c{K-1}` base pointers and `v4..v{K-1}` validity words from stack arguments is a form of rematerialization that prevents wide stages from exhausting the 6-GPR validity pool.
- **Belady / Linear-Scan Allocation** — Belady, *IBM Systems Journal* 1966; Poletto & Sarkar, *"Linear Scan Register Allocation"*, TOPLAS 1999.
  - *Core idea:* Single-pass interval coloring over a fixed linear order gives fast, near-optimal slot reuse.
  - *Design implication:* Used for scratch-buffer slot assignment in both flat and hierarchical kernels, respecting Rattle's disjoint-mutable-borrow requirement (free dead input slots only *after* allocating the destination slot).

---

## 4. Verified Compilation and Modular Proofs

- **CompCert** — Leroy, *"Formal Certification of a Compiler Back-end"*, POPL 2006; *"Formal Verification of a Realistic Compiler"*, CACM 2009.
  - *Core idea:* End-to-end verified compiler via a chain of semantics-preserving passes; compositional verification requires each pass's theorem to compose cleanly.
  - *Design implication:* Our pipeline does not verify the Python splitter/emitter itself (which is untrusted); instead it uses per-program translation validation via Rattle's AnTT kernel, giving the same end-to-end semantic guarantee per compiled binary without verifying the partitioner.
- **Compositional CompCert** — Stewart, Beringer, Cuellar, & Appel, *"Compositional CompCert"*, POPL 2015, pp. 275–287, doi:10.1145/2676726.2676985.
  - *Core idea:* Separate compilation and linking for CompCert C modules, with correctness stated compositionally so that separately compiled modules can be linked.
  - *Design implication:* Establishes separate compilation / cross-module linking soundness for C. Our setting differs: we do not verify a compiler; we automatically partition one expression DAG into wide-ABI stages and sub-kernels, emit per-crate proof obligations, and have released `rattle verdict` link the separately proved crates against one unmodified whole-expression spec.
- **SepCompCert** — Kang, Kim, Hur, Dreyer, & Vafeiadis, *"Lightweight Verification of Separate Compilation"*, POPL 2016, pp. 178–190, doi:10.1145/2837614.2837642.
  - *Core idea:* A lighter-weight verification technique for separate compilation, relating compiled modules through contextual refinement.
  - *Design implication:* Another reference point for cross-module linking soundness. Our contribution is narrower and different: the automated DAG partitioner, the wide-ABI staged emitter, and the proof-obligation generator targeting Rattle's crate/verdict system.
- **CakeML** — Kumar, Myreen, Norrish, & Owens, *"CakeML: A Verified Implementation of ML"*, POPL 2014.
  - *Core idea:* End-to-end verified compiler down to machine code with a small trusted computing base.
  - *Design implication:* Reinforces keeping the TCB minimal: only released Rattle, its x86-64/AVX-512 semantics, the unmodified whole-expression spec, and the caller's stack/ABI obligations.
- **Translation Validation** — Pnueli, Siegel, & Singerman, *"Translation Validation"*, TACAS 1998; Necula, *"Translation Validation for an Optimizing Compiler"*, PLDI 2000; Lopes, Lee, Hur, Liu, & Regehr, *"Alive2: Bounded Translation Validation for LLVM"*, PLDI 2021, doi:10.1145/3453483.3454030; Rideau & Leroy, *"Validating Register Allocation and Spilling"*, CC 2010.
  - *Core idea:* Instead of verifying the optimizer, generate a per-compilation certificate checked by a trusted validator.
  - *Design implication:* Our entire architecture is certifying compilation / translation validation: the cost-model partitioner, register allocator, and hierarchical composer are untrusted Python heuristics, and every emitted stage and kernel carries an AnTT proof checked by released `rattle verdict`.
- **Vellvm** — Zhao, Nagarakatte, Martin, & Zdancewic, *"Formalizing the LLVM Intermediate Representation for Verified Program Transformations"*, POPL 2012.
  - *Core idea:* Formalizing IR semantics enables modular verification of passes; highlights how monolithic verification scales poorly as IR size grows.
  - *Design implication:* Confirms why modular per-stage proofs + hierarchical composition are necessary for large expression DAGs (end-to-end proofs demonstrated up to 10,015 nodes; 50k–100k nodes measured for the partitioner and cache only; 20,015 nodes hits Rattle's proof step limit in run_chunk-returns).
- **Jasmin** — Almeida, Barbosa, Barthe, Blot, Grégoire, Laporte, Oliveira, Pacheco, Schmidt, & Strub, *"Jasmin: High-Assurance and High-Speed Cryptography"*, CCS 2017.
  - *Core idea:* Low-level assembly-near language with predictable SIMD/x86-64 codegen and formal verification of functional correctness and safety.
  - *Design implication:* Closest analogue to our per-stage AVX-512 assembly proofs in Rattle.
- **Fiat Cryptography** — Erbsen, Philipoom, Gross, Sloan, & Chlipala, *"Simple High-Level Code for Cryptographic Arithmetic — With Proofs, Without Compromises"*, IEEE S&P 2019.
  - *Core idea:* Correct-by-construction synthesis of straight-line arithmetic kernels from high-level specs; notes that proof-checking time blows up superlinearly on large monolithic terms unless decomposed.
  - *Design implication:* Directly parallels our 50M step-limit wall at ~1,300 steps and motivates bounded stages + hierarchical composition.
- **CryptoLine** — Fu, Liu, Shi, Tsai, Wang, & Yang, *"Signed Cryptographic Program Verification with Typed CryptoLine"*, ACM CCS 2019, pp. 1591–1606, doi:10.1145/3319535.3354199.
  - *Core idea:* Verification of low-level cryptographic assembly against algebraic specifications, using computer algebra and SMT.
  - *Design implication:* Prior art for verified assembly, alongside Jasmin and Fiat Cryptography. It targets cryptographic arithmetic rather than nullable SIMD SQL expression DAGs, and it does not address partitioning under a proof-cost budget.
- **Separation Logic & Frame Rules** — O'Hearn, Reynolds, & Yang, *"Local Reasoning about Programs that Alter Data Structures"*, CSL 2001; Reynolds, *"Separation Logic: A Logic for Shared Mutable Data Structures"*, LICS 2002.
  - *Core idea:* A local specification of a sub-computation composes with an arbitrary disjoint heap/buffer context via the frame rule, without re-verifying untouched state.
  - *Design implication:* Rattle's Rust-like disjoint `&mut [i32]` / `&[i32]` slice borrows give us framing for free at every stage and sub-kernel call: writing `scr_d` leaves all other live `scr_j` untouched, which is what makes hierarchical sub-kernel composition sound and O(1) in non-local state.

---

## 5. Proof Caching and Incremental Verification

- **Fine-Grained Verification Caching (Dafny / Boogie)** — Leino & Wüstholz, *"Fine-Grained Caching of Verification Results"*, CAV 2015.
  - *Core idea:* Hash normalized verification conditions and dependencies (including verifier version) so unchanged or structurally identical proof obligations reuse cached verification outcomes soundly.
  - *Design implication:* Directly inspires our content-addressed stage proof cache: we hash the canonicalized stage crate (`specs.antt`, `src/lib.rt`, `proofs.antt`, emitter version, logic library hashes, and `RATTLE_BIN` SHA-256). Crucially, we still run `rattle verdict` on the final linked binary using the cached `.theorem`/`.bodies` artifacts, so a cache hit cannot bypass final link/theorem consistency.
- **Checked-Module Caching (F\*)** — F\* documentation, *"Caching verified modules"* (`--cache_checked_modules`).
  - *Core idea:* A verified module is stored as a `.checked` file holding the checked AST plus metadata: an AST version number and hashes of the module source and of its dependencies' `.checked` files, so a module is re-checked when its source or a dependency changes.
  - *Design implication:* Same pattern as our stage cache manifests, which bind each cached entry to hashes of its emitted inputs, its toolchain, and its output artifacts, and re-verify those hashes before reuse.
- **Session Heap Images (Isabelle)** — Wenzel (with contributions by Huch), *The Isabelle System Manual*, section "Isabelle sessions and build management".
  - *Core idea:* `isabelle build` builds sessions and stores persistent session heap images, logs, and build databases, so a previously built session image can be reused instead of reprocessing its theories.
  - *Design implication:* Precedent for reusing checked artifacts at session/crate granularity; our cache works at stage and sub-kernel crate granularity and still re-runs `rattle verdict` on the linked result.
- **Incremental Proof Checking (Lean 4 / Coq)** — de Moura & Ullrich, *"The Lean 4 Theorem Prover and Programming Language"*, CADE 2021.
  - *Core idea:* Separate compilation of modules into checked binary artifacts (`.olean`, `.vo`) linked by a trusted kernel.
  - *Design implication:* Rattle's separate-crate `.theorem` + `.bodies` mechanism is the exact analogue; our cache stores and reuses those verified crate artifacts across stages and across builds.
- **Content-Addressed Build Systems** — Dolstra, de Jonge, & Visser, *"Nix: A Safe and Policy-Free System for Software Deployment"*, LISA 2004; Bazel remote/local action cache; Dietrich et al., *"cHash: Detection of Redundant Compilations via AST Hashing"*, USENIX ATC 2017.
  - *Core idea:* Key build outputs by cryptographic hash of all inputs (sources, flags, toolchain binary) for sound deduplication and parallel execution.
  - *Design implication:* Enables sound cross-stage and cross-query deduplication and memory-bounded parallel proof scheduling.

---

## 6. Classification of Our Pipeline Mechanisms

| Mechanism | Pillar | Classification | Closest Prior Art |
|---|---|---|---|
| L1-resident chunked mini-batch execution (`B_CHUNK = 256`) | All | **Prior art** | Vectorwise/X100 (Boncz et al., CIDR 2005); DuckDB (SIGMOD 2019) |
| Wide `K`-input stage ABI with on-demand stack-arg pointer/validity loads | A | **Prior art** | Standard x86-64 SysV stack-arg ABI + Briggs rematerialization (PLDI 1992) |
| Cost-model DAG partitioner minimizing L1 boundary traffic + stage overhead **subject to both hardware register feasibility AND a formal verifier step budget** | B | **Possibly new (needs check)** | Hong–Kung red-blue pebbling (STOC 1981); TVM/XLA fusion (OSDI 2018); dagP (CCGrid 2017). Those constrain by hardware resources (registers, SRAM, latency), not by a formal-verifier step-limit budget alongside SIMD register feasibility. We claim only the engineering synthesis unless further literature search confirms no prior formal-proof-budget DAG partitioner exists. |
| Content-addressed stage proof cache keyed by canonicalized crate + toolchain SHA-256 + parallel memory-bounded scheduler | C | **Prior art** | Dafny/Boogie caching (Leino & Wüstholz, CAV 2015); Nix/Bazel; cHash (ATC 2017) |
| Hierarchical tree composition of separately proved AVX-512 SIMD crates into sub-kernels and a top-level kernel against one unmodified whole-expression spec | D | **Prior art (modular composition) / Possibly new in combination; hierarchical composition demonstrated end-to-end on kernels of 17–31 wide stages, and flat composition up to 10,015 nodes** | Separation-logic framing (Reynolds, LICS 2002); CompCert/Vellvm modular verification; Fiat Crypto (S&P 2019). Modular hierarchical proof composition is standard in theorem proving; applying it automatically to AVX-512 nullable SQL expression DAGs with bounded per-proof cost, with end-to-end proofs up to 10,015 nodes, is an engineering combination whose closest relatives are Fiat Crypto and Jasmin. |
| Linear-scan scratch-slot reuse with borrow-disjointness (free after alloc) | A/D | **Prior art** | Belady (1966); Poletto & Sarkar (TOPLAS 1999); Rust/separation-logic disjoint borrows |
| One-command certifying pipeline (`split -> emit -> cache/parallel prove -> hierarchical compose -> verdict -> diff/bench`) | E | **Prior art** | Translation validation (Necula, PLDI 2000; Rideau & Leroy, CC 2010) |

*Novelty policy:* We make **no broad novelty claims**. The only potentially novel element is the joint cost-model DAG partitioner that optimizes L1 boundary traffic under simultaneous AVX-512 register-feasibility and formal-verifier step-budget constraints, combined with automatic hierarchical crate composition for SIMD expression DAGs (end-to-end proofs demonstrated up to 10,015 nodes); we treat it as a principled synthesis of the cited prior art.

---

## 7. Explicit System-to-Pillar Mapping (Established Work Built Upon)

We build directly on established compiler, database, and formal-verification systems rather than reinventing their mechanisms. No external code is copied (all implementations below are clean-room Python emitters targeting released Rattle):

- **Rideau & Leroy (CC 2010), *"Validating Register Allocation and Spilling"* (CompCert) → Pillar A (Wide Stages & Spilling)**
  - *Mechanism:* Untrusted register allocator (spilling/reload, live-range splitting, coalescing, rematerialization) paired with a formally verified post-hoc validator.
  - *Mapping:* Rattle already follows the untrusted-generator-plus-checker pattern; Rideau & Leroy's Coq validator is not directly reusable, so we adopt their architectural principle: widen stages (`K > 4` inputs) and allow stages to spill/reload validity words and stack-argument pointers rather than forcing a stage cut every time a deep chain exceeds 4 inputs or 6 GPRs.
- **Menon, Pavlo, & Mowry (PVLDB 2017), *"Relaxed Operator Fusion for In-Memory Databases: Making Compilation, Vectorization, and Prefetching Work Together At Last"* → Staging/Buffer Design & Pillar B Cost Model**
  - *Mechanism:* Deliberately break strict HyPer-style single-loop fusion at cache-resident stage buffers (`B_CHUNK = 256` rows in L1d) guided by a cost model that balances fusion benefit against SIMD/cache/prefetching efficiency.
  - *Mapping:* Directly informs both our L1-resident scratch-buffer staging between proved sub-kernels and our Pillar B partitioner cost model (`alpha_stage + alpha_step * n_steps + alpha_in * n_inputs + alpha_bcast * n_bcasts`).
- **Gokhale et al. (ASPLOS 2024), *"Hydride: A Retargetable and Extensible Synthesis-Based Compiler for Modern Hardware Architectures"* → Pillar B Search / Partitioning Loop**
  - *Mechanism:* Decompose large expressions into bounded-depth subexpression windows, synthesize/lower each window under lane/resource constraints, verify across all lanes, and retry/split on counterexample or failure.
  - *Mapping:* Maps directly to Pillar B's bounded-window partitioning loop: grow candidate subexpression windows up to the register + proof-step budget, validate register feasibility (`try_compile_stage`) and proof checkability, and split/retry when a window fails.
- **Kuepper et al. (PLDI 2023), *"CryptOpt: Verified Compilation with Randomized Program Search for Cryptographic Primitives"* → Empirical Hardware-Guided Cost Calibration**
  - *Mechanism:* Verified assembly generation that beats GCC/Clang by guiding search with actual measured runtime of compiled executables (restricted to straight-line branchless/memory-free crypto primitives).
  - *Mapping:* Motivates calibrating our Pillar B cost model directly against measured Core-2 timings of real extracted Rattle ELFs rather than relying solely on synthetic instruction counts.
- **DBCert (Benzaken et al., *"Translating Canonical SQL to Imperative Code in Coq"*, arXiv:2203.08941; *"A Formalization of SQL with Nulls"*, arXiv:2003.11331) → Reference Only**
  - *Mapping:* Referenced for formal SQL three-valued NULL semantics; our specification remains the **unmodified original** `specs.case_batch_post` from `emit_nullable.py`.
- **Related Work (Verification Decomposition & Verified SIMD Synthesis):**
  - *Dafny/Boogie obligation splitting* (Leino & Wüstholz, CAV 2015; Boogie VCS assertion-batch splitting): splits monolithic verification conditions into smaller, cacheable obligations — directly analogous to our per-stage and hierarchical sub-kernel proof decomposition.
  - *Rake* (Ahmad, Cheung, & Bodik, ASPLOS 2022): verified instruction selection for Halide-style SIMD DSLs via two-stage synthesis.
  - *Microsoft LLM-Vectorizer* (Taneja et al., CGO 2025): LLM-driven SIMD loop vectorization backed by formal equivalence checking (Alive2).

### Narrow Framing of Our Original Contribution
We make **no novelty claim beyond what the literature check supports**. Our narrow engineering contribution is: **(1) a partitioner that jointly optimizes proof cost (verifier step budget), AVX-512/GPR register pressure, and measured L1/runtime cost over nullable CASE-heavy expression DAGs, and (2) automatic machine-checked hierarchical composition of the resulting proved stages against the unmodified whole-expression specification.**
