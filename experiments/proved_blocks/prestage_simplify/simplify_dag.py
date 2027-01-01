#!/usr/bin/env python3
"""Untrusted pre-stage cross-branch simplifier for nullable CASE/arithmetic DAGs.

Performs:
  1. Nullable path-sensitive range & validity propagation:
       Per-column abstract state (bstate, lo, hi) where bstate in {"any", "true", "false"}:
         - "false": b_k == false
         - "true":  b_k == true and (lo is None or c_k >= lo) and (hi is None or c_k <= hi)
         - "any":   b_k == true -> (lo is None or c_k >= lo) and (hi is None or c_k <= hi)
       Contradiction rule: bstate == "any" and lo > hi => bstate becomes "false"!
  2. Dead / decided branch elimination.
  3. Identical-arm merging: if(c, x, x) -> x.
  4. Validity-preserving algebraic identities (x+0, 0+x, x-0, x*1, 1*x) and constant folding.
  5. Global structural hash-consing (CSE) across the entire expression DAG.

Emits a structured proof certificate DAG so emit_equiv_proof.py can generate machine-checked
AnTT equivalence proofs (Simp.case_row == S.case_row and Simp.valid_row == S.valid_row)
checked by released Rattle against the unmodified original whole-expression specification.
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

ARITH = ("add", "sub", "mul")
NCOL = 4


def wrap32_py(v: int) -> int:
    return ((v + (1 << 31)) % (1 << 32)) - (1 << 31)


def normalize_state(bstate: str, lo: int | None, hi: int | None):
    if bstate == "false":
        return ("false", None, None)
    if lo is not None and hi is not None and lo > hi:
        if bstate == "any":
            return ("false", None, None)
        return ("bot", None, None)
    return (bstate, lo, hi)


def refine_true(st, op: str, imm: int):
    bstate, lo, hi = st
    if bstate == "false":
        return ("bot", None, None)
    if op == "gt":
        new_lo = imm + 1 if lo is None else max(lo, imm + 1)
        return normalize_state("true", new_lo, hi)
    else:  # lt
        new_hi = imm - 1 if hi is None else min(hi, imm - 1)
        return normalize_state("true", lo, new_hi)


def refine_false(st, op: str, imm: int, off_by_one: bool = False):
    bstate, lo, hi = st
    if bstate == "false":
        return ("false", None, None)
    if op == "gt":
        bound = imm - 1 if off_by_one else imm
        new_hi = bound if hi is None else min(hi, bound)
        return normalize_state(bstate, lo, new_hi)
    else:  # lt
        bound = imm + 1 if off_by_one else imm
        new_lo = bound if lo is None else max(lo, bound)
        return normalize_state(bstate, new_lo, hi)


class Simplifier:
    """Top-down path-sensitive simplifier with global hash-consing and proof certificate."""

    def __init__(self, orig_expr, mutation: str | None = None):
        self.orig = orig_expr
        self.mutation = mutation
        self.mut_fired = False
        self.hashcons: dict = {}
        self.memo: dict = {}
        self.certs: list[dict] = []
        self.stats = {
            "decided_true": 0,
            "decided_false": 0,
            "same_arm_merged": 0,
            "const_folded": 0,
            "ident_folded": 0,
            "cse_hits": 0,
            "b_false_derived": 0,
        }

    def intern(self, node):
        k = node[0]
        if k in ("col", "const"):
            return [k, node[1]]
        if k in ARITH:
            k1 = (node[1][0], node[1][1]) if node[1][0] in ("col", "const") else id(node[1])
            k2 = (node[2][0], node[2][1]) if node[2][0] in ("col", "const") else id(node[2])
            key = (k, k1, k2)
            if key in self.hashcons:
                self.stats["cse_hits"] += 1
                return self.hashcons[key]
            out = [k, node[1], node[2]]
            self.hashcons[key] = out
            return out
        if k == "if":
            k2 = (node[2][0], node[2][1]) if node[2][0] in ("col", "const") else id(node[2])
            k3 = (node[3][0], node[3][1]) if node[3][0] in ("col", "const") else id(node[3])
            key = ("if", tuple(node[1]), k2, k3)
            if key in self.hashcons:
                self.stats["cse_hits"] += 1
                return self.hashcons[key]
            out = ["if", list(node[1]), node[2], node[3]]
            self.hashcons[key] = out
            return out
        raise ValueError(node)

    def _new_cert(self, tag: str, orig_node, simp_node, env, **extra) -> int:
        cid = len(self.certs)
        self.certs.append({
            "id": cid,
            "tag": tag,
            "orig": orig_node,
            "simp": simp_node,
            "env": env,
            **extra,
        })
        return cid

    def walk(self, node, env):
        mkey = (id(node), env)
        if mkey in self.memo:
            return self.memo[mkey]

        kind = node[0]
        if kind in ("col", "const"):
            sn = self.intern(node)
            cid = self._new_cert("leaf", node, sn, env)
            res = (sn, cid)
            self.memo[mkey] = res
            return res

        if kind in ARITH:
            sa, ca = self.walk(node[1], env)
            sb, cb = self.walk(node[2], env)

            if (
                self.mutation == "mut_unsound_mul0_nullable"
                and not self.mut_fired
                and kind == "mul"
                and (
                    (sb[0] == "const" and sb[1] == 0 and sa[0] != "const")
                    or (sa[0] == "const" and sa[1] == 0 and sb[0] != "const")
                )
            ):
                self.mut_fired = True
                sn = self.intern(["const", 0])
                cid = self._new_cert("mut_unsound_mul0", node, sn, env, ca=ca, cb=cb, sa=sa, sb=sb)
                res = (sn, cid)
                self.memo[mkey] = res
                return res

            if sa[0] == "const" and sb[0] == "const":
                if kind == "add":
                    v = wrap32_py(sa[1] + sb[1])
                elif kind == "sub":
                    v = wrap32_py(sa[1] - sb[1])
                else:
                    v = wrap32_py(sa[1] * sb[1])
                if self.mutation == "mut_wrong_const_fold" and not self.mut_fired:
                    self.mut_fired = True
                    v = wrap32_py(v + 1)
                self.stats["const_folded"] += 1
                sn = self.intern(["const", v])
                cid = self._new_cert("const_fold", node, sn, env, op=kind, ca=ca, cb=cb, sa=sa, sb=sb, val=v)
                res = (sn, cid)
                self.memo[mkey] = res
                return res

            if kind == "add" and sb[0] == "const" and sb[1] == 0:
                self.stats["ident_folded"] += 1
                cid = self._new_cert("ident", node, sa, env, rule="add_zero_r", ca=ca, cb=cb, sa=sa, sb=sb)
                res = (sa, cid)
                self.memo[mkey] = res
                return res
            if kind == "add" and sa[0] == "const" and sa[1] == 0:
                self.stats["ident_folded"] += 1
                cid = self._new_cert("ident", node, sb, env, rule="add_zero_l", ca=ca, cb=cb, sa=sa, sb=sb)
                res = (sb, cid)
                self.memo[mkey] = res
                return res
            if kind == "sub" and sb[0] == "const" and sb[1] == 0:
                self.stats["ident_folded"] += 1
                cid = self._new_cert("ident", node, sa, env, rule="sub_zero_r", ca=ca, cb=cb, sa=sa, sb=sb)
                res = (sa, cid)
                self.memo[mkey] = res
                return res
            if kind == "mul" and sb[0] == "const" and sb[1] == 1:
                self.stats["ident_folded"] += 1
                cid = self._new_cert("ident", node, sa, env, rule="mul_one_r", ca=ca, cb=cb, sa=sa, sb=sb)
                res = (sa, cid)
                self.memo[mkey] = res
                return res
            if kind == "mul" and sa[0] == "const" and sa[1] == 1:
                self.stats["ident_folded"] += 1
                cid = self._new_cert("ident", node, sb, env, rule="mul_one_l", ca=ca, cb=cb, sa=sa, sb=sb)
                res = (sb, cid)
                self.memo[mkey] = res
                return res

            sn = self.intern([kind, sa, sb])
            cid = self._new_cert("arith", node, sn, env, op=kind, ca=ca, cb=cb, sa=sa, sb=sb)
            res = (sn, cid)
            self.memo[mkey] = res
            return res

        if kind == "if":
            op, col, imm = node[1]
            st = env[col]
            st_t = refine_true(st, op, imm)
            off1 = (self.mutation == "mut_off_by_one_bound")
            st_f = refine_false(st, op, imm, off_by_one=off1)
            if off1 and st_f != refine_false(st, op, imm, off_by_one=False):
                self.mut_fired = True

            if st_t[0] == "bot":
                self.stats["decided_false"] += 1
                if self.mutation == "mut_wrong_branch" and not self.mut_fired:
                    self.mut_fired = True
                    child = node[2]
                else:
                    child = node[3]
                sc, cc = self.walk(child, env)
                cid = self._new_cert("decided", node, sc, env, always=False, child=child, cc=cc)
                res = (sc, cid)
                self.memo[mkey] = res
                return res

            if st_f[0] == "bot":
                self.stats["decided_true"] += 1
                if self.mutation == "mut_wrong_branch" and not self.mut_fired:
                    self.mut_fired = True
                    child = node[3]
                else:
                    child = node[2]
                sc, cc = self.walk(child, env)
                cid = self._new_cert("decided", node, sc, env, always=True, child=child, cc=cc)
                res = (sc, cid)
                self.memo[mkey] = res
                return res

            if st[0] == "any" and st_f[0] == "false":
                self.stats["b_false_derived"] += 1

            env_t = env[:col] + (st_t,) + env[col + 1:]
            env_f = env[:col] + (st_f,) + env[col + 1:]
            st_node, ct = self.walk(node[2], env_t)
            sf_node, cf = self.walk(node[3], env_f)

            if st_node is sf_node or (st_node[0] in ("col", "const") and st_node == sf_node):
                self.stats["same_arm_merged"] += 1
                cid = self._new_cert(
                    "same_arm", node, st_node, env,
                    env_t=env_t, env_f=env_f, ct=ct, cf=cf,
                )
                res = (st_node, cid)
                self.memo[mkey] = res
                return res

            sn = self.intern(["if", list(node[1]), st_node, sf_node])
            cid = self._new_cert(
                "split", node, sn, env,
                env_t=env_t, env_f=env_f, ct=ct, cf=cf,
                st_node=st_node, sf_node=sf_node,
            )
            res = (sn, cid)
            self.memo[mkey] = res
            return res

        raise ValueError(f"Unknown node kind: {kind}")

    def run(self):
        init_env = (("any", None, None),) * NCOL
        simp_root, root_cid = self.walk(self.orig, init_env)
        orig_nodes = len(N.gen.dag_nodes(self.orig)[0])
        simp_nodes = len(N.gen.dag_nodes(simp_root)[0])
        return {
            "orig": self.orig,
            "simp": simp_root,
            "root_cid": root_cid,
            "certs": self.certs,
            "orig_nodes": orig_nodes,
            "simp_nodes": simp_nodes,
            "reduction_x": round(orig_nodes / max(1, simp_nodes), 3),
            "stats": self.stats,
            "mut_fired": self.mut_fired,
        }


def simplify_expression(expr, mutation: str | None = None) -> dict:
    return Simplifier(expr, mutation=mutation).run()
