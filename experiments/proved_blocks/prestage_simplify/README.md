# Pre-stage simplification

Write-up: [`RESULTS.md`](RESULTS.md). Frozen plan: [`PLAN.md`](PLAN.md). Literature: [`LITERATURE.md`](LITERATURE.md).

A simplification pass before staging (path-sensitive range and validity propagation, dead-arm elimination, identical-arm merging, constant folding and CSE). The simplified program is proved equivalent to the original specification. Recorded proofs used released [Rattle](https://github.com/anthropics/rattle) at `3237c1496`.

## What is here

| Path | Role |
|---|---|
| [`PLAN.md`](PLAN.md), [`RESULTS.md`](RESULTS.md), [`LITERATURE.md`](LITERATURE.md) | Plan, results, related work |
| [`simplify_dag.py`](simplify_dag.py) | The simplification pass |
| [`emit_equiv_proof.py`](emit_equiv_proof.py) | Equivalence-proof emitter for the simplification |
| [`prestage_pipeline.py`](prestage_pipeline.py) | Simplify, stage, prove and emit the verified executable |
| [`run_study1.py`](run_study1.py) | Full study driver (target 6, post-freeze 6, negative controls, diff, timing); rewrites `study1_results.json` and `negative_controls.json` |
| [`gen_unseen_prestage.py`](gen_unseen_prestage.py), [`unseen_prestage_cases.json`](unseen_prestage_cases.json) | Post-freeze suite generator and cases |
| [`study1_results.json`](study1_results.json), [`negative_controls.json`](negative_controls.json) | Recorded results |

## Reproduction

Set up the toolchain and the CaseBlocks cache as in [`paper/REPRODUCIBILITY.md`](../../../paper/REPRODUCIBILITY.md) (hierarchical study, steps 1 and 2). Then, from this folder, prove one post-freeze case from an empty stage cache, without rewriting the recorded results:

```bash
export RATTLE_BIN=/path/to/rattle/build/rattle
export RATTLE_ROOT=/path/to/rattle
export BLOCKS_CACHE="$PWD/../hier_scale/blocks_cache"
export PRESTAGE_SIMPLIFY_SCRATCH="$PWD/work"
python3 - <<'EOF'
import json, shutil, sys
from pathlib import Path
sys.path.insert(0, ".")
import run_study1 as S
name = "unseen_ps_ladder_60"
S.ensure_harness()
expr = json.loads((S.HERE / "unseen_prestage_cases.json").read_text())["cases"][name]["expr"]
shutil.rmtree(S.CACHE_DIR, ignore_errors=True)
r = S.PP.build_simplified_expression(expr, name, out_dir=S.BUILD_ROOT / name, cache_dir=S.CACHE_DIR, verdict=True)
print(name, "ok", r["ok"], "spec_identical", r["spec_identical"], "wall", r["total_wall_sec"], "rss", r["peak_rss_mb"])
print("diff", S.diff_binary(name, Path(r["binary"]), expr))
EOF
```

Expect `ok True` and `spec_identical True`, and a diff of 31,360 rows with `stack_trap_sigtrap` true. The recorded entry for this case in `study1_results.json` has `total_wall_sec` 8.817 and `peak_rss_mb` 957.0; `RESULTS.md` notes that this entry used a warm stage cache, and gives 13.8–24.8 s for fully cold runs of the post-freeze cases.

The full study is `python3 run_study1.py`; it rewrites `study1_results.json` and `negative_controls.json`, so copy them aside first.

## What is not included

Generated kernel sources, proof artifacts, ELF binaries and caches are not published; the commands above regenerate them.

## Redactions

Host-specific absolute paths in `run_study1.py`, `RESULTS.md` and `negative_controls.json` were replaced with `PRESTAGE_SIMPLIFY_SCRATCH`, `$RATTLE_BIN` or a `work/` default. The empty plan file used by the timing harness is now written in the scratch directory instead of a shared temporary directory. A private plan-freeze commit identifier was removed from `RESULTS.md`; the `plan_freeze_sha` recorded in `unseen_prestage_cases.json` is kept as recorded. Measurements, verdicts, intervals, caveats and limitations are unchanged.

The `plan_freeze_sha`, `freeze` and `source_head` fields record non-public planning commits; they are kept so regenerated files match the recorded ones.
