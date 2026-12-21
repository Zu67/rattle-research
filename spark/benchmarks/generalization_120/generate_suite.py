#!/usr/bin/env python3
"""Deterministic Phase 1 Generalization Suite Generator (120 in-grammar + 20 boundary probes).

Seeded strictly from:
  sha256("rattle-phase1-generalization-v1:" + FROZEN_SHA)[:16]
using the pre-registered Phase 1 generalization methodology.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from pathlib import Path
from typing import Any

FROZEN_SHA = "605653657b8345a346f557f8728c1c8d5a1d4d96"
SEED_HEX16 = hashlib.sha256(f"rattle-phase1-generalization-v1:{FROZEN_SHA}".encode()).hexdigest()[:16]
SEED_INT = int(SEED_HEX16, 16)
BT = chr(96)

# Normalized SQL strings from the prior Round-1 blind unseen audit (U01-U20)
# to guarantee zero overlap.
U01_U20_SQL = [
    "SELECT CASE WHEN row_cnt > chunk THEN (val_row + out_valid) * 2 ELSE val_row - chunk END AS res FROM t",
    "SELECT (ovf + nchunks) - (bytes * encoded) AS res FROM t",
    "SELECT ((tile_idx <= k) AND (NOT (nrows = 0))) OR (k IS NULL) AS res FROM t",
    "SELECT CASE WHEN x < 0 THEN (x * 3) - 1 ELSE (x + 7) * 2 END AS res FROM t",
    "SELECT CASE WHEN p >= q THEN (p - r) + (q * 2) ELSE (r - p) + 5 END AS res FROM t",
    "SELECT CASE WHEN c1 > c2 THEN c3 + c4 WHEN c2 = c5 THEN c1 - c3 ELSE c4 * c5 END AS res FROM t",
    "SELECT ((v0 + v1) - (v2 + v3)) + ((v4 - v5) + (v6 - v7)) AS res FROM t",
    "SELECT CASE WHEN b1 > b2 THEN (b1 - b3) + 1L ELSE (b2 + b3) * 2L END AS res FROM t",
    "SELECT ((m1 < m2) AND (m3 >= m4)) OR ((m1 != m4) AND (NOT (m2 <= 0))) OR ((m3 IS NULL) AND (m1 IS NOT NULL)) AS res FROM t",
    "SELECT CASE WHEN gate > 0 THEN safe_v + 1 ELSE (boom + 1) * 2 END AS res FROM t",
    "SELECT CASE WHEN (k1 + 1) > 0 THEN k2 + 10 ELSE k3 - 10 END AS res FROM t",
    "SELECT (n1 + n2) + 1 AS res FROM t",
    "SELECT (s1 > 0) AND ((s2 + 1) > 0) AS res FROM t",
    "SELECT CASE WHEN (a + b) > c THEN ((a - c) * 2) + b WHEN (b - c) <= a THEN (a + c) - (b * 3) ELSE (a * b) + c END AS res FROM t",
    "SELECT CASE WHEN (a > b) AND (c <= d) THEN ((a + b) - (c + d)) * 2 WHEN (a = c) OR (b != d) THEN ((a - d) + (b * 3)) - c ELSE CASE WHEN d > 0 THEN (a + c) - b ELSE (b + d) - a END END AS res FROM t",
]


def norm_sql(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


FORBIDDEN_SQL = {norm_sql(s) for s in U01_U20_SQL}


def lit(val: int, dtype: str) -> str:
    if dtype == "INT64":
        return f"{val}L"
    return f"{val}"


def quote_col(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return f"{BT}{name}{BT}"


def make_int_expr(rng: random.Random, cols: list[str], dtype: str, target_ops: int) -> str:
    """Build a balanced/compound INT32 or INT64 arithmetic expression with ~target_ops ops."""
    if target_ops <= 0:
        return quote_col(rng.choice(cols))
    if target_ops == 1:
        a = quote_col(rng.choice(cols))
        b = quote_col(rng.choice(cols)) if rng.random() < 0.72 else lit(rng.choice([-7, -3, -1, 1, 2, 3, 5, 7, 11, 13, 17]), dtype)
        op = rng.choice(["+", "-", "*"])
        return f"({a} {op} {b})"
    left_ops = rng.randint(0, target_ops - 1)
    right_ops = target_ops - 1 - left_ops
    if rng.random() < 0.12 and target_ops >= 2:
        return f"(-({make_int_expr(rng, cols, dtype, target_ops - 1)}))"
    op = rng.choice(["+", "-", "*"])
    lhs = make_int_expr(rng, cols, dtype, left_ops)
    rhs = make_int_expr(rng, cols, dtype, right_ops)
    return f"({lhs} {op} {rhs})"


def make_cmp(rng: random.Random, int_cols: list[str], dtype: str, force_op: str | None = None, expr_ops: int = 0) -> str:
    op = force_op or rng.choice(["=", "!=", "<", "<=", ">", ">="])
    if expr_ops > 0:
        lo = expr_ops // 2
        ro = expr_ops - lo
        lhs = make_int_expr(rng, int_cols, dtype, lo)
        rhs = make_int_expr(rng, int_cols, dtype, ro) if ro > 0 or rng.random() < 0.7 else lit(rng.choice([-10, -1, 0, 1, 10, 100]), dtype)
    else:
        lhs = quote_col(rng.choice(int_cols))
        rhs = quote_col(rng.choice(int_cols)) if rng.random() < 0.65 else lit(rng.choice([-5, -1, 0, 1, 5, 25, 100]), dtype)
    return f"({lhs} {op} {rhs})"


def make_pred(
    rng: random.Random,
    int_cols: list[str],
    bool_cols: list[str],
    dtype: str,
    depth: int = 2,
    force_cmp: str | None = None,
) -> str:
    if depth <= 0:
        choices = ["cmp", "isnull", "isnotnull"]
        if bool_cols:
            choices.append("bcol")
        pick = "cmp" if force_cmp else rng.choice(choices)
        if pick == "bcol":
            return quote_col(rng.choice(bool_cols))
        if pick == "isnull":
            all_c = int_cols + bool_cols
            return f"({quote_col(rng.choice(all_c))} IS NULL)"
        if pick == "isnotnull":
            all_c = int_cols + bool_cols
            return f"({quote_col(rng.choice(all_c))} IS NOT NULL)"
        return make_cmp(rng, int_cols, dtype, force_op=force_cmp, expr_ops=rng.choice([0, 0, 1]))
    kind = rng.choice(["AND", "OR", "NOT"])
    if kind == "NOT":
        return f"(NOT {make_pred(rng, int_cols, bool_cols, dtype, depth - 1, force_cmp=force_cmp)})"
    lhs = make_pred(rng, int_cols, bool_cols, dtype, depth - 1, force_cmp=force_cmp)
    rhs = make_pred(rng, int_cols, bool_cols, dtype, depth - 1)
    return f"({lhs} {kind} {rhs})"


def gen_stratum_a(rng: random.Random) -> list[dict[str, Any]]:
    """Stratum A (25 cases): Financial & business calculations."""
    cases = []
    domains = [
        ("pricing", ["unit_price", "qty", "disc_bps", "tax_bps", "ship_fee"]),
        ("margin", ["gross_rev", "cogs", "rebate", "promo_amt", "overhead"]),
        ("tier", ["spend", "tier_lo", "tier_hi", "bonus_rate", "flat_credit"]),
        ("fee", ["notional", "fee_rate", "min_fee", "cap_fee", "waiver_amt"]),
        ("risk", ["exposure", "collateral", "haircut", "limit_amt", "penalty"]),
        ("pnl", ["mark_px", "entry_px", "pos_sz", "comm_amt", "carry"]),
        ("tax", ["taxable_inc", "deduction", "bracket_cut", "surtax", "credit_amt"]),
    ]
    for idx in range(25):
        cid = f"P1A_{idx+1:02d}"
        dom_name, base_cols = domains[idx % len(domains)]
        ncols = rng.randint(3, 5)
        cols = base_cols[:ncols]
        dtype = "INT64" if idx % 2 == 1 else "INT32"
        mode = "ANSI" if idx % 2 == 0 else "LEGACY"
        nullable = (idx % 5 != 0)
        has_flag = (idx % 3 == 0)
        flag_col = f"is_vip_{idx}" if has_flag else None
        schema = [{"name": c, "dtype": dtype, "nullable": nullable} for c in cols]
        if flag_col:
            schema.append({"name": flag_col, "dtype": "BOOL", "nullable": nullable})

        c0, c1, c2 = cols[0], cols[1], cols[2]
        c3 = cols[3] if len(cols) > 3 else cols[0]
        c4 = cols[4] if len(cols) > 4 else cols[1]
        k1 = lit(rng.choice([2, 3, 5, 10, 15, 25, 100]), dtype)
        k2 = lit(rng.choice([1, 4, 7, 12, 20, 50]), dtype)
        z = lit(0, dtype)

        pattern = idx % 5
        if pattern == 0:
            cond1 = f"({flag_col} AND ({c0} >= {c1}))" if flag_col else f"(({c0} * {c1}) >= {c2})"
            cond2 = f"(({c0} > {z}) AND ({c2} IS NOT NULL))"
            expr = (
                f"CASE WHEN {cond1} THEN (({c0} - {c2}) * {k1}) + {c3} "
                f"WHEN {cond2} THEN ({c0} * {c1}) - ({c2} + {k2}) "
                f"ELSE ({c3} - {c4}) * {k1} END"
            )
            out_dtype = dtype
        elif pattern == 1:
            expr = (
                f"CASE WHEN {c0} <= {z} THEN {z} "
                f"WHEN ({c0} + {c1}) > {c2} THEN "
                f"CASE WHEN {c3} IS NULL THEN ({c0} - {c2}) * {k1} ELSE (({c0} + {c1}) - {c3}) + {k2} END "
                f"ELSE ({c0} * {k2}) - {c1} END"
            )
            out_dtype = dtype
        elif pattern == 2:
            expr = (
                f"CASE WHEN ({c0} IS NULL) OR ({c1} IS NULL) THEN ({c2} - {k1}) "
                f"WHEN ({c0} - {c1}) >= {z} THEN (({c0} - {c1}) * {c2}) - ({c3} + {k2}) "
                f"ELSE (({c1} - {c0}) * {k1}) + {c4} END"
            )
            out_dtype = dtype
        elif pattern == 3:
            bcond = f"({flag_col} OR ({c0} > {c1}))" if flag_col else f"(({c0} - {c1}) > {c2})"
            expr = (
                f"({bcond} AND (({c2} + {c3}) <= ({c0} * {k1}))) "
                f"OR (({c4} IS NOT NULL) AND ({c4} != {z}))"
            )
            out_dtype = "BOOL"
        else:
            expr = (
                f"CASE WHEN {c0} < {c1} THEN ({c0} * {k1}) - {c2} "
                f"WHEN ({c0} >= {c1}) AND ({c0} <= {c2}) THEN (({c0} - {c1}) * {k2}) + {c3} "
                f"WHEN ({c0} > {c2}) AND ({c3} != {z}) THEN (({c0} + {c3}) - {c4}) * {k1} "
                f"ELSE ({c0} - {c4}) + {k2} END"
            )
            out_dtype = dtype

        cases.append({
            "id": cid,
            "stratum": "A",
            "category": f"financial_{dom_name}",
            "mode": mode,
            "expected_out_dtype": out_dtype,
            "schema": schema,
            "sql": f"SELECT {expr} AS out_val FROM t",
        })
    return cases


def gen_stratum_b(rng: random.Random) -> list[dict[str, Any]]:
    """Stratum B (20 cases): Nested CASE (2-5 levels) & Kleene 3VL + short-circuit traps."""
    cases = []
    for idx in range(20):
        cid = f"P1B_{idx+1:02d}"
        dtype = "INT64" if idx % 2 == 1 else "INT32"
        mode = "ANSI" if idx % 2 == 0 else "LEGACY"
        nullable = True
        schema = [
            {"name": "x1", "dtype": dtype, "nullable": nullable},
            {"name": "x2", "dtype": dtype, "nullable": nullable},
            {"name": "x3", "dtype": dtype, "nullable": nullable},
            {"name": "b1", "dtype": "BOOL", "nullable": nullable},
            {"name": "b2", "dtype": "BOOL", "nullable": nullable},
        ]
        k1 = lit(rng.choice([2, 3, 5, 7]), dtype)
        k2 = lit(rng.choice([1, 4, 9, 11]), dtype)
        z = lit(0, dtype)

        if idx < 5:
            levels = 2 + (idx % 4)
            expr = f"((x1 + x2) - {k1})"
            for lv in range(levels):
                cond = make_pred(rng, ["x1", "x2", "x3"], ["b1", "b2"], dtype, depth=1)
                then_e = f"((x{(lv % 3)+1} * {k1}) + {lit(lv + 1, dtype)})"
                expr = f"CASE WHEN {cond} THEN {then_e} ELSE {expr} END"
            out_dtype = dtype
        elif idx < 10:
            c1 = make_pred(rng, ["x1", "x2", "x3"], ["b1", "b2"], dtype, depth=1)
            c2 = make_pred(rng, ["x1", "x2", "x3"], ["b1", "b2"], dtype, depth=1)
            c3 = make_pred(rng, ["x1", "x2", "x3"], ["b1", "b2"], dtype, depth=1)
            expr = (
                f"CASE WHEN ({c1} AND b1) THEN "
                f"CASE WHEN ({c2} OR (NOT b2)) THEN (x1 >= x2) ELSE (x3 IS NOT NULL) END "
                f"WHEN (b2 IS NULL) THEN ({c3} AND (x1 != {z})) "
                f"ELSE (NOT (b1 OR (x2 <= {z}))) END"
            )
            out_dtype = "BOOL"
        elif idx < 15:
            trap = idx - 10
            if trap == 0:
                expr = f"(b1 AND (((x1 + x2) * {k1}) > x3)) OR ((NOT b2) AND (x1 IS NULL))"
                out_dtype = "BOOL"
            elif trap == 1:
                expr = f"(b1 OR (((x1 * x2) + x3) >= {z})) AND (b2 OR (x2 IS NOT NULL))"
                out_dtype = "BOOL"
            elif trap == 2:
                expr = f"CASE WHEN (x1 + (x2 * x3)) > {z} THEN (x1 - x2) ELSE (x2 + x3) END"
                out_dtype = dtype
            elif trap == 3:
                expr = f"CASE WHEN (b1 AND (x1 > {z})) THEN (x1 + x2) WHEN (b2 OR (x2 <= {z})) THEN (x2 - x3) END"
                out_dtype = dtype
            else:
                expr = (
                    f"((NOT (b1 AND b2)) OR ((x1 + x2) < x3)) "
                    f"AND ((CASE WHEN b1 THEN x1 ELSE x2 END) >= {z})"
                )
                out_dtype = "BOOL"
        else:
            expr = (
                f"CASE WHEN b1 IS NULL THEN "
                f"CASE WHEN x1 IS NULL THEN (x2 + {k1}) "
                f"ELSE CASE WHEN x1 > {z} THEN (x1 * {k2}) - x3 "
                f"ELSE CASE WHEN b2 THEN (x3 - x1) ELSE (x2 * {k1}) END END END "
                f"WHEN b1 AND (NOT b2) THEN "
                f"CASE WHEN (x1 + x2) >= x3 THEN (x1 - x3) + {k2} ELSE (x2 - x1) END "
                f"ELSE CASE WHEN (x3 != {z}) THEN (x1 + x2) + x3 ELSE {z} END END"
            )
            out_dtype = dtype

        cases.append({
            "id": cid,
            "stratum": "B",
            "category": "nested_case_kleene",
            "mode": mode,
            "expected_out_dtype": out_dtype,
            "schema": schema,
            "sql": f"SELECT {expr} AS out_val FROM t",
        })
    return cases


def gen_stratum_c(rng: random.Random) -> list[dict[str, Any]]:
    """Stratum C (20 cases = 10 paired ANSI/LEGACY): Signed boundary & overflow traps."""
    paired_templates = [
        ("INT32", "INT32", [("u", "INT32", True), ("v", "INT32", True)],
         "CASE WHEN u < 0 THEN (-u) + v ELSE (u + 2147483647) - v END"),
        ("INT64", "INT64", [("u", "INT64", True), ("v", "INT64", True)],
         "CASE WHEN u <= 0L THEN (-u) - v ELSE (u * 2L) + v END"),
        ("INT32", "INT32", [("guard", "INT32", True), ("a", "INT32", True), ("b", "INT32", True)],
         "CASE WHEN guard >= 0 THEN (a - b) ELSE ((a + 2147483647) * 3) + b END"),
        ("INT64", "INT64", [("ok", "BOOL", True), ("a", "INT64", True), ("b", "INT64", True)],
         "CASE WHEN ok THEN (a + 1L) ELSE (a * 9223372036854775807L) - b END"),
        ("INT32", "INT32", [("lft", "INT32", True), ("rgt", "INT32", True), ("mul_c", "INT32", True)],
         "lft + (rgt * mul_c)"),
        ("INT64", "BOOL", [("lft", "INT64", True), ("rgt", "INT64", True), ("lim", "INT64", True)],
         "(lft + (rgt * 4L)) >= lim"),
        ("INT32", "BOOL", [("flag", "BOOL", True), ("a", "INT32", True), ("b", "INT32", True)],
         "(flag AND ((a + b) > 0)) OR ((NOT flag) AND (a <= 2147483647))"),
        ("INT32", "INT32", [("a", "INT32", True), ("b", "INT32", True), ("c", "INT32", True)],
         "CASE WHEN (a + b) < c THEN (a - 1) WHEN (b * c) > a THEN (b + 1) ELSE c END"),
        ("INT64", "INT64", [("a", "INT64", True), ("b", "INT64", True)],
         "CASE WHEN a = (-9223372036854775807L - 1L) THEN b ELSE (a - b) - 1L END"),
        ("INT32", "INT32", [("a", "INT32", False), ("b", "INT32", False), ("c", "INT32", False)],
         "CASE WHEN (a = 2147483647) OR (a = (-2147483647 - 1)) THEN (b - c) ELSE (a * b) + c END"),
    ]
    cases = []
    idx = 0
    for in_dt, out_dt, cols, expr in paired_templates:
        schema = [{"name": n, "dtype": dt, "nullable": nul} for n, dt, nul in cols]
        for mode in ("ANSI", "LEGACY"):
            idx += 1
            cases.append({
                "id": f"P1C_{idx:02d}",
                "stratum": "C",
                "category": f"overflow_pair_{(idx + 1) // 2:02d}",
                "mode": mode,
                "expected_out_dtype": out_dt,
                "schema": schema,
                "sql": f"SELECT {expr} AS out_val FROM t",
            })
    return cases


def gen_stratum_d(rng: random.Random) -> list[dict[str, Any]]:
    """Stratum D (15 cases): Complex predicates covering <=, >=, !=, =, <, >, BOOL inputs & outputs."""
    cmp_ops = ["<=", ">=", "!=", "=", "<", ">"]
    cases = []
    for idx in range(15):
        cid = f"P1D_{idx+1:02d}"
        dtype = "INT64" if idx % 2 == 1 else "INT32"
        mode = "ANSI" if idx % 2 == 0 else "LEGACY"
        nullable = (idx % 4 != 0)
        int_cols = [f"p{j}" for j in range(1, rng.randint(4, 6))]
        bool_cols = [f"f{j}" for j in range(1, rng.randint(2, 4))]
        schema = [{"name": c, "dtype": dtype, "nullable": nullable} for c in int_cols] + [
            {"name": b, "dtype": "BOOL", "nullable": nullable} for b in bool_cols
        ]
        op1 = cmp_ops[idx % len(cmp_ops)]
        op2 = cmp_ops[(idx + 2) % len(cmp_ops)]
        op3 = cmp_ops[(idx + 4) % len(cmp_ops)]
        p1 = make_cmp(rng, int_cols, dtype, force_op=op1, expr_ops=rng.choice([0, 1, 2]))
        p2 = make_cmp(rng, int_cols, dtype, force_op=op2, expr_ops=rng.choice([0, 1]))
        p3 = make_cmp(rng, int_cols, dtype, force_op=op3, expr_ops=rng.choice([0, 1]))
        b0 = bool_cols[0]
        b1 = bool_cols[-1]
        if idx % 3 == 0:
            expr = f"(({p1} AND {p2}) OR ((NOT {p3}) AND {b0})) AND ({b1} OR ({int_cols[0]} IS NOT NULL))"
        elif idx % 3 == 1:
            expr = f"(NOT ({p1} OR ({int_cols[-1]} IS NULL))) OR ({p2} AND ({p3} OR (NOT {b0})))"
        else:
            expr = f"(({p1} AND (NOT {b0})) OR ({p2} AND {b1})) AND ((NOT ({int_cols[1]} IS NULL)) OR {p3})"
        cases.append({
            "id": cid,
            "stratum": "D",
            "category": "complex_predicates",
            "mode": mode,
            "expected_out_dtype": "BOOL",
            "schema": schema,
            "sql": f"SELECT {expr} AS out_val FROM t",
        })
    return cases


def gen_stratum_e(rng: random.Random) -> list[dict[str, Any]]:
    """Stratum E (25 cases): Depth & arity sweep (1-10 cols, 10-50 ops; >=2 per arity 1-10)."""
    arities = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 6, 7, 8, 9, 10]
    target_ops_list = [
        10, 16, 11, 22, 12, 28, 14, 34, 15, 38,
        18, 42, 20, 44, 16, 36, 19, 40, 24, 46,
        26, 30, 32, 42, 48,
    ]
    cases = []
    for idx in range(25):
        cid = f"P1E_{idx+1:02d}"
        arity = arities[idx]
        target_ops = target_ops_list[idx]
        dtype = "INT64" if idx % 2 == 1 else "INT32"
        mode = "ANSI" if idx % 2 == 0 else "LEGACY"
        nullable = (idx % 3 != 0)
        cols = [f"c{j}" for j in range(arity)]
        schema = [{"name": c, "dtype": dtype, "nullable": nullable} for c in cols]

        def combine_all(col_list: list[str]) -> str:
            if len(col_list) == 1:
                return col_list[0]
            mid = len(col_list) // 2
            op = rng.choice(["+", "-", "*"])
            return f"({combine_all(col_list[:mid])} {op} {combine_all(col_list[mid:])})"

        base = combine_all(cols)
        rem_ops = max(1, target_ops - max(0, arity - 1))

        if idx % 3 == 0:
            extra = make_int_expr(rng, cols, dtype, max(1, rem_ops - 1))
            op = rng.choice(["+", "-"])
            expr = f"({base} {op} {extra})"
            out_dtype = dtype
        elif idx % 3 == 1:
            branch_ops = max(2, (rem_ops - 5) // 3)
            c1 = make_cmp(rng, cols, dtype, expr_ops=max(1, branch_ops // 2))
            c2 = make_cmp(rng, cols, dtype, expr_ops=max(1, branch_ops // 2))
            t1 = f"({base} + {make_int_expr(rng, cols, dtype, branch_ops)})"
            t2 = make_int_expr(rng, cols, dtype, branch_ops)
            el = make_int_expr(rng, cols, dtype, branch_ops)
            expr = f"CASE WHEN {c1} THEN {t1} WHEN {c2} THEN {t2} ELSE {el} END"
            out_dtype = dtype
        else:
            half = max(2, (rem_ops - 4) // 2)
            p1 = f"({base} {rng.choice(['>', '>=', '<', '<=', '=', '!='])} {make_int_expr(rng, cols, dtype, half)})"
            p2 = f"({make_int_expr(rng, cols, dtype, max(1, half // 2))} {rng.choice(['<', '<=', '>', '>='])} {make_int_expr(rng, cols, dtype, max(1, half - half // 2))})"
            p3 = f"({cols[0]} IS NOT NULL)"
            expr = f"(({p1} AND {p2}) OR (NOT {p3}))"
            out_dtype = "BOOL"

        cases.append({
            "id": cid,
            "stratum": "E",
            "category": f"scale_a{arity:02d}_t{target_ops:02d}",
            "mode": mode,
            "expected_out_dtype": out_dtype,
            "schema": schema,
            "sql": f"SELECT {expr} AS out_val FROM t",
        })
    return cases


def gen_stratum_f(rng: random.Random) -> list[dict[str, Any]]:
    """Stratum F (15 cases): Identifier-collision stress (unseen internal Rattle/AnTT names)."""
    ident_sets = [
        (["len", "result", "n", "i"], "INT32", "ANSI", "INT32"),
        (["lane", "tile", "mask", "ncols"], "INT64", "LEGACY", "INT64"),
        (["known", "args", "now", "over"], "INT32", "ANSI", "INT32"),
        (["eval_tile8", "run_batch", "v_add", "err"], "INT64", "ANSI", "INT64"),
        (["Chunk", "Bytes", "Out_Valid", "Ovf"], "INT32", "LEGACY", "INT32"),
        (["chunk", "bytes", "k", "nrows"], "INT64", "ANSI", "BOOL"),
        (["out_valid", "encoded", "mask", "lane"], "INT32", "ANSI", "INT32"),
        (["result", "len", "tile", "n"], "INT32", "LEGACY", "BOOL"),
        (["i", "k", "n", "ncols"], "INT64", "LEGACY", "INT64"),
        (["row", "col", "val", "acc"], "INT32", "ANSI", "INT32"),
        (["tmp", "ctx", "spec", "proof"], "INT64", "ANSI", "INT64"),
        (["bits", "valid", "active", "take"], "INT32", "LEGACY", "BOOL"),
        (["src", "dst", "buf", "hdr"], "INT32", "ANSI", "INT32"),
        (["u8", "i32", "i64", "usize"], "INT64", "LEGACY", "INT64"),
        (["out", "res", "ret", "status"], "INT32", "ANSI", "INT32"),
    ]
    cases = []
    for idx, (names, dtype, mode, out_dtype) in enumerate(ident_sets):
        cid = f"P1F_{idx+1:02d}"
        nullable = (idx % 3 != 0)
        schema = [{"name": nm, "dtype": dtype, "nullable": nullable} for nm in names]
        c0, c1, c2, c3 = [f"{BT}{nm}{BT}" if idx % 4 == 0 else nm for nm in names]
        k1 = lit(rng.choice([2, 3, 5, 7]), dtype)
        z = lit(0, dtype)
        if out_dtype == "BOOL":
            expr = f"(({c0} >= {c1}) AND ({c2} != {z})) OR (({c3} IS NULL) AND ({c0} <= {c2}))"
        elif idx % 3 == 0:
            expr = f"({c0} + {c1}) - ({c2} * {k1})"
        elif idx % 3 == 1:
            expr = f"CASE WHEN {c0} > {c1} THEN ({c2} + {c3}) * {k1} ELSE ({c0} - {c3}) + {c1} END"
        else:
            expr = f"CASE WHEN ({c0} IS NOT NULL) AND ({c1} <= {c2}) THEN ({c0} - {c1}) ELSE ({c2} + {c3}) END"
        cases.append({
            "id": cid,
            "stratum": "F",
            "category": "ident_collision",
            "mode": mode,
            "expected_out_dtype": out_dtype,
            "schema": schema,
            "sql": f"SELECT {expr} AS out_val FROM t",
        })
    return cases


def gen_boundary_probes() -> list[dict[str, Any]]:
    """20 out-of-grammar boundary probes (§2.6, NOT counted in 95% denominator)."""
    big_ops = " + ".join([f"(a * {(i % 5) + 1})" for i in range(28)])
    return [
        {"id": "B01", "kind": "view", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "setup_sql": "CREATE OR REPLACE TEMP VIEW v_probe AS SELECT a, b FROM t",
         "sql": "SELECT a + b AS out_val FROM v_probe"},
        {"id": "B02", "kind": "cte", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "WITH c AS (SELECT a + 1 AS x, b FROM t) SELECT x * b AS out_val FROM c"},
        {"id": "B03", "kind": "subquery", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT s.x - s.b AS out_val FROM (SELECT a + 2 AS x, b FROM t) s"},
        {"id": "B04", "kind": "where_filter", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT a + b AS out_val FROM t WHERE a > 0"},
        {"id": "B05", "kind": "multi_output", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT a + b AS s, a - b AS d FROM t"},
        {"id": "B06", "kind": "duplicate_alias", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT a + 1 AS x, b + 2 AS x FROM t"},
        {"id": "B07", "kind": "explicit_cast", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT64", "nullable": True}],
         "sql": "SELECT CAST(a AS BIGINT) + b AS out_val FROM t"},
        {"id": "B08", "kind": "mixed_width_arith", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT64", "nullable": True}],
         "sql": "SELECT a + b AS out_val FROM t"},
        {"id": "B09", "kind": "division", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT a / b AS out_val FROM t"},
        {"id": "B10", "kind": "modulo", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT a % b AS out_val FROM t"},
        {"id": "B11", "kind": "null_safe_eq", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT a <=> b AS out_val FROM t"},
        {"id": "B12", "kind": "in_predicate", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT a IN (1, 3, 5) AS out_val FROM t"},
        {"id": "B13", "kind": "between", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT a BETWEEN 1 AND 10 AS out_val FROM t"},
        {"id": "B14", "kind": "coalesce", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT COALESCE(a, b, 0) AS out_val FROM t"},
        {"id": "B15", "kind": "if_nullif", "mode": "ANSI",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}, {"name": "b", "dtype": "INT32", "nullable": True}],
         "sql": "SELECT IF(a > 0, NULLIF(b, 0), a) AS out_val FROM t"},
        {"id": "B16", "kind": "string_col", "mode": "ANSI",
         "schema": [{"name": "s", "dtype": "STRING", "nullable": True}],
         "sql": "SELECT LENGTH(s) AS out_val FROM t"},
        {"id": "B17", "kind": "double_col", "mode": "ANSI",
         "schema": [{"name": "d", "dtype": "DOUBLE", "nullable": True}],
         "sql": "SELECT d + 1.5 AS out_val FROM t"},
        {"id": "B18", "kind": "decimal_col", "mode": "ANSI",
         "schema": [{"name": "m", "dtype": "DECIMAL(10,2)", "nullable": True}],
         "sql": "SELECT m + CAST(1.00 AS DECIMAL(10,2)) AS out_val FROM t"},
        {"id": "B19", "kind": "bool_cmp", "mode": "ANSI",
         "schema": [{"name": "b1", "dtype": "BOOL", "nullable": True}, {"name": "b2", "dtype": "BOOL", "nullable": True}],
         "sql": "SELECT b1 = b2 AS out_val FROM t"},
        {"id": "B20", "kind": "gt_50_ops", "mode": "LEGACY",
         "schema": [{"name": "a", "dtype": "INT32", "nullable": True}],
         "sql": f"SELECT {big_ops} AS out_val FROM t"},
    ]


def main() -> None:
    rng = random.Random(SEED_INT)
    corpus = (
        gen_stratum_a(rng)
        + gen_stratum_b(rng)
        + gen_stratum_c(rng)
        + gen_stratum_d(rng)
        + gen_stratum_e(rng)
        + gen_stratum_f(rng)
    )
    assert len(corpus) == 120, f"Expected 120 cases, got {len(corpus)}"

    seen_pairs: set[tuple[str, str]] = set()
    for c in corpus:
        ns = norm_sql(c["sql"])
        assert ns not in FORBIDDEN_SQL, f"Collision with U01-U20: {c['id']}"
        pair = (ns, c["mode"])
        assert pair not in seen_pairs, f"Duplicate (sql, mode) in corpus: {c['id']}"
        seen_pairs.add(pair)

    by_stratum: dict[str, list[str]] = {}
    for c in corpus:
        by_stratum.setdefault(c["stratum"], []).append(c["id"])
    api_subset: list[str] = []
    quotas = {"A": 4, "B": 3, "C": 3, "D": 3, "E": 4, "F": 3}
    for st, q in quotas.items():
        api_subset.extend(rng.sample(by_stratum[st], q))
    api_subset.sort()

    ansi_n = sum(1 for c in corpus if c["mode"] == "ANSI")
    leg_n = sum(1 for c in corpus if c["mode"] == "LEGACY")
    out_counts = {dt: sum(1 for c in corpus if c["expected_out_dtype"] == dt) for dt in ("INT32", "INT64", "BOOL")}
    null_n = sum(1 for c in corpus if any(col["nullable"] for col in c["schema"]))

    assert abs(ansi_n - leg_n) <= 12, f"ANSI/LEGACY imbalance: {ansi_n}/{leg_n}"
    for dt, cnt in out_counts.items():
        assert cnt >= 18, f"Output dtype {dt} below 15% (18): {cnt}"
    assert null_n >= 72, f"Nullable schemas below 60% (72): {null_n}"

    d_sql = " ".join(c["sql"] for c in corpus if c["stratum"] == "D")
    for op in ["<=", ">=", "!=", " = ", " < ", " > "]:
        assert d_sql.count(op) >= 3, f"Stratum D op {op!r} count < 3: {d_sql.count(op)}"

    out_dir = Path(__file__).resolve().parent
    corpus_payload = {
        "frozen_sha": FROZEN_SHA,
        "seed_hex16": SEED_HEX16,
        "seed_int": SEED_INT,
        "count": len(corpus),
        "balance": {
            "ansi": ansi_n,
            "legacy": leg_n,
            "out_dtypes": out_counts,
            "nullable_schemas": null_n,
        },
        "public_api_subset_20": api_subset,
        "cases": corpus,
    }
    probes = gen_boundary_probes()

    corpus_path = out_dir / "corpus_120.json"
    probes_path = out_dir / "boundary_probes.json"
    corpus_bytes = (json.dumps(corpus_payload, indent=2) + "\n").encode()
    probes_bytes = (json.dumps({"frozen_sha": FROZEN_SHA, "count": len(probes), "probes": probes}, indent=2) + "\n").encode()
    corpus_path.write_bytes(corpus_bytes)
    probes_path.write_bytes(probes_bytes)

    print(f"Generated {len(corpus)} in-grammar cases -> {corpus_path}")
    print(f"  SHA-256(corpus_120.json):      {hashlib.sha256(corpus_bytes).hexdigest()}")
    print(f"Generated {len(probes)} boundary probes -> {probes_path}")
    print(f"  SHA-256(boundary_probes.json): {hashlib.sha256(probes_bytes).hexdigest()}")
    print(f"  Balance: ANSI={ansi_n}, LEGACY={leg_n}, out={out_counts}, nullable={null_n}/120")
    print(f"  Public API subset (20): {api_subset}")


if __name__ == "__main__":
    main()
