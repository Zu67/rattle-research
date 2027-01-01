# Case splitting

Write-up: [`RESULTS.md`](RESULTS.md). Frozen plan: [`PLAN.md`](PLAN.md).

Splitting CASE-heavy expression DAGs into proved 4-input stages, composed by a top-level kernel proved against the unmodified whole-expression specification. Recorded proofs used released [Rattle](https://github.com/anthropics/rattle) at `3237c1496` (binary SHA-256 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`).

## What is here

| Path | Role |
|---|---|
| [`PLAN.md`](PLAN.md), [`RESULTS.md`](RESULTS.md) | Preregistered plan and recorded results |
| [`compose_dag.py`](compose_dag.py) | DAG stage composition and kernel proof; `python3 compose_dag.py <case> [workroot]` proves one scale-suite case |
| [`dag_split.py`](dag_split.py) | DAG splitter into 4-input stages |
| [`run_suite.py`](run_suite.py) | Proves the tier_10x, tier_100x, real and unseen suites; appends to `build_results.jsonl` |
| [`run_mutations.py`](run_mutations.py) | Five negative-control mutations on `t10x_tree_01`; rewrites `mutations.json` |
| [`diff_and_bench.py`](diff_and_bench.py), [`harness_case_split.c`](harness_case_split.c) | Differential tests and core-2 timing harness |
| [`gen_unseen.py`](gen_unseen.py), [`unseen_cases.json`](unseen_cases.json) | Post-freeze unseen suite generator and cases |
| [`verify_prev_passing.py`](verify_prev_passing.py), [`prev_passing.json`](prev_passing.json) | Routing check for the 39 previously passing cases |
| [`build_results.jsonl`](build_results.jsonl), [`diff_results.json`](diff_results.json), [`bench_results.json`](bench_results.json), [`mutations.json`](mutations.json) | Recorded proof, differential, timing and mutation results |
| [`../scale/results/cases.json`](../scale/results/cases.json) | 50 of the 53 cases of the scale suite that the drivers read; see below for the three omitted cases |
| [`../staged_composition/compose_staged.py`](../staged_composition/compose_staged.py) | Stage-crate builder and kernel prover imported by `compose_dag.py` |

## Reproduction

Set up the toolchain and the CaseBlocks cache as in [`paper/REPRODUCIBILITY.md`](../../../paper/REPRODUCIBILITY.md) (hierarchical study, steps 1 and 2). Then, from this folder:

```bash
export RATTLE_BIN=/path/to/rattle/build/rattle
export RATTLE_ROOT=/path/to/rattle
export BLOCKS_CACHE="$PWD/../hier_scale/blocks_cache"
export CASE_SPLIT_SCRATCH="$PWD/work"
python3 compose_dag.py t10x_tree_01 "$CASE_SPLIT_SCRATCH/builds"
```

This command proves the stages sequentially. The recorded 19.25 s was measured by `run_suite.py`, which proves stages with two parallel workers. Delete `$CASE_SPLIT_SCRATCH/builds/t10x_tree_01` before repeating the command for a cold measurement.

Expect `"ok": true` for the case and for its `kernel`, and `"run_rc": 0`. The kernel proof is checked against the unmodified original specification; `run_suite.py` records that comparison as `spec_identical`. Recorded `wall_total_s` is 19.25 s with a kernel peak of 973.2 MB. A fresh-clone run on a shared machine took 31.7 s wall with 983.3 MB peak RSS.

Differential-test the produced executable against an independent C evaluator of the original expression (31,360 rows) and check that the stack guard ends in `SIGTRAP`. This does not rewrite `diff_results.json`:

```bash
python3 - <<'EOF'
import re, signal, subprocess, sys
from pathlib import Path
sys.path.insert(0, ".")
import diff_and_bench as D
name = "t10x_tree_01"
D.SCRATCH.mkdir(parents=True, exist_ok=True)
D.compile_harness()
b = D.SCRATCH / "builds" / name / "kernel/kernel"
off = D.get_sym_offsets(b)["kernel::case_batch"]
ref = D.build_ref_so(name, D.load_all_cases()[name]["expr"], D.EXPROOT / name)
nl = "0,16,32,48,64,80,96,112,128,240,256,272,528,2048"
o1 = subprocess.check_output([str(D.HARNESS_BIN), "diff", str(b), hex(off), str(ref), nl], text=True).strip()
o2 = subprocess.check_output([str(D.HARNESS_BIN), "diff-fast", str(b), hex(off), str(ref), nl], text=True).strip()
m1, m2 = re.search(r"DIFF_OK runs=(\d+) rows=(\d+)", o1), re.search(r"DIFF_OK runs=(\d+) rows=(\d+)", o2)
assert m1 and m2, (o1, o2)
p = subprocess.run([str(D.HARNESS_BIN), "diff-stack-trap", str(b), hex(off), str(ref), "16"], capture_output=True)
print("runs", int(m1[1]) + int(m2[1]), "rows", int(m1[2]) + int(m2[2]), "sigtrap", p.returncode in (-signal.SIGTRAP, 128 + signal.SIGTRAP))
EOF
```

Expect `runs 112 rows 31360 sigtrap True`.

One negative control (`mut_wrong_cut_val`), which must be rejected at the kernel `theorem` step. This does not rewrite `mutations.json`:

```bash
python3 - <<'EOF'
import json, sys
from pathlib import Path
sys.path.insert(0, ".")
import compose_dag as CD, dag_split as DS
name, mut = "t10x_tree_01", "mut_wrong_cut_val"
c = next(x for x in json.loads((CD.BASE / "scale/results/cases.json").read_text())["cases"] if x["name"] == name)
import os
wr = Path(os.environ.get("CASE_SPLIT_SCRATCH", str(Path.cwd() / "work"))).resolve() / "mutations"
assert CD.build_dag_pipeline(name, c["expr"], wr, verdict=False)["ok"]
stages = DS.split_expression_dag(c["expr"], share_subexprs=True, reuse_slots=True)["stages"]
CD.generate_dag_kernel_crate(c["expr"], stages, wr / name, mutation=mut)
kr = CD.CS.prove_kernel_crate(stages, wr / name, verdict=False)
print(mut, "killed" if (not kr["ok"]) and kr.get("failed_step") == "theorem" else "SURVIVED", kr.get("failed_step"))
EOF
```

Expect `mut_wrong_cut_val killed theorem`. `python3 run_mutations.py` runs all five controls and rewrites `mutations.json`.

The full suites are `python3 run_suite.py --suite all --workroot "$CASE_SPLIT_SCRATCH/builds" --out "$CASE_SPLIT_SCRATCH/build_results.jsonl"`; pass `--out` so the recorded `build_results.jsonl` is not appended to.

## What is not included

Generated kernel sources, proof artifacts, ELF binaries and caches are not published; the commands above regenerate them.

## Omitted benchmark cases

The expressions for `real_tpcds_q62_ship_5bucket`, `real_tpcds_q48_demo_price` and `real_tpcds_q28_6bucket` were derived from TPC-DS queries and are omitted from the published [`../scale/results/cases.json`](../scale/results/cases.json) for licensing reasons. The published corpus contains the other 50 of the 53 original cases. The recorded results for these three cases remain summarized in [`RESULTS.md`](RESULTS.md), without the expressions. Re-running `verify_prev_passing.py` or another driver over the published corpus processes only the remaining cases; the stored result files retain the original measurements.

## Licensing

The translated expressions `real_tuva_age_9when` (from [Tuva Core](https://github.com/tuva-health/tuva-core)), and `real_cms_hcc_30when_factored` and `real_cms_hcc_12when_cont` (from [The Tuva Project's CMS HCC](https://github.com/tuva-health/cms_hcc)), are licensed under Apache-2.0. The CMS-HCC-style variant `real_cms_hcc_30when_fuller` is attributed to the same CMS HCC project. See [`NOTICE`](../../../NOTICE) and [`LICENSES/Apache-2.0.txt`](../../../LICENSES/Apache-2.0.txt).

## Redactions

Host-specific absolute paths in the drivers and in `build_results.jsonl` were replaced with environment variables (`CASE_SPLIT_SCRATCH`, `$RATTLE_BIN`) or a `work/` default next to the driver. The disk-space check in `run_suite.py` now checks the filesystem of this folder instead of a fixed host path. Commit identifiers of the private development history in `PLAN.md`, `RESULTS.md` and `gen_unseen.py` were replaced with neutral wording; the `plan_freeze_sha` field recorded in `unseen_cases.json` and the `freeze` field in `../scale/results/cases.json` are kept as recorded. Measurements, verdicts, intervals, caveats and limitations are unchanged.

The `plan_freeze_sha`, `freeze` and `source_head` fields record non-public planning commits; they are kept so regenerated files match the recorded ones.
