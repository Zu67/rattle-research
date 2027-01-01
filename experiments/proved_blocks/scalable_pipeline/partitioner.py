#!/usr/bin/env python3
"""Pillar B: Calibrated Cost-Model DAG Partitioner for Wide K-Input Proved Stages.

Builds on:
  - Relaxed Operator Fusion (Menon, Pavlo, & Mowry, PVLDB 2017): L1-resident scratch
    buffers + calibrated fusion cost model.
  - Hydride (Gokhale et al., ASPLOS 2024): bounded-window subexpression search with
    feasibility validation and split-on-failure.
  - Hong–Kung red-blue pebbling (STOC 1981) & Sethi–Ullman (JACM 1970): register-aware
    DAG partitioning and linear-scan scratch-slot reuse.

Jointly optimizes:
  1. Runtime cost (calibrated on Core-2 41-sample timings: alpha_stage, alpha_step,
     alpha_in, alpha_bcast in ns/row),
  2. Hardware register feasibility (AVX-512 ZMM/k + 6-GPR validity pool + k5..k7 spills),
  3. Formal verifier step budget (MAX_STAGE_STEPS <= 250 for default 50M Rattle limit).
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (
    HERE,
    PB / "case_split",
    PB / "register_pressure_review",
    PB / "scale",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import wide_stage as WS

# Empirically calibrated non-negative cost model (Core-2, N=2048/8192 ns/row)
# From OLS on case_split/bench_results.json (LOO-CV R2=0.978, MAPE=10.8%):
#   alpha_stage ~ 0.092 ns/row (stage call + L1 out/outv write + prologue/epilogue)
#   alpha_step  ~ 0.0067 ns/row per emitted AVX-512/GPR body step
#   alpha_in    ~ 0.0080 ns/row per stage input column load (L1 data + validity)
#   alpha_bcast ~ 0.0134 ns/row per rematerialized mov+vpbroadcastd
DEFAULT_COST_WEIGHTS = {
    "alpha_stage": 0.092,
    "alpha_step": 0.0067,
    "alpha_in": 0.0080,
    "alpha_bcast": 0.0134,
}

MAX_STAGE_STEPS = 250
MAX_MONO_STEPS = 400
DEFAULT_K_MAX = 8
SHARE_MIN_OPS = 3


def count_ops(e):
    k = e[0]
    if k in ("col", "const", "vbuf"):
        return 0
    if k in ("add", "sub", "mul"):
        return 1 + count_ops(e[1]) + count_ops(e[2])
    if k == "if":
        return 1 + count_ops(e[2]) + count_ops(e[3])
    raise ValueError(f"Unknown node kind: {k}")


def collect_ext_inputs(e, orig_cols, vbufs_order):
    """Collect original columns (set) and vbuf IDs (in deterministic first-use order)."""
    k = e[0]
    if k == "col":
        orig_cols.add(e[1])
    elif k == "vbuf":
        if e[1] not in vbufs_order:
            vbufs_order.append(e[1])
    elif k in ("add", "sub", "mul"):
        collect_ext_inputs(e[1], orig_cols, vbufs_order)
        collect_ext_inputs(e[2], orig_cols, vbufs_order)
    elif k == "if":
        orig_cols.add(e[1][1])
        collect_ext_inputs(e[2], orig_cols, vbufs_order)
        collect_ext_inputs(e[3], orig_cols, vbufs_order)


def materialize_wide_stage_expr(res_expr, vbuf_to_slot, k_max=DEFAULT_K_MAX):
    """Rewrite a residual expression (with ['vbuf', vid, w_idx]) into a K-input stage expr.

    Canonical port assignment (maximizes Pillar C cache hits):
      - Original columns present in res_expr keep their native port 0..3 when possible.
      - Any vbufs fill free ports in 0..3 first, then 4..K-1 in deterministic first-use order.
      - K = max(4, total_ports_used), bounded by k_max.
    Returns (st_expr, K, srcs_tuple, vbuf_ports_dict) or (None, 0, None, None).
    """
    orig_cols = set()
    vbufs_order = []
    collect_ext_inputs(res_expr, orig_cols, vbufs_order)
    n_ext = len(orig_cols) + len(vbufs_order)
    if n_ext > k_max:
        return None, 0, None, None
    K = max(4, n_ext)

    port_of = {}
    srcs = [0] * K
    used_ports = set()
    for c in sorted(orig_cols):
        port_of[("col", c)] = c
        srcs[c] = c
        used_ports.add(c)
    free_ports = [p for p in range(K) if p not in used_ports]
    vbuf_ports = {}
    for vid in vbufs_order:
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

    return rewrite(res_expr), K, tuple(srcs), vbuf_ports


def stage_cost(comp, K, weights=DEFAULT_COST_WEIGHTS):
    """Estimated runtime contribution (ns/row) of one compiled stage."""
    n_steps = len(comp.steps)
    n_in = len(comp.cols)
    n_bcast = getattr(comp, "broadcasts", 0)
    return (
        weights["alpha_stage"]
        + weights["alpha_step"] * n_steps
        + weights["alpha_in"] * n_in
        + weights["alpha_bcast"] * n_bcast
    )


def try_compile_wide(res_expr, k_max=DEFAULT_K_MAX, max_steps=MAX_STAGE_STEPS):
    """Check if residual expression compiles as a valid K-input stage (K <= k_max)."""
    orig_cols = set()
    vbufs_order = []
    collect_ext_inputs(res_expr, orig_cols, vbufs_order)
    if len(orig_cols) + len(vbufs_order) > k_max:
        return None
    dummy_map = {vid: vid for vid in vbufs_order}
    st_expr, K, _, _ = materialize_wide_stage_expr(res_expr, dummy_map, k_max=k_max)
    if st_expr is None:
        return None
    res = WS.compile_wide_stage(st_expr, K, max_steps=max_steps)
    if res is None:
        return None
    s, kp = res
    return s, K


def try_monolithic(whole_expr, max_steps=MAX_MONO_STEPS):
    res = WS.compile_wide_stage(whole_expr, 4, max_steps=max_steps)
    return res[0] if res is not None else None


def partition_expression_dag(
    whole_expr,
    k_max=DEFAULT_K_MAX,
    max_stage_steps=MAX_STAGE_STEPS,
    max_mono_steps=400,
    mode="dp",
    share_subexprs=True,
    share_min_ops=SHARE_MIN_OPS,
    reuse_slots=True,
    weights=DEFAULT_COST_WEIGHTS,
):
    """Partition whole_expr into a topological DAG of wide K-input provable stages.

    Modes:
      - "dp": cost-model-guided bottom-up search over candidate child cut subsets (2^2=4
              choices per binary/if node), minimizing estimated runtime (Relaxed Operator
              Fusion + Hydride bounded-window feasibility check).
      - "greedy": greedy priority-ordered cuts (for ablation vs DP).
    """
    N.NCOL = N.gen.NCOL = 4
    N.SHIFT = 0
    whole_order, whole_index = N.gen.dag_nodes(whole_expr)
    whole_sval = N.Validity(whole_expr)

    # Monolithic fast-path (matches dag_split.py MAX_MONO_STEPS=400: never split what fits monolithically!)
    if len(whole_order) <= 1200:
        mono_ck = try_compile_wide(whole_expr, k_max=4, max_steps=max_mono_steps)
        if mono_ck is not None:
            comp, K = mono_ck
            est = round(stage_cost(comp, K, weights), 5)
            return {
                "stages": [{
                    "name": "st0000",
                    "expr": json.loads(json.dumps(whole_expr)),
                    "K": 4,
                    "srcs": (0, 1, 2, 3),
                    "dst": -1,
                    "whole_node_idx": whole_index[id(whole_expr)],
                    "port_prod_idx": {},
                    "n_ops": count_ops(whole_expr),
                    "steps": len(comp.steps),
                    "n_in": len(comp.cols),
                    "bcasts": getattr(comp, "broadcasts", 0),
                    "est_ns": est,
                    "is_if_root": whole_expr[0] == "if",
                }],
                "n_slots": 0,
                "max_K": 4,
                "est_total_ns": est,
                "mode": mode,
                "monolithic": True,
            }

    # Bottom-up node keys, op counts, and shared-subtree detection (iterative for 100k nodes!)
    node_key = {}
    node_ops = {}
    key_counts = {}
    for w in whole_order:
        k = w[0]
        if k == "col":
            ck = ("col", w[1]); ops = 0
        elif k == "const":
            ck = ("const", w[1]); ops = 0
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

    shared_keys = set()
    if share_subexprs:
        for w in whole_order:
            ck = node_key[id(w)]
            if key_counts[ck] >= 2 and node_ops[id(w)] >= share_min_ops and whole_sval.memo[id(w)] is not None:
                shared_keys.add(ck)

    # Iterative has_shared check
    has_shared = {}
    for w in whole_order:
        ck = node_key[id(w)]
        if ck in shared_keys:
            has_shared[id(w)] = True
        elif w[0] in ("add", "sub", "mul"):
            has_shared[id(w)] = has_shared[id(w[1])] or has_shared[id(w[2])]
        elif w[0] == "if":
            has_shared[id(w)] = has_shared[id(w[2])] or has_shared[id(w[3])]
        else:
            has_shared[id(w)] = False

    raw_stages = []
    next_vid = 4
    shared_vid = {}
    vid_to_whole_idx = {}

    def emit_vbuf_stage(res_expr, w_node, comp_k=None):
        nonlocal next_vid
        vid = next_vid
        next_vid += 1
        if comp_k is None:
            comp_k = try_compile_wide(res_expr, k_max=k_max, max_steps=max_stage_steps)
        assert comp_k is not None, f"Invariant violated at node {whole_index[id(w_node)]}"
        comp, K = comp_k
        raw_stages.append({
            "res_expr": res_expr,
            "dst_vid": vid,
            "whole_node": w_node,
            "whole_node_idx": whole_index[id(w_node)],
            "n_ops": count_ops(res_expr),
            "steps": len(comp.steps),
            "K": K,
            "n_in": len(comp.cols),
            "bcasts": getattr(comp, "broadcasts", 0),
            "est_ns": round(stage_cost(comp, K, weights), 5),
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
        oc, vb = set(), []
        collect_ext_inputs(res_expr, oc, vb)
        return (1 if child_w[0] == "if" else 0, len(oc) + len(vb), count_ops(res_expr))

    # Iterative post-order traversal (handles 100,000-node deep chains without Python RecursionError!)
    res_map = {}  # id(w) -> residual expr

    for w in whole_order:
        wid = id(w)
        ck = node_key[wid]
        if share_subexprs and ck in shared_vid:
            res_map[wid] = ["vbuf", shared_vid[ck], whole_index[wid]]
            continue

        k = w[0]
        if k == "col":
            res_map[wid] = ["col", w[1]]
            continue
        if k == "const":
            res_map[wid] = ["const", w[1]]
            continue

        # Fast top-down/whole-subtree shortcut for small subtrees without shared nodes
        if node_ops[wid] <= 180 and not (share_subexprs and has_shared[wid]):
            r_children = (res_map[id(w[1])], res_map[id(w[2])]) if k in ("add", "sub", "mul") else (res_map[id(w[2])], res_map[id(w[3])])
            cand = [k, r_children[0], r_children[1]] if k in ("add", "sub", "mul") else ["if", list(w[1]), r_children[0], r_children[1]]
            ck_res = try_compile_wide(cand, k_max=k_max, max_steps=max_stage_steps)
            if ck_res is not None:
                res_map[wid] = cand
                if share_subexprs and ck in shared_keys and ck not in shared_vid:
                    vid = emit_vbuf_stage(cand, w, ck_res)
                    shared_vid[ck] = vid
                    res_map[wid] = ["vbuf", vid, whole_index[wid]]
                continue

        if k in ("add", "sub", "mul"):
            w_l, w_r = w[1], w[2]
            r_l, r_r = res_map[id(w_l)], res_map[id(w_r)]
            make_cand = lambda a, b: [k, a, b]
        else:
            w_l, w_r = w[2], w[3]
            r_l, r_r = res_map[id(w_l)], res_map[id(w_r)]
            make_cand = lambda a, b: ["if", list(w[1]), a, b]

        cand0 = make_cand(r_l, r_r)
        ck0 = try_compile_wide(cand0, k_max=k_max, max_steps=max_stage_steps)
        if ck0 is not None:
            chosen = cand0
            chosen_ck = ck0
        elif mode == "dp":
            # Evaluate all valid cut subsets of {left, right} using calibrated cost model
            # Subset bits: 01 = cut left, 10 = cut right, 11 = cut both
            best = None  # (total_cost, cut_mask, cand_expr, ck_res, cut_comps)
            cut_l_ok = is_cuttable(r_l, w_l)
            cut_r_ok = is_cuttable(r_r, w_r)
            comp_l = try_compile_wide(r_l, k_max=k_max, max_steps=max_stage_steps) if cut_l_ok else None
            comp_r = try_compile_wide(r_r, k_max=k_max, max_steps=max_stage_steps) if cut_r_ok else None
            for mask in (1, 2, 3):
                if (mask & 1) and comp_l is None:
                    continue
                if (mask & 2) and comp_r is None:
                    continue
                a = ["vbuf", next_vid, whole_index[id(w_l)]] if (mask & 1) else r_l
                b = ["vbuf", next_vid + (1 if (mask & 1) else 0), whole_index[id(w_r)]] if (mask & 2) else r_r
                cand = make_cand(a, b)
                ck_c = try_compile_wide(cand, k_max=k_max, max_steps=max_stage_steps)
                if ck_c is None:
                    continue
                # Total cost = cost of newly cut child stage(s) + residual parent stage cost
                tot = stage_cost(ck_c[0], ck_c[1], weights)
                if mask & 1:
                    tot += stage_cost(comp_l[0], comp_l[1], weights)
                if mask & 2:
                    tot += stage_cost(comp_r[0], comp_r[1], weights)
                # Prefer lower cost; tie-break by fewer cuts, then fewer residual steps
                key_t = (round(tot, 6), bin(mask).count("1"), len(ck_c[0].steps))
                if best is None or key_t < best[0]:
                    best = (key_t, mask, ck_c)
            assert best is not None, f"Could not find feasible cut at node {whole_index[wid]}"
            _, mask, chosen_ck = best
            a = r_l
            b = r_r
            if mask & 1:
                vid_l = emit_vbuf_stage(r_l, w_l, comp_l)
                a = ["vbuf", vid_l, whole_index[id(w_l)]]
            if mask & 2:
                vid_r = emit_vbuf_stage(r_r, w_r, comp_r)
                b = ["vbuf", vid_r, whole_index[id(w_r)]]
            chosen = make_cand(a, b)
        else:
            # Greedy fallback
            children = [(0, r_l, w_l), (1, r_r, w_r)]
            cuttables = [ch for ch in children if is_cuttable(ch[1], ch[2])]
            cuttables.sort(key=lambda ch: cut_priority(ch[1], ch[2]), reverse=True)
            pair = [r_l, r_r]
            chosen = cand0
            chosen_ck = None
            for idx_c, r_c, w_c in cuttables:
                vid = emit_vbuf_stage(r_c, w_c)
                pair[idx_c] = ["vbuf", vid, whole_index[id(w_c)]]
                chosen = make_cand(pair[0], pair[1])
                chosen_ck = try_compile_wide(chosen, k_max=k_max, max_steps=max_stage_steps)
                if chosen_ck is not None:
                    break
            assert chosen_ck is not None, f"Greedy cut failed at node {whole_index[wid]}"

        if share_subexprs and ck in shared_keys and ck not in shared_vid:
            vid = emit_vbuf_stage(chosen, w, chosen_ck)
            shared_vid[ck] = vid
            res_map[wid] = ["vbuf", vid, whole_index[wid]]
        else:
            res_map[wid] = chosen

    # Emit final root stage
    root_res = res_map[id(whole_expr)]
    if root_res[0] == "vbuf":
        # Shared root already emitted; retarget its dst_vid to -1 (out)
        assert raw_stages[-1]["dst_vid"] == root_res[1]
        raw_stages[-1]["dst_vid"] = -1
    else:
        ck_root = try_compile_wide(root_res, k_max=k_max, max_steps=max_stage_steps)
        assert ck_root is not None, "Root residual stage failed feasibility"
        comp_r, K_r = ck_root
        raw_stages.append({
            "res_expr": root_res,
            "dst_vid": -1,
            "whole_node": whole_expr,
            "whole_node_idx": whole_index[id(whole_expr)],
            "n_ops": count_ops(root_res),
            "steps": len(comp_r.steps),
            "K": K_r,
            "n_in": len(comp_r.cols),
            "bcasts": getattr(comp_r, "broadcasts", 0),
            "est_ns": round(stage_cost(comp_r, K_r, weights), 5),
            "is_if_root": whole_expr[0] == "if",
        })

    # Linear-scan scratch-slot reuse (free dead slots strictly AFTER allocating dst)
    last_use = {}
    for s_idx, rs in enumerate(raw_stages):
        oc, vb = set(), []
        collect_ext_inputs(rs["res_expr"], oc, vb)
        for vid in vb:
            last_use[vid] = s_idx

    vbuf_to_slot = {}
    free_slots = []
    next_slot = 4
    stages = []
    for s_idx, rs in enumerate(raw_stages):
        oc, vb = set(), []
        collect_ext_inputs(rs["res_expr"], oc, vb)
        st_expr, K, srcs, vbuf_ports = materialize_wide_stage_expr(rs["res_expr"], vbuf_to_slot, k_max=k_max)
        assert st_expr is not None

        if rs["dst_vid"] < 0:
            dst_slot = -1
        else:
            if reuse_slots and free_slots:
                free_slots.sort()
                dst_slot = free_slots.pop(0)
            else:
                dst_slot = next_slot
                next_slot += 1
            vbuf_to_slot[rs["dst_vid"]] = dst_slot

        # Free dead input slots AFTER dst_slot allocation (disjoint mutable borrow)
        if reuse_slots:
            for vid in vb:
                if last_use.get(vid, -1) == s_idx:
                    sl = vbuf_to_slot[vid]
                    if sl != dst_slot and sl not in free_slots:
                        free_slots.append(sl)

        port_prod_idx = {p: vid_to_whole_idx[vid] for p, vid in vbuf_ports.items()}
        stages.append({
            "name": f"st{s_idx:04d}",
            "expr": st_expr,
            "K": K,
            "srcs": srcs,
            "dst": dst_slot,
            "whole_node_idx": rs["whole_node_idx"],
            "port_prod_idx": port_prod_idx,
            "n_ops": rs["n_ops"],
            "steps": rs["steps"],
            "n_in": rs["n_in"],
            "bcasts": rs["bcasts"],
            "est_ns": rs["est_ns"],
            "is_if_root": rs["is_if_root"],
        })

    return {
        "mode": mode,
        "k_max": k_max,
        "n_stages": len(stages),
        "n_vbufs": next_vid - 4,
        "n_slots": next_slot - 4,
        "max_K": max(st["K"] for st in stages),
        "max_stage_steps": max(st["steps"] for st in stages),
        "total_steps": sum(st["steps"] for st in stages),
        "est_total_ns": round(sum(st["est_ns"] for st in stages), 4),
        "stages": stages,
    }
