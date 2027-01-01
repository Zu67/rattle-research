#!/usr/bin/env python3
"""Study 4: Machine-Checked AnTT Equivalence Proof Emitter for Range-Lookup Rewrites.

Given orig_expr -> rl_expr (with certificate DAG from range_lookup.py) and
rl_expr -> simp_expr (with certificate DAG from simplify_dag.py):

1. Emits local spec definitions (rl_e_i, rl_ve_i, rl_case_row, rl_valid_row) for rl_expr.
2. Proves rl_eq_orig_val   : (c0..c3 : Z) (b0..b3 : Bool) -> rl_case_row ... == S.case_row ...
   and    rl_eq_orig_valid : (c0..c3 : Z) (b0..b3 : Bool) -> rl_valid_row ... == S.valid_row ...
   using pure Z and Bool reasoning (0 axioms, 0 admits, 0 escapes).
3. Emits simp_eq_rl_val / simp_eq_rl_valid via emit_equiv_proof.py (targeting rl_ instead of S.)
   and chains them via path transitivity into simp_eq_orig_val / simp_eq_orig_valid.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (PB / "prestage_simplify", PB.parent / "verified_compiler"):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import emit_equiv_proof as EP
import range_lookup as RL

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
    """Emit local AnTT definitions rl_e_i, rl_ve_i, rl_case_row, rl_valid_row matching emit_nullable."""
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
    """Emit AnTT lemmas proving rl_case_row == S.case_row and rl_valid_row == S.valid_row."""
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
        if not oa_v and ob_v:
            return f"ap (λ t. t && ({rb(rb_n)})) ({ha}) ∙ ({hb})"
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
        """Prove rl_e(r_n) == S.e(o_n) (or rl_ve == S.ve) for structurally identical nodes."""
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

    def emit_struct_eq(n1, n2, is_val: bool, unfolds: list[str]) -> str:
        if id(n1) == id(n2):
            return "refl"
        if is_val:
            i1, i2 = rl_index[id(n1)], rl_index[id(n2)]
            if i1 == i2:
                return "refl"
            unfolds.append(f"rl_e_{i1}")
            unfolds.append(f"rl_e_{i2}")
            if n1[0] in ("col", "const"):
                return "refl"
            if n1[0] in Z_OP:
                p1 = emit_struct_eq(n1[1], n2[1], True, unfolds)
                p2 = emit_struct_eq(n1[2], n2[2], True, unfolds)
                if p1 == "refl" and p2 == "refl":
                    return "refl"
                l2 = raw_leaf(n1[2]) if is_leaf(n1[2]) else f"({rv(n1[2])})"
                r1 = raw_leaf(n2[1]) if is_leaf(n2[1]) else f"({rv(n2[1])})"
                steps = []
                if p1 != "refl":
                    steps.append(f"ap (λ t. wrapped 32 (t {Z_OP[n1[0]]} {l2})) ({p1})")
                if p2 != "refl":
                    steps.append(f"ap (λ t. wrapped 32 ({r1} {Z_OP[n1[0]]} t)) ({p2})")
                return " ∙ ".join(steps)
            if n1[0] == "if":
                pt = emit_struct_eq(n1[2], n2[2], True, unfolds)
                pf = emit_struct_eq(n1[3], n2[3], True, unfolds)
                if pt == "refl" and pf == "refl":
                    return "refl"
                return f"elim (rl_bool_cases {pred_str(n1[1])}) [ inl ht ↦ rw ht ({pt}) | inr hf ↦ rw hf ({pf}) ]"
            return "refl"
        else:
            v1 = rl_sval.memo.get(id(n1)) is not None
            v2 = rl_sval.memo.get(id(n2)) is not None
            if not v1 and not v2:
                return "refl"
            i1, i2 = rl_index[id(n1)], rl_index[id(n2)]
            if i1 == i2:
                return "refl"
            if v1:
                unfolds.append(f"rl_ve_{i1}")
            if v2:
                unfolds.append(f"rl_ve_{i2}")
            if n1[0] in ("col", "const"):
                return "refl"
            if n1[0] in Z_OP:
                p1 = emit_struct_eq(n1[1], n2[1], False, unfolds)
                p2 = emit_struct_eq(n1[2], n2[2], False, unfolds)
                if p1 == "refl" and p2 == "refl":
                    return "refl"
                a1v = rl_sval.memo.get(id(n1[1])) is not None
                a2v = rl_sval.memo.get(id(n1[2])) is not None
                if a1v and a2v:
                    steps = []
                    if p1 != "refl":
                        steps.append(f"ap (λ t. t && ({rb(n1[2])})) ({p1})")
                    if p2 != "refl":
                        steps.append(f"ap (λ t. ({rb(n2[1])}) && t) ({p2})")
                    return " ∙ ".join(steps)
                return p1 if a1v else p2
            if n1[0] == "if":
                pt = emit_struct_eq(n1[2], n2[2], False, unfolds)
                pf = emit_struct_eq(n1[3], n2[3], False, unfolds)
                if pt == "refl" and pf == "refl":
                    return "refl"
                return f"elim (rl_bool_cases {pred_str(n1[1])}) [ inl ht ↦ rw ht ({pt}) | inr hf ↦ rw hf ({pf}) ]"
            return "refl"

    def emit_range_sum_proof(cid: int, c: dict):
        orig_tree = c["orig"]
        disp = c["rew"]
        col = c["col"]
        meta = c["meta"]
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

        def prove_orig_zero_bfalse(u, is_val: bool, unfolds: list[str]) -> str:
            ui = orig_index[id(u)]
            if is_val:
                unfolds.append(f"S.e_{ui}")
            elif orig_sval.memo.get(id(u)) is not None:
                unfolds.append(f"S.ve_{ui}")
            if id(u) in term_by_orig_id:
                f_n = u[3]
                if not RL.is_const_zero(f_n):
                    return "grind"
                if is_val:
                    if is_leaf(f_n):
                        unfolds.append(f"S.e_{orig_index[id(f_n)]}")
                    return "rw hbf refl"
                else:
                    if orig_sval.memo.get(id(u)) is None:
                        return "refl"
                    if orig_sval.memo.get(id(f_n)) is not None:
                        unfolds.append(f"S.ve_{orig_index[id(f_n)]}")
                    return "rw hbf refl"
            assert u[0] == "add"
            pL = prove_orig_zero_bfalse(u[1], is_val, unfolds)
            pR = prove_orig_zero_bfalse(u[2], is_val, unfolds)
            if is_val:
                return f"let hL : {ov(u[1])} ≡ wrapped 32 (pos 0) = {pL} in let hR : {ov(u[2])} ≡ wrapped 32 (pos 0) = {pR} in rw (hL, hR) refl"
            else:
                if orig_sval.memo.get(id(u)) is None:
                    return "refl"
                a_v = orig_sval.memo.get(id(u[1])) is not None
                b_v = orig_sval.memo.get(id(u[2])) is not None
                if a_v and b_v:
                    return f"let hL : {ob(u[1])} ≡ true = {pL} in let hR : {ob(u[2])} ≡ true = {pR} in rw (hL, hR) refl"
                return pL if a_v else pR

        def prove_disp_zero_bfalse(d, is_val: bool, unfolds: list[str]) -> str:
            di = rl_index[id(d)]
            if is_val:
                unfolds.append(f"rl_e_{di}")
            elif rl_sval.memo.get(id(d)) is not None:
                unfolds.append(f"rl_ve_{di}")
            if RL.is_const_zero(d):
                return "refl"
            if d[0] == "if" and d[1][1] == col:
                pF = prove_disp_zero_bfalse(d[3], is_val, unfolds)
                return f"rw hbf ({pF})"
            return "grind"

        for is_val, kind_ch, tgt_l, tgt_r, zero_t in (
            (True, "v", rv(disp), ov(orig_tree), "wrapped 32 (pos 0)"),
            (False, "b", rb(disp), ob(orig_tree), "true"),
        ):
            unfolds: list[str] = []
            pd = prove_disp_zero_bfalse(disp, is_val, unfolds)
            po = prove_orig_zero_bfalse(orig_tree, is_val, unfolds)
            u_line = f"unfolding {' '.join(dict.fromkeys(unfolds))}\n" if unfolds else ""
            lemmas.append(
                f"rs_{cid}_{kind_ch}_bf : ({CS} : ℤ) ({BS} : Bool) (hbf : b{col} ≡ false) → {tgt_l} ≡ {tgt_r}\n"
                f"{u_line}"
                f"rs_{cid}_{kind_ch}_bf {SARGS} hbf =\n"
                f"    let hd : {tgt_l} ≡ {zero_t} = {pd} in\n"
                f"    let ho : {tgt_r} ≡ {zero_t} = {po} in\n"
                f"    hd ∙ sym ho\n"
            )

        sargs_j = " ".join(["true" if tok == f"b{col}" else tok for tok in SARGS.split()])
        def ovj(n) -> str: return f"S.e_{orig_index[id(n)]} {sargs_j}"
        def rvj(n) -> str: return f"rl_e_{rl_index[id(n)]} {sargs_j}"
        def obj(n) -> str: return "true" if orig_sval.memo.get(id(n)) is None else f"S.ve_{orig_index[id(n)]} {sargs_j}"
        def rbj(n) -> str: return "true" if rl_sval.memo.get(id(n)) is None else f"rl_ve_{rl_index[id(n)]} {sargs_j}"

        def eval_orig_on_J(u, a: int | None, b: int | None, is_val: bool, unfolds: list[str]) -> tuple[str, Any, str]:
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
                    if not RL.is_const_zero(f1):
                        return "fail", None, "grind"
                    if is_val and is_leaf(f1):
                        unfolds.append(f"S.e_{orig_index[id(f1)]}")
                    elif (not is_val) and orig_sval.memo.get(id(f1)) is not None:
                        unfolds.append(f"S.ve_{orig_index[id(f1)]}")
                    if (not is_val) and orig_sval.memo.get(id(u)) is None:
                        return "zero", None, "refl"
                    return "zero", None, f"let hc1 = {p1} in rw hc1 refl"
                if d1 is True:
                    if tm["shape"] in ("gt_only", "lt_only"):
                        if (not is_val) and orig_sval.memo.get(id(u)) is None:
                            return "active", tm, "refl"
                        return "active", tm, f"let hc1 = {p1} in rw hc1 refl"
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
                        if not RL.is_const_zero(f2):
                            return "fail", None, "grind"
                        if is_val and is_leaf(f2):
                            unfolds.append(f"S.e_{orig_index[id(f2)]}")
                        elif (not is_val) and orig_sval.memo.get(id(f2)) is not None:
                            unfolds.append(f"S.ve_{orig_index[id(f2)]}")
                        if (not is_val) and orig_sval.memo.get(id(u)) is None:
                            return "zero", None, "refl"
                        return "zero", None, f"let hc1 = {p1} in let hc2 = {p2} in rw (hc1, hc2) refl"
                    if d2 is True:
                        if (not is_val) and orig_sval.memo.get(id(u)) is None:
                            return "active", tm, "refl"
                        return "active", tm, f"let hc1 = {p1} in let hc2 = {p2} in rw (hc1, hc2) refl"
                return "fail", None, "grind"

            assert u[0] == "add"
            sL, pL_pay, pfL = eval_orig_on_J(u[1], a, b, is_val, unfolds)
            sR, pR_pay, pfR = eval_orig_on_J(u[2], a, b, is_val, unfolds)
            if sL == "fail" or sR == "fail":
                return "fail", None, "grind"
            if sL == "zero" and sR == "zero":
                if is_val:
                    return "zero", None, f"let hL : {ovj(u[1])} ≡ wrapped 32 (pos 0) = {pfL} in let hR : {ovj(u[2])} ≡ wrapped 32 (pos 0) = {pfR} in rw (hL, hR) refl"
                if orig_sval.memo.get(id(u)) is None:
                    return "zero", None, "refl"
                a_v = orig_sval.memo.get(id(u[1])) is not None
                b_v = orig_sval.memo.get(id(u[2])) is not None
                if a_v and b_v:
                    return "zero", None, f"let hL : {obj(u[1])} ≡ true = {pfL} in let hR : {obj(u[2])} ≡ true = {pfR} in rw (hL, hR) refl"
                return "zero", None, (pfL if a_v else pfR)

            if sL == "zero" and sR == "active":
                ho_n = pR_pay["hit_orig"]
                hi_idx = orig_index[id(ho_n)]
                if is_val:
                    return (
                        "active", pR_pay,
                        f"let hL : {ovj(u[1])} ≡ wrapped 32 (pos 0) = {pfL} in "
                        f"let hR : {ovj(u[2])} ≡ {ovj(ho_n)} = {pfR} in "
                        f"rw (hL, hR) (rl_w32_add_zero_l ({ovj(ho_n)}) ∙ rl_w32_orig_{hi_idx} {sargs_j})"
                    )
                if orig_sval.memo.get(id(u)) is None:
                    return "active", pR_pay, "refl"
                a_v = orig_sval.memo.get(id(u[1])) is not None
                b_v = orig_sval.memo.get(id(u[2])) is not None
                if a_v and b_v:
                    return "active", pR_pay, f"let hL : {obj(u[1])} ≡ true = {pfL} in let hR : {obj(u[2])} ≡ {obj(ho_n)} = {pfR} in rw (hL, hR) refl"
                return "active", pR_pay, (pfR if b_v else pfL)

            if sL == "active" and sR == "zero":
                ho_n = pL_pay["hit_orig"]
                hi_idx = orig_index[id(ho_n)]
                if is_val:
                    return (
                        "active", pL_pay,
                        f"let hL : {ovj(u[1])} ≡ {ovj(ho_n)} = {pfL} in "
                        f"let hR : {ovj(u[2])} ≡ wrapped 32 (pos 0) = {pfR} in "
                        f"rw (hL, hR) (rl_w32_add_zero_r ({ovj(ho_n)}) ∙ rl_w32_orig_{hi_idx} {sargs_j})"
                    )
                if orig_sval.memo.get(id(u)) is None:
                    return "active", pL_pay, "refl"
                a_v = orig_sval.memo.get(id(u[1])) is not None
                b_v = orig_sval.memo.get(id(u[2])) is not None
                if a_v and b_v:
                    return "active", pL_pay, f"let hL : {obj(u[1])} ≡ {obj(ho_n)} = {pfL} in let hR : {obj(u[2])} ≡ true = {pfR} in rw (hL, hR) (rl_and_true_r ({obj(ho_n)}))"
                return "active", pL_pay, (pfL if a_v else pfR)

            return "fail", None, "grind"

        def walk_disp_on_J(d, a: int | None, b: int | None, is_val: bool, unfolds: list[str]) -> tuple[Any, str]:
            if d[0] == "if" and d[1][1] == col:
                di = rl_index[id(d)]
                if is_val:
                    unfolds.append(f"rl_e_{di}")
                elif rl_sval.memo.get(id(d)) is not None:
                    unfolds.append(f"rl_ve_{di}")
                dec, pcmp = prove_cmp_on_interval(col, d[1][0], d[1][2], a, b)
                if dec is True:
                    leaf, psub = walk_disp_on_J(d[2], a, b, is_val, unfolds)
                    if (not is_val) and rl_sval.memo.get(id(d)) is None:
                        return leaf, "refl"
                    return leaf, f"let hc = {pcmp} in rw hc ({psub})"
                if dec is False:
                    leaf, psub = walk_disp_on_J(d[3], a, b, is_val, unfolds)
                    if (not is_val) and rl_sval.memo.get(id(d)) is None:
                        return leaf, "refl"
                    return leaf, f"let hc = {pcmp} in rw hc ({psub})"
                return d, "grind"
            return d, "refl"

        for j_idx, (a, b) in enumerate(intervals):
            h_sig = f"(hbt : b{col} ≡ true)"
            h_args = "hbt"
            if a is not None:
                h_sig += f" (hlo : ltb_ℤ c{col} {z_lit(a)} ≡ false)"
                h_args += " hlo"
            if b is not None:
                h_sig += f" (hhi : ltb_ℤ c{col} {z_lit(b + 1)} ≡ true)"
                h_args += " hhi"

            for is_val, kind_ch in ((True, "v"), (False, "b")):
                tgt_l = rv(disp) if is_val else rb(disp)
                tgt_r = ov(orig_tree) if is_val else ob(orig_tree)
                tgt_lj = rvj(disp) if is_val else rbj(disp)
                tgt_rj = ovj(orig_tree) if is_val else obj(orig_tree)
                unfolds: list[str] = []
                status, pay, p_orig = eval_orig_on_J(orig_tree, a, b, is_val, unfolds)
                leaf_d, p_disp = walk_disp_on_J(disp, a, b, is_val, unfolds)

                if status == "fail":
                    body = "grind"
                elif status == "zero":
                    if RL.is_const_zero(leaf_d):
                        if is_val:
                            unfolds.append(f"rl_e_{rl_index[id(leaf_d)]}")
                            body = (
                                f"let hd : {tgt_lj} ≡ wrapped 32 (pos 0) = {p_disp} in\n"
                                f"    let ho : {tgt_rj} ≡ wrapped 32 (pos 0) = {p_orig} in\n"
                                f"    hd ∙ sym ho"
                            )
                        else:
                            body = (
                                f"let hd : {tgt_lj} ≡ true = {p_disp} in\n"
                                f"    let ho : {tgt_rj} ≡ true = {p_orig} in\n"
                                f"    hd ∙ sym ho"
                            )
                    else:
                        body = "grind"
                else:
                    hit_orig = pay["hit_orig"]
                    hit_rew = pay["hit"]
                    hit_cid = pay["hit_cid"]
                    if id(leaf_d) == id(hit_rew):
                        p_hit = f"rl{kind_ch}_{hit_cid} {sargs_j}"
                        target_mid = ovj(hit_orig) if is_val else obj(hit_orig)
                        leaf_t = rvj(leaf_d) if is_val else rbj(leaf_d)
                        body = (
                            f"let hd : {tgt_lj} ≡ {leaf_t} = {p_disp} in\n"
                            f"    let hh : {leaf_t} ≡ {target_mid} = {p_hit} in\n"
                            f"    let ho : {tgt_rj} ≡ {target_mid} = {p_orig} in\n"
                            f"    hd ∙ hh ∙ sym ho"
                        )
                    elif leaf_d[0] == "add" and hit_orig[0] == "add":
                        inner_leaf, p_inner = walk_disp_on_J(leaf_d[1], a, b, is_val, unfolds)
                        k_in = RL.expr_key(inner_leaf)
                        k_adj = RL.expr_key(leaf_d[2])
                        k_h1 = RL.expr_key(hit_orig[1])
                        k_h2 = RL.expr_key(hit_orig[2])
                        if (k_in == k_h1 and k_adj == k_h2) or (k_in == k_h2 and k_adj == k_h1):
                            swapped = not (k_in == k_h1 and k_adj == k_h2)
                            ob_node = hit_orig[2 if swapped else 1]
                            oa_node = hit_orig[1 if swapped else 2]
                            if is_val:
                                unfolds.append(f"rl_e_{rl_index[id(leaf_d)]}")
                                unfolds.append(f"S.e_{orig_index[id(hit_orig)]}")
                                p_base_eq = emit_rl_orig_struct_eq(inner_leaf, ob_node, True, unfolds)
                                p_adj_eq = emit_rl_orig_struct_eq(leaf_d[2], oa_node, True, unfolds)
                                l1_t = raw_leaf(leaf_d[1]) if is_leaf(leaf_d[1]) else f"({rv(leaf_d[1])})"
                                l2_t = raw_leaf(leaf_d[2]) if is_leaf(leaf_d[2]) else f"({rv(leaf_d[2])})"
                                ob_t = raw_leaf(ob_node) if is_leaf(ob_node) else f"({ov(ob_node)})"
                                oa_t = raw_leaf(oa_node) if is_leaf(oa_node) else f"({ov(oa_node)})"

                                steps = []
                                cur_l, cur_r = l1_t, l2_t
                                if is_leaf(leaf_d[1]):
                                    unfolds.append(f"rl_e_{rl_index[id(leaf_d[1])]}")
                                    steps.append(f"sym (rl_inner_add_l {cur_l} {cur_r})")
                                    cur_l = f"({rv(leaf_d[1])})"
                                pre_lets = []
                                if p_inner != "refl":
                                    pre_lets.append(f"let h_in : {rvj(leaf_d[1])} ≡ {rvj(inner_leaf)} = {p_inner} in")
                                    steps.append(f"ap (λ t. wrapped 32 (t +ℤ {cur_r})) h_in")
                                    cur_l = f"({rv(inner_leaf)})"
                                if p_base_eq != "refl" or (is_leaf(inner_leaf) and not is_leaf(ob_node)) or (not is_leaf(inner_leaf)):
                                    pre_lets.append(f"let h_bs : {rvj(inner_leaf)} ≡ {ovj(ob_node)} = {p_base_eq.replace(SARGS, sargs_j)} in")
                                    steps.append(f"ap (λ t. wrapped 32 (t +ℤ {cur_r})) h_bs")
                                    cur_l = f"({ov(ob_node)})"
                                if is_leaf(ob_node):
                                    unfolds.append(f"S.e_{orig_index[id(ob_node)]}")
                                    steps.append(f"rl_inner_add_l {ob_t} {cur_r}")
                                    cur_l = ob_t

                                if not (is_leaf(leaf_d[2]) and is_leaf(oa_node) and leaf_d[2] == oa_node):
                                    if is_leaf(leaf_d[2]):
                                        unfolds.append(f"rl_e_{rl_index[id(leaf_d[2])]}")
                                        steps.append(f"sym (rl_inner_add_r {cur_l} {cur_r})")
                                        cur_r = f"({rv(leaf_d[2])})"
                                    pre_lets.append(f"let h_ad : {rvj(leaf_d[2])} ≡ {ovj(oa_node)} = {p_adj_eq.replace(SARGS, sargs_j)} in")
                                    steps.append(f"ap (λ t. wrapped 32 ({cur_l} +ℤ t)) h_ad")
                                    cur_r = f"({ov(oa_node)})"
                                    if is_leaf(oa_node):
                                        unfolds.append(f"S.e_{orig_index[id(oa_node)]}")
                                        steps.append(f"rl_inner_add_r {cur_l} {oa_t}")
                                        cur_r = oa_t
                                if swapped:
                                    steps.append(f"rl_w32_add_comm {cur_l} {cur_r}")
                                p_core = (" ∙ ".join(steps) if steps else "refl").replace(SARGS, sargs_j)
                                p_leaf_to_orig_j = (" ".join(pre_lets) + " " + p_core) if pre_lets else p_core
                                body = (
                                    f"let hd : {tgt_lj} ≡ {rvj(leaf_d)} = {p_disp} in\n"
                                    f"    let hf : {rvj(leaf_d)} ≡ {ovj(hit_orig)} = {p_leaf_to_orig_j} in\n"
                                    f"    let ho : {tgt_rj} ≡ {ovj(hit_orig)} = {p_orig} in\n"
                                    f"    hd ∙ hf ∙ sym ho"
                                )
                            else:
                                if rl_sval.memo.get(id(leaf_d)) is not None:
                                    unfolds.append(f"rl_ve_{rl_index[id(leaf_d)]}")
                                if orig_sval.memo.get(id(hit_orig)) is not None:
                                    unfolds.append(f"S.ve_{orig_index[id(hit_orig)]}")
                                p_base_eq = emit_rl_orig_struct_eq(inner_leaf, ob_node, False, unfolds)
                                p_adj_eq = emit_rl_orig_struct_eq(leaf_d[2], oa_node, False, unfolds)
                                l1_v = rl_sval.memo.get(id(leaf_d[1])) is not None
                                l2_v = rl_sval.memo.get(id(leaf_d[2])) is not None
                                o1_v = orig_sval.memo.get(id(hit_orig[1])) is not None
                                o2_v = orig_sval.memo.get(id(hit_orig[2])) is not None
                                ob_v = o2_v if swapped else o1_v
                                oa_v = o1_v if swapped else o2_v
                                if (not l1_v) and l2_v and (not ob_v) and oa_v:
                                    p_leaf_to_orig = p_adj_eq
                                elif (not l1_v) and (not l2_v) and (not o1_v) and (not o2_v):
                                    p_leaf_to_orig = "refl"
                                else:
                                    b_chain = p_inner if p_base_eq == "refl" else (p_base_eq if p_inner == "refl" else f"({p_inner}) ∙ ({p_base_eq})")
                                    if l1_v and l2_v and o1_v and o2_v:
                                        p_leaf_to_orig = f"ap (λ t. t && ({rb(leaf_d[2])})) ({b_chain}) ∙ ap (λ t. ({ob(ob_node)}) && t) ({p_adj_eq})" + (f" ∙ rl_and_comm ({ob(ob_node)}) ({ob(oa_node)})" if swapped else "")
                                    else:
                                        p_leaf_to_orig = f"let h1 : {rb(leaf_d[1])} ≡ {ob(ob_node)} = {b_chain} in let h2 : {rb(leaf_d[2])} ≡ {ob(oa_node)} = {p_adj_eq} in rw (h1, h2) ({'rl_and_comm _ _' if (swapped and ob_v and oa_v) else 'refl'})"
                                p_leaf_to_orig_j = p_leaf_to_orig.replace(SARGS, sargs_j)
                                body = (
                                    f"let hd : {tgt_lj} ≡ {rbj(leaf_d)} = {p_disp} in\n"
                                    f"    let hf : {rbj(leaf_d)} ≡ {obj(hit_orig)} = {p_leaf_to_orig_j} in\n"
                                    f"    let ho : {tgt_rj} ≡ {obj(hit_orig)} = {p_orig} in\n"
                                    f"    hd ∙ hf ∙ sym ho"
                                )
                        else:
                            body = "grind"
                    else:
                        body = "grind"

                u_line = f"unfolding {' '.join(dict.fromkeys(unfolds))}\n" if unfolds else ""
                wrapped_body = f"rw hbt (\n    {body})" if body != "grind" else "grind"
                lemmas.append(
                    f"rs_{cid}_{kind_ch}_J{j_idx} : ({CS} : ℤ) ({BS} : Bool) {h_sig} → {tgt_l} ≡ {tgt_r}\n"
                    f"{u_line}"
                    f"rs_{cid}_{kind_ch}_J{j_idx} {SARGS} {h_args} =\n"
                    f"    {wrapped_body}\n"
                )

        def emit_split_expr(lo_j: int, hi_j: int, kind_ch: str, lo_h: str | None, hi_h: str | None, indent: str) -> str:
            if lo_j == hi_j:
                args = "hbt"
                if lo_h is not None:
                    args += f" {lo_h}"
                if hi_h is not None:
                    args += f" {hi_h}"
                return f"rs_{cid}_{kind_ch}_J{lo_j} {SARGS} {args}"
            mid = (lo_j + hi_j) // 2
            t_val = thresholds[mid]
            hl = f"hl_{mid}"
            hr = f"hr_{mid}"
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


def emit_chained_equiv_proof(
    rl_res: dict,
    simp_res: dict,
    orig_order, orig_index, orig_sval,
    rl_order, rl_index, rl_sval,
    simp_order, simp_index, simp_sval,
    simp_alias: str = "Simp",
) -> tuple[str, set[str]]:
    """Emit both rl_eq_orig and simp_eq_rl (adapted from emit_equiv_proof), chained into simp_eq_orig."""
    rl_code, mod1 = emit_rl_equiv_lemmas(
        rl_res, orig_order, orig_index, orig_sval, rl_order, rl_index, rl_sval
    )
    simp_code_raw, mod2 = EP.emit_equiv_lemmas(
        simp_res, rl_order, rl_index, rl_sval, simp_order, simp_index, simp_sval, simp_alias=simp_alias
    )
    simp_code = (
        simp_code_raw
        .replace("S.e_", "rl_e_")
        .replace("S.ve_", "rl_ve_")
        .replace("S.case_row", "rl_case_row")
        .replace("S.valid_row", "rl_valid_row")
        .replace("simp_eq_orig_val", "simp_eq_rl_val")
        .replace("simp_eq_orig_valid", "simp_eq_rl_valid")
    )

    chain = "\n".join([
        f"simp_eq_orig_val : ({CS} : ℤ) ({BS} : Bool) → {simp_alias}.case_row {SARGS} ≡ S.case_row {SARGS}",
        f"simp_eq_orig_val {SARGS} = simp_eq_rl_val {SARGS} ∙ rl_eq_orig_val {SARGS}",
        "",
        f"simp_eq_orig_valid : ({CS} : ℤ) ({BS} : Bool) → {simp_alias}.valid_row {SARGS} ≡ S.valid_row {SARGS}",
        f"simp_eq_orig_valid {SARGS} = simp_eq_rl_valid {SARGS} ∙ rl_eq_orig_valid {SARGS}",
        "",
    ])
    return rl_code + "\n" + simp_code + "\n" + chain, (mod1 | mod2)


def emit_direct_rl_proof(
    rl_res: dict,
    orig_order, orig_index, orig_sval,
    rl_order, rl_index, rl_sval,
    simp_alias: str = "Simp",
) -> tuple[str, set[str]]:
    """Prove Simp.case_row == S.case_row and Simp.valid_row == S.valid_row directly (no local rl_ copy)."""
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
