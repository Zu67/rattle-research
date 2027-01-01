#!/usr/bin/env python3
"""Verify all previously passing cases still compile monolithically with fix_ab within MAX_MONO_STEPS."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(HERE))
import dag_split as DS

data = json.loads((BASE / "scale/results/cases.json").read_text())
groups = ["tier_1x", "axis_nodes", "axis_depth", "axis_branch", "axis_livev", "real_chains"]
prev_cases = [c for c in data["cases"] if c["group"] in groups]
prev_cases += [c for c in data["cases"] if c["name"] in ("t10x_tree_00", "t10x_chain_06")]

results = []
for c in prev_cases:
    comp = DS.try_monolithic(c["expr"], max_steps=DS.MAX_MONO_STEPS)
    ok = comp is not None
    steps = len(comp.steps) if ok else None
    results.append({"name": c["name"], "group": c["group"], "mono_ok": ok, "steps": steps})

by_grp = {}
for r in results:
    g = r["group"]
    by_grp.setdefault(g, [0, 0])
    by_grp[g][1] += 1
    if r["mono_ok"]:
        by_grp[g][0] += 1

for g, (ok_c, tot) in by_grp.items():
    print(f"  {g:14s}: {ok_c}/{tot} monolithic OK (<= {DS.MAX_MONO_STEPS} steps)")
tot_ok = sum(1 for r in results if r["mono_ok"])
print(f"Total previously passing: {tot_ok}/{len(results)}")
(HERE / "prev_passing.json").write_text(json.dumps({"max_mono_steps": DS.MAX_MONO_STEPS, "passed": tot_ok, "total": len(results), "by_group": by_grp, "cases": results}, indent=2))
