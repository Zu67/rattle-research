# Phase 1 Generalization Suite (120 In-Grammar Queries + 20 Boundary Probes)

This directory contains the frozen, deterministically generated Phase 1 unseen Spark SQL projection suite used to evaluate soundness and proof completeness in [`paper/FINAL_VERDICT.md`](../../paper/FINAL_VERDICT.md) and [`paper/PAPER_DRAFT.md`](../../paper/PAPER_DRAFT.md). The compiler under evaluation is [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd).

## Files

| File | Description | SHA-256 |
|---|---|---|
| `FREEZE.txt` | Frozen evaluation parameters (commit SHA, deterministic seed, Rattle/Python/PySpark/PyArrow versions) | — |
| `generate_suite.py` | Deterministic generator for the 120 in-grammar queries and 20 out-of-grammar boundary probes | — |
| `corpus_120.json` | Frozen 120-query in-grammar corpus (63 ANSI, 57 LEGACY; 43 INT32, 34 INT64, 43 BOOL; 95/120 nullable; 20-query public API subset) | `79a26c965b092e6e86431a68413feec17c6b75eab532d38f4330167cfcc50f9e` |
| `boundary_probes.json` | 20 out-of-grammar SQL probes that must fail closed without emitting a binary | `95f3696870d2790969611443bd8477e4d2394a75e5fdf3f7bc46ade947ea9099` |

## Deterministic regeneration

`generate_suite.py` derives its PRNG seed strictly from `sha256("rattle-phase1-generalization-v1:" + FROZEN_SHA)[:16]` (`499c04023b9a117f`) and excludes the prior Round-1 blind unseen audit queries (`U01`–`U20`) to guarantee zero overlap.

Running `python3 generate_suite.py` reproduces `corpus_120.json` and `boundary_probes.json` bit-for-bit:

```bash
cd benchmarks/generalization_120
python3 generate_suite.py
```

## Recorded evaluation outcome

- **Soundness (tested against live PySpark 4.0.1):** **0 wrong answers** across **1,026/1,026** parity batches (including 142 ANSI overflow matches), **20/20** fail-closed boundary probes, and **12/12** eligible public-API cold+warm checks.
- **Proof completeness (negative result):** **66/120 (55.0%)** queries proved end-to-end as SIMD (Variant E), missing the pre-registered 95% target.
- **Failure breakdown (8 distinct failure codes, 54 total failures):**
  - Extraction domain Cartesian-product OOM (15)
  - Nested `CASE` proof-script failure (11)
  - Missing `negsuc` import in generated proof (6)
  - `CASE` edge-case proof failure (6)
  - Multi-`WHEN` `CASE` lowering/proof failure (5)
  - `BOOL` nested `CASE` comma syntax bug (5)
  - LEGACY split-helper proof failure (4)
  - `rw` literal rewrite mismatch (2)
- **Scale falloffs:** Queries with 8–10 columns went **0/10** and queries with 21–50 operations went **0/15**. **35/39 (89.7%)** of post-extraction Variant E theorem failures prove under scalar Variant A.

See [`paper/PROOF_BOUNDARIES.md`](../../paper/PROOF_BOUNDARIES.md) for the exact trust boundary of these claims.
