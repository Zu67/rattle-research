#!/usr/bin/env python3
"""Study 4b: Machine-Checked AnTT Equivalence Proof Emitter for Extended Range-Lookup Rewrites.

Extends Study 4's emit_range_proof.py to prove:
  (a) Gapped range factoring (both single_tree and gated_union add(inner_base, gated_adj)).
  (b) Non-zero constant ELSE const(d_i) via exact 32-bit wrap32 constant-offset adjustment
      D = wrap32(sum d_i), delta_k = wrap32(D - d_k), with exact Spark/Arrow NULL semantics.

All proofs use pure Z and Bool reasoning (0 axioms, 0 admits, 0 escapes) against the
byte-identical unmodified original whole-expression specs.antt.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (HERE, PB / "prestage_simplify", PB.parent / "verified_compiler"):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import emit_equiv_proof as EP
import range_lookup_ext as RLE

Z_OP = {"add": "+ℤ", "sub": "-ℤ", "mul": "*ℤ"}
NCOL = 4
CS = "c0 c1 c2 c3"
BS = "b0 b1 b2 b3"
SARGS = f"{CS} {BS}"


def z_lit(n: int) -> str:
    return N.z(n)


def pred_str(cmp) -> str:
    op, col, imm = cmp
    if op == "gt":
        return f"(b{col} && ltb_ℤ {z_lit(imm)} c{col})"
    return f"(b{col} && ltb_ℤ c{col} {z_lit(imm)})"


def emit_local_rl_specs(rl_expr, rl_order, rl_index, rl_sval) -> str:
    lines = []
    sfun_z = " → ".join(["ℤ"] * NCOL + ["Bool"] * NCOL + ["ℤ"])
    sfun_b = " → ".join(["ℤ"] * NCOL + ["Bool"] * NCOL + ["Bool"])

    def val_ref(node) -> str:
        if node[0] == "col":
            return f"c{node[1]}"
        if node[0] == "const":
            return z_lit(node[1])
        return f"(rl_e_{rl_index[id(node)]} {SARGS})"

    def valid_ref(node) -> str:
        if rl_sval.memo.get(id(node)) is None:
            return "true"
        return f"(rl_ve_{rl_index[id(node)]} {SARGS})"

    for node in rl_order:
        i = rl_index[id(node)]
        op = node[0]
        if op == "col":
            rhs = f"wrapped 32 c{node[1]}"
        elif op == "const":
            rhs = f"wrapped 32 {z_lit(node[1])}"
        elif op in Z_OP:
            rhs = f"wrapped 32 ({val_ref(node[1])} {Z_OP[op]} {val_ref(node[2])})"
        elif op == "if":
            p = pred_str(node[1])
            rhs = f"cond {p} (rl_e_{rl_index[id(node[2])]} {SARGS}) (rl_e_{rl_index[id(node[3])]} {SARGS})"
        else:
            raise ValueError(op)
        lines.append(f"rl_e_{i} : {sfun_z}")
        lines.append(f"rl_e_{i} {SARGS} = {rhs}")

    for node in rl_order:
        i = rl_index[id(node)]
        if rl_sval.memo.get(id(node)) is None:
            continue
        op = node[0]
        if op == "col":
            rhs = f"b{node[1]}"
        elif op in Z_OP:
            a_v = rl_sval.memo.get(id(node[1])) is not None
            b_v = rl_sval.memo.get(id(node[2])) is not None
            if a_v and b_v:
                rhs = f"{valid_ref(node[1])} && {valid_ref(node[2])}"
            elif a_v:
                rhs = valid_ref(node[1]).strip("()")
            else:
                rhs = valid_ref(node[2]).strip("()")
        elif op == "if":
            p = pred_str(node[1])
            rhs = f"cond {p} {valid_ref(node[2])} {valid_ref(node[3])}"
        else:
            raise ValueError(op)
        lines.append(f"rl_ve_{i} : {sfun_b}")
        lines.append(f"rl_ve_{i} {SARGS} = {rhs}")

    root_i = rl_index[id(rl_expr)]
    lines.append(f"rl_case_row : {sfun_z}")
    lines.append(f"rl_case_row {SARGS} = rl_e_{root_i} {SARGS}")
    lines.append(f"rl_valid_row : {sfun_b}")
    if rl_sval.memo.get(id(rl_expr)) is None:
        lines.append(f"rl_valid_row {SARGS} = true")
    else:
        lines.append(f"rl_valid_row {SARGS} = rl_ve_{root_i} {SARGS}")
    lines.append("")
    return "\n".join(lines)


def emit_rl_equiv_lemmas(
    rl_res: dict,
    orig_order, orig_index, orig_sval,
    rl_order, rl_index, rl_sval,
) -> tuple[str, set[str]]:
    certs = rl_res["certs"]
    root_cid = rl_res["root_cid"]

    order_cids: list[int] = []
    seen_cids: set[int] = set()

    def collect(cid: int):
        if cid in seen_cids:
            return
        seen_cids.add(cid)
        c = certs[cid]
        for k in ("ca", "cb", "ct", "cf"):
            if k in c:
                collect(c[k])
        for hcid in c.get("hit_cids", []):
            collect(hcid)
        order_cids.append(cid)

    collect(root_cid)
    mod_imports: set[str] = {"modulo-lt", "modulo-add", "modulo-sub", "modulo-mul"}

    def ov(node) -> str:
        return f"S.e_{orig_index[id(node)]} {SARGS}"

    def rv(node) -> str:
        return f"rl_e_{rl_index[id(node)]} {SARGS}"

    def ob(node) -> str:
        if orig_sval.memo.get(id(node)) is None:
            return "true"
        return f"S.ve_{orig_index[id(node)]} {SARGS}"

    def rb(node) -> str:
        if rl_sval.memo.get(id(node)) is None:
            return "true"
        return f"rl_ve_{rl_index[id(node)]} {SARGS}"

    def is_leaf(n) -> bool:
        return n[0] in ("col", "const")

    def raw_leaf(n) -> str:
        return f"c{n[1]}" if n[0] == "col" else z_lit(n[1])

    def emit_w32_for_orig(order, index, prefix: str, fn_prefix: str) -> list[str]:
        out = []
        for node in order:
            i = index[id(node)]
            kind = node[0]
            if kind == "col":
                inner_e = f"c{node[1]}"
            elif kind == "const":
                inner_e = z_lit(node[1])
            elif kind in Z_OP:
                la = raw_leaf(node[1]) if is_leaf(node[1]) else f"({prefix}e_{index[id(node[1])]} {SARGS})"
                lb = raw_leaf(node[2]) if is_leaf(node[2]) else f"({prefix}e_{index[id(node[2])]} {SARGS})"
                inner_e = f"({la} {Z_OP[kind]} {lb})"
            if kind in ("col", "const") or kind in Z_OP:
                out.append(
                    f"{fn_prefix}_{i} : ({CS} : ℤ) ({BS} : Bool) → wrapped 32 ({prefix}e_{i} {SARGS}) ≡ {prefix}e_{i} {SARGS}\n"
                    f"unfolding {prefix}e_{i}\n"
                    f"{fn_prefix}_{i} {SARGS} = wrap32_idem {inner_e}\n"
                )
            elif kind == "if":
                ia = index[id(node[2])]
                ib = index[id(node[3])]
                out.append(
                    f"{fn_prefix}_{i} : ({CS} : ℤ) ({BS} : Bool) → wrapped 32 ({prefix}e_{i} {SARGS}) ≡ {prefix}e_{i} {SARGS}\n"
                    f"unfolding {prefix}e_{i}\n"
                    f"{fn_prefix}_{i} {SARGS} = wrap32_cond {pred_str(node[1])} ({prefix}e_{ia} {SARGS}) ({prefix}e_{ib} {SARGS}) ({fn_prefix}_{ia} {SARGS}) ({fn_prefix}_{ib} {SARGS})\n"
                )
        return out

    def emit_arith_bridge(op: str, oa, ob_n, ra, rb_n, ha: str, hb: str, unfolds: list[str]) -> str:
        lhs_a = raw_leaf(ra) if is_leaf(ra) else f"({rv(ra)})"
        lhs_b = raw_leaf(rb_n) if is_leaf(rb_n) else f"({rv(rb_n)})"
        rhs_a = raw_leaf(oa) if is_leaf(oa) else f"({ov(oa)})"
        rhs_b = raw_leaf(ob_n) if is_leaf(ob_n) else f"({ov(ob_n)})"

        steps = []
        cur_a, cur_b = lhs_a, lhs_b
        if not (is_leaf(ra) and is_leaf(oa) and ra == oa):
            if is_leaf(ra):
                steps.append(f"sym (rl_inner_{op}_l {cur_a} {cur_b})")
                cur_a = f"({rv(ra)})"
                unfolds.append(f"rl_e_{rl_index[id(ra)]}")
            if is_leaf(oa):
                unfolds.append(f"S.e_{orig_index[id(oa)]}")
                steps.append(f"ap (λ t. wrapped 32 (t {Z_OP[op]} {cur_b})) ({ha})")
                steps.append(f"rl_inner_{op}_l {rhs_a} {cur_b}")
                cur_a = rhs_a
            else:
                steps.append(f"ap (λ t. wrapped 32 (t {Z_OP[op]} {cur_b})) ({ha})")
                cur_a = rhs_a

        if not (is_leaf(rb_n) and is_leaf(ob_n) and rb_n == ob_n):
            if is_leaf(rb_n):
                steps.append(f"sym (rl_inner_{op}_r {cur_a} {cur_b})")
                cur_b = f"({rv(rb_n)})"
                unfolds.append(f"rl_e_{rl_index[id(rb_n)]}")
            if is_leaf(ob_n):
                unfolds.append(f"S.e_{orig_index[id(ob_n)]}")
                steps.append(f"ap (λ t. wrapped 32 ({cur_a} {Z_OP[op]} t)) ({hb})")
                steps.append(f"rl_inner_{op}_r {cur_a} {rhs_b}")
                cur_b = rhs_b
            else:
                steps.append(f"ap (λ t. wrapped 32 ({cur_a} {Z_OP[op]} t)) ({hb})")
                cur_b = rhs_b

        return " ∙ ".join(steps) if steps else "refl"

    def emit_bool_and_bridge(oa, ob_n, ra, rb_n, ha: str, hb: str) -> str:
        ra_v = rl_sval.memo.get(id(ra)) is not None
        rb_v = rl_sval.memo.get(id(rb_n)) is not None
        oa_v = orig_sval.memo.get(id(oa)) is not None
        ob_v = orig_sval.memo.get(id(ob_n)) is not None
        if not ra_v and not rb_v:
            if not oa_v and not ob_v:
                return "refl"
            if oa_v and not ob_v:
                return ha
            if not oa_v and ob_v:
                return hb
            return f"rw (sym ({ha}), sym ({hb})) refl"
        if ra_v and not rb_v:
            if oa_v and not ob_v:
                return ha
            if oa_v and ob_v:
                return f"sym (rl_and_true_r ({rb(ra)})) ∙ ap (λ t. t && true) ({ha}) ∙ ap (λ t. ({ob(oa)}) && t) ({hb})"
            return "grind"
        if not ra_v and rb_v:
            if not oa_v and ob_v:
                return hb
            if oa_v and ob_v:
                return f"ap (λ t. t && ({rb(rb_n)})) ({ha}) ∙ ap (λ t. ({ob(oa)}) && t) ({hb})"
            return "grind"
        if oa_v and ob_v:
            return f"ap (λ t. t && ({rb(rb_n)})) ({ha}) ∙ ap (λ t. ({ob(oa)}) && t) ({hb})"
        if oa_v and not ob_v:
            return f"ap (λ t. ({rb(ra)}) && t) ({hb}) ∙ rl_and_true_r ({rb(ra)}) ∙ ({ha})"
        return f"ap (λ t. t && ({rb(rb_n)})) ({ha}) ∙ ({hb})"

    helpers = [
        "rl_bool_cases : (b : Bool) → (b ≡ true) ⊎ (b ≡ false)",
        "rl_bool_cases true = inl refl",
        "rl_bool_cases false = inr refl",
        "",
        "rl_and_true_r : (b : Bool) → (b && true) ≡ b",
        "rl_and_true_r true = refl",
        "rl_and_true_r false = refl",
        "",
        "rl_and_comm : (a b : Bool) → (a && b) ≡ (b && a)",
        "rl_and_comm true true = refl",
        "rl_and_comm true false = refl",
        "rl_and_comm false true = refl",
        "rl_and_comm false false = refl",
        "",
        "rl_wrap_mod : (b : ℤ) → modulo (wrapped 32 b) (2 ^ 32) ≡ modulo b (2 ^ 32)",
        "unfolding wrapped",
        "rl_wrap_mod b = grind (modulo-lt (2 ^ 32) (grind) b)",
        "",
        "rl_w32_add_zero_l : (x : ℤ) → wrapped 32 (pos 0 +ℤ x) ≡ wrapped 32 x",
        "rl_w32_add_zero_l x = let e : (pos 0 +ℤ x) ≡ x = grind in ap (wrapped 32) e",
        "",
        "rl_w32_add_zero_r : (x : ℤ) → wrapped 32 (x +ℤ pos 0) ≡ wrapped 32 x",
        "rl_w32_add_zero_r x = let e : (x +ℤ pos 0) ≡ x = grind in ap (wrapped 32) e",
        "",
        "rl_w32_add_comm : (a b : ℤ) → wrapped 32 (a +ℤ b) ≡ wrapped 32 (b +ℤ a)",
        "rl_w32_add_comm a b = let e : (a +ℤ b) ≡ (b +ℤ a) = grind in ap (wrapped 32) e",
        "",
    ]
    for op in ("add", "sub", "mul"):
        o = Z_OP[op]
        for side in ("l", "r"):
            a_t, b_t = ("(wrapped 32 a)", "b") if side == "l" else ("a", "(wrapped 32 b)")
            w_arg = "a" if side == "l" else "b"
            helpers += [
                f"rl_inner_{op}_{side} : (a b : ℤ) → wrapped 32 ({a_t} {o} {b_t}) ≡ wrapped 32 (a {o} b)",
                f"rl_inner_{op}_{side} a b =",
                f"    let same : modulo ({a_t} {o} {b_t}) (2 ^ 32) ≡ modulo (a {o} b) (2 ^ 32) =",
                f"      rw (modulo-{op} (2 ^ 32) (grind) {a_t} {b_t}, modulo-{op} (2 ^ 32) (grind) a b, rl_wrap_mod {w_arg}) refl in",
                "    rw same refl",
                "",
            ]

    helpers += [
        "rl_w32_add_assoc : (a b c : ℤ) → wrapped 32 (wrapped 32 (a +ℤ b) +ℤ c) ≡ wrapped 32 (a +ℤ wrapped 32 (b +ℤ c))",
        "rl_w32_add_assoc a b c =",
        "    rl_inner_add_l (a +ℤ b) c",
        "    ∙ ap (wrapped 32) (let e : ((a +ℤ b) +ℤ c) ≡ (a +ℤ (b +ℤ c)) = grind in e)",
        "    ∙ sym (rl_inner_add_r a (b +ℤ c))",
        "",
        "rl_w32_add_const_r : (x a b : ℤ) → wrapped 32 (wrapped 32 (x +ℤ a) +ℤ wrapped 32 b) ≡ wrapped 32 (x +ℤ wrapped 32 (a +ℤ b))",
        "rl_w32_add_const_r x a b = rl_inner_add_r (wrapped 32 (x +ℤ a)) b ∙ rl_w32_add_assoc x a b",
        "",
        "rl_w32_add_const_l : (a x b : ℤ) → wrapped 32 (wrapped 32 a +ℤ wrapped 32 (x +ℤ b)) ≡ wrapped 32 (x +ℤ wrapped 32 (a +ℤ b))",
        "rl_w32_add_const_l a x b =",
        "    rl_w32_add_comm (wrapped 32 a) (wrapped 32 (x +ℤ b))",
        "    ∙ rl_w32_add_const_r x b a",
        "    ∙ ap (λ t. wrapped 32 (x +ℤ t)) (rl_w32_add_comm b a)",
        "",
        "rl_w32_add_fold_l : (a b c : ℤ) → wrapped 32 (wrapped 32 (a +ℤ b) +ℤ c) ≡ wrapped 32 (wrapped 32 (a +ℤ c) +ℤ b)",
        "rl_w32_add_fold_l a b c =",
        "    rl_inner_add_l (a +ℤ b) c",
        "    ∙ ap (wrapped 32) (let e : ((a +ℤ b) +ℤ c) ≡ ((a +ℤ c) +ℤ b) = grind in e)",
        "    ∙ sym (rl_inner_add_l (a +ℤ c) b)",
        "",
    ]

    w32_orig = emit_w32_for_orig(orig_order, orig_index, "S.", "rl_w32_orig")
    lemmas: list[str] = []

    def prove_cmp_on_interval(col: int, op: str, imm: int, a: int | None, b: int | None) -> tuple[bool | None, str]:
        if op == "gt":
            if a is not None and imm < a:
                return True, f"(let h : ltb_ℤ {z_lit(imm)} c{col} ≡ true = grind only (hlo) in h)"
            if b is not None and b <= imm:
                return False, f"(let h : ltb_ℤ {z_lit(imm)} c{col} ≡ false = grind only (hhi) in h)"
            return None, "grind"
        else:
            if b is not None and b + 1 <= imm:
                return True, f"(let h : ltb_ℤ c{col} {z_lit(imm)} ≡ true = grind only (hhi) in h)"
            if a is not None and imm <= a:
                return False, f"(let h : ltb_ℤ c{col} {z_lit(imm)} ≡ false = grind only (hlo) in h)"
            return None, "grind"

    def emit_rl_orig_struct_eq(r_n, o_n, is_val: bool, unfolds: list[str]) -> str:
        ri, oi = rl_index[id(r_n)], orig_index[id(o_n)]
        if is_val:
            unfolds.append(f"rl_e_{ri}")
            unfolds.append(f"S.e_{oi}")
            if r_n[0] in ("col", "const"):
                return "refl"
            if r_n[0] in Z_OP:
                p1 = emit_rl_orig_struct_eq(r_n[1], o_n[1], True, unfolds)
                p2 = emit_rl_orig_struct_eq(r_n[2], o_n[2], True, unfolds)
                return emit_arith_bridge(r_n[0], o_n[1], o_n[2], r_n[1], r_n[2], p1, p2, unfolds)
            if r_n[0] == "if":
                pt = emit_rl_orig_struct_eq(r_n[2], o_n[2], True, unfolds)
                pf = emit_rl_orig_struct_eq(r_n[3], o_n[3], True, unfolds)
                return f"elim (rl_bool_cases {pred_str(r_n[1])}) [ inl ht ↦ rw ht ({pt}) | inr hf ↦ rw hf ({pf}) ]"
            return "refl"
        else:
            rv_tr = rl_sval.memo.get(id(r_n)) is not None
            ov_tr = orig_sval.memo.get(id(o_n)) is not None
            if not rv_tr and not ov_tr:
                return "refl"
            if rv_tr:
                unfolds.append(f"rl_ve_{ri}")
            if ov_tr:
                unfolds.append(f"S.ve_{oi}")
            if r_n[0] in ("col", "const"):
                return "refl"
            if r_n[0] in Z_OP:
                p1 = emit_rl_orig_struct_eq(r_n[1], o_n[1], False, unfolds)
                p2 = emit_rl_orig_struct_eq(r_n[2], o_n[2], False, unfolds)
                return emit_bool_and_bridge(o_n[1], o_n[2], r_n[1], r_n[2], p1, p2)
            if r_n[0] == "if":
                pt = emit_rl_orig_struct_eq(r_n[2], o_n[2], False, unfolds)
                pf = emit_rl_orig_struct_eq(r_n[3], o_n[3], False, unfolds)
                return f"elim (rl_bool_cases {pred_str(r_n[1])}) [ inl ht ↦ rw ht ({pt}) | inr hf ↦ rw hf ({pf}) ]"
            return "refl"

    def emit_range_sum_proof(cid: int, c: dict):
        orig_tree = c["orig"]
        disp = c["rew"]
        col = c["col"]
        meta = c["meta"]
        total_d: int = meta["total_d"]
        thresholds: list[int] = meta["thresholds"]
        term_by_orig_id = {id(m["orig"]): m for m in meta["sorted_terms"]}

        intervals: list[tuple[int | None, int | None]] = []
        if not thresholds:
            intervals.append((None, None))
        else:
            intervals.append((None, thresholds[0] - 1))
            for idx in range(len(thresholds) - 1):
                intervals.append((thresholds[idx], thresholds[idx + 1] - 1))
            intervals.append((thresholds[-1], None))

        # --- b_col == false ---
        def prove_orig_const_bfalse(u, is_val: bool, unfolds: list[str]) -> tuple[int, str]:
            ui = orig_index[id(u)]
            if is_val:
                unfolds.append(f"S.e_{ui}")
            elif orig_sval.memo.get(id(u)) is not None:
                unfolds.append(f"S.ve_{ui}")
            if id(u) in term_by_orig_id:
                f_n = u[3]
                if not RLE.is_const(f_n):
                    return 0, "grind"
                d_val = f_n[1]
                if is_val:
                    if is_leaf(f_n):
                        unfolds.append(f"S.e_{orig_index[id(f_n)]}")
                    return d_val, "rw hbf refl"
                else:
                    if orig_sval.memo.get(id(u)) is None:
                        return d_val, "refl"
                    if orig_sval.memo.get(id(f_n)) is not None:
                        unfolds.append(f"S.ve_{orig_index[id(f_n)]}")
                    return d_val, "rw hbf refl"
            assert u[0] == "add"
            dL, pL = prove_orig_const_bfalse(u[1], is_val, unfolds)
            dR, pR = prove_orig_const_bfalse(u[2], is_val, unfolds)
            dS = RLE.wrap32_py(dL + dR)
            if is_val:
                return dS, (
                    f"let hL : {ov(u[1])} ≡ wrapped 32 {z_lit(dL)} = {pL} in "
                    f"let hR : {ov(u[2])} ≡ wrapped 32 {z_lit(dR)} = {pR} in "
                    f"rw (hL, hR) refl"
                )
            else:
                if orig_sval.memo.get(id(u)) is None:
                    return dS, "refl"
                a_v = orig_sval.memo.get(id(u[1])) is not None
                b_v = orig_sval.memo.get(id(u[2])) is not None
                if a_v and b_v:
                    return dS, f"let hL : {ob(u[1])} ≡ true = {pL} in let hR : {ob(u[2])} ≡ true = {pR} in rw (hL, hR) refl"
                return dS, (pL if a_v else pR)

        def prove_disp_const_bfalse(d, is_val: bool, unfolds: list[str], top: bool = True) -> str:
            di = rl_index[id(d)]
            if is_val:
                unfolds.append(f"rl_e_{di}")
            elif rl_sval.memo.get(id(d)) is not None:
                unfolds.append(f"rl_ve_{di}")
            if RLE.is_const(d) and d[1] == total_d:
                return "refl"
            if d[0] == "if" and d[1][1] == col:
                pF = prove_disp_const_bfalse(d[3], is_val, unfolds, top=False)
                if pF == "refl":
                    return "rw hbf refl" if top else "refl"
                return f"rw hbf ({pF})" if top else pF
            return "grind"

        for is_val, kind_ch, tgt_l, tgt_r, const_t in (
            (True, "v", rv(disp), ov(orig_tree), f"wrapped 32 {z_lit(total_d)}"),
            (False, "b", rb(disp), ob(orig_tree), "true"),
        ):
            unfolds: list[str] = []
            pd = prove_disp_const_bfalse(disp, is_val, unfolds)
            _, po = prove_orig_const_bfalse(orig_tree, is_val, unfolds)
            u_line = f"unfolding {' '.join(dict.fromkeys(unfolds))}\n" if unfolds else ""
            lemmas.append(
                f"rs_{cid}_{kind_ch}_bf : ({CS} : ℤ) ({BS} : Bool) (hbf : b{col} ≡ false) → {tgt_l} ≡ {tgt_r}\n"
                f"{u_line}"
                f"rs_{cid}_{kind_ch}_bf {SARGS} hbf =\n"
                f"    let hd : {tgt_l} ≡ {const_t} = {pd} in\n"
                f"    let ho : {tgt_r} ≡ {const_t} = {po} in\n"
                f"    hd ∙ sym ho\n"
            )

        # --- Per-interval J = [a, b] with b_col == true ---
        sargs_j = " ".join(["true" if tok == f"b{col}" else tok for tok in SARGS.split()])
        def ovj(n) -> str: return f"S.e_{orig_index[id(n)]} {sargs_j}"
        def rvj(n) -> str: return f"rl_e_{rl_index[id(n)]} {sargs_j}"
        def obj(n) -> str: return "true" if orig_sval.memo.get(id(n)) is None else f"S.ve_{orig_index[id(n)]} {sargs_j}"
        def rbj(n) -> str: return "true" if rl_sval.memo.get(id(n)) is None else f"rl_ve_{rl_index[id(n)]} {sargs_j}"

        def eval_orig_on_J(u, a: int | None, b: int | None, is_val: bool, unfolds: list[str]) -> tuple[str, Any, int, str]:
            ui = orig_index[id(u)]
            if is_val:
                unfolds.append(f"S.e_{ui}")
            elif orig_sval.memo.get(id(u)) is not None:
                unfolds.append(f"S.ve_{ui}")

            if id(u) in term_by_orig_id:
                tm = term_by_orig_id[id(u)]
                cmp1 = u[1]
                d1, p1 = prove_cmp_on_interval(col, cmp1[0], cmp1[2], a, b)
                if d1 is False:
                    f1 = u[3]
                    if not RLE.is_const(f1):
                        return "fail", None, 0, "grind"
                    dv = f1[1]
                    if is_val and is_leaf(f1):
                        unfolds.append(f"S.e_{orig_index[id(f1)]}")
                    elif (not is_val) and orig_sval.memo.get(id(f1)) is not None:
                        unfolds.append(f"S.ve_{orig_index[id(f1)]}")
                    if (not is_val) and orig_sval.memo.get(id(u)) is None:
                        return "const", None, dv, "refl"
                    return "const", None, dv, f"let hc1 = {p1} in rw hc1 refl"
                if d1 is True:
                    if tm["shape"] in ("gt_only", "lt_only"):
                        if (not is_val) and orig_sval.memo.get(id(u)) is None:
                            return "active", tm, 0, "refl"
                        return "active", tm, 0, f"let hc1 = {p1} in rw hc1 refl"
                    t1 = u[2]
                    t1i = orig_index[id(t1)]
                    if is_val:
                        unfolds.append(f"S.e_{t1i}")
                    elif orig_sval.memo.get(id(t1)) is not None:
                        unfolds.append(f"S.ve_{t1i}")
                    cmp2 = t1[1]
                    d2, p2 = prove_cmp_on_interval(col, cmp2[0], cmp2[2], a, b)
                    if d2 is False:
                        f2 = t1[3]
                        if not RLE.is_const(f2):
                            return "fail", None, 0, "grind"
                        dv = f2[1]
                        if is_val and is_leaf(f2):
                            unfolds.append(f"S.e_{orig_index[id(f2)]}")
                        elif (not is_val) and orig_sval.memo.get(id(f2)) is not None:
                            unfolds.append(f"S.ve_{orig_index[id(f2)]}")
                        if (not is_val) and orig_sval.memo.get(id(u)) is None:
                            return "const", None, dv, "refl"
                        return "const", None, dv, f"let hc1 = {p1} in let hc2 = {p2} in rw (hc1, hc2) refl"
                    if d2 is True:
                        if (not is_val) and orig_sval.memo.get(id(u)) is None:
                            return "active", tm, 0, "refl"
                        return "active", tm, 0, f"let hc1 = {p1} in let hc2 = {p2} in rw (hc1, hc2) refl"
                return "fail", None, 0, "grind"

            assert u[0] == "add"
            sL, payL, cL, pfL = eval_orig_on_J(u[1], a, b, is_val, unfolds)
            sR, payR, cR, pfR = eval_orig_on_J(u[2], a, b, is_val, unfolds)
            if sL == "fail" or sR == "fail":
                return "fail", None, 0, "grind"

            if sL == "const" and sR == "const":
                cS = RLE.wrap32_py(cL + cR)
                if is_val:
                    return "const", None, cS, (
                        f"let hL : {ovj(u[1])} ≡ wrapped 32 {z_lit(cL)} = {pfL} in "
                        f"let hR : {ovj(u[2])} ≡ wrapped 32 {z_lit(cR)} = {pfR} in "
                        f"rw (hL, hR) refl"
                    )
                if orig_sval.memo.get(id(u)) is None:
                    return "const", None, cS, "refl"
                a_v = orig_sval.memo.get(id(u[1])) is not None
                b_v = orig_sval.memo.get(id(u[2])) is not None
                if a_v and b_v:
                    return "const", None, cS, f"let hL : {obj(u[1])} ≡ true = {pfL} in let hR : {obj(u[2])} ≡ true = {pfR} in rw (hL, hR) refl"
                return "const", None, cS, (pfL if a_v else pfR)

            if sL == "active" and sR == "const":
                ho = payL["hit_orig"]
                cS = RLE.wrap32_py(cL + cR)
                if is_val:
                    X = ovj(ho)
                    hi = orig_index[id(ho)]
                    if cL == 0 and cR == 0:
                        return "active", payL, 0, (
                            f"let hL : {ovj(u[1])} ≡ {X} = {pfL} in "
                            f"let hR : {ovj(u[2])} ≡ wrapped 32 (pos 0) = {pfR} in "
                            f"rw (hL, hR) (rl_w32_add_zero_r ({X}) ∙ rl_w32_orig_{hi} {sargs_j})"
                        )
                    elif cL == 0:
                        return "active", payL, cS, (
                            f"let hL : {ovj(u[1])} ≡ {X} = {pfL} in "
                            f"let hR : {ovj(u[2])} ≡ wrapped 32 {z_lit(cR)} = {pfR} in "
                            f"rw (hL, hR) (rl_inner_add_r ({X}) {z_lit(cR)})"
                        )
                    else:
                        step = f"rl_w32_add_const_r ({X}) {z_lit(cL)} {z_lit(cR)}"
                        if cS == 0:
                            step += f" ∙ rl_w32_add_zero_r ({X}) ∙ rl_w32_orig_{hi} {sargs_j}"
                        return "active", payL, cS, (
                            f"let hL : {ovj(u[1])} ≡ wrapped 32 (({X}) +ℤ {z_lit(cL)}) = {pfL} in "
                            f"let hR : {ovj(u[2])} ≡ wrapped 32 {z_lit(cR)} = {pfR} in "
                            f"rw (hL, hR) ({step})"
                        )
                else:
                    if orig_sval.memo.get(id(u)) is None:
                        return "active", payL, cS, "refl"
                    a_v = orig_sval.memo.get(id(u[1])) is not None
                    b_v = orig_sval.memo.get(id(u[2])) is not None
                    if a_v and b_v:
                        return "active", payL, cS, (
                            f"let hL : {obj(u[1])} ≡ {obj(ho)} = {pfL} in "
                            f"let hR : {obj(u[2])} ≡ true = {pfR} in "
                            f"rw (hL, hR) (rl_and_true_r ({obj(ho)}))"
                        )
                    return "active", payL, cS, (pfL if a_v else pfR)

            if sL == "const" and sR == "active":
                ho = payR["hit_orig"]
                cS = RLE.wrap32_py(cL + cR)
                if is_val:
                    X = ovj(ho)
                    hi = orig_index[id(ho)]
                    if cL == 0 and cR == 0:
                        return "active", payR, 0, (
                            f"let hL : {ovj(u[1])} ≡ wrapped 32 (pos 0) = {pfL} in "
                            f"let hR : {ovj(u[2])} ≡ {X} = {pfR} in "
                            f"rw (hL, hR) (rl_w32_add_zero_l ({X}) ∙ rl_w32_orig_{hi} {sargs_j})"
                        )
                    elif cR == 0:
                        return "active", payR, cS, (
                            f"let hL : {ovj(u[1])} ≡ wrapped 32 {z_lit(cL)} = {pfL} in "
                            f"let hR : {ovj(u[2])} ≡ {X} = {pfR} in "
                            f"rw (hL, hR) (rl_w32_add_comm (wrapped 32 {z_lit(cL)}) ({X}) ∙ rl_inner_add_r ({X}) {z_lit(cL)})"
                        )
                    else:
                        step = f"rl_w32_add_const_l {z_lit(cL)} ({X}) {z_lit(cR)}"
                        if cS == 0:
                            step += f" ∙ rl_w32_add_zero_r ({X}) ∙ rl_w32_orig_{hi} {sargs_j}"
                        return "active", payR, cS, (
                            f"let hL : {ovj(u[1])} ≡ wrapped 32 {z_lit(cL)} = {pfL} in "
                            f"let hR : {ovj(u[2])} ≡ wrapped 32 (({X}) +ℤ {z_lit(cR)}) = {pfR} in "
                            f"rw (hL, hR) ({step})"
                        )
                else:
                    if orig_sval.memo.get(id(u)) is None:
                        return "active", payR, cS, "refl"
                    a_v = orig_sval.memo.get(id(u[1])) is not None
                    b_v = orig_sval.memo.get(id(u[2])) is not None
                    if a_v and b_v:
                        return "active", payR, cS, (
                            f"let hL : {obj(u[1])} ≡ true = {pfL} in "
                            f"let hR : {obj(u[2])} ≡ {obj(ho)} = {pfR} in "
                            f"rw (hL, hR) refl"
                        )
                    return "active", payR, cS, (pfR if b_v else pfL)

            return "fail", None, 0, "grind"

        def walk_disp_on_J(d, a: int | None, b: int | None, is_val: bool, unfolds: list[str]) -> tuple[Any, str]:
            if d[0] == "if" and d[1][1] == col:
                di = rl_index[id(d)]
                if is_val:
                    unfolds.append(f"rl_e_{di}")
                elif rl_sval.memo.get(id(d)) is not None:
                    unfolds.append(f"rl_ve_{di}")
                dec, pc = prove_cmp_on_interval(col, d[1][0], d[1][2], a, b)
                if dec is True:
                    leaf, p_sub = walk_disp_on_J(d[2], a, b, is_val, unfolds)
                    if (not is_val) and rl_sval.memo.get(id(d)) is None:
                        return leaf, "refl"
                    return leaf, f"let hc = {pc} in rw hc ({p_sub})"
                if dec is False:
                    leaf, p_sub = walk_disp_on_J(d[3], a, b, is_val, unfolds)
                    if (not is_val) and rl_sval.memo.get(id(d)) is None:
                        return leaf, "refl"
                    return leaf, f"let hc = {pc} in rw hc ({p_sub})"
            return d, "refl"

        def emit_add_to_orig_proof(
            leaf_d, inner_l, p_l: str, inner_r, p_r: str,
            hit_orig, delta: int, is_val: bool, unfolds: list[str],
        ) -> str | None:
            if hit_orig[0] != "add":
                return None

            def match_pair(in_base, in_adj, o_base, o_adj, swapped: bool):
                if RLE.expr_key(in_adj) != RLE.expr_key(o_adj):
                    return None
                if delta == 0:
                    if RLE.expr_key(in_base) != RLE.expr_key(o_base):
                        return None
                    return (o_base, o_adj, swapped, False)
                else:
                    if RLE.is_const(in_base) and RLE.is_const(o_base) and in_base[1] == RLE.wrap32_py(o_base[1] + delta):
                        return (o_base, o_adj, swapped, True)
                    return None

            m_res = (
                match_pair(inner_l, inner_r, hit_orig[1], hit_orig[2], False)
                or match_pair(inner_l, inner_r, hit_orig[2], hit_orig[1], True)
            )
            if m_res is None:
                return None
            ob_node, oa_node, swapped, is_folded = m_res

            if is_val:
                unfolds.append(f"rl_e_{rl_index[id(leaf_d)]}")
                unfolds.append(f"S.e_{orig_index[id(hit_orig)]}")
                l1_t = raw_leaf(leaf_d[1]) if is_leaf(leaf_d[1]) else f"({rv(leaf_d[1])})"
                l2_t = raw_leaf(leaf_d[2]) if is_leaf(leaf_d[2]) else f"({rv(leaf_d[2])})"
                ob_t = raw_leaf(ob_node) if is_leaf(ob_node) else f"({ov(ob_node)})"
                oa_t = raw_leaf(oa_node) if is_leaf(oa_node) else f"({ov(oa_node)})"

                pre_lets = []
                steps = []
                cur_l, cur_r = l1_t, l2_t

                if is_folded:
                    if is_leaf(leaf_d[1]):
                        unfolds.append(f"rl_e_{rl_index[id(leaf_d[1])]}")
                    else:
                        if p_l != "refl":
                            pre_lets.append(f"let h_inL : {rvj(leaf_d[1])} ≡ {rvj(inner_l)} = {p_l} in")
                            steps.append(f"ap (λ t. wrapped 32 (t +ℤ {cur_r})) h_inL")
                            cur_l = f"({rv(inner_l)})"
                        unfolds.append(f"rl_e_{rl_index[id(inner_l)]}")
                        steps.append(f"rl_inner_add_l {z_lit(inner_l[1])} {cur_r}")
                        cur_l = z_lit(inner_l[1])
                else:
                    p_base_eq = emit_rl_orig_struct_eq(inner_l, ob_node, True, unfolds)
                    if is_leaf(leaf_d[1]):
                        unfolds.append(f"rl_e_{rl_index[id(leaf_d[1])]}")
                        steps.append(f"sym (rl_inner_add_l {cur_l} {cur_r})")
                        cur_l = f"({rv(leaf_d[1])})"
                    if p_l != "refl":
                        pre_lets.append(f"let h_inL : {rvj(leaf_d[1])} ≡ {rvj(inner_l)} = {p_l} in")
                        steps.append(f"ap (λ t. wrapped 32 (t +ℤ {cur_r})) h_inL")
                        cur_l = f"({rv(inner_l)})"
                    if p_base_eq != "refl" or (not is_leaf(inner_l)) or (not is_leaf(ob_node)):
                        pre_lets.append(f"let h_bs : {rvj(inner_l)} ≡ {ovj(ob_node)} = {p_base_eq.replace(SARGS, sargs_j)} in")
                        steps.append(f"ap (λ t. wrapped 32 (t +ℤ {cur_r})) h_bs")
                        cur_l = f"({ov(ob_node)})"
                    if is_leaf(ob_node):
                        unfolds.append(f"S.e_{orig_index[id(ob_node)]}")
                        steps.append(f"rl_inner_add_l {ob_t} {cur_r}")
                        cur_l = ob_t

                p_adj_eq = emit_rl_orig_struct_eq(inner_r, oa_node, True, unfolds)
                if not (is_leaf(leaf_d[2]) and is_leaf(oa_node) and leaf_d[2] == oa_node and p_r == "refl"):
                    if is_leaf(leaf_d[2]):
                        unfolds.append(f"rl_e_{rl_index[id(leaf_d[2])]}")
                        steps.append(f"sym (rl_inner_add_r {cur_l} {cur_r})")
                        cur_r = f"({rv(leaf_d[2])})"
                    if p_r != "refl":
                        pre_lets.append(f"let h_inR : {rvj(leaf_d[2])} ≡ {rvj(inner_r)} = {p_r} in")
                        steps.append(f"ap (λ t. wrapped 32 ({cur_l} +ℤ t)) h_inR")
                        cur_r = f"({rv(inner_r)})"
                    pre_lets.append(f"let h_ad : {rvj(inner_r)} ≡ {ovj(oa_node)} = {p_adj_eq.replace(SARGS, sargs_j)} in")
                    steps.append(f"ap (λ t. wrapped 32 ({cur_l} +ℤ t)) h_ad")
                    cur_r = f"({ov(oa_node)})"
                    if is_leaf(oa_node):
                        unfolds.append(f"S.e_{orig_index[id(oa_node)]}")
                        steps.append(f"rl_inner_add_r {cur_l} {oa_t}")
                        cur_r = oa_t

                if is_folded:
                    steps.append(f"sym (rl_inner_add_l {z_lit(inner_l[1])} {cur_r})")
                    steps.append(f"sym (rl_w32_add_fold_l {ob_t} {cur_r} {z_lit(delta)})")
                    if swapped:
                        steps.append(f"ap (λ t. wrapped 32 (t +ℤ {z_lit(delta)})) (rl_w32_add_comm {ob_t} {cur_r})")
                else:
                    if swapped:
                        steps.append(f"rl_w32_add_comm {cur_l} {cur_r}")

                p_core = (" ∙ ".join(steps) if steps else "refl").replace(SARGS, sargs_j)
                return (" ".join(pre_lets) + " " + p_core) if pre_lets else p_core
            else:
                if rl_sval.memo.get(id(leaf_d)) is not None:
                    unfolds.append(f"rl_ve_{rl_index[id(leaf_d)]}")
                if orig_sval.memo.get(id(hit_orig)) is not None:
                    unfolds.append(f"S.ve_{orig_index[id(hit_orig)]}")
                p_base_eq = "refl" if is_folded else emit_rl_orig_struct_eq(inner_l, ob_node, False, unfolds)
                p_adj_eq = emit_rl_orig_struct_eq(inner_r, oa_node, False, unfolds)
                l1_v = rl_sval.memo.get(id(leaf_d[1])) is not None
                l2_v = rl_sval.memo.get(id(leaf_d[2])) is not None
                o1_v = orig_sval.memo.get(id(hit_orig[1])) is not None
                o2_v = orig_sval.memo.get(id(hit_orig[2])) is not None
                ob_v = o2_v if swapped else o1_v
                oa_v = o1_v if swapped else o2_v
                if p_r != "refl" and p_adj_eq != "refl":
                    r_chain = f"(let hr1 : {rbj(leaf_d[2])} ≡ {rbj(inner_r)} = {p_r} in let hr2 : {rbj(inner_r)} ≡ {obj(oa_node)} = {p_adj_eq.replace(SARGS, sargs_j)} in hr1 ∙ hr2)"
                else:
                    r_chain = p_r if p_adj_eq == "refl" else p_adj_eq.replace(SARGS, sargs_j)
                if p_l != "refl" and p_base_eq != "refl":
                    b_chain = f"(let hl1 : {rbj(leaf_d[1])} ≡ {rbj(inner_l)} = {p_l} in let hl2 : {rbj(inner_l)} ≡ {obj(ob_node)} = {p_base_eq.replace(SARGS, sargs_j)} in hl1 ∙ hl2)"
                else:
                    b_chain = p_l if p_base_eq == "refl" else p_base_eq.replace(SARGS, sargs_j)
                if (not l1_v) and l2_v and (not ob_v) and oa_v:
                    return r_chain
                if (not l1_v) and (not l2_v) and (not o1_v) and (not o2_v):
                    return "refl"
                if l1_v and l2_v and o1_v and o2_v:
                    s = f"ap (λ t. t && ({rbj(leaf_d[2])})) ({b_chain}) ∙ ap (λ t. ({obj(ob_node)}) && t) ({r_chain})"
                    if swapped:
                        s += f" ∙ rl_and_comm ({obj(ob_node)}) ({obj(oa_node)})"
                    return s
                return (
                    f"let h1 : {rbj(leaf_d[1])} ≡ {obj(ob_node)} = {b_chain} in "
                    f"let h2 : {rbj(leaf_d[2])} ≡ {obj(oa_node)} = {r_chain} in "
                    f"rw (h1, h2) ({'rl_and_comm _ _' if (swapped and ob_v and oa_v) else 'refl'})"
                )

        for j_idx, (a, b) in enumerate(intervals):
            h_binders = []
            h_names = []
            if a is not None:
                h_binders.append(f"(hlo : ltb_ℤ c{col} {z_lit(a)} ≡ false)")
                h_names.append("hlo")
            if b is not None:
                h_binders.append(f"(hhi : ltb_ℤ c{col} {z_lit(b + 1)} ≡ true)")
                h_names.append("hhi")
            hb_str = (" " + " ".join(h_binders)) if h_binders else ""
            hn_str = (" " + " ".join(h_names)) if h_names else ""

            for is_val, kind_ch in ((True, "v"), (False, "b")):
                tgt_lj = rvj(disp) if is_val else rbj(disp)
                tgt_rj = ovj(orig_tree) if is_val else obj(orig_tree)
                unfolds: list[str] = []
                status, pay, delta, p_orig = eval_orig_on_J(orig_tree, a, b, is_val, unfolds)
                leaf_d, p_disp = walk_disp_on_J(disp, a, b, is_val, unfolds)

                if status == "fail":
                    body = "grind"
                elif status == "const":
                    if RLE.is_const(leaf_d) and leaf_d[1] == delta:
                        if is_val:
                            unfolds.append(f"rl_e_{rl_index[id(leaf_d)]}")
                            body = (
                                f"let hd : {tgt_lj} ≡ wrapped 32 {z_lit(delta)} = {p_disp} in\n"
                                f"    let ho : {tgt_rj} ≡ wrapped 32 {z_lit(delta)} = {p_orig} in\n"
                                f"    hd ∙ sym ho"
                            )
                        else:
                            body = (
                                f"let hd : {tgt_lj} ≡ true = {p_disp} in\n"
                                f"    let ho : {tgt_rj} ≡ true = {p_orig} in\n"
                                f"    hd ∙ sym ho"
                            )
                    elif leaf_d[0] == "add":
                        in_l, p_l = walk_disp_on_J(leaf_d[1], a, b, is_val, unfolds)
                        in_r, p_r = walk_disp_on_J(leaf_d[2], a, b, is_val, unfolds)
                        if RLE.is_const(in_l) and in_l[1] == delta and RLE.is_const_zero(in_r):
                            if is_val:
                                unfolds.append(f"rl_e_{rl_index[id(leaf_d)]}")
                                unfolds.append(f"rl_e_{rl_index[id(in_l)]}")
                                unfolds.append(f"rl_e_{rl_index[id(in_r)]}")
                                body = (
                                    f"let hd : {tgt_lj} ≡ {rvj(leaf_d)} = {p_disp} in\n"
                                    f"    let hL : {rvj(leaf_d[1])} ≡ wrapped 32 {z_lit(delta)} = {p_l} in\n"
                                    f"    let hR : {rvj(leaf_d[2])} ≡ wrapped 32 (pos 0) = {p_r} in\n"
                                    f"    let hf : {rvj(leaf_d)} ≡ wrapped 32 {z_lit(delta)} = rw (hL, hR) refl in\n"
                                    f"    let ho : {tgt_rj} ≡ wrapped 32 {z_lit(delta)} = {p_orig} in\n"
                                    f"    hd ∙ hf ∙ sym ho"
                                )
                            else:
                                if rl_sval.memo.get(id(leaf_d)) is not None:
                                    unfolds.append(f"rl_ve_{rl_index[id(leaf_d)]}")
                                a_v = rl_sval.memo.get(id(leaf_d[1])) is not None
                                b_v = rl_sval.memo.get(id(leaf_d[2])) is not None
                                if a_v and b_v:
                                    hf = f"let hL : {rbj(leaf_d[1])} ≡ true = {p_l} in let hR : {rbj(leaf_d[2])} ≡ true = {p_r} in rw (hL, hR) refl"
                                elif a_v:
                                    hf = p_l
                                elif b_v:
                                    hf = p_r
                                else:
                                    hf = "refl"
                                body = (
                                    f"let hd : {tgt_lj} ≡ {rbj(leaf_d)} = {p_disp} in\n"
                                    f"    let hf : {rbj(leaf_d)} ≡ true = {hf} in\n"
                                    f"    let ho : {tgt_rj} ≡ true = {p_orig} in\n"
                                    f"    hd ∙ hf ∙ sym ho"
                                )
                        else:
                            body = "grind"
                    else:
                        body = "grind"
                else:
                    hit_orig = pay["hit_orig"]
                    hit_rew = pay["hit"]
                    hit_cid = pay["hit_cid"]
                    target_mid = (
                        (ovj(hit_orig) if delta == 0 else f"wrapped 32 (({ovj(hit_orig)}) +ℤ {z_lit(delta)})")
                        if is_val else obj(hit_orig)
                    )

                    if delta == 0 and id(leaf_d) == id(hit_rew):
                        p_hit = f"rl{kind_ch}_{hit_cid} {sargs_j}"
                        leaf_t = rvj(leaf_d) if is_val else rbj(leaf_d)
                        body = (
                            f"let hd : {tgt_lj} ≡ {leaf_t} = {p_disp} in\n"
                            f"    let hh : {leaf_t} ≡ {target_mid} = {p_hit} in\n"
                            f"    let ho : {tgt_rj} ≡ {target_mid} = {p_orig} in\n"
                            f"    hd ∙ hh ∙ sym ho"
                        )
                    elif delta != 0 and RLE.is_const(leaf_d) and RLE.is_const(hit_orig) and leaf_d[1] == RLE.wrap32_py(hit_orig[1] + delta):
                        if is_val:
                            unfolds.append(f"rl_e_{rl_index[id(leaf_d)]}")
                            unfolds.append(f"S.e_{orig_index[id(hit_orig)]}")
                            body = (
                                f"let hd : {tgt_lj} ≡ {rvj(leaf_d)} = {p_disp} in\n"
                                f"    let ho : {tgt_rj} ≡ {target_mid} = {p_orig} in\n"
                                f"    hd ∙ sym ho"
                            )
                        else:
                            body = (
                                f"let hd : {tgt_lj} ≡ true = {p_disp} in\n"
                                f"    let ho : {tgt_rj} ≡ true = {p_orig} in\n"
                                f"    hd ∙ sym ho"
                            )
                    elif delta != 0 and leaf_d[0] == "add" and RLE.is_const(leaf_d[2]) and leaf_d[2][1] == delta and id(leaf_d[1]) == id(hit_rew):
                        p_hit = f"rl{kind_ch}_{hit_cid} {sargs_j}"
                        if is_val:
                            unfolds.append(f"rl_e_{rl_index[id(leaf_d)]}")
                            if is_leaf(leaf_d[1]):
                                unfolds.append(f"rl_e_{rl_index[id(leaf_d[1])]}")
                                hf = f"sym (rl_inner_add_l {raw_leaf(leaf_d[1])} {z_lit(delta)}) ∙ ap (λ t. wrapped 32 (t +ℤ {z_lit(delta)})) ({p_hit})"
                            else:
                                hf = f"ap (λ t. wrapped 32 (t +ℤ {z_lit(delta)})) ({p_hit})"
                            body = (
                                f"let hd : {tgt_lj} ≡ {rvj(leaf_d)} = {p_disp} in\n"
                                f"    let hf : {rvj(leaf_d)} ≡ {target_mid} = {hf} in\n"
                                f"    let ho : {tgt_rj} ≡ {target_mid} = {p_orig} in\n"
                                f"    hd ∙ hf ∙ sym ho"
                            )
                        else:
                            if rl_sval.memo.get(id(leaf_d)) is not None:
                                unfolds.append(f"rl_ve_{rl_index[id(leaf_d)]}")
                            body = (
                                f"let hd : {tgt_lj} ≡ {rbj(leaf_d)} = {p_disp} in\n"
                                f"    let hf : {rbj(leaf_d)} ≡ {target_mid} = {p_hit} in\n"
                                f"    let ho : {tgt_rj} ≡ {target_mid} = {p_orig} in\n"
                                f"    hd ∙ hf ∙ sym ho"
                            )
                    elif leaf_d[0] == "add" and hit_orig[0] == "add":
                        in_l, p_l = walk_disp_on_J(leaf_d[1], a, b, is_val, unfolds)
                        in_r, p_r = walk_disp_on_J(leaf_d[2], a, b, is_val, unfolds)
                        p_leaf_to_orig = emit_add_to_orig_proof(
                            leaf_d, in_l, p_l, in_r, p_r, hit_orig, delta, is_val, unfolds
                        )
                        if p_leaf_to_orig is not None:
                            leaf_t = rvj(leaf_d) if is_val else rbj(leaf_d)
                            body = (
                                f"let hd : {tgt_lj} ≡ {leaf_t} = {p_disp} in\n"
                                f"    let hf : {leaf_t} ≡ {target_mid} = {p_leaf_to_orig} in\n"
                                f"    let ho : {tgt_rj} ≡ {target_mid} = {p_orig} in\n"
                                f"    hd ∙ hf ∙ sym ho"
                            )
                        else:
                            body = "grind"
                    else:
                        body = "grind"

                u_line = f"unfolding {' '.join(dict.fromkeys(unfolds))}\n" if unfolds else ""
                lemmas.append(
                    f"rs_{cid}_{kind_ch}_{j_idx} : ({CS} : ℤ) ({BS} : Bool){hb_str} → {tgt_lj} ≡ {tgt_rj}\n"
                    f"{u_line}"
                    f"rs_{cid}_{kind_ch}_{j_idx} {SARGS}{hn_str} =\n"
                    f"    {body}\n"
                )

        def emit_split_expr(lo_j: int, hi_j: int, kind_ch: str, lo_h: str | None, hi_h: str | None, indent: str) -> str:
            if lo_j == hi_j:
                args = [SARGS]
                if lo_h is not None:
                    args.append(lo_h)
                if hi_h is not None:
                    args.append(hi_h)
                return f"rw hbt (rs_{cid}_{kind_ch}_{lo_j} {' '.join(args)})"
            mid = (lo_j + hi_j) // 2
            t_val = thresholds[mid]
            hl = f"hlt_{lo_j}_{mid}"
            hr = f"hge_{mid + 1}_{hi_j}"
            left_e = emit_split_expr(lo_j, mid, kind_ch, lo_h, hl, indent + "  ")
            right_e = emit_split_expr(mid + 1, hi_j, kind_ch, hr, hi_h, indent + "  ")
            return (
                f"elim (rl_bool_cases (ltb_ℤ c{col} {z_lit(t_val)})) [\n"
                f"{indent}  inl {hl} ↦ {left_e}\n"
                f"{indent}| inr {hr} ↦ {right_e}\n"
                f"{indent}]"
            )

        for kind_ch, tgt_l, tgt_r in (
            ("v", rv(disp), ov(orig_tree)),
            ("b", rb(disp), ob(orig_tree)),
        ):
            split_code = emit_split_expr(0, len(intervals) - 1, kind_ch, None, None, "      ")
            lemmas.append(
                f"rl{kind_ch}_{cid} : ({CS} : ℤ) ({BS} : Bool) → {tgt_l} ≡ {tgt_r}\n"
                f"rl{kind_ch}_{cid} {SARGS} =\n"
                f"    elim (rl_bool_cases b{col}) [\n"
                f"      inl hbt ↦ {split_code}\n"
                f"    | inr hbf ↦ rs_{cid}_{kind_ch}_bf {SARGS} hbf\n"
                f"    ]\n"
            )

    for cid in order_cids:
        c = certs[cid]
        tag = c["tag"]
        orig_n = c["orig"]
        rew_n = c["rew"]

        if tag == "range_sum":
            emit_range_sum_proof(cid, c)
            continue

        if id(rew_n) not in rl_index:
            continue
        oi = orig_index[id(orig_n)]
        ri = rl_index[id(rew_n)]
        v_unfolds = [f"rl_e_{ri}", f"S.e_{oi}"]
        if tag == "leaf":
            v_body = "refl"
        elif tag == "if":
            v_body = (
                f"elim (rl_bool_cases {pred_str(orig_n[1])}) [\n"
                f"      inl ht ↦ rw ht (rlv_{c['ct']} {SARGS})\n"
                f"    | inr hf ↦ rw hf (rlv_{c['cf']} {SARGS})\n"
                f"    ]"
            )
        elif tag == "binop":
            v_body = emit_arith_bridge(
                c["op"], orig_n[1], orig_n[2], rew_n[1], rew_n[2],
                f"rlv_{c['ca']} {SARGS}", f"rlv_{c['cb']} {SARGS}", v_unfolds
            )
        else:
            raise ValueError(tag)

        u_line = f"unfolding {' '.join(dict.fromkeys(v_unfolds))}\n"
        lemmas.append(
            f"rlv_{cid} : ({CS} : ℤ) ({BS} : Bool) → {rv(rew_n)} ≡ {ov(orig_n)}\n"
            f"{u_line}"
            f"rlv_{cid} {SARGS} =\n    {v_body}\n"
        )

        b_unfolds = []
        if rl_sval.memo.get(id(rew_n)) is not None:
            b_unfolds.append(f"rl_ve_{ri}")
        if orig_sval.memo.get(id(orig_n)) is not None:
            b_unfolds.append(f"S.ve_{oi}")
        if tag == "leaf" or (orig_sval.memo.get(id(orig_n)) is None and rl_sval.memo.get(id(rew_n)) is None):
            b_body = "refl"
        elif tag == "if":
            b_body = (
                f"elim (rl_bool_cases {pred_str(orig_n[1])}) [\n"
                f"      inl ht ↦ rw ht (rlb_{c['ct']} {SARGS})\n"
                f"    | inr hf ↦ rw hf (rlb_{c['cf']} {SARGS})\n"
                f"    ]"
            )
        elif tag == "binop":
            b_body = emit_bool_and_bridge(
                orig_n[1], orig_n[2], rew_n[1], rew_n[2],
                f"rlb_{c['ca']} {SARGS}", f"rlb_{c['cb']} {SARGS}"
            )
        else:
            raise ValueError(tag)

        bu_line = f"unfolding {' '.join(dict.fromkeys(b_unfolds))}\n" if b_unfolds else ""
        lemmas.append(
            f"rlb_{cid} : ({CS} : ℤ) ({BS} : Bool) → {rb(rew_n)} ≡ {ob(orig_n)}\n"
            f"{bu_line}"
            f"rlb_{cid} {SARGS} =\n    {b_body}\n"
        )

    top = [
        f"rl_eq_orig_val : ({CS} : ℤ) ({BS} : Bool) → rl_case_row {SARGS} ≡ S.case_row {SARGS}",
        "unfolding rl_case_row S.case_row",
        f"rl_eq_orig_val {SARGS} = rlv_{root_cid} {SARGS}",
        "",
        f"rl_eq_orig_valid : ({CS} : ℤ) ({BS} : Bool) → rl_valid_row {SARGS} ≡ S.valid_row {SARGS}",
        "unfolding rl_valid_row S.valid_row",
        f"rl_eq_orig_valid {SARGS} = rlb_{root_cid} {SARGS}",
        "",
    ]

    local_specs = emit_local_rl_specs(rl_res["rewritten"], rl_order, rl_index, rl_sval)
    full = local_specs + "\n" + "\n".join(helpers) + "\n" + "\n".join(w32_orig) + "\n" + "\n".join(lemmas) + "\n" + "\n".join(top)
    return full, mod_imports


def emit_direct_rl_proof(
    rl_res: dict,
    orig_order, orig_index, orig_sval,
    rl_order, rl_index, rl_sval,
    simp_alias: str = "Simp",
) -> tuple[str, set[str]]:
    code, mods = emit_rl_equiv_lemmas(
        rl_res, orig_order, orig_index, orig_sval, rl_order, rl_index, rl_sval
    )
    marker = "rl_bool_cases : (b : Bool)"
    idx = code.index(marker)
    body = code[idx:]
    body = (
        body
        .replace("rl_e_", f"{simp_alias}.e_")
        .replace("rl_ve_", f"{simp_alias}.ve_")
        .replace("rl_case_row", f"{simp_alias}.case_row")
        .replace("rl_valid_row", f"{simp_alias}.valid_row")
        .replace("rl_eq_orig_val", "simp_eq_orig_val")
        .replace("rl_eq_orig_valid", "simp_eq_orig_valid")
    )
    return body, mods
