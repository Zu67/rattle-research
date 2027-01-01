#!/usr/bin/env python3
"""Step 6 (Differential tests) & Step 4 (Core-2 timing against staged Clang + 8 monolithic experts)."""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(BASE / "null_collapse_staged"))
import dag_split as DS
import staged_c_expert as SCE

SCRATCH = Path(os.environ.get("CASE_SPLIT_SCRATCH", str(HERE / "work")))
WORKROOT = SCRATCH / "builds"
EXPROOT = SCRATCH / "experts"
HARNESS_BIN = SCRATCH / "harness_case_split"

EXPERT_CC = {
    "gcc": ["gcc", "-O3", "-march=native"],
    "clang": ["clang-19", "-O3", "-march=native", "-mprefer-vector-width=512"],
}


def compile_harness():
    subprocess.check_call([
        "gcc", "-O2", "-march=native", "-mno-red-zone",
        str(HERE / "harness_case_split.c"),
        str(BASE / "staged_composition/rattle_call_fast.S"),
        "-ldl", "-pthread", "-o", str(HARNESS_BIN),
    ])


def get_sym_offsets(bin_path: Path) -> dict[str, int]:
    out = subprocess.check_output(["nm", "-S", str(bin_path)], text=True)
    syms = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 4:
            syms[parts[3]] = int(parts[0], 16)
    return syms


def gen_independent_ref_c(expr) -> str:
    """Completely independent scalar whole-expression C evaluator (zero shared code with emit_nullable/dag_split)."""
    lines = [
        "#include <stdint.h>",
        "#include <stddef.h>",
        "void ex(int32_t *c0, int32_t *c1, int32_t *c2, int32_t *c3,",
        "        uint16_t *v0, uint16_t *v1, uint16_t *v2, uint16_t *v3,",
        "        int32_t *out, uint16_t *outv, size_t n) {",
        "  for (size_t i = 0; i < n; i++) {",
        "    int32_t vc[4] = {c0[i], c1[i], c2[i], c3[i]};",
        "    int vb[4] = {(v0[i>>4]>>(i&15))&1, (v1[i>>4]>>(i&15))&1, (v2[i>>4]>>(i&15))&1, (v3[i>>4]>>(i&15))&1};",
    ]
    counter = [0]
    def emit(e):
        t = counter[0]; counter[0] += 1
        k = e[0]
        if k == "col":
            c = e[1]
            lines.append(f"    uint32_t x{t} = (uint32_t)vc[{c}]; int b{t} = vb[{c}];")
        elif k == "const":
            v = e[1] & 0xFFFFFFFF
            lines.append(f"    uint32_t x{t} = {v}u; int b{t} = 1;")
        elif k in ("add", "sub", "mul"):
            a = emit(e[1]); b = emit(e[2])
            op = {"add": "+", "sub": "-", "mul": "*"}[k]
            lines.append(f"    uint32_t x{t} = x{a} {op} x{b}; int b{t} = b{a} & b{b};")
        elif k == "if":
            op, col, imm = e[1]
            ta = emit(e[2]); fa = emit(e[3])
            cmp_op = "<" if op == "lt" else ">"
            lines.append(f"    int p{t} = vb[{col}] && (vc[{col}] {cmp_op} ({imm}));")
            lines.append(f"    uint32_t x{t} = p{t} ? x{ta} : x{fa}; int b{t} = p{t} ? b{ta} : b{fa};")
        else:
            raise ValueError(k)
        return t
    root = emit(expr)
    lines += [
        f"    out[i] = (int32_t)x{root};",
        f"    if ((i & 15) == 0) outv[i>>4] = 0;",
        f"    if (b{root}) outv[i>>4] |= (uint16_t)(1u << (i & 15));",
        "  }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def build_ref_so(name: str, expr, outdir: Path) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    cf = outdir / "indep_ref.c"
    so = outdir / "indep_ref.so"
    if not so.exists():
        cf.write_text(gen_independent_ref_c(expr))
        subprocess.check_call(["gcc", "-O0", "-shared", "-fPIC", str(cf), "-o", str(so)])
    return so


def build_staged_clang_and_8_experts(name: str, expr, stages, outdir: Path):
    """Build staged Clang-512 expert (exact same stage DAG) + all 8 monolithic C experts (with 45s per-file compile timeout)."""
    outdir.mkdir(parents=True, exist_ok=True)
    expert = SCE.load("nullable_expert", BASE.parent / "verified_compiler" / "nullable" / "expert.py")
    group = SCE.w64_grouper()
    timeouts = []

    # 1. Staged Clang expert (exact same stages & slots as composed Rattle)
    cplan = outdir / "cplan.txt"
    if not cplan.exists():
        def build_one(item):
            idx, st = item
            cf = outdir / f"cstage_{idx:03d}.c"
            so = outdir / f"cstage_{idx:03d}.so"
            if not so.exists():
                raw_c = expert.generate(st["expr"], 4, False, "EXPERT")
                cf.write_text(group(raw_c))
                try:
                    subprocess.run(EXPERT_CC["clang"] + ["-shared", "-fPIC", "-DEXPERT=ex", str(cf), "-o", str(so)], check=True, timeout=45)
                except subprocess.TimeoutExpired:
                    # Retry without w64 unroll in Clang; if still times out, fall back to GCC -O3 and record
                    cf_raw = outdir / f"cstage_{idx:03d}_raw.c"
                    cf_raw.write_text(raw_c)
                    try:
                        subprocess.run(EXPERT_CC["clang"] + ["-shared", "-fPIC", "-DEXPERT=ex", str(cf_raw), "-o", str(so)], check=True, timeout=45)
                        timeouts.append(f"cstage_{idx:03d}:clang_w64_timeout_used_raw")
                    except subprocess.TimeoutExpired:
                        subprocess.run(EXPERT_CC["gcc"] + ["-shared", "-fPIC", "-DEXPERT=ex", str(cf), "-o", str(so)], check=True, timeout=45)
                        timeouts.append(f"cstage_{idx:03d}:clang_timeout_used_gcc")
            a, b, c, d = st["srcs"]
            return f"{so} 0 0 {a} {b} {c} {d} {st['dst']}"
        with ThreadPoolExecutor(max_workers=4) as pool:
            lines = list(pool.map(build_one, enumerate(stages)))
        cplan.write_text("\n".join(lines) + "\n")

    # 2. All 8 monolithic C experts: {lanes, masks} x {raw, w64} x {gcc, clang-19}
    mlist = outdir / "mono8_list.txt"
    if not mlist.exists():
        jobs = []
        all_tags = []
        for style in ("lanes", "masks"):
            cf = outdir / f"mono_{style}.c"
            if not cf.exists():
                cf.write_text(expert.generate(expr, 4, style == "lanes", "EXPERT"))
            cw = outdir / f"mono_{style}_w64.c"
            if not cw.exists():
                cw.write_text(group(cf.read_text()))
            for cc_name, cc_cmd in EXPERT_CC.items():
                for tag, src_f in ((f"exp_{style}_{cc_name}", cf), (f"exp_{style}_{cc_name}_w64", cw)):
                    so = outdir / f"{tag}.so"
                    all_tags.append((tag, so))
                    if not so.exists():
                        jobs.append((tag, cc_cmd + ["-shared", "-fPIC", "-DEXPERT=ex", str(src_f), "-o", str(so)], so))
        def run_cc(job):
            tag, cmd, so = job
            try:
                subprocess.run(cmd, check=True, timeout=45)
            except subprocess.TimeoutExpired:
                timeouts.append(f"{tag}:compile_timeout_45s")
                if so.exists():
                    so.unlink()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(run_cc, jobs))
        mlines = [f"{tag} {so}" for tag, so in all_tags if so.exists()]
        mlist.write_text("\n".join(mlines) + "\n")
    if timeouts:
        (outdir / "compile_timeouts.json").write_text(json.dumps(timeouts, indent=2))
        print(f"    [WARN] {name} compile timeouts: {timeouts}", flush=True)
    return cplan, mlist


def load_all_cases():
    scale_data = json.loads((BASE / "scale/results/cases.json").read_text())
    unseen_data = json.loads((HERE / "unseen_cases.json").read_text())
    by_name = {}
    for c in scale_data["cases"]:
        by_name[c["name"]] = c
    for c in unseen_data["cases"]:
        by_name[c["name"]] = c
    by_name[unseen_data["cms_hcc_30_fuller"]["name"]] = unseen_data["cms_hcc_30_fuller"]
    return by_name


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--diff", action="store_true")
    ap.add_argument("--bench", action="store_true")
    ap.add_argument("--names", nargs="*", default=None)
    args = ap.parse_args()

    compile_harness()
    cases_by_name = load_all_cases()

    # Load all ok built cases from build_results.jsonl (latest record per name)
    built = {}
    for line in (HERE / "build_results.jsonl").read_text().splitlines():
        if line.strip():
            rec = json.loads(line)
            if rec.get("ok") and rec.get("elf_path") and Path(rec["elf_path"]).exists():
                built[rec["name"]] = rec

    names = args.names if args.names else list(built.keys())

    if args.diff:
        diff_res = {}
        n_list = "0,16,32,48,64,80,96,112,128,240,256,272,528,2048"
        tot_runs = 0
        tot_rows = 0
        for name in names:
            if name not in built:
                continue
            bin_path = Path(built[name]["elf_path"])
            syms = get_sym_offsets(bin_path)
            case_off = syms["kernel::case_batch"]
            ref_so = build_ref_so(name, cases_by_name[name]["expr"], EXPROOT / name)
            out1 = subprocess.check_output([str(HARNESS_BIN), "diff", str(bin_path), hex(case_off), str(ref_so), n_list], text=True).strip()
            out2 = subprocess.check_output([str(HARNESS_BIN), "diff-fast", str(bin_path), hex(case_off), str(ref_so), n_list], text=True).strip()
            m1 = re.search(r"DIFF_OK runs=(\d+) rows=(\d+)", out1)
            m2 = re.search(r"DIFF_OK runs=(\d+) rows=(\d+)", out2)
            assert m1 and m2, f"diff failed on {name}: {out1} | {out2}"
            runs = int(m1.group(1)) + int(m2.group(1))
            rows = int(m1.group(2)) + int(m2.group(2))
            tot_runs += runs; tot_rows += rows
            diff_res[name] = {"ok": True, "runs": runs, "rows": rows, "checked": out1, "fast": out2}
            print(f"  [DIFF_OK] {name:28s} runs={runs} rows={rows}", flush=True)

        # Stack-trap check on representative ELFs
        trap_res = {}
        for tname in [n for n in ("t10x_tree_01", "t100x_tree_00", "t100x_chain_04", "real_cms_hcc_30when_fuller") if n in built]:
            bin_path = Path(built[tname]["elf_path"])
            case_off = get_sym_offsets(bin_path)["kernel::case_batch"]
            ref_so = build_ref_so(tname, cases_by_name[tname]["expr"], EXPROOT / tname)
            p = subprocess.run([str(HARNESS_BIN), "diff-stack-trap", str(bin_path), hex(case_off), str(ref_so), "16"], capture_output=True)
            trapped = (p.returncode == -signal.SIGTRAP) or (p.returncode == 128 + signal.SIGTRAP)
            trap_res[tname] = {"rc": p.returncode, "sigtrap": trapped}
            print(f"  [TRAP]    {tname:28s} rc={p.returncode} sigtrap={trapped}", flush=True)

        out = {"total_binaries": len(diff_res), "total_runs": tot_runs, "total_rows": tot_rows, "cases": diff_res, "stack_traps": trap_res}
        (HERE / "diff_results.json").write_text(json.dumps(out, indent=2))
        print(f"DIFF SUMMARY: {len(diff_res)} binaries, {tot_runs} runs, {tot_rows} rows, 0 mismatches!", flush=True)

    if args.bench:
        bench_path = HERE / "bench_results.json"
        bench_res = json.loads(bench_path.read_text()) if bench_path.exists() else {}
        for name in names:
            if name not in built:
                continue
            bin_path = Path(built[name]["elf_path"])
            syms = get_sym_offsets(bin_path)
            case_off = syms["kernel::case_batch"]
            expr = cases_by_name[name]["expr"]
            plan = DS.split_expression_dag(expr, share_subexprs=True, reuse_slots=True)
            stages = plan["stages"]
            edir = EXPROOT / name
            edir.mkdir(parents=True, exist_ok=True)
            rplan = edir / "rplan.txt"
            rlines = []
            for st in stages:
                st_off = syms[f"{st['name']}::case_batch::asm-code"]
                a, b, c, d = st["srcs"]
                rlines.append(f"{bin_path} {st_off} 0 {a} {b} {c} {d} {st['dst']}")
            rplan.write_text("\n".join(rlines) + "\n")
            cplan, mlist = build_staged_clang_and_8_experts(name, expr, stages, edir)

            bench_res[name] = {}
            for N in (2048, 8192):
                # Choose reps so each sample takes ~0.5-2ms
                n_st = len(stages)
                reps = 100 if n_st <= 8 else (25 if n_st <= 45 else 12)
                if N == 8192:
                    reps = max(4, reps // 4)
                out_b = subprocess.check_output(
                    ["taskset", "-c", "2", str(HARNESS_BIN), "bench",
                     str(bin_path), hex(case_off), str(rplan), str(cplan), str(mlist),
                     str(N), str(reps), "41"],
                    text=True,
                )
                row = {}
                for line in out_b.splitlines():
                    mb = re.search(r"side=(\S+) med_ns=([0-9.]+) iqr_ns=([0-9.]+)", line)
                    if mb:
                        row[mb.group(1)] = {"med_ns": float(mb.group(2)), "iqr_ns": float(mb.group(3))}
                bench_res[name][str(N)] = row
                comp = row["composed_rattle"]["med_ns"]
                sclang = row["staged_clang_B256"]["med_ns"]
                exps = {k: v["med_ns"] for k, v in row.items() if k.startswith("exp_")}
                best_exp_name = min(exps, key=exps.get)
                best_exp = exps[best_exp_name]
                print(
                    f"  [BENCH] {name:26s} N={N:4d} comp={comp:7.3f}ns | sclang={sclang:7.3f}ns ({comp/sclang:.2f}x) "
                    f"| best8={best_exp:7.3f}ns ({comp/best_exp:.2f}x, {best_exp_name})",
                    flush=True,
                )
            bench_path.write_text(json.dumps(bench_res, indent=2))
        print("BENCH COMPLETE!", flush=True)


if __name__ == "__main__":
    main()
