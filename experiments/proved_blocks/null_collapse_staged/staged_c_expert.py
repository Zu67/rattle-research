#!/usr/bin/env python3
"""Build a staged Clang expert with the same splits and ping-pong buffers as staged.py.

usage: staged_c_expert.py TAG OUTDIR
Writes OUTDIR/cplan.txt for harness_staged.c expert-list entries of kind 'c'.
"""
import ast, importlib.util, json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
PB = HERE.parent
sys.path.insert(0, str(HERE))
import staged

FLAGS = ["clang-19", "-O3", "-march=native", "-mprefer-vector-width=512"]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def w64_grouper():
    # Reuse the existing grouping function without importing the scale study (which has side effects).
    path = PB / "scale" / "study.py"
    tree = ast.parse(path.read_text())
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name == "group_w64":
            nodes.append(n)
        elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "LOOP_HDR" for t in n.targets):
            nodes.append(n)
    import re
    ns = {"re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    return ns["group_w64"]


def case_stages(tag):
    if tag.startswith("bal_"):
        return staged.split_bal_tree(int(tag.split("_")[1]))
    _, length, size, *_ = tag.split("_")
    return staged.split_pressure_stress(int(length), int(size[1:]))


def build(tag, outdir):
    sys.setrecursionlimit(25000)
    outdir = Path(outdir).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    expert = load("nullable_expert", PB.parent / "verified_compiler" / "nullable" / "expert.py")
    group = w64_grouper()
    stages = case_stages(tag)

    def one(item):
        idx, st = item
        cf = outdir / f"cstage_{idx:03d}.c"
        so = outdir / f"cstage_{idx:03d}.so"
        cf.write_text(group(expert.generate(st["expr"], 4, False, "EXPERT")))
        subprocess.check_call(FLAGS + ["-shared", "-fPIC", "-DEXPERT=ex", str(cf), "-o", str(so)])
        a, b, c, d = st["srcs"]
        return f"{so} 0 0 {a} {b} {c} {d} {st['dst']}"

    with ThreadPoolExecutor(max_workers=4) as pool:
        lines = list(pool.map(one, enumerate(stages)))
    plan = outdir / "cplan.txt"
    plan.write_text("\n".join(lines) + "\n")
    return plan


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: staged_c_expert.py TAG OUTDIR")
    print(build(sys.argv[1], sys.argv[2]))
