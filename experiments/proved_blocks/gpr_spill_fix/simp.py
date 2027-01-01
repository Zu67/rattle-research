#!/usr/bin/env python3
"""simp composer: proved expression simplification rules on top of gpr_validity.

usage: simp.py CASE.json OUTDIR [--mutate NAME]
Exit 3 means the composer declined (e.g., out of general registers); caller falls back to wide.
Imports frozen gpr_validity/gpr.py and lib/compose.py without editing them.
The specification comes unchanged from emit_nullable.py on the original expression.
"""
import argparse, json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
sys.path.insert(0, str(HERE.parent / "gpr_validity"))
sys.path.insert(0, str(HERE))  # use the spilling gpr.py in this folder

import compose as K0
import gpr as G
from compose import (
    N, F, R, Decline, gen, A, S, B, SB, L, LK, HYP, HA, CHUNK,
    validate, M, Mi, key, fact, fn, JP, JA, J, SL, VC4, consts_t, consts_v, STACK, carried, after,
)

INT_MIN = -2147483648
INT_MAX = 2147483647

def wrap32_py(x):
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x >= 0x80000000 else x

def u32(x):
    return x & 0xFFFFFFFF

def Z(n):
    return f"({gen.z(n)})"

def expr_eq(a, b):
    return a == b

def orig_val_term(n, in_arith=False):
    k = n[0]
    if k == "const":
        return Z(n[1]) if in_arith else f"(wrap32 {Z(n[1])})"
    if k == "col":
        t = f"(lane c{n[1]} (off + k))"
        return t if in_arith else f"(wrap32 {t})"
    if k in ("add", "sub", "mul"):
        op = gen.Z_OP[k]
        return f"(wrap32 ({orig_val_term(n[1], True)} {op} {orig_val_term(n[2], True)}))"
    if k == "if":
        return f"(cond {pred_term(n[1])} {orig_val_term(n[2], False)} {orig_val_term(n[3], False)})"
    raise ValueError(f"unknown orig node {n}")

def orig_has_vld(n):
    k = n[0]
    if k == "const": return False
    if k == "col": return True
    if k in ("add", "sub", "mul"): return orig_has_vld(n[1]) or orig_has_vld(n[2])
    if k == "if": return orig_has_vld(n[2]) or orig_has_vld(n[3])
    raise ValueError(k)

def orig_vld_term(n):
    if not orig_has_vld(n): return "true"
    k = n[0]
    if k == "col": return f"(nb v{n[1]} (off + k))"
    if k in ("add", "sub", "mul"):
        va, vb = orig_has_vld(n[1]), orig_has_vld(n[2])
        if va and vb: return f"({orig_vld_term(n[1])} && {orig_vld_term(n[2])})"
        return orig_vld_term(n[1]) if va else orig_vld_term(n[2])
    if k == "if":
        return f"(cond {pred_term(n[1])} {orig_vld_term(n[2])} {orig_vld_term(n[3])})"
    raise ValueError(k)

def val_term(n):
    k = n[0]
    if k == "const":
        return Z(n[1])
    if k == "col":
        return f"(lane c{n[1]} (off + k))"
    if k == "keep":
        return Z(0)
    if k in ("add", "sub", "mul"):
        op = gen.Z_OP[k]
        return f"(wrap32 ({val_term(n[1])} {op} {val_term(n[2])}))"
    if k == "if":
        return f"(cond {pred_term(n[1])} {val_term(n[2])} {val_term(n[3])})"
    raise ValueError(f"unknown node {n}")

def pred_term(c):
    if c[0] == "valid":
        return f"(nb v{c[1]} (off + k))"
    op, col, imm = c
    x = f"(lane c{col} (off + k))"
    b = f"(nb v{col} (off + k))"
    cmp_ = f"(ltb_ℤ {Z(imm)} {x})" if op == "gt" else f"(ltb_ℤ {x} {Z(imm)})"
    return f"({b} && {cmp_})"

def vld_term(n):
    if not simp_validity(n): return "true"
    k = n[0]
    if k == "const":
        return "true"
    if k == "col":
        return f"(nb v{n[1]} (off + k))"
    if k == "keep":
        return vld_term(n[2])
    if k in ("add", "sub", "mul"):
        return f"({vld_term(n[1])} && {vld_term(n[2])})"
    if k == "if":
        return f"(cond {pred_term(n[1])} {vld_term(n[2])} {vld_term(n[3])})"
    raise ValueError(f"unknown node {n}")

def i32_proof(n):
    k = n[0]
    if k == "const":
        return "grind"
    if k == "col":
        return f"vc{n[1]}"
    if k == "keep":
        return "grind"
    if k in ("add", "sub", "mul"):
        op = gen.Z_OP[k]
        return f"(wrap32_fits ({val_term(n[1])} {op} {val_term(n[2])}))"
    if k == "if":
        return f"(cond_i32 {pred_term(n[1])} {val_term(n[2])} {val_term(n[3])} {i32_proof(n[2])} {i32_proof(n[3])})"
    raise ValueError(f"unknown node {n}")

def ptrans(p, q):
    if p == "refl":
        return q
    if q == "refl":
        return p
    return f"({p} ∙ {q})"

class Simplifier:
    """Applies proved simplification rules with explicit side conditions, emitting AnTT proof terms."""
    def __init__(self, mutate=None):
        self.mut = mutate
        self.mutated = False
        self.rules = {}
        self.declines = {}
        self._hid = 0

    def fire(self, name):
        self.rules[name] = self.rules.get(name, 0) + 1

    def dec(self, name):
        self.declines[name] = self.declines.get(name, 0) + 1

    def fresh(self, pfx="h"):
        self._hid += 1
        return f"{pfx}{self._hid}"

    def simplify(self, n, env=None, in_arith=False):
        if env is None:
            env = {}
        k = n[0]

        if k == "const":
            pv = "refl" if in_arith else f"(wrap32_i32 {Z(n[1])} grind)"
            return n, pv, "refl"

        if k == "col":
            c = n[1]
            pv = "refl" if in_arith else f"(wrap32_i32 (lane c{c} (off + k)) vc{c})"
            return n, pv, "refl"

        if k in ("add", "sub", "mul"):
            a, pa, qa = self.simplify(n[1], env, in_arith=True)
            b, pb, qb = self.simplify(n[2], env, in_arith=True)
            ap_v = {"add": "ap_add", "sub": "ap_sub", "mul": "ap_mul"}[k]
            if pa == "refl" and pb == "refl":
                pv = "refl"
            else:
                pv = f"({ap_v} {orig_val_term(n[1], True)} {val_term(a)} {orig_val_term(n[2], True)} {val_term(b)} {pa} {pb})"
            va0, vb0 = orig_has_vld(n[1]), orig_has_vld(n[2])
            if va0 and vb0:
                qv = "refl" if (qa == "refl" and qb == "refl") else f"(ap_and {orig_vld_term(n[1])} {vld_term(a)} {orig_vld_term(n[2])} {vld_term(b)} {qa} {qb})"
            elif va0 and not vb0:
                # orig_vld is orig_vld(n[1]); target (vld(a) && vld(b)) where vld(b) == true (via qb: true == vld(b))
                qv = ptrans(qa, f"(sym (and_true_r {vld_term(a)}))")
                if qb != "refl":
                    qv = ptrans(qv, f"(ap_and {vld_term(a)} {vld_term(a)} true {vld_term(b)} refl {qb})")
            elif not va0 and vb0:
                # orig_vld is orig_vld(n[2]) which is def-eq to (true && orig_vld(n[2]))
                qv = qb if qa == "refl" else f"(ap_and true {vld_term(a)} {orig_vld_term(n[2])} {vld_term(b)} {qa} {qb})"
            else:
                # orig_vld is true, target is (vld(a) && vld(b))
                qv = "refl" if (qa == "refl" and qb == "refl") else f"(ap_and true {vld_term(a)} true {vld_term(b)} {qa} {qb})"

            cur = [k, a, b]

            # Rule 1: const op const
            if a[0] == "const" and b[0] == "const":
                av, bv = a[1], b[1]
                res = wrap32_py(av + bv if k == "add" else av - bv if k == "sub" else av * bv)
                if self.mut == "wrong_cfold" and not self.mutated:
                    self.mutated = True
                    res = wrap32_py(res + 1)
                self.fire("const_const")
                op = gen.Z_OP[k]
                step_v = f"(r_cfold ({Z(av)} {op} {Z(bv)}) {Z(res)} grind refl)"
                # vld_term(cur) is (true && true) which is definitionally true
                return ["const", res], ptrans(pv, step_v), qv

            # Rule 2: x + 0 / 0 + x / x - 0 / x * 1 / 1 * x
            if k == "add" and b == ["const", 0]:
                self.fire("add_zero")
                step_v = f"(r_add_zero_r {val_term(a)} {i32_proof(a)})"
                step_q = f"(and_true_r {vld_term(a)})"
                return a, ptrans(pv, step_v), ptrans(qv, step_q)
            if k == "add" and a == ["const", 0]:
                self.fire("add_zero")
                step_v = f"(r_add_zero_l {val_term(b)} {i32_proof(b)})"
                return b, ptrans(pv, step_v), qv
            if k == "sub" and b == ["const", 0]:
                self.fire("sub_zero")
                step_v = f"(r_sub_zero {val_term(a)} {i32_proof(a)})"
                step_q = f"(and_true_r {vld_term(a)})"
                return a, ptrans(pv, step_v), ptrans(qv, step_q)
            if k == "mul" and b == ["const", 1]:
                self.fire("mul_one")
                step_v = f"(r_mul_one_r {val_term(a)} {i32_proof(a)})"
                step_q = f"(and_true_r {vld_term(a)})"
                return a, ptrans(pv, step_v), ptrans(qv, step_q)
            if k == "mul" and a == ["const", 1]:
                self.fire("mul_one")
                step_v = f"(r_mul_one_l {val_term(b)} {i32_proof(b)})"
                return b, ptrans(pv, step_v), qv

            # Rule 3: x * 0 / 0 * x (preserving NULL semantics!)
            if k == "mul" and (b == ["const", 0] or a == ["const", 0]):
                other = a if b == ["const", 0] else b
                step_v = (f"(r_mul_zero_r {val_term(a)})" if b == ["const", 0]
                          else f"(r_mul_zero_l {val_term(b)})")
                step_q = (f"(and_true_r {vld_term(a)})" if b == ["const", 0] else "refl")
                if self.mut == "ignore_null_mul0" and not self.mutated and not self.is_always_valid(other, env):
                    self.mutated = True
                    self.fire("mul_zero_bad")
                    # Wrongly drop NULL validity and claim vld == true!
                    return ["const", 0], ptrans(pv, step_v), ptrans(qv, "refl")
                kv = self.valid_proof(other, env)
                if kv is not None:
                    self.fire("mul_zero_valid")
                    return ["const", 0], ptrans(pv, step_v), ptrans(ptrans(qv, step_q), kv)
                self.fire("mul_zero_nullable")
                return ["keep", ["const", 0], other], ptrans(pv, step_v), ptrans(qv, step_q)

            # Rule 4: x - x (preserving NULL semantics!)
            if k == "sub" and expr_eq(a, b):
                step_v = f"(r_sub_self {val_term(a)})"
                step_q = f"(and_self {vld_term(a)})"
                if self.mut == "ignore_null_subself" and not self.mutated and not self.is_always_valid(a, env):
                    self.mutated = True
                    self.fire("sub_self_bad")
                    return ["const", 0], ptrans(pv, step_v), ptrans(qv, "refl")
                kv = self.valid_proof(a, env)
                if kv is not None:
                    self.fire("sub_self_valid")
                    return ["const", 0], ptrans(pv, step_v), ptrans(ptrans(qv, step_q), kv)
                self.fire("sub_self_nullable")
                return ["keep", ["const", 0], a], ptrans(pv, step_v), ptrans(qv, step_q)

            # Rule 5: Associative constant folding for add/sub
            # (x + a) + b, (x + a) - b, (x - a) + b, (x - a) - b
            if k in ("add", "sub") and b[0] == "const" and a[0] in ("add", "sub") and a[2][0] == "const":
                x, c1, c2 = a[1], a[2][1], b[1]
                tag = ("a" if a[0] == "add" else "s") + ("a" if k == "add" else "s")
                s1 = c1 if a[0] == "add" else -c1
                s2 = c2 if k == "add" else -c2
                kv_int = wrap32_py(s1 + s2)
                self.fire("assoc_add_const")
                step_v = f"(r_assoc_{tag} {val_term(x)} {Z(c1)} {Z(c2)} {Z(kv_int)} refl)"
                # vld: (v(x) && true) && true == v(x) && true
                step_q = f"(and_true_r ({vld_term(x)} && true))"
                res_node = ["add", x, ["const", kv_int]]
                pv2, qv2 = ptrans(pv, step_v), ptrans(qv, step_q)
                if kv_int == 0:
                    self.fire("add_zero")
                    pv2 = ptrans(pv2, f"(r_add_zero_r {val_term(x)} {i32_proof(x)})")
                    qv2 = ptrans(qv2, f"(and_true_r {vld_term(x)})")
                    return x, pv2, qv2
                return res_node, pv2, qv2

            # c1 + (x + c2), c1 + (x - c2)
            if k == "add" and a[0] == "const" and b[0] in ("add", "sub") and b[2][0] == "const":
                c1, x, c2 = a[1], b[1], b[2][1]
                tag = "la" if b[0] == "add" else "ls"
                s2 = c2 if b[0] == "add" else -c2
                kv_int = wrap32_py(c1 + s2)
                self.fire("assoc_add_const")
                step_v = f"(r_assoc_{tag} {val_term(x)} {Z(c1)} {Z(c2)} {Z(kv_int)} refl)"
                # vld: true && (v(x) && true) is definitionally v(x) && true!
                res_node = ["add", x, ["const", kv_int]]
                pv2 = ptrans(pv, step_v)
                if kv_int == 0:
                    self.fire("add_zero")
                    pv2 = ptrans(pv2, f"(r_add_zero_r {val_term(x)} {i32_proof(x)})")
                    qv = ptrans(qv, f"(and_true_r {vld_term(x)})")
                    return x, pv2, qv
                return res_node, pv2, qv

            # Rule 6: Associative constant folding for mul: (x * c1) * c2, c1 * (x * c2)
            if k == "mul" and b[0] == "const" and a[0] == "mul" and a[2][0] == "const":
                x, c1, c2 = a[1], a[2][1], b[1]
                kv_int = wrap32_py(c1 * c2)
                self.fire("assoc_mul_const")
                h_cf = f"(r_cfold ({Z(c1)} *ℤ {Z(c2)}) {Z(kv_int)} grind refl)"
                step_v = f"(r_assoc_mm {val_term(x)} {Z(c1)} {Z(c2)} {Z(kv_int)} {h_cf})"
                step_q = f"(and_true_r ({vld_term(x)} && true))"
                pv2, qv2 = ptrans(pv, step_v), ptrans(qv, step_q)
                if kv_int == 1:
                    self.fire("mul_one")
                    pv2 = ptrans(pv2, f"(r_mul_one_r {val_term(x)} {i32_proof(x)})")
                    qv2 = ptrans(qv2, f"(and_true_r {vld_term(x)})")
                    return x, pv2, qv2
                if kv_int == 0:
                    pv2 = ptrans(pv2, f"(r_mul_zero_r {val_term(x)})")
                    qv2 = ptrans(qv2, f"(and_true_r {vld_term(x)})")
                    kv = self.valid_proof(x, env)
                    if kv is not None:
                        self.fire("mul_zero_valid")
                        return ["const", 0], pv2, ptrans(qv2, kv)
                    self.fire("mul_zero_nullable")
                    return ["keep", ["const", 0], x], pv2, qv2
                return ["mul", x, ["const", kv_int]], pv2, qv2

            if k == "mul" and a[0] == "const" and b[0] == "mul" and b[2][0] == "const":
                c1, x, c2 = a[1], b[1], b[2][1]
                kv_int = wrap32_py(c1 * c2)
                self.fire("assoc_mul_const")
                h_cf = f"(r_cfold ({Z(c1)} *ℤ {Z(c2)}) {Z(kv_int)} grind refl)"
                step_v = f"(r_assoc_lm {val_term(x)} {Z(c1)} {Z(c2)} {Z(kv_int)} {h_cf})"
                pv2 = ptrans(pv, step_v)
                if kv_int == 1:
                    self.fire("mul_one")
                    pv2 = ptrans(pv2, f"(r_mul_one_r {val_term(x)} {i32_proof(x)})")
                    qv = ptrans(qv, f"(and_true_r {vld_term(x)})")
                    return x, pv2, qv
                if kv_int == 0:
                    pv2 = ptrans(pv2, f"(r_mul_zero_r {val_term(x)})")
                    qv = ptrans(qv, f"(and_true_r {vld_term(x)})")
                    kv = self.valid_proof(x, env)
                    if kv is not None:
                        self.fire("mul_zero_valid")
                        return ["const", 0], pv2, ptrans(qv, kv)
                    self.fire("mul_zero_nullable")
                    return ["keep", ["const", 0], x], pv2, qv
                return ["mul", x, ["const", kv_int]], pv2, qv

            if not simp_validity(cur) and orig_has_vld(n):
                # vld_term(a) == true and vld_term(b) == true, so (true && true) is def-eq to true!
                pass
            return cur, pv, qv

        if k == "if":
            cond, t_orig, f_orig = n[1], n[2], n[3]
            op, col, imm = cond
            x = f"(lane c{col} (off + k))"
            b = f"(nb v{col} (off + k))"
            info = env.get(col, {})

            # Negative test: off-by-one type bound
            if self.mut == "off_by_one_bound" and not self.mutated and op == "gt" and imm == INT_MAX - 1:
                self.mutated = True
                self.fire("type_bound_bad")
                f2, pf, qf = self.simplify(f_orig, env)
                # Wrongly apply r_gt_max to imm = INT_MAX - 1!
                pv = ptrans(f"(r_gt_max {b} {x} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col})", pf)
                qv = "refl" if not orig_has_vld(n) else ptrans(f"(r_gt_max {b} {x} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col})", qf)
                return f2, pv, qv

            # Rule 7: Impossible test at type bounds (x > INT_MAX, x < INT_MIN)
            if op == "gt" and imm == INT_MAX:
                self.fire("type_bound_false")
                if self.mut == "wrong_arm" and not self.mutated:
                    self.mutated = True
                    t2, pt, qt = self.simplify(t_orig, env)
                    pv = ptrans(f"(r_gt_max {b} {x} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col})", pt)
                    qv = ptrans(f"(r_gt_max {b} {x} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col})", qt)
                    return t2, pv, qv
                f2, pf, qf = self.simplify(f_orig, env)
                pv = ptrans(f"(r_gt_max {b} {x} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col})", pf)
                qv = "refl" if not orig_has_vld(n) else ptrans(f"(r_gt_max {b} {x} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col})", qf)
                return f2, pv, qv

            if op == "lt" and imm == INT_MIN:
                self.fire("type_bound_false")
                if self.mut == "wrong_arm" and not self.mutated:
                    self.mutated = True
                    t2, pt, qt = self.simplify(t_orig, env)
                    pv = ptrans(f"(r_lt_min {b} {x} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col})", pt)
                    qv = ptrans(f"(r_lt_min {b} {x} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col})", qt)
                    return t2, pv, qv
                f2, pf, qf = self.simplify(f_orig, env)
                pv = ptrans(f"(r_lt_min {b} {x} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col})", pf)
                qv = "refl" if not orig_has_vld(n) else ptrans(f"(r_lt_min {b} {x} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col})", qf)
                return f2, pv, qv

            # Rule 8: Enclosing condition pruning
            if op == "gt":
                # False if hi <= imm (i.e. ltb_ℤ imm hi == false)
                if "hi" in info and info["hi"][0] <= imm:
                    hi, h_hi = info["hi"]
                    self.fire("enclosing_false")
                    if self.mut == "wrong_arm" and not self.mutated:
                        self.mutated = True
                        t2, pt, qt = self.simplify(t_orig, env)
                        pv = ptrans(f"(r_prune_false_gt {b} {x} {Z(hi)} {Z(imm)} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col} grind grind {h_hi} refl)", pt)
                        qv = ptrans(f"(r_prune_false_gt {b} {x} {Z(hi)} {Z(imm)} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col} grind grind {h_hi} refl)", qt)
                        return t2, pv, qv
                    f2, pf, qf = self.simplify(f_orig, env)
                    pv = ptrans(f"(r_prune_false_gt {b} {x} {Z(hi)} {Z(imm)} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col} grind grind {h_hi} refl)", pf)
                    qv = "refl" if not orig_has_vld(n) else ptrans(f"(r_prune_false_gt {b} {x} {Z(hi)} {Z(imm)} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col} grind grind {h_hi} refl)", qf)
                    return f2, pv, qv
                # True (or valid(col)) if imm < lo (i.e. ltb_ℤ imm lo == true)
                if "lo" in info and imm < info["lo"][0]:
                    lo, h_lo = info["lo"]
                    if "valid" in info:
                        self.fire("enclosing_true_known")
                        t2, pt, qt = self.simplify(t_orig, env)
                        step_v = (f"(r_prune_valid_gt {b} {x} {Z(lo)} {Z(imm)} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col} grind grind {h_lo} refl"
                                  f" ∙ r_valid_true {b} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} {info['valid']})")
                        step_q = (f"(r_prune_valid_gt {b} {x} {Z(lo)} {Z(imm)} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col} grind grind {h_lo} refl"
                                  f" ∙ r_valid_true {b} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} {info['valid']})")
                        return t2, ptrans(step_v, pt), ("refl" if not orig_has_vld(n) else ptrans(step_q, qt))
                    else:
                        self.fire("enclosing_true_valid")
                        hv = self.fresh("hv")
                        env_t = {**env, col: {**info, "valid": hv}}
                        t2, pt, qt = self.simplify(t_orig, env_t)
                        f2, pf, qf = self.simplify(f_orig, env)
                        step_v = f"(r_prune_valid_gt {b} {x} {Z(lo)} {Z(imm)} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col} grind grind {h_lo} refl)"
                        step_q = f"(r_prune_valid_gt {b} {x} {Z(lo)} {Z(imm)} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col} grind grind {h_lo} refl)"
                        cong_v = f"(r_if_cong {b} {orig_val_term(t_orig, False)} {val_term(t2)} {orig_val_term(f_orig, False)} {val_term(f2)} (λ {hv}. {pt}) (λ _. {pf}))"
                        cong_q = f"(r_if_cong {b} {orig_vld_term(t_orig)} {vld_term(t2)} {orig_vld_term(f_orig)} {vld_term(f2)} (λ {hv}. {qt}) (λ _. {qf}))"
                        pv = ptrans(step_v, cong_v)
                        if not orig_has_vld(n):
                            qv = "refl"
                        else:
                            qv = ptrans(step_q, cong_q)
                            if not simp_validity(["if", ["valid", col], t2, f2]):
                                qv = ptrans(qv, f"(r_same {b} true)")
                        if expr_eq(t2, f2):
                            self.fire("same_arms")
                            pv = ptrans(pv, f"(r_same {b} {val_term(t2)})")
                            if orig_has_vld(n):
                                qv = ptrans(qv, f"(r_same {b} {vld_term(t2)})")
                            return t2, pv, qv
                        if self.mut == "etv_drop_valid" and not self.mutated:
                            # Wrong: drop the validity test and return the then arm.
                            self.mutated = True
                            return t2, pv, qv
                        if self.mut == "etv_swap_arms" and not self.mutated:
                            # Wrong: swap the arms of the validity test.
                            self.mutated = True
                            return ["if", ["valid", col], f2, t2], pv, qv
                        return ["if", ["valid", col], t2, f2], pv, qv
                if "hi" in info or "lo" in info:
                    self.dec("enclosing_gt_undecided")
            else:  # op == "lt"
                # False if lo >= imm (i.e. ltb_ℤ lo imm == false)
                if "lo" in info and info["lo"][0] >= imm:
                    lo, h_lo = info["lo"]
                    self.fire("enclosing_false")
                    if self.mut == "wrong_arm" and not self.mutated:
                        self.mutated = True
                        t2, pt, qt = self.simplify(t_orig, env)
                        pv = ptrans(f"(r_prune_false_lt {b} {x} {Z(lo)} {Z(imm)} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col} grind grind {h_lo} refl)", pt)
                        qv = ptrans(f"(r_prune_false_lt {b} {x} {Z(lo)} {Z(imm)} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col} grind grind {h_lo} refl)", qt)
                        return t2, pv, qv
                    f2, pf, qf = self.simplify(f_orig, env)
                    pv = ptrans(f"(r_prune_false_lt {b} {x} {Z(lo)} {Z(imm)} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col} grind grind {h_lo} refl)", pf)
                    qv = "refl" if not orig_has_vld(n) else ptrans(f"(r_prune_false_lt {b} {x} {Z(lo)} {Z(imm)} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col} grind grind {h_lo} refl)", qf)
                    return f2, pv, qv
                # True (or valid(col)) if hi < imm (i.e. ltb_ℤ hi imm == true)
                if "hi" in info and info["hi"][0] < imm:
                    hi, h_hi = info["hi"]
                    if "valid" in info:
                        self.fire("enclosing_true_known")
                        t2, pt, qt = self.simplify(t_orig, env)
                        step_v = (f"(r_prune_valid_lt {b} {x} {Z(hi)} {Z(imm)} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col} grind grind {h_hi} refl"
                                  f" ∙ r_valid_true {b} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} {info['valid']})")
                        step_q = (f"(r_prune_valid_lt {b} {x} {Z(hi)} {Z(imm)} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col} grind grind {h_hi} refl"
                                  f" ∙ r_valid_true {b} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} {info['valid']})")
                        return t2, ptrans(step_v, pt), ("refl" if not orig_has_vld(n) else ptrans(step_q, qt))
                    else:
                        self.fire("enclosing_true_valid")
                        hv = self.fresh("hv")
                        env_t = {**env, col: {**info, "valid": hv}}
                        t2, pt, qt = self.simplify(t_orig, env_t)
                        f2, pf, qf = self.simplify(f_orig, env)
                        step_v = f"(r_prune_valid_lt {b} {x} {Z(hi)} {Z(imm)} {orig_val_term(t_orig, False)} {orig_val_term(f_orig, False)} vc{col} grind grind {h_hi} refl)"
                        step_q = f"(r_prune_valid_lt {b} {x} {Z(hi)} {Z(imm)} {orig_vld_term(t_orig)} {orig_vld_term(f_orig)} vc{col} grind grind {h_hi} refl)"
                        cong_v = f"(r_if_cong {b} {orig_val_term(t_orig, False)} {val_term(t2)} {orig_val_term(f_orig, False)} {val_term(f2)} (λ {hv}. {pt}) (λ _. {pf}))"
                        cong_q = f"(r_if_cong {b} {orig_vld_term(t_orig)} {vld_term(t2)} {orig_vld_term(f_orig)} {vld_term(f2)} (λ {hv}. {qt}) (λ _. {qf}))"
                        pv = ptrans(step_v, cong_v)
                        # Same validity bookkeeping as the gt branch above: when the original node is
                        # non-nullable its validity is true, and when both simplified arms are
                        # non-nullable the result validity cond (nb v_col) true true must collapse to true.
                        if not orig_has_vld(n):
                            qv = "refl"
                        else:
                            qv = ptrans(step_q, cong_q)
                            if not simp_validity(["if", ["valid", col], t2, f2]):
                                qv = ptrans(qv, f"(r_same {b} true)")
                        if expr_eq(t2, f2):
                            self.fire("same_arms")
                            pv = ptrans(pv, f"(r_same {b} {val_term(t2)})")
                            if orig_has_vld(n):
                                qv = ptrans(qv, f"(r_same {b} {vld_term(t2)})")
                            return t2, pv, qv
                        if self.mut == "etv_drop_valid" and not self.mutated:
                            # Wrong: drop the validity test and return the then arm.
                            self.mutated = True
                            return t2, pv, qv
                        if self.mut == "etv_swap_arms" and not self.mutated:
                            # Wrong: swap the arms of the validity test.
                            self.mutated = True
                            return ["if", ["valid", col], f2, t2], pv, qv
                        return ["if", ["valid", col], t2, f2], pv, qv
                if "hi" in info or "lo" in info:
                    self.dec("enclosing_lt_undecided")

            # Recurse into then / else branches with updated facts
            ht = self.fresh("ht")
            hf = self.fresh("hf")
            info_t = dict(info)
            info_f = dict(info)
            if op == "gt":
                # then: valid(col) = true, lo = max(old_lo, imm + 1)
                cmp_ = f"(ltb_ℤ {Z(imm)} {x})"
                info_t["valid"] = f"(and_l {b} {cmp_} {ht})"
                new_lo = imm + 1
                if "lo" not in info_t or new_lo > info_t["lo"][0]:
                    info_t["lo"] = (new_lo, f"(fact_gt_yes {b} {x} {Z(imm)} {Z(new_lo)} vc{col} grind refl {ht})")
                # else: hi = min(old_hi, imm)
                if "hi" not in info_f or imm < info_f["hi"][0]:
                    info_f["hi"] = (imm, f"(fact_gt_no {b} {x} {Z(imm)} {hf})")
            else:  # op == "lt"
                # then: valid(col) = true, hi = min(old_hi, imm - 1)
                cmp_ = f"(ltb_ℤ {x} {Z(imm)})"
                info_t["valid"] = f"(and_l {b} {cmp_} {ht})"
                new_hi = imm - 1
                if "hi" not in info_t or new_hi < info_t["hi"][0]:
                    info_t["hi"] = (new_hi, f"(fact_lt_yes {b} {x} {Z(imm)} {Z(new_hi)} vc{col} grind refl {ht})")
                # else: lo = max(old_lo, imm)
                if "lo" not in info_f or imm > info_f["lo"][0]:
                    info_f["lo"] = (imm, f"(fact_lt_no {b} {x} {Z(imm)} {hf})")

            env_t = {**env, col: info_t}
            env_f = {**env, col: info_f}
            t2, pt, qt = self.simplify(t_orig, env_t)
            f2, pf, qf = self.simplify(f_orig, env_f)
            pt_all = pred_term(cond)
            pv = (f"(r_if_cong {pt_all} {orig_val_term(t_orig, False)} {val_term(t2)} {orig_val_term(f_orig, False)} {val_term(f2)} (λ {ht}. {pt}) (λ {hf}. {pf}))"
                  if (pt != "refl" or pf != "refl") else "refl")
            if not orig_has_vld(n):
                qv = "refl"
            else:
                qv = (f"(r_if_cong {pt_all} {orig_vld_term(t_orig)} {vld_term(t2)} {orig_vld_term(f_orig)} {vld_term(f2)} (λ {ht}. {qt}) (λ {hf}. {qf}))"
                      if (qt != "refl" or qf != "refl") else "refl")
                if not simp_validity(["if", cond, t2, f2]):
                    qv = ptrans(qv, f"(r_same {pt_all} true)")

            # Rule 9: Identical arms
            if expr_eq(t2, f2):
                self.fire("same_arms")
                pv = ptrans(pv, f"(r_same {pt_all} {val_term(t2)})")
                if orig_has_vld(n):
                    qv = ptrans(qv, f"(r_same {pt_all} {vld_term(t2)})")
                if self.mut == "same_arms_wrong_value" and not self.mutated and t2[0] == "const":
                    # Wrong: return a different constant than the equal arms.
                    self.mutated = True
                    return ["const", wrap32_py(t2[1] + 1)], pv, qv
                return t2, pv, qv

            return ["if", cond, t2, f2], pv, qv

        raise ValueError(f"unknown node {n}")

    def is_always_valid(self, n, env):
        return self.valid_proof(n, env) is not None

    def valid_proof(self, n, env):
        """Return AnTT proof of vld_term(n) ≡ true under env, or None if nullable."""
        k = n[0]
        if k == "const":
            return "refl"
        if k == "col":
            return env.get(n[1], {}).get("valid")
        if k == "keep":
            return self.valid_proof(n[2], env)
        if k in ("add", "sub", "mul"):
            pa = self.valid_proof(n[1], env)
            pb = self.valid_proof(n[2], env)
            if pa is not None and pb is not None:
                return f"(ap_and {vld_term(n[1])} true {vld_term(n[2])} true {pa} {pb})"
            return None
        if k == "if":
            pt = self.valid_proof(n[2], env)
            pf = self.valid_proof(n[3], env)
            if pt is not None and pf is not None:
                p = pred_term(n[1])
                return f"(r_if_cong {p} {vld_term(n[2])} true {vld_term(n[3])} true (λ _. {pt}) (λ _. {pf}) ∙ r_same {p} true)"
            return None
        return None


def simp_validity(n):
    """True iff simplified node n may be NULL (needs a validity register)."""
    k = n[0]
    if k == "const": return False
    if k == "col": return True
    if k == "keep": return simp_validity(n[2])
    if k in ("add", "sub", "mul"): return simp_validity(n[1]) or simp_validity(n[2])
    if k == "if": return simp_validity(n[2]) or simp_validity(n[3])
    raise ValueError(k)


def collect_nodes(n, seen=None, order=None):
    """Post-order traversal of simplified tree (supports 'keep' and 'valid' cond)."""
    if seen is None: seen, order = set(), []
    if id(n) in seen: return order
    seen.add(id(n))
    k = n[0]
    if k in ("add", "sub", "mul"):
        collect_nodes(n[1], seen, order); collect_nodes(n[2], seen, order)
    elif k == "keep":
        collect_nodes(n[2], seen, order)
    elif k == "if":
        collect_nodes(n[2], seen, order); collect_nodes(n[3], seen, order)
    order.append(n)
    return order


class SimpC(G.C):
    """Lowers the simplified tree using gpr_validity's AVX-512 + GPR machinery,
    plus support for bare leaves, ['valid', c] conditions, and ['keep', ['const', 0], sub]."""

    def __init__(self, orig_expr, mutate=None, pool=None):
        validate(orig_expr)
        N.NCOL = gen.NCOL = 4; N.SHIFT = 0
        self.orig_expr = orig_expr
        self.orig_order, self.orig_idx = gen.dag_nodes(orig_expr)
        self.orig_sval = N.Validity(orig_expr)
        self.simp_engine = Simplifier(mutate=mutate)
        self.expr, self.eq_val_proof, self.eq_vld_proof = self.simp_engine.simplify(orig_expr)
        self.rules = dict(self.simp_engine.rules)
        self.declines = dict(self.simp_engine.declines)
        self.changed = not expr_eq(orig_expr, self.expr)
        self.wide = True
        self.mut = mutate
        self.pool = list(pool or G.POOL)
        self.order = collect_nodes(self.expr)
        self.idx = {id(n): i for i, n in enumerate(self.order)}
        self.fused = {}
        self.plan()

    def valid(self, n):
        return simp_validity(n)

    def E(self, n):
        return val_term(n)

    def V(self, n):
        return vld_term(n) if self.valid(n) else "true"

    def qlem(self, name, concl, unf, proof):
        qsig = f"{B} (n off k : ℕ) → k < 16 → off % 16 ≡ 0 → off + 16 ≤ n → {HYP} → {G.FIT} → " + " ".join(f"(length_v{j} : length v{j} * 16 ≡ n)" for j in range(4))
        qargs = f"{A} n off k hk al room vc0 vc1 vc2 vc3 {G.FITN} length_v0 length_v1 length_v2 length_v3"
        al_ = " ".join(n for n in getattr(self, "alias", {}) if n not in unf.split())
        self.lemmas.append(f"{name} : {qsig} → {concl}\nunfolding {unf} {al_ + " " if al_ else ""}bits_at\n{name} {qargs} =\n    {proof}\n")

    def Q(self, n):
        return f"(q{self.idx[id(n)]} {A} n off k hk al room vc0 vc1 vc2 vc3 {G.FITN} length_v0 length_v1 length_v2 length_v3)"

    def plan(self):
        self.consts = []; self.cols = set(); self.vcols = set(); self.kcols = set(); self.uses = {}
        def K(v):
            v = F.u32(v)
            if v not in self.consts: self.consts.append(v)
        def scan_valid(n):
            """Scan only what is needed to compute n's validity (for 'keep')."""
            k = n[0]
            if k == "const": return
            if k == "col":
                self.vcols.add(n[1]); self.uses[n[1]] = self.uses.get(n[1], 0) + 1
            elif k == "keep":
                scan_valid(n[2])
            elif k in ("add", "sub", "mul"):
                scan_valid(n[1]); scan_valid(n[2])
            elif k == "if":
                c = n[1]
                if c[0] == "valid":
                    self.vcols.add(c[1]); self.kcols.add(c[1])
                else:
                    self.cols.add(c[1]); self.vcols.add(c[1]); self.kcols.add(c[1]); K(c[2])
                scan_valid(n[2]); scan_valid(n[3])
        def scan(n):
            k = n[0]
            if k == "const": K(n[1])
            elif k == "col":
                self.cols.add(n[1]); self.vcols.add(n[1]); self.uses[n[1]] = self.uses.get(n[1], 0) + 1
            elif k == "keep":
                K(0); scan_valid(n[2])
            elif k in ("add", "sub", "mul"):
                scan(n[1]); scan(n[2])
            elif k == "if":
                c = n[1]
                if c[0] == "valid":
                    self.vcols.add(c[1]); self.kcols.add(c[1])
                else:
                    self.cols.add(c[1]); self.vcols.add(c[1]); self.kcols.add(c[1]); K(c[2])
                scan(n[2]); scan(n[3])
        scan(self.expr)
        self.cols, self.vcols, self.kcols = sorted(self.cols), sorted(self.vcols), sorted(self.kcols)
        self.defs = []; self.lemmas = []; self.steps = []; self.creg = {}
        for i, v in enumerate(self.consts):
            self.creg[v] = ("vector", i, f"kc{i}"); self.d(f"kc{i}", f"mconst {v}")
        nxt = len(self.consts); self.lreg = {}; self.mreg = {}; self.greg = {}
        for c in self.cols:
            self.lreg[c] = ("vector", nxt, f"ld{c}"); self.d(f"ld{c}", f"mload c{c} off"); nxt += 1
        for i, c in enumerate(self.kcols):
            self.mreg[c] = ("mask", i + 1, f"vm{c}"); self.d(f"vm{c}", f"mvmask v{c} off")
        self.fv = list(range(nxt, 32)); self.fm = list(range(len(self.kcols) + 1, 8))
        self.fg = list(self.pool); self.peak = 0; self.dirty = {}; self.bound = {}; self.gcol = {}; self.ng = 0; self.mutated = False; self.canon = {}; self.inner = {}
        for c in sorted(self.uses):
            r = self.galloc(f"gv{c}"); self.greg[c] = r; self.gcol[r[2]] = c
            self.d(r[2], f"mvmask v{c} off"); self.lim(r, f"(lt_in v{c} n off fit_v{c} length_v{c} room)")
        val, vld = self.low(self.expr)
        if vld is None:
            vld = self.galloc("gall")
            self.step(f"mov {G.r32(vld[1])} (imm 65535)", vld, [], "65535", lambda f: "(unfold gall in refl)")
            self.lim(vld, "lt_all")
        elif self.dirty.get(vld[2]):
            vld = self.reload(vld)
            self.gfree(vld); v = self.galloc("gcl", [vld])
            self.op1(f"and {v[1]} (imm 65535)", v, "gclear", vld); self.lim(v, f"(lt_clear {M(vld)})")
            self.qlem("qcl", f"has_bit {M(v)} k ≡ {self.V(self.expr)}", "gcl", f"g_clear {M(vld)} k {self.V(self.expr)} hk {self.Q(self.expr)}")
            vld = v
        # Ensure at least one step if simplified to a bare column (keeps body() chunk structure uniform)
        if not self.steps:
            t = self.galloc("gleaf")
            self.gcopy(t, vld)
            self.lim(t, self.bound[vld[2]].replace(f"(unfold {vld[2]} in refl)", f"(unfold gleaf in refl)"))
            # Simpler: prove lt_is for gleaf directly via bound[vld]
            self.bound[t[2]] = f"(unfold gleaf {vld[2]} in lt_in v{self.gcol[vld[2]]} n off fit_v{self.gcol[vld[2]]} length_v{self.gcol[vld[2]]} room)"
            self.qlem("qleaf", f"has_bit {M(t)} k ≡ {self.V(self.expr)}", "gleaf", self.Q(self.expr))
            vld = t
        self.final = vld
        self.val, self.vld = val, vld

    def low_valid_only(self, n):
        """Lower only the validity of n (for 'keep'), emitting q{i} without touching vector regs."""
        i = self.idx[id(n)]; kind = n[0]
        if kind == "const":
            return None
        if kind == "col":
            c = n[1]
            g = self.reload(self.greg[c])
            unf = f"gv{c}" if g[2] == f"gv{c}" else f"{g[2]} gv{c}"
            self.qlem(f"q{i}", f"has_bit {M(g)} k ≡ {self.V(n)}", unf, f"b_vmask v{c} off k hk al")
            return g
        if kind == "keep":
            v = self.low_valid_only(n[2])
            if v is not None:
                self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", "", self.Q(n[2]))
            return v
        if kind in F.ARITH:
            va = self.low_valid_only(n[1]); vb = self.low_valid_only(n[2])
            a, b = n[1], n[2]
            if self.valid(a) != self.valid(b):
                x_, v_ = (a, va) if self.valid(a) else (b, vb)
                pr = f"({self.Q(x_)} ∙ sym (and_true_r {self.V(x_)}))" if self.valid(a) else self.Q(x_)
                self.qlem(f"q{i}", f"has_bit {M(v_)} k ≡ {self.V(n)}", "", pr)
                return v_
            if not self.valid(a): return None
            v = self.gbin("and", f"w{i}", va, vb)
            self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", f"w{i}", f"g_and {M(va)} {M(vb)} k {self.V(a)} {self.V(b)} {self.Q(a)} {self.Q(b)}")
            xa, xb = self.dirty.get(va[2], False), self.dirty.get(vb[2], False)
            self.dirty[v[2]] = xa and xb
            if not (xa and xb): self.lim(v, f"(lt_andl {M(va)} {M(vb)} {self.bound[va[2]]})" if xb else f"(lt_and {M(va)} {M(vb)} {self.bound[vb[2]]})")
            return v
        if kind == "if":
            vt = self.low_valid_only(n[2]); vf = self.low_valid_only(n[3])
            if not self.valid(n): return None
            km, ht, small, free_km = self._emit_cond(n, i)
            v = self._emit_if_valid(n, i, km, ht, small, vt, vf)
            if free_km: self.free(km)
            return v
        raise ValueError(kind)

    def _emit_cond(self, n, i):
        cond = n[1]
        if cond[0] == "valid":
            c = cond[1]; vm = self.mreg[c]
            pred = pred_term(cond)
            self.lem(f"t_{i}", f"has_bit {M(vm)} k ≡ {pred}", f"vm{c}", f"b_vmask v{c} off k hk al")
            small = f"(unfold vm{c} in lt_in v{c} n off fit_v{c} length_v{c} room)"
            return vm, f"(t_{i} {A} {HA})", small, False
        op, c, imm = cond
        x, vm = self.lreg[c], self.mreg[c]
        X, Bt = f"(lane c{c} (off + k))", f"(nb v{c} (off + k))"
        hx, hb = f"(unfold ld{c} in b_load c{c} off k hk)", f"(unfold vm{c} in b_vmask v{c} off k hk al)"
        km = self.alloc("mask", f"t{i}"); raw_m = ("mask", km[1], f"rw{i}")
        rc = self.K(imm)
        i1, i2 = F.null_cmp(op, km[1], vm[1], x[1], rc[1])
        self.opc(i1, raw_m, "after" if op == "gt" else "before", "true", x, rc)
        self.op2(i2, km, "mand", vm, raw_m)
        pred = pred_term(cond)
        self.lem(f"t_{i}", f"has_bit {M(km)} k ≡ {pred}", f"t{i} rw{i}",
                 f"b_null_{op} {M(vm)} {M(x)} {M(rc)} k {Bt} {X} {gen.z(imm)} hk vc{c} grind {hb} {hx} (unfold {rc[2]} in b_const {F.u32(imm)} k hk omega)")
        small = f"(unfold t{i} rw{i} in mask_small {M(vm)} {M(raw_m)} (with_bits-lt 16 _))"
        return km, f"(t_{i} {A} {HA})", small, True

    def _emit_if_valid(self, n, i, km, ht, small, vt, vf):
        t, f = n[2], n[3]
        pred = pred_term(n[1])
        dt, df = (vt is not None and self.dirty.get(vt[2], False)), (vf is not None and self.dirty.get(vf[2], False))
        if vt is None:
            v = self.gbin("or", f"w{i}", km, vf)
            self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", f"w{i}", f"g_or {M(km)} {M(vf)} k {pred} {self.V(f)} {ht} {self.Q(f)}")
            self.dirty[v[2]] = df
            if not df: self.lim(v, f"(lt_or {M(km)} {M(vf)} {small} {self.bound[vf[2]]})")
        elif vf is None:
            g0 = self.galloc(self.tmp("m")); self.gcopy(g0, km); self.gfree(g0)
            g1 = self.galloc(self.tmp("n"), [g0])
            self.g1(f"not {g1[1]}", g1, "gnot", g0)
            v = self.gbin("or", f"w{i}", g1, vt)
            self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", f"w{i}", f"g_nor {M(km)} {M(vt)} k {pred} {self.V(t)} {small} hk {ht} {self.Q(t)}")
            self.dirty[v[2]] = True
        else:
            g0 = self.galloc(self.tmp("m")); self.gcopy(g0, km)
            vf = self.reload(vf)
            df_ = self.gfree(vf)
            g1 = self.galloc(self.tmp("x"), [vf] if df_ else [])
            self.g2(f"andn {g1[1]} {g0[1]} {vf[1]}", g1, "gandn", g0, vf)
            g2 = self.gbin("and", self.tmp("a"), g0, vt)
            v = self.gbin("or", f"w{i}", g2, g1)
            self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", f"w{i}", f"g_mux {M(km)} {M(vt)} {M(vf)} k {pred} {self.V(t)} {self.V(f)} {small} hk {ht} {self.Q(t)} {self.Q(f)}")
            self.dirty[v[2]] = df
            if not df: self.lim(v, f"(lt_or (gand {M(km)} {M(vt)}) (gandn {M(km)} {M(vf)}) (lt_andl {M(km)} {M(vt)} {small}) (lt_andn {M(km)} {M(vf)} {self.bound[vf[2]]}))")
        return v

    def low(self, n):
        i = self.idx[id(n)]; kind = n[0]
        if kind == "col":
            c = n[1]; r = self.lreg[c]
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"ld{c}", f"b_load c{c} off k hk")
            g = self.reload(self.greg[c])
            unf = f"gv{c}" if g[2] == f"gv{c}" else f"{g[2]} gv{c}"
            self.qlem(f"q{i}", f"has_bit {M(g)} k ≡ {self.V(n)}", unf, f"b_vmask v{c} off k hk al")
            return r, g
        if kind == "const":
            r = self.K(n[1])
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"{r[2]}", f"b_const {F.u32(n[1])} k hk omega ∙ sym (ap u32of (wrap32_i32 {Z(n[1])} grind) ∙ refl)")
            return r, None
        if kind == "keep":
            r = self.K(0)
            v = self.low_valid_only(n[2])
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"{r[2]}", f"b_const 0 k hk omega")
            if v is not None:
                self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", "", self.Q(n[2]))
            return r, v
        if kind in F.ARITH:
            a, b = n[1], n[2]
            (ra, va), (rb, vb) = self.low(a), self.low(b)
            ta, tb = val_term(a), val_term(b)
            self.free(ra); self.free(rb); r = self.alloc("vector", f"m{i}")
            self.op2(f"{F.ARITH[kind]} zmm{r[1]} zmm{ra[1]} zmm{rb[1]}", r, "m" + kind, ra, rb)
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"m{i}",
                     f"b_{kind} {M(ra)} {M(rb)} k {ta} {tb} (wrap32 ({ta} {gen.Z_OP[kind]} {tb})) hk {self.P(a)} {self.P(b)} (w_{kind} {ta} {tb})")
            if self.valid(a) != self.valid(b):
                x_, v_ = (a, va) if self.valid(a) else (b, vb)
                pr = f"({self.Q(x_)} ∙ sym (and_true_r {self.V(x_)}))" if self.valid(a) else self.Q(x_)
                self.qlem(f"q{i}", f"has_bit {M(v_)} k ≡ {self.V(n)}", "", pr)
                return r, v_
            if not self.valid(a): return r, None
            v = self.gbin("and", f"w{i}", va, vb)
            self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", f"w{i}", f"g_and {M(va)} {M(vb)} k {self.V(a)} {self.V(b)} {self.Q(a)} {self.Q(b)}")
            xa, xb = self.dirty.get(va[2], False), self.dirty.get(vb[2], False)
            self.dirty[v[2]] = xa and xb
            if not (xa and xb): self.lim(v, f"(lt_andl {M(va)} {M(vb)} {self.bound[va[2]]})" if xb else f"(lt_and {M(va)} {M(vb)} {self.bound[vb[2]]})")
            return r, v
        if kind == "if":
            t, f = n[2], n[3]
            (rt, vt), (rf, vf) = self.low(t), self.low(f)
            km, ht, small, free_km = self._emit_cond(n, i)
            pred = pred_term(n[1])
            self.free(rt); self.free(rf); r = self.alloc("vector", f"m{i}"); self.ops(r, km, rt, rf)
            sel = f"b_select {M(km)} {M(rt)} {M(rf)} k {pred} {self.E(t)} {self.E(f)} hk {ht} (λ _. {self.P(t)}) (λ _. {self.P(f)})"
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"m{i}", sel)
            v = self._emit_if_valid(n, i, km, ht, small, vt, vf) if self.valid(n) else None
            if free_km: self.free(km)
            return r, v
        raise ValueError(kind)


def simp_finals(s):
    i = s.idx[id(s.expr)]
    unf_e = " ".join(f"e_{s.orig_idx[id(nd)]}" for nd in s.orig_order)
    unf_ve = " ".join(f"ve_{s.orig_idx[id(nd)]}" for nd in s.orig_order if s.orig_sval.memo[id(nd)] is not None)
    vc = " ".join(f"(valid_c{k} (off + k) (omega (hk, room)))" for k in range(4))
    vp = " ".join(f"(valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(4))
    vm = "".join(f"vm_is{c} : {B} (off : ℕ) → mvmask v{c} off ≡ (vm{c} {A} off)\nunfolding vm{c}\nvm_is{c} {A} off = refl\n" for c in s.kcols) + "".join(f"gv_is{c} : {B} (off : ℕ) → mvmask v{c} off ≡ (gv{c} {A} off)\nunfolding gv{c}\ngv_is{c} {A} off = refl\n" for c in s.greg)
    qargs = f"{A} n off k hk al room vc0 vc1 vc2 vc3 {G.FITN} length_v0 length_v1 length_v2 length_v3"
    qq_simp = (
        "(unfold gall in g_all k hk)" if s.vld[2] == "gall"
        else f"(qcl {qargs})" if s.vld[2] == "gcl"
        else f"(qleaf {qargs})" if s.vld[2] == "gleaf"
        else s.Q(s.expr)
    )
    # Equivalence lemmas bridging original spec (case_row / valid_row) to simplified expr
    eq_block = f"""
eq_val : {B} (off k : ℕ) → k < 16 → off % 16 ≡ 0 → {HYP} → case_row {LK} ≡ {val_term(s.expr)}
unfolding case_row {unf_e} bits_at
eq_val {A} {HA} =
    {s.eq_val_proof}

eq_vld : {B} (off k : ℕ) → k < 16 → off % 16 ≡ 0 → {HYP} → valid_row {LK} ≡ {vld_term(s.expr)}
unfolding valid_row {unf_ve} {(" ".join(s.alias) + " ") if getattr(s, 'alias', None) else ""}bits_at
eq_vld {A} {HA} =
    {s.eq_vld_proof}

p_final : {B} (off k : ℕ) → k < 16 → off % 16 ≡ 0 → {HYP} → machine_lane size32 k {M(s.val)} ≡ u32of (case_row {LK})
p_final {A} {HA} =
    p{i} {A} {HA} ∙ ap u32of (sym (eq_val {A} {HA}))

q_final : {B} (n off k : ℕ) → k < 16 → off % 16 ≡ 0 → off + 16 ≤ n → {HYP} → {G.FIT} → {" ".join(f"(length_v{j} : length v{j} * 16 ≡ n)" for j in range(4))} → has_bit {M(s.vld)} k ≡ valid_row {LK}
q_final {qargs} =
    {qq_simp} ∙ sym (eq_vld {A} {HA})
"""
    return vm + eq_block + f"""
abbrev rows : {B} → ℕ → ℤ
rows {A} t = case_row {L('t')}
abbrev bitsrow : {B} → ℕ → Bool
bitsrow {A} t = valid_row {L('t')}
tile_rows : {B} (n off v : ℕ) (e : ℕ → ℕ) {vp} → off % 16 ≡ 0 → off + 16 ≤ n
    → ((j : ℕ) → j < off → e j ≡ bits_at (tab_rows n (rows {A})) j) → v ≡ {M(s.val)}
    → (j : ℕ) → j < off + 16 → stored size32 off 16 v e j ≡ bits_at (tab_rows n (rows {A})) j
tile_rows {A} n off v e valid_c0 valid_c1 valid_c2 valid_c3 al room old same =
    rw same (b_store_tile (rows {A}) n off {M(s.val)} e old room (λ k hk. p_final {A} off k hk al {vc}))
tile_word : {B} (n off : ℕ) {vp} {G.FIT} {" ".join(f"(length_v{k} : length v{k} * 16 ≡ n)" for k in range(4))} → off % 16 ≡ 0 → off + 16 ≤ n → {M(s.final)} ≡ word_of (bitsrow {A}) off
{"unfolding " + " ".join(s.alias) + chr(10) if getattr(s, "alias", None) else ""}tile_word {A} n off valid_c0 valid_c1 valid_c2 valid_c3 {G.FITN} length_v0 length_v1 length_v2 length_v3 al room =
    g_word {M(s.vld)} off (bitsrow {A}) {s.bound[s.vld[2]]} (λ k hk. q_final {A} n off k hk al room {vc} {G.FITN} length_v0 length_v1 length_v2 length_v3)
"""


def simp_entry(s):
    # Temporarily swap s.expr/s.idx to orig_expr/orig_idx for fits_{r} in G.entry
    se, si = s.expr, s.idx
    s.expr, s.idx = s.orig_expr, s.orig_idx
    try:
        return G.entry(s)
    finally:
        s.expr, s.idx = se, si


def emit(s, out):
    import re
    from types import SimpleNamespace
    low = SimpleNamespace(
        steps=[], consts=[], frame_slot={}, impl=s.orig_expr, expr=s.orig_expr,
        null_cols=[], vmask={}, load_base=0, insns=[], value_reg=0, final_mask=1,
        spec_order=s.orig_order, spec_index=s.orig_idx, sval=s.orig_sval,
    )
    lab = ", wide" if s.wide else ""
    rt = N.emit_main_rt(s.orig_expr, low)
    have = set(re.search(r"Mnemonics use (.*?) \}", rt).group(1).split(", "))
    extra = sorted({t for x in G.program(s) for t in re.findall(r"[a-z]\w*", x)} - have - {"wide", "blocks", "finish"})
    rt = rt.replace("blocks, finish, cut0", "blocks, finish" + lab).replace(
        "vpcmpltd, sub,", "vpcmpltd, sub, " + ", ".join("not as invert_bits" if x == "not" else x for x in extra) + ","
    )
    rt = re.sub(
        r"machine_code \[.*?\n        \]",
        lambda _: "machine_code [\n" + ",\n".join("            " + re.sub(r"^not ", "invert_bits ", x) for x in G.program(s)) + "\n        ]",
        rt, flags=re.S,
    )
    sp = N.emit_specs(s.orig_expr, low).replace("abbrev pub cut0 : ℕ\ncut0 = 2\n", "abbrev pub wide : ℕ\nwide = 2\n" if s.wide else "")
    hd = N.header(s.orig_expr, low).replace(", cut0", lab).replace("use modulo-lt", "use modulo-lt, modulo-mul").replace("◌-ℤ◌, ⊤", "◌-ℤ◌, ◌*ℤ◌, ⊤")
    hd += f"from CaseBlocks.Base use {', '.join(K0.pubnames('Base'))}\nfrom CaseBlocks.Blocks use {', '.join(K0.pubnames('Blocks'))}\n"
    hd += "from CaseBlocks.Gpr use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (HERE.parent / "gpr_validity" / "Gpr.antt").read_text(), re.M)) + "\n"
    hd += "from CaseBlocks.Simp use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (HERE / "Simp.antt").read_text(), re.M)) + "\n"
    hd += "from RattleAssembly.State use r9, rbx, rbp, r12, r13, r14, r15\n"
    nb = N.HELPERS[N.HELPERS.index("nb_after :"):N.HELPERS.index("nb_at :")]
    fits = N.fits_block(low)[0].replace("wrapped_fits", "wrap32_fits")
    defs = "".join((f"unfoldable {nm} : ℕ\n{nm} = {bd}\n" if nm.startswith("kc") else f"unfoldable {nm} : {B} → ℕ → ℕ\n{nm} {A} off = {bd}\n") for nm, bd in s.defs)
    pr = "\n".join([hd, nb, N.rust_proofs(s.orig_expr, low), fits, defs, *s.lemmas, simp_finals(s), G.record(s), G.body(s), G.loops(s), simp_entry(s)])
    out.mkdir(parents=True, exist_ok=True)
    for f, t in (("main.rt", rt), ("specs.antt", sp), ("invariants.antt", N.emit_invariants()), ("proofs.antt", pr)):
        (out / f).write_text(t)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("case"); ap.add_argument("outdir")
    ap.add_argument("--mutate", default=None)
    args = ap.parse_args()
    case = json.loads(Path(args.case).read_text())
    e = case["expr"] if isinstance(case, dict) else case
    try:
        s = SimpC(e, mutate=args.mutate)
        out = Path(args.outdir)
        emit(s, out)
    except Decline as d:
        print(f"DECLINE: {d}", file=sys.stderr); sys.exit(3)
    meta = dict(
        changed=s.changed,
        rules=s.rules,
        declines=s.declines,
        peak_gpr=s.peak,
        n_steps=len(s.steps),
        orig_nodes=len(s.orig_order),
        simp_nodes=len(s.order),
    )
    (out / "simp_meta.json").write_text(json.dumps(meta, indent=2))
    print(json.dumps(meta))

if __name__ == "__main__":
    main()
