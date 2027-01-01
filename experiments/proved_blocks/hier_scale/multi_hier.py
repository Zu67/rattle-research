#!/usr/bin/env python3
"""Study 2: Recursive multi-level hierarchical composition for scaling past 20k nodes.

Key additions over 2-level hierarchical_compose.py:
  1. Memoized build_w_sub so shared DAG nodes remain shared in sub-kernel specs.
  2. Recursive multi-level grouping (L1 -> L2 -> ... -> Ld) until top_stages <= fanout.
  3. Bounded per-lemma proof emission: when a child sub-kernel exceeds `split_threshold` (default 3000) DAG nodes,
     emit per-node 1-line congruence lemmas (st{s}_e_{ui} / st{s}_ve_{ui}) instead of
     inlining thousands of let-bindings into a single st{s}_row / st{s}_val lemma,
     keeping every AnTT task well under Rattle's default 50M-step limit.
  4. Verified manifest/SHA-256 caching at every hierarchy level.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.setrecursionlimit(200000)

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (
    HERE,
    PB / "scalable_pipeline",
    PB / "case_split",
    PB / "staged_composition",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import partitioner as P
import proof_cache as PC
import hierarchical_compose as HC
import pipeline as PIPE

Z_OP = {"add": "+ℤ", "sub": "-ℤ", "mul": "*ℤ"}
_ORIG_EMIT_WIDE_STAGE_LEMMAS = HC._emit_wide_stage_lemmas


# Child-lemma emitter that keeps shared DAG nodes shared, as in the hierarchical scaling
# study. scalable_pipeline/hierarchical_compose.py later unshares st["expr"] via a JSON
# round-trip to fix single-stage CSE cases; with that change the child-lemma numbering of
# shared sub-kernels drifts from the child crate specs (e.g. "C0.e_457 is not a definition").
# The recursive composer therefore uses this shared-node emitter for children at or below
# split_threshold. The emitted text is otherwise identical.
def _emit_wide_stage_lemmas_shared(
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
    st_expr = st["expr"]
    srcs = st["srcs"]
    port_prod_idx = st["port_prod_idx"]
    w_root = whole_order[st["whole_node_idx"] - 1]
    w_root_i = whole_index[id(w_root)]

    N.NCOL = N.gen.NCOL = K_in
    st_sval = N.Validity(st_expr)
    st_order, st_index, st_to_whole = HC._align_stage_to_whole(st_expr, srcs, w_root, K_in)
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
            u_set = HC._collect_subtree_e_unfolds(w_prod, whole_index) | HC._collect_subtree_e_unfolds(w, whole_index)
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
                wl = HC._emit_wrap32_lemma(w, whole_index, K_out, emitted_wrap_ids)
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
            u_set = HC._collect_subtree_ve_unfolds(w_prod, whole_index, whole_sval) | HC._collect_subtree_ve_unfolds(w, whole_index, whole_sval)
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





def _struct_key(node, memo: dict):
    nid = id(node)
    if nid in memo:
        return memo[nid]
    k = node[0]
    if k == "col":
        res = ("col", node[1])
    elif k == "const":
        res = ("const", node[1])
    elif k in ("add", "sub", "mul"):
        res = (k, _struct_key(node[1], memo), _struct_key(node[2], memo))
    elif k == "if":
        res = ("if", tuple(node[1]), _struct_key(node[2], memo), _struct_key(node[3], memo))
    else:
        raise ValueError(k)
    memo[nid] = res
    return res


def group_stages_one_level(
    whole_expr,
    stages: list[dict],
    fanout: int = 16,
    k_sub_max: int = 12,
    level_tag: str = "l1",
) -> dict | None:
    """Group a flat list of stages (or lower-level sub-kernels) into one higher hierarchy level.

    Same contract as HC.group_stages_hierarchically, with memoized build_w_sub to preserve DAG sharing.
    """
    n_st = len(stages)
    if n_st <= fanout:
        return None

    N.NCOL = N.gen.NCOL = 4
    whole_order, whole_index = N.gen.dag_nodes(whole_expr)
    slot_last_writer = {}
    port_prod_sidx = [{} for _ in range(n_st)]
    preds = [[] for _ in range(n_st)]
    succs = [[] for _ in range(n_st)]
    for i, st in enumerate(stages):
        for p, prod_wi in st["port_prod_idx"].items():
            src_slot = st["srcs"][p]
            pi = slot_last_writer[src_slot]
            port_prod_sidx[i][p] = pi
            if pi not in preds[i]:
                preds[i].append(pi)
            if i not in succs[pi]:
                succs[pi].append(i)
        if st["dst"] >= 4:
            slot_last_writer[st["dst"]] = i

    def _ext_inputs(g_list):
        g_set = set(g_list)
        ext_orig = set()
        ext_up = set()
        for s_idx in g_list:
            st = stages[s_idx]
            for p in range(st["K"]):
                if p in st["port_prod_idx"]:
                    pi = port_prod_sidx[s_idx][p]
                    if pi not in g_set:
                        ext_up.add(pi)
                else:
                    ext_orig.add(st["srcs"][p])
        return ext_orig, ext_up

    def _is_valid_group(g_list):
        if len(g_list) > fanout:
            return False
        g_set = set(g_list)
        exits = [i for i in g_list if i == n_st - 1 or any(j not in g_set for j in succs[i])]
        if len(exits) != 1 or exits[0] != g_list[-1]:
            return False
        eo, eu = _ext_inputs(g_list)
        internal_wis = {stages[i]["whole_node_idx"] for i in g_list}
        if any(stages[pi]["whole_node_idx"] in internal_wis for pi in eu):
            return False
        return len(eo) + len(eu) <= k_sub_max

    groups = []
    idx = 0
    while idx < n_st:
        best_end = idx
        cur = [idx]
        for end in range(idx + 1, min(n_st, idx + fanout)):
            cur.append(end)
            if _is_valid_group(cur):
                best_end = end
        groups.append(list(range(idx, best_end + 1)))
        idx = best_end + 1

    if len(groups) >= n_st or len(groups) <= 1:
        return None

    exit_sidx_to_sub = {g[-1]: sub_i for sub_i, g in enumerate(groups)}
    sub_specs = []
    _sk_memo = {}

    for sub_i, g in enumerate(groups):
        g_set = set(g)
        exit_sidx = g[-1]
        exit_st = stages[exit_sidx]
        exit_w = whole_order[exit_st["whole_node_idx"] - 1]
        eo, eu = _ext_inputs(g)
        eu_sorted = sorted(eu)
        K_sub = max(4, len(eo) + len(eu_sorted))

        sub_port_of_orig = {}
        used_p = set()
        for c in sorted(eo):
            sub_port_of_orig[c] = c
            used_p.add(c)
        free_p = [p for p in range(K_sub) if p not in used_p]
        sub_port_of_up = {}
        up_wi_to_port = {}
        up_key_to_port = {}
        for pi in eu_sorted:
            p = free_p.pop(0)
            sub_port_of_up[pi] = p
            pwi = stages[pi]["whole_node_idx"]
            up_wi_to_port[pwi] = p
            up_key_to_port[_struct_key(whole_order[pwi - 1], _sk_memo)] = p

        # Memoized build_w_sub preserves DAG sharing!
        w_memo = {}

        def build_w_sub(w):
            wid = id(w)
            if wid in w_memo:
                return w_memo[wid]
            wi = whole_index[wid]
            if wi in up_wi_to_port:
                res = ["col", up_wi_to_port[wi]]
                w_memo[wid] = res
                return res
            sk = _struct_key(w, _sk_memo)
            if sk in up_key_to_port:
                up_wi_to_port[wi] = up_key_to_port[sk]
                res = ["col", up_key_to_port[sk]]
                w_memo[wid] = res
                return res
            k = w[0]
            if k == "col":
                res = ["col", sub_port_of_orig[w[1]]]
            elif k == "const":
                res = ["const", w[1]]
            elif k in ("add", "sub", "mul"):
                res = [k, build_w_sub(w[1]), build_w_sub(w[2])]
            elif k == "if":
                op, col, imm = w[1]
                res = ["if", [op, sub_port_of_orig[col], imm], build_w_sub(w[2]), build_w_sub(w[3])]
            else:
                raise ValueError(k)
            w_memo[wid] = res
            return res

        W_sub = build_w_sub(exit_w)
        N.NCOL = N.gen.NCOL = K_sub
        sub_order, sub_index = N.gen.dag_nodes(W_sub)
        w_to_sub_idx = {}
        seen_align = set()
        stack = [(exit_w, W_sub)]
        while stack:
            wn, sn = stack.pop()
            key = (id(wn), id(sn))
            if key in seen_align:
                continue
            seen_align.add(key)
            w_to_sub_idx[whole_index[id(wn)]] = sub_index[id(sn)]
            if whole_index[id(wn)] in up_wi_to_port:
                continue
            k = wn[0]
            if k in ("add", "sub", "mul"):
                stack.append((wn[1], sn[1]))
                stack.append((wn[2], sn[2]))
            elif k == "if":
                stack.append((wn[2], sn[2]))
                stack.append((wn[3], sn[3]))

        local_last_use = {}
        for li, s_idx in enumerate(g):
            st = stages[s_idx]
            for p, prod_wi in st["port_prod_idx"].items():
                pi = port_prod_sidx[s_idx][p]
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
                    pi = port_prod_sidx[s_idx][p]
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
                pi = port_prod_sidx[s_idx][p]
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
            "n_nodes": len(sub_order),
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
    tc = PC.get_toolchain_hashes()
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

        # Hash using structural key of W_sub (compact, deterministic, no DAG->tree blowup!)
        sub_hash = PC.sha256_bytes(json.dumps({
            "level": level_tag,
            "K_sub": K_sub,
            "children": [(ls["crate_name"], ls["srcs"], ls["dst"]) for ls in sp["local_stages"]],
            "tc": tc,
        }, separators=(",", ":"), sort_keys=True).encode("utf-8"))[:12]
        cname = f"{level_tag}_{sub_hash}"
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


def build_multi_level_hierarchy(
    whole_expr,
    stages: list[dict],
    fanout: int = 16,
    k_sub_max: int = 12,
    max_depth: int = 5,
) -> dict:
    """Recursively group stages into levels L1, L2, ..., Ld until len(top_stages) <= fanout."""
    levels = []
    cur = stages
    for d in range(1, max_depth + 1):
        if len(cur) <= fanout:
            break
        h = group_stages_one_level(whole_expr, cur, fanout=fanout, k_sub_max=k_sub_max, level_tag=f"l{d}")
        if h is None or len(h["top_stages"]) >= len(cur):
            break
        levels.append(h["sub_specs"])
        cur = h["top_stages"]
    return {
        "levels": levels,
        "top_stages": cur,
        "depth": len(levels),
    }


def _emit_wide_stage_lemmas_bounded(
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
    split_threshold: int = 3000,
):
    """Same as HC._emit_wide_stage_lemmas, but when len(st_order) > split_threshold, emits
    1-line top-level congruence lemmas per node instead of inlining all lets into st{s}_row/val."""
    K_in = st["K"]
    st_expr = st["expr"]
    N.NCOL = N.gen.NCOL = K_in
    st_order, _ = N.gen.dag_nodes(st_expr)
    N.NCOL = N.gen.NCOL = K_out
    if len(st_order) <= split_threshold:
        return _emit_wide_stage_lemmas_shared(
            s_idx, st, K_out, whole_expr, whole_order, whole_index, whole_sval,
            emitted_wrap_ids, emitted_eq_pairs, crate_alias,
        )

    # Large sub-kernel: emit per-node top-level lemmas so every AnTT task is O(1) steps!
    srcs = st["srcs"]
    port_prod_idx = st["port_prod_idx"]
    w_root = whole_order[st["whole_node_idx"] - 1]
    w_root_i = whole_index[id(w_root)]

    N.NCOL = N.gen.NCOL = K_in
    st_sval = N.Validity(st_expr)
    st_order, st_index, st_to_whole = HC._align_stage_to_whole(st_expr, srcs, w_root, K_in)
    N.NCOL = N.gen.NCOL = K_out

    scratch_pos = sorted(port_prod_idx.keys())
    c_args = " ".join(f"c{k}" for k in range(K_out))
    b_args = " ".join(f"b{k}" for k in range(K_out))
    w_args = f"{c_args} {b_args}"
    x_binders = "".join(f" (x{p} : ℤ)" for p in scratch_pos)
    x_names = "".join(f" x{p}" for p in scratch_pos)
    vx_binders = "".join(f" (vx{p} : Bool)" for p in scratch_pos)
    vx_names = "".join(f" vx{p}" for p in scratch_pos)

    st_c_args = " ".join(f"x{p}" if p in port_prod_idx else f"c{srcs[p]}" for p in range(K_in))
    st_b_args = " ".join(f"vx{p}" if p in port_prod_idx else f"b{srcs[p]}" for p in range(K_in))
    st_args = f"{st_c_args} {st_b_args}"

    hx_types = "".join(f" (hx{p} : x{p} ≡ S.e_{port_prod_idx[p]} {w_args})" for p in scratch_pos)
    hx_names = "".join(f" hx{p}" for p in scratch_pos)
    hvx_types = "".join(f" (hvx{p} : vx{p} ≡ S.ve_{port_prod_idx[p]} {w_args})" for p in scratch_pos)
    hvx_names = "".join(f" hvx{p}" for p in scratch_pos)

    helper_lemmas = []
    # 1. Required wrap32_e_* and eq_e_* helpers
    for u in st_order:
        if u[0] == "col" and u[1] in port_prod_idx:
            p = u[1]
            pwi = port_prod_idx[p]
            w = st_to_whole[id(u)]
            wi = whole_index[id(w)]
            if wi != pwi and ("e", pwi, wi) not in emitted_eq_pairs:
                emitted_eq_pairs.add(("e", pwi, wi))
                w_prod = whole_order[pwi - 1]
                u_set = HC._collect_subtree_e_unfolds(w_prod, whole_index) | HC._collect_subtree_e_unfolds(w, whole_index)
                helper_lemmas.append(
                    f"eq_e_{pwi}_{wi} : ({c_args} : ℤ) ({b_args} : Bool) → S.e_{pwi} {w_args} ≡ S.e_{wi} {w_args}\n"
                    f"unfolding {' '.join(sorted(u_set))}\n"
                    f"eq_e_{pwi}_{wi} {w_args} = refl\n"
                )
            if wi != pwi and whole_sval.memo[id(w)] is not None and ("ve", pwi, wi) not in emitted_eq_pairs:
                emitted_eq_pairs.add(("ve", pwi, wi))
                w_prod = whole_order[pwi - 1]
                u_set = HC._collect_subtree_ve_unfolds(w_prod, whole_index, whole_sval) | HC._collect_subtree_ve_unfolds(w, whole_index, whole_sval)
                helper_lemmas.append(
                    f"eq_ve_{pwi}_{wi} : ({c_args} : ℤ) ({b_args} : Bool) → S.ve_{pwi} {w_args} ≡ S.ve_{wi} {w_args}\n"
                    f"unfolding {' '.join(sorted(u_set))}\n"
                    f"eq_ve_{pwi}_{wi} {w_args} = refl\n"
                )
            wl = HC._emit_wrap32_lemma(w, whole_index, K_out, emitted_wrap_ids)
            if wl:
                helper_lemmas.append(wl)

    def hx_for_node(u):
        p = u[1]
        pwi = port_prod_idx[p]
        wi = whole_index[id(st_to_whole[id(u)])]
        if wi == pwi:
            return f"hx{p}"
        return f"(hx{p} ∙ eq_e_{pwi}_{wi} {w_args})"

    def hvx_for_node(u):
        p = u[1]
        pwi = port_prod_idx[p]
        wi = whole_index[id(st_to_whole[id(u)])]
        if wi == pwi:
            return f"hvx{p}"
        return f"(hvx{p} ∙ eq_ve_{pwi}_{wi} {w_args})"

    row_sig = f"({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hx_types}"
    row_call = f"{c_args}{x_names} {b_args}{vx_names}{hx_names}"
    val_sig = f"({c_args} : ℤ){x_binders} ({b_args} : Bool){vx_binders}{hvx_types}"
    val_call = f"{c_args}{x_names} {b_args}{vx_names}{hvx_names}"

    # 2. Per-node value lemmas st{s}_e_{ui}
    for u in st_order:
        ui = st_index[id(u)]
        w = st_to_whole[id(u)]
        wi = whole_index[id(w)]
        k = u[0]
        lname = f"st{s_idx}_e_{ui}"
        unfolds = [f"{crate_alias}.e_{ui}", f"S.e_{wi}"]

        def op_at_i(ch):
            if ch[0] == "col":
                p = ch[1]
                return f"({hx_for_node(ch)} i)" if p in port_prod_idx else f"c{srcs[p]}"
            if ch[0] == "const":
                return N.z(ch[1])
            return f"(st{s_idx}_e_{st_index[id(ch)]} {row_call} i)"

        if k == "col":
            p = u[1]
            if p not in port_prod_idx:
                body = "refl"
            else:
                body = f"ap (wrapped 32) {hx_for_node(u)} ∙ wrap32_e_{wi} {w_args}"
        elif k == "const":
            body = "refl"
        elif k in Z_OP:
            body = f"(λ i. wrapped 32 ({op_at_i(u[1])} {Z_OP[k]} {op_at_i(u[2])}))"
        elif k == "if":
            pt = f"(st{s_idx}_e_{st_index[id(u[2])]} {row_call} i)"
            pf = f"(st{s_idx}_e_{st_index[id(u[3])]} {row_call} i)"
            pred = N.pred_of((u[1][0], srcs[u[1][1]], u[1][2]))
            body = f"(λ i. cond {pred} {pt} {pf})"
        else:
            raise ValueError(k)

        helper_lemmas.append(
            f"{lname} : {row_sig} → {crate_alias}.e_{ui} {st_args} ≡ S.e_{wi} {w_args}\n"
            f"unfolding {' '.join(unfolds)}\n"
            f"{lname} {row_call} = {body}\n"
        )

    st_root_i = st_index[id(st_expr)]
    unfold_r = [f"{crate_alias}.case_row"] + (["S.case_row"] if w_root is whole_expr else [])
    row_rhs = f"S.case_row {w_args}" if w_root is whole_expr else f"S.e_{w_root_i} {w_args}"
    row_lemma = (
        f"st{s_idx}_row : {row_sig} → {crate_alias}.case_row {st_args} ≡ {row_rhs}\n"
        f"unfolding {' '.join(unfold_r)}\n"
        f"st{s_idx}_row {row_call} = st{s_idx}_e_{st_root_i} {row_call}\n"
    )

    # 3. Per-node validity lemmas st{s}_ve_{ui}
    for u in st_order:
        if st_sval.memo[id(u)] is None:
            continue
        ui = st_index[id(u)]
        w = st_to_whole[id(u)]
        wi = whole_index[id(w)]
        k = u[0]
        lname = f"st{s_idx}_ve_{ui}"
        unfolds = [f"{crate_alias}.ve_{ui}", f"S.ve_{wi}"]

        def v_at_i(ch):
            if st_sval.memo[id(ch)] is None:
                return "true"
            return f"(st{s_idx}_ve_{st_index[id(ch)]} {val_call} i)"

        if k == "col":
            p = u[1]
            body = "refl" if p not in port_prod_idx else hvx_for_node(u)
        elif k in Z_OP:
            sl = st_sval.memo[id(u[1])] is not None
            sr = st_sval.memo[id(u[2])] is not None
            if sl and sr:
                body = f"(λ i. {v_at_i(u[1])} && {v_at_i(u[2])})"
            elif sl:
                body = f"st{s_idx}_ve_{st_index[id(u[1])]} {val_call}"
            else:
                body = f"st{s_idx}_ve_{st_index[id(u[2])]} {val_call}"
        elif k == "if":
            pred = N.pred_of((u[1][0], srcs[u[1][1]], u[1][2]))
            body = f"(λ i. cond {pred} {v_at_i(u[2])} {v_at_i(u[3])})"
        else:
            raise ValueError(k)

        helper_lemmas.append(
            f"{lname} : {val_sig} → {crate_alias}.ve_{ui} {st_args} ≡ S.ve_{wi} {w_args}\n"
            f"unfolding {' '.join(unfolds)}\n"
            f"{lname} {val_call} = {body}\n"
        )

    unfold_v = [f"{crate_alias}.valid_row"] + (["S.valid_row"] if w_root is whole_expr else [])
    val_rhs = f"S.valid_row {w_args}" if w_root is whole_expr else f"S.ve_{w_root_i} {w_args}"
    val_body = "refl" if st_sval.memo[id(st_expr)] is None else f"st{s_idx}_ve_{st_root_i} {val_call}"
    val_lemma = (
        f"st{s_idx}_val : {val_sig} → {crate_alias}.valid_row {st_args} ≡ {val_rhs}\n"
        f"unfolding {' '.join(unfold_v)}\n"
        f"st{s_idx}_val {val_call} = {val_body}\n"
    )
    return helper_lemmas, row_lemma, val_lemma, scratch_pos


def generate_bounded_kernel_crate(
    crate_name: str,
    target_expr,
    K_out: int,
    stages: list[dict],
    out_dir: Path,
    is_lib: bool = False,
    mutation: str | None = None,
):
    """Call HC.generate_wide_kernel_crate with our bounded per-lemma emitter swapped in."""
    orig_fn = HC._emit_wide_stage_lemmas
    HC._emit_wide_stage_lemmas = _emit_wide_stage_lemmas_bounded
    try:
        return HC.generate_wide_kernel_crate(
            crate_name, target_expr, K_out, stages, out_dir, is_lib=is_lib, mutation=mutation,
        )
    finally:
        HC._emit_wide_stage_lemmas = orig_fn


def build_multi_hier_expression(
    expr,
    name: str,
    out_dir: Path,
    cache_dir: Path,
    k_max: int = 8,
    mode: str = "greedy",
    fanout: int = 16,
    k_sub_max: int = 12,
    max_workers: int = 3,
    threads_per_worker: int = 2,
    verdict: bool = True,
    mutation: str | None = None,
) -> dict:
    """Build and prove an expression using recursive multi-level hierarchical composition."""
    t0 = time.perf_counter()
    out_dir = Path(out_dir)
    cache_dir = Path(cache_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    st_fs = os.statvfs(str(out_dir))
    free_gb = round((st_fs.f_bavail * st_fs.f_frsize) / (1024 ** 3), 2)
    if free_gb < 8.0:
        raise RuntimeError(f"Low disk space ({free_gb} GB free < 8.0 GB threshold)")

    N.NCOL = N.gen.NCOL = 4
    raw_nodes = len(N.gen.dag_nodes(expr)[0])

    t_part = time.perf_counter()
    plan = P.partition_expression_dag(expr, k_max=k_max, mode=mode)
    stages = plan["stages"]
    part_s = round(time.perf_counter() - t_part, 3)

    report = {
        "name": name,
        "raw_nodes": raw_nodes,
        "fanout": fanout,
        "k_sub_max": k_sub_max,
        "mode": mode,
        "part_s": part_s,
        "n_stages": len(stages),
        "max_K": plan["max_K"],
        "n_slots": plan["n_slots"],
        "ok": False,
    }

    # Step 1: Prove base stages (content-addressed parallel cache)
    pr = PC.prove_stages_parallel(
        stages, cache_dir, max_workers=max_workers, threads_per_worker=threads_per_worker,
    )
    report["stage_proof"] = {
        k: pr[k]
        for k in ("ok", "n_stages", "n_distinct", "cache_hits_unique", "cache_misses_unique", "wall_s", "max_stage_rss_mb")
    }
    if not pr["ok"]:
        report["failed_phase"] = "stage_proof"
        report["error"] = str(pr.get("failed"))
        return report

    all_dep_dirs = {cid: Path(r["entry_dir"]) for cid, r in pr["crates"].items()}
    peak_rss = pr["max_stage_rss_mb"]

    # Step 2: Build multi-level hierarchy
    t_h = time.perf_counter()
    hier = build_multi_level_hierarchy(expr, stages, fanout=fanout, k_sub_max=k_sub_max)
    report["hier_group_s"] = round(time.perf_counter() - t_h, 3)
    report["depth"] = hier["depth"]
    report["n_top_stages"] = len(hier["top_stages"])
    report["level_sizes"] = [len(lv) for lv in hier["levels"]]

    # Step 3: Prove each level bottom-up with verified sub-kernel cache
    sub_cache_root = cache_dir / "multi_subkernels"
    sub_cache_root.mkdir(parents=True, exist_ok=True)
    level_stats = []
    mut_applied = False

    for lv_idx, sub_specs in enumerate(hier["levels"], start=1):
        lv_t0 = time.perf_counter()
        n_total = len(sub_specs)
        seen_names = set()
        n_unique = 0
        n_hits = 0
        n_misses = 0
        lv_rss = 0.0
        for sp in sub_specs:
            cname = sp["crate_name"]
            if cname in seen_names:
                continue
            seen_names.add(cname)
            n_unique += 1
            sd = sub_cache_root / cname
            tmp_sd = out_dir / f"_sub_{cname}"
            if tmp_sd.exists():
                shutil.rmtree(tmp_sd)
            generate_bounded_kernel_crate(
                cname, sp["W_sub"], sp["K_sub"], sp["local_stages"], tmp_sd, is_lib=True,
            )
            child_deps = {ls["crate_name"]: all_dep_dirs[ls["crate_name"]] for ls in sp["local_stages"]}
            sub_inputs = PIPE._subkernel_input_hashes(cname, tmp_sd, sp, child_deps)
            if sd.exists() and PC.verify_cache_entry(sd, cname, sub_inputs, strict=False):
                shutil.rmtree(tmp_sd, ignore_errors=True)
                n_hits += 1
                all_dep_dirs[cname] = sd
            else:
                n_misses += 1
                sr = HC.prove_crate(cname, tmp_sd, child_deps, is_lib=True, verdict=False, threads=4)
                lv_rss = max(lv_rss, sr.get("peak_rss_mb", 0.0))
                peak_rss = max(peak_rss, sr.get("peak_rss_mb", 0.0))
                if not sr["ok"]:
                    report["failed_phase"] = f"level_{lv_idx}_{cname}"
                    report["error"] = sr.get("error", "")[:1500]
                    report["total_wall_s"] = round(time.perf_counter() - t0, 3)
                    report["peak_rss_mb"] = round(peak_rss, 1)
                    return report
                outputs = {f"{cname}.{ext}": PC.sha256_file(tmp_sd / f"{cname}.{ext}") for ext in PC.ARTIFACTS}
                manifest = {
                    "crate_name": cname,
                    "kind": "subkernel",
                    "K_sub": sp["K_sub"],
                    "toolchain": PC.get_toolchain_hashes(),
                    "inputs": sub_inputs,
                    "outputs": outputs,
                    "steps": {k: v.get("sec") for k, v in sr.get("steps", {}).items()},
                    "total_sec": sr["total_sec"],
                    "peak_rss_mb": sr["peak_rss_mb"],
                }
                (tmp_sd / "manifest.json").write_text(json.dumps(manifest, indent=2))
                sd = PC.publish_cache_entry(tmp_sd, sd, cname, sub_inputs, sub_cache_root)
                all_dep_dirs[cname] = sd

        # Negative controls: corrupt a Level-1 or Level-2 sub-kernel spec AND re-compile its .contracts
        # so the parent level's rattle theorem sees the mismatched contract and must reject it!
        want_mut_l1 = (mutation == "mut_level1_spec_mismatch" and lv_idx == 1 and not mut_applied)
        want_mut_l2 = (mutation == "mut_level2_spec_mismatch" and lv_idx == len(hier["levels"]) and not mut_applied)
        if want_mut_l1 or want_mut_l2:
            mut_applied = True
            target_sp = sub_specs[0]
            cname = target_sp["crate_name"]
            bad_dir = out_dir / f"_bad_{cname}"
            if bad_dir.exists():
                shutil.rmtree(bad_dir)
            shutil.copytree(all_dep_dirs[cname], bad_dir)
            bad_w = ["add", target_sp["W_sub"], ["const", 1]]
            N.NCOL = N.gen.NCOL = target_sp["K_sub"]
            bo, bi = N.gen.dag_nodes(bad_w)
            bs = N.Validity(bad_w)
            bad_sp = N.emit_specs(bad_w, SimpleNamespace(spec_order=bo, spec_index=bi, sval=bs, steps=[])).replace("Rattle.kernel.", f"Rattle.{cname}.")
            (bad_dir / "specs.antt").write_text(bad_sp)
            # Re-compile bad_dir's .contracts so parent theorem sees the mutated contract
            import subprocess as _sp
            _tool = HC.tool
            _cdeps = sorted({ls["crate_name"]: all_dep_dirs[ls["crate_name"]] for ls in target_sp["local_stages"]}.items())
            _IF = list(_tool.IF) + sum([["--interface", str(d / f"{n}.rti")] for n, d in _cdeps], [])
            _CON = list(_tool.CON) + sum([["--contracts", str(d / f"{n}.contracts")] for n, d in _cdeps], [])
            _cmd = [
                str(_tool.R), "contracts",
                "--crate-name", cname,
                "--library-crates", ",".join(_tool.LIBRARY_CRATES),
                "--output", str(bad_dir / f"{cname}.contracts"),
                "--threads", "2",
                *[str(x) for x in _tool.logic(True, False)],
                *_IF, *_CON,
                "--antt", f"Lib.antt={bad_dir / 'specs.antt'}",
                "--untracked", str(bad_dir / "src/lib.rt"),
            ]
            _cr = _sp.run(_cmd, cwd=str(_tool.root), capture_output=True, text=True)
            if _cr.returncode != 0:
                report["failed_phase"] = f"mut_contracts_regen_lv{lv_idx}"
                report["error"] = (_cr.stderr or _cr.stdout)[-1500:]
                return report
            all_dep_dirs[cname] = bad_dir
            report["mut_fired"] = True
            report["mut_level"] = lv_idx
            report["mut_crate"] = cname

        level_stats.append({
            "level": lv_idx,
            "n_total": n_total,
            "n_unique": n_unique,
            "within_expr_reuse_pct": round(100.0 * (1.0 - n_unique / max(1, n_total)), 1),
            "cache_hits_unique": n_hits,
            "cache_misses_unique": n_misses,
            "wall_s": round(time.perf_counter() - lv_t0, 3),
            "peak_rss_mb": round(lv_rss, 1),
        })
    report["level_stats"] = level_stats

    # Step 4: Top-level kernel crate proved against byte-identical unmodified whole_expr spec
    kdir = out_dir / "kernel"
    top_stages = hier["top_stages"]
    generate_bounded_kernel_crate("kernel", expr, 4, top_stages, kdir, is_lib=False)
    expected_sp = PIPE._whole_spec_text(expr)
    actual_sp = (kdir / "specs.antt").read_text()
    spec_identical = (expected_sp == actual_sp)
    report["spec_identical"] = spec_identical

    top_direct_deps = {st["crate_name"]: all_dep_dirs[st["crate_name"]] for st in top_stages}
    kr = HC.prove_crate(
        "kernel", kdir, top_direct_deps,
        is_lib=False, verdict=verdict, all_transitive_deps=all_dep_dirs, threads=4,
    )
    peak_rss = max(peak_rss, kr.get("peak_rss_mb", 0.0))
    report["kernel_steps"] = kr.get("steps", {})
    report["kernel_sec"] = kr.get("total_sec", 0.0)
    report["run_rc"] = kr.get("run_rc")
    report["ok"] = bool(kr["ok"] and spec_identical)
    if not kr["ok"]:
        report["failed_phase"] = f"kernel_{kr.get('failed_step')}"
        report["error"] = kr.get("error", "")[:1500]
    report["total_wall_s"] = round(time.perf_counter() - t0, 3)
    report["peak_rss_mb"] = round(peak_rss, 1)
    report["binary"] = str(kdir / "kernel") if (kdir / "kernel").exists() else None
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    return report
