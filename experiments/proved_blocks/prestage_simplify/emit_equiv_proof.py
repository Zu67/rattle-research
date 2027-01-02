#!/usr/bin/env python3
"""Emit machine-checked AnTT equivalence proofs between a simplified nullable expression
crate (Simp) and the unmodified original whole-expression specification (S).

Proves both:
  simp_eq_orig_val   : (c0..c3 : Z) (b0..b3 : Bool) -> Simp.case_row c0..3 b0..3 == S.case_row c0..3 b0..3
  simp_eq_orig_valid : (c0..c3 : Z) (b0..b3 : Bool) -> Simp.valid_row c0..3 b0..3 == S.valid_row c0..3 b0..3

Uses only pure Z and Bool reasoning (0 axioms, 0 admits, 0 escapes).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.setrecursionlimit(50000)

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (PB.parent / "verified_compiler",):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N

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


def env_facts(env) -> list[tuple[int, str, int | None]]:
    out = []
    for col in range(NCOL):
        bstate, lo, hi = env[col]
        if bstate == "false":
            out.append((col, "bfalse", None))
        elif bstate == "true":
            out.append((col, "btrue", None))
            if lo is not None:
                out.append((col, "tlo", lo))
            if hi is not None:
                out.append((col, "thi", hi))
        else:
            if lo is not None:
                out.append((col, "alo", lo))
            if hi is not None:
                out.append((col, "ahi", hi))
    return out


def fact_type(col: int, kind: str, val: int | None) -> str:
    if kind == "bfalse":
        return f"(b{col} ≡ false)"
    if kind == "btrue":
        return f"(b{col} ≡ true)"
    if kind == "tlo":
        return f"(ltb_ℤ c{col} {z_lit(val)} ≡ false)"
    if kind == "thi":
        return f"(ltb_ℤ {z_lit(val)} c{col} ≡ false)"
    if kind == "alo":
        return f"(b{col} ≡ true → ltb_ℤ c{col} {z_lit(val)} ≡ false)"
    if kind == "ahi":
        return f"(b{col} ≡ true → ltb_ℤ {z_lit(val)} c{col} ≡ false)"
    raise ValueError((col, kind, val))


def emit_equiv_lemmas(
    simp_res: dict,
    orig_order, orig_index, orig_sval,
    simp_order, simp_index, simp_sval,
    simp_alias: str = "Simp",
) -> tuple[str, set[str]]:
    certs = simp_res["certs"]
    root_cid = simp_res["root_cid"]

    order_cids = []
    seen_cids = set()

    def collect(cid: int):
        if cid in seen_cids:
            return
        seen_cids.add(cid)
        c = certs[cid]
        for k in ("ca", "cb", "cc", "ct", "cf"):
            if k in c:
                collect(c[k])
        order_cids.append(cid)

    collect(root_cid)

    used_inner: set[tuple[str, str]] = set()
    used_ident: set[str] = set()

    def orig_v_term(node) -> str:
        return f"S.e_{orig_index[id(node)]} {SARGS}"

    def simp_v_term(node) -> str:
        if id(node) in simp_index:
            return f"{simp_alias}.e_{simp_index[id(node)]} {SARGS}"
        if node[0] == "const":
            return f"wrapped 32 {z_lit(node[1])}"
        if node[0] == "col":
            return f"wrapped 32 c{node[1]}"
        raise KeyError(f"Non-leaf node missing from simp_index: {node}")

    def orig_b_term(node) -> str:
        if orig_sval.memo[id(node)] is None:
            return "true"
        return f"S.ve_{orig_index[id(node)]} {SARGS}"

    def has_simp_val(node) -> bool:
        if id(node) in simp_sval.memo:
            return simp_sval.memo[id(node)] is not None
        return node[0] == "col"

    def simp_b_term(node) -> str:
        if id(node) in simp_index:
            if simp_sval.memo.get(id(node)) is None:
                return "true"
            return f"{simp_alias}.ve_{simp_index[id(node)]} {SARGS}"
        if node[0] == "col":
            return f"b{node[1]}"
        return "true"

    def fact_params(env) -> tuple[str, str, dict]:
        facts = env_facts(env)
        sig_parts = []
        param_names = []
        fmap = {}
        for idx, (col, kind, val) in enumerate(facts):
            pname = f"h{idx}"
            sig_parts.append(f"({pname} : {fact_type(col, kind, val)})")
            param_names.append(pname)
            fmap[(col, kind)] = (pname, val)
        sig = (" " + " ".join(sig_parts)) if sig_parts else ""
        pstr = (" " + " ".join(param_names)) if param_names else ""
        return sig, pstr, fmap

    def prove_pred_decided(cmp, always: bool, fmap: dict) -> str:
        op, col, imm = cmp
        if not always:
            if (col, "bfalse") in fmap:
                hb, _ = fmap[(col, "bfalse")]
                return f"rw {hb} refl"
            if op == "gt":
                if (col, "thi") in fmap:
                    hhi, _ = fmap[(col, "thi")]
                    return f"let hc : ltb_ℤ {z_lit(imm)} c{col} ≡ false = grind only ({hhi}) in rw hc (and_false_r b{col})"
                if (col, "ahi") in fmap:
                    hahi, _ = fmap[(col, "ahi")]
                    return (
                        f"elim (bool_cases b{col}) [\n"
                        f"        inl hbt ↦ let hc : ltb_ℤ {z_lit(imm)} c{col} ≡ false = grind only ({hahi} hbt) in rw (hbt, hc) refl\n"
                        f"      | inr hbf ↦ rw hbf refl\n"
                        f"      ]"
                    )
            else:
                if (col, "tlo") in fmap:
                    hlo, _ = fmap[(col, "tlo")]
                    return f"let hc : ltb_ℤ c{col} {z_lit(imm)} ≡ false = grind only ({hlo}) in rw hc (and_false_r b{col})"
                if (col, "alo") in fmap:
                    halo, _ = fmap[(col, "alo")]
                    return (
                        f"elim (bool_cases b{col}) [\n"
                        f"        inl hbt ↦ let hc : ltb_ℤ c{col} {z_lit(imm)} ≡ false = grind only ({halo} hbt) in rw (hbt, hc) refl\n"
                        f"      | inr hbf ↦ rw hbf refl\n"
                        f"      ]"
                    )
            return "grind"
        else:
            hb_term = fmap[(col, "btrue")][0] if (col, "btrue") in fmap else "grind"
            if op == "gt" and (col, "tlo") in fmap:
                hlo, _ = fmap[(col, "tlo")]
                return f"let hc : ltb_ℤ {z_lit(imm)} c{col} ≡ true = grind only ({hlo}) in rw ({hb_term}, hc) refl"
            if op == "lt" and (col, "thi") in fmap:
                hhi, _ = fmap[(col, "thi")]
                return f"let hc : ltb_ℤ c{col} {z_lit(imm)} ≡ true = grind only ({hhi}) in rw ({hb_term}, hc) refl"
            return "grind"

    def build_branch_args(cmp, is_true_branch: bool, parent_env, child_env, fmap: dict, h_branch: str) -> tuple[list[str], list[str]]:
        op, col, imm = cmp
        lets = []
        args = []
        c_facts = env_facts(child_env)

        if is_true_branch:
            hb_t = "hb_t"
            hc_t = "hc_t"
            lets.append(f"let {hb_t} : b{col} ≡ true = and_eq_true_l b{col} _ {h_branch} in")
            if op == "gt":
                lets.append(f"let {hc_t} : ltb_ℤ {z_lit(imm)} c{col} ≡ true = and_eq_true_r b{col} _ {h_branch} in")
            else:
                lets.append(f"let {hc_t} : ltb_ℤ c{col} {z_lit(imm)} ≡ true = and_eq_true_r b{col} _ {h_branch} in")
            for idx, (fc, fk, fv) in enumerate(c_facts):
                if fc != col:
                    args.append(fmap[(fc, fk)][0])
                elif fk == "btrue":
                    args.append(hb_t)
                elif fk == "tlo":
                    if (col, "tlo") in fmap and fmap[(col, "tlo")][1] == fv:
                        args.append(fmap[(col, "tlo")][0])
                    elif (col, "alo") in fmap and fmap[(col, "alo")][1] == fv:
                        vn = f"gt_{idx}"
                        lets.append(f"let {vn} : {fact_type(fc, fk, fv)} = {fmap[(col, 'alo')][0]} {hb_t} in")
                        args.append(vn)
                    else:
                        vn = f"gt_{idx}"
                        lets.append(f"let {vn} : {fact_type(fc, fk, fv)} = grind only ({hc_t}) in")
                        args.append(vn)
                elif fk == "thi":
                    if (col, "thi") in fmap and fmap[(col, "thi")][1] == fv:
                        args.append(fmap[(col, "thi")][0])
                    elif (col, "ahi") in fmap and fmap[(col, "ahi")][1] == fv:
                        vn = f"gt_{idx}"
                        lets.append(f"let {vn} : {fact_type(fc, fk, fv)} = {fmap[(col, 'ahi')][0]} {hb_t} in")
                        args.append(vn)
                    else:
                        vn = f"gt_{idx}"
                        lets.append(f"let {vn} : {fact_type(fc, fk, fv)} = grind only ({hc_t}) in")
                        args.append(vn)
                else:
                    raise ValueError(f"Unexpected true-branch fact {(fc, fk, fv)}")
        else:
            for idx, (fc, fk, fv) in enumerate(c_facts):
                if fc != col:
                    args.append(fmap[(fc, fk)][0])
                elif fk == "bfalse":
                    if (col, "bfalse") in fmap:
                        args.append(fmap[(col, "bfalse")][0])
                    else:
                        vn = f"gf_{idx}"
                        if op == "gt":
                            halo = fmap[(col, "alo")][0]
                            lets.append(
                                f"let {vn} : b{col} ≡ false = elim (bool_cases b{col}) [\n"
                                f"        inl hbt ↦ let hc : ltb_ℤ {z_lit(imm)} c{col} ≡ false = and_eq_false_r b{col} _ hbt {h_branch} in absurd (grind only ({halo} hbt, hc))\n"
                                f"      | inr hbf ↦ hbf\n"
                                f"      ] in"
                            )
                        else:
                            hahi = fmap[(col, "ahi")][0]
                            lets.append(
                                f"let {vn} : b{col} ≡ false = elim (bool_cases b{col}) [\n"
                                f"        inl hbt ↦ let hc : ltb_ℤ c{col} {z_lit(imm)} ≡ false = and_eq_false_r b{col} _ hbt {h_branch} in absurd (grind only ({hahi} hbt, hc))\n"
                                f"      | inr hbf ↦ hbf\n"
                                f"      ] in"
                            )
                        args.append(vn)
                elif fk == "btrue":
                    args.append(fmap[(col, "btrue")][0])
                elif fk == "tlo":
                    if (col, "tlo") in fmap and fmap[(col, "tlo")][1] == fv:
                        args.append(fmap[(col, "tlo")][0])
                    else:
                        hb = fmap[(col, "btrue")][0]
                        vn = f"gf_{idx}"
                        lets.append(f"let {vn} : {fact_type(fc, fk, fv)} = let hc : ltb_ℤ c{col} {z_lit(imm)} ≡ false = and_eq_false_r b{col} _ {hb} {h_branch} in grind only (hc) in")
                        args.append(vn)
                elif fk == "thi":
                    if (col, "thi") in fmap and fmap[(col, "thi")][1] == fv:
                        args.append(fmap[(col, "thi")][0])
                    else:
                        hb = fmap[(col, "btrue")][0]
                        vn = f"gf_{idx}"
                        lets.append(f"let {vn} : {fact_type(fc, fk, fv)} = let hc : ltb_ℤ {z_lit(imm)} c{col} ≡ false = and_eq_false_r b{col} _ {hb} {h_branch} in grind only (hc) in")
                        args.append(vn)
                elif fk == "alo":
                    if (col, "alo") in fmap and fmap[(col, "alo")][1] == fv:
                        args.append(fmap[(col, "alo")][0])
                    else:
                        vn = f"gf_{idx}"
                        lets.append(f"let {vn} : {fact_type(fc, fk, fv)} = λ hbt. let hc : ltb_ℤ c{col} {z_lit(imm)} ≡ false = and_eq_false_r b{col} _ hbt {h_branch} in grind only (hc) in")
                        args.append(vn)
                elif fk == "ahi":
                    if (col, "ahi") in fmap and fmap[(col, "ahi")][1] == fv:
                        args.append(fmap[(col, "ahi")][0])
                    else:
                        vn = f"gf_{idx}"
                        lets.append(f"let {vn} : {fact_type(fc, fk, fv)} = λ hbt. let hc : ltb_ℤ {z_lit(imm)} c{col} ≡ false = and_eq_false_r b{col} _ hbt {h_branch} in grind only (hc) in")
                        args.append(vn)
                else:
                    raise ValueError(f"Unexpected false-branch fact {(fc, fk, fv)}")
        return lets, args

    def emit_arith_bridge(op: str, orig_a, orig_b, simp_a, simp_b, ha_term: str, hb_term: str, unfolds: list[str]) -> str:
        def raw_of(n):
            return f"c{n[1]}" if n[0] == "col" else z_lit(n[1])

        def is_leaf(n):
            return n[0] in ("col", "const")

        steps = []
        lhs_a = raw_of(simp_a) if is_leaf(simp_a) else f"({simp_v_term(simp_a)})"
        lhs_b = raw_of(simp_b) if is_leaf(simp_b) else f"({simp_v_term(simp_b)})"
        rhs_a = raw_of(orig_a) if is_leaf(orig_a) else f"({orig_v_term(orig_a)})"
        rhs_b = raw_of(orig_b) if is_leaf(orig_b) else f"({orig_v_term(orig_b)})"

        cur_a = lhs_a
        cur_b = lhs_b

        if is_leaf(simp_a) and not is_leaf(orig_a):
            used_inner.add((op, "l"))
            if id(simp_a) in simp_index:
                unfolds.append(f"{simp_alias}.e_{simp_index[id(simp_a)]}")
            steps.append(f"sym (inner_{op}_l {raw_of(simp_a)} {cur_b})")
            cur_a = f"({simp_v_term(simp_a)})"

        if is_leaf(simp_b) and not is_leaf(orig_b):
            used_inner.add((op, "r"))
            if id(simp_b) in simp_index:
                unfolds.append(f"{simp_alias}.e_{simp_index[id(simp_b)]}")
            steps.append(f"sym (inner_{op}_r {cur_a} {raw_of(simp_b)})")
            cur_b = f"({simp_v_term(simp_b)})"

        if not (is_leaf(simp_a) and is_leaf(orig_a) and simp_a == orig_a):
            if is_leaf(orig_a):
                if id(simp_a) in simp_index:
                    unfolds.append(f"{simp_alias}.e_{simp_index[id(simp_a)]}")
                unfolds.append(f"S.e_{orig_index[id(orig_a)]}")
            steps.append(f"ap (λ t. wrapped 32 (t {Z_OP[op]} {cur_b})) ({ha_term})")
            cur_a = rhs_a

        if not (is_leaf(simp_b) and is_leaf(orig_b) and simp_b == orig_b):
            if is_leaf(orig_b):
                if id(simp_b) in simp_index:
                    unfolds.append(f"{simp_alias}.e_{simp_index[id(simp_b)]}")
                unfolds.append(f"S.e_{orig_index[id(orig_b)]}")
            steps.append(f"ap (λ t. wrapped 32 ({cur_a} {Z_OP[op]} t)) ({hb_term})")
            cur_b = rhs_b

        return " ∙ ".join(steps) if steps else "refl"

    val_lemmas = []
    valid_lemmas = []

    for cid in order_cids:
        c = certs[cid]
        tag = c["tag"]
        orig_n = c["orig"]
        simp_n = c["simp"]
        env = c["env"]
        sig, pstr, fmap = fact_params(env)
        o_idx = orig_index[id(orig_n)]
        s_idx = simp_index.get(id(simp_n))

        v_unfolds = ([f"{simp_alias}.e_{s_idx}"] if s_idx is not None else []) + [f"S.e_{o_idx}"]
        v_head = f"eqv_{cid} : ({CS} : ℤ) ({BS} : Bool){sig} → {simp_v_term(simp_n)} ≡ {orig_v_term(orig_n)}"

        if tag == "leaf":
            v_body = "refl"
        elif tag == "const_fold":
            op = c["op"]
            sa, sb = c["sa"], c["sb"]
            ca, cb = c["ca"], c["cb"]
            ha = f"eqv_{ca} {SARGS}{pstr}"
            hb = f"eqv_{cb} {SARGS}{pstr}"
            bridge = emit_arith_bridge(op, orig_n[1], orig_n[2], sa, sb, ha, hb, v_unfolds)
            v_body = (
                f"let hc : wrapped 32 {z_lit(c['val'])} ≡ wrapped 32 ({z_lit(sa[1])} {Z_OP[op]} {z_lit(sb[1])}) = refl in\n"
                f"    hc ∙ ({bridge})"
            )
        elif tag == "ident":
            rule = c["rule"]
            used_ident.add(rule)
            op = orig_n[0]
            sa, sb = c["sa"], c["sb"]
            ca, cb = c["ca"], c["cb"]
            ha = f"eqv_{ca} {SARGS}{pstr}"
            hb = f"eqv_{cb} {SARGS}{pstr}"
            bridge = emit_arith_bridge(op, orig_n[1], orig_n[2], sa, sb, ha, hb, v_unfolds)
            if rule in ("add_zero_r", "sub_zero_r", "mul_one_r"):
                if sa[0] in ("col", "const"):
                    raw_a = f"c{sa[1]}" if sa[0] == "col" else z_lit(sa[1])
                    v_body = f"sym (id_{rule} {raw_a}) ∙ ({bridge})"
                else:
                    v_unfolds = [f"S.e_{o_idx}"]
                    v_body = f"sym (w32_se_{s_idx} {SARGS}) ∙ sym (id_{rule} ({simp_v_term(sa)})) ∙ ({bridge})"
            else:
                if sb[0] in ("col", "const"):
                    raw_b = f"c{sb[1]}" if sb[0] == "col" else z_lit(sb[1])
                    v_body = f"sym (id_{rule} {raw_b}) ∙ ({bridge})"
                else:
                    v_unfolds = [f"S.e_{o_idx}"]
                    v_body = f"sym (w32_se_{s_idx} {SARGS}) ∙ sym (id_{rule} ({simp_v_term(sb)})) ∙ ({bridge})"
        elif tag == "arith":
            op = c["op"]
            sa, sb = c["sa"], c["sb"]
            ca, cb = c["ca"], c["cb"]
            ha = f"eqv_{ca} {SARGS}{pstr}"
            hb = f"eqv_{cb} {SARGS}{pstr}"
            v_body = emit_arith_bridge(op, orig_n[1], orig_n[2], sa, sb, ha, hb, v_unfolds)
        elif tag == "mut_unsound_mul0":
            v_body = "grind"
        elif tag == "decided":
            v_unfolds = [f"S.e_{o_idx}"]
            cmp = orig_n[1]
            always = c["always"]
            cc = c["cc"]
            val_str = "true" if always else "false"
            d_proof = prove_pred_decided(cmp, always, fmap)
            v_body = (
                f"let d : {pred_str(cmp)} ≡ {val_str} = {d_proof} in\n"
                f"    rw d (eqv_{cc} {SARGS}{pstr})"
            )
        elif tag in ("same_arm", "split"):
            if tag == "same_arm":
                v_unfolds = [f"S.e_{o_idx}"] + ([f"{simp_alias}.e_{s_idx}"] if s_idx is not None and simp_n[0] in ("col", "const") else [])
            else:
                for ch_c, ch_s in ((c["st_node"], simp_n[2]), (c["sf_node"], simp_n[3])):
                    if id(ch_c) not in simp_index and id(ch_s) in simp_index:
                        v_unfolds.append(f"{simp_alias}.e_{simp_index[id(ch_s)]}")
            cmp = orig_n[1]
            lets_t, args_t = build_branch_args(cmp, True, env, c["env_t"], fmap, "ht")
            lets_f, args_f = build_branch_args(cmp, False, env, c["env_f"], fmap, "hf")
            at_str = (" " + " ".join(args_t)) if args_t else ""
            af_str = (" " + " ".join(args_f)) if args_f else ""
            lt_code = ("\n        ".join(lets_t) + "\n        ") if lets_t else ""
            lf_code = ("\n        ".join(lets_f) + "\n        ") if lets_f else ""
            v_body = (
                f"elim (bool_cases {pred_str(cmp)}) [\n"
                f"      inl ht ↦ rw ht (\n"
                f"        {lt_code}eqv_{c['ct']} {SARGS}{at_str})\n"
                f"    | inr hf ↦ rw hf (\n"
                f"        {lf_code}eqv_{c['cf']} {SARGS}{af_str})\n"
                f"    ]"
            )
        else:
            raise ValueError(tag)

        u_line = f"unfolding {' '.join(dict.fromkeys(v_unfolds))}\n" if v_unfolds else ""
        val_lemmas.append(f"{v_head}\n{u_line}eqv_{cid} {SARGS}{pstr} =\n    {v_body}\n")

        b_unfolds = []
        if s_idx is not None and simp_sval.memo.get(id(simp_n)) is not None and tag not in ("decided", "same_arm", "ident"):
            b_unfolds.append(f"{simp_alias}.ve_{s_idx}")
        if orig_sval.memo[id(orig_n)] is not None:
            b_unfolds.append(f"S.ve_{o_idx}")
        b_head = f"eqb_{cid} : ({CS} : ℤ) ({BS} : Bool){sig} → {simp_b_term(simp_n)} ≡ {orig_b_term(orig_n)}"

        if tag == "leaf" or (orig_sval.memo[id(orig_n)] is None and (not has_simp_val(simp_n)) and tag != "mut_unsound_mul0"):
            b_body = "refl"
        elif tag == "const_fold":
            ca, cb = c["ca"], c["cb"]
            ha = f"eqb_{ca} {SARGS}{pstr}"
            hb = f"eqb_{cb} {SARGS}{pstr}"
            oa_v = orig_sval.memo[id(orig_n[1])] is not None
            ob_v = orig_sval.memo[id(orig_n[2])] is not None
            if not oa_v and not ob_v:
                b_body = "refl"
            elif oa_v and not ob_v:
                b_body = ha
            elif not oa_v and ob_v:
                b_body = hb
            else:
                b_body = f"rw (sym ({ha}), sym ({hb})) refl"
        elif tag == "ident":
            ca, cb = c["ca"], c["cb"]
            ha = f"eqb_{ca} {SARGS}{pstr}"
            hb = f"eqb_{cb} {SARGS}{pstr}"
            oa_v = orig_sval.memo[id(orig_n[1])] is not None
            ob_v = orig_sval.memo[id(orig_n[2])] is not None
            if c["rule"] in ("add_zero_r", "sub_zero_r", "mul_one_r"):
                if not oa_v and not ob_v:
                    b_body = "refl"
                elif oa_v and not ob_v:
                    b_body = ha
                elif not oa_v and ob_v:
                    b_body = hb
                else:
                    b_body = f"sym (and_true_r ({simp_b_term(simp_n)})) ∙ ap (λ t. t && true) ({ha}) ∙ ap (λ t. {orig_b_term(orig_n[1])} && t) ({hb})"
            else:
                if not oa_v and not ob_v:
                    b_body = "refl"
                elif oa_v and not ob_v:
                    b_body = ha
                elif not oa_v and ob_v:
                    b_body = hb
                else:
                    b_body = f"ap (λ t. t && {simp_b_term(simp_n)}) ({hb}) ∙ ap (λ t. {orig_b_term(orig_n[1])} && t) ({ha})"
        elif tag == "arith":
            ca, cb = c["ca"], c["cb"]
            for ch_c, ch_s in ((c["sa"], simp_n[1]), (c["sb"], simp_n[2])):
                if id(ch_c) not in simp_index and id(ch_s) in simp_index and simp_sval.memo.get(id(ch_s)) is not None:
                    b_unfolds.append(f"{simp_alias}.ve_{simp_index[id(ch_s)]}")
            ha = f"eqb_{ca} {SARGS}{pstr}"
            hb = f"eqb_{cb} {SARGS}{pstr}"
            sa_v = has_simp_val(c["sa"])
            sb_v = has_simp_val(c["sb"])
            oa_v = orig_sval.memo[id(orig_n[1])] is not None
            ob_v = orig_sval.memo[id(orig_n[2])] is not None
            if not sa_v and not sb_v:
                if not oa_v and not ob_v:
                    b_body = "refl"
                elif oa_v and not ob_v:
                    b_body = ha
                elif not oa_v and ob_v:
                    b_body = hb
                else:
                    b_body = f"rw (sym ({ha}), sym ({hb})) refl"
            elif sa_v and not sb_v:
                if oa_v and not ob_v:
                    b_body = ha
                elif oa_v and ob_v:
                    b_body = f"sym (and_true_r ({simp_b_term(c['sa'])})) ∙ ap (λ t. t && true) ({ha}) ∙ ap (λ t. {orig_b_term(orig_n[1])} && t) ({hb})"
                else:
                    b_body = "grind"
            elif not sa_v and sb_v:
                if not oa_v and ob_v:
                    b_body = hb
                elif oa_v and ob_v:
                    b_body = f"ap (λ t. t && {simp_b_term(c['sb'])}) ({ha}) ∙ ap (λ t. {orig_b_term(orig_n[1])} && t) ({hb})"
                else:
                    b_body = "grind"
            else:
                b_body = f"ap (λ t. t && {simp_b_term(c['sb'])}) ({ha}) ∙ ap (λ t. {orig_b_term(orig_n[1])} && t) ({hb})"
        elif tag == "mut_unsound_mul0":
            b_body = "grind"
        elif tag == "decided":
            cmp = orig_n[1]
            always = c["always"]
            cc = c["cc"]
            val_str = "true" if always else "false"
            d_proof = prove_pred_decided(cmp, always, fmap)
            b_body = (
                f"let d : {pred_str(cmp)} ≡ {val_str} = {d_proof} in\n"
                f"    rw d (eqb_{cc} {SARGS}{pstr})"
            )
        elif tag in ("same_arm", "split"):
            if tag == "same_arm" and s_idx is not None and simp_n[0] in ("col", "const") and simp_sval.memo.get(id(simp_n)) is not None:
                b_unfolds.append(f"{simp_alias}.ve_{s_idx}")
            elif tag == "split":
                for ch_c, ch_s in ((c["st_node"], simp_n[2]), (c["sf_node"], simp_n[3])):
                    if id(ch_c) not in simp_index and id(ch_s) in simp_index and simp_sval.memo.get(id(ch_s)) is not None:
                        b_unfolds.append(f"{simp_alias}.ve_{simp_index[id(ch_s)]}")
            cmp = orig_n[1]
            lets_t, args_t = build_branch_args(cmp, True, env, c["env_t"], fmap, "ht")
            lets_f, args_f = build_branch_args(cmp, False, env, c["env_f"], fmap, "hf")
            at_str = (" " + " ".join(args_t)) if args_t else ""
            af_str = (" " + " ".join(args_f)) if args_f else ""
            lt_code = ("\n        ".join(lets_t) + "\n        ") if lets_t else ""
            lf_code = ("\n        ".join(lets_f) + "\n        ") if lets_f else ""
            b_body = (
                f"elim (bool_cases {pred_str(cmp)}) [\n"
                f"      inl ht ↦ rw ht (\n"
                f"        {lt_code}eqb_{c['ct']} {SARGS}{at_str})\n"
                f"    | inr hf ↦ rw hf (\n"
                f"        {lf_code}eqb_{c['cf']} {SARGS}{af_str})\n"
                f"    ]"
            )
        else:
            raise ValueError(tag)

        bu_line = f"unfolding {' '.join(dict.fromkeys(b_unfolds))}\n" if b_unfolds else ""
        valid_lemmas.append(f"{b_head}\n{bu_line}eqb_{cid} {SARGS}{pstr} =\n    {b_body}\n")

    w32_helpers = []
    if used_ident:
        for node in simp_order:
            i = simp_index[id(node)]
            kind = node[0]
            if kind == "col":
                inner_e = f"c{node[1]}"
            elif kind == "const":
                inner_e = z_lit(node[1])
            elif kind in Z_OP:
                la = f"c{node[1][1]}" if node[1][0] == "col" else (z_lit(node[1][1]) if node[1][0] == "const" else f"({simp_alias}.e_{simp_index[id(node[1])]} {SARGS})")
                lb = f"c{node[2][1]}" if node[2][0] == "col" else (z_lit(node[2][1]) if node[2][0] == "const" else f"({simp_alias}.e_{simp_index[id(node[2])]} {SARGS})")
                inner_e = f"({la} {Z_OP[kind]} {lb})"
            if kind in ("col", "const") or kind in Z_OP:
                w32_helpers.append(
                    f"w32_se_{i} : ({CS} : ℤ) ({BS} : Bool) → wrapped 32 ({simp_alias}.e_{i} {SARGS}) ≡ {simp_alias}.e_{i} {SARGS}\n"
                    f"unfolding {simp_alias}.e_{i}\n"
                    f"w32_se_{i} {SARGS} = wrap32_idem {inner_e}\n"
                )
            elif kind == "if":
                ia = simp_index[id(node[2])]
                ib = simp_index[id(node[3])]
                w32_helpers.append(
                    f"w32_se_{i} : ({CS} : ℤ) ({BS} : Bool) → wrapped 32 ({simp_alias}.e_{i} {SARGS}) ≡ {simp_alias}.e_{i} {SARGS}\n"
                    f"unfolding {simp_alias}.e_{i}\n"
                    f"w32_se_{i} {SARGS} = wrap32_cond {pred_str(node[1])} ({simp_alias}.e_{ia} {SARGS}) ({simp_alias}.e_{ib} {SARGS}) (w32_se_{ia} {SARGS}) (w32_se_{ib} {SARGS})\n"
                )

    helpers = [
        "bool_cases : (b : Bool) → (b ≡ true) ⊎ (b ≡ false)",
        "bool_cases true = inl refl",
        "bool_cases false = inr refl",
        "",
        "and_true_r : (b : Bool) → (b && true) ≡ b",
        "and_true_r true = refl",
        "and_true_r false = refl",
        "",
        "and_false_r : (b : Bool) → (b && false) ≡ false",
        "and_false_r true = refl",
        "and_false_r false = refl",
        "",
        "and_eq_true_l : (a b : Bool) → (a && b) ≡ true → a ≡ true",
        "and_eq_true_l true b h = refl",
        "and_eq_true_l false b h = h",
        "",
        "and_eq_true_r : (a b : Bool) → (a && b) ≡ true → b ≡ true",
        "and_eq_true_r true b h = h",
        "and_eq_true_r false b h = absurd (grind only (h))",
        "",
        "and_eq_false_r : (a b : Bool) → a ≡ true → (a && b) ≡ false → b ≡ false",
        "and_eq_false_r true b ha hab = hab",
        "and_eq_false_r false b ha hab = absurd (grind only (ha))",
        "",
    ]

    mod_imports: set[str] = set()
    if used_inner:
        mod_imports.add("modulo-lt")
        helpers += [
            "wrap_mod : (b : ℤ) → modulo (wrapped 32 b) (2 ^ 32) ≡ modulo b (2 ^ 32)",
            "unfolding wrapped",
            "wrap_mod b = grind (modulo-lt (2 ^ 32) (grind) b)",
            "",
        ]
        for op, side in sorted(used_inner):
            mod_imports.add(f"modulo-{op}")
            o = Z_OP[op]
            a_t, b_t = ("(wrapped 32 a)", "b") if side == "l" else ("a", "(wrapped 32 b)")
            w_arg = "a" if side == "l" else "b"
            helpers += [
                f"inner_{op}_{side} : (a b : ℤ) → wrapped 32 ({a_t} {o} {b_t}) ≡ wrapped 32 (a {o} b)",
                f"inner_{op}_{side} a b =",
                f"    let same : modulo ({a_t} {o} {b_t}) (2 ^ 32) ≡ modulo (a {o} b) (2 ^ 32) =",
                f"      rw (modulo-{op} (2 ^ 32) (grind) {a_t} {b_t}, modulo-{op} (2 ^ 32) (grind) a b, wrap_mod {w_arg}) refl in",
                "    rw same refl",
                "",
            ]

    ident_defs = {
        "add_zero_r": "id_add_zero_r : (x : ℤ) → wrapped 32 (x +ℤ pos 0) ≡ wrapped 32 x\nid_add_zero_r x = let e : (x +ℤ pos 0) ≡ x = grind in ap (wrapped 32) e\n",
        "add_zero_l": "id_add_zero_l : (x : ℤ) → wrapped 32 (pos 0 +ℤ x) ≡ wrapped 32 x\nid_add_zero_l x = let e : (pos 0 +ℤ x) ≡ x = grind in ap (wrapped 32) e\n",
        "sub_zero_r": "id_sub_zero_r : (x : ℤ) → wrapped 32 (x -ℤ pos 0) ≡ wrapped 32 x\nid_sub_zero_r x = let e : (x -ℤ pos 0) ≡ x = grind in ap (wrapped 32) e\n",
        "mul_one_r": "id_mul_one_r : (x : ℤ) → wrapped 32 (x *ℤ pos 1) ≡ wrapped 32 x\nid_mul_one_r x = let e : (x *ℤ pos 1) ≡ x = grind in ap (wrapped 32) e\n",
        "mul_one_l": "id_mul_one_l : (x : ℤ) → wrapped 32 (pos 1 *ℤ x) ≡ wrapped 32 x\nid_mul_one_l x = let e : (pos 1 *ℤ x) ≡ x = grind in ap (wrapped 32) e\n",
    }
    for r in sorted(used_ident):
        helpers.append(ident_defs[r])

    top_lemmas = [
        f"simp_eq_orig_val : ({CS} : ℤ) ({BS} : Bool) → {simp_alias}.case_row {SARGS} ≡ S.case_row {SARGS}",
        f"unfolding {simp_alias}.case_row S.case_row",
        f"simp_eq_orig_val {SARGS} = eqv_{root_cid} {SARGS}",
        "",
        f"simp_eq_orig_valid : ({CS} : ℤ) ({BS} : Bool) → {simp_alias}.valid_row {SARGS} ≡ S.valid_row {SARGS}",
        f"unfolding {simp_alias}.valid_row S.valid_row",
        f"simp_eq_orig_valid {SARGS} = eqb_{root_cid} {SARGS}",
        "",
    ]

    full_code = "\n".join(helpers) + "\n" + "\n".join(w32_helpers) + "\n" + "\n".join(val_lemmas) + "\n" + "\n".join(valid_lemmas) + "\n" + "\n".join(top_lemmas)
    return full_code, mod_imports
