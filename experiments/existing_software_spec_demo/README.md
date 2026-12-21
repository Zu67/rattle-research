# Existing-software spec extraction demo (Item 6)

Toy, self-contained demonstration for [`docs/EXISTING_SOFTWARE_ACCELERATION_FEASIBILITY.md`](../../docs/EXISTING_SOFTWARE_ACCELERATION_FEASIBILITY.md).

**This is not** LLVM/x86 lifting, not `rattle theorem`, and not a speed claim.

## What it contains

| File | Role |
|---|---|
| `original.c` | Existing C kernel: defined wrapping `uint32_t` `3*a+b`, then signed clamp |
| `original.py` | Python twin of that kernel (explicit wrap; Python `int` is **not** i32 by default) |
| `extract_spec.py` | Restricted Python-AST frontend → frozen spec object (`wrap_i32` body is part of the hash) |
| `spec.py` | Immutable specification (stage 3 stand-in) |
| `candidates.py` | Preserving rewrite vs three deliberate bugs |
| `test_feasibility.py` | Boundary + exhaustive differential tests |

## Run

From the repository root:

```bash
python3 -m unittest discover -s experiments/existing_software_spec_demo -v
```

If `gcc` is on `PATH`, the suite also compiles `original.c` and checks C vs Python. If `gcc` is missing, those tests are skipped; the Python spec/candidate tests still run. A skip of the C tests is **not** a C-equivalence pass.
