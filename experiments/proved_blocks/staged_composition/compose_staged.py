#!/usr/bin/env python3
"""Route (i) end-to-end machine-checked composition of staged Rattle kernels.

Builds each stage as a separately proved Rattle library crate (interface, contracts,
theorem, typing, bodies) using released rattle@3237c1496, then builds a top-level
kernel crate whose #[total] #[never_panics] pub fn case_batch allocates stack-resident
L1 scratch buffers (B = 256), loops over chunks (including tails for any N % 16 == 0),
calls the stage crates in sequence, and is proved against the UNMODIFIED original
whole-expression spec (case_batch_post). Links all crates via rattle verdict into
one verified x86-64 ELF executable (eliminating the trusted C driver).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
sys.setrecursionlimit(20000)
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (PB / "lib", PB / "gpr_spill_fix", PB / "codegen_opts", PB / "scale",
          PB / "register_pressure_review", PB / "null_collapse_staged",
          PB.parent / "verified_compiler"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import improved_opt as IO
import staged as ST
import tool

B_CHUNK = 256
W_CHUNK = B_CHUNK // 16  # 16
Z_OP = {"add": "+ℤ", "sub": "-ℤ", "mul": "*ℤ"}


def run_timed(cmd, cwd=None, timeout=1800):
    """Run command and capture exact wall time and child peak RSS (KB) via os.wait4."""
    import tempfile
    t0 = time.perf_counter()
    with tempfile.TemporaryFile(mode="w+b") as out_f:
        p = subprocess.Popen(
            [str(c) for c in cmd],
            cwd=cwd or tool.root,
            stdout=out_f,
            stderr=subprocess.STDOUT,
        )
        _, status, rusage = os.wait4(p.pid, 0)
        wall = round(time.perf_counter() - t0, 3)
        rc = os.waitstatus_to_exitcode(status)
        out_f.seek(0)
        log = out_f.read().decode("utf-8", errors="replace")
        rss_kb = int(rusage.ru_maxrss)
    return rc, log, wall, rss_kb


def build_stage_crate(st_name: str, st_expr, workdir: Path, force: bool = False) -> dict:
    """Emit and prove one stage as a standalone Rattle library crate."""
    d = workdir / st_name
    if not force and (d / f"{st_name}.theorem").exists() and (d / f"{st_name}.bodies").exists() and (d / "meta.json").exists():
        meta = json.loads((d / "meta.json").read_text())
        meta["cached"] = True
        return meta

    raw = workdir / f"{st_name}_raw"
    if raw.exists():
        shutil.rmtree(raw)
    raw.mkdir(parents=True, exist_ok=True)
    if d.exists():
        shutil.rmtree(d)
    (d / "src").mkdir(parents=True, exist_ok=True)

    c = IO.recover_improved(st_expr)
    IO.emit_tail_safe(c, raw)

    rt = (raw / "main.rt").read_text().replace("Rattle.kernel.", f"Rattle.{st_name}.")
    rt = rt.replace("asm fn case_batch(", "pub asm fn case_batch(")
    rt = rt[:rt.index("fn main() -> u8")]
    (d / "src/lib.rt").write_text(rt)

    sp = (raw / "specs.antt").read_text().replace("Rattle.kernel.", f"Rattle.{st_name}.")
    (d / "specs.antt").write_text(sp)

    inv = (raw / "invariants.antt").read_text().replace("Rattle.kernel.", f"Rattle.{st_name}.")
    inv = inv.replace("main-given, case_batch-given", "case_batch-given")
    inv = inv[:inv.index("abbrev pub main")]
    (d / "invariants.antt").write_text(inv)

    pr = (raw / "proofs.antt").read_text().replace("Rattle.kernel.", f"Rattle.{st_name}.")
    (d / "proofs.antt").write_text(pr)

    shutil.rmtree(raw, ignore_errors=True)

    R = tool.R
    IF = tool.IF
    CIF = ["--codegen-interface", tool.L("core", "rtc"), "--codegen-interface", tool.L("std", "rtc")]
    CON = tool.CON
    PROC = tool.PROC
    lib_crates = ",".join(tool.LIBRARY_CRATES)
    root_rt = d / "src/lib.rt"

    steps = [
        ("interface", [R, "interface", "--crate-name", st_name, "--output", d / f"{st_name}.rti",
                       "--codegen-output", d / f"{st_name}.rtc", *IF, *CIF, "--untracked", root_rt]),
        ("contracts", [R, "contracts", "--crate-name", st_name, "--library-crates", lib_crates,
                       "--output", d / f"{st_name}.contracts", "--threads", "4",
                       *tool.logic(True, False), *IF, *CON, "--antt", f"Lib.antt={d}/specs.antt",
                       "--untracked", root_rt]),
        ("theorem", [R, "theorem", "--crate-name", st_name, "--output", d / f"{st_name}.untyped-theorem",
                     "--threads", "4", *tool.logic(True, False), *IF, "--processor", PROC, *CON,
                     "--contracts", d / f"{st_name}.contracts",
                     "--antt", f"Lib.antt={d}/proofs.antt",
                     "--antt", f"Invariants.antt={d}/invariants.antt",
                     "--untracked", root_rt]),
        ("typing", [R, "typing", "--crate-name", st_name, "--output", d / f"{st_name}.theorem",
                    "--threads", "4", *tool.logic(True, False), *CON,
                    "--contracts", d / f"{st_name}.contracts", d / f"{st_name}.untyped-theorem"]),
        ("bodies", [R, "bodies", "--crate-name", st_name, "--threads", "1",
                    "--output", d / f"{st_name}.bodies", *IF, *CIF,
                    "--export-output", d / f"{st_name}.rtg", root_rt]),
    ]

    meta = {"name": st_name, "ok": False, "steps": {}, "peak_rss_mb": 0.0, "total_sec": 0.0}
    for sname, cmd in steps:
        rc, log, wall, rss_kb = run_timed(cmd)
        (d / f"{sname}.log").write_text(log)
        rss_mb = round(rss_kb / 1024.0, 1)
        meta["steps"][sname] = {"rc": rc, "sec": wall, "rss_mb": rss_mb}
        meta["peak_rss_mb"] = max(meta["peak_rss_mb"], rss_mb)
        meta["total_sec"] = round(meta["total_sec"] + wall, 3)
        if rc != 0:
            meta["failed_step"] = sname
            meta["error"] = log[:2500]
            (d / "meta.json").write_text(json.dumps(meta, indent=2))
            return meta
    (d / f"{st_name}.untyped-theorem").unlink(missing_ok=True)
    for cdir in d.glob("*.cache"):
        shutil.rmtree(cdir, ignore_errors=True)
    meta["ok"] = True
    (d / "meta.json").write_text(json.dumps(meta, indent=2))
    return meta


def _match_stage_to_whole(st_expr, srcs, slot_to_whole, whole_expr, used_roots=None):
    """Map every AST node id(u) in st_expr to its corresponding node in whole_expr."""
    if used_roots is None:
        used_roots = set()
    whole_order, whole_index = N.gen.dag_nodes(whole_expr)
    key_to_wholes = {}
    node_key = {}
    for w in whole_order:
        k = w[0]
        if k == "col":
            ck = ("col", w[1])
        elif k == "const":
            ck = ("const", w[1])
        elif k in ("add", "sub", "mul"):
            ck = (k, node_key[id(w[1])], node_key[id(w[2])])
        elif k == "if":
            ck = ("if", tuple(w[1]), node_key[id(w[2])], node_key[id(w[3])])
        else:
            raise ValueError(f"unexpected node {k}")
        node_key[id(w)] = ck
        key_to_wholes.setdefault(ck, []).append(w)

    st_order, st_index = N.gen.dag_nodes(st_expr)
    st_to_whole = {}
    st_key = {}
    for u in st_order:
        k = u[0]
        if k == "col":
            src = srcs[u[1]]
            if src < 4:
                ck = ("col", src)
            else:
                w = slot_to_whole[src]
                ck = node_key[id(w)]
        elif k == "const":
            ck = ("const", u[1])
        elif k in ("add", "sub", "mul"):
            ck = (k, st_key[id(u[1])], st_key[id(u[2])])
        elif k == "if":
            cmp_col = srcs[u[1][1]]
            assert cmp_col < 4, f"condition col {u[1][1]} maps to scratch {cmp_col}"
            ck = ("if", (u[1][0], cmp_col, u[1][2]), st_key[id(u[2])], st_key[id(u[3])])
        else:
            raise ValueError(f"unexpected stage node {k}")
        st_key[id(u)] = ck
        assert ck in key_to_wholes, f"stage node {u[0]} not found in whole_expr!"
        st_to_whole[id(u)] = key_to_wholes[ck][0]

    # Pick the first unused whole_expr node matching st_expr's root key (handles identical sibling subtrees in bal_64)
    root_ck = st_key[id(st_expr)]
    w_root = next((w for w in key_to_wholes[root_ck] if id(w) not in used_roots), key_to_wholes[root_ck][0])
    used_roots.add(id(w_root))
    exact_map = {}
    def align(u, w):
        exact_map[id(u)] = w
        k = u[0]
        if k in ("add", "sub", "mul"):
            align(u[1], w[1])
            align(u[2], w[2])
        elif k == "if":
            align(u[2], w[2])
            align(u[3], w[3])
    align(st_expr, w_root)
    st_to_whole.update(exact_map)

    return st_order, st_index, st_to_whole, whole_order, whole_index


def _stage_operand_term(u_child, srcs):
    if u_child[0] == "col":
        p = u_child[1]
        return f"c{srcs[p]}" if srcs[p] < 4 else f"x{p}"
    if u_child[0] == "const":
        return N.z(u_child[1])
    raise AssertionError("only col/const can have refl path here")


def _emit_stage_composition_lemmas(s_idx: int, st: dict, slot_to_whole: dict, whole_expr, whole_sval, used_roots=None):
    """Generate pure AnTT lemmas st{s}_row and st{s}_val for stage s_idx."""
    alias = f"S{s_idx}"
    st_expr = st["expr"]
    srcs = st["srcs"]
    st_sval = N.Validity(st_expr)
    st_order, st_index, st_to_whole, whole_order, whole_index = _match_stage_to_whole(
        st_expr, srcs, slot_to_whole, whole_expr, used_roots=used_roots
    )

    scratch_pos = [pos for pos in range(4) if srcs[pos] >= 4]
    c_args = "c0 c1 c2 c3"
    b_args = "b0 b1 b2 b3"
    w_args = f"{c_args} {b_args}"

    st_c_args = [f"c{srcs[p]}" if srcs[p] < 4 else f"x{p}" for p in range(4)]
    st_b_args = [f"b{srcs[p]}" if srcs[p] < 4 else f"vx{p}" for p in range(4)]
    st_args = " ".join(st_c_args + st_b_args)

    x_binders = (" (" + " ".join(f"x{p}" for p in scratch_pos) + " : ℤ)") if scratch_pos else ""
    vx_binders = (" (" + " ".join(f"vx{p}" for p in scratch_pos) + " : Bool)") if scratch_pos else ""
    x_names = (" " + " ".join(f"x{p}" for p in scratch_pos)) if scratch_pos else ""
    vx_names = (" " + " ".join(f"vx{p}" for p in scratch_pos)) if scratch_pos else ""

    hx_types = ""
    hx_names = ""
    hvx_types = ""
    hvx_names = ""
    for p in scratch_pos:
        w_idx = whole_index[id(slot_to_whole[srcs[p]])]
        hx_types += f" → x{p} ≡ S.e_{w_idx} {w_args}"
        hx_names += f" hx{p}"
        hvx_types += f" → vx{p} ≡ S.ve_{w_idx} {w_args}"
        hvx_names += f" hvx{p}"

    st_root_i = st_index[id(st_expr)]
    w_root_node = st_to_whole[id(st_expr)]
    w_root_i = whole_index[id(w_root_node)]

    unfold_row = set()
    row_lets = []

    def row_operand_path(u_child):
        ck = u_child[0]
        if ck == "col":
            p = u_child[1]
            return "refl" if srcs[p] < 4 else f"hx{p}"
        if ck == "const":
            return "refl"
        return f"h_{st_index[id(u_child)]}"

    for u in st_order:
        ui = st_index[id(u)]
        w = st_to_whole[id(u)]
        wi = whole_index[id(w)]
        k = u[0]
        if k == "col":
            p = u[1]
            if srcs[p] < 4:
                unfold_row.add(f"{alias}.e_{ui}")
                unfold_row.add(f"S.e_{wi}")
                row_lets.append(f"    let h_{ui} : {alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} = refl in")
            else:
                unfold_row.add(f"{alias}.e_{ui}")
                unfold_row.add(f"S.e_{wi}")
                w_body = N.spec_body(whole_index, w)
                assert w_body.startswith("(wrapped 32 ") and w_body.endswith(")"), f"unexpected w_body: {w_body}"
                inner = w_body[len("(wrapped 32 "):-1]
                inner_q = re.sub(r"\be_(\d+)\b", r"S.e_\1", inner)
                row_lets.append(
                    f"    let h_{ui} : {alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} =\n"
                    f"        ap (wrapped 32) hx{p} ∙ wrap32_idem {inner_q} in"
                )
        elif k == "const":
            unfold_row.add(f"{alias}.e_{ui}")
            unfold_row.add(f"S.e_{wi}")
            row_lets.append(f"    let h_{ui} : {alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} = refl in")
        elif k in ("add", "sub", "mul"):
            unfold_row.add(f"{alias}.e_{ui}")
            unfold_row.add(f"S.e_{wi}")
            pa = row_operand_path(u[1])
            pb = row_operand_path(u[2])
            if pa == "refl" and pb == "refl":
                proof = "refl"
            else:
                ta = f"({pa} i)" if pa != "refl" else _stage_operand_term(u[1], srcs)
                tb = f"({pb} i)" if pb != "refl" else _stage_operand_term(u[2], srcs)
                proof = f"λ i. wrapped 32 ({ta} {Z_OP[k]} {tb})"
            row_lets.append(f"    let h_{ui} : {alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} = {proof} in")
        elif k == "if":
            unfold_row.add(f"{alias}.e_{ui}")
            unfold_row.add(f"S.e_{wi}")
            ht = f"h_{st_index[id(u[2])]}"
            hf = f"h_{st_index[id(u[3])]}"
            cmp_col = srcs[u[1][1]]
            pred = N.pred_of((u[1][0], cmp_col, u[1][2]))
            row_lets.append(
                f"    let h_{ui} : {alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} =\n"
                f"        λ i. cond {pred} ({ht} i) ({hf} i) in"
            )

    row_target = f"S.case_row {w_args}" if id(w_root_node) == id(whole_expr) else f"S.e_{w_root_i} {w_args}"
    row_lemma = (
        f"st{s_idx}_row : ({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hx_types}\n"
        f"    → {alias}.case_row {st_args} ≡ {row_target}\n"
        f"unfolding {' '.join(sorted(unfold_row))}\n"
        f"st{s_idx}_row {c_args}{x_names} {b_args}{vx_names}{hx_names} =\n"
        + "\n".join(row_lets) + f"\n    h_{st_root_i}\n"
    )

    unfold_val = set()
    val_lets = []
    for u in st_order:
        if st_sval.memo[id(u)] is None:
            continue
        ui = st_index[id(u)]
        w = st_to_whole[id(u)]
        wi = whole_index[id(w)]
        unfold_val.add(f"{alias}.ve_{ui}")
        unfold_val.add(f"S.ve_{wi}")
        k = u[0]
        if k == "col":
            p = u[1]
            proof = "refl" if srcs[p] < 4 else f"hvx{p}"
            val_lets.append(f"    let hv_{ui} : {alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} = {proof} in")
        elif k in ("add", "sub", "mul"):
            va = st_sval.memo[id(u[1])] is not None
            vb = st_sval.memo[id(u[2])] is not None
            if va and vb:
                ha = f"hv_{st_index[id(u[1])]}"
                hb = f"hv_{st_index[id(u[2])]}"
                proof = f"λ i. ({ha} i && {hb} i)"
            elif va:
                proof = f"hv_{st_index[id(u[1])]}"
            else:
                proof = f"hv_{st_index[id(u[2])]}"
            val_lets.append(f"    let hv_{ui} : {alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} = {proof} in")
        elif k == "if":
            vt = f"(hv_{st_index[id(u[2])]} i)" if st_sval.memo[id(u[2])] is not None else "true"
            vf = f"(hv_{st_index[id(u[3])]} i)" if st_sval.memo[id(u[3])] is not None else "true"
            cmp_col = srcs[u[1][1]]
            pred = N.pred_of((u[1][0], cmp_col, u[1][2]))
            val_lets.append(
                f"    let hv_{ui} : {alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} =\n"
                f"        λ i. cond {pred} {vt} {vf} in"
            )

    val_target = f"S.valid_row {w_args}" if id(w_root_node) == id(whole_expr) else f"S.ve_{w_root_i} {w_args}"
    val_lemma = (
        f"st{s_idx}_val : ({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hvx_types}\n"
        f"    → {alias}.valid_row {st_args} ≡ {val_target}\n"
        f"unfolding {' '.join(sorted(unfold_val))}\n"
        f"st{s_idx}_val {c_args}{x_names} {b_args}{vx_names}{hvx_names} =\n"
        + "\n".join(val_lets) + f"\n    hv_{st_root_i}\n"
    )

    return row_lemma, val_lemma, w_root_node, scratch_pos


def generate_kernel_crate(whole_expr, stages: list[dict], workdir: Path, mutation: str | None = None):
    """Generate the top-level kernel crate (src/main.rt, specs.antt, invariants.antt, proofs.antt)."""
    kd = workdir / "kernel"
    if kd.exists():
        shutil.rmtree(kd)
    (kd / "src").mkdir(parents=True, exist_ok=True)

    N.NCOL = N.gen.NCOL = 4
    N.SHIFT = 0
    spec_order, spec_index = N.gen.dag_nodes(whole_expr)
    whole_sval = N.Validity(whole_expr)
    dummy_low = SimpleNamespace(spec_order=spec_order, spec_index=spec_index, sval=whole_sval, steps=[])
    whole_sp = N.emit_specs(whole_expr, dummy_low)
    (kd / "specs.antt").write_text(whole_sp)

    slots = sorted({st["dst"] for st in stages if st["dst"] >= 4})
    n_scr = len(slots)
    slot_idx = {sl: i for i, sl in enumerate(slots)}

    scr_params = ", ".join(f"scr{i}: &mut [i32]" for i in range(n_scr))
    scrv_params = ", ".join(f"scrv{i}: &mut [u16]" for i in range(n_scr))
    scr_reqs = "\n".join(
        [f"        × (length scr{i}.old ≡ length out.old)" for i in range(n_scr)]
        + [f"        × (length scrv{i}.old * 16 ≡ length out.old)" for i in range(n_scr)]
    )

    call_order = list(range(len(stages)))
    if mutation == "mut_swap_order":
        if len(stages) >= 4:
            call_order[1], call_order[2] = call_order[2], call_order[1]
        else:
            call_order[0], call_order[1] = call_order[1], call_order[0]

    stage_calls = []
    for s_idx in call_order:
        st = stages[s_idx]
        dst = st["dst"]
        srcs = list(st["srcs"])
        vsrcs = list(st["srcs"])
        if mutation == "mut_alias_buf" and s_idx == 2 and len(slots) >= 2:
            srcs[0] = 0
        if mutation == "mut_drop_valid" and s_idx == 1:
            vsrcs[0] = 0

        dst_c = "out" if dst < 0 else f"scr{slot_idx[dst]}"
        dst_v = "outv" if dst < 0 else f"scrv{slot_idx[dst]}"
        in_c = [f"c{s}" if s < 4 else f"scr{slot_idx[s]}" for s in srcs]
        in_v = [f"v{s}" if s < 4 else f"scrv{slot_idx[s]}" for s in vsrcs]
        stage_calls.append(
            f"    {st['name']}::case_batch({dst_c}, {', '.join(in_c)}, {dst_v}, {', '.join(in_v)});"
        )

    scr_inits = "\n".join(
        [f"    let mut scr{i} = [0i32; {B_CHUNK}];" for i in range(n_scr)]
        + [f"    let mut scrv{i} = [0u16; {W_CHUNK}];" for i in range(n_scr)]
    )
    scr_sub_args = ",\n".join(
        [f"            SliceIndex::index(..len, scr{i}.as_mut_slice())" for i in range(n_scr)]
        + [f"            SliceIndex::index(..wlen, scrv{i}.as_mut_slice())" for i in range(n_scr)]
    )
    loop_cond = "off + 16 < n" if mutation == "mut_tail_offby1" else "off < n"

    main_rt = f"""#![dialect(Rust)]
#! [targets("x86_64-linux")]

use core::slice::SliceIndex;

ghost {{ from native.List use length }};
ghost {{ from Prim.Native.Nat use ℕ }};
ghost {{ from std.Path use ◌≡◌ }};

#[total]
#[never_panics]
#[inline(always)]
fn run_chunk(
    out: &mut [i32],
    c0: &[i32], c1: &[i32], c2: &[i32], c3: &[i32],
    outv: &mut [u16],
    v0: &[u16], v1: &[u16], v2: &[u16], v3: &[u16],
    {scr_params},
    {scrv_params},
)
    requires {{
        (length out.old ≡ length c0.now)
        × (length c0.now ≡ length c1.now)
        × (length c1.now ≡ length c2.now)
        × (length c2.now ≡ length c3.now)
        × (length out.old % 16 ≡ 0)
        × (length outv.old * 16 ≡ length out.old)
        × (length v0.now * 16 ≡ length out.old)
        × (length v1.now * 16 ≡ length out.old)
        × (length v2.now * 16 ≡ length out.old)
        × (length v3.now * 16 ≡ length out.old)
{scr_reqs}
    }}
    ensures {{ specs.case_batch_post c0.now c1.now c2.now c3.now v0.now v1.now v2.now v3.now out.new outv.new }}
{{
{chr(10).join(stage_calls)}
}}

#[total]
#[never_panics]
#[inline(never)]
pub fn case_batch(
    out: &mut [i32],
    c0: &[i32], c1: &[i32], c2: &[i32], c3: &[i32],
    outv: &mut [u16],
    v0: &[u16], v1: &[u16], v2: &[u16], v3: &[u16],
)
    requires {{
        (length out.old ≡ length c0.now)
        × (length c0.now ≡ length c1.now)
        × (length c1.now ≡ length c2.now)
        × (length c2.now ≡ length c3.now)
        × (length out.old % 16 ≡ 0)
        × (length outv.old * 16 ≡ length out.old)
        × (length v0.now * 16 ≡ length out.old)
        × (length v1.now * 16 ≡ length out.old)
        × (length v2.now * 16 ≡ length out.old)
        × (length v3.now * 16 ≡ length out.old)
    }}
    ensures {{ specs.case_batch_post c0.now c1.now c2.now c3.now v0.now v1.now v2.now v3.now out.new outv.new }}
{{
{scr_inits}
    let n = out.len();
    let mut off: usize = 0;
    while {loop_cond} {{
        let rem = n - off;
        let len = if rem < {B_CHUNK} {{ rem }} else {{ {B_CHUNK} }};
        let end = off + len;
        let woff = off / 16;
        let wlen = len / 16;
        let wend = woff + wlen;
        run_chunk(
            SliceIndex::index(off..end, &mut *out),
            SliceIndex::index(off..end, c0),
            SliceIndex::index(off..end, c1),
            SliceIndex::index(off..end, c2),
            SliceIndex::index(off..end, c3),
            SliceIndex::index(woff..wend, &mut *outv),
            SliceIndex::index(woff..wend, v0),
            SliceIndex::index(woff..wend, v1),
            SliceIndex::index(woff..wend, v2),
            SliceIndex::index(woff..wend, v3),
{scr_sub_args},
        );
        off = end;
    }}
}}

fn main() -> u8 {{
    let c0 = [1i32; 32];
    let c1 = [2i32; 32];
    let c2 = [3i32; 32];
    let c3 = [4i32; 32];
    let v0 = [65535u16; 2];
    let v1 = [65535u16; 2];
    let v2 = [65535u16; 2];
    let v3 = [65535u16; 2];
    let mut out = [0i32; 32];
    let mut outv = [0u16; 2];
    case_batch(
        out.as_mut_slice(),
        c0.as_slice(), c1.as_slice(), c2.as_slice(), c3.as_slice(),
        outv.as_mut_slice(),
        v0.as_slice(), v1.as_slice(), v2.as_slice(), v3.as_slice(),
    );
    0
}}
""".replace("#! [targets", "#![targets")
    (kd / "src/main.rt").write_text(main_rt)

    inv_antt = """from RattleGenerated.Prelude use ThisTarget
mod invariants ⦃this_target : ThisTarget⦄ where

from Rattle.kernel.crate.given use case_batch-given
from Prim.Native.Nat use ◌≤◌, ◌-◌, ◌<◌, ◌%◌, ◌*◌
from Rattle.kernel.specs use lane, nb, case_row, valid_row
from native.List use length
from std.Path use ◌≡◌

abbrev pub case_batch {𝓁} : case_batch-given {𝓁, _}
case_batch = record {
  loop-off = λ now.
    (now.off ≤ length now.args.out.old)
    × (now.off % 16 ≡ 0)
    × (length now.out.old ≡ length now.args.out.old)
    × (length now.outv.old * 16 ≡ length now.args.out.old)
    × ((k : _) → k < now.off →
        lane now.out.old k ≡ case_row (lane now.args.c0.now k) (lane now.args.c1.now k) (lane now.args.c2.now k) (lane now.args.c3.now k) (nb now.args.v0.now k) (nb now.args.v1.now k) (nb now.args.v2.now k) (nb now.args.v3.now k))
    × ((k : _) → k < now.off →
        nb now.outv.old k ≡ valid_row (lane now.args.c0.now k) (lane now.args.c1.now k) (lane now.args.c2.now k) (lane now.args.c3.now k) (nb now.args.v0.now k) (nb now.args.v1.now k) (nb now.args.v2.now k) (nb now.args.v3.now k));
  loop-off-measure = λ now. length now.out - now.off;
}
"""
    (kd / "invariants.antt").write_text(inv_antt)

    stage_imports = "\n".join(f"use Rattle.{st['name']}.specs as S{i}" for i, st in enumerate(stages))
    unfold_posts = " ".join(["S.case_batch_post"] + [f"S{i}.case_batch_post" for i in range(len(stages))])

    slot_to_whole = {}
    used_roots = set()
    stage_lemmas = []
    stage_scratch_pos = []
    for s_idx, st in enumerate(stages):
        r_lem, v_lem, w_root, scr_pos = _emit_stage_composition_lemmas(
            s_idx, st, slot_to_whole, whole_expr, whole_sval, used_roots=used_roots
        )
        stage_lemmas.append(r_lem)
        stage_lemmas.append(v_lem)
        stage_scratch_pos.append(scr_pos)
        if st["dst"] >= 4:
            slot_to_whole[st["dst"]] = w_root

    def call_field(s): return "case_batch" if s == 0 else f"case_batch-{s + 1}"
    def bout_c(s): return "borrow-case_batch" if s == 0 else f"borrow-case_batch-{2 * s + 1}"
    def bout_v(s): return f"borrow-case_batch-{2 * s + 2}"

    len_lets = []
    for s in range(len(stages)):
        if stages[s]["dst"] < 0:
            len_lets.append(
                f"    let l_{s} : length it.{bout_c(s)}.new ≡ length it.args.out.new =\n"
                f"        omega (it.{bout_c(s)}.length, it.ranges.out-last_length) in"
            )
        else:
            prev_l = "".join(f", l_{prev}" for prev in range(s))
            len_lets.append(
                f"    let l_{s} : length it.{bout_c(s)}.new ≡ length it.args.out.new =\n"
                f"        omega (it.{bout_c(s)}.length, it.requires, it.ranges.out-last_length{prev_l}) in"
            )

    slot_cur_c = {}
    slot_cur_v = {}
    slot_cur_h = {}
    slot_cur_hv = {}
    row_chain = []
    val_chain = []
    lc = " ".join(f"(S.lane c{j} k)" for j in range(4))
    lb = " ".join(f"(S.nb v{j} k)" for j in range(4))

    for s, st in enumerate(stages):
        scr_pos = stage_scratch_pos[s]
        x_vals = "".join(f" (S.lane it.{slot_cur_c[st['srcs'][p]]}.new k)" for p in scr_pos)
        vx_vals = "".join(f" (S.nb it.{slot_cur_v[st['srcs'][p]]}.new k)" for p in scr_pos)
        hx_args = "".join(f" {slot_cur_h[st['srcs'][p]]}" for p in scr_pos)
        hvx_args = "".join(f" {slot_cur_hv[st['srcs'][p]]}" for p in scr_pos)
        p_f = f"it.{call_field(s)}.ensures.value"
        if s < len(stages) - 1:
            row_chain.append(f"        let h_{s} = {p_f}.0 k (omega (hk, l_{s})) ∙ st{s}_row {lc}{x_vals} {lb}{vx_vals}{hx_args} in")
            val_chain.append(f"        let hv_{s} = {p_f}.1 k (omega (hk, l_{s})) ∙ st{s}_val {lc}{x_vals} {lb}{vx_vals}{hvx_args} in")
            slot_cur_c[st["dst"]] = bout_c(s)
            slot_cur_v[st["dst"]] = bout_v(s)
            slot_cur_h[st["dst"]] = f"h_{s}"
            slot_cur_hv[st["dst"]] = f"hv_{s}"
        else:
            row_chain.append(
                f"        ap (λ xs. S.lane xs k) it.end-out\n"
                f"        ∙ {p_f}.0 k (omega (hk, l_{s}))\n"
                f"        ∙ st{s}_row {lc}{x_vals} {lb}{vx_vals}{hx_args}"
            )
            val_chain.append(
                f"        ap (λ xs. S.nb xs k) it.end-outv\n"
                f"        ∙ {p_f}.1 k (omega (hk, l_{s}))\n"
                f"        ∙ st{s}_val {lc}{x_vals} {lb}{vx_vals}{hvx_args}"
            )

    ev_outv = f"end-value-{2 * n_scr + 1}"
    ev_out = f"end-value-{2 * n_scr + 2}"

    proofs_antt = f"""from RattleGenerated.Prelude use ThisTarget
mod proofs {{𝓁}} ⦃this_target : ThisTarget⦄ where

from Prim.Native.Nat use suc, zero, ℕ, ◌+◌, ◌-◌, ◌*◌, ◌/◌, ◌%◌, ◌<◌, ◌≤◌
from RattleGenerated.Prelude use Bool, List, ℤ, pos, ◌+ℤ◌, ◌-ℤ◌, ◌*ℤ◌, ◌++◌
from Rattle.core.specs.Numbers.Int use wrapped
from RattleIntegers.Integer use ltb_ℤ
from std.List use [], ◌∷◌
from native.List use get_or, length, take, drop, length-take, length-drop
from native.Nat use div-add-mod', mod-lt
from native.Bits use test_bit
from std.Bool use cond, true, false, ◌&&◌
from std.Logic use inl, inr, ◌⊎◌
from std.Path use ap, refl, subst, sym, ◌∙◌, ◌≡◌
from CaseBlocks.Simp use wrap32_idem
from Rattle.kernel.crate.needs use
    run_chunk-returns-goal,
    case_batch-loop-off-preserved-goal,
    case_batch-returns-goal
use Rattle.kernel.specs as S
{stage_imports}

pub from Rattle.core.specs.Lemmas.Auto use with_lists as default_tactic

get_or_take {{ℓ}} : {{A : Type ℓ}} (n : ℕ) (xs : List A) (i : ℕ) (d : A)
    → i < n → get_or (take n xs) i d ≡ get_or xs i d
get_or_take zero xs i d hi = absurd (omega hi)
get_or_take (suc n) [] zero d hi = refl
get_or_take (suc n) [] (suc i) d hi = refl
get_or_take (suc n) (x ∷ xs) zero d hi = refl
get_or_take (suc n) (x ∷ xs) (suc i) d hi = get_or_take n xs i d (omega hi)

get_or_drop {{ℓ}} : {{A : Type ℓ}} (n : ℕ) (xs : List A) (i : ℕ) (d : A)
    → get_or (drop n xs) i d ≡ get_or xs (n + i) d
get_or_drop zero xs i d = ap (λ z. get_or xs z d) omega
get_or_drop (suc n) [] i d = refl
get_or_drop (suc n) (x ∷ xs) i d = let eq : suc (n + i) ≡ suc n + i = omega in get_or_drop n xs i d ∙ ap (λ z. get_or (x ∷ xs) z d) eq

get_or_app_l {{ℓ}} : {{A : Type ℓ}} (xs ys : List A) (i : ℕ) (d : A)
    → i < length xs → get_or (xs ++ ys) i d ≡ get_or xs i d
get_or_app_l [] ys i d hi = absurd (omega hi)
get_or_app_l (x ∷ xs) ys zero d hi = refl
get_or_app_l (x ∷ xs) ys (suc i) d hi = get_or_app_l xs ys i d (omega hi)

get_or_app_r {{ℓ}} : {{A : Type ℓ}} (xs ys : List A) (i : ℕ) (d : A)
    → length xs ≤ i → get_or (xs ++ ys) i d ≡ get_or ys (i - length xs) d
get_or_app_r [] ys i d hi = ap (λ z. get_or ys z d) omega
get_or_app_r (x ∷ xs) ys zero d hi = absurd (omega hi)
get_or_app_r (x ∷ xs) ys (suc i) d hi = let eq : i - length xs ≡ suc i - suc (length xs) = omega in get_or_app_r xs ys i d (omega hi) ∙ ap (λ z. get_or ys z d) eq

length_app {{ℓ}} : {{A : Type ℓ}} (xs ys : List A) → length (xs ++ ys) ≡ length xs + length ys
length_app [] ys = omega
length_app (x ∷ xs) ys = ap suc (length_app xs ys) ∙ omega

get_or_between {{ℓ}} : {{A : Type ℓ}} (xs : List A) (start end j : ℕ) (d : A)
    → start + j < end → get_or (drop start (take end xs)) j d ≡ get_or xs (start + j) d
get_or_between xs start end j d h =
    get_or_drop start (take end xs) j d ∙ get_or_take end xs (start + j) d h

get_or_splice_lo {{ℓ}} : {{A : Type ℓ}} (old part : List A) (start end k : ℕ) (d : A)
    → k < start → start ≤ end → end ≤ length old
    → get_or ((take start (take end old) ++ part) ++ drop end old) k d ≡ get_or old k d
get_or_splice_lo old part start end k d hk hse heo =
    let lt1 : length (take start (take end old)) ≡ start =
        grind only (length-take start (take end old), length-take end old, hse, heo) in
    let l12 : length (take start (take end old) ++ part) ≡ start + length part =
        length_app (take start (take end old)) part ∙ ap (λ z. z + length part) lt1 in
    get_or_app_l (take start (take end old) ++ part) (drop end old) k d (omega (hk, l12))
    ∙ get_or_app_l (take start (take end old)) part k d (omega (hk, lt1))
    ∙ get_or_take start (take end old) k d hk
    ∙ get_or_take end old k d (omega (hk, hse))

get_or_splice_mid {{ℓ}} : {{A : Type ℓ}} (old part : List A) (start end k : ℕ) (d : A)
    → start ≤ k → k < end → end ≤ length old → length part ≡ end - start
    → get_or ((take start (take end old) ++ part) ++ drop end old) k d ≡ get_or part (k - start) d
get_or_splice_mid old part start end k d hsk hke heo hlp =
    let lt1 : length (take start (take end old)) ≡ start =
        grind only (length-take start (take end old), length-take end old, hsk, hke, heo) in
    let l12 : length (take start (take end old) ++ part) ≡ end =
        length_app (take start (take end old)) part ∙ omega (lt1, hlp, hsk, hke) in
    get_or_app_l (take start (take end old) ++ part) (drop end old) k d (omega (hke, l12))
    ∙ get_or_app_r (take start (take end old)) part k d (omega (hsk, lt1))
    ∙ ap (λ z. get_or part (k - z) d) lt1

nat_split : (a b : ℕ) → (a < b) ⊎ (b ≤ a)
nat_split zero zero = inr (omega)
nat_split zero (suc b) = inl (omega)
nat_split (suc a) zero = inr (omega)
nat_split (suc a) (suc b) =
    elim (nat_split a b) [ inl h ↦ inl (omega h) | inr h ↦ inr (omega h) ]

div16_shift : (off j : ℕ) → off % 16 ≡ 0 → (off + j) / 16 ≡ off / 16 + j / 16
div16_shift off j hm =
    let h1 = div-add-mod' off 16 in
    let h2 = div-add-mod' j 16 in
    let h3 = div-add-mod' (off + j) 16 in
    let r2 = mod-lt j {{m = 16}} omega in
    let r3 = mod-lt (off + j) {{m = 16}} omega in
    omega (h1, h2, h3, hm, r2, r3)

mod16_shift : (off j : ℕ) → off % 16 ≡ 0 → (off + j) % 16 ≡ j % 16
mod16_shift off j hm =
    let h1 = div-add-mod' off 16 in
    let h2 = div-add-mod' j 16 in
    let h3 = div-add-mod' (off + j) 16 in
    let r2 = mod-lt j {{m = 16}} omega in
    let r3 = mod-lt (off + j) {{m = 16}} omega in
    omega (h1, h2, h3, hm, r2, r3)

div16_lt : (k off : ℕ) → off % 16 ≡ 0 → k < off → k / 16 < off / 16
div16_lt k off hm hk =
    let h1 = div-add-mod' off 16 in
    let h2 = div-add-mod' k 16 in
    let r2 = mod-lt k {{m = 16}} omega in
    omega (h1, h2, hm, hk, r2)

{chr(10).join(stage_lemmas)}

pub run_chunk-returns : run_chunk-returns-goal {{𝓁}}
unfolding {unfold_posts}
run_chunk-returns it =
    let c0 = it.args.c0.now in
    let c1 = it.args.c1.now in
    let c2 = it.args.c2.now in
    let c3 = it.args.c3.now in
    let v0 = it.args.v0.now in
    let v1 = it.args.v1.now in
    let v2 = it.args.v2.now in
    let v3 = it.args.v3.now in
{chr(10).join(len_lets)}
    ( λ k hk.
{chr(10).join(row_chain)}
    , λ k hk.
{chr(10).join(val_chain)}
    )

pub case_batch-loop-off-preserved : case_batch-loop-off-preserved-goal {{𝓁}}
unfolding S.case_batch_post
case_batch-loop-off-preserved it =
    let inv = it.loop-off.invariant in
    let off = it.loop-off.off in
    let len = it.if-rem-lt{B_CHUNK}.len in
    let end = it.end.result in
    let woff = it.woff.result in
    let wlen = it.wlen.result in
    let wend = it.wend.result in
    let n = length it.args.out.old in
    let off_m16 : off % 16 ≡ 0 = inv.1 in
    let n_m16 : n % 16 ≡ 0 = it.requires.4 in
    let len_le_rem : len ≤ it.rem.result = elim it.if-rem-lt{B_CHUNK}.branch [ inl b ↦ omega (b.len-is, b.if-rem-lt{B_CHUNK}.is) | inr b ↦ omega (b.len-is, b.if-rem-lt{B_CHUNK}.is) ] in
    let end_le_n : end ≤ n = omega (it.end.is, it.rem.is, it.len-n.ensures.value, len_le_rem, inv.0, it.loop-off-test.is) in
    let end_m16 : end % 16 ≡ 0 =
        let hrem : it.rem.result % 16 ≡ 0 =
            let h1 = div-add-mod' n 16 in
            let h2 = div-add-mod' off 16 in
            let h3 = div-add-mod' it.rem.result 16 in
            let r3 = mod-lt it.rem.result {{m = 16}} omega in
            omega (h1, h2, h3, n_m16, off_m16, r3, it.rem.is, it.len-n.ensures.value, inv.0) in
        let hlen : len % 16 ≡ 0 = elim it.if-rem-lt{B_CHUNK}.branch [ inl b ↦ omega (b.len-is, hrem) | inr b ↦ omega b.len-is ] in
        let h1 = div-add-mod' off 16 in
        let h2 = div-add-mod' len 16 in
        let h3 = div-add-mod' end 16 in
        let r3 = mod-lt end {{m = 16}} omega in
        omega (h1, h2, h3, off_m16, hlen, r3, it.end.is) in
    let lo_out : length it.loop-off.out ≡ n = inv.2 in
    let lo_outv : length it.loop-off.outv * 16 ≡ n = inv.3 in
    let new_out_eq = it.index.ensures.value.1 in
    let new_outv_eq = it.index-6.ensures.value.1 in
    let lp_out : length it.borrow-2.new ≡ end - off =
        it.borrow-2.length ∙ ap length it.index.ensures.value.0
        ∙ grind only (length-drop off (take end it.loop-off.out), length-take end it.loop-off.out, end_le_n, lo_out, it.end.is) in
    let lp_outv : length it.borrow-3.new ≡ wend - woff =
        it.borrow-3.length ∙ ap length it.index-6.ensures.value.0
        ∙ grind only (length-drop woff (take wend it.loop-off.outv), length-take wend it.loop-off.outv, end_le_n, lo_outv, it.woff.is, it.wlen.is, it.wend.is, it.end.is, off_m16, end_m16) in
    let wend_le : wend ≤ length it.loop-off.outv =
        omega (it.woff.is, it.wlen.is, it.wend.is, it.end.is, end_le_n, lo_outv, off_m16, end_m16, div-add-mod' off 16, div-add-mod' end 16, div-add-mod' len 16, mod-lt len {{m = 16}} omega) in
    let chunk_post = it.run_chunk.ensures.value in
    let row_ok : (k : ℕ) → k < end → S.lane it.borrow-index.new k ≡ S.case_row (S.lane it.args.c0.now k) (S.lane it.args.c1.now k) (S.lane it.args.c2.now k) (S.lane it.args.c3.now k) (S.nb it.args.v0.now k) (S.nb it.args.v1.now k) (S.nb it.args.v2.now k) (S.nb it.args.v3.now k) =
        λ k hk.
        elim (nat_split k off) [ inl hlt ↦
            ap (λ xs. S.lane xs k) new_out_eq
            ∙ get_or_splice_lo it.loop-off.out it.index.result.new off end k (pos 0) hlt (omega it.end.is) (omega (end_le_n, lo_out))
            ∙ inv.4 k hlt
        | inr hge ↦
            let j = k - off in
            let hj : j < length it.borrow-2.new = omega (hge, hk, lp_out) in
            let hj_off : off + j ≡ k = omega hge in
            let h_c0 : S.lane it.index-2.result.now j ≡ S.lane it.args.c0.now k =
                ap (λ xs. S.lane xs j) it.index-2.ensures.value ∙ get_or_between it.args.c0.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c0.now) hj_off in
            let h_c1 : S.lane it.index-3.result.now j ≡ S.lane it.args.c1.now k =
                ap (λ xs. S.lane xs j) it.index-3.ensures.value ∙ get_or_between it.args.c1.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c1.now) hj_off in
            let h_c2 : S.lane it.index-4.result.now j ≡ S.lane it.args.c2.now k =
                ap (λ xs. S.lane xs j) it.index-4.ensures.value ∙ get_or_between it.args.c2.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c2.now) hj_off in
            let h_c3 : S.lane it.index-5.result.now j ≡ S.lane it.args.c3.now k =
                ap (λ xs. S.lane xs j) it.index-5.ensures.value ∙ get_or_between it.args.c3.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c3.now) hj_off in
            let wd_lt : woff + j / 16 < wend =
                let hdm = div-add-mod' (off + j) 16 in
                let hdm_o = div-add-mod' off 16 in
                let hdm_e = div-add-mod' end 16 in
                let hds = div16_shift off j off_m16 in
                omega (hdm, hdm_o, hdm_e, hds, off_m16, end_m16, it.woff.is, it.wlen.is, it.wend.is, it.end.is, hge, hk, mod-lt (off + j) {{m = 16}} omega) in
            let wd_eq : woff + j / 16 ≡ k / 16 =
                ap (λ z. z + j / 16) it.woff.is ∙ sym (div16_shift off j off_m16) ∙ ap (λ z. z / 16) hj_off in
            let md_eq : j % 16 ≡ k % 16 =
                sym (mod16_shift off j off_m16) ∙ ap (λ z. z % 16) hj_off in
            let h_v0 : S.nb it.index-7.result.now j ≡ S.nb it.args.v0.now k =
                ap (λ xs. S.nb xs j) it.index-7.ensures.value
                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v0.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v0.now z 0) wd_eq)
                ∙ ap (test_bit (get_or it.args.v0.now (k / 16) 0)) md_eq in
            let h_v1 : S.nb it.index-8.result.now j ≡ S.nb it.args.v1.now k =
                ap (λ xs. S.nb xs j) it.index-8.ensures.value
                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v1.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v1.now z 0) wd_eq)
                ∙ ap (test_bit (get_or it.args.v1.now (k / 16) 0)) md_eq in
            let h_v2 : S.nb it.index-9.result.now j ≡ S.nb it.args.v2.now k =
                ap (λ xs. S.nb xs j) it.index-9.ensures.value
                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v2.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v2.now z 0) wd_eq)
                ∙ ap (test_bit (get_or it.args.v2.now (k / 16) 0)) md_eq in
            let h_v3 : S.nb it.index-10.result.now j ≡ S.nb it.args.v3.now k =
                ap (λ xs. S.nb xs j) it.index-10.ensures.value
                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v3.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v3.now z 0) wd_eq)
                ∙ ap (test_bit (get_or it.args.v3.now (k / 16) 0)) md_eq in
            ap (λ xs. S.lane xs k) new_out_eq
            ∙ get_or_splice_mid it.loop-off.out it.index.result.new off end k (pos 0) hge hk (omega (end_le_n, lo_out)) (ap length it.{ev_out} ∙ lp_out)
            ∙ ap (λ xs. S.lane xs j) it.{ev_out}
            ∙ chunk_post.0 j hj
            ∙ (λ i. S.case_row (h_c0 i) (h_c1 i) (h_c2 i) (h_c3 i) (h_v0 i) (h_v1 i) (h_v2 i) (h_v3 i)) ] in
    let val_ok : (k : ℕ) → k < end → S.nb it.borrow-index-2.new k ≡ S.valid_row (S.lane it.args.c0.now k) (S.lane it.args.c1.now k) (S.lane it.args.c2.now k) (S.lane it.args.c3.now k) (S.nb it.args.v0.now k) (S.nb it.args.v1.now k) (S.nb it.args.v2.now k) (S.nb it.args.v3.now k) =
        λ k hk.
        elim (nat_split k off) [ inl hlt ↦
            let kw : k / 16 < woff = subst (λ z. k / 16 < z) (sym it.woff.is) (div16_lt k off off_m16 hlt) in
            ap (λ xs. S.nb xs k) new_outv_eq
            ∙ ap (λ w. test_bit w (k % 16)) (get_or_splice_lo it.loop-off.outv it.index-6.result.new woff wend (k / 16) 0 kw (omega it.wend.is) wend_le)
            ∙ inv.5 k hlt
        | inr hge ↦
            let j = k - off in
            let hj : j < length it.borrow-2.new = omega (hge, hk, lp_out) in
            let hj_off : off + j ≡ k = omega hge in
            let h_c0 : S.lane it.index-2.result.now j ≡ S.lane it.args.c0.now k =
                ap (λ xs. S.lane xs j) it.index-2.ensures.value ∙ get_or_between it.args.c0.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c0.now) hj_off in
            let h_c1 : S.lane it.index-3.result.now j ≡ S.lane it.args.c1.now k =
                ap (λ xs. S.lane xs j) it.index-3.ensures.value ∙ get_or_between it.args.c1.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c1.now) hj_off in
            let h_c2 : S.lane it.index-4.result.now j ≡ S.lane it.args.c2.now k =
                ap (λ xs. S.lane xs j) it.index-4.ensures.value ∙ get_or_between it.args.c2.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c2.now) hj_off in
            let h_c3 : S.lane it.index-5.result.now j ≡ S.lane it.args.c3.now k =
                ap (λ xs. S.lane xs j) it.index-5.ensures.value ∙ get_or_between it.args.c3.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c3.now) hj_off in
            let wd_lt : woff + j / 16 < wend =
                let hdm = div-add-mod' (off + j) 16 in
                let hdm_o = div-add-mod' off 16 in
                let hdm_e = div-add-mod' end 16 in
                let hds = div16_shift off j off_m16 in
                omega (hdm, hdm_o, hdm_e, hds, off_m16, end_m16, it.woff.is, it.wlen.is, it.wend.is, it.end.is, hge, hk, mod-lt (off + j) {{m = 16}} omega) in
            let wd_eq : woff + j / 16 ≡ k / 16 =
                ap (λ z. z + j / 16) it.woff.is ∙ sym (div16_shift off j off_m16) ∙ ap (λ z. z / 16) hj_off in
            let md_eq : j % 16 ≡ k % 16 =
                sym (mod16_shift off j off_m16) ∙ ap (λ z. z % 16) hj_off in
            let kw_ge : woff ≤ k / 16 = omega wd_eq in
            let kw_lt : k / 16 < wend = omega (wd_lt, wd_eq) in
            let kw_sub : k / 16 - woff ≡ j / 16 = omega wd_eq in
            let h_v0 : S.nb it.index-7.result.now j ≡ S.nb it.args.v0.now k =
                ap (λ xs. S.nb xs j) it.index-7.ensures.value
                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v0.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v0.now z 0) wd_eq)
                ∙ ap (test_bit (get_or it.args.v0.now (k / 16) 0)) md_eq in
            let h_v1 : S.nb it.index-8.result.now j ≡ S.nb it.args.v1.now k =
                ap (λ xs. S.nb xs j) it.index-8.ensures.value
                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v1.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v1.now z 0) wd_eq)
                ∙ ap (test_bit (get_or it.args.v1.now (k / 16) 0)) md_eq in
            let h_v2 : S.nb it.index-9.result.now j ≡ S.nb it.args.v2.now k =
                ap (λ xs. S.nb xs j) it.index-9.ensures.value
                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v2.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v2.now z 0) wd_eq)
                ∙ ap (test_bit (get_or it.args.v2.now (k / 16) 0)) md_eq in
            let h_v3 : S.nb it.index-10.result.now j ≡ S.nb it.args.v3.now k =
                ap (λ xs. S.nb xs j) it.index-10.ensures.value
                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v3.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v3.now z 0) wd_eq)
                ∙ ap (test_bit (get_or it.args.v3.now (k / 16) 0)) md_eq in
            ap (λ xs. S.nb xs k) new_outv_eq
            ∙ ap (λ w. test_bit w (k % 16)) (get_or_splice_mid it.loop-off.outv it.index-6.result.new woff wend (k / 16) 0 kw_ge kw_lt wend_le (ap length it.{ev_outv} ∙ lp_outv) ∙ ap (λ z. get_or it.index-6.result.new z 0) kw_sub ∙ ap (λ xs. get_or xs (j / 16) 0) it.{ev_outv})
            ∙ ap (test_bit (get_or it.borrow-3.new (j / 16) 0)) (sym md_eq)
            ∙ chunk_post.1 j hj
            ∙ (λ i. S.valid_row (h_c0 i) (h_c1 i) (h_c2 i) (h_c3 i) (h_v0 i) (h_v1 i) (h_v2 i) (h_v3 i)) ] in
    (end_le_n, end_m16, it.borrow-index.length ∙ lo_out, omega (it.borrow-index-2.length, lo_outv), row_ok, val_ok)

pub case_batch-returns : case_batch-returns-goal {{𝓁}}
unfolding S.case_batch_post
case_batch-returns it =
    let inv = it.loop-off.invariant in
    let h_off : length it.args.out.new ≤ it.loop-off.off =
        omega (it.loop-off-test.is, it.len-n.ensures.value, it.ranges.out-last_length) in
    ( λ k hk. ap (λ xs. S.lane xs k) it.end-out ∙ inv.4 k (omega (hk, h_off))
    , λ k hk. ap (λ xs. S.nb xs k) it.end-outv ∙ inv.5 k (omega (hk, h_off))
    )
"""
    (kd / "proofs.antt").write_text(proofs_antt)
    return kd


def prove_kernel_crate(stages: list[dict], workdir: Path, verdict: bool = True) -> dict:
    """Run contracts, theorem, bodies, and verdict for the composed kernel crate."""
    kd = workdir / "kernel"
    R = tool.R
    st_names = [st["name"] for st in stages]
    IF = list(tool.IF) + sum([["--interface", workdir / n / f"{n}.rti"] for n in st_names], [])
    CIF = ["--codegen-interface", tool.L("core", "rtc"), "--codegen-interface", tool.L("std", "rtc")] + sum(
        [["--codegen-interface", workdir / n / f"{n}.rtc"] for n in st_names], []
    )
    CON = list(tool.CON) + sum([["--contracts", workdir / n / f"{n}.contracts"] for n in st_names], [])
    lib_crates = ",".join(tool.LIBRARY_CRATES)
    root_rt = kd / "src/main.rt"

    res = {"ok": False, "steps": {}, "peak_rss_mb": 0.0, "total_sec": 0.0}

    def do_step(name, cmd):
        rc, log, wall, rss_kb = run_timed(cmd)
        (kd / f"{name}.log").write_text(log)
        rss_mb = round(rss_kb / 1024.0, 1)
        res["steps"][name] = {"rc": rc, "sec": wall, "rss_mb": rss_mb}
        res["peak_rss_mb"] = max(res["peak_rss_mb"], rss_mb)
        res["total_sec"] = round(res["total_sec"] + wall, 3)
        if rc != 0:
            res["failed_step"] = name
            res["error"] = log[:2500]
            return False
        if name == "verdict":
            res["verdict_notes"] = log.strip()[:500]
        return True

    if not do_step("contracts", [R, "contracts", "--crate-name", "kernel", "--library-crates", lib_crates,
                                 "--output", kd / "kernel.contracts", "--threads", "4",
                                 *tool.logic(True, False), *IF, *CON,
                                 "--antt", f"Lib.antt={kd}/specs.antt", "--untracked", root_rt]):
        return res

    if not do_step("theorem", [R, "theorem", "--crate-name", "kernel",
                               "--output", kd / "kernel.theorem", "--threads", "4",
                               *tool.logic(True, False), *IF, "--processor", tool.PROC, *CON,
                               "--antt", f"Lib.antt={kd}/proofs.antt",
                               "--antt", f"Invariants.antt={kd}/invariants.antt",
                               "--spec", f"Lib.antt={kd}/specs.antt", "--untracked", root_rt]):
        return res

    if verdict:
        if not do_step("bodies", [R, "bodies", "--crate-name", "kernel", "--threads", "1",
                                  "--output", kd / "kernel.bodies", *IF, *CIF,
                                  "--export-output", kd / "kernel.rtg", root_rt]):
            return res

        vcmd = [R, "verdict", "--crate-name", "kernel", "--output", kd / "kernel", "--threads", "4",
                *tool.logic(True, True), "-O3", "--processor", tool.PROC]
        for n in tool.LIBRARY_CRATES:
            vcmd += ["--bodies", tool.L(n, "rtb")]
        for n in st_names:
            vcmd += ["--bodies", workdir / n / f"{n}.bodies"]
        vcmd += ["--bodies", kd / "kernel.bodies"]
        vcmd += [tool.L(n, "theorem") for n in tool.LIBRARY_CRATES]
        vcmd += [workdir / n / f"{n}.theorem" for n in st_names]
        vcmd += [kd / "kernel.theorem"]

        if not do_step("verdict", vcmd):
            return res
        (kd / "kernel").chmod(0o755)
        rc = subprocess.run([str(kd / "kernel")]).returncode
        res["run_rc"] = rc
        if rc != 0:
            res["failed_step"] = "run"
            return res

    for cdir in kd.glob("*.cache"):
        shutil.rmtree(cdir, ignore_errors=True)
    res["ok"] = True
    return res


def get_pipeline(name: str):
    if name == "stress_440_S100":
        return ST.make_pressure_stress_expr(440), ST.split_pressure_stress(440, 100)
    if name == "stress_650_S100":
        return ST.make_pressure_stress_expr(650), ST.split_pressure_stress(650, 100)
    if name == "stress_2000_S200":
        return ST.make_pressure_stress_expr(2000), ST.split_pressure_stress(2000, 200)
    if name == "bal_64_staged_fix_ab":
        return ST.gen_bal_irred(64), ST.split_bal_tree(64)
    raise ValueError(f"unknown pipeline {name}")


def build_pipeline(name: str, workroot: Path, verdict: bool = True, force_stages: bool = False) -> dict:
    whole_expr, stages = get_pipeline(name)
    workdir = workroot / name
    workdir.mkdir(parents=True, exist_ok=True)

    stage_results = []
    for st in stages:
        sr = build_stage_crate(st["name"], st["expr"], workdir, force=force_stages)
        stage_results.append(sr)
        print(f"  [{name}] stage {st['name']}: ok={sr['ok']} sec={sr['total_sec']} rss={sr['peak_rss_mb']}MB", flush=True)
        if not sr["ok"]:
            return {"name": name, "ok": False, "stages": stage_results}

    generate_kernel_crate(whole_expr, stages, workdir)
    kr = prove_kernel_crate(stages, workdir, verdict=verdict)
    print(f"  [{name}] kernel: ok={kr['ok']} sec={kr['total_sec']} rss={kr['peak_rss_mb']}MB steps={kr['steps']}", flush=True)
    return {
        "name": name,
        "ok": kr["ok"],
        "n_stages": len(stages),
        "stages": stage_results,
        "kernel": kr,
        "binary": str(workdir / "kernel/kernel") if (verdict and kr["ok"]) else None,
    }


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("pipeline")
    ap.add_argument("--workroot", default=str(Path(os.environ.get("STAGED_COMPOSITION_SCRATCH", str(HERE / "work"))) / "builds"))
    ap.add_argument("--no-verdict", action="store_true")
    ap.add_argument("--force-stages", action="store_true")
    args = ap.parse_args()
    out = build_pipeline(args.pipeline, Path(args.workroot), verdict=not args.no_verdict, force_stages=args.force_stages)
    print(json.dumps(out, indent=2))
    sys.exit(0 if out["ok"] else 1)
