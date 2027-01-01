#!/usr/bin/env python3
"""General automatic expression DAG splitter for CASE/IF-heavy expressions.

Partitions any expression DAG over 4 columns into a topological DAG of bounded stages,
each using <= 4 inputs (reusing the exact unmodified 4-input opt_tail ABI), compiling
under fix_ab (<= 6 GPRs / <= 32 ZMMs), and staying within MAX_STAGE_STEPS.

Prior art:
- Sethi & Ullman (JACM 1970): expression tree scheduling
- Belady (IBM SJ 1966) / Chaitin (PLDI 1982): live-range buffer slot reuse
- Vectorwise (Boncz et al., CIDR 2005) / DuckDB (SIGMOD 2019): staged mini-batch execution
"""
import copy
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
for p in (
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

import emit_nullable as N
import improved_opt as IO

MAX_STAGE_STEPS = 250
MAX_MONO_STEPS = 400
SHARE_MIN_OPS = 3


def expr_key(e):
    k = e[0]
    if k == "col":
        return ("col", e[1])
    if k == "const":
        return ("const", e[1])
    if k in ("add", "sub", "mul"):
        return (k, expr_key(e[1]), expr_key(e[2]))
    if k == "if":
        return ("if", tuple(e[1]), expr_key(e[2]), expr_key(e[3]))
    raise ValueError(f"Unknown node kind: {k}")


def count_ops(e):
    k = e[0]
    if k in ("col", "const", "vbuf"):
        return 0
    if k in ("add", "sub", "mul"):
        return 1 + count_ops(e[1]) + count_ops(e[2])
    if k == "if":
        return 1 + count_ops(e[2]) + count_ops(e[3])
    raise ValueError(f"Unknown node kind: {k}")


def collect_ext_inputs(e, orig_cols, vbufs):
    k = e[0]
    if k == "col":
        orig_cols.add(e[1])
    elif k == "vbuf":
        vbufs.add(e[1])
    elif k in ("add", "sub", "mul"):
        collect_ext_inputs(e[1], orig_cols, vbufs)
        collect_ext_inputs(e[2], orig_cols, vbufs)
    elif k == "if":
        orig_cols.add(e[1][1])
        collect_ext_inputs(e[2], orig_cols, vbufs)
        collect_ext_inputs(e[3], orig_cols, vbufs)


def materialize_stage_expr(res_expr, vbuf_to_slot):
    """Rewrite a residual expression (with ['vbuf', vid, w_occ]) into a 4-input stage expr + srcs."""
    orig_cols = set()
    vbufs = set()
    collect_ext_inputs(res_expr, orig_cols, vbufs)
    ext = sorted(orig_cols) + sorted(vbufs)
    if len(ext) > 4:
        return None, None, None
    port_of = {}
    srcs = [0, 0, 0, 0]
    used_ports = set()
    for c in sorted(orig_cols):
        port_of[("col", c)] = c
        srcs[c] = c
        used_ports.add(c)
    free_ports = [p for p in range(4) if p not in used_ports]
    vbuf_ports = {}
    for vid in sorted(vbufs):
        p = free_ports.pop(0)
        port_of[("vbuf", vid)] = p
        srcs[p] = vbuf_to_slot[vid]
        vbuf_ports[p] = vid

    def rewrite(e):
        k = e[0]
        if k == "col":
            return ["col", port_of[("col", e[1])]]
        if k == "const":
            return ["const", e[1]]
        if k == "vbuf":
            return ["col", port_of[("vbuf", e[1])]]
        if k in ("add", "sub", "mul"):
            return [k, rewrite(e[1]), rewrite(e[2])]
        if k == "if":
            op, col, imm = e[1]
            return ["if", [op, port_of[("col", col)], imm], rewrite(e[2]), rewrite(e[3])]
        raise ValueError(k)

    return rewrite(res_expr), tuple(srcs), vbuf_ports


def try_compile_stage(st_expr, max_steps=MAX_STAGE_STEPS):
    """Return compiled ImprovedOptC if st_expr compiles under fix_ab within max_steps, else None."""
    try:
        comp = IO.recover_improved(st_expr, fix_a=True, fix_b=True)
    except Exception:
        return None
    if len(comp.steps) > max_steps:
        return None
    return comp


def try_monolithic(whole_expr, max_steps=MAX_MONO_STEPS):
    """Check if whole_expr already compiles monolithically with fix_ab within max_steps."""
    return try_compile_stage(whole_expr, max_steps=max_steps)


def split_expression_dag(
    whole_expr,
    max_stage_steps=MAX_STAGE_STEPS,
    share_subexprs=True,
    share_min_ops=SHARE_MIN_OPS,
    reuse_slots=True,
):
    """Partition whole_expr into a topological DAG of provable 4-input stages."""
    N.NCOL = N.gen.NCOL = 4
    N.SHIFT = 0
    whole_order, whole_index = N.gen.dag_nodes(whole_expr)
    whole_sval = N.Validity(whole_expr)

    node_key = {}
    node_ops = {}
    key_counts = {}
    for w in whole_order:
        k = w[0]
        if k == "col":
            ck = ("col", w[1])
            ops = 0
        elif k == "const":
            ck = ("const", w[1])
            ops = 0
        elif k in ("add", "sub", "mul"):
            ck = (k, node_key[id(w[1])], node_key[id(w[2])])
            ops = 1 + node_ops[id(w[1])] + node_ops[id(w[2])]
        elif k == "if":
            ck = ("if", tuple(w[1]), node_key[id(w[2])], node_key[id(w[3])])
            ops = 1 + node_ops[id(w[2])] + node_ops[id(w[3])]
        else:
            raise ValueError(k)
        node_key[id(w)] = ck
        node_ops[id(w)] = ops
        key_counts[ck] = key_counts.get(ck, 0) + 1

    # Identify shared non-trivial subtrees (if enabled)
    shared_keys = set()
    if share_subexprs:
        for w in whole_order:
            ck = node_key[id(w)]
            if (
                key_counts[ck] >= 2
                and node_ops[id(w)] >= share_min_ops
                and whole_sval.memo[id(w)] is not None
            ):
                shared_keys.add(ck)

    raw_stages = []
    next_vid = 4
    shared_vid = {}
    vid_to_whole_idx = {}

    def check_feasible(res_expr):
        oc, vb = set(), set()
        collect_ext_inputs(res_expr, oc, vb)
        if len(oc) + len(vb) > 4:
            return None
        dummy_map = {vid: vid for vid in vb}
        st_expr, _, _ = materialize_stage_expr(res_expr, dummy_map)
        if st_expr is None:
            return None
        return try_compile_stage(st_expr, max_steps=max_stage_steps)

    def emit_vbuf_stage(res_expr, w_node):
        nonlocal next_vid
        vid = next_vid
        next_vid += 1
        comp = check_feasible(res_expr)
        assert comp is not None, f"Invariant violated at node {whole_index[id(w_node)]}"
        raw_stages.append({
            "res_expr": res_expr,
            "dst_vid": vid,
            "whole_node": w_node,
            "whole_node_idx": whole_index[id(w_node)],
            "n_ops": count_ops(res_expr),
            "steps": len(comp.steps),
            "is_if_root": w_node[0] == "if",
        })
        vid_to_whole_idx[vid] = whole_index[id(w_node)]
        return vid

    def is_cuttable(res_expr, child_w):
        if res_expr[0] in ("col", "const", "vbuf"):
            return False
        if whole_sval.memo[id(child_w)] is None:
            return False
        return True

    def cut_priority(res_expr, child_w):
        oc, vb = set(), set()
        collect_ext_inputs(res_expr, oc, vb)
        return (
            1 if child_w[0] == "if" else 0,
            len(oc) + len(vb),
            count_ops(res_expr),
        )

    def contains_shared(w):
        if not shared_keys:
            return False
        if node_key[id(w)] in shared_keys:
            return True
        if w[0] in ("add", "sub", "mul"):
            return contains_shared(w[1]) or contains_shared(w[2])
        if w[0] == "if":
            return contains_shared(w[2]) or contains_shared(w[3])
        return False

    def partition(w):
        ck = node_key[id(w)]
        if share_subexprs and ck in shared_vid:
            return ["vbuf", shared_vid[ck], whole_index[id(w)]]

        k = w[0]
        if k == "col":
            return ["col", w[1]]
        if k == "const":
            return ["const", w[1]]

        # Top-down short-circuit: if whole subtree compiles cleanly and has no shared subtrees to hoist
        if node_ops[id(w)] <= 300 and not (share_subexprs and contains_shared(w)):
            c = try_compile_stage(w, max_steps=max_stage_steps)
            if c is not None:
                return copy.deepcopy(w)

        if k in ("add", "sub", "mul"):
            r_l = partition(w[1])
            r_r = partition(w[2])
            cand = [k, r_l, r_r]
            if check_feasible(cand) is None:
                children = [(0, r_l, w[1]), (1, r_r, w[2])]
                cuttables = [ch for ch in children if is_cuttable(ch[1], ch[2])]
                cuttables.sort(key=lambda ch: cut_priority(ch[1], ch[2]), reverse=True)
                res_pair = [r_l, r_r]
                for idx_c, r_c, w_c in cuttables:
                    vid = emit_vbuf_stage(r_c, w_c)
                    res_pair[idx_c] = ["vbuf", vid, whole_index[id(w_c)]]
                    cand = [k, res_pair[0], res_pair[1]]
                    if check_feasible(cand) is not None:
                        break
                assert check_feasible(cand) is not None
        elif k == "if":
            r_t = partition(w[2])
            r_f = partition(w[3])
            cand = ["if", list(w[1]), r_t, r_f]
            if check_feasible(cand) is None:
                children = [(0, r_t, w[2]), (1, r_f, w[3])]
                cuttables = [ch for ch in children if is_cuttable(ch[1], ch[2])]
                cuttables.sort(key=lambda ch: cut_priority(ch[1], ch[2]), reverse=True)
                res_pair = [r_t, r_f]
                for idx_c, r_c, w_c in cuttables:
                    vid = emit_vbuf_stage(r_c, w_c)
                    res_pair[idx_c] = ["vbuf", vid, whole_index[id(w_c)]]
                    cand = ["if", list(w[1]), res_pair[0], res_pair[1]]
                    if check_feasible(cand) is not None:
                        break
                assert check_feasible(cand) is not None
        else:
            raise ValueError(k)

        if share_subexprs and ck in shared_keys and id(w) != id(whole_expr):
            if ck not in shared_vid and is_cuttable(cand, w):
                vid = emit_vbuf_stage(cand, w)
                shared_vid[ck] = vid
                return ["vbuf", vid, whole_index[id(w)]]

        return cand

    root_res = partition(whole_expr)
    comp_root = check_feasible(root_res)
    assert comp_root is not None
    raw_stages.append({
        "res_expr": root_res,
        "dst_vid": -1,
        "whole_node": whole_expr,
        "whole_node_idx": whole_index[id(whole_expr)],
        "n_ops": count_ops(root_res),
        "steps": len(comp_root.steps),
        "is_if_root": whole_expr[0] == "if",
    })

    # Liveness analysis & slot reuse (free dead slots AFTER assigning dst_slot so dst never aliases srcs)
    vbuf_uses = {}
    for s_idx, rs in enumerate(raw_stages):
        oc, vb = set(), set()
        collect_ext_inputs(rs["res_expr"], oc, vb)
        rs["used_vids"] = vb
        for vid in vb:
            vbuf_uses[vid] = s_idx

    vid_to_slot = {}
    live_slots = set()
    max_slot = 3
    for s_idx, rs in enumerate(raw_stages):
        dst_vid = rs["dst_vid"]
        if dst_vid >= 4:
            if reuse_slots:
                sl = 4
                while sl in live_slots:
                    sl += 1
            else:
                sl = max_slot + 1
            vid_to_slot[dst_vid] = sl
            live_slots.add(sl)
            if sl > max_slot:
                max_slot = sl
        for vid in rs["used_vids"]:
            if vbuf_uses.get(vid) == s_idx:
                live_slots.discard(vid_to_slot[vid])

    stages = []
    for s_idx, rs in enumerate(raw_stages):
        st_expr, srcs, vbuf_ports = materialize_stage_expr(rs["res_expr"], vid_to_slot)
        assert st_expr is not None
        dst_slot = -1 if rs["dst_vid"] < 0 else vid_to_slot[rs["dst_vid"]]
        port_prod_idx = {p: vid_to_whole_idx[vid] for p, vid in vbuf_ports.items()}
        stages.append({
            "name": f"st{s_idx:03d}",
            "expr": st_expr,
            "srcs": srcs,
            "dst": dst_slot,
            "n_ops": rs["n_ops"],
            "steps": rs["steps"],
            "whole_node_idx": rs["whole_node_idx"],
            "port_prod_idx": port_prod_idx,
            "is_if_root": rs["is_if_root"],
        })

    return {
        "stages": stages,
        "n_stages": len(stages),
        "n_vbufs": next_vid - 4,
        "n_slots": max(0, max_slot - 3),
        "max_stage_steps": max(s["steps"] for s in stages),
        "total_steps": sum(s["steps"] for s in stages),
    }
