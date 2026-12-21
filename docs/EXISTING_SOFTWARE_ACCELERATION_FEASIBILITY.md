# Item 6 — Existing-Software Acceleration: Feasibility Study

**Status:** Tier 3 research note + a **toy, self-contained demonstration**. Not a production lifter, not a Rattle proof, and not a claim that we can verify arbitrary binaries.
**Direction:** research plan §4, Tier 3.
**Claims:** [`CLAIMS_REGISTRY.md`](CLAIMS_REGISTRY.md) **C-ITEM6-01**.
**Demo:** [`../experiments/existing_software_spec_demo/`](../experiments/existing_software_spec_demo/) (run `python3 -m unittest discover -s experiments/existing_software_spec_demo -v`).
**Evidence cutoff:** research repo `main@187370447082ff9dfa8e49642df8ef7e6a41d45a` (Phase 5B). No LLVM/x86-64 lifting was implemented. Demo `SpecHash` includes the `wrap_i32` AST so a mutated helper body cannot reuse the frozen hash.

---

## 1. Question

Can we treat **existing software** — source, compiler IR, or machine code — as the *input* to the seven-stage engine, the way Spark SQL is the input today?

That would mean:

1. **Extract** a behavioral specification from the artifact.
2. **Freeze** it as the Immutable Specification (stage 3).
3. **Search** for faster candidates (stage 4).
4. **Accept** a candidate only if Verification shows it implements **that** spec (stage 5).
5. **Select** the fastest accepted binary (stages 6–7).

This is the “Photon for everything” story applied to *already-written* kernels (a hot C loop in a bank’s risk library, a NumPy ufunc, a JNI codec), not to SQL.

**Short answer:** extracting a *behavioral* spec from a **tiny, defined-behavior, side-effect-free, terminating, integer** function is feasible and is demonstrated below. Extracting an *intended* spec, or lifting **LLVM IR / x86-64** of realistic C, is a different and much harder problem. It is **not** in Tier 1.

---

## 2. Two specs that people keep conflating

| | **Behavioral equivalence** | **Intended correctness** |
|---|---|---|
| Question | Does the candidate produce the **same observations** as the existing artifact, including its bugs, wrapping, evaluation order, and UB-defined-by-this-build? | Does the candidate satisfy a **human-authored** spec of what the author meant? |
| Frozen object | A spec extracted from the artifact (or from a chosen compilation of it) | A spec written against a requirements document / test oracle / SQL standard |
| What a faster candidate may change | Representation, instruction mix, ISA, fusion — **not** observable results | Same, plus it may **fix** bugs if the human spec says so |
| What it must preserve | Exact outputs, errors, divergence, I/O (if in-spec), even if those are “wrong” | The human spec; the original program may **fail** this spec |
| Rattle analogue today | Pre-opt IR `agrees` is behavioral w.r.t. **extracted IR**, not w.r.t. Spark | Live PySpark differential tests aim at Spark’s **intent as implemented by Spark** |
| Failure mode if mixed | A “fix” of wrapping overflow looks like a speed win and **breaks** callers that depended on wrap | A bit-identical clone of a buggy binary is certified “correct” |

**Item 6, stated precisely, is behavioral.** Intended correctness is the Spark path (human/SQL spec, with Spark as a tested — not proved — oracle). Using existing software as a spec **without** a human rewrite **freezes the bugs**.

The demo’s original kernel **wraps** on 32-bit overflow, then clamps. A human might say “I meant saturating arithmetic.” Saturating arithmetic is a **different spec**. The search is required to **reject** it if the frozen spec is wrapping (deliberate-bug candidate). If product owners wanted saturation, they must **author a new spec** and freeze *that* — they must not silently retarget the extracted one .

---

## 3. Extraction sources (rigorous, not hopeful)

### 3.1 Source code (C, Python, …)

| Tractable today | Already painful | Out of scope for a honest demo |
|---|---|---|
| Pure functions, explicit integer widths, defined wrapping (`uint32_t` casts), no aliasing, no I/O | C `signed` overflow (**UB** — the “behavior” is compiler- and flag-dependent), `restrict` vs aliasing, `volatile`, `long` width | Preprocessor metaprogramming, `setjmp`, inline asm with unmodeled side effects |

C signed overflow is the central theoretical obstruction: ISO C gives **no** behavior to extract. Compilers exploit it. Two compilations of the “same” function can differ, so “the C source” is not a spec. The demo therefore writes wrapping via `uint32_t` (defined) and documents that a naive `#include` of production C would be **unsound**.

Python integers are unbounded; a Python `a * 3 + b` is **not** the same spec as C `int32_t`. The demo’s Python original **models** wrapping explicitly. That is already an extraction choice (an implicit human spec).

### 3.2 Compiler IR (LLVM IR, Clang AST)

| What you get | What you still trust | Why we did not ship a lifter |
|---|---|---|
| Clang AST: surface syntax, types, after macros | The Clang version | AST ≠ operational semantics (sequence points, UB) |
| LLVM IR: SSA, typed memory, explicit wrapping (`add nsw` vs `add`) | LLVM’s own semantics, `nsw`/`nuw` poison, `fast-math` | Alive2/Vellvm exist for **IR transformations**, not for “this IR is the spec of the C program.” Poison/UB still leak. Mapping LLVM IR into AnTT would be a compiler in its own right (CompCert/Vellvm-scale) |

A honest IR path would: parse LLVM IR **without** `nsw` (poison) on the operations we care about, or refuse to extract. That is Track/Tier 3 engineering, not a weekend demo.

### 3.3 x86-64 machine code

| What you get | What you still trust | Why we did not ship a lifter |
|---|---|---|
| Concrete instruction semantics **for the bytes you lifted** | The decoder, the ISA model, the calling convention, the memory model, the parts you did **not** lift (`syscall`, SIMD MXCSR, concurrency) | Rattle already has an x86 model **for code it compiled**. Lifting *foreign* ELF into that model is binary analysis (QEMU/Ghidra/McSema/Remill class), with incomplete coverage of AVX-512, self-modifying code, and computed jumps |

STOKE-style superopt **tests** equivalence of loops; it does not give AnTT proofs. Using Rattle’s x86 model as a lifter would still leave the **host** (stack frames, libc) in the TCB.

**Upstream distinction:** Rattle verifies **its own** backend’s lowering. Item 6 would verify **someone else’s** object against a spec extracted from that object — a different theorem (“this faster PIE refines this lifted spec”), not `rattle verdict` of Rattle-generated MIR.

---

## 4. What the demonstration actually does

Location: [`../experiments/existing_software_spec_demo/`](../experiments/existing_software_spec_demo/).

A single pure function, **defined wrapping i32** `scale_then_clamp`:

\[
r = \mathrm{wrap}_{32}(3a + b),\quad
\mathrm{out} = \mathrm{clamp}(r, lo, hi)
\]

with `clamp` using **signed** compares, and `lo <= hi` required.

| Piece | Role in the seven-stage pipeline |
|---|---|
| `original.c` / `original.py` | Existing software (Frontend input). C uses `uint32_t` wrapping so the source **has** a behavior |
| `extract_spec.py` | Toy Frontend: Python AST of a **restricted subset** → frozen spec object (`SpecHash`) |
| `spec.py` | Immutable Specification (stage 3). Frozen as a pure function + JSON digest. Candidates must not import a rewritten spec |
| `candidates.py` | Optimization stand-ins: (A) semantic-preserving rewrite (different association, still wrap+clamp); (B) saturating “fix”; (C) unsigned clamp; (D) off-by-one exclusive `hi` |
| `test_feasibility.py` | Verification + Benchmarking **stand-ins**: exhaustive + boundary differential tests. **Not** `rattle theorem` |

**What passing tests mean:** on this toy, a wrapping-preserving candidate matches the frozen spec on the enumerated domain, and the three deliberate bugs **diverge on documented cases**. C and Python originals match when `gcc` is present.

**What they do not mean:** that we lifted LLVM or x86; that AnTT proved anything; that search found a faster kernel; that production C is in scope.

---

## 5. Theoretical and practical limitations

These are **reasons Item 6 stays Tier 3**, not a punch list we pretend the demo solved.

### 5.1 Aliasing and memory

C `int *p, *q` may overlap. LLVM `noalias` / `restrict` is a **permission**, not a proof. A candidate that loads once and reuses a register is unsound if the original could see a store through a second pointer. AnTT/Rattle can prove non-aliasing **for Rattle programs it typed**; it cannot assume foreign C was `restrict`-correct. Feasible subset: no pointers except in/out buffers with explicit `n` and a host-checked `requires` (the same wall as `rattle verdict --image` refusing `extern "C"`).

### 5.2 Floating-point non-associativity

`(a + b) + c` ≠ `a + (b + c)` in IEEE-754. `fast-math`, FMA contraction, and FTZ/DAZ change the spec. A behavioral spec must pin **rounding mode, denormals, and whether FMA is allowed**. Intended specs (“relative error ≤ 2 ulp”) are a different, weaker contract and would **not** be `agrees`-style bit equality. The demo uses integers **only**.

### 5.3 Undefined behavior

Signed overflow, out-of-bounds, use-after-free, data races, shifting ≥ width: **no unique behavior**. Extracting “what gcc -O3 did this Tuesday” is a spec of **that binary**, not of the source. That is sometimes useful (accelerate this `.so` as shipped) and must be labeled as such. It is not “the function’s meaning.”

### 5.4 Side effects and I/O

If the original logs, writes files, or mutates globals, behavioral equivalence includes those traces. Verified acceleration that drops a log line is a spec change. Feasible subset: **pure** functions. Spark kernels today are already in that subset (plus unconfined `main` I/O, TCB T9).

### 5.5 Loops and termination

`#[total]` / `rattle theorem` demand termination. Extracting a spec from a loop requires a variant or a bounded unrolling. Infinite loops, `for(;;)` servers, and I/O-driven loops have **no** finite AnTT spec of the form used for `run_batch`. Feasible subset: counted loops with a proved `i < n` bound (the batch kernels we already write by hand).

### 5.6 Proof scaling

Earlier profiling measured a **10-op** monolithic proof-step cliff and an `O(N)` opaque-helper recovery up to 100 ops on **generated** Spark specs. A lifted C function with nested loops, bitfields, and memcpy would recreate that cliff **without** a `HelperPlan`. Item 6 does not get a free pass on F-038/F-064/F-075.

### 5.7 ISA and OS

Rattle verdict is **x86-64 Linux static-PIE**. Existing software on ARM Databricks, Windows, or with glibc syscalls is outside the backend. Phase 4 already hit this wall (ARM Neoverse-V1; Rattle NOT RUN).

### 5.8 The verifier wall still applies

Even a perfect extractor only produces `SpecArtifact`. Faster candidates must still pass `rattle theorem` + `rattle verdict -O3`. Item 6 does **not** weaken C-TCB-01. AI-proposed rewrites (Tier 3) sit **before** that wall, never after.

---

## 6. Relation to prior art (no novelty inflation)

| System | Relation to Item 6 |
|---|---|
| **CompCert** | Verified compilation of **a** C (a large subset) **forward**. We would need the **inverse** (C → spec) plus a second verified compiler. CompCert does not extract specs from gcc binaries. |
| **Alive2** | Bounded translation validation of **LLVM optimizations**. Complementary to checking that a candidate IR refines extracted IR; does not produce AnTT machine-code proofs. |
| **STOKE / Souper / Minotaur** | Search for faster ISA/IR; equivalence by tests or SMT. Our Track 4 analogue, **if** the spec is frozen. They do not claim Rattle-level ELF proofs. |
| **McSema / Remill / Ghidra** | Machine-code lifting to LLVM. Would be a Frontend for §3.3; TCB would include the lifter. Not used here. |
| **Rattle `examples/exprc`** | Upstream: verified compiler from a **small expression language** to x86. Precedent for “expression → proved ELF,” not for lifting existing C. |
| **Our Spark path** | Human/SQL **intent** (tested vs Spark) + generated spec from IR. Item 6 replaces the SQL Frontend with an extracted one; Verification/Selection stay the same contract. |

---

## 7. Recommended posture if this is ever promoted

1. **Stay behavioral** unless a human writes a new spec.
2. **Refuse** to extract C with signed overflow, aliasing, or FP until those are rewritten into defined operations (the demo’s `uint32_t` discipline).
3. **Do not** wire `emitter.py` or a decompiler into `rattle-spark` and call it Item 6.
4. Promote only as a Track 2 Frontend that emits `IRModule` + `SpecHash` into the research plan (§5). The demo’s `SpecHash` JSON is a sketch of that object, not the production schema.
5. Passing `unittest` on the toy demo is **not** evidence for C-ITEM6-01 as a general claim on production C/LLVM software.

---

## 8. Reproduction

```bash
python3 -m unittest discover -s experiments/existing_software_spec_demo -v
# optional, if gcc is on PATH (the unittest compiles original.c when it can):
python3 experiments/existing_software_spec_demo/test_feasibility.py
```

Expected: `OK`, 0 failures. If `gcc` is missing, C-vs-Python tests skip; Python spec/candidate tests still run. A skip-masked run is **not** a C-equivalence result (same process rule as `F-085`).
