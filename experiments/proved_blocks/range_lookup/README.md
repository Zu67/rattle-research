# Range lookup

Write-up: [`RESULTS.md`](RESULTS.md). Frozen plan: [`PLAN.md`](PLAN.md). Literature: [`LITERATURE.md`](LITERATURE.md).

A verified range-lookup and bucket-dispatch rewrite pass, proved against the unmodified original specification. Recorded proofs used released [Rattle](https://github.com/anthropics/rattle) at `3237c1496`.

## What is here

| Path | Role |
|---|---|
| [`PLAN.md`](PLAN.md), [`RESULTS.md`](RESULTS.md), [`LITERATURE.md`](LITERATURE.md) | Plan, results, related work |
| [`range_lookup.py`](range_lookup.py) | The rewrite pass |
| [`emit_range_proof.py`](emit_range_proof.py) | Equivalence-proof emitter for the rewrite |
| [`range_pipeline.py`](range_pipeline.py) | Rewrite, stage, prove and emit the verified executable |
| [`run_study4.py`](run_study4.py) | Full study driver (firing-rate audit, targets, held-out suite, negative controls); rewrites `study4_results.json` |
| [`gen_unseen_rl.py`](gen_unseen_rl.py), [`unseen_rl_cases.json`](unseen_rl_cases.json) | Post-freeze held-out suite generator and cases |
| [`study4_results.json`](study4_results.json) | Recorded results, including raw timing samples |
| [`prestage_cse_baseline_fix.json`](prestage_cse_baseline_fix.json) | Corrected pre-stage CSE baselines for three held-out cases |

## Reproduction

Set up the toolchain and the CaseBlocks cache as in [`paper/REPRODUCIBILITY.md`](../../../paper/REPRODUCIBILITY.md) (hierarchical study, steps 1 and 2). Then, from this folder, prove one held-out case cold and differential-test it, without rewriting the recorded results:

```bash
export RATTLE_BIN=/path/to/rattle/build/rattle
export RATTLE_ROOT=/path/to/rattle
export BLOCKS_CACHE="$PWD/../hier_scale/blocks_cache"
export RANGE_LOOKUP_SCRATCH="$PWD/work"
python3 - <<'EOF'
import json, shutil, sys
from pathlib import Path
sys.path.insert(0, ".")
import run_study4 as S
name = "unseen_rl_tax_brackets_10"
S.ensure_harness()
expr = json.loads((S.HERE / "unseen_rl_cases.json").read_text())["cases"][name]["expr"]
cold = S.SCRATCH / "caches_cold" / name
shutil.rmtree(cold, ignore_errors=True)
out = S.SCRATCH / "builds_rl" / name
shutil.rmtree(out, ignore_errors=True)
r = S.RP.build_range_lookup_expression(expr, name=name, out_dir=out, cache_dir=cold, verdict=True)
print(name, "ok", r["ok"], "spec_identical", r["spec_identical"], "fired", r["rl_fired"], "cold_wall_s", r["total_wall_sec"], "peak_rss_mb", r["peak_rss_mb"])
print("diff", S.diff_binary(name, Path(r["binary"]), expr))
EOF
```

Expect `ok True spec_identical True fired True`, and `diff` with 31,360 rows and `stack_trap_sigtrap` true. Recorded: `cold_wall_s` 12.238, `peak_rss_mb` 927.9. A fresh-clone run on a shared machine measured 14.1 s cold and 920.3 MB.

One negative control (`neg_wrong_table_entry` on `unseen_ps_buckets_16`), which must fire and be rejected:

```bash
python3 - <<'EOF'
import json, shutil, sys
sys.path.insert(0, ".")
import run_study4 as S
mut = "neg_wrong_table_entry"
expr = json.loads((S.PB / "prestage_simplify/unseen_prestage_cases.json").read_text())["cases"]["unseen_ps_buckets_16"]["expr"]
cache = S.SCRATCH / "neg_cache"
shutil.rmtree(cache, ignore_errors=True)
bdir = S.SCRATCH / "neg_builds" / mut
shutil.rmtree(bdir, ignore_errors=True)
r = S.RP.build_range_lookup_expression(expr, name="unseen_ps_buckets_16_" + mut, out_dir=bdir, cache_dir=cache, verdict=False, mutation=mut)
print(mut, "fired", bool(r.get("mut_fired")), "rejected", (not r["ok"]) and bool(r.get("mut_fired")))
EOF
```

Expect `neg_wrong_table_entry fired True rejected True`.

The full study is `python3 run_study4.py`; it rewrites `study4_results.json`, so copy it aside first.

## What is not included

Generated kernel sources, proof artifacts, ELF binaries and caches are not published; the commands above regenerate them.

## Omitted benchmark cases

The expressions for `real_tpcds_q62_ship_5bucket`, `real_tpcds_q48_demo_price` and `real_tpcds_q28_6bucket` were derived from TPC-DS queries and are omitted from the published [`../scale/results/cases.json`](../scale/results/cases.json) for licensing reasons. The published corpus contains the other 50 of the 53 original cases. The recorded results for these three cases remain summarized in [`../case_split/RESULTS.md`](../case_split/RESULTS.md) without the expressions; the cases are also included in the synthetic-suite aggregate in [`RESULTS.md`](RESULTS.md). The recorded aggregate used 80 expressions; re-running this audit on the published corpus uses 77.

## Redactions

Host-specific absolute paths in `run_study4.py`, `PLAN.md`, `RESULTS.md`, `study4_results.json` and `prestage_cse_baseline_fix.json` were replaced with `RANGE_LOOKUP_SCRATCH`, `$RATTLE_BIN`, `$BLOCKS_CACHE` or a `work/` default. Private plan-freeze commit identifiers in `RESULTS.md` and `gen_unseen_rl.py` were replaced with neutral wording; the `plan_freeze_sha` recorded in `unseen_rl_cases.json` and `study4_results.json` is kept as recorded. Measurements, verdicts, intervals, caveats and limitations are unchanged.

The `plan_freeze_sha`, `freeze` and `source_head` fields record non-public planning commits; they are kept so regenerated files match the recorded ones.
