#!/usr/bin/env python3
"""Study 4: Untrusted Range-Lookup & Bucket-Dispatch Rewriter (with Proof Certificates).

Detects additive sums of provably pairwise-disjoint range-guarded SQL CASE terms
over the same column (with strict ELSE 0 semantics), factors common additive terms
across contiguous runs, and rewrites each group into a balanced binary threshold
dispatch tree with exact Spark/Arrow NULL semantics.

This pass is UNTRUSTED: every rewrite is accompanied by a structured certificate
consumed by emit_range_proof.py to generate machine-checked AnTT equivalence lemmas
against the unmodified original whole-expression specification.
"""
from __future__ import annotations

import copy
import sys
from typing import Any

sys.setrecursionlimit(50000)


def expr_key(e: Any) -> Any:
    """Canonical hashable key for structural equality."""
    if isinstance(e, list):
        return tuple(expr_key(c) for c in e)
    return e


def clone_expr(e: Any) -> Any:
    if isinstance(e, list):
        return [clone_expr(c) for c in e]
    return e


def count_dag_nodes(expr: Any) -> int:
    seen: set[int] = set()
    def walk(e):
        if id(e) in seen:
            return
        seen.add(id(e))
        if isinstance(e, list):
            for c in e[1:]:
                if isinstance(c, list):
                    walk(c)
    walk(expr)
    return len(seen)


def is_const_zero(e: Any) -> bool:
    return isinstance(e, list) and len(e) == 2 and e[0] == "const" and e[1] == 0


def match_range_term(node: Any, allow_wrong_else: bool = False) -> dict | None:
    """Recognize a zero-else range-guarded term on a single column.

    Supported forms (all requiring ELSE const(0) unless allow_wrong_else is True for negative controls):
      1. gt_lt:   if (c > lo-1) then (if (c < hi+1) then hit else 0) else 0   -> [lo, hi]
      2. lt_gt:   if (c < hi+1) then (if (c > lo-1) then hit else 0) else 0   -> [lo, hi]
      3. gt_only: if (c > lo-1) then hit else 0                                -> [lo, +inf)
      4. lt_only: if (c < hi+1) then hit else 0                                -> (-inf, hi]
    """
    if not (isinstance(node, list) and len(node) == 4 and node[0] == "if"):
        return None
    cmp1, t1, f1 = node[1], node[2], node[3]
    if not (isinstance(cmp1, list) and len(cmp1) == 3 and cmp1[0] in ("gt", "lt")):
        return None
    else_ok = is_const_zero(f1) or allow_wrong_else
    if not else_ok:
        return None

    op1, col1, imm1 = cmp1[0], cmp1[1], cmp1[2]

    # Check nested bounded interval on the same column
    if isinstance(t1, list) and len(t1) == 4 and t1[0] == "if":
        cmp2, t2, f2 = t1[1], t1[2], t1[3]
        if (
            isinstance(cmp2, list)
            and len(cmp2) == 3
            and cmp2[1] == col1
            and (is_const_zero(f2) or allow_wrong_else)
        ):
            op2, imm2 = cmp2[0], cmp2[2]
            if op1 == "gt" and op2 == "lt":
                lo, hi = imm1 + 1, imm2 - 1
                if lo <= hi:
                    return {
                        "col": col1, "lo": lo, "hi": hi, "hit": t2,
                        "shape": "gt_lt", "orig": node, "inner": t1,
                        "wrong_else": (not is_const_zero(f1)) or (not is_const_zero(f2)),
                    }
            elif op1 == "lt" and op2 == "gt":
                lo, hi = imm2 + 1, imm1 - 1
                if lo <= hi:
                    return {
                        "col": col1, "lo": lo, "hi": hi, "hit": t2,
                        "shape": "lt_gt", "orig": node, "inner": t1,
                        "wrong_else": (not is_const_zero(f1)) or (not is_const_zero(f2)),
                    }

    # Single-sided half-open interval (only if t1 is not a zero-else range guard on another col)
    if op1 == "gt":
        return {
            "col": col1, "lo": imm1 + 1, "hi": None, "hit": t1,
            "shape": "gt_only", "orig": node, "inner": None,
            "wrong_else": not is_const_zero(f1),
        }
    if op1 == "lt":
        return {
            "col": col1, "lo": None, "hi": imm1 - 1, "hit": t1,
            "shape": "lt_only", "orig": node, "inner": None,
            "wrong_else": not is_const_zero(f1),
        }
    return None


def _extract_add_operands(hit: Any) -> list[tuple[Any, Any, bool]]:
    """If hit is add(a, b), return candidate (base, adj, adj_on_right) decompositions."""
    if isinstance(hit, list) and len(hit) == 3 and hit[0] == "add":
        return [(hit[1], hit[2], True), (hit[2], hit[1], False)]
    return []


def _factor_contiguous_runs(segments: list[dict]) -> list[dict]:
    """Factor common additive operands across maximal contiguous non-gap runs of >= 2 buckets.

    Each input segment has: {lo, hi, hit, is_gap, term_idx}.
    Returns a list of super-segments:
      - unfactored: {lo, hi, expr, kind: 'single', sub_segments: [seg]}
      - factored:   {lo, hi, expr, kind: 'factored', adj, sub_segments: [...]}
    """
    out = []
    i = 0
    n = len(segments)
    while i < n:
        seg = segments[i]
        if seg["is_gap"]:
            out.append({"lo": seg["lo"], "hi": seg["hi"], "kind": "single", "sub_segments": [seg]})
            i += 1
            continue

        # Try to find a common additive operand starting at i with run length >= 2
        best_run = 1
        best_adj_key = None
        best_adj_expr = None
        best_bases = None

        for base0, adj0, _ in _extract_add_operands(seg["hit"]):
            ak = expr_key(adj0)
            bases = [(base0, seg)]
            j = i + 1
            while j < n and not segments[j]["is_gap"]:
                found = None
                for basej, adjj, _ in _extract_add_operands(segments[j]["hit"]):
                    if expr_key(adjj) == ak:
                        found = basej
                        break
                if found is None:
                    break
                bases.append((found, segments[j]))
                j += 1
            run_len = len(bases)
            # Prefer longer runs, and break ties by preferring const bases (eliminates validity ops!)
            const_cnt = sum(1 for b, _ in bases if isinstance(b, list) and b[0] == "const")
            best_const = sum(1 for b, _ in (best_bases or []) if isinstance(b, list) and b[0] == "const")
            if run_len >= 2 and (run_len > best_run or (run_len == best_run and const_cnt > best_const)):
                best_run = run_len
                best_adj_key = ak
                best_adj_expr = adj0
                best_bases = bases

        if best_run >= 2 and best_bases is not None:
            out.append({
                "lo": segments[i]["lo"],
                "hi": segments[i + best_run - 1]["hi"],
                "kind": "factored",
                "adj": best_adj_expr,
                "bases": [b for b, _ in best_bases],
                "sub_segments": [s for _, s in best_bases],
            })
            i += best_run
        else:
            out.append({"lo": seg["lo"], "hi": seg["hi"], "kind": "single", "sub_segments": [seg]})
            i += 1
    return out


def _build_balanced_dispatch(col: int, items: list[tuple[int | None, int | None, Any]]) -> Any:
    """Build a balanced binary threshold tree over contiguous (lo, hi, leaf_expr) items.

    Precondition: items are sorted and contiguous, so items[mid][0] is finite for mid > 0.
    """
    if len(items) == 1:
        return items[0][2]
    mid = len(items) // 2
    split_lo = items[mid][0]
    assert split_lo is not None
    left_tree = _build_balanced_dispatch(col, items[:mid])
    right_tree = _build_balanced_dispatch(col, items[mid:])
    return ["if", ["lt", col, split_lo], left_tree, right_tree]


def build_group_dispatch(
    col: int,
    sorted_terms: list[dict],
    mutation: str | None = None,
) -> tuple[Any, dict]:
    """Construct balanced threshold dispatch tree for a sorted disjoint group on column col."""
    # 1. Insert explicit gap segments between non-contiguous intervals
    segments: list[dict] = []
    for idx, t in enumerate(sorted_terms):
        if idx > 0:
            prev_hi = sorted_terms[idx - 1]["hi"]
            cur_lo = t["lo"]
            if prev_hi is not None and cur_lo is not None and prev_hi + 1 < cur_lo:
                segments.append({
                    "lo": prev_hi + 1,
                    "hi": cur_lo - 1,
                    "hit": ["const", 0],
                    "is_gap": True,
                    "term_idx": None,
                })
        segments.append({
            "lo": t["lo"],
            "hi": t["hi"],
            "hit": t["hit"],
            "is_gap": False,
            "term_idx": idx,
        })

    # 2. Factor common additive operands across contiguous runs
    super_segs = _factor_contiguous_runs(segments)

    # 3. Build inner balanced dispatch over super-segments
    super_items: list[tuple[int | None, int | None, Any]] = []
    for ss in super_segs:
        if ss["kind"] == "factored":
            sub_items = [
                (s["lo"], s["hi"], b)
                for b, s in zip(ss["bases"], ss["sub_segments"])
            ]
            # Mutation: wrong table entry (corrupt first bucket constant by +1)
            if mutation == "neg_wrong_table_entry" and sub_items and isinstance(sub_items[0][2], list) and sub_items[0][2][0] == "const":
                lo0, hi0, c0 = sub_items[0]
                sub_items[0] = (lo0, hi0, ["const", c0[1] + 1])
                mutation = None  # fire once
            inner_base = _build_balanced_dispatch(col, sub_items)
            ss_expr = ["add", inner_base, clone_expr(ss["adj"])]
        else:
            s0 = ss["sub_segments"][0]
            hit0 = s0["hit"]
            if mutation == "neg_wrong_table_entry" and not s0["is_gap"]:
                if isinstance(hit0, list) and hit0[0] == "const":
                    hit0 = ["const", hit0[1] + 1]
                else:
                    hit0 = ["add", hit0, ["const", 1]]
                mutation = None
            ss_expr = hit0
        super_items.append((ss["lo"], ss["hi"], ss_expr))

    # Mutation: off-by-one boundary (shift one internal split threshold by +1)
    if mutation == "neg_off_by_one_boundary" and len(super_items) >= 2:
        lo1, hi1, e1 = super_items[1]
        if lo1 is not None:
            super_items[1] = (lo1 + 1, hi1, e1)
    elif mutation == "neg_off_by_one_boundary" and len(super_segs) == 1 and super_segs[0]["kind"] == "factored":
        # Shift threshold inside the factored dispatch
        ss0 = super_segs[0]
        sub_items = [(s["lo"], s["hi"], b) for b, s in zip(ss0["bases"], ss0["sub_segments"])]
        if len(sub_items) >= 2 and sub_items[1][0] is not None:
            lo1, hi1, b1 = sub_items[1]
            sub_items[1] = (lo1 + 1, hi1, b1)
            super_items[0] = (ss0["lo"], ss0["hi"], ["add", _build_balanced_dispatch(col, sub_items), clone_expr(ss0["adj"])])

    lo_first = sorted_terms[0]["lo"]
    hi_last = sorted_terms[-1]["hi"]

    if lo_first is None and hi_last is None:
        # Full-line cover: must still guard b_col == true so NULL returns const(0)!
        assert len(super_items) >= 2 and super_items[1][0] is not None
        split0 = super_items[1][0]
        left_e = super_items[0][2]
        right_e = _build_balanced_dispatch(col, super_items[1:])
        if mutation == "neg_null_mishandling":
            disp = ["if", ["lt", col, split0], left_e, right_e]
        else:
            disp = ["if", ["lt", col, split0], left_e, ["if", ["gt", col, split0 - 1], right_e, ["const", 0]]]
    else:
        inner = _build_balanced_dispatch(col, super_items)
        if mutation == "neg_null_mishandling":
            # Deliberately drop outer NULL/bounds guard!
            disp = inner
        else:
            disp = inner
            if hi_last is not None:
                disp = ["if", ["lt", col, hi_last + 1], disp, ["const", 0]]
            if lo_first is not None:
                disp = ["if", ["gt", col, lo_first - 1], disp, ["const", 0]]

    # Collect sorted finite thresholds for the proof partition of Z
    thresholds = sorted({
        t for s in segments for t in (
            ([s["lo"]] if s["lo"] is not None else [])
            + ([s["hi"] + 1] if s["hi"] is not None else [])
        )
    })

    meta = {
        "col": col,
        "n_terms": len(sorted_terms),
        "n_gaps": sum(1 for s in segments if s["is_gap"]),
        "n_factored_runs": sum(1 for ss in super_segs if ss["kind"] == "factored"),
        "sorted_terms": sorted_terms,
        "segments": segments,
        "thresholds": thresholds,
    }
    return disp, meta


def _collect_add_leaves(node: Any) -> list[Any]:
    if isinstance(node, list) and len(node) == 3 and node[0] == "add":
        return _collect_add_leaves(node[1]) + _collect_add_leaves(node[2])
    return [node]


def rewrite_range_lookup(expr: Any, mutation: str | None = None) -> dict:
    """Bottom-up range-lookup rewrite of expr.

    Returns dict with:
      orig, rewritten, fired (bool), groups_rewritten (int), terms_rewritten (int),
      factored_runs (int), gaps_inserted (int), certs (dict), root_cid (int),
      orig_nodes, rewritten_nodes, mut_fired (bool).
    """
    certs: dict[int, dict] = {}
    next_cid = [0]
    stats = {
        "groups_rewritten": 0,
        "terms_rewritten": 0,
        "factored_runs": 0,
        "gaps_inserted": 0,
        "overlapping_rejected": 0,
        "wrong_else_rejected": 0,
    }
    mut_state = {"name": mutation, "fired": False}

    def alloc_cert(d: dict) -> int:
        cid = next_cid[0]
        next_cid[0] += 1
        certs[cid] = d
        return cid

    def transform(node: Any) -> tuple[Any, int]:
        op = node[0]
        if op in ("col", "const"):
            cid = alloc_cert({"tag": "leaf", "orig": node, "rew": node})
            return node, cid

        if op == "if":
            nt, ct = transform(node[2])
            nf, cf = transform(node[3])
            rew = ["if", node[1], nt, nf]
            cid = alloc_cert({"tag": "if", "orig": node, "rew": rew, "ct": ct, "cf": cf})
            return rew, cid

        if op in ("sub", "mul"):
            na, ca = transform(node[1])
            nb, cb = transform(node[2])
            rew = [op, na, nb]
            cid = alloc_cert({"tag": "binop", "op": op, "orig": node, "rew": rew, "ca": ca, "cb": cb})
            return rew, cid

        if op == "add":
            # Check if this maximal add-tree is a pure single-column disjoint range sum!
            leaves = _collect_add_leaves(node)
            allow_we = (mut_state["name"] == "neg_wrong_else" and not mut_state["fired"])
            matched = [match_range_term(lf, allow_wrong_else=allow_we) for lf in leaves]

            if len(leaves) >= 2 and all(m is not None for m in matched):
                cols = {m["col"] for m in matched}
                if len(cols) == 1:
                    col = next(iter(cols))
                    # Check if wrong_else was only matched due to mutation
                    has_we = any(m["wrong_else"] for m in matched)
                    if has_we and not allow_we:
                        stats["wrong_else_rejected"] += 1
                    else:
                        sorted_m = sorted(
                            matched,
                            key=lambda m: (
                                m["lo"] if m["lo"] is not None else -10**18,
                                m["hi"] if m["hi"] is not None else 10**18,
                            ),
                        )
                        disjoint = True
                        for i in range(len(sorted_m) - 1):
                            hi_i = sorted_m[i]["hi"]
                            lo_nxt = sorted_m[i + 1]["lo"]
                            if hi_i is None or lo_nxt is None or hi_i >= lo_nxt:
                                disjoint = False
                                break

                        force_overlap = (not disjoint) and (mut_state["name"] == "neg_overlapping_range") and (not mut_state["fired"])
                        if not disjoint and not force_overlap:
                            stats["overlapping_rejected"] += 1
                            # Reject the entire overlapping single-column range-sum add-tree without fragmenting subtrees
                            def keep_unchanged(n):
                                if n[0] in ("col", "const"):
                                    return n, alloc_cert({"tag": "leaf", "orig": n, "rew": n})
                                if n[0] == "if":
                                    nt, ct = transform(n[2])
                                    nf, cf = transform(n[3])
                                    rw_n = ["if", n[1], nt, nf]
                                    return rw_n, alloc_cert({"tag": "if", "orig": n, "rew": rw_n, "ct": ct, "cf": cf})
                                na, ca = keep_unchanged(n[1])
                                nb, cb = keep_unchanged(n[2])
                                rw_n = [n[0], na, nb]
                                return rw_n, alloc_cert({"tag": "binop", "op": n[0], "orig": n, "rew": rw_n, "ca": ca, "cb": cb})
                            return keep_unchanged(node)
                        else:
                            # Recursively transform each bucket's hit expression
                            hit_certs = []
                            rew_sorted = []
                            for m in sorted_m:
                                nhit, hcid = transform(m["hit"])
                                m2 = dict(m)
                                m2["hit"] = nhit
                                m2["hit_orig"] = m["hit"]
                                m2["hit_cid"] = hcid
                                rew_sorted.append(m2)
                                hit_certs.append(hcid)

                            active_mut = None
                            if force_overlap:
                                mut_state["fired"] = True
                            elif has_we and allow_we:
                                mut_state["fired"] = True
                            elif mut_state["name"] in ("neg_wrong_table_entry", "neg_off_by_one_boundary", "neg_null_mishandling") and not mut_state["fired"]:
                                active_mut = mut_state["name"]
                                mut_state["fired"] = True

                            disp, meta = build_group_dispatch(col, rew_sorted, mutation=active_mut)
                            stats["groups_rewritten"] += 1
                            stats["terms_rewritten"] += len(rew_sorted)
                            stats["factored_runs"] += meta["n_factored_runs"]
                            stats["gaps_inserted"] += meta["n_gaps"]
                            cid = alloc_cert({
                                "tag": "range_sum",
                                "orig": node,
                                "rew": disp,
                                "col": col,
                                "leaves": leaves,
                                "meta": meta,
                                "hit_cids": hit_certs,
                                "forced_mut": active_mut or ("neg_overlapping_range" if force_overlap else ("neg_wrong_else" if has_we else None)),
                            })
                            return disp, cid

            # Otherwise recurse into binary add children (which handles e.g. add(c0_band_sum, c1_band_sum)!)
            na, ca = transform(node[1])
            nb, cb = transform(node[2])
            rew = ["add", na, nb]
            cid = alloc_cert({"tag": "binop", "op": "add", "orig": node, "rew": rew, "ca": ca, "cb": cb})
            return rew, cid

        raise ValueError(f"Unsupported op: {op}")

    rewritten, root_cid = transform(expr)
    orig_nodes = count_dag_nodes(expr)
    rew_nodes = count_dag_nodes(rewritten)
    return {
        "orig": expr,
        "rewritten": rewritten,
        "fired": stats["groups_rewritten"] > 0,
        "stats": stats,
        "certs": certs,
        "root_cid": root_cid,
        "orig_nodes": orig_nodes,
        "rewritten_nodes": rew_nodes,
        "reduction_x": round(orig_nodes / max(1, rew_nodes), 3),
        "mutation": mutation,
        "mut_fired": mut_state["fired"],
    }


def eval_nullable_py(expr: Any, cs: list[int], bs: list[bool]) -> tuple[int, bool]:
    """Exact Python reference evaluator matching emit_nullable.py Spark/Arrow semantics."""
    def w32(x: int) -> int:
        x &= 0xFFFFFFFF
        return x - 0x100000000 if x >= 0x80000000 else x

    op = expr[0]
    if op == "col":
        k = expr[1]
        return w32(cs[k]), bs[k]
    if op == "const":
        return w32(expr[1]), True
    if op in ("add", "sub", "mul"):
        va, ba = eval_nullable_py(expr[1], cs, bs)
        vb, bb = eval_nullable_py(expr[2], cs, bs)
        if op == "add":
            return w32(va + vb), (ba and bb)
        if op == "sub":
            return w32(va - vb), (ba and bb)
        return w32(va * vb), (ba and bb)
    if op == "if":
        cop, col, imm = expr[1]
        cond = bs[col] and ((cs[col] > imm) if cop == "gt" else (cs[col] < imm))
        return eval_nullable_py(expr[2] if cond else expr[3], cs, bs)
    raise ValueError(op)
