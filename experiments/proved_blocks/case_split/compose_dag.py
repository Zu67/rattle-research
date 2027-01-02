#!/usr/bin/env python3
"""Generalized end-to-end machine-checked composition for arbitrary expression DAGs.

Extends staged_composition/compose_staged.py to:
  1. Arbitrary stage DAGs (not just linear chains) with live-range buffer slot reuse.
  2. IF/CASE-rooted cut nodes via a 0-axiom pure AnTT lemma wrap32_cond.
  3. Cross-stage shared subexpressions via structural-equality refl bridges.
  4. O(1)-hint length chaining per stage (scales cleanly to 40-100+ stage DAGs).
  5. All 5 negative-control mutations (wrong cut value, cross-stage validity mixup,
     wrong CASE arm routing across a cut, stale buffer reuse, off-by-one tail).

Proves kernel::case_batch against the UNMODIFIED original whole-expression spec
(specs.case_batch_post from emit_nullable.py) with released rattle@3237c1496,
default limits, and 0 axioms.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
for p in (
    HERE,
    BASE / "staged_composition",
    BASE / "scale",
    BASE / "register_pressure_review",
    BASE / "register_pressure",
    BASE / "null_collapse_staged",
    BASE / "lib",
    BASE / "step1",
    BASE / "step2",
    BASE / "codegen_opts",
    BASE.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import compose_staged as CS
import dag_split as DS
import emit_nullable as N

B_CHUNK = CS.B_CHUNK
W_CHUNK = CS.W_CHUNK
Z_OP = CS.Z_OP


def _collect_subtree_e_unfolds(w, whole_index, prefix="S"):
    out = set()
    def walk(node):
        out.add(f"{prefix}.e_{whole_index[id(node)]}")
        k = node[0]
        if k in ("add", "sub", "mul"):
            walk(node[1]); walk(node[2])
        elif k == "if":
            walk(node[2]); walk(node[3])
    walk(w)
    return out


def _collect_subtree_ve_unfolds(w, whole_index, whole_sval, prefix="S"):
    out = set()
    def walk(node):
        if whole_sval.memo[id(node)] is not None:
            out.add(f"{prefix}.ve_{whole_index[id(node)]}")
        k = node[0]
        if k in ("add", "sub", "mul"):
            walk(node[1]); walk(node[2])
        elif k == "if":
            walk(node[2]); walk(node[3])
    walk(w)
    return out


def _emit_wrap32_lemma(w, whole_index, emitted_wrap_ids):
    """Emit a pure AnTT lemma wrap32_e_{wi} : wrapped 32 (S.e_{wi} w_args) ≡ S.e_{wi} w_args."""
    wi = whole_index[id(w)]
    if wi in emitted_wrap_ids:
        return ""
    emitted_wrap_ids.add(wi)

    w_args = "c0 c1 c2 c3 b0 b1 b2 b3"
    unfold = set()

    def build_term(node):
        ni = whole_index[id(node)]
        unfold.add(f"S.e_{ni}")
        k = node[0]
        if k in ("col", "const", "add", "sub", "mul"):
            w_body = N.spec_body(whole_index, node)
            assert w_body.startswith("(wrapped 32 ") and w_body.endswith(")"), f"unexpected w_body: {w_body}"
            inner = w_body[len("(wrapped 32 "):-1]
            inner_q = re.sub(r"\be_(\d+)\b", r"S.e_\1", inner)
            return f"(wrap32_idem {inner_q})"
        elif k == "if":
            pred = N.pred_of(node[1])
            wt = whole_index[id(node[2])]
            wf = whole_index[id(node[3])]
            pt = build_term(node[2])
            pf = build_term(node[3])
            return f"(wrap32_cond {pred} (S.e_{wt} {w_args}) (S.e_{wf} {w_args}) {pt} {pf})"
        else:
            raise ValueError(f"unexpected node {k}")

    body = build_term(w)
    return (
        f"wrap32_e_{wi} : (c0 c1 c2 c3 : ℤ) (b0 b1 b2 b3 : Bool)\n"
        f"    → wrapped 32 (S.e_{wi} {w_args}) ≡ S.e_{wi} {w_args}\n"
        f"unfolding {' '.join(sorted(unfold))}\n"
        f"wrap32_e_{wi} {w_args} = {body}\n"
    )


def _align_stage_to_whole(st_expr, srcs, w_root):
    st_order, st_index = N.gen.dag_nodes(st_expr)
    st_to_whole = {}

    def align(u, w):
        st_to_whole[id(u)] = w
        k = u[0]
        if k == "col":
            if srcs[u[1]] < 4:
                assert w[0] == "col" and w[1] == srcs[u[1]], f"col mismatch: {u} vs {w}"
        elif k == "const":
            assert w[0] == "const" and w[1] == u[1], f"const mismatch: {u} vs {w}"
        elif k in ("add", "sub", "mul"):
            assert w[0] == k, f"op mismatch: {k} vs {w[0]}"
            align(u[1], w[1])
            align(u[2], w[2])
        elif k == "if":
            assert w[0] == "if" and w[1][0] == u[1][0] and w[1][2] == u[1][2] and w[1][1] == srcs[u[1][1]], (
                f"if mismatch: {u[1]} (srcs={srcs}) vs {w[1]}"
            )
            align(u[2], w[2])
            align(u[3], w[3])
        else:
            raise ValueError(k)

    align(st_expr, w_root)
    return st_order, st_index, st_to_whole


def _emit_dag_stage_lemmas(
    s_idx: int,
    st: dict,
    whole_expr,
    whole_order,
    whole_index,
    whole_sval,
    emitted_wrap_ids: set,
    emitted_eq_pairs: set,
):
    alias = f"S{s_idx}"
    st_expr = st["expr"]
    srcs = st["srcs"]
    port_prod_idx = st["port_prod_idx"]
    w_root = whole_order[st["whole_node_idx"] - 1]
    w_root_i = whole_index[id(w_root)]

    st_sval = N.Validity(st_expr)
    st_order, st_index, st_to_whole = _align_stage_to_whole(st_expr, srcs, w_root)

    scratch_pos = sorted(port_prod_idx.keys())
    c_args = "c0 c1 c2 c3"
    b_args = "b0 b1 b2 b3"
    w_args = f"{c_args} {b_args}"

    st_c_args = [f"c{srcs[p]}" if p not in port_prod_idx else f"x{p}" for p in range(4)]
    st_b_args = [f"b{srcs[p]}" if p not in port_prod_idx else f"vx{p}" for p in range(4)]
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
        prod_wi = port_prod_idx[p]
        hx_types += f" → x{p} ≡ S.e_{prod_wi} {w_args}"
        hx_names += f" hx{p}"
        hvx_types += f" → vx{p} ≡ S.ve_{prod_wi} {w_args}"
        hvx_names += f" hvx{p}"

    helper_lemmas = []
    unfold_row = set()
    row_lets = []

    def hx_for_node(u_col):
        p = u_col[1]
        w = st_to_whole[id(u_col)]
        wi = whole_index[id(w)]
        prod_wi = port_prod_idx[p]
        if prod_wi == wi:
            return f"hx{p}"
        pair = ("e", prod_wi, wi)
        if pair not in emitted_eq_pairs:
            emitted_eq_pairs.add(pair)
            w_prod = whole_order[prod_wi - 1]
            u_set = _collect_subtree_e_unfolds(w_prod, whole_index) | _collect_subtree_e_unfolds(w, whole_index)
            helper_lemmas.append(
                f"eq_e_{prod_wi}_{wi} : ({c_args} : ℤ) ({b_args} : Bool)\n"
                f"    → S.e_{prod_wi} {w_args} ≡ S.e_{wi} {w_args}\n"
                f"unfolding {' '.join(sorted(u_set))}\n"
                f"eq_e_{prod_wi}_{wi} {w_args} = refl\n"
            )
        return f"(hx{p} ∙ eq_e_{prod_wi}_{wi} {w_args})"

    def row_operand_path(u_child):
        ck = u_child[0]
        if ck == "col":
            p = u_child[1]
            return "refl" if p not in port_prod_idx else hx_for_node(u_child)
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
            if p not in port_prod_idx:
                unfold_row.add(f"{alias}.e_{ui}")
                unfold_row.add(f"S.e_{wi}")
                row_lets.append(f"    let h_{ui} : {alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} = refl in")
            else:
                unfold_row.add(f"{alias}.e_{ui}")
                prod_wi = port_prod_idx[p]
                wl = _emit_wrap32_lemma(w, whole_index, emitted_wrap_ids)
                if wl:
                    helper_lemmas.append(wl)
                if prod_wi == wi:
                    hx_term = f"hx{p}"
                else:
                    pair = ("e", prod_wi, wi)
                    if pair not in emitted_eq_pairs:
                        emitted_eq_pairs.add(pair)
                        w_prod = whole_order[prod_wi - 1]
                        u_set = _collect_subtree_e_unfolds(w_prod, whole_index) | _collect_subtree_e_unfolds(w, whole_index)
                        helper_lemmas.append(
                            f"eq_e_{prod_wi}_{wi} : ({c_args} : ℤ) ({b_args} : Bool)\n"
                            f"    → S.e_{prod_wi} {w_args} ≡ S.e_{wi} {w_args}\n"
                            f"unfolding {' '.join(sorted(u_set))}\n"
                            f"eq_e_{prod_wi}_{wi} {w_args} = refl\n"
                        )
                    hx_term = f"(hx{p} ∙ eq_e_{prod_wi}_{wi} {w_args})"
                row_lets.append(
                    f"    let h_{ui} : {alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} =\n"
                    f"        ap (wrapped 32) {hx_term} ∙ wrap32_e_{wi} {w_args} in"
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
                ta = f"({pa} i)" if pa != "refl" else CS._stage_operand_term(u[1], srcs)
                tb = f"({pb} i)" if pb != "refl" else CS._stage_operand_term(u[2], srcs)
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

    st_root_i = st_index[id(st_expr)]
    row_target = f"S.case_row {w_args}" if id(w_root) == id(whole_expr) else f"S.e_{w_root_i} {w_args}"
    row_lemma = (
        f"st{s_idx}_row : ({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hx_types}\n"
        f"    → {alias}.case_row {st_args} ≡ {row_target}\n"
        f"unfolding {' '.join(sorted(unfold_row))}\n"
        f"st{s_idx}_row {c_args}{x_names} {b_args}{vx_names}{hx_names} =\n"
        + "\n".join(row_lets) + f"\n    h_{st_root_i}\n"
    )

    unfold_val = set()
    val_lets = []
    if st_sval.memo[id(st_expr)] is None:
        val_target = f"S.valid_row {w_args}" if id(w_root) == id(whole_expr) else "true"
        val_lemma = (
            f"st{s_idx}_val : ({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hvx_types}\n"
            f"    → {alias}.valid_row {st_args} ≡ {val_target}\n"
            f"st{s_idx}_val {c_args}{x_names} {b_args}{vx_names}{hvx_names} = refl\n"
        )
    else:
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
                if p not in port_prod_idx:
                    proof = "refl"
                else:
                    prod_wi = port_prod_idx[p]
                    if prod_wi == wi:
                        proof = f"hvx{p}"
                    else:
                        pair = ("ve", prod_wi, wi)
                        if pair not in emitted_eq_pairs:
                            emitted_eq_pairs.add(pair)
                            w_prod = whole_order[prod_wi - 1]
                            u_set = (
                                _collect_subtree_ve_unfolds(w_prod, whole_index, whole_sval)
                                | _collect_subtree_ve_unfolds(w, whole_index, whole_sval)
                            )
                            helper_lemmas.append(
                                f"eq_ve_{prod_wi}_{wi} : ({c_args} : ℤ) ({b_args} : Bool)\n"
                                f"    → S.ve_{prod_wi} {w_args} ≡ S.ve_{wi} {w_args}\n"
                                f"unfolding {' '.join(sorted(u_set))}\n"
                                f"eq_ve_{prod_wi}_{wi} {w_args} = refl\n"
                            )
                        proof = f"(hvx{p} ∙ eq_ve_{prod_wi}_{wi} {w_args})"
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
        val_target = f"S.valid_row {w_args}" if id(w_root) == id(whole_expr) else f"S.ve_{w_root_i} {w_args}"
        val_lemma = (
            f"st{s_idx}_val : ({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hvx_types}\n"
            f"    → {alias}.valid_row {st_args} ≡ {val_target}\n"
            f"unfolding {' '.join(sorted(unfold_val))}\n"
            f"st{s_idx}_val {c_args}{x_names} {b_args}{vx_names}{hvx_names} =\n"
            + "\n".join(val_lets) + f"\n    hv_{st_root_i}\n"
        )

    return helper_lemmas, row_lemma, val_lemma, scratch_pos


def generate_dag_kernel_crate(whole_expr, stages: list[dict], workdir: Path, mutation: str | None = None):
    kd = workdir / "kernel"
    if kd.exists():
        shutil.rmtree(kd)
    (kd / "src").mkdir(parents=True, exist_ok=True)

    N.NCOL = N.gen.NCOL = 4
    N.SHIFT = 0
    whole_order, whole_index = N.gen.dag_nodes(whole_expr)
    whole_sval = N.Validity(whole_expr)
    dummy_low = SimpleNamespace(spec_order=whole_order, spec_index=whole_index, sval=whole_sval, steps=[])
    whole_sp = N.emit_specs(whole_expr, dummy_low)
    (kd / "specs.antt").write_text(whole_sp)

    slots = sorted({st["dst"] for st in stages if st["dst"] >= 4})
    n_scr = len(slots)
    assert n_scr >= 1, "DAG kernel expects at least 1 scratch slot (>= 2 stages)"
    slot_idx = {sl: i for i, sl in enumerate(slots)}

    scr_params = ", ".join(f"scr{i}: &mut [i32]" for i in range(n_scr))
    scrv_params = ", ".join(f"scrv{i}: &mut [u16]" for i in range(n_scr))
    scr_reqs = "\n".join(
        [f"        × (length scr{i}.old ≡ length out.old)" for i in range(n_scr)]
        + [f"        × (length scrv{i}.old * 16 ≡ length out.old)" for i in range(n_scr)]
    )

    mut_applied = False
    stage_calls = []
    for s_idx, st in enumerate(stages):
        dst = st["dst"]
        srcs = list(st["srcs"])
        vsrcs = list(st["srcs"])
        scr_ports = sorted(st["port_prod_idx"].keys())

        if mutation == "mut_wrong_cut_val" and not mut_applied and scr_ports:
            srcs[scr_ports[0]] = 0
            mut_applied = True
        elif mutation == "mut_validity_mixup" and not mut_applied and scr_ports:
            vsrcs[scr_ports[0]] = 0
            mut_applied = True
        elif mutation == "mut_wrong_case_arm" and not mut_applied and len(scr_ports) >= 2:
            p0, p1 = scr_ports[0], scr_ports[1]
            srcs[p0], srcs[p1] = srcs[p1], srcs[p0]
            vsrcs[p0], vsrcs[p1] = vsrcs[p1], vsrcs[p0]
            mut_applied = True
        elif mutation == "mut_stale_buf_reuse" and not mut_applied and dst >= 4 and len(slots) >= 2 and s_idx >= 1:
            other = slots[0] if dst != slots[0] else slots[1]
            if other not in srcs:
                dst = other
                mut_applied = True

        dst_c = "out" if dst < 0 else f"scr{slot_idx[dst]}"
        dst_v = "outv" if dst < 0 else f"scrv{slot_idx[dst]}"
        in_c = [f"c{s}" if s < 4 else f"scr{slot_idx[s]}" for s in srcs]
        in_v = [f"v{s}" if s < 4 else f"scrv{slot_idx[s]}" for s in vsrcs]
        stage_calls.append(
            f"    {st['name']}::case_batch({dst_c}, {', '.join(in_c)}, {dst_v}, {', '.join(in_v)});"
        )

    if mutation == "mut_tail_offby1":
        mut_applied = True
    if mutation is not None:
        assert mut_applied, f"Mutation {mutation} did not find a target site in this pipeline!"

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
#![targets("x86_64-linux")]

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
"""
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

    emitted_wrap_ids = set()
    emitted_eq_pairs = set()
    stage_lemmas = []
    stage_scratch_pos = []
    for s_idx, st in enumerate(stages):
        helpers, r_lem, v_lem, scr_pos = _emit_dag_stage_lemmas(
            s_idx, st, whole_expr, whole_order, whole_index, whole_sval,
            emitted_wrap_ids, emitted_eq_pairs,
        )
        stage_lemmas.extend(helpers)
        stage_lemmas.append(r_lem)
        stage_lemmas.append(v_lem)
        stage_scratch_pos.append(scr_pos)

    def call_field(s): return "case_batch" if s == 0 else f"case_batch-{s + 1}"
    def bout_c(s): return "borrow-case_batch" if s == 0 else f"borrow-case_batch-{2 * s + 1}"
    def bout_v(s): return f"borrow-case_batch-{2 * s + 2}"

    len_lets = []
    last_writer = {}
    for s, st in enumerate(stages):
        dst = st["dst"]
        if dst < 0:
            len_lets.append(
                f"    let l_{s} : length it.{bout_c(s)}.new ≡ length it.args.out.new =\n"
                f"        omega only (it.{bout_c(s)}.length, it.ranges.out-last_length) in"
            )
        else:
            prev_hint = f", l_{last_writer[dst]}" if dst in last_writer else ""
            len_lets.append(
                f"    let l_{s} : length it.{bout_c(s)}.new ≡ length it.args.out.new =\n"
                f"        omega only (it.{bout_c(s)}.length, it.requires, it.ranges.out-last_length{prev_hint}) in"
            )
            last_writer[dst] = s

    slot_cur_c = {}
    slot_cur_v = {}
    slot_cur_h = {}
    slot_cur_hv = {}
    row_chain = []
    val_chain = []
    lc = "lc0 lc1 lc2 lc3"
    lb = "lb0 lb1 lb2 lb3"

    for s, st in enumerate(stages):
        scr_pos = stage_scratch_pos[s]
        x_vals = "".join(f" (S.lane it.{slot_cur_c[st['srcs'][p]]}.new k)" for p in scr_pos)
        vx_vals = "".join(f" (S.nb it.{slot_cur_v[st['srcs'][p]]}.new k)" for p in scr_pos)
        hx_args = "".join(f" {slot_cur_h[st['srcs'][p]]}" for p in scr_pos)
        hvx_args = "".join(f" {slot_cur_hv[st['srcs'][p]]}" for p in scr_pos)
        p_f = f"it.{call_field(s)}.ensures.value"
        if s < len(stages) - 1:
            row_chain.append(f"        let h_{s} = {p_f}.0 k (subst (λ m. k < m) (sym l_{s}) hk) ∙ st{s}_row {lc}{x_vals} {lb}{vx_vals}{hx_args} in")
            val_chain.append(f"        let hv_{s} = {p_f}.1 k (subst (λ m. k < m) (sym l_{s}) hk) ∙ st{s}_val {lc}{x_vals} {lb}{vx_vals}{hvx_args} in")
            slot_cur_c[st["dst"]] = bout_c(s)
            slot_cur_v[st["dst"]] = bout_v(s)
            slot_cur_h[st["dst"]] = f"h_{s}"
            slot_cur_hv[st["dst"]] = f"hv_{s}"
        else:
            row_chain.append(
                f"        ap (λ xs. S.lane xs k) it.end-out\n"
                f"        ∙ {p_f}.0 k (subst (λ m. k < m) (sym l_{s}) hk)\n"
                f"        ∙ st{s}_row {lc}{x_vals} {lb}{vx_vals}{hx_args}"
            )
            val_chain.append(
                f"        ap (λ xs. S.nb xs k) it.end-outv\n"
                f"        ∙ {p_f}.1 k (subst (λ m. k < m) (sym l_{s}) hk)\n"
                f"        ∙ st{s}_val {lc}{x_vals} {lb}{vx_vals}{hvx_args}"
            )

    ev_outv = f"end-value-{2 * n_scr + 1}"
    ev_out = f"end-value-{2 * n_scr + 2}"

    proofs_antt = f"""from RattleGenerated.Prelude use ThisTarget
mod proofs {{𝓁}} ⦃this_target : ThisTarget⦄ where

from Prim.Native.Nat use suc, zero, ℕ, ◌+◌, ◌-◌, ◌*◌, ◌/◌, ◌%◌, ◌<◌, ◌≤◌
from RattleGenerated.Prelude use Bool, List, ℤ, pos, ◌+ℤ◌, ◌-ℤ◌, ◌*ℤ◌, ◌++◌
from Rattle.core.specs.Numbers.Int use wrapped
from RattleIntegers.Integer use ltb_ℤ, neg_ℤ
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

wrap32_cond : (p : Bool) (a b : ℤ)
    → wrapped 32 a ≡ a → wrapped 32 b ≡ b
    → wrapped 32 (cond p a b) ≡ cond p a b
wrap32_cond true  a b ha hb = ha
wrap32_cond false a b ha hb = hb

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
        let lc0 = S.lane c0 k in
        let lc1 = S.lane c1 k in
        let lc2 = S.lane c2 k in
        let lc3 = S.lane c3 k in
        let lb0 = S.nb v0 k in
        let lb1 = S.nb v1 k in
        let lb2 = S.nb v2 k in
        let lb3 = S.nb v3 k in
{chr(10).join(row_chain)}
    , λ k hk.
        let lc0 = S.lane c0 k in
        let lc1 = S.lane c1 k in
        let lc2 = S.lane c2 k in
        let lc3 = S.lane c3 k in
        let lb0 = S.nb v0 k in
        let lb1 = S.nb v1 k in
        let lb2 = S.nb v2 k in
        let lb3 = S.nb v3 k in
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


def build_dag_pipeline(
    name: str,
    whole_expr,
    workroot: Path,
    share_subexprs: bool = True,
    reuse_slots: bool = True,
    verdict: bool = True,
    force_stages: bool = False,
    mutation: str | None = None,
) -> dict:
    plan = DS.split_expression_dag(
        whole_expr,
        share_subexprs=share_subexprs,
        reuse_slots=reuse_slots,
    )
    stages = plan["stages"]
    workdir = workroot / name
    workdir.mkdir(parents=True, exist_ok=True)

    stage_results = []
    for st in stages:
        sr = CS.build_stage_crate(st["name"], st["expr"], workdir, force=force_stages)
        stage_results.append(sr)
        if not sr["ok"]:
            return {"name": name, "ok": False, "failed": st["name"], "plan": plan, "stages": stage_results}

    generate_dag_kernel_crate(whole_expr, stages, workdir, mutation=mutation)
    kr = CS.prove_kernel_crate(stages, workdir, verdict=verdict)
    return {
        "name": name,
        "ok": kr["ok"],
        "n_stages": len(stages),
        "n_vbufs": plan["n_vbufs"],
        "n_slots": plan["n_slots"],
        "max_stage_steps": plan["max_stage_steps"],
        "total_steps": plan["total_steps"],
        "stages": stage_results,
        "kernel": kr,
        "stage_wall_s": round(sum(s.get("total_sec", 0) for s in stage_results), 3),
        "max_stage_rss_mb": max((s.get("peak_rss_mb", 0) for s in stage_results), default=0),
        "kernel_wall_s": kr.get("total_sec", 0),
        "kernel_rss_mb": kr.get("peak_rss_mb", 0),
        "elf_path": str(workdir / "kernel/kernel") if (verdict and kr["ok"]) else None,
    }


if __name__ == "__main__":
    case_name = sys.argv[1] if len(sys.argv) > 1 else "t10x_tree_01"
    data = json.loads((BASE / "scale/results/cases.json").read_text())
    c = next(x for x in data["cases"] if x["name"] == case_name)
    workroot = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(os.environ.get("CASE_SPLIT_SCRATCH", str(HERE / "work"))) / "smoke"
    r = build_dag_pipeline(case_name, c["expr"], workroot, verdict=True)
    print(json.dumps({k: v for k, v in r.items() if k != "stages"}, indent=2))
    if not r["ok"]:
        sys.exit(1)
