# Phase 5A — Adversarial Prior-Art Review and Novelty Assessment

**Status:** Draft scaffold for the Phase 5 paper. Draft.
**Prepared:** 2026-12-21 (ET), from evidence committed in `Zu67/rattle-research` through `21bf3ac`.
**Evidence base inspected:** recorded benchmark artifacts and reports in `paper/`, `docs/`, [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd), and [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c).

**Posture:** this document tries to *disprove* our novelty. A claim survives only if neither upstream Rattle nor published prior art already provides it, and only if backed by measured artifacts in this repository.

**Claims ledger (does not rewrite this draft):** [`../docs/CLAIMS_REGISTRY.md`](../docs/CLAIMS_REGISTRY.md) C-NOV-\*.

---

## 1. Bottom line (honest)

1. **The strong form of the research hypothesis is currently contradicted by our own validated measurements.** Generated SIMD projection kernels (rattle-spark Variant E) are **slower than fair `clang -O3 -march=native` C on 5/5 benchmark queries** (`E/C = 116.3%–224.3%`, G1B report at `18490b8e`, F-076 closed). The best verified columnar AVX-512 filter kernels are **4%–19% slower** than the fastest branchless C AVX-512 (retrospective per-selectivity best 1.04×–1.16×; best single fixed kernels `i64 rattle_b256` 1.1302× and `i32 rattle_b64` 1.1917×, F-082). Nowhere have we shown generated verified code that *consistently matches or beats* expert native code.
2. **"Verified high-performance machine code, including verified SIMD" is upstream Rattle's contribution, not ours.** Upstream ships a verified zlib whose AVX-512 assembly variant it reports as about 1.5× faster than libdeflate, and a verified compiler from a small expression language to x86-64 executables (`examples/exprc`). Our fused zlib pipeline (3B) *links upstream's* proved `zip::decompress`.
3. **Verified compilation of SQL to executable code is not new either.** DBCert (Benzaken et al., OOPSLA 2022) is a mechanically verified compiler from canonical SQL to imperative code, handling NULL semantics. **GenDB-V** (Lao & Trummer, arXiv:2611.02779, Nov 2026) has AI agents synthesize SQL engines that Verus verifies against a formal SQL specification, and reports verified code 5.69× faster than DuckDB and 2.22× faster than Umbra on TPC-H SF100. GenDB-V overlaps directly with our central question.
4. **What is plausibly ours (bounded integration contributions):**
   - (a) A **per-query, proof-producing** translation from *Spark's* SQL dialect (ANSI and LEGACY overflow modes, left-first NULL/overflow short-circuit, Catalyst `optimizedPlan` rewrites) into Rattle, where each generated kernel carries machine-checked AnTT proofs and a `rattle verdict -O3` machine-code check. The dialect-fidelity bugs we found and fixed (F-046, F-054, F-058) show this is non-trivial engineering.
   - (b) A **documented, adversarially audited evidence trail**: Adversarial audits and differential testing caught silent wrong answers and weak baselines in our own harness (Section 5). This is methodological credibility, not a technical contribution.
   - (c) The **boundary between machine-code verification and in-process execution** (`rattle verdict --image` refuses exported `extern "C"` functions, so every in-process `.so` is `--unproved`) is a concrete, measured limitation. Characterizing it is useful, but it is a limitation, not an achievement.
5. **Provisional answer to "what have we demonstrated that existing systems have not":** at most a *narrow* integration claim, namely per-query translation validation of Spark-dialect projection expressions down to verified x86-64 SIMD machine code, with fail-closed behavior. Even that is conditional: generalization is 15% (3/20) on the Round-1 blind suite at `be79c9e5`, the public SQL API runs scalar Variant A (F-081), and the demo times the unproved `.so`. Phases 1–3 decide whether this claim survives.

---

## 2. Upstream Rattle vs. what we built

| Capability | Upstream Rattle (`3237c1496`) | Ours (rattle-spark / rattle-columnar) | Assessment |
|---|---|---|---|
| Dependent type theory and proof checker (AnTT) | Yes | Used as-is | Upstream |
| `requires`/`ensures` contracts, program logic, `#[total]`/`#[never_panics]` | Yes | Used as-is | Upstream |
| Verified self-hosted O3 backend, `rattle verdict` machine-code check to x86-64 Linux static-PIE | Yes | Used as-is | Upstream |
| Formal x86 + Linux model | Yes | Trusted as-is | Upstream |
| Proved inline AVX-512 assembly (`asm fn`, processor `x86-64-v4+vbmi2+...`) | Yes (zlib assembly variant) | Wrapped in `rattle_simd_lib` primitives (G1) | Mostly upstream; our library packages primitives for SQL lanes |
| Verified zlib, reported ~1.5× faster than libdeflate | Yes | Linked into fused 3B pipeline | Upstream performance result |
| Verified compiler from an expression language to x86 executables (`exprc`) | Yes (compiler itself proved; wrapping u64 arithmetic; prints one value) | Not used directly | Upstream precedent for "verified expression compilation" |
| Spark Catalyst / SQL → Rattle IR extractor (`extract_sql`, `optimizedPlan`) | No | Yes | **Ours** (trusted Python; bounded sampled checker, not proof) |
| Spark-dialect semantics model (ANSI/LEGACY overflow, Kleene 3VL, left-first NULL gating, dead CASE branches) | No | Yes (`docs/semantics.md`, generated specs) | **Ours** (validated differentially vs live PySpark, not against a mechanized Spark semantics) |
| Per-query generated AnTT specs and proofs, pre-optimization root spec (`agrees`) | No | Yes | **Ours** |
| Per-node compositional SIMD tile proofs (F-064 fix), helper opacity (F-038), origin-based helper binding (F-036) | No | Yes | **Ours** (engineering for proof scalability) |
| 8-row SIMD tile lowering of SQL expressions (Variant E) | SIMD primitives upstream/G1 | Lowering + proofs | **Ours** for lowering; currently slower than fair C |
| Fused decompression/decode → filter → projection pipelines | Verified zlib upstream | Yes (3A encoded, 3B zlib streaming) | **Ours** for fusion/streaming; 3B outer pipeline Level 3 today |
| AVX-512 filter gap study (L0→L4 ablation, B sweep, store-forwarding attribution) | No | Yes ([`columnar/rattle_simd_perf/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/rattle_simd_perf)) | **Ours** (measurement study) |
| Spark ↔ verified-machine-code bridge, cache, fallback | No | Yes | **Ours**, with the F-081 caveat (public API defaults to scalar A) |

---

## 3. Adversarial comparison table

"Guarantee level" is our reading of each source's stated claim. Where we did not verify a detail, it says so.

| System | Domain | Input → output | Formal guarantee | Reaches machine code? | Performance posture | Overlap with our claim |
|---|---|---|---|---|---|---|
| **CompCert** (Leroy, CACM 2009) | Verified compiler | C → assembly | Semantics preservation proved in Coq | Yes (assembly) | Competitive with GCC non-optimizing levels (per paper's framing; not re-checked here) | Shows verified compilation is established; does not target SQL |
| **CakeML** (Kumar, Myreen, Norrish, Owens, POPL 2014) | Verified compiler | ML → machine code (x86, ARM, …) | End-to-end verified implementation | Yes | General-purpose | Same |
| **CertiCoq** (Anand et al., CoqPL 2017) | Verified compiler | Coq/Rocq Gallina → C | Verified compiler for Gallina | Via C (C compiler outside) | — | Same |
| **Vellvm** (Zhao, Nagarakatte, Martin, Zdancewic, POPL 2012) | LLVM IR semantics | LLVM IR | Formalized IR for verified transformations | IR level | — | Semantics infrastructure |
| **Alive2** (Lopes, Lee, Hur, Liu, Regehr, PLDI 2021) | Translation validation | LLVM IR optimizations | Bounded translation validation via SMT | IR level | Finds miscompilation | Our per-query proof is translation validation in spirit; Alive2 is bounded, ours is deductive, but ours covers MIR→machine code via Rattle |
| **STOKE** (Schkufza, Sharma, Aiken, ASPLOS 2013) | Superoptimization | x86-64 loops | Stochastic search; equivalence checked by test/validator | Yes | Beats production compilers on some loops | Optimization search, no deductive proof |
| **Souper** (Sasnauskas et al., arXiv 2017) | Superoptimization | LLVM IR | SMT-based synthesizing superoptimizer | IR level | Improves LLVM output | Same |
| **Minotaur** (Liu, Mada, Regehr, OOPSLA 2024) | SIMD superoptimization | LLVM IR with vectors | Synthesis-based; checked by Alive2-style validation | IR level | SIMD-oriented | SIMD optimization without machine-code proof |
| **Chlorophyll** (Phothilimthana et al., PLDI 2014) | Synthesis-aided compilation | Spatial architecture code | Superoptimization with partitioning | Target-specific | Low-power spatial | Same family |
| **Fiat-Crypto** (Erbsen et al., IEEE S&P 2019) | Proof-producing codegen | Field arithmetic specs → C/Zig | Correct-by-construction, proved in Coq | Via C | Competitive with hand-written | Verified generated low-level code exists |
| **Jasmin** (Almeida et al., IEEE S&P 2020) | High-assurance crypto | Jasmin → assembly | Verified compiler; predictable performance | Yes | Matches hand-written assembly | Verified + high-speed code exists |
| **HACL\*** (Zinzindohoué et al., CCS 2017) | Verified crypto library | F\* → C | Memory safety, functional correctness, secret independence | Via C | Comparable to hand-optimized C | Same |
| **Vale** (Bond et al., USENIX Security 2017) | Verified assembly | Annotated assembly | Verified assembly procedures | Assembly | High performance | Verified SIMD assembly exists |
| **EverCrypt** (Protzenko et al., IEEE S&P 2020) | Verified crypto provider | F\*/Vale → C/asm | Agile, verified, multiplexed | Via C/asm | Fast | Same |
| **Bedrock2 / cryptographic server** (Erbsen et al., PLDI 2024, "Foundational Integration Verification of a Cryptographic Server") | End-to-end verified system | bedrock2 → machine code | Functional correctness down to machine code | Yes | — | End-to-end verified systems exist |
| **HyPer** (Kemper & Neumann, ICDE 2011) | Compiling DB engine | SQL → LLVM code | None formal | Yes (via LLVM) | Very fast | Performance baseline class |
| **Umbra** (Neumann & Freitag, CIDR 2020) | Compiling DB engine | SQL → machine code | None formal | Yes | Fast on disk and memory | Baseline class (GenDB-V compares to it) |
| **Velox** (Pedreira et al., VLDB 2022) | Vectorized execution library | Plans → vectorized operators | None formal | Native C++ | Fast | Baseline class |
| **Photon** (Behm et al., SIGMOD 2022) | Vectorized engine for Spark | Spark plans → native vectorized | None formal | Native C++ | Fast | Baseline; confirmed live on Databricks Free Edition, but on ARM |
| **DuckDB** (Raasveldt & Mühleisen, SIGMOD 2019) | Embedded analytics | SQL → vectorized execution | None formal | Native C++ | Fast | Baseline; our kernels beat it only on some sizes |
| **Weld** (Palkar et al., CIDR 2017; PVLDB 2018 journal version) | Cross-library runtime | Library calls → optimized IR | None formal | Via LLVM | Fast | Fusion baseline class |
| **LegoBase** (Klonatos, Koch, Rompf, Chafi, VLDB 2014) | Generative query engines | Scala → specialized code | None formal | Via JVM/compilation | Fast | Generative specialization |
| **Flounder IR / ReSQL** (Funke, Mühlig, Teubner, DaMoN 2020; VLDB J. 2022) | Low-latency query compilation | SQL → machine code | None formal | Yes | Up to 101.1× lower compilation time than LLVM-based | Compilation latency is a known axis; ours is seconds of proof per query |
| **Q\*cert** (querycert.github.io) | Verified query compiler | SQL/OQL subsets → Java/JS/Cloudant/Spark | Coq-defined semantics, verified translations | No | — | Verified SQL compilation precedent |
| **DBCert** (Benzaken et al., OOPSLA 2022) | Verified SQL compiler | Canonical SQL → imperative code (Coq) | Mechanically verified compilation, incl. NULL semantics | No (imperative code / JS) | Not a performance system | **Direct prior art** on verified SQL compilation |
| **HoTTSQL** (Chu, Weitz, Cheung, Suciu, PLDI 2017) | SQL semantics | Query rewrites | Machine-checked equivalences | No | — | Semantics only |
| **Cosette** (Chu et al., CIDR 2017) | SQL equivalence solver | SQL pairs | Automated (counter)proofs | No | — | Semantics only |
| **VeriEQL** (He, Zhao, Wang, Wang, OOPSLA 2024) | Bounded SQL equivalence | SQL pairs | SMT bounded equivalence | No | — | Semantics only |
| **GenDB-V** (Lao & Trummer, arXiv:2611.02779, 2026) | AI-synthesized verified DB engines | SQL templates → verified Rust → native binary | Verus/Z3 proofs against SQLSpec (SQL correctness, safety, termination); rustc and verifier trusted | No (source-level Rust proof; compiled by unverified rustc) | Reports 5.69× DuckDB, 2.22× Umbra (TPC-H SF100) | **Direct overlap** with our central research question |
| **Upstream Rattle** | Verified systems language | Rattle → x86-64 static-PIE | Contracts proved to machine code | Yes | Verified zlib ~1.5× libdeflate (upstream claim) | Supplies our machine-code guarantee |
| **Ours: rattle-spark** | Spark SQL projections → Rattle | Spark SQL → Rattle → static-PIE | Per-query AnTT proofs of kernel contracts + verdict; extractor trusted | Yes (static-PIE only) | Variant E 1.16×–2.24× slower than fair C | Narrow integration |
| **Ours: rattle-columnar** | Verified columnar kernels | Hand-written Rattle | Level-5 on filter kernels (perf study); Level 3 on fused .so | Yes (workers) | 1.04×–1.19× slower than best C AVX-512 | Measurement + fusion |

---

## 4. Classification of our contributions

### 4.1 Narrow integration contributions
- **Per-query proof-producing compilation from Spark-dialect SQL projections to verdict-checked x86-64 machine code.** Prior verified SQL compilers (DBCert, Q\*cert) stop at imperative/high-level code; GenDB-V verifies Rust source and trusts rustc. Our chain continues through Rattle's verified backend to executable bytes. The novelty is the *combination and the dialect fidelity*, not any single layer. Caveat: the per-query "translator" (Python extractor and generators) is trusted, so this is translation validation of generated kernels, not a verified compiler.

### 4.2 Incremental
- Compositional per-node proof generation that brought G1-B SIMD proofs to 4.90–9.57 s (proof engineering on top of AnTT).
- Left-NULL overflow gating (F-046), `optimizedPlan` extraction (F-054), view/CTE fail-closed binding (F-058/F-059): correctness engineering specific to Spark.
- Fused zlib streaming pipeline (3B): composes upstream verified zlib with our filter/projection; outer pipeline Level 3.
- AVX-512 gap study: useful attribution (fusion 31–33%, call boundaries 31–40%, register reuse, 16-lane width; store-forwarding hazard +14%/+24% reproduced in C).

### 4.3 Already solved by upstream Rattle or prior art
- Machine-code verification, verified O3 backend, proved AVX-512 assembly: upstream Rattle.
- Verified decompression faster than libdeflate: upstream Rattle zlib.
- Verified compilation of SQL: DBCert, Q\*cert.
- Automatically generated, formally verified, fast database code: GenDB-V (source-level).
- Verified high-speed SIMD/assembly: Vale, Jasmin, EverCrypt, Fiat-Crypto.
- Query compilation to machine code: HyPer, Umbra, Flounder/ReSQL.

---

## 5. Silent-failure evidence (why the audit trail matters)

Our own harness initially produced silent wrong answers or inflated numbers that adversarial testing caught: F-010 (unsigned compares on signed int64), F-021/F-030 (Arrow offset and physical-type mismatches), F-028 (validity mask bug corrupted ~87.5% of benchmark rows and inflated speed 2.7×), F-046, F-054, F-058, F-067, F-076 (handicapped C baseline), F-083 (width-casting parity comparator). See `SILENT_CORRUPTION_DEMOS.md`. This supports a *process* claim (adversarial review finds real bugs) and also shows our trusted front end is where the bugs were.

---

## 6. Threats to the novelty claim
- Phase 1 may show Variant E generalization below 95% (Round 1: 15%).
- Phase 2 may keep the outer streaming pipeline at Level 3, and libdeflate/zlib-ng may beat the fused pipeline.
- Phase 3 may not close the 16%–124% gap to fair C on projections.
- Databricks Free Edition serverless ran on ARM Neoverse-V1; AVX-512 and x86-64 verified Rattle could not run there, and Photon could not be disabled.
- GenDB-V reports large verified speedups over DuckDB/Umbra; reviewers will compare.

## 7. References (verified against arXiv / Crossref / publisher pages on 2026-12-21)
- X. Leroy. Formal verification of a realistic compiler. CACM 52(7), 2009. doi:10.1145/1538788.1538814
- R. Kumar, M. O. Myreen, M. Norrish, S. Owens. CakeML: a verified implementation of ML. POPL 2014. doi:10.1145/2535838.2535841
- A. Anand et al. CertiCoq: A verified compiler for Coq. CoqPL 2017. https://www.cs.princeton.edu/~appel/papers/certicoq-coqpl.pdf
- J. Zhao, S. Nagarakatte, M. M. Martin, S. Zdancewic. Formalizing the LLVM intermediate representation for verified program transformations. POPL 2012. doi:10.1145/2103621.2103709
- N. P. Lopes, J. Lee, C.-K. Hur, Z. Liu, J. Regehr. Alive2: bounded translation validation for LLVM. PLDI 2021. doi:10.1145/3453483.3454030
- E. Schkufza, R. Sharma, A. Aiken. Stochastic superoptimization. ASPLOS 2013. doi:10.1145/2451116.2451150
- R. Sasnauskas et al. Souper: A Synthesizing Superoptimizer. arXiv:1711.04422, 2017.
- Z. Liu, S. Mada, J. Regehr. Minotaur: A SIMD-Oriented Synthesizing Superoptimizer. OOPSLA 2024 (PACMPL). doi:10.1145/3689766
- P. M. Phothilimthana et al. Chlorophyll: synthesis-aided compiler for low-power spatial architectures. PLDI 2014. doi:10.1145/2666356.2594339
- A. Erbsen, J. Philipoom, J. Gross, R. Sloan, A. Chlipala. Simple High-Level Code for Cryptographic Arithmetic — With Proofs, Without Compromises. IEEE S&P 2019. doi:10.1109/sp.2019.00005
- J. B. Almeida et al. The Last Mile: High-Assurance and High-Speed Cryptographic Implementations. IEEE S&P 2020. doi:10.1109/sp40000.2020.00028
- J.-K. Zinzindohoué, K. Bhargavan, J. Protzenko, B. Beurdouche. HACL\*: A Verified Modern Cryptographic Library. CCS 2017. doi:10.1145/3133956.3134043
- B. Bond et al. Vale: Verifying High-Performance Cryptographic Assembly Code. USENIX Security 2017. https://www.usenix.org/conference/usenixsecurity17/technical-sessions/presentation/bond
- J. Protzenko et al. EverCrypt: A Fast, Verified, Cross-Platform Cryptographic Provider. IEEE S&P 2020. doi:10.1109/sp40000.2020.00114
- A. Erbsen et al. Foundational Integration Verification of a Cryptographic Server. PLDI 2024 (PACMPL). doi:10.1145/3656446
- A. Kemper, T. Neumann. HyPer: A hybrid OLTP&OLAP main memory database system based on virtual memory snapshots. ICDE 2011. doi:10.1109/icde.2011.5767867
- T. Neumann, M. Freitag. Umbra: A Disk-Based System with In-Memory Performance. CIDR 2020. https://www.cidrdb.org/cidr2020/papers/p29-neumann-cidr20.pdf
- P. Pedreira et al. Velox: Meta's Unified Execution Engine. PVLDB 15(12), 2022. doi:10.14778/3554821.3554829
- A. Behm et al. Photon: A Fast Query Engine for Lakehouse Systems. SIGMOD 2022. doi:10.1145/3514221.3526054
- M. Raasveldt, H. Mühleisen. DuckDB: an Embeddable Analytical Database. SIGMOD 2019. doi:10.1145/3299869.3320212
- S. Palkar et al. Weld: A common runtime for high performance data analytics. CIDR 2017; journal version: Evaluating End-to-End Optimization for Data Analytics Applications in Weld. PVLDB 2018. doi:10.14778/3213880.3213890
- Y. Klonatos, C. Koch, T. Rompf, H. Chafi. Building efficient query engines in a high-level language. PVLDB 2014. doi:10.14778/2732951.2732959
- H. Funke, J. Mühlig, J. Teubner. Efficient generation of machine code for query compilers. DaMoN 2020. doi:10.1145/3399666.3399925; Low-latency query compilation. VLDB J. 31, 2022. doi:10.1007/s00778-022-00741-5
- Q\*cert project page. https://querycert.github.io/
- V. Benzaken et al. Translating Canonical SQL to Imperative Code in Coq. OOPSLA 2022 (PACMPL 6). doi:10.1145/3527327
- S. Chu, K. Weitz, A. Cheung, D. Suciu. HoTTSQL: Proving Query Rewrites with Univalent SQL Semantics. PLDI 2017. doi:10.1145/3140587.3062348
- S. Chu et al. Cosette: An Automated Prover for SQL. CIDR 2017.
- Y. He, P. Zhao, X. Wang, Y. Wang. VeriEQL: Bounded Equivalence Verification for Complex SQL Queries with Integrity Constraints. OOPSLA 2024 (PACMPL). doi:10.1145/3649849
- J. Lao, I. Trummer. GenDB-V: AI-Generated and Formally Verified Database Systems. arXiv:2611.02779, 2026.
- Anthropic PBC. Rattle (research preview), commit `3237c1496bb7566637d2bacf51c67d8c984d4e56`. Upstream repository `https://github.com/anthropics/rattle`.
