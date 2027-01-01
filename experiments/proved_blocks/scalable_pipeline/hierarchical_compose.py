#!/usr/bin/env python3
"""Pillar D: Wide-ABI Flat & Hierarchical End-to-End Composition for Released Rattle.

Composes wide K-input proved stage crates (K >= 4) either:
  - Flat (when n_stages <= fanout): one top-level kernel crate calling all stages.
  - Hierarchical (when n_stages > fanout): balanced tree of separately proved,
    content-addressed library sub-kernel crates (each calling <= fanout children),
    composed by a top-level kernel crate proved against the BYTE-IDENTICAL
    UNMODIFIED whole-expression specs.antt.

Links all transitive unique .bodies + .theorem artifacts via rattle verdict.
"""
from __future__ import annotations

import concurrent.futures
import copy
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (
    HERE,
    PB / "case_split",
    PB / "staged_composition",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import tool
import proof_cache as PC

B_CHUNK = 256
W_CHUNK = B_CHUNK // 16
Z_OP = {"add": "+ℤ", "sub": "-ℤ", "mul": "*ℤ"}


def _collect_subtree_e_unfolds(w, whole_index, prefix="S"):
    out = set()
    stack = [w]
    while stack:
        cur = stack.pop()
        out.add(f"{prefix}.e_{whole_index[id(cur)]}")
        k = cur[0]
        if k in ("add", "sub", "mul"):
            stack.append(cur[1]); stack.append(cur[2])
        elif k == "if":
            stack.append(cur[2]); stack.append(cur[3])
    return out


def _collect_subtree_ve_unfolds(w, whole_index, whole_sval, prefix="S"):
    out = set()
    stack = [w]
    while stack:
        cur = stack.pop()
        if whole_sval.memo[id(cur)] is not None:
            out.add(f"{prefix}.ve_{whole_index[id(cur)]}")
        k = cur[0]
        if k in ("add", "sub", "mul"):
            stack.append(cur[1]); stack.append(cur[2])
        elif k == "if":
            stack.append(cur[2]); stack.append(cur[3])
    return out


def _emit_wrap32_lemma(w, whole_index, K_out, emitted_wrap_ids):
    wi = whole_index[id(w)]
    if wi in emitted_wrap_ids:
        return ""
    emitted_wrap_ids.add(wi)
    c_args = " ".join(f"c{k}" for k in range(K_out))
    b_args = " ".join(f"b{k}" for k in range(K_out))
    w_args = f"{c_args} {b_args}"
    k = w[0]
    if k == "col":
        return (
            f"wrap32_e_{wi} : ({c_args} : ℤ) ({b_args} : Bool)\n"
            f"    → wrapped 32 (S.e_{wi} {w_args}) ≡ S.e_{wi} {w_args}\n"
            f"unfolding S.e_{wi}\n"
            f"wrap32_e_{wi} {w_args} = wrap32_idem c{w[1]}\n"
        )
    if k in ("add", "sub", "mul"):
        def _sub_expr(ch):
            if ch[0] == "col": return f"c{ch[1]}"
            if ch[0] == "const": return f"(pos {ch[1]})" if ch[1] >= 0 else f"(neg_ℤ (pos {-ch[1]}))"
            return f"(S.e_{whole_index[id(ch)]} {w_args})"
        return (
            f"wrap32_e_{wi} : ({c_args} : ℤ) ({b_args} : Bool)\n"
            f"    → wrapped 32 (S.e_{wi} {w_args}) ≡ S.e_{wi} {w_args}\n"
            f"unfolding S.e_{wi}\n"
            f"wrap32_e_{wi} {w_args} = wrap32_idem ({_sub_expr(w[1])} {Z_OP[k]} {_sub_expr(w[2])})\n"
        )
    if k == "const":
        return (
            f"wrap32_e_{wi} : ({c_args} : ℤ) ({b_args} : Bool)\n"
            f"    → wrapped 32 (S.e_{wi} {w_args}) ≡ S.e_{wi} {w_args}\n"
            f"unfolding S.e_{wi}\n"
            f"wrap32_e_{wi} {w_args} = refl\n"
        )
    if k == "if":
        lt = _emit_wrap32_lemma(w[2], whole_index, K_out, emitted_wrap_ids)
        lf = _emit_wrap32_lemma(w[3], whole_index, K_out, emitted_wrap_ids)
        ti = whole_index[id(w[2])]
        fi = whole_index[id(w[3])]
        pred = N.pred_of((w[1][0], w[1][1], w[1][2]))
        return (
            lt + lf
            + f"wrap32_e_{wi} : ({c_args} : ℤ) ({b_args} : Bool)\n"
            f"    → wrapped 32 (S.e_{wi} {w_args}) ≡ S.e_{wi} {w_args}\n"
            f"unfolding S.e_{wi}\n"
            f"wrap32_e_{wi} {w_args} = wrap32_cond {pred} (S.e_{ti} {w_args}) (S.e_{fi} {w_args}) (wrap32_e_{ti} {w_args}) (wrap32_e_{fi} {w_args})\n"
        )
    raise ValueError(k)


def _align_stage_to_whole(st_expr, srcs, w_root, K_in):
    N.NCOL = N.gen.NCOL = K_in
    st_order, st_index = N.gen.dag_nodes(st_expr)
    st_to_whole = {}
    stack = [(st_expr, w_root)]
    while stack:
        u, w = stack.pop()
        st_to_whole[id(u)] = w
        k = u[0]
        if k == "col":
            continue
        elif k == "const":
            assert w[0] == "const" and w[1] == u[1]
        elif k in ("add", "sub", "mul"):
            assert w[0] == k
            stack.append((u[1], w[1]))
            stack.append((u[2], w[2]))
        elif k == "if":
            assert w[0] == "if" and w[1][0] == u[1][0] and w[1][2] == u[1][2]
            stack.append((u[2], w[2]))
            stack.append((u[3], w[3]))
        else:
            raise ValueError(k)
    return st_order, st_index, st_to_whole


def _emit_wide_stage_lemmas(
    s_idx: int,
    st: dict,
    K_out: int,
    whole_expr,
    whole_order,
    whole_index,
    whole_sval,
    emitted_wrap_ids: set,
    emitted_eq_pairs: set,
    crate_alias: str,
):
    """Emit st{s_idx}_row and st{s_idx}_val for a wide K_in-input child stage/sub-kernel inside a K_out-input parent."""
    K_in = st["K"]
    # Match wide_stage.compile_wide_stage / recover_improved, which unshares via JSON round-trip
    st_expr = json.loads(json.dumps(st["expr"]))
    srcs = st["srcs"]
    port_prod_idx = st["port_prod_idx"]
    w_root = whole_order[st["whole_node_idx"] - 1]
    w_root_i = whole_index[id(w_root)]

    N.NCOL = N.gen.NCOL = K_in
    st_sval = N.Validity(st_expr)
    st_order, st_index, st_to_whole = _align_stage_to_whole(st_expr, srcs, w_root, K_in)
    N.NCOL = N.gen.NCOL = K_out

    scratch_pos = sorted(port_prod_idx.keys())
    c_args = " ".join(f"c{k}" for k in range(K_out))
    b_args = " ".join(f"b{k}" for k in range(K_out))
    w_args = f"{c_args} {b_args}"

    st_c_args = [f"c{srcs[p]}" if p not in port_prod_idx else f"x{p}" for p in range(K_in)]
    st_b_args = [f"b{srcs[p]}" if p not in port_prod_idx else f"vx{p}" for p in range(K_in)]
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

    def row_operand_at_i(u_child):
        ck = u_child[0]
        if ck == "col":
            p = u_child[1]
            return f"c{srcs[p]}" if p not in port_prod_idx else f"({hx_for_node(u_child)} i)"
        if ck == "const":
            v = u_child[1]
            return f"(pos {v})" if v >= 0 else f"(neg_ℤ (pos {-v}))"
        return f"(h_{st_index[id(u_child)]} i)"

    for u in st_order:
        ui = st_index[id(u)]
        w = st_to_whole[id(u)]
        wi = whole_index[id(w)]
        k = u[0]
        if k == "col":
            p = u[1]
            if p not in port_prod_idx:
                unfold_row.add(f"{crate_alias}.e_{ui}")
                unfold_row.add(f"S.e_{wi}")
                row_lets.append(f"    let h_{ui} : {crate_alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} = refl in")
            else:
                unfold_row.add(f"{crate_alias}.e_{ui}")
                wl = _emit_wrap32_lemma(w, whole_index, K_out, emitted_wrap_ids)
                if wl:
                    helper_lemmas.append(wl)
                hx_term = hx_for_node(u)
                row_lets.append(
                    f"    let h_{ui} : {crate_alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} =\n"
                    f"        ap (wrapped 32) {hx_term} ∙ wrap32_e_{wi} {w_args} in"
                )
        elif k == "const":
            unfold_row.add(f"{crate_alias}.e_{ui}")
            unfold_row.add(f"S.e_{wi}")
            row_lets.append(f"    let h_{ui} : {crate_alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} = refl in")
        elif k in ("add", "sub", "mul"):
            unfold_row.add(f"{crate_alias}.e_{ui}")
            unfold_row.add(f"S.e_{wi}")
            pl = row_operand_at_i(u[1])
            pr = row_operand_at_i(u[2])
            op = Z_OP[k]
            row_lets.append(
                f"    let h_{ui} : {crate_alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} =\n"
                f"        (λ i. wrapped 32 ({pl} {op} {pr})) in"
            )
        elif k == "if":
            unfold_row.add(f"{crate_alias}.e_{ui}")
            unfold_row.add(f"S.e_{wi}")
            pt = f"(h_{st_index[id(u[2])]} i)"
            pf = f"(h_{st_index[id(u[3])]} i)"
            p_cond = u[1][1]
            assert p_cond not in port_prod_idx, "IF condition must be on an original column"
            pred = N.pred_of((u[1][0], srcs[p_cond], u[1][2]))
            row_lets.append(
                f"    let h_{ui} : {crate_alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args} =\n"
                f"        (λ i. cond {pred} {pt} {pf}) in"
            )

    st_root_i = st_index[id(st_expr)]
    unfold_row.add(f"{crate_alias}.case_row")
    if w_root is whole_expr:
        unfold_row.add("S.case_row")
        row_rhs = f"S.case_row {w_args}"
    else:
        row_rhs = f"S.e_{w_root_i} {w_args}"

    row_lemma = (
        f"st{s_idx}_row : ({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hx_types}\n"
        f"    → {crate_alias}.case_row {st_args} ≡ {row_rhs}\n"
        f"unfolding {' '.join(sorted(unfold_row))}\n"
        f"st{s_idx}_row {c_args}{x_names} {b_args}{vx_names}{hx_names} =\n"
        + "\n".join(row_lets)
        + f"\n    h_{st_root_i}\n"
    )

    unfold_val = set()
    val_lets = []

    def hvx_for_node(u_col):
        p = u_col[1]
        w = st_to_whole[id(u_col)]
        wi = whole_index[id(w)]
        prod_wi = port_prod_idx[p]
        if prod_wi == wi:
            return f"hvx{p}"
        pair = ("ve", prod_wi, wi)
        if pair not in emitted_eq_pairs:
            emitted_eq_pairs.add(pair)
            w_prod = whole_order[prod_wi - 1]
            u_set = _collect_subtree_ve_unfolds(w_prod, whole_index, whole_sval) | _collect_subtree_ve_unfolds(w, whole_index, whole_sval)
            helper_lemmas.append(
                f"eq_ve_{prod_wi}_{wi} : ({c_args} : ℤ) ({b_args} : Bool)\n"
                f"    → S.ve_{prod_wi} {w_args} ≡ S.ve_{wi} {w_args}\n"
                f"unfolding {' '.join(sorted(u_set))}\n"
                f"eq_ve_{prod_wi}_{wi} {w_args} = refl\n"
            )
        return f"(hvx{p} ∙ eq_ve_{prod_wi}_{wi} {w_args})"

    def val_operand_path(u_child):
        if st_sval.memo[id(u_child)] is None:
            return "refl"
        if u_child[0] == "col":
            p = u_child[1]
            return "refl" if p not in port_prod_idx else hvx_for_node(u_child)
        return f"hv_{st_index[id(u_child)]}"
    def val_operand_at_i(u_child):
        if st_sval.memo[id(u_child)] is None:
            return "true"
        if u_child[0] == "col":
            p = u_child[1]
            return f"b{srcs[p]}" if p not in port_prod_idx else f"({hvx_for_node(u_child)} i)"
        return f"(hv_{st_index[id(u_child)]} i)"

    for u in st_order:
        if st_sval.memo[id(u)] is None:
            continue
        ui = st_index[id(u)]
        w = st_to_whole[id(u)]
        wi = whole_index[id(w)]
        assert whole_sval.memo[id(w)] is not None
        k = u[0]
        unfold_val.add(f"{crate_alias}.ve_{ui}")
        unfold_val.add(f"S.ve_{wi}")
        if k == "col":
            p = u[1]
            if p not in port_prod_idx:
                val_lets.append(f"    let hv_{ui} : {crate_alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} = refl in")
            else:
                val_lets.append(f"    let hv_{ui} : {crate_alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} = {hvx_for_node(u)} in")
        elif k in ("add", "sub", "mul"):
            sl = st_sval.memo[id(u[1])] is not None
            sr = st_sval.memo[id(u[2])] is not None
            if sl and sr:
                pl = val_operand_at_i(u[1])
                pr = val_operand_at_i(u[2])
                val_lets.append(
                    f"    let hv_{ui} : {crate_alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} =\n"
                    f"        (λ i. {pl} && {pr}) in"
                )
            elif sl:
                pl = val_operand_path(u[1])
                val_lets.append(f"    let hv_{ui} : {crate_alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} = {pl} in")
            else:
                pr = val_operand_path(u[2])
                val_lets.append(f"    let hv_{ui} : {crate_alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} = {pr} in")
        elif k == "if":
            pt = val_operand_at_i(u[2])
            pf = val_operand_at_i(u[3])
            pred = N.pred_of((u[1][0], srcs[u[1][1]], u[1][2]))
            val_lets.append(
                f"    let hv_{ui} : {crate_alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args} =\n"
                f"        (λ i. cond {pred} {pt} {pf}) in"
            )

    unfold_val.add(f"{crate_alias}.valid_row")
    if w_root is whole_expr:
        unfold_val.add("S.valid_row")
        val_rhs = f"S.valid_row {w_args}"
    else:
        val_rhs = f"S.ve_{w_root_i} {w_args}"

    val_body = "refl" if st_sval.memo[id(st_expr)] is None else f"hv_{st_root_i}"
    val_lemma = (
        f"st{s_idx}_val : ({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hvx_types}\n"
        f"    → {crate_alias}.valid_row {st_args} ≡ {val_rhs}\n"
        f"unfolding {' '.join(sorted(unfold_val))}\n"
        f"st{s_idx}_val {c_args}{x_names} {b_args}{vx_names}{hvx_names} =\n"
        + ("\n".join(val_lets) + "\n" if val_lets else "")
        + f"    {val_body}\n"
    )
    return helper_lemmas, row_lemma, val_lemma, scratch_pos


def generate_wide_kernel_crate(
    crate_name: str,
    target_expr,
    K_out: int,
    stages: list[dict],
    out_dir: Path,
    is_lib: bool = False,
    mutation: str | None = None,
):
    """Generate a Rattle kernel (is_lib=False) or sub-kernel (is_lib=True) crate for K_out inputs."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "src").mkdir(parents=True, exist_ok=True)

    N.NCOL = N.gen.NCOL = K_out
    N.SHIFT = 0
    whole_order, whole_index = N.gen.dag_nodes(target_expr)
    whole_sval = N.Validity(target_expr)
    dummy_low = SimpleNamespace(spec_order=whole_order, spec_index=whole_index, sval=whole_sval, steps=[])
    whole_sp = N.emit_specs(target_expr, dummy_low).replace("Rattle.kernel.", f"Rattle.{crate_name}.")
    (out_dir / "specs.antt").write_text(whole_sp)

    slots = sorted({st["dst"] for st in stages if st["dst"] >= K_out})
    n_scr = len(slots)
    slot_idx = {sl: i for i, sl in enumerate(slots)}

    c_params_rt = ", ".join(f"c{k}: &[i32]" for k in range(K_out))
    v_params_rt = ", ".join(f"v{k}: &[u16]" for k in range(K_out))
    scr_params_rt = ", ".join(f"scr{i}: &mut [i32]" for i in range(n_scr))
    scrv_params_rt = ", ".join(f"scrv{i}: &mut [u16]" for i in range(n_scr))
    extra_sig = f",\n    {scr_params_rt},\n    {scrv_params_rt}" if n_scr > 0 else ""

    c_reqs = [f"        × (length c{k - 1}.now ≡ length c{k}.now)" for k in range(1, K_out)]
    v_reqs = [f"        × (length v{k}.now * 16 ≡ length out.old)" for k in range(K_out)]
    scr_reqs = (
        [f"        × (length scr{i}.old ≡ length out.old)" for i in range(n_scr)]
        + [f"        × (length scrv{i}.old * 16 ≡ length out.old)" for i in range(n_scr)]
    )
    post_args = " ".join([f"c{k}.now" for k in range(K_out)] + [f"v{k}.now" for k in range(K_out)])

    mut_applied = False
    stage_calls = []
    for s_idx, st in enumerate(stages):
        dst = st["dst"]
        srcs = list(st["srcs"])
        vsrcs = list(st["srcs"])
        scr_ports = sorted(st["port_prod_idx"].keys())

        if mutation == "mut_wrong_cut" and not mut_applied and scr_ports:
            srcs[scr_ports[0]] = 0
            mut_applied = True
        elif mutation == "mut_validity_mixup" and not mut_applied and scr_ports:
            vsrcs[scr_ports[0]] = 0
            mut_applied = True
        elif mutation == "mut_stale_slot" and not mut_applied and dst >= K_out and len(slots) >= 2 and s_idx >= 1:
            other = slots[0] if dst != slots[0] else slots[1]
            if other not in srcs:
                dst = other
                mut_applied = True

        dst_c = "out" if dst < 0 else f"scr{slot_idx[dst]}"
        dst_v = "outv" if dst < 0 else f"scrv{slot_idx[dst]}"
        in_c = [f"c{s}" if s < K_out else f"scr{slot_idx[s]}" for s in srcs]
        in_v = [f"v{s}" if s < K_out else f"scrv{slot_idx[s]}" for s in vsrcs]
        cname = st["crate_name"]
        stage_calls.append(
            f"    {cname}::case_batch({dst_c}, {', '.join(in_c)}, {dst_v}, {', '.join(in_v)});"
        )

    if mutation in ("mut_tail_offby1", "mut_subkernel_spec_mismatch"):
        mut_applied = True
    if mutation is not None:
        assert mut_applied, f"Mutation {mutation} did not find a target site!"

    scr_inits = "\n".join(
        [f"    let mut scr{i} = [0i32; {B_CHUNK}];" for i in range(n_scr)]
        + [f"    let mut scrv{i} = [0u16; {W_CHUNK}];" for i in range(n_scr)]
    )
    c_sub_args = ",\n".join(f"            SliceIndex::index(off..end, c{k})" for k in range(K_out))
    v_sub_args = ",\n".join(f"            SliceIndex::index(woff..wend, v{k})" for k in range(K_out))
    scr_sub_args = (
        ",\n" + ",\n".join(
            [f"            SliceIndex::index(..len, scr{i}.as_mut_slice())" for i in range(n_scr)]
            + [f"            SliceIndex::index(..wlen, scrv{i}.as_mut_slice())" for i in range(n_scr)]
        )
        if n_scr > 0
        else ""
    )
    loop_cond = "off + 16 < n" if mutation == "mut_tail_offby1" else "off < n"

    main_fn = ""
    if not is_lib:
        c_decls = "\n".join(f"    let c{k} = [{k + 1}i32; 32];" for k in range(K_out))
        v_decls = "\n".join(f"    let v{k} = [65535u16; 2];" for k in range(K_out))
        c_call = ", ".join(f"c{k}.as_slice()" for k in range(K_out))
        v_call = ", ".join(f"v{k}.as_slice()" for k in range(K_out))
        main_fn = f"""
fn main() -> u8 {{
{c_decls}
{v_decls}
    let mut out = [0i32; 32];
    let mut outv = [0u16; 2];
    case_batch(
        out.as_mut_slice(),
        {c_call},
        outv.as_mut_slice(),
        {v_call},
    );
    0
}}
"""

    rt_src = f"""#![dialect(Rust)]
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
    {c_params_rt},
    outv: &mut [u16],
    {v_params_rt}{extra_sig},
)
    requires {{
        (length out.old ≡ length c0.now)
{chr(10).join(c_reqs)}
        × (length out.old % 16 ≡ 0)
        × (length outv.old * 16 ≡ length out.old)
{chr(10).join(v_reqs)}
{chr(10).join(scr_reqs)}
    }}
    ensures {{ specs.case_batch_post {post_args} out.new outv.new }}
{{
{chr(10).join(stage_calls)}
}}

#[total]
#[never_panics]
#[inline(never)]
pub fn case_batch(
    out: &mut [i32],
    {c_params_rt},
    outv: &mut [u16],
    {v_params_rt},
)
    requires {{
        (length out.old ≡ length c0.now)
{chr(10).join(c_reqs)}
        × (length out.old % 16 ≡ 0)
        × (length outv.old * 16 ≡ length out.old)
{chr(10).join(v_reqs)}
    }}
    ensures {{ specs.case_batch_post {post_args} out.new outv.new }}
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
{c_sub_args},
            SliceIndex::index(woff..wend, &mut *outv),
{v_sub_args}{scr_sub_args},
        );
        off = end;
    }}
}}
{main_fn}"""
    rt_file = "src/lib.rt" if is_lib else "src/main.rt"
    (out_dir / rt_file).write_text(rt_src)

    inv_lane_args = " ".join(
        [f"(lane now.args.c{k}.now k)" for k in range(K_out)]
        + [f"(nb now.args.v{k}.now k)" for k in range(K_out)]
    )
    inv_antt = f"""from RattleGenerated.Prelude use ThisTarget
mod invariants ⦃this_target : ThisTarget⦄ where

from Rattle.{crate_name}.crate.given use case_batch-given
from Prim.Native.Nat use ◌≤◌, ◌-◌, ◌<◌, ◌%◌, ◌*◌
from Rattle.{crate_name}.specs use lane, nb, case_row, valid_row
from native.List use length
from std.Path use ◌≡◌

abbrev pub case_batch {{𝓁}} : case_batch-given {{𝓁, _}}
case_batch = record {{
  loop-off = λ now.
    (now.off ≤ length now.args.out.old)
    × (now.off % 16 ≡ 0)
    × (length now.out.old ≡ length now.args.out.old)
    × (length now.outv.old * 16 ≡ length now.args.out.old)
    × ((k : _) → k < now.off →
        lane now.out.old k ≡ case_row {inv_lane_args})
    × ((k : _) → k < now.off →
        nb now.outv.old k ≡ valid_row {inv_lane_args});
  loop-off-measure = λ now. length now.out - now.off;
}}
"""
    (out_dir / "invariants.antt").write_text(inv_antt)

    unique_crates = []
    crate_to_alias = {}
    for st in stages:
        cn = st["crate_name"]
        if cn not in crate_to_alias:
            al = f"C{len(unique_crates)}"
            crate_to_alias[cn] = al
            unique_crates.append((cn, al))
    stage_imports = "\n".join(f"use Rattle.{cn}.specs as {al}" for cn, al in unique_crates)
    unfold_posts = " ".join(["S.case_batch_post"] + [f"{al}.case_batch_post" for _, al in unique_crates])

    emitted_wrap_ids = set()
    emitted_eq_pairs = set()
    stage_lemmas = []
    stage_scratch_pos = []
    for s_idx, st in enumerate(stages):
        al = crate_to_alias[st["crate_name"]]
        helpers, r_lem, v_lem, scr_pos = _emit_wide_stage_lemmas(
            s_idx, st, K_out, target_expr, whole_order, whole_index, whole_sval,
            emitted_wrap_ids, emitted_eq_pairs, al,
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
    lc = " ".join(f"lc{k}" for k in range(K_out))
    lb = " ".join(f"lb{k}" for k in range(K_out))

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

    outv_idx_name = f"index-{K_out + 2}"
    ev_outv = "end-value" if n_scr == 0 else f"end-value-{2 * n_scr + 1}"
    ev_out = f"end-value-{2 * n_scr + 2}"
    b_out = "borrow" if n_scr == 0 else "borrow-2"
    b_outv = "borrow-2" if n_scr == 0 else "borrow-3"

    h_c_lets = "\n".join(
        f"            let h_c{k} : S.lane it.index-{k + 2}.result.now j ≡ S.lane it.args.c{k}.now k =\n"
        f"                ap (λ xs. S.lane xs j) it.index-{k + 2}.ensures.value ∙ get_or_between it.args.c{k}.now off end j (pos 0) (omega (hge, hk)) ∙ ap (S.lane it.args.c{k}.now) hj_off in"
        for k in range(K_out)
    )
    h_v_lets = "\n".join(
        f"            let h_v{k} : S.nb it.index-{K_out + 3 + k}.result.now j ≡ S.nb it.args.v{k}.now k =\n"
        f"                ap (λ xs. S.nb xs j) it.index-{K_out + 3 + k}.ensures.value\n"
        f"                ∙ ap (λ w. test_bit w (j % 16)) (get_or_between it.args.v{k}.now woff wend (j / 16) 0 wd_lt ∙ ap (λ z. get_or it.args.v{k}.now z 0) wd_eq)\n"
        f"                ∙ ap (test_bit (get_or it.args.v{k}.now (k / 16) 0)) md_eq in"
        for k in range(K_out)
    )
    row_c_args = " ".join([f"(S.lane it.args.c{k}.now k)" for k in range(K_out)] + [f"(S.nb it.args.v{k}.now k)" for k in range(K_out)])
    row_i_args = " ".join([f"(h_c{k} i)" for k in range(K_out)] + [f"(h_v{k} i)" for k in range(K_out)])
    lc_lets = "\n".join(f"        let lc{k} = S.lane it.args.c{k}.now k in" for k in range(K_out))
    lb_lets = "\n".join(f"        let lb{k} = S.nb it.args.v{k}.now k in" for k in range(K_out))

    proofs_antt = f"""from RattleGenerated.Prelude use ThisTarget
mod proofs ⦃this_target : ThisTarget⦄ where

from Prim.Native.Nat use ℕ, zero, suc, ◌+◌, ◌-◌, ◌*◌, ◌/◌, ◌%◌, ◌<◌, ◌≤◌
from RattleGenerated.Prelude use Bool, List, ℤ, pos, ◌+ℤ◌, ◌-ℤ◌, ◌*ℤ◌, ◌++◌
from Rattle.core.specs.Numbers.Int use wrapped
from RattleIntegers.Integer use ltb_ℤ, negsuc, neg_ℤ
from std.List use [], ◌∷◌
from native.List use get_or, length, take, drop, length-take, length-drop
from native.Nat use div-add-mod', mod-lt
from native.Bits use test_bit
from std.Bool use cond, true, false, ◌&&◌
from std.Logic use inl, inr, ◌⊎◌
from std.Path use ap, refl, subst, sym, ◌∙◌, ◌≡◌
from CaseBlocks.Simp use wrap32_idem
from Rattle.{crate_name}.crate.needs use
    run_chunk-returns-goal,
    case_batch-loop-off-preserved-goal,
    case_batch-returns-goal
use Rattle.{crate_name}.specs as S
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
div16_lt k off hm hlt =
    let h1 = div-add-mod' off 16 in
    let h2 = div-add-mod' k 16 in
    let r2 = mod-lt k {{m = 16}} omega in
    omega (h1, h2, hm, hlt, r2)

{chr(10).join(stage_lemmas)}

pub run_chunk-returns {{𝓁}} : run_chunk-returns-goal {{𝓁}}
unfolding {unfold_posts}
run_chunk-returns it =
{chr(10).join(len_lets)}
    ( λ k hk.
{lc_lets}
{lb_lets}
{chr(10).join(row_chain)}
    , λ k hk.
{lc_lets}
{lb_lets}
{chr(10).join(val_chain)}
    )

pub case_batch-loop-off-preserved {{𝓁}} : case_batch-loop-off-preserved-goal {{𝓁}}
unfolding S.case_batch_post S.nb
case_batch-loop-off-preserved it =
    let inv = it.loop-off.invariant in
    let n = length it.args.out.old in
    let off = it.loop-off.off in
    let len = it.if-rem-lt{B_CHUNK}.len in
    let end = it.end.result in
    let woff = it.woff.result in
    let wlen = it.wlen.result in
    let wend = it.wend.result in
    let off_le_n : off ≤ n = inv.0 in
    let off_m16 : off % 16 ≡ 0 = inv.1 in
    let n_m16 : n % 16 ≡ 0 = it.requires.{K_out} in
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
    let new_outv_eq = it.{outv_idx_name}.ensures.value.1 in
    let lp_out : length it.{b_out}.new ≡ end - off =
        it.{b_out}.length ∙ ap length it.index.ensures.value.0
        ∙ grind only (length-drop off (take end it.loop-off.out), length-take end it.loop-off.out, end_le_n, lo_out, it.end.is) in
    let lp_outv : length it.{b_outv}.new ≡ wend - woff =
        it.{b_outv}.length ∙ ap length it.{outv_idx_name}.ensures.value.0
        ∙ grind only (length-drop woff (take wend it.loop-off.outv), length-take wend it.loop-off.outv, end_le_n, lo_outv, it.woff.is, it.wlen.is, it.wend.is, it.end.is, off_m16, end_m16) in
    let wend_le : wend ≤ length it.loop-off.outv =
        omega (it.woff.is, it.wlen.is, it.wend.is, it.end.is, end_le_n, lo_outv, off_m16, end_m16, div-add-mod' off 16, div-add-mod' end 16, div-add-mod' len 16, mod-lt len {{m = 16}} omega) in
    let chunk_post = it.run_chunk.ensures.value in
    let row_ok : (k : ℕ) → k < end → S.lane it.borrow-index.new k ≡ S.case_row {row_c_args} =
        λ k hk.
        elim (nat_split k off) [ inl hlt ↦
            ap (λ xs. S.lane xs k) new_out_eq
            ∙ get_or_splice_lo it.loop-off.out it.index.result.new off end k (pos 0) hlt (omega it.end.is) (omega (end_le_n, lo_out))
            ∙ inv.4 k hlt
        | inr hge ↦
            let j = k - off in
            let hj : j < length it.{b_out}.new = omega (hge, hk, lp_out) in
            let hj_off : off + j ≡ k = omega hge in
{h_c_lets}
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
{h_v_lets}
            ap (λ xs. S.lane xs k) new_out_eq
            ∙ get_or_splice_mid it.loop-off.out it.index.result.new off end k (pos 0) hge hk (omega (end_le_n, lo_out)) (ap length it.{ev_out} ∙ lp_out)
            ∙ ap (λ xs. S.lane xs j) it.{ev_out}
            ∙ chunk_post.0 j hj
            ∙ (λ i. S.case_row {row_i_args}) ] in
    let val_ok : (k : ℕ) → k < end → S.nb it.borrow-index-2.new k ≡ S.valid_row {row_c_args} =
        λ k hk.
        elim (nat_split k off) [ inl hlt ↦
            let kw : k / 16 < woff = subst (λ z. k / 16 < z) (sym it.woff.is) (div16_lt k off off_m16 hlt) in
            ap (λ xs. S.nb xs k) new_outv_eq
            ∙ ap (λ w. test_bit w (k % 16)) (get_or_splice_lo it.loop-off.outv it.{outv_idx_name}.result.new woff wend (k / 16) 0 kw (omega it.wend.is) wend_le)
            ∙ inv.5 k hlt
        | inr hge ↦
            let j = k - off in
            let hj : j < length it.{b_out}.new = omega (hge, hk, lp_out) in
            let hj_off : off + j ≡ k = omega hge in
            let kw_ge : woff ≤ k / 16 =
                let h1 = div-add-mod' off 16 in
                let h2 = div-add-mod' k 16 in
                omega (h1, h2, off_m16, hge, it.woff.is, mod-lt k {{m = 16}} omega) in
            let kw_lt : k / 16 < wend =
                let h1 = div-add-mod' end 16 in
                let h2 = div-add-mod' k 16 in
                omega (h1, h2, end_m16, hk, it.wend.is, it.woff.is, it.wlen.is, it.end.is, off_m16, div-add-mod' off 16, div-add-mod' len 16, mod-lt len {{m = 16}} omega, mod-lt k {{m = 16}} omega) in
            let wd_lt : woff + j / 16 < wend =
                let hdm = div-add-mod' (off + j) 16 in
                let hdm_o = div-add-mod' off 16 in
                let hdm_e = div-add-mod' end 16 in
                let hds = div16_shift off j off_m16 in
                omega (hdm, hdm_o, hdm_e, hds, off_m16, end_m16, it.woff.is, it.wlen.is, it.wend.is, it.end.is, hge, hk, mod-lt (off + j) {{m = 16}} omega) in
            let wd_eq : woff + j / 16 ≡ k / 16 =
                ap (λ z. z + j / 16) it.woff.is ∙ sym (div16_shift off j off_m16) ∙ ap (λ z. z / 16) hj_off in
            let kw_sub : k / 16 - woff ≡ j / 16 = omega wd_eq in
            let md_eq : j % 16 ≡ k % 16 =
                sym (mod16_shift off j off_m16) ∙ ap (λ z. z % 16) hj_off in
{h_c_lets}
{h_v_lets}
            ap (λ xs. S.nb xs k) new_outv_eq
            ∙ ap (λ w. test_bit w (k % 16)) (get_or_splice_mid it.loop-off.outv it.{outv_idx_name}.result.new woff wend (k / 16) 0 kw_ge kw_lt wend_le (ap length it.{ev_outv} ∙ lp_outv) ∙ ap (λ z. get_or it.{outv_idx_name}.result.new z 0) kw_sub ∙ ap (λ xs. get_or xs (j / 16) 0) it.{ev_outv})
            ∙ ap (test_bit (get_or it.{b_outv}.new (j / 16) 0)) (sym md_eq)
            ∙ chunk_post.1 j hj
            ∙ (λ i. S.valid_row {row_i_args}) ] in
    (end_le_n, end_m16, it.borrow-index.length ∙ lo_out, omega (it.borrow-index-2.length, lo_outv), row_ok, val_ok)

pub case_batch-returns {{𝓁}} : case_batch-returns-goal {{𝓁}}
unfolding S.case_batch_post
case_batch-returns it =
    let inv = it.loop-off.invariant in
    let h_off : length it.args.out.new ≤ it.loop-off.off =
        omega (it.loop-off-test.is, it.len-n.ensures.value, it.ranges.out-last_length) in
    ( λ k hk. ap (λ xs. S.lane xs k) it.end-out ∙ inv.4 k (omega (hk, h_off))
    , λ k hk. ap (λ xs. S.nb xs k) it.end-outv ∙ inv.5 k (omega (hk, h_off))
    )
"""
    (out_dir / "proofs.antt").write_text(proofs_antt)
    return out_dir


def prove_crate(
    crate_name: str,
    crate_dir: Path,
    dep_dirs: dict[str, Path],
    is_lib: bool = False,
    verdict: bool = True,
    all_transitive_deps: dict[str, Path] | None = None,
    threads: int = 4,
) -> dict:
    """Prove a kernel or sub-kernel crate and (if not is_lib and verdict) run rattle verdict."""
    R = tool.R
    th = str(max(1, threads))
    uniq_deps = sorted(dep_dirs.items())
    IF = list(tool.IF) + sum([["--interface", d / f"{n}.rti"] for n, d in uniq_deps], [])
    CIF = ["--codegen-interface", tool.L("core", "rtc"), "--codegen-interface", tool.L("std", "rtc")] + sum(
        [["--codegen-interface", d / f"{n}.rtc"] for n, d in uniq_deps], []
    )
    CON = list(tool.CON) + sum([["--contracts", d / f"{n}.contracts"] for n, d in uniq_deps], [])
    lib_crates = ",".join(tool.LIBRARY_CRATES)
    root_rt = crate_dir / ("src/lib.rt" if is_lib else "src/main.rt")

    res = {"crate_name": crate_name, "ok": False, "steps": {}, "peak_rss_mb": 0.0, "total_sec": 0.0}

    def do_step(sname, cmd):
        rc, log, wall, rss_kb = PC.run_timed(cmd)
        (crate_dir / f"{sname}.log").write_text(log)
        rss_mb = round(rss_kb / 1024.0, 1)
        res["steps"][sname] = {"rc": rc, "sec": wall, "rss_mb": rss_mb}
        res["peak_rss_mb"] = max(res["peak_rss_mb"], rss_mb)
        res["total_sec"] = round(res["total_sec"] + wall, 3)
        if rc != 0:
            res["failed_step"] = sname
            res["error"] = log[:2500]
            return False
        return True

    if is_lib:
        if not do_step("interface", [R, "interface", "--crate-name", crate_name,
                                     "--output", crate_dir / f"{crate_name}.rti",
                                     "--codegen-output", crate_dir / f"{crate_name}.rtc",
                                     *IF, *CIF, "--untracked", root_rt]):
            return res

    if not do_step("contracts", [R, "contracts", "--crate-name", crate_name, "--library-crates", lib_crates,
                                 "--output", crate_dir / f"{crate_name}.contracts", "--threads", th,
                                 *tool.logic(True, False), *IF, *CON,
                                 "--antt", f"Lib.antt={crate_dir}/specs.antt", "--untracked", root_rt]):
        return res

    if is_lib:
        if not do_step("theorem", [R, "theorem", "--crate-name", crate_name,
                                   "--output", crate_dir / f"{crate_name}.untyped-theorem", "--threads", th,
                                   *tool.logic(True, False), *IF, "--processor", tool.PROC, *CON,
                                   "--contracts", crate_dir / f"{crate_name}.contracts",
                                   "--antt", f"Lib.antt={crate_dir}/proofs.antt",
                                   "--antt", f"Invariants.antt={crate_dir}/invariants.antt", "--untracked", root_rt]):
            return res
        if not do_step("typing", [R, "typing", "--crate-name", crate_name,
                                  "--output", crate_dir / f"{crate_name}.theorem", "--threads", th,
                                  *tool.logic(True, False), *CON,
                                  "--contracts", crate_dir / f"{crate_name}.contracts",
                                  crate_dir / f"{crate_name}.untyped-theorem"]):
            return res
        if not do_step("bodies", [R, "bodies", "--crate-name", crate_name, "--threads", "1",
                                  "--output", crate_dir / f"{crate_name}.bodies", *IF, *CIF,
                                  "--export-output", crate_dir / f"{crate_name}.rtg", root_rt]):
            return res
        (crate_dir / f"{crate_name}.untyped-theorem").unlink(missing_ok=True)
        (crate_dir / f"{crate_name}.rtg").unlink(missing_ok=True)
        res["ok"] = True
        return res
    else:
        if not do_step("theorem", [R, "theorem", "--crate-name", crate_name,
                                   "--output", crate_dir / f"{crate_name}.theorem", "--threads", th,
                                   *tool.logic(True, False), *IF, "--processor", tool.PROC, *CON,
                                   "--antt", f"Lib.antt={crate_dir}/proofs.antt",
                                   "--antt", f"Invariants.antt={crate_dir}/invariants.antt",
                                   "--spec", f"Lib.antt={crate_dir}/specs.antt", "--untracked", root_rt]):
            return res
        if verdict:
            if not do_step("bodies", [R, "bodies", "--crate-name", crate_name, "--threads", "1",
                                      "--output", crate_dir / f"{crate_name}.bodies", *IF, *CIF,
                                      "--export-output", crate_dir / f"{crate_name}.rtg", root_rt]):
                return res
            trans = sorted((all_transitive_deps or dep_dirs).items())
            vcmd = [R, "verdict", "--crate-name", crate_name, "--output", crate_dir / crate_name,
                    "--threads", th, *tool.logic(True, True), "-O3", "--processor", tool.PROC]
            for n in tool.LIBRARY_CRATES:
                vcmd += ["--bodies", tool.L(n, "rtb")]
            for n, d in trans:
                vcmd += ["--bodies", d / f"{n}.bodies"]
            vcmd += ["--bodies", crate_dir / f"{crate_name}.bodies"]
            for n in tool.LIBRARY_CRATES:
                vcmd += [tool.L(n, "theorem")]
            for n, d in trans:
                vcmd += [d / f"{n}.theorem"]
            vcmd += [crate_dir / f"{crate_name}.theorem"]
            if not do_step("verdict", vcmd):
                return res
            elf = crate_dir / crate_name
            elf.chmod(0o755)
            rc, log, wall, _ = PC.run_timed([elf])
            res["run_rc"] = rc
            if rc != 0:
                res["failed_step"] = "run"
                res["error"] = log[:1000]
                return res
            (crate_dir / f"{crate_name}.rtg").unlink(missing_ok=True)
        res["ok"] = True
        return res


def group_stages_hierarchically(
    whole_expr,
    stages: list[dict],
    fanout: int = 16,
    k_sub_max: int = 12,
):
    """Group a flat topological stage list into single-output sub-kernels of <= fanout stages."""
    if len(stages) <= fanout:
        return None

    N.NCOL = N.gen.NCOL = 4
    N.SHIFT = 0
    whole_order, whole_index = N.gen.dag_nodes(whole_expr)

    wi_to_sidx = {st["whole_node_idx"]: i for i, st in enumerate(stages)}
    consumers = {i: set() for i in range(len(stages))}
    producers = {i: set() for i in range(len(stages))}
    for i, st in enumerate(stages):
        for p, prod_wi in st["port_prod_idx"].items():
            pi = wi_to_sidx[prod_wi]
            consumers[pi].add(i)
            producers[i].add(pi)

    assigned = {}
    groups = []

    def ext_inputs_of(g_set):
        ext_orig = set()
        ext_up = set()
        for idx in g_set:
            st = stages[idx]
            for p in range(st["K"]):
                if p in st["port_prod_idx"]:
                    pi = wi_to_sidx[st["port_prod_idx"][p]]
                    if pi not in g_set:
                        ext_up.add(pi)
                else:
                    ext_orig.add(st["srcs"][p])
        return ext_orig, ext_up

    for e in range(len(stages) - 1, -1, -1):
        if e in assigned:
            continue
        g = {e}
        changed = True
        while changed and len(g) < fanout:
            changed = False
            cands = sorted(
                {pi for idx in g for pi in producers[idx] if pi not in g and pi not in assigned and consumers[pi].issubset(g)},
                reverse=True,
            )
            for pi in cands:
                if len(g) >= fanout:
                    break
                cand_g = g | {pi}
                eo, eu = ext_inputs_of(cand_g)
                if len(eo) + len(eu) <= k_sub_max:
                    g = cand_g
                    changed = True
                    break
        gid = len(groups)
        for idx in g:
            assigned[idx] = gid
        groups.append(sorted(g))

    groups.sort(key=lambda g: g[-1])
    if len(groups) >= len(stages):
        return None

    exit_sidx_to_sub = {g[-1]: sub_i for sub_i, g in enumerate(groups)}
    sub_specs = []

    for sub_i, g in enumerate(groups):
        g_set = set(g)
        exit_st = stages[g[-1]]
        exit_w = whole_order[exit_st["whole_node_idx"] - 1]
        eo, eu = ext_inputs_of(g_set)
        eu_sorted = sorted(eu)
        K_sub = max(4, len(eo) + len(eu_sorted))

        sub_port_of_orig = {}
        used_p = set()
        for c in sorted(eo):
            sub_port_of_orig[c] = c
            used_p.add(c)
        free_p = [p for p in range(K_sub) if p not in used_p]
        sub_port_of_up = {}
        def _struct_key(node, memo={}):
            nid = id(node)
            if nid in memo:
                return memo[nid]
            k = node[0]
            if k == "col": res = ("col", node[1])
            elif k == "const": res = ("const", node[1])
            elif k in ("add", "sub", "mul"): res = (k, _struct_key(node[1], memo), _struct_key(node[2], memo))
            elif k == "if": res = ("if", tuple(node[1]), _struct_key(node[2], memo), _struct_key(node[3], memo))
            else: raise ValueError(k)
            memo[nid] = res
            return res

        up_wi_to_port = {}
        up_key_to_port = {}
        _sk_memo = {}
        for pi in eu_sorted:
            p = free_p.pop(0)
            sub_port_of_up[pi] = p
            pwi = stages[pi]["whole_node_idx"]
            up_wi_to_port[pwi] = p
            up_key_to_port[_struct_key(whole_order[pwi - 1], _sk_memo)] = p

        def build_w_sub(w):
            wi = whole_index[id(w)]
            if wi in up_wi_to_port:
                return ["col", up_wi_to_port[wi]]
            sk = _struct_key(w, _sk_memo)
            if sk in up_key_to_port:
                up_wi_to_port[wi] = up_key_to_port[sk]
                return ["col", up_key_to_port[sk]]
            k = w[0]
            if k == "col":
                return ["col", sub_port_of_orig[w[1]]]
            if k == "const":
                return ["const", w[1]]
            if k in ("add", "sub", "mul"):
                return [k, build_w_sub(w[1]), build_w_sub(w[2])]
            if k == "if":
                op, col, imm = w[1]
                return ["if", [op, sub_port_of_orig[col], imm], build_w_sub(w[2]), build_w_sub(w[3])]
            raise ValueError(k)

        W_sub = build_w_sub(exit_w)
        N.NCOL = N.gen.NCOL = K_sub
        sub_order, sub_index = N.gen.dag_nodes(W_sub)
        w_to_sub_idx = {}
        stack = [(exit_w, W_sub)]
        while stack:
            wn, sn = stack.pop()
            w_to_sub_idx[whole_index[id(wn)]] = sub_index[id(sn)]
            if whole_index[id(wn)] in up_wi_to_port:
                continue
            k = wn[0]
            if k in ("add", "sub", "mul"):
                stack.append((wn[1], sn[1])); stack.append((wn[2], sn[2]))
            elif k == "if":
                stack.append((wn[2], sn[2])); stack.append((wn[3], sn[3]))

        local_last_use = {}
        for li, s_idx in enumerate(g):
            st = stages[s_idx]
            for p, prod_wi in st["port_prod_idx"].items():
                pi = wi_to_sidx[prod_wi]
                if pi in g_set:
                    local_last_use[pi] = li

        pi_to_local_slot = {}
        local_free = []
        next_lslot = K_sub
        local_stages = []
        for li, s_idx in enumerate(g):
            st = stages[s_idx]
            new_srcs = []
            new_port_prod = {}
            for p in range(st["K"]):
                if p in st["port_prod_idx"]:
                    prod_wi = st["port_prod_idx"][p]
                    pi = wi_to_sidx[prod_wi]
                    if pi in g_set:
                        new_srcs.append(pi_to_local_slot[pi])
                        new_port_prod[p] = w_to_sub_idx[prod_wi]
                    else:
                        new_srcs.append(sub_port_of_up[pi])
                else:
                    new_srcs.append(sub_port_of_orig[st["srcs"][p]])

            if li == len(g) - 1:
                ldst = -1
            else:
                if local_free:
                    local_free.sort()
                    ldst = local_free.pop(0)
                else:
                    ldst = next_lslot
                    next_lslot += 1
                pi_to_local_slot[s_idx] = ldst

            for p, prod_wi in st["port_prod_idx"].items():
                pi = wi_to_sidx[prod_wi]
                if pi in g_set and local_last_use.get(pi, -1) == li:
                    sl = pi_to_local_slot[pi]
                    if sl != ldst and sl not in local_free:
                        local_free.append(sl)

            local_stages.append({
                "name": f"lst{li:03d}",
                "crate_name": st["crate_name"],
                "expr": st["expr"],
                "K": st["K"],
                "srcs": tuple(new_srcs),
                "dst": ldst,
                "whole_node_idx": w_to_sub_idx[st["whole_node_idx"]],
                "port_prod_idx": new_port_prod,
            })

        sub_specs.append({
            "sub_idx": sub_i,
            "K_sub": K_sub,
            "W_sub": W_sub,
            "local_stages": local_stages,
            "orig_cols": sorted(eo),
            "up_exits": eu_sorted,
            "sub_port_of_orig": sub_port_of_orig,
            "sub_port_of_up": sub_port_of_up,
            "exit_whole_idx": exit_st["whole_node_idx"],
            "n_local_stages": len(local_stages),
        })

    top_last_use = {}
    for sub_i, sp in enumerate(sub_specs):
        for pi in sp["up_exits"]:
            up_sub = exit_sidx_to_sub[pi]
            top_last_use[up_sub] = sub_i

    sub_to_top_slot = {}
    top_free = []
    next_tslot = 4
    top_stages = []
    for sub_i, sp in enumerate(sub_specs):
        K_sub = sp["K_sub"]
        srcs = [0] * K_sub
        port_prod_idx = {}
        for c, p in sp["sub_port_of_orig"].items():
            srcs[p] = c
        for pi, p in sp["sub_port_of_up"].items():
            up_sub = exit_sidx_to_sub[pi]
            srcs[p] = sub_to_top_slot[up_sub]
            port_prod_idx[p] = stages[pi]["whole_node_idx"]

        if sub_i == len(sub_specs) - 1:
            tdst = -1
        else:
            if top_free:
                top_free.sort()
                tdst = top_free.pop(0)
            else:
                tdst = next_tslot
                next_tslot += 1
            sub_to_top_slot[sub_i] = tdst

        for pi in sp["up_exits"]:
            up_sub = exit_sidx_to_sub[pi]
            if top_last_use.get(up_sub, -1) == sub_i:
                sl = sub_to_top_slot[up_sub]
                if sl != tdst and sl not in top_free:
                    top_free.append(sl)

        tc = PC.get_toolchain_hashes()
        sub_hash = PC.sha256_bytes(json.dumps({
            "W_sub": sp["W_sub"],
            "K_sub": K_sub,
            "children": [(ls["crate_name"], ls["srcs"], ls["dst"]) for ls in sp["local_stages"]],
            "tc": tc,
        }, separators=(",", ":"), sort_keys=True).encode("utf-8"))[:12]
        cname = f"sub_{sub_hash}"
        sp["crate_name"] = cname

        top_stages.append({
            "name": f"top{sub_i:03d}",
            "crate_name": cname,
            "expr": sp["W_sub"],
            "K": K_sub,
            "srcs": tuple(srcs),
            "dst": tdst,
            "whole_node_idx": sp["exit_whole_idx"],
            "port_prod_idx": port_prod_idx,
        })

    return {"sub_specs": sub_specs, "top_stages": top_stages, "n_top_slots": next_tslot - 4}
