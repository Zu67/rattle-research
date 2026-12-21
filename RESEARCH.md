# Research Synthesis

## 1. What We Know About Upstream Rattle (`anthropics/rattle@3237c1496`)
Verified directly from upstream `anthropics/rattle@3237c1496`:
- **Architecture:** Three core components:
  - `rattle/`: Rust-like dependently-typed compiler, MIR with formal semantics, standard library, and self-hosted verified O3 backend targeting x86-64 Linux executables.
  - `antt/`: Dependent type theory and proof assistant for `requires`/`ensures` contracts and mechanized proofs.
  - `x86-model/`: Formal model of x86 processors and Linux processes in Lean and AnTT.
- **Trusted Computing Base (TCB):** Surface Rattle -> MIR frontend is currently **trusted** (surface language lacks formal semantics). MIR -> x86 Linux executable lowering is formally verified. Research preview, not security audited.
- **Proof & Build Behavior (Verified in `EXP-002`):**
  - Unproved builds succeed quickly but emit `note: this build checks no proof, so no theorem covers it`.
  - Proved builds check typing, theorems, and verdicts via Bazel (`//examples/zlib:programs`: 402.28s cold / 146 actions; 42.79s incremental / 43 actions with 103 cache hits).
  - Inline AVX-512 assembly proofs require explicit `--processor x86-64-v4+vbmi2+vnni+vpopcntdq` (which requires VBMI); without `--processor`, Rattle falls back to non-machine-code bodies.

## 2. Emerging Technical Themes
1. **Compute Throughput vs. Boundary Overhead:** Rattle's verified O3/AVX-512 codegen is genuinely competitive with (and on 25 MB zlib level-6 compression, faster and tighter than) `c_libdeflate` (`EXP-001`). The primary practical bottleneck is **not** raw inner-loop compute—it is the **execution boundary** (CLI subprocess spawn + pipe I/O vs in-process FFI/Arrow buffers).
2. **Verification Cost vs. Query Latency:** Even incremental proof-checked builds take tens of seconds (`EXP-002`), creating a sharp design tension for per-query Spark expression compilation (Project B) vs AOT-verified primitive libraries (Project A).
3. **Hardware Portability:** Databricks clusters span diverse x86-64 (AVX2, AVX-512 without VBMI, AVX-512 with VBMI) and ARM64 (Graviton) instances. Rattle's strict processor-scoped verdicts (`x86-64-v4+vbmi2+vnni+vpopcntdq`) mean ISA portability must be designed up front, not bolted on later.

## 3. Open Hypotheses (Unvalidated)
- **H1 (FFI Feasibility):** Rattle's backend can be adapted or wrapped to emit C-ABI-callable native libraries without invalidating core memory-safety and functional-correctness proofs.
- **H2 (Arrow Integration):** Arrow C Data Interface buffers can be exposed to Rattle with explicit AnTT ownership/aliasing preconditions.
- **H3 (Spark Expression Subset):** A clean vertical slice of Spark nullable fixed-width integer and boolean expressions can be compiled and verified against a formal Spark reference semantics.
