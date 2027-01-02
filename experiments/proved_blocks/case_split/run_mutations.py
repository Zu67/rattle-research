#!/usr/bin/env python3
"""Step 5: Negative controls (5 mutations) that the composed proof MUST reject at rattle theorem."""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(HERE))
import compose_dag as CD
import dag_split as DS

MUTATIONS = [
    ("mut_wrong_cut_val", "Pass original col 0 instead of cut value across a stage cut"),
    ("mut_validity_mixup", "Pass original col 0 validity instead of cut validity across a stage cut"),
    ("mut_wrong_case_arm", "Swap two scratch inputs routed into a CASE/IF arms stage across a cut"),
    ("mut_stale_buf_reuse", "Overwrite a live scratch slot before its consumer reads it"),
    ("mut_tail_offby1", "Loop condition off + 16 < n instead of off < n (drops last 16 rows)"),
]

def main():
    data = json.loads((BASE / "scale/results/cases.json").read_text())
    c = next(x for x in data["cases"] if x["name"] == "t10x_tree_01")
    workroot = Path(os.environ.get("CASE_SPLIT_SCRATCH", str(HERE / "work"))) / "mutations"
    workroot.mkdir(parents=True, exist_ok=True)

    # First ensure unmutated baseline stages are built and cached
    base_res = CD.build_dag_pipeline("t10x_tree_01", c["expr"], workroot, verdict=False)
    assert base_res["ok"], f"Baseline failed: {base_res}"
    plan = DS.split_expression_dag(c["expr"], share_subexprs=True, reuse_slots=True)
    stages = plan["stages"]
    workdir = workroot / "t10x_tree_01"

    results = []
    for mname, desc in MUTATIONS:
        CD.generate_dag_kernel_crate(c["expr"], stages, workdir, mutation=mname)
        kr = CD.CS.prove_kernel_crate(stages, workdir, verdict=False)
        killed = (not kr["ok"]) and (kr.get("failed_step") == "theorem")
        err_line = (kr.get("error", "") or "").splitlines()[0] if kr.get("error") else ""
        rec = {
            "mutation": mname,
            "description": desc,
            "killed": killed,
            "failed_step": kr.get("failed_step"),
            "theorem_sec": kr.get("steps", {}).get("theorem", {}).get("sec"),
            "error_head": err_line[:220],
        }
        results.append(rec)
        print(f"  [{'KILLED' if killed else 'SURVIVED'}] {mname:22s} step={rec['failed_step']} sec={rec['theorem_sec']} :: {rec['error_head'][:100]}", flush=True)

    out = {"target": "t10x_tree_01", "killed": sum(1 for r in results if r["killed"]), "total": len(results), "results": results}
    (HERE / "mutations.json").write_text(json.dumps(out, indent=2))
    print(f"Mutations killed: {out['killed']}/{out['total']}")
    sys.exit(0 if out["killed"] == out["total"] else 1)

if __name__ == "__main__":
    main()
