#!/usr/bin/env python3
"""Study 4b: Extended Untrusted Range-Lookup & Bucket-Dispatch Rewriter (with Proof Certificates).

Extends Study 4 (range_lookup.py) with:
  (a) Gapped / non-contiguous range factoring:
      - gapped_mode="single_tree": contiguous-run factoring in one balanced threshold tree
        (minimum B + G - 1 compares), paired with verified in-stage CSE (opt_c=True) so
        shared adj is evaluated once per tile.
      - gapped_mode="gated_union": factors common + adj across an entire gapped span as
        add(inner_base, gated_adj), where inner_base has all-constant leaves (zero validity ops)
        and gated_adj dispatches adj on merged non-gap runs and const(0) on gaps.
  (b) Arbitrary constant ELSE const(d_i) via exact 32-bit wrap32 constant-offset adjustment:
      D = wrap32(sum d_i), delta_k = wrap32(D - d_k), preserving exact Spark/Arrow NULL semantics
      while strictly rejecting ELSE col / ELSE NULL / non-constant ELSE.

This pass is UNTRUSTED: every rewrite emits a structured certificate consumed by
emit_range_proof_ext.py to generate machine-checked AnTT equivalence lemmas against
the unmodified original whole-expression specification.
"""
from __future__ import annotations

import sys
from typing import Any

sys.setrecursionlimit(50000)

INT32_MIN = -2147483648
INT32_MAX = 2147483647


def wrap32_py(x: int) -> int:
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x >= 0x80000000 else x


def expr_key(e: Any) -> Any:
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


def is_const(e: Any) -> bool:
    return isinstance(e, list) and len(e) == 2 and e[0] == "const"


def is_const_zero(e: Any) -> bool:
    return is_const(e) and e[1] == 0


def const_val(e: Any) -> int | None:
    return e[1] if is_const(e) else None


def match_range_term(node: Any, allow_nonconst_else_as_d: int | None = None) -> dict | None:
    """Recognize a constant-ELSE range-guarded term on a single column.

    Supported forms (strictly requiring ELSE const(d), with identical d on outer & inner if):
      1. gt_lt:   if (c > lo-1) then (if (c < hi+1) then hit else const(d)) else const(d) -> [lo, hi]
      2. lt_gt:   if (c < hi+1) then (if (c > lo-1) then hit else const(d)) else const(d) -> [lo, hi]
      3. gt_only: if (c > lo-1) then hit else const(d)                                     -> [lo, +inf)
      4. lt_only: if (c < hi+1) then hit else const(d)                                     -> (-inf, hi]

    Non-constant ELSE (col, add, etc. — i.e., nullable ELSE) is strictly rejected unless
    allow_nonconst_else_as_d is explicitly set for the soundness negative control.
    """
    if not (isinstance(node, list) and len(node) == 4 and node[0] == "if"):
        return None
    cmp1, t1, f1 = node[1], node[2], node[3]
    if not (isinstance(cmp1, list) and len(cmp1) == 3 and cmp1[0] in ("gt", "lt")):
        return None

    f1_is_c = is_const(f1)
    if not f1_is_c and allow_nonconst_else_as_d is None:
        return None
    d1 = f1[1] if f1_is_c else allow_nonconst_else_as_d
    op1, col1, imm1 = cmp1[0], cmp1[1], cmp1[2]

    # Check nested bounded interval on the same column
    if isinstance(t1, list) and len(t1) == 4 and t1[0] == "if":
        cmp2, t2, f2 = t1[1], t1[2], t1[3]
        if isinstance(cmp2, list) and len(cmp2) == 3 and cmp2[1] == col1:
            f2_is_c = is_const(f2)
            if (f2_is_c and f2[1] == d1) or (not f2_is_c and allow_nonconst_else_as_d is not None):
                op2, imm2 = cmp2[0], cmp2[2]
                if op1 == "gt" and op2 == "lt":
                    lo, hi = imm1 + 1, imm2 - 1
                    if lo <= hi:
                        return {
                            "col": col1, "lo": lo, "hi": hi, "hit": t2, "else_d": d1,
                            "shape": "gt_lt", "orig": node, "inner": t1,
                            "nonconst_else": (not f1_is_c) or (not f2_is_c),
                        }
                elif op1 == "lt" and op2 == "gt":
                    lo, hi = imm2 + 1, imm1 - 1
                    if lo <= hi:
                        return {
                            "col": col1, "lo": lo, "hi": hi, "hit": t2, "else_d": d1,
                            "shape": "lt_gt", "orig": node, "inner": t1,
                            "nonconst_else": (not f1_is_c) or (not f2_is_c),
                        }

    if op1 == "gt":
        return {
            "col": col1, "lo": imm1 + 1, "hi": None, "hit": t1, "else_d": d1,
            "shape": "gt_only", "orig": node, "inner": None,
            "nonconst_else": not f1_is_c,
        }
    if op1 == "lt":
        return {
            "col": col1, "lo": None, "hi": imm1 - 1, "hit": t1, "else_d": d1,
            "shape": "lt_only", "orig": node, "inner": None,
            "nonconst_else": not f1_is_c,
        }
    return None


def _extract_add_operands(hit: Any) -> list[tuple[Any, Any, bool]]:
    if isinstance(hit, list) and len(hit) == 3 and hit[0] == "add":
        return [(hit[1], hit[2], True), (hit[2], hit[1], False)]
    return []


def _fold_offset_into_hit(hit: Any, delta: int) -> tuple[Any, str]:
    """Fold constant wrap32 offset delta into hit, preserving + adj structure when possible.

    Returns (adjusted_hit, fold_kind) where fold_kind in:
      'none', 'const', 'add_const_l', 'add_const_r', 'wrap_add'.
    """
    if delta == 0:
        return hit, "none"
    if is_const(hit):
        return ["const", wrap32_py(hit[1] + delta)], "const"
    if isinstance(hit, list) and len(hit) == 3 and hit[0] == "add":
        if is_const(hit[1]):
            return ["add", ["const", wrap32_py(hit[1][1] + delta)], hit[2]], "add_const_l"
        if is_const(hit[2]):
            return ["add", hit[1], ["const", wrap32_py(hit[2][1] + delta)]], "add_const_r"
    return ["add", hit, ["const", delta]], "wrap_add"


def _factor_contiguous_runs(segments: list[dict]) -> list[dict]:
    """Factor common additive operands across maximal contiguous non-gap runs of >= 2 buckets."""
    out = []
    i = 0
    n = len(segments)
    while i < n:
        seg = segments[i]
        if seg["is_gap"]:
            out.append({"lo": seg["lo"], "hi": seg["hi"], "kind": "single", "sub_segments": [seg]})
            i += 1
            continue

        best_run = 1
        best_adj_expr = None
        best_bases = None

        for base0, adj0, _ in _extract_add_operands(seg["adj_hit"]):
            ak = expr_key(adj0)
            bases = [(base0, seg)]
            j = i + 1
            while j < n and not segments[j]["is_gap"]:
                found = None
                for basej, adjj, _ in _extract_add_operands(segments[j]["adj_hit"]):
                    if expr_key(adjj) == ak:
                        found = basej
                        break
                if found is None:
                    break
                bases.append((found, segments[j]))
                j += 1
            run_len = len(bases)
            const_cnt = sum(1 for b, _ in bases if is_const(b))
            best_const = sum(1 for b, _ in (best_bases or []) if is_const(b))
            if run_len >= 2 and (run_len > best_run or (run_len == best_run and const_cnt > best_const)):
                best_run = run_len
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


def _factor_gapped_runs(segments: list[dict], default_d: int) -> list[dict]:
    """Factor common additive operands across maximal runs THAT MAY INCLUDE GAPS.

    On a gapped factored run [i..j] with >= 1 gap and >= 2 non-gap buckets sharing adj:
      inner_base maps each bucket to base_k and each gap to const(default_d).
      gated_adj  maps each merged contiguous non-gap run to adj and each gap to const(0).
      ss_expr = add(inner_base, gated_adj).
    On a contiguous run (0 gaps), falls back to standard factored add(inner_base, adj).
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

        best_buckets = 1
        best_end = i
        best_adj_expr = None
        best_entries = None  # list of (base_or_constD, seg)

        for base0, adj0, _ in _extract_add_operands(seg["adj_hit"]):
            ak = expr_key(adj0)
            entries = [(base0, seg)]
            n_buckets = 1
            last_bucket_idx = i
            j = i + 1
            while j < n:
                if segments[j]["is_gap"]:
                    entries.append((["const", default_d], segments[j]))
                    j += 1
                    continue
                found = None
                for basej, adjj, _ in _extract_add_operands(segments[j]["adj_hit"]):
                    if expr_key(adjj) == ak:
                        found = basej
                        break
                if found is None:
                    break
                entries.append((found, segments[j]))
                n_buckets += 1
                last_bucket_idx = j
                j += 1
            # Trim trailing gaps
            entries = entries[: last_bucket_idx - i + 1]
            const_cnt = sum(1 for b, s in entries if (not s["is_gap"]) and is_const(b))
            best_const = sum(1 for b, s in (best_entries or []) if (not s["is_gap"]) and is_const(b))
            if n_buckets >= 2 and (n_buckets > best_buckets or (n_buckets == best_buckets and const_cnt > best_const)):
                best_buckets = n_buckets
                best_end = last_bucket_idx
                best_adj_expr = adj0
                best_entries = entries

        if best_buckets >= 2 and best_entries is not None:
            has_gaps = any(s["is_gap"] for _, s in best_entries)
            out.append({
                "lo": segments[i]["lo"],
                "hi": segments[best_end]["hi"],
                "kind": "gapped_factored" if has_gaps else "factored",
                "adj": best_adj_expr,
                "bases": [b for b, _ in best_entries],
                "sub_segments": [s for _, s in best_entries],
            })
            i = best_end + 1
        else:
            out.append({"lo": seg["lo"], "hi": seg["hi"], "kind": "single", "sub_segments": [seg]})
            i += 1
    return out


def _build_balanced_dispatch(col: int, items: list[tuple[int | None, int | None, Any]]) -> Any:
    if len(items) == 1:
        return items[0][2]
    mid = len(items) // 2
    split_lo = items[mid][0]
    assert split_lo is not None
    left_tree = _build_balanced_dispatch(col, items[:mid])
    right_tree = _build_balanced_dispatch(col, items[mid:])
    return ["if", ["lt", col, split_lo], left_tree, right_tree]


def _build_gated_adj_tree(col: int, sub_segments: list[dict], adj: Any, shift_first_gap: bool = False) -> Any:
    """Build balanced dispatch over merged contiguous non-gap runs (-> adj) vs gaps (-> const(0))."""
    merged: list[tuple[int | None, int | None, Any]] = []
    shifted = False
    for s in sub_segments:
        if s["is_gap"]:
            lo, hi = s["lo"], s["hi"]
            if shift_first_gap and not shifted and lo is not None:
                # Negative control: shift gap start boundary by +1 so one gap element gets adj!
                lo = lo + 1
                shifted = True
            merged.append((lo, hi, ["const", 0]))
        else:
            if merged and merged[-1][2] != ["const", 0]:
                prev_lo, _, prev_e = merged[-1]
                merged[-1] = (prev_lo, s["hi"], prev_e)
            else:
                merged.append((s["lo"], s["hi"], clone_expr(adj)))
    return _build_balanced_dispatch(col, merged)


def build_group_dispatch(
    col: int,
    sorted_terms: list[dict],
    gapped_mode: str = "single_tree",
    mutation: str | None = None,
) -> tuple[Any, dict]:
    """Construct balanced threshold dispatch tree for a sorted disjoint group on column col."""
    total_d = wrap32_py(sum(t["else_d"] for t in sorted_terms))
    if mutation == "neg_wrong_offset_d":
        default_d = wrap32_py(total_d + 1)
    elif mutation == "neg_int32_edge":
        # Deliberately corrupt wrap32 offset by adding 1 on INT32 boundary
        default_d = total_d
    else:
        default_d = total_d

    # Compute adjusted hits for each term
    for t in sorted_terms:
        delta = wrap32_py(total_d - t["else_d"])
        adj_hit, fold_kind = _fold_offset_into_hit(t["hit"], delta)
        t["delta"] = delta
        t["adj_hit"] = adj_hit
        t["fold_kind"] = fold_kind

    # 1. Insert explicit gap segments between non-contiguous intervals
    segments: list[dict] = []
    gap_shifted = False
    for idx, t in enumerate(sorted_terms):
        if idx > 0:
            prev_hi = sorted_terms[idx - 1]["hi"]
            cur_lo = t["lo"]
            if prev_hi is not None and cur_lo is not None and prev_hi + 1 < cur_lo:
                g_lo, g_hi = prev_hi + 1, cur_lo - 1
                if mutation == "neg_wrong_gap_boundary" and gapped_mode == "single_tree" and not gap_shifted:
                    # Shift gap boundary by +1 so one gap element falls into previous bucket!
                    g_lo = g_lo + 1
                    gap_shifted = True
                segments.append({
                    "lo": g_lo,
                    "hi": g_hi,
                    "hit": ["const", default_d],
                    "adj_hit": ["const", default_d],
                    "is_gap": True,
                    "term_idx": None,
                })
        segments.append({
            "lo": t["lo"],
            "hi": t["hi"],
            "hit": t["hit"],
            "adj_hit": t["adj_hit"],
            "is_gap": False,
            "term_idx": idx,
        })

    # 2. Factor common additive operands
    if gapped_mode == "gated_union":
        super_segs = _factor_gapped_runs(segments, default_d)
    else:
        super_segs = _factor_contiguous_runs(segments)

    # 3. Build inner balanced dispatch over super-segments
    super_items: list[tuple[int | None, int | None, Any]] = []
    for ss in super_segs:
        if ss["kind"] == "gapped_factored":
            sub_items = [(s["lo"], s["hi"], b) for b, s in zip(ss["bases"], ss["sub_segments"])]
            inner_base = _build_balanced_dispatch(col, sub_items)
            gated_adj = _build_gated_adj_tree(
                col, ss["sub_segments"], ss["adj"],
                shift_first_gap=(mutation == "neg_wrong_gap_boundary"),
            )
            ss_expr = ["add", inner_base, gated_adj]
        elif ss["kind"] == "factored":
            sub_items = [(s["lo"], s["hi"], b) for b, s in zip(ss["bases"], ss["sub_segments"])]
            inner_base = _build_balanced_dispatch(col, sub_items)
            ss_expr = ["add", inner_base, clone_expr(ss["adj"])]
        else:
            s0 = ss["sub_segments"][0]
            ss_expr = s0["adj_hit"]
        super_items.append((ss["lo"], ss["hi"], ss_expr))

    lo_first = sorted_terms[0]["lo"]
    hi_last = sorted_terms[-1]["hi"]

    if lo_first is None and hi_last is None:
        if len(super_items) >= 2 and super_items[1][0] is not None:
            split0 = super_items[1][0]
            if mutation == "neg_int32_edge":
                split0 = split0 + 1
            left_e = super_items[0][2]
            right_e = _build_balanced_dispatch(col, super_items[1:])
        else:
            # Single factored super-segment covering (-inf, +inf): split at sorted_terms[1]["lo"]
            # so NULL (b_col == false) still falls through to const(default_d) without INT32_MIN-1 underflow!
            assert len(sorted_terms) >= 2 and sorted_terms[1]["lo"] is not None
            split0 = sorted_terms[1]["lo"]
            if mutation == "neg_int32_edge":
                split0 = split0 + 1
            left_e = super_items[0][2]
            right_e = clone_expr(super_items[0][2])
        disp = ["if", ["lt", col, split0], left_e, ["if", ["gt", col, split0 - 1], right_e, ["const", default_d]]]
    else:
        inner = _build_balanced_dispatch(col, super_items)
        disp = inner
        if hi_last is not None:
            hi_cmp = hi_last if mutation == "neg_int32_edge" else (hi_last + 1)
            disp = ["if", ["lt", col, hi_cmp], disp, ["const", default_d]]
        if lo_first is not None:
            lo_cmp = lo_first if (mutation == "neg_int32_edge" and hi_last is None) else (lo_first - 1)
            disp = ["if", ["gt", col, lo_cmp], disp, ["const", default_d]]

    thresholds = sorted({
        t for s in segments for t in (
            ([s["lo"]] if s["lo"] is not None else [])
            + ([s["hi"] + 1] if s["hi"] is not None else [])
        )
    })

    meta = {
        "col": col,
        "gapped_mode": gapped_mode,
        "total_d": total_d,
        "default_d": default_d,
        "has_nonzero_else": any(t["else_d"] != 0 for t in sorted_terms),
        "n_terms": len(sorted_terms),
        "n_gaps": sum(1 for s in segments if s["is_gap"]),
        "n_factored_runs": sum(1 for ss in super_segs if ss["kind"] in ("factored", "gapped_factored")),
        "n_gapped_factored_runs": sum(1 for ss in super_segs if ss["kind"] == "gapped_factored"),
        "sorted_terms": sorted_terms,
        "segments": segments,
        "thresholds": thresholds,
    }
    return disp, meta


def _collect_add_leaves(node: Any) -> list[Any]:
    if isinstance(node, list) and len(node) == 3 and node[0] == "add":
        return _collect_add_leaves(node[1]) + _collect_add_leaves(node[2])
    return [node]


def rewrite_range_lookup_ext(
    expr: Any,
    gapped_mode: str = "single_tree",
    mutation: str | None = None,
) -> dict:
    """Bottom-up extended range-lookup rewrite of expr."""
    certs: dict[int, dict] = {}
    next_cid = [0]
    stats = {
        "groups_rewritten": 0,
        "terms_rewritten": 0,
        "factored_runs": 0,
        "gapped_factored_runs": 0,
        "gaps_inserted": 0,
        "nonzero_else_groups": 0,
        "overlapping_rejected": 0,
        "nonconst_else_rejected": 0,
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
            return node, alloc_cert({"tag": "leaf", "orig": node, "rew": node})

        if op == "if":
            nt, ct = transform(node[2])
            nf, cf = transform(node[3])
            rew = ["if", node[1], nt, nf]
            return rew, alloc_cert({"tag": "if", "orig": node, "rew": rew, "ct": ct, "cf": cf})

        if op in ("sub", "mul"):
            na, ca = transform(node[1])
            nb, cb = transform(node[2])
            rew = [op, na, nb]
            return rew, alloc_cert({"tag": "binop", "op": op, "orig": node, "rew": rew, "ca": ca, "cb": cb})

        if op == "add":
            leaves = _collect_add_leaves(node)
            allow_nc = 5 if (mut_state["name"] == "neg_else_null_forced_to_d" and not mut_state["fired"]) else None
            matched = [match_range_term(lf, allow_nonconst_else_as_d=allow_nc) for lf in leaves]

            if len(leaves) >= 2 and all(m is not None for m in matched):
                cols = {m["col"] for m in matched}
                if len(cols) == 1:
                    col = next(iter(cols))
                    has_nc = any(m["nonconst_else"] for m in matched)
                    if has_nc and allow_nc is None:
                        stats["nonconst_else_rejected"] += 1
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

                        force_overlap = (
                            (not disjoint)
                            and (mut_state["name"] == "neg_overlap_after_gap_merge")
                            and (not mut_state["fired"])
                        )
                        if not disjoint and not force_overlap:
                            stats["overlapping_rejected"] += 1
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

                        # Recursively transform hit subexpressions
                        hit_cids = []
                        for m in sorted_m:
                            new_hit, hcid = transform(m["hit"])
                            m["hit_orig"] = m["hit"]
                            m["hit"] = new_hit
                            m["hit_cid"] = hcid
                            hit_cids.append(hcid)

                        active_mut = None
                        if mut_state["name"] and not mut_state["fired"]:
                            if mut_state["name"] == "neg_overlap_after_gap_merge" and force_overlap:
                                mut_state["fired"] = True
                            elif mut_state["name"] == "neg_else_null_forced_to_d" and has_nc:
                                mut_state["fired"] = True
                            elif mut_state["name"] in ("neg_wrong_gap_boundary", "neg_wrong_offset_d", "neg_int32_edge"):
                                active_mut = mut_state["name"]
                                mut_state["fired"] = True

                        disp, meta = build_group_dispatch(col, sorted_m, gapped_mode=gapped_mode, mutation=active_mut)
                        stats["groups_rewritten"] += 1
                        stats["terms_rewritten"] += meta["n_terms"]
                        stats["factored_runs"] += meta["n_factored_runs"]
                        stats["gapped_factored_runs"] += meta["n_gapped_factored_runs"]
                        stats["gaps_inserted"] += meta["n_gaps"]
                        if meta["has_nonzero_else"]:
                            stats["nonzero_else_groups"] += 1

                        cid = alloc_cert({
                            "tag": "range_sum",
                            "orig": node,
                            "rew": disp,
                            "col": col,
                            "meta": meta,
                            "hit_cids": hit_cids,
                        })
                        return disp, cid

            na, ca = transform(node[1])
            nb, cb = transform(node[2])
            rew = ["add", na, nb]
            return rew, alloc_cert({"tag": "binop", "op": "add", "orig": node, "rew": rew, "ca": ca, "cb": cb})

        raise ValueError(f"Unsupported node kind: {op}")

    rew, root_cid = transform(expr)
    return {
        "orig": expr,
        "rewritten": rew,
        "fired": stats["groups_rewritten"] > 0,
        "stats": stats,
        "certs": certs,
        "root_cid": root_cid,
        "orig_nodes": count_dag_nodes(expr),
        "rewritten_nodes": count_dag_nodes(rew),
        "mut_fired": mut_state["fired"],
    }
