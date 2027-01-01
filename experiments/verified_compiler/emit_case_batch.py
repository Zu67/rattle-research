#!/usr/bin/env python3
"""Emit a fused AVX-512 batch kernel and a compositional proof for a nested CASE.

The generator is deterministic. It does not search, and it does not call a model.
Supported expressions use four non-nullable INT32 columns, signed comparisons
against constants, wrapping add and subtract, and nested if.

Version 5 assigns vector registers from the expression. Constants occupy
zmm0 upward and stay live. The four column loads use the next four registers.
Temporaries use every remaining register through zmm31. The previous fixed
split, 16 constant registers and temporaries zmm20 through zmm29, is not a
hardware limit.
"""
from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
BATCH_PROOF = (HERE / "fused_s2_batch" / "proofs.antt").read_text()


def i32(n: int) -> int:
    n &= 0xFFFFFFFF
    return n - 0x100000000 if n >= 0x80000000 else n


def u32(n: int) -> int:
    return n & 0xFFFFFFFF


def z(n: int) -> str:
    if n < 0:
        return f"(neg_ℤ (pos {-n}))"
    return f"(pos {n})"


def wrap_add(a: str, b: str) -> str:
    return f"(wrapped 32 ({a} +ℤ {b}))"


# Input columns. Four keeps every earlier output byte for byte; more are widened by `widen`.
NCOL = 4

# Fold (x ± A) ± B into x + K, with a bridge to the specification. Kernels without such a chain
# are unchanged.
FOLD = True
# Rewrite regions with `mulopt`, with a bridge to the specification: multiplication-heavy ones, and
# selects that are a `max` or `min` of a column and a constant. Other kernels are unchanged.
ALG = True
# Negative controls: CASE_ALG_WRONG=1 adds one to the last constant of each rewritten region;
# CASE_ALG_WRONG=swap turns its first `max` into `min` or the reverse.
ALG_WRONG = os.environ.get("CASE_ALG_WRONG") in ("1", "swap")
ALG_SWAP = os.environ.get("CASE_ALG_WRONG") == "swap"
# Negative control: CASE_MINMAX_INSN_WRONG=1 emits `vpminsd` for each `max` and the reverse, and
# keeps the select that each stands for, so only the lane lemma can reject it.
MINMAX_INSN_WRONG = os.environ.get("CASE_MINMAX_INSN_WRONG") == "1"
# A region is rewritten only if it has at most this many distinct conditions; its proof splits on each.
ALG_PREDS = 4
# Negative control: CASE_FOLD_WRONG=1 folds to x + (K + 1), which the checker must reject.
FOLD_WRONG = os.environ.get("CASE_FOLD_WRONG") == "1"

# `max` and `min` appear only in rewritten implementations, as `[op, a, b, form]`; see `mulopt`.
MINMAX = ("max", "min")
ARITH = ("add", "sub", "mul") + MINMAX
Z_OP = {"add": "+ℤ", "sub": "-ℤ", "mul": "*ℤ"}
LANE_OP = {"add": "sum", "sub": "difference", "mul": "product", "max": "(greatest true)", "min": "(least true)"}
INSN_OP = {"add": "vpaddd", "sub": "vpsubd", "mul": "vpmulld", "max": "vpmaxsd", "min": "vpminsd"}
RUST_OP = {"add": "wrapping_add", "sub": "wrapping_sub", "mul": "wrapping_mul"}


def wrap_op(op: str, a: str, b: str) -> str:
    return f"(wrapped 32 ({a} {Z_OP[op]} {b}))"


def uses_mul(expr) -> bool:
    seen: set[int] = set()

    def walk(node) -> bool:
        if id(node) in seen:
            return False
        seen.add(id(node))
        if node[0] == "mul":
            return True
        if node[0] in ARITH:
            return walk(node[1]) or walk(node[2])
        if node[0] == "if":
            return walk(node[2]) or walk(node[3])
        return False

    return walk(expr)


def with_mul(text: str, expr) -> str:
    if not uses_mul(expr):
        return text
    text = text.replace("◌+ℤ◌, ◌-ℤ◌", "◌+ℤ◌, ◌-ℤ◌, ◌*ℤ◌", 1)
    text = text.replace("on_integers, difference, sum,", "on_integers, difference, sum, product,", 1)
    return text.replace("from RattleIntegers.Proofs.Modulo use modulo-lt", "from RattleIntegers.Proofs.Modulo use modulo-lt, modulo-mul", 1)


def wrap_sub(a: str, b: str) -> str:
    return f"(wrapped 32 ({a} -ℤ {b}))"


# Expression constructors. Comparisons are ("gt"|"lt", column, constant).
def spec_of(expr) -> str:
    kind = expr[0]
    if kind == "col":
        return f"(wrapped 32 c{expr[1]})"
    if kind == "const":
        return f"(wrapped 32 {z(expr[1])})"
    if kind in ARITH:
        return wrap_op(kind, value_of(expr[1]), value_of(expr[2]))
    if kind == "if":
        return f"(cond {pred_of(expr[1])} {spec_of(expr[2])} {spec_of(expr[3])})"
    raise ValueError(expr)


def value_of(expr) -> str:
    kind = expr[0]
    if kind == "col":
        return f"c{expr[1]}"
    if kind == "const":
        return z(expr[1])
    return spec_of(expr)


def pred_of(cmp) -> str:
    op, col, imm = cmp
    if op == "gt":
        return f"(ltb_ℤ {z(imm)} c{col})"
    if op == "lt":
        return f"(ltb_ℤ c{col} {z(imm)})"
    raise ValueError(cmp)


def minmax_if(node):
    """A `max` or `min` node as the select it replaced: (comparison, taken, otherwise).

    The comparison is the specification's, on the column at the bottom of the operands, against the
    constant operand. For a clamp `min(max(x, L), H)` it is `x > H`, which `L ≤ H` makes exact."""
    op, a, b, form = node
    x = a
    while x[0] in MINMAX:
        x = x[1]
    cmp = (form, x[1], b[1])
    if (op, form) in (("max", "gt"), ("min", "lt")):
        return cmp, a, b
    return cmp, b, a


def rust_of(expr) -> str:
    kind = expr[0]
    if kind == "col":
        return f"c{expr[1]}"
    if kind == "const":
        return f"{expr[1]}i32" if expr[1] >= 0 else f"({expr[1]}i32)"
    if kind in ARITH:
        return f"{rust_of(expr[1])}.{RUST_OP[kind]}({rust_of(expr[2])})"
    if kind == "if":
        op, col, imm = expr[1]
        sign = ">" if op == "gt" else "<"
        imm_s = f"{imm}i32" if imm >= 0 else f"({imm}i32)"
        return f"(if (c{col} {sign} {imm_s}) {{ {rust_of(expr[2])} }} else {{ {rust_of(expr[3])} }})"
    raise ValueError(expr)


def eval_expr(expr, row, memo=None) -> int:
    if memo is None:
        memo = {}
    key = id(expr)
    if key in memo:
        return memo[key]
    kind = expr[0]
    if kind == "col":
        value = row[expr[1]]
    elif kind == "const":
        value = expr[1]
    elif kind == "add":
        value = i32(eval_expr(expr[1], row, memo) + eval_expr(expr[2], row, memo))
    elif kind == "sub":
        value = i32(eval_expr(expr[1], row, memo) - eval_expr(expr[2], row, memo))
    elif kind == "mul":
        value = i32(eval_expr(expr[1], row, memo) * eval_expr(expr[2], row, memo))
    elif kind == "if":
        op, col, imm = expr[1]
        take = row[col] > imm if op == "gt" else row[col] < imm
        value = eval_expr(expr[2] if take else expr[3], row, memo)
    else:
        raise ValueError(expr)
    memo[key] = value
    return value


def dag_nodes(expr) -> tuple[list, dict[int, int]]:
    order: list = []
    index: dict[int, int] = {}

    def walk(node) -> None:
        if id(node) in index:
            return
        if node[0] in ARITH:
            walk(node[1])
            walk(node[2])
        elif node[0] == "if":
            walk(node[2])
            walk(node[3])
        index[id(node)] = len(order) + 1
        order.append(node)

    walk(expr)
    return order, index


class Pruned:
    """An implementation expression and its proof of equality with the specification.

    A condition that the enclosing conditions already decide is removed. A
    subexpression that nothing changes keeps its identity, so it keeps its
    specification name and needs no extra lemma. Bounds are on mathematical
    integers and start unbounded, so no INT32 range assumption enters.
    """

    def __init__(self, expr, alg: bool | None = None) -> None:
        self.spec = expr
        self.memo: dict = {}
        self.lemmas: list[str] = []
        self.count = 0
        self.inner: set[tuple[str, str]] = set()
        self.alg = ALG if alg is None else alg
        self.alg_used = False
        # Without the rewrite, which subtrees would stay as they are.
        self.probe = Pruned(expr, alg=False) if self.alg else None
        self.impl, self.root_lemma = self.walk(expr, (None,) * (2 * NCOL))
        self.spec_order, self.spec_index = dag_nodes(expr)
        self.impl_order, _ = dag_nodes(self.impl)
        self.names: dict[int, str] = {}
        self.new_nodes: list = []
        k = 0
        for node in self.impl_order:
            if id(node) in self.spec_index:
                self.names[id(node)] = f"e_{self.spec_index[id(node)]}"
            else:
                k += 1
                self.names[id(node)] = f"p_{k}"
                self.new_nodes.append(node)

    @staticmethod
    def facts(bounds) -> list[tuple[int, str, int]]:
        out = []
        for col in range(NCOL):
            lo, hi = bounds[2 * col], bounds[2 * col + 1]
            if lo is not None:
                out.append((col, "lo", lo))
            if hi is not None:
                out.append((col, "hi", hi))
        return out

    @staticmethod
    def fact_type(col: int, kind: str, value: int) -> str:
        if kind == "lo":
            return f"(ltb_ℤ c{col} {z(value)}) ≡ false"
        return f"(ltb_ℤ {z(value)} c{col}) ≡ false"

    @staticmethod
    def refine(bounds, col: int, kind: str, value: int):
        b = list(bounds)
        slot = 2 * col + (0 if kind == "lo" else 1)
        old = b[slot]
        if old is None or (kind == "lo" and value > old) or (kind == "hi" and value < old):
            b[slot] = value
            return tuple(b), True
        return tuple(b), False

    def walk(self, node, bounds):
        key = (id(node), bounds)
        if key in self.memo:
            return self.memo[key]
        kind = node[0]
        result = (node, None)
        if self.alg and kind in ("if",) + ARITH:
            seen = self.probe.memo.get(key)
            if seen is not None and seen[1] is None:
                new = self.rewritten(node)
                if new is not None:
                    self.count += 1
                    self.alg_used = True
                    result = (new, (f"br_{self.count}", "alg", node, bounds))
                    self.memo[key] = result
                    return result
        if kind == "if":
            op, col, imm = node[1]
            lo, hi = bounds[2 * col], bounds[2 * col + 1]
            if op == "gt":
                yes = ("lo", imm + 1)
                no = ("hi", imm)
                always = lo is not None and lo > imm
                never = hi is not None and hi <= imm
            else:
                yes = ("hi", imm - 1)
                no = ("lo", imm)
                always = hi is not None and hi < imm
                never = lo is not None and lo >= imm
            if always or never:
                child = node[2] if always else node[3]
                impl, lemma = self.walk(child, bounds)
                result = (impl, ("decided", node, child, bounds, always, impl, lemma))
            else:
                by, _ = self.refine(bounds, col, *yes)
                bn, _ = self.refine(bounds, col, *no)
                iy, ly = self.walk(node[2], by)
                ino, ln = self.walk(node[3], bn)
                if iy is node[2] and ino is node[3]:
                    result = (node, None)
                else:
                    impl = ["if", node[1], iy, ino]
                    result = (impl, ("split", node, bounds, by, bn, ly, ln))
        elif kind in ARITH and FOLD and self.foldable(node) and self.fold_operand_kept(node, bounds):
            ix, lx = self.walk(node[1][1], bounds)
            k = self.folded_constant(node) + (1 if FOLD_WRONG else 0)
            result = (["add", ix, ["const", k]], ("fold", node, bounds, lx))
        elif kind in ARITH:
            il, ll = self.walk(node[1], bounds)
            ir, lr = self.walk(node[2], bounds)
            if il is node[1] and ir is node[2]:
                result = (node, None)
            else:
                result = ([kind, il, ir], ("arith", node, bounds, ll, lr))
        if result[1] is not None:
            self.count += 1
            result = (result[0], (f"br_{self.count}",) + result[1])
        self.memo[key] = result
        return result

    def rewritten(self, node):
        """`mulopt`'s cheaper form of an unchanged region, if its proof stays small."""
        import mulopt
        new = mulopt.optimize(node)
        if new is node:
            return None
        if len(alg_preds(node, new)) > ALG_PREDS or len(dag_nodes(node)[0]) + len(dag_nodes(new)[0]) > 120:
            return None
        if ALG_SWAP:
            new = swap_minmax(new)
        elif ALG_WRONG:
            new = wrong_constant(new)
        return new

    def fold_operand_kept(self, node, bounds) -> bool:
        # An operand that a decided condition reduced to a leaf would need the leaf bridges too.
        x = node[1][1]
        ix, _ = self.walk(x, bounds)
        return x[0] == "col" or ix[0] not in ("col", "const")

    @staticmethod
    def folded_constant(node) -> int:
        a, b = node[1][2][1], node[2][1]
        return (a if node[1][0] == "add" else -a) + (b if node[0] == "add" else -b)

    @classmethod
    def foldable(cls, node) -> bool:
        """(x ± A) ± B, with x not a constant and A ± B within INT32, which is x + K exactly."""
        if node[0] not in ("add", "sub") or node[2][0] != "const":
            return False
        inner = node[1]
        if inner[0] not in ("add", "sub") or inner[2][0] != "const" or inner[1][0] == "const":
            return False
        return -2 ** 31 <= cls.folded_constant(node) < 2 ** 31

    def args(self, bounds, given: dict) -> str:
        return " ".join(["c0 c1 c2 c3"] + [given[(c, k)] for c, k, _ in self.facts(bounds)])

    def child_term(self, lemma, bounds, given: dict) -> str:
        if lemma is None:
            return "refl"
        return f"({lemma[0]} {self.args(bounds, given)})"

    def emit(self) -> str:
        done: set = set()
        out: list[str] = []

        def visit(lemma) -> None:
            if lemma is None or lemma[0] in done:
                return
            done.add(lemma[0])
            name, tag = lemma[0], lemma[1]
            if tag == "decided":
                _, _, node, child, bounds, always, impl, sub = lemma
                visit(sub)
            elif tag == "split":
                _, _, node, bounds, by, bn, ly, ln = lemma
                visit(ly)
                visit(ln)
            elif tag == "fold":
                _, _, node, bounds, lx = lemma
                visit(lx)
            elif tag == "alg":
                _, _, node, bounds = lemma
            else:
                _, _, node, bounds, ll, lr = lemma
                visit(ll)
                visit(lr)
            facts = self.facts(bounds)
            given = {(c, k): f"f{c}{k}" for c, k, _ in facts}
            hyps = "".join(f"\n    → {self.fact_type(c, k, v)}" for c, k, v in facts)
            spec_name = f"e_{self.spec_index[id(node)]}"
            impl = self.memo[(id(node), bounds)][0]
            impl_name = self.names[id(impl)]
            unfold = [spec_name] + ([impl_name] if impl_name.startswith("p_") and tag != "decided" else [])
            if tag == "fold":
                unfold.append(f"e_{self.spec_index[id(node[1])]}")
            if tag == "alg":
                unfold += [f"e_{self.spec_index[id(n)]}" for n in dag_nodes(node)[0]]
                unfold += [self.names[id(n)] for n in dag_nodes(impl)[0]]
            out.append(f"{name} : (c0 c1 c2 c3 : ℤ){hyps}")
            out.append(f"    → {spec_name} c0 c1 c2 c3 ≡ {impl_name} c0 c1 c2 c3")
            unfold_at = len(out)
            out.append("")
            params = " ".join(["c0 c1 c2 c3"] + [given[(c, k)] for c, k, _ in facts])
            pred = pred_of(node[1]) if node[0] == "if" else None
            if tag == "decided":
                col = node[1][1]
                used = ", ".join(given[(c, k)] for c, k, _ in facts if c == col)
                value = "true" if always else "false"
                tactic = f"grind only ({used})" if used else "grind"
                body = (
                    f"let d : {pred} ≡ {value} = {tactic} in\n"
                    f"    rw d {self.child_term(sub, bounds, given)}"
                )
            elif tag == "split":
                op, col, imm = node[1]
                yes = ("lo", imm + 1) if op == "gt" else ("hi", imm - 1)
                no = ("hi", imm) if op == "gt" else ("lo", imm)
                branches = []
                for side, (kind, value), cb, sub in (("inl", yes, by, ly), ("inr", no, bn, ln)):
                    g = dict(given)
                    prefix = ""
                    _, changed = self.refine(bounds, col, kind, value)
                    if changed:
                        g[(col, kind)] = "g"
                        prefix = f"let g : {self.fact_type(col, kind, value)} = grind only (h) in "
                    branches.append(f"{side} h ↦ rw h ({prefix}{self.child_term(sub, cb, g)})")
                body = (
                    f"elim (bool_cases {pred}) [\n"
                    f"      {branches[0]}\n"
                    f"    | {branches[1]}\n"
                    "    ]"
                )
            elif tag == "alg":
                body = alg_proof(node, impl)
            elif tag == "fold":
                inner, x = node[1], node[1][1]
                ix = impl[1]
                xi = f"c{x[1]}" if x[0] == "col" else f"({self.names[id(ix)]} c0 c1 c2 c3)"
                term = f"({xi} {Z_OP[inner[0]]} {z(inner[2][1])})"
                rewrites = ([self.child_term(lx, bounds, given)] if lx is not None else [])
                rewrites.append(f"inner_{node[0]}_l {term} {z(node[2][1])}")
                self.inner.add((node[0], "l"))
                body = (
                    f"let r : ({term} {Z_OP[node[0]]} {z(node[2][1])}) ≡ ({xi} +ℤ {z(impl[2][1])}) = grind in\n"
                    f"    rw ({', '.join(rewrites)}) (ap (λ t. wrapped 32 t) r)"
                )
            else:
                # A shared child used on both sides is rewritten once.
                rewrites = list(dict.fromkeys(self.child_term(x, bounds, given) for x in (ll, lr) if x is not None))
                # A child that a decided condition reduced to a leaf is wrapped in the
                # specification but raw in the implementation.
                op = node[0]
                cur, raw, folded = [], [], []
                for side in (1, 2):
                    spec_child, impl_child = node[side], impl[side]
                    leaf = impl_child[0] in ("col", "const")
                    text = f"c{impl_child[1]}" if impl_child[0] == "col" else (z(impl_child[1]) if leaf else None)
                    raw.append(text)
                    folded.append(leaf and spec_child[0] not in ("col", "const"))
                    if spec_child[0] in ("col", "const"):
                        cur.append(text)
                    elif folded[-1]:
                        cur.append(f"(wrapped 32 {text})")
                        unfold.append(f"e_{self.spec_index[id(impl_child)]}")
                    else:
                        cur.append(f"({self.names[id(impl_child)]} c0 c1 c2 c3)")
                if folded[0]:
                    rewrites.append(f"inner_{op}_l {raw[0]} {cur[1]}")
                    self.inner.add((op, "l"))
                    cur[0] = raw[0]
                if folded[1]:
                    rewrites.append(f"inner_{op}_r {cur[0]} {raw[1]}")
                    self.inner.add((op, "r"))
                body = f"rw ({', '.join(rewrites)}) refl"
            out[unfold_at] = "unfolding " + " ".join(dict.fromkeys(unfold))
            out.append(f"{name} {params} =\n    {body}")
            out.append("")

        visit(self.root_lemma)
        return self.inner_lemmas() + "\n".join(out)

    def inner_lemmas(self) -> str:
        if not self.inner and not self.alg_used:
            return ""
        out = [
            "wrap_mod : (b : ℤ) → modulo (wrapped 32 b) (2 ^ 32) ≡ modulo b (2 ^ 32)",
            "unfolding wrapped",
            "wrap_mod b = grind (modulo-lt (2 ^ 32) (grind) b)",
            "",
        ]
        if self.alg_used:
            out += [
                "wrap_eq : (a b : ℤ) → modulo a (2 ^ 32) ≡ modulo b (2 ^ 32) → wrapped 32 a ≡ wrapped 32 b",
                "unfolding wrapped",
                "wrap_eq a b same = rw same refl",
                "",
            ]
        for op, side in sorted(self.inner):
            o = Z_OP[op]
            a, b = ("(wrapped 32 a)", "b") if side == "l" else ("a", "(wrapped 32 b)")
            out += [
                f"inner_{op}_{side} : (a b : ℤ) → wrapped 32 ({a} {o} {b}) ≡ wrapped 32 (a {o} b)",
                f"inner_{op}_{side} a b =",
                f"    let same : modulo ({a} {o} {b}) (2 ^ 32) ≡ modulo (a {o} b) (2 ^ 32) =",
                f"      rw (modulo-{op} (2 ^ 32) (grind) {a} {b}, modulo-{op} (2 ^ 32) (grind) a b, wrap_mod {'a' if side == 'l' else 'b'}) refl in",
                "    rw same refl",
                "",
            ]
        return "\n".join(out) + "\n"

    def modulo_names(self) -> list[str]:
        names = {f"modulo-{op}" for op, _ in self.inner}
        if self.alg_used:
            names |= {"modulo-add", "modulo-sub", "modulo-mul", "modulo-lt"}
        return sorted(names)

    def impl_body(self, node) -> str:
        def ref(n):
            return f"({self.names[id(n)]} c0 c1 c2 c3)"

        def val(n):
            if n[0] == "col":
                return f"c{n[1]}"
            if n[0] == "const":
                return z(n[1])
            return ref(n)

        def wrapped(n):
            return f"(wrapped 32 {val(n)})" if n[0] in ("col", "const") else ref(n)

        kind = node[0]
        if kind == "const":
            return f"(wrapped 32 {z(node[1])})"
        if kind in MINMAX:
            cmp, t, f = minmax_if(node)
            return f"(cond {pred_of(cmp)} {wrapped(t)} {wrapped(f)})"
        if kind in ARITH:
            return wrap_op(kind, val(node[1]), val(node[2]))
        if kind == "if":
            return f"(cond {pred_of(node[1])} {ref(node[2])} {ref(node[3])})"
        raise ValueError(node)

    def definitions(self) -> str:
        lines = []
        for node in self.new_nodes:
            name = self.names[id(node)]
            lines.append(f"unfoldable {name} : ℤ → ℤ → ℤ → ℤ → ℤ")
            lines.append(f"{name} c0 c1 c2 c3 = {self.impl_body(node)}")
            lines.append("")
        return "\n".join(lines)


# ---------------------------------------------------------------- proofs of rewritten regions


def alg_preds(*roots) -> list[str]:
    out: list[str] = []

    def walk(n) -> None:
        if n[0] in MINMAX:
            n = ["if", *minmax_if(n)]
        if n[0] == "if":
            p = pred_of(n[1])
            if p not in out:
                out.append(p)
            walk(n[2])
            walk(n[3])
        elif n[0] in ARITH:
            walk(n[1])
            walk(n[2])

    for r in roots:
        walk(r)
    return out


def swap_minmax(n):
    """The same tree with its first `max` a `min`, or the reverse."""
    found = [False]

    def walk(x):
        if x[0] in MINMAX and not found[0]:
            found[0] = True
            return ["min" if x[0] == "max" else "max", x[1], x[2], x[3]]
        if x[0] in MINMAX:
            return [x[0], walk(x[1]), x[2], x[3]]
        if x[0] in ARITH:
            return [x[0], walk(x[1]), walk(x[2])]
        if x[0] == "if":
            return ["if", x[1], walk(x[2]), walk(x[3])]
        return x

    return walk(n)


def wrong_constant(n):
    """The same tree with its last constant one larger."""
    found = [False]

    def walk(x):
        if x[0] == "const" and not found[0]:
            found[0] = True
            return ["const", x[1] + 1]
        if x[0] in MINMAX:
            b = walk(x[2])
            a = walk(x[1])
            return [x[0], a, b, x[3]]
        if x[0] in ARITH:
            b = walk(x[2])
            a = walk(x[1])
            return [x[0], a, b]
        if x[0] == "if":
            f = walk(x[3])
            t = walk(x[2])
            return ["if", x[1], t, f]
        return x

    return walk(n)


def resolved(n, choice: dict):
    """The term that a node's definition reaches once each condition is decided:
    ("w", inner) for `wrapped 32 inner`, where inner is a leaf or (op, child, child), and a child is
    ("raw", leaf) or another ("w", ...)."""
    while n[0] == "if" or n[0] in MINMAX:
        if n[0] in MINMAX:
            n = ["if", *minmax_if(n)]
        n = n[2] if choice[pred_of(n[1])] else n[3]
    if n[0] in ("col", "const"):
        return ("w", n)
    return ("w", (n[0], child_term(n[1], choice), child_term(n[2], choice)))


def child_term(n, choice: dict):
    if n[0] in ("col", "const"):
        return ("raw", n)
    return resolved(n, choice)


def leaf_text(n) -> str:
    return f"c{n[1]}" if n[0] == "col" else z(n[1])


def inner_text(inner) -> str:
    if inner[0] in ("col", "const"):
        return leaf_text(inner)
    op, a, b = inner
    return f"({term_text(a)} {Z_OP[op]} {term_text(b)})"


def term_text(t) -> str:
    if t[0] == "raw":
        return leaf_text(t[1])
    return f"(wrapped 32 {inner_text(t[1])})"


def closed_value(t):
    """The value mod 2^32 of a term without columns, which the checker computes; else None."""
    def leaf(n):
        return None if n[0] == "col" else n[1]

    def inner(x):
        if x[0] in ("col", "const"):
            return leaf(x)
        op, a, b = x
        va, vb = term(a), term(b)
        if va is None or vb is None:
            return None
        return (va + vb if op == "add" else va - vb if op == "sub" else va * vb) % 2 ** 32

    def term(x):
        v = leaf(x[1]) if x[0] == "raw" else inner(x[1])
        return None if v is None else v % 2 ** 32

    return term(t)


class ModFacts:
    """`let` steps that show `modulo X (2 ^ 32) ≡ F % (2 ^ 32)` with F a polynomial over leaves."""

    N = "(2 ^ 32)"

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.done: dict[str, tuple[str, str]] = {}
        self.atoms: dict[str, str] = {}

    def atom(self, leaf) -> str:
        text = f"(modulo {leaf_text(leaf)} {self.N})"
        self.atoms[text] = leaf_text(leaf)
        return text

    def child(self, t):
        """(F, the rewrite that turns `modulo t N` into F or F % N, whether F carries % N)."""
        if t[0] == "raw":
            return self.atom(t[1]), None, False
        v = closed_value(t)
        if v is not None:
            return str(v), None, False
        inner = t[1]
        if inner[0] in ("col", "const"):
            return self.atom(inner), f"wrap_mod {leaf_text(inner)}", False
        f, name = self.of(inner)
        wname = name + "w"
        if wname not in self.done:
            self.lines.append(
                f"let {wname} : modulo {term_text(t)} {self.N} ≡ {f} % {self.N} = wrap_mod {inner_text(inner)} ∙ {name} in")
            self.done[wname] = (f, wname)
        return f, wname, True

    def of(self, inner) -> tuple[str, str]:
        text = inner_text(inner)
        if text in self.done:
            return self.done[text]
        v = closed_value(("w", inner))
        if v is not None and inner[0] not in ("col", "const"):
            name = f"m{len(self.done)}"
            self.lines.append(f"let {name} : modulo {text} {self.N} ≡ {v} % {self.N} = refl in")
            self.done[text] = (str(v), name)
            return str(v), name
        if inner[0] in ("col", "const"):
            name = f"m{len(self.done)}"
            f = self.atom(inner)
            proof = f"sym (mod-eq_of_lt (modulo-lt {self.N} (grind) {leaf_text(inner)}))"
            self.lines.append(f"let {name} : modulo {text} {self.N} ≡ {f} % {self.N} = {proof} in")
            self.done[text] = (f, name)
            return f, name
        op, a, b = inner
        fa, ra, ma = self.child(a)
        fb, rb, mb = self.child(b)
        name = f"m{len(self.done)}"
        rws = list(dict.fromkeys([f"modulo-{op} {self.N} (grind) {term_text(a)} {term_text(b)}"] + [r for r in (ra, rb) if r]))
        n = self.N
        if op == "add":
            f = f"({fa} + {fb})"
            steps = []
            if ma:
                steps.append(f"mod-add-mod {fa} {n} {'(' + fb + ' % ' + n + ')' if mb else fb}")
            if mb:
                steps.append(f"add-mod-mod {fa} {fb} {n}")
            tail = " ∙ ".join(steps) if steps else "refl"
        elif op == "mul":
            f = f"({fa} * {fb})"
            steps = []
            if ma:
                steps.append(f"mod-mul-mod {fa} {'(' + fb + ' % ' + n + ')' if mb else fb} {n}")
            if mb:
                steps.append(f"mul-mod-mod {fa} {fb} {n}")
            tail = " ∙ ".join(steps) if steps else "refl"
        else:
            f = f"({fa} + 4294967295 * {fb})"
            bound = f"modulo-lt {n} (grind) {term_text(b)}"
            tail = f"grind ({bound})"
        self.lines.append(f"let {name} : modulo {text} {n} ≡ {f} % {n} =\n          rw ({', '.join(rws)}) ({tail}) in")
        self.done[text] = (f, name)
        return f, name


def alg_case(spec, impl, choice: dict) -> str:
    s, i = resolved(spec, choice), resolved(impl, choice)
    if s == i:
        return "refl"
    facts = ModFacts()
    fs, ms = facts.of(s[1])
    fi, mi = facts.of(i[1])
    hints = [f"modulo-lt (2 ^ 32) (grind) {leaf}" for leaf in facts.atoms.values()]
    lines = facts.lines + [
        f"let same : {fs} % (2 ^ 32) ≡ {fi} % (2 ^ 32) = {'grind (' + ', '.join(hints) + ')' if hints else 'grind'} in",
        f"wrap_eq {inner_text(s[1])} {inner_text(i[1])} ({ms} ∙ same ∙ sym {mi})",
    ]
    return "\n        ".join(lines)


def live_preds(roots, choice: dict) -> list[str]:
    """The undecided conditions that the terms still reach."""
    out: list[str] = []

    def walk(n) -> None:
        if n[0] in MINMAX:
            n = ["if", *minmax_if(n)]
        if n[0] == "if":
            p = pred_of(n[1])
            if p in choice:
                walk(n[2] if choice[p] else n[3])
                return
            if p not in out:
                out.append(p)
            walk(n[2])
            walk(n[3])
        elif n[0] in ARITH:
            walk(n[1])
            walk(n[2])

    for r in roots:
        walk(r)
    return out


def alg_proof(spec, impl) -> str:
    def split(choice: dict, depth: int) -> str:
        live = live_preds((spec, impl), choice)
        if not live:
            return alg_case(spec, impl, choice)
        p = live[0]
        k = len(choice)
        pad = "    " * depth
        yes = split({**choice, p: True}, depth + 1)
        no = split({**choice, p: False}, depth + 1)
        return (f"elim (bool_cases {p}) [\n{pad}      inl h{k} ↦ rw h{k} (\n{pad}        {yes})\n"
                f"{pad}    | inr h{k} ↦ rw h{k} (\n{pad}        {no})\n{pad}    ]")

    return split({}, 1)


def prune(expr) -> Pruned:
    return Pruned(expr)


def _identity(expr) -> Pruned:
    p = Pruned.__new__(Pruned)
    p.spec = expr
    p.memo = {}
    p.lemmas = []
    p.count = 0
    p.impl, p.root_lemma = expr, None
    p.spec_order, p.spec_index = dag_nodes(expr)
    p.impl_order = p.spec_order
    p.names = {id(n): f"e_{p.spec_index[id(n)]}" for n in p.spec_order}
    p.new_nodes = []
    return p


Pruned.identity = staticmethod(_identity)


def spec_ref(index: dict[int, int], node) -> str:
    return f"(e_{index[id(node)]} c0 c1 c2 c3)"


def value_ref(index: dict[int, int], node) -> str:
    if node[0] == "col":
        return f"c{node[1]}"
    if node[0] == "const":
        return z(node[1])
    return spec_ref(index, node)


def spec_body(index: dict[int, int], node) -> str:
    kind = node[0]
    if kind == "col":
        return f"(wrapped 32 c{node[1]})"
    if kind == "const":
        return f"(wrapped 32 {z(node[1])})"
    if kind in ARITH:
        return wrap_op(kind, value_ref(index, node[1]), value_ref(index, node[2]))
    if kind == "if":
        return f"(cond {pred_of(node[1])} {spec_ref(index, node[2])} {spec_ref(index, node[3])})"
    raise ValueError(node)


def named_specs(expr) -> str:
    order, index = dag_nodes(expr)
    lines = []
    for node in order:
        name = f"e_{index[id(node)]}"
        lines.append(f"unfoldable pub {name} : ℤ → ℤ → ℤ → ℤ → ℤ")
        lines.append(f"{name} c0 c1 c2 c3 = {spec_body(index, node)}")
        lines.append("")
    return "\n".join(lines)


def rust_helpers(expr) -> str:
    order, index = dag_nodes(expr)
    blocks = []
    for node in order:
        i = index[id(node)]
        kind = node[0]
        if kind == "col":
            body = f"c{node[1]}"
        elif kind == "const":
            body = f"{node[1]}i32" if node[1] >= 0 else f"({node[1]}i32)"
        elif kind in ARITH:
            op = RUST_OP[kind]
            body = f"{rust_atom(index, node[1])}.{op}({rust_atom(index, node[2])})"
        elif kind == "if":
            op, col, imm = node[1]
            sign = ">" if op == "gt" else "<"
            imm_s = f"{imm}i32" if imm >= 0 else f"({imm}i32)"
            body = (
                f"(if (c{col} {sign} {imm_s}) {{ e_{index[id(node[2])]}(c0, c1, c2, c3) }} "
                f"else {{ e_{index[id(node[3])]}(c0, c1, c2, c3) }})"
            )
        else:
            raise ValueError(node)
        blocks.append(
            "#[total]\n#[never_panics]\n"
            f"fn e_{i}(c0: i32, c1: i32, c2: i32, c3: i32) -> i32\n"
            f"    ensures {{ result ≡ specs.e_{i} c0 c1 c2 c3 }}\n"
            "{\n"
            f"    {body}\n"
            "}\n"
        )
    return "\n".join(blocks)


def rust_dag(expr) -> str:
    order, index = dag_nodes(expr)
    lines = []
    for node in order:
        name = f"v{index[id(node)]}"
        kind = node[0]
        if kind == "col":
            body = f"c{node[1]}"
        elif kind == "const":
            body = f"{node[1]}i32" if node[1] >= 0 else f"({node[1]}i32)"
        elif kind in ARITH:
            body = f"{rust_atom(index, node[1])}.{RUST_OP[kind]}({rust_atom(index, node[2])})"
        elif kind == "if":
            op, col, imm = node[1]
            sign = ">" if op == "gt" else "<"
            imm_s = f"{imm}i32" if imm >= 0 else f"({imm}i32)"
            body = f"(if (c{col} {sign} {imm_s}) {{ v{index[id(node[2])]} }} else {{ v{index[id(node[3])]} }})"
        else:
            raise ValueError(node)
        lines.append(f"let {name} = {body};")
    lines.append(f"v{index[id(expr)]}")
    return "{\n        " + "\n        ".join(lines) + "\n    }"


def rust_atom(index: dict[int, int], node) -> str:
    if node[0] == "col":
        return f"c{node[1]}"
    if node[0] == "const":
        return f"{node[1]}i32" if node[1] >= 0 else f"({node[1]}i32)"
    return f"e_{index[id(node)]}(c0, c1, c2, c3)"


def q_ref(pieces: list[dict], n: int) -> str:
    return f"(q_{n} c0 c1 c2 c3)"


def q_result(pieces: list[dict], n: int) -> str:
    if pieces[n - 1]["kind"] in ("const", "load"):
        return f"(wrapped 32 {q_ref(pieces, n)})"
    return q_ref(pieces, n)


def q_body(pieces: list[dict], n: int) -> str:
    p = pieces[n - 1]
    if p["kind"] == "const":
        return z(p["signed"])
    if p["kind"] == "load":
        return f"c{p['col']}"
    if p["kind"] == "arith" and p["op"] in MINMAX:
        return f"(cond {p['pred']} {q_result(pieces, p['taken'])} {q_result(pieces, p['other'])})"
    if p["kind"] == "arith":
        sign = Z_OP[p["op"]]
        return f"(wrapped 32 ({q_ref(pieces, p['a'])} {sign} {q_ref(pieces, p['b'])}))"
    if p["kind"] == "blend":
        pred = pieces[p["mask"] - 1]["pred"]
        return f"(cond {pred} {q_result(pieces, p['setv'])} {q_result(pieces, p['clear'])})"
    if p["kind"] == "madd":
        pred = pieces[p["mask"] - 1]["pred"]
        sign = Z_OP[p["op"]]
        return f"(cond {pred} (wrapped 32 ({q_ref(pieces, p['a'])} {sign} {q_ref(pieces, p['b'])})) {q_result(pieces, p['clear'])})"
    raise ValueError(p)


def named_pieces(pieces: list[dict]) -> str:
    lines = []
    for n, p in enumerate(pieces, 1):
        if p["kind"] == "cmp":
            continue
        lines.append(f"unfoldable q_{n} : ℤ → ℤ → ℤ → ℤ → ℤ")
        lines.append(f"q_{n} c0 c1 c2 c3 = {q_body(pieces, n)}")
        lines.append("")
    return "\n".join(lines)


def mul_operand(pieces: list[dict], n: int) -> str:
    p = pieces[n - 1]
    if p["kind"] == "load":
        return f"(lane c{p['col']} (off + k))"
    if p["kind"] == "const":
        return z(p["signed"])
    return lane_ref(n)


def lane_ref(n: int) -> str:
    return f"(q_{n} (lane c0 (off + k)) (lane c1 (off + k)) (lane c2 (off + k)) (lane c3 (off + k)))"


class Lower:
    def __init__(self, resident: set[int] | None = None, allow_remat: bool = False) -> None:
        # Constants named in `resident` stay in zmm0 upward for the whole
        # kernel. Any other constant is reloaded through r9d at each use.
        self.resident = resident
        self.allow_remat = allow_remat
        # Fuse a select of a single-use add into a masked add, `vpaddd to{k}`.
        self.fuse = False
        self.fused: set[int] = set()
        self.remat_piece: dict[int, int] = {}
        self.consts: list[int] = []
        self.insns: list[str] = []
        self.pieces: list[dict] = []
        self.vec: dict[int, int] = {}
        self.mask: dict[int, int] = {}
        self.load_base = 0
        self.temps: set[int] = set()
        self.free_vec: list[int] = []
        self.free_mask = list(range(1, 8))
        # Identical operations denote one piece. A reused register stays live
        # so a later consumer does not read a register that was released.
        self.canon: dict[tuple, int] = {}
        self.holder: dict[int, int] = {}
        # A JSON tree gives every node its own identity. A caller may also
        # share one node. Lower each identity once and keep its register
        # until the last parent has used it.
        self.remaining: dict[int, int] = {}
        self.memo_vec: dict[int, int] = {}
        self.memo_mask: dict[int, int] = {}
        self.node_piece: dict[int, int] = {}

    def piece(self, **kwargs) -> int:
        self.pieces.append(kwargs)
        return len(self.pieces)

    def const_piece(self, value: int) -> int:
        if value in self.consts:
            return self.vec[self.consts.index(value)]
        return self.remat_piece[value]

    def const_reg(self, value: int) -> int:
        if value in self.consts:
            return self.consts.index(value)
        if value not in self.remat_piece:
            raise RuntimeError(f"constant {value} was not prepared")
        reg = self.alloc()
        self.insns.append(f"mov r9d (imm {u32(value)})")
        self.insns.append(f"vpbroadcastd zmm{reg} r9d")
        self.vec[reg] = self.remat_piece[value]
        self.on_remat(reg, self.remat_piece[value])
        return reg

    def on_remat(self, reg: int, piece: int) -> None:
        pass

    @classmethod
    def lower_expr(cls, expr, allow_remat: bool = False, fuse: bool = False):
        values = cls().consts_needed(expr)
        uses = cls.const_uses(expr)
        # Reloading constants costs less than recomputing evicted values, so
        # eviction is tried only once every resident set has failed.
        for evicts in dict.fromkeys((False, cls.evicts)):
            resident = set(values)
            order = sorted(values, key=lambda v: (uses.get(v, 0), -values.index(v)))
            while True:
                low = cls(resident=resident, allow_remat=allow_remat)
                low.fuse = fuse
                low.evicts = evicts
                try:
                    root = low.run(expr)
                    return low, root
                except RuntimeError:
                    if not allow_remat or not order:
                        if evicts == cls.evicts:
                            raise
                        break
                    resident = resident - {order.pop(0)}

    @staticmethod
    def const_uses(expr) -> dict[int, int]:
        uses: dict[int, int] = {}
        seen: set[int] = set()

        def walk(node) -> None:
            if id(node) in seen:
                return
            seen.add(id(node))
            kind = node[0]
            if kind == "const":
                uses[node[1]] = uses.get(node[1], 0) + 1
            elif kind in ARITH:
                walk(node[1])
                walk(node[2])
            elif kind == "if":
                imm = node[1][2]
                uses[imm] = uses.get(imm, 0) + 1
                walk(node[2])
                walk(node[3])

        walk(expr)
        return uses

    # Subclasses that hold registers outside the memos turn this off.
    evicts = True

    def evict(self, table: dict[int, int], memo: dict, free: list[int], regs) -> bool:
        if not self.evicts:
            return False
        # A register whose node is done but whose shape has later uses only
        # saves recomputing it. When registers run out, the later use recomputes.
        live = set(memo.values())
        for reg in regs:
            if reg in free or reg in live:
                continue
            piece = table.get(reg)
            if piece is None or self.holder.get(piece) != reg:
                continue
            self.holder[piece] = -1
            free.append(reg)
            free.sort()
            return True
        return False

    def alloc(self) -> int:
        if not self.free_vec and not self.evict(self.vec, self.memo_vec, self.free_vec, sorted(self.temps)):
            raise RuntimeError("vector registers exhausted")
        return self.free_vec.pop(0)

    def release(self, reg: int) -> None:
        if reg in self.temps and reg not in self.free_vec:
            piece = self.vec.get(reg)
            if piece is not None and self.holder.get(piece) == reg:
                self.holder[piece] = -1
            self.free_vec.append(reg)
            self.free_vec.sort()

    def reuse(self, key: tuple) -> int | None:
        piece = self.canon.get(key)
        if piece is None:
            return None
        reg = self.holder.get(piece, -1)
        if reg < 0:
            return None
        return reg

    def bind(self, key: tuple, reg: int, fields: dict, table: dict[int, int]) -> None:
        piece = self.canon.get(key)
        if piece is None:
            piece = self.piece(**fields)
            self.canon[key] = piece
        table[reg] = piece
        self.holder[piece] = reg

    def alloc_mask(self) -> int:
        if not self.free_mask and not self.evict(self.mask, self.memo_mask, self.free_mask, range(1, 8)):
            raise RuntimeError("mask registers exhausted")
        return self.free_mask.pop(0)

    def release_mask(self, mask: int) -> None:
        piece = self.mask.get(mask)
        if piece is not None and self.holder.get(piece) == mask:
            self.holder[piece] = -1
        if mask not in self.free_mask:
            self.free_mask.append(mask)
            self.free_mask.sort()

    @staticmethod
    def children(node) -> tuple:
        if node[0] in ARITH:
            return (node[1], node[2])
        if node[0] == "if":
            return (node[1], node[2], node[3])
        return ()

    def prepare(self, expr) -> None:
        self.count_uses([expr])

    def count_uses(self, roots) -> None:
        self.remaining = {}
        self.memo_vec = {}
        self.memo_mask = {}

        # Equal subtrees that are different objects share one register through
        # `reuse`, so the register lives until the last use of any of them.
        self.shape: dict[int, int] = {}
        self.shape_left: dict[int, int] = {}
        shapes: dict[tuple, int] = {}

        def shape(node) -> int:
            got = self.shape.get(id(node))
            if got is None:
                kids = self.children(node)
                parts = (node[0],) + tuple(shape(k) for k in kids) if kids else tuple(node)
                got = shapes.setdefault(parts, len(shapes))
                self.shape[id(node)] = got
            return got

        def walk(node) -> None:
            key = id(node)
            s = shape(node)
            self.shape_left[s] = self.shape_left.get(s, 0) + 1
            self.remaining[key] = self.remaining.get(key, 0) + 1
            if self.remaining[key] > 1:
                return
            for kid in self.children(node):
                walk(kid)

        for root in roots:
            walk(root)

    def used_once(self, node) -> bool:
        key = id(node)
        self.remaining[key] -= 1
        self.shape_left[self.shape[key]] -= 1
        if self.remaining[key] == 0:
            self.memo_vec.pop(key, None)
            self.memo_mask.pop(key, None)
        if node[0] == "const":
            # A reloaded constant has a register of its own for each node.
            return self.remaining[key] == 0
        return self.shape_left[self.shape[key]] == 0

    def consume_value(self, node, reg: int) -> None:
        if self.used_once(node):
            self.release(reg)

    def consume_mask(self, node, mask: int) -> None:
        if self.used_once(node):
            self.release_mask(mask)

    def lower_value(self, expr) -> int:
        cached = self.memo_vec.get(id(expr))
        if cached is not None:
            return cached
        kind = expr[0]
        if kind == "col":
            reg = self.load_base + expr[1]
            self.memo_vec[id(expr)] = reg
            self.node_piece[id(expr)] = self.vec[reg]
            return reg
        if kind == "const":
            reg = self.const_reg(expr[1])
            self.memo_vec[id(expr)] = reg
            self.node_piece[id(expr)] = self.vec[reg]
            return reg
        if kind in ARITH:
            left = self.lower_value(expr[1])
            right = self.lower_value(expr[2])
            key = (kind, self.vec[left], self.vec[right]) + ((expr[3],) if kind in MINMAX else ())
            reused = self.reuse(key)
            if reused is not None:
                self.consume_value(expr[1], left)
                self.consume_value(expr[2], right)
                self.memo_vec[id(expr)] = reused
                self.node_piece[id(expr)] = self.vec[reused]
                return reused
            # Release operands first so the destination can reuse a register
            # whose value is no longer live.
            self.consume_value(expr[1], left)
            self.consume_value(expr[2], right)
            dst = self.alloc()
            emitted = kind
            if MINMAX_INSN_WRONG and kind in MINMAX:
                emitted = "min" if kind == "max" else "max"
            op = INSN_OP[emitted]
            self.insns.append(f"{op} zmm{dst} zmm{left} zmm{right}")
            info = {"kind": "arith", "op": emitted, "a": self.vec[left], "b": self.vec[right]}
            if kind in MINMAX:
                cmp, t, _ = minmax_if(expr)
                info["pred"] = pred_of(cmp)
                info["taken"], info["other"] = (info["a"], info["b"]) if t is expr[1] else (info["b"], info["a"])
            self.bind(key, dst, info, self.vec)
            self.memo_vec[id(expr)] = dst
            self.node_piece[id(expr)] = self.vec[dst]
            return dst
        if kind == "if":
            fused = self.lower_fused(expr)
            if fused is not None:
                return fused
            # Compare operands stay live for the tile, so the mask is formed
            # immediately before the blend. Keeping every enclosing mask live
            # is what exhausts k1-k7 on a deep CASE.
            taken = self.lower_value(expr[2])
            other = self.lower_value(expr[3])
            mask = self.lower_pred(expr[1])
            key = ("blend", self.mask[mask], self.vec[taken], self.vec[other])
            reused = self.reuse(key)
            if reused is not None:
                self.consume_value(expr[2], taken)
                self.consume_value(expr[3], other)
                self.consume_mask(expr[1], mask)
                self.memo_vec[id(expr)] = reused
                self.node_piece[id(expr)] = self.vec[reused]
                return reused
            taken_piece = self.vec[taken]
            other_piece = self.vec[other]
            mask_piece = self.mask[mask]
            self.consume_value(expr[2], taken)
            self.consume_value(expr[3], other)
            self.consume_mask(expr[1], mask)
            dst = self.alloc()
            self.insns.append(f"vpblendmd zmm{dst} k{mask} zmm{other} zmm{taken}")
            self.bind(key, dst, {"kind": "blend", "mask": mask_piece, "setv": taken_piece, "clear": other_piece}, self.vec)
            self.memo_vec[id(expr)] = dst
            self.node_piece[id(expr)] = self.vec[dst]
            return dst
        raise ValueError(expr)

    def lower_fused(self, expr) -> int | None:
        taken = expr[2]
        if not self.fuse or taken[0] not in ("add", "sub") or self.remaining.get(id(taken)) != 1:
            return None
        if id(taken) in self.memo_vec:
            return None
        other = self.lower_value(expr[3])
        if other not in self.temps or self.shape_left[self.shape[id(expr[3])]] != 1:
            return None
        a = self.lower_value(taken[1])
        b = self.lower_value(taken[2])
        mask = self.lower_pred(expr[1])
        # An operand equal to another node can be the else branch's register,
        # which the masked add would overwrite. The blend then uses the memos.
        if other in (a, b):
            return None
        fields = {
            "kind": "madd",
            "op": taken[0],
            "mask": self.mask[mask],
            "a": self.vec[a],
            "b": self.vec[b],
            "clear": self.vec[other],
        }
        key = ("madd", fields["op"], fields["mask"], fields["a"], fields["b"], fields["clear"])
        self.consume_value(taken[1], a)
        self.consume_value(taken[2], b)
        self.consume_mask(expr[1], mask)
        self.used_once(taken)
        self.used_once(expr[3])
        old = self.vec[other]
        if self.holder.get(old) == other:
            self.holder[old] = -1
        op = "vpaddd_masked" if taken[0] == "add" else "vpsubd_masked"
        self.insns.append(f"{op} zmm{other} k{mask} zmm{a} zmm{b}")
        self.bind(key, other, fields, self.vec)
        self.fused.add(id(taken))
        self.memo_vec[id(expr)] = other
        self.node_piece[id(expr)] = self.vec[other]
        return other

    def lower_pred(self, cmp) -> int:
        cached = self.memo_mask.get(id(cmp))
        if cached is not None:
            return cached
        op, col, imm = cmp
        src = self.load_base + col
        cst_piece = self.const_piece(imm)
        left, right = (self.vec[src], cst_piece) if op == "gt" else (cst_piece, self.vec[src])
        key = ("cmp", left, right)
        reused = self.reuse(key)
        if reused is not None:
            self.memo_mask[id(cmp)] = reused
            self.node_piece[id(cmp)] = self.mask[reused]
            return reused
        cst = self.const_reg(imm)
        mask = self.alloc_mask()
        if op == "gt":
            self.insns.append(f"vpcmpgtd k{mask} zmm{src} zmm{cst}")
        else:
            self.insns.append(f"vpcmpgtd k{mask} zmm{cst} zmm{src}")
        self.release(cst)
        self.bind(key, mask, {"kind": "cmp", "left": left, "right": right, "pred": pred_of(cmp)}, self.mask)
        self.memo_mask[id(cmp)] = mask
        self.node_piece[id(cmp)] = self.mask[mask]
        return mask

    def run(self, expr) -> int:
        self.prepare(expr)
        needed = self.consts_needed(expr)
        for value in needed:
            if self.resident is None or value in self.resident:
                if len(self.consts) >= 28:
                    raise RuntimeError("constants leave no registers for the four column loads")
                self.consts.append(value)
            elif not self.allow_remat:
                raise RuntimeError(f"constant {value} is not resident")
        for i, value in enumerate(self.consts):
            self.piece(kind="const", imm=u32(value), signed=value)
            self.vec[i] = len(self.pieces)
        self.load_base = len(self.consts)
        for col in range(NCOL):
            self.piece(kind="load", col=col)
            self.vec[self.load_base + col] = len(self.pieces)
        for value in needed:
            if value not in self.consts:
                self.remat_piece[value] = self.piece(kind="const", imm=u32(value), signed=value)
        first_temp = self.load_base + NCOL
        if first_temp > 32:
            raise RuntimeError("constants and loads exhaust the vector registers")
        self.free_vec = list(range(first_temp, 32))
        self.temps = set(self.free_vec)
        dst = self.lower_value(expr)
        self.insns.append(f"vmovdqu32 (indexed rdi rax 4 0) zmm{dst}")
        self.consume_value(expr, dst)
        return self.vec[dst]

    def consts_needed(self, expr) -> list[int]:
        found: list[int] = []
        seen: set[int] = set()

        def walk(node) -> None:
            if id(node) in seen:
                return
            seen.add(id(node))
            kind = node[0]
            if kind == "const" and node[1] not in found:
                found.append(node[1])
            elif kind in ARITH:
                walk(node[1])
                walk(node[2])
            elif kind == "if":
                imm = node[1][2]
                if imm not in found:
                    found.append(imm)
                walk(node[2])
                walk(node[3])

        walk(expr)
        return found


def piece_expr(pieces: list[dict], n: int) -> str:
    p = pieces[n - 1]
    ref = lambda i: f"(m_{i} c0 c1 c2 c3 off)"
    if p["kind"] == "const":
        return f"(joined size32 16 λ _. {p['imm']})"
    if p["kind"] == "load":
        return f"(loaded size32 off 16 (bits_at c{p['col']}))"
    if p["kind"] == "arith":
        op = LANE_OP[p["op"]]
        return (
            f"(joined size32 16 λ j. on_integers {op} size32 "
            f"(machine_lane size32 j {ref(p['a'])}) (machine_lane size32 j {ref(p['b'])}))"
        )
    if p["kind"] == "cmp":
        return (
            f"(with_bits 16 λ j. is_in_order after true size32 "
            f"(machine_lane size32 j {ref(p['left'])}) (machine_lane size32 j {ref(p['right'])}))"
        )
    if p["kind"] == "blend":
        return (
            f"(joined size32 16 λ j. cond (has_bit {ref(p['mask'])} j) "
            f"(machine_lane size32 j {ref(p['setv'])}) (machine_lane size32 j {ref(p['clear'])}))"
        )
    if p["kind"] == "madd":
        op = LANE_OP[p["op"]]
        return (
            f"(joined size32 16 λ j. cond (has_bit {ref(p['mask'])} j) "
            f"(on_integers {op} size32 (machine_lane size32 j {ref(p['a'])}) (machine_lane size32 j {ref(p['b'])})) "
            f"(machine_lane size32 j {ref(p['clear'])}))"
        )
    raise ValueError(p)


def piece_spec(pieces: list[dict], n: int) -> str:
    p = pieces[n - 1]
    if p["kind"] == "const":
        return z(p["signed"])
    if p["kind"] == "load":
        return f"(lane c{p['col']} (off + k))"
    if p["kind"] == "arith":
        sign = Z_OP[p["op"]]
        return f"(wrapped 32 ({piece_spec(pieces, p['a'])} {sign} {piece_spec(pieces, p['b'])}))"
    if p["kind"] == "blend":
        return f"(cond {pred_lane(pieces[p['mask'] - 1]['pred'])} {piece_result(pieces, p['setv'])} {piece_result(pieces, p['clear'])})"
    raise ValueError(p)


def piece_result(pieces: list[dict], n: int) -> str:
    p = pieces[n - 1]
    if p["kind"] in ("const", "load"):
        return f"(wrapped 32 {piece_spec(pieces, n)})"
    return piece_spec(pieces, n)


def lane_call(pieces: list[dict], n: int) -> str:
    kind = pieces[n - 1]["kind"]
    extra = "" if kind in ("load", "const") else " v0 v1 v2 v3"
    return f"lane_m_{n} c0 c1 c2 c3 off k hk{extra}"


def helpers() -> str:
    start = BATCH_PROOF.index("get_or_of_some")
    end = BATCH_PROOF.index("wrapped_fits")
    head = BATCH_PROOF[: BATCH_PROOF.index("from Prim.Native.Nat use suc")]
    # Keep the import block, then the shared helpers through wrapped_fits and bool_cases.
    imports = BATCH_PROOF.split("get_or_of_some", 1)[0]
    imports = imports.replace("s2_row", "case_row").replace("s2_batch", "case_batch")
    imports = imports.replace(
        "from RattleGenerated.Prelude use Bool, ThisTarget, List, pos, ℤ, ◌+ℤ◌, ◌-ℤ◌",
        "from RattleGenerated.Prelude use Bool, ThisTarget, List, pos, ℤ, ◌+ℤ◌, ◌-ℤ◌, ⊤",
    )
    mid = BATCH_PROOF[start:end]
    tail_helpers = """
wrapped_fits : (x : ℤ) → IsValid (signed size32) (wrapped 32 x)
wrapped_fits x = grind

bool_cases : (b : Bool) → (b ≡ true) ⊎ (b ≡ false)
bool_cases true = inl refl
bool_cases false = inr refl
"""
    return imports + mid + tail_helpers


def machine_helpers() -> str:
    start = BATCH_PROOF.index("tab_rows :")
    mid = BATCH_PROOF.index("record BatchProgress")
    later = BATCH_PROOF.index("above_of_flag :")
    end = BATCH_PROOF.index("first_mask :")
    text = BATCH_PROOF[start:mid] + BATCH_PROOF[later:end]
    return text.replace("s2_row", "case_row")


def fits_block(expr) -> str:
    order, index = dag_nodes(expr)
    lines: list[str] = []
    for node in order:
        name = f"fits_{index[id(node)]}"
        spec = f"e_{index[id(node)]}"
        lines.append(f"{name} : (c0 c1 c2 c3 : ℤ) → IsValid (signed size32) ({spec} c0 c1 c2 c3)")
        lines.append(f"unfolding {spec}")
        if node[0] == "if":
            yes = f"fits_{index[id(node[2])]}"
            no = f"fits_{index[id(node[3])]}"
            lines.append(f"{name} c0 c1 c2 c3 =")
            lines.append(f"    elim (bool_cases {pred_of(node[1])}) [")
            lines.append(f"      inl hit ↦ rw hit ({yes} c0 c1 c2 c3)")
            lines.append(f"    | inr miss ↦ rw miss ({no} c0 c1 c2 c3)")
            lines.append("    ]")
        else:
            arg = spec_body(index, node)[len("(wrapped 32 ") : -1]
            lines.append(f"{name} c0 c1 c2 c3 = wrapped_fits ({arg})")
        lines.append("")
    return "\n".join(lines), f"fits_{index[id(expr)]}"


def dag_same(expr, low: Lower, pruned: Pruned | None = None) -> tuple[str, str]:
    if pruned is None:
        pruned = Pruned.identity(expr)
    pieces = low.pieces
    lines = [pruned.definitions()]
    names = pruned.names
    for node in pruned.impl_order:
        if id(node) in low.fused:
            continue
        name = names[id(node)]
        piece = low.node_piece[id(node)]
        result = q_result(pieces, piece)
        lines.append(f"node_eq_{name} : (c0 c1 c2 c3 : ℤ) → {name} c0 c1 c2 c3 ≡ {result}")
        unfolds = [name]
        if pieces[piece - 1]["kind"] not in ("cmp",):
            unfolds.append(f"q_{piece}")
        p = pieces[piece - 1]
        children = []
        if p["kind"] == "arith":
            children = [p["a"], p["b"]]
        elif p["kind"] == "blend":
            children = [p["setv"], p["clear"]]
        elif p["kind"] == "madd":
            children = [p["a"], p["b"], p["clear"]]
            unfolds.append(names[id(node[2])])
        for child in children:
            if pieces[child - 1]["kind"] in ("const", "load") and f"q_{child}" not in unfolds:
                unfolds.append(f"q_{child}")
        lines.append("unfolding " + " ".join(unfolds))
        if node[0] in ("col", "const"):
            lines.append(f"node_eq_{name} c0 c1 c2 c3 = refl")
        elif node[0] in ARITH:
            rewrites = []
            for child in (node[1], node[2]):
                if child[0] not in ("col", "const"):
                    rewrites.append(f"node_eq_{names[id(child)]} c0 c1 c2 c3")
            if rewrites:
                lines.append(f"node_eq_{name} c0 c1 c2 c3 = rw ({', '.join(dict.fromkeys(rewrites))}) refl")
            else:
                lines.append(f"node_eq_{name} c0 c1 c2 c3 = refl")
        elif p["kind"] == "madd":
            taken = node[2]
            rewrites = [f"node_eq_{names[id(node[3])]} c0 c1 c2 c3"]
            for child in (taken[1], taken[2]):
                if child[0] not in ("col", "const"):
                    rewrites.append(f"node_eq_{names[id(child)]} c0 c1 c2 c3")
            lines.append(f"node_eq_{name} c0 c1 c2 c3 = rw ({', '.join(dict.fromkeys(rewrites))}) refl")
        else:
            yes = f"node_eq_{names[id(node[2])]} c0 c1 c2 c3"
            no = f"node_eq_{names[id(node[3])]} c0 c1 c2 c3"
            lines.append(f"node_eq_{name} c0 c1 c2 c3 = rw ({', '.join(dict.fromkeys((yes, no)))}) refl")
        lines.append("")
    lines.append(pruned.emit())
    root = names[id(pruned.impl)]
    proof = f"sym (node_eq_{root} c0 c1 c2 c3)"
    if pruned.root_lemma is not None:
        proof += f" ∙ sym ({pruned.root_lemma[0]} c0 c1 c2 c3)"
    same = (
        "same_row : (c0 c1 c2 c3 : ℤ) → sched c0 c1 c2 c3 ≡ case_row c0 c1 c2 c3\n"
        "unfolding sched case_row\n"
        f"same_row c0 c1 c2 c3 = {proof}\n"
    )
    return "\n".join(lines), same


def leaves(expr) -> tuple[str, str]:
    rows: list[str] = []
    scheds: list[str] = []
    n = {"i": 0}

    def walk(node, hyps: list[str]) -> None:
        if node[0] != "if":
            n["i"] += 1
            i = n["i"]
            hyp_tys = "".join(f"\n    → {h} ≡ {val}" for h, val in hyps)
            args = " ".join(f"h{k}" for k in range(1, len(hyps) + 1))
            only = ", ".join(f"h{k}" for k in range(1, len(hyps) + 1))
            grind = f"grind only ({only})" if only else "grind"
            rows.append(f"row_leaf_{i} : (c0 c1 c2 c3 : ℤ){hyp_tys}\n    → case_row c0 c1 c2 c3 ≡ {spec_of(node)}")
            rows.append(f"row_leaf_{i} c0 c1 c2 c3 {args} = unfold case_row in {grind}")
            rows.append("")
            scheds.append(f"same_leaf_{i} : (c0 c1 c2 c3 : ℤ){hyp_tys}\n    → sched c0 c1 c2 c3 ≡ {spec_of(node)}")
            scheds.append(f"same_leaf_{i} c0 c1 c2 c3 {args} = unfold sched in {grind}")
            scheds.append("")
            return
        pred = pred_of(node[1])
        walk(node[2], hyps + [(pred, "true")])
        walk(node[3], hyps + [(pred, "false")])

    walk(expr, [])

    def split(node, hyps: list[str], indent: str) -> str:
        if node[0] != "if":
            split.i += 1
            args = " ".join(["c0", "c1", "c2", "c3"] + [f"h{k}" for k in range(1, len(hyps) + 1)])
            return f"(same_leaf_{split.i} {args} ∙ sym (row_leaf_{split.i} {args}))"
        pred = pred_of(node[1])
        yes = split(node[2], hyps + [(pred, "true")], indent + "  ")
        no = split(node[3], hyps + [(pred, "false")], indent + "  ")
        h = f"h{len(hyps) + 1}"
        return (
            f"(elim (bool_cases {pred}) [\n"
            f"{indent}  inl {h} ↦ {yes}\n"
            f"{indent}| inr {h} ↦ {no}\n"
            f"{indent}])"
        )

    split.i = 0
    same = (
        "same_row : (c0 c1 c2 c3 : ℤ) → sched c0 c1 c2 c3 ≡ case_row c0 c1 c2 c3\n"
        "unfolding case_row\n"
        "same_row c0 c1 c2 c3 =\n    "
        + split(expr, [], "    ")
        + "\n"
    )
    return "\n".join(rows + scheds), same


def minmax_lane(pieces: list[dict], i: int) -> list[str]:
    """`vpmaxsd` or `vpminsd` gives the select it replaced, in each lane. The proof splits on that
    select's comparison and on those of the `max` and `min` below it."""
    p = pieces[i - 1]
    chain, preds = [i], [p["pred"]]
    while (below := pieces[pieces[chain[-1] - 1]["a"] - 1])["kind"] == "arith" and below["op"] in MINMAX:
        chain.append(pieces[chain[-1] - 1]["a"])
        if pieces[chain[-1] - 1]["pred"] not in preds:
            preds.append(pieces[chain[-1] - 1]["pred"])
    out = [
        f"lane_m_{i} : (c0 c1 c2 c3 : List ℤ) (off k : ℕ) → k < 16",
        "    → IsValid (signed size32) (get_or c0 (off + k) (pos 0))",
        "    → IsValid (signed size32) (get_or c1 (off + k) (pos 0))",
        "    → IsValid (signed size32) (get_or c2 (off + k) (pos 0))",
        "    → IsValid (signed size32) (get_or c3 (off + k) (pos 0))",
        f"    → machine_lane size32 k (m_{i} c0 c1 c2 c3 off) ≡ modulo {lane_ref(i)} (2 ^ 32)",
    ]
    qs = sorted({f"q_{n}" for c in chain for n in (c, pieces[c - 1]["a"], pieces[c - 1]["b"])})
    out.append(f"unfolding m_{i} bits_at lane signed_less {' '.join(qs)}")
    out.append(f"lane_m_{i} c0 c1 c2 c3 off k hk v0 v1 v2 v3 =")
    calls = [lane_call(pieces, p["a"])]
    if p["b"] != p["a"]:
        calls.append(lane_call(pieces, p["b"]))
    out.append(f"    rw (lane-joined size32 k 16 _ hk, {', '.join(calls)}) (")

    def split(k: int, hs: list[str], pad: str) -> str:
        if k == len(preds):
            return f"grind_qf only (hk, v0, v1, v2, v3{''.join(', ' + h for h in hs)})"
        h = f"h{k}"
        lane = pred_lane(preds[k])
        inner = split(k + 1, hs + [h], pad + "    ")
        return (f"elim (bool_cases {lane}) [\n{pad}    inl {h} ↦ rw {h} ({inner})\n"
                f"{pad}  | inr {h} ↦ rw {h} ({inner})\n{pad}  ]")

    out.append("      " + split(0, [], "      ") + ")")
    return out


def machine_operand(pieces: list[dict], piece: int, raw_load: bool) -> str:
    p = pieces[piece - 1]
    if raw_load and p["kind"] == "load":
        return f"(loaded size32 off 16 (bits_at c{p['col']}))"
    off = "0" if p["kind"] == "const" else "off"
    return f"(m_{piece} c0 c1 c2 c3 {off})"


def bias(pieces: list[dict], piece: int, raw_load: bool) -> str:
    return (
        f"((machine_lane size32 k {machine_operand(pieces, piece, raw_load)} + 2 ^ (bits size32 - 1)) % 2 ^ bits size32)"
    )


def used_columns(expr) -> set[int]:
    found: set[int] = set()
    seen: set[int] = set()

    def walk(node) -> None:
        if id(node) in seen:
            return
        seen.add(id(node))
        kind = node[0]
        if kind == "col":
            found.add(node[1])
        elif kind in ARITH:
            walk(node[1])
            walk(node[2])
        elif kind == "if":
            found.add(node[1][1])
            walk(node[2])
            walk(node[3])

    walk(expr)
    return found


def emit_proofs(expr, low: Lower, root: int, pruned: Pruned | None = None) -> str:
    pieces = low.pieces
    out = [helpers()]
    order, index = dag_nodes(expr)
    names = ", ".join(f"e_{i}" for i in range(1, len(order) + 1))
    out[0] = out[0].replace(
        "from Rattle.kernel.specs use case_batch_post, case_row, lane, blocks",
        "from Rattle.kernel.specs use case_batch_post, case_row, lane, blocks, " + names,
    )
    goals = ", ".join(f"e_{index[id(node)]}-returns-goal" for node in order)
    out[0] = out[0].replace("case_row-returns-goal", "case_row-returns-goal, " + goals, 1)
    out.append("unfoldable bits_at : List ℤ → ℕ → ℕ")
    out.append("bits_at xs i = modulo (get_or xs i (pos 0)) (2 ^ 32)")
    out.append("")
    fits, fits_root = fits_block(expr)
    out.append(fits)
    for node in order:
        i = index[id(node)]
        out.append(f"pub e_{i}-returns {{𝓁}} : e_{i}-returns-goal {{𝓁}}")
        out.append(f"unfolding e_{i}")
        out.append(f"e_{i}-returns = λ way. grind default_tactic")
        out.append("")
    out.append("pub case_row-returns {𝓁} : case_row-returns-goal {𝓁}")
    out.append("unfolding case_row")
    out.append("case_row-returns = λ way. grind default_tactic")
    out.append("")
    scalar = BATCH_PROOF[BATCH_PROOF.index("pub s2_batch-loop-i-init") : BATCH_PROOF.index("unfoldable bits_at")]
    out.append(scalar.replace("s2_batch", "case_batch").replace("s2_row", "case_row"))
    out.append(named_pieces(pieces))
    for i in range(1, len(pieces) + 1):
        out.append(f"unfoldable m_{i} : List ℤ → List ℤ → List ℤ → List ℤ → ℕ → ℕ")
        out.append(f"m_{i} c0 c1 c2 c3 off = {piece_expr(pieces, i)}")
        out.append("")
    out.append("abbrev sched : ℤ → ℤ → ℤ → ℤ → ℤ")
    out.append(f"sched c0 c1 c2 c3 = {q_result(pieces, root)}")
    out.append("")
    for i, p in enumerate(pieces, 1):
        if p["kind"] == "const":
            out.append(f"lane_m_{i} : (c0 c1 c2 c3 : List ℤ) (off k : ℕ) → k < 16")
            out.append(f"    → machine_lane size32 k (m_{i} c0 c1 c2 c3 off) ≡ {p['imm']}")
            out.append(f"unfolding m_{i} bits_at lane")
            out.append(f"lane_m_{i} c0 c1 c2 c3 off k hk = rw (lane-joined size32 k 16 _ hk) grind_qf")
        elif p["kind"] == "load":
            out.append(f"lane_m_{i} : (c0 c1 c2 c3 : List ℤ) (off k : ℕ) → k < 16")
            out.append(f"    → machine_lane size32 k (m_{i} c0 c1 c2 c3 off) ≡ bits_at c{p['col']} (off + k)")
            out.append(f"unfolding m_{i} loaded machine_lane bits_at")
            out.append(f"lane_m_{i} c0 c1 c2 c3 off k hk = rw (lane-joined size32 k 16 _ hk) (grind_qf only (hk))")
        elif p["kind"] == "arith" and p["op"] in MINMAX:
            out.extend(minmax_lane(pieces, i))
        elif p["kind"] == "arith":
            out.append(f"lane_m_{i} : (c0 c1 c2 c3 : List ℤ) (off k : ℕ) → k < 16")
            out.append("    → IsValid (signed size32) (get_or c0 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c1 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c2 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c3 (off + k) (pos 0))")
            out.append(f"    → machine_lane size32 k (m_{i} c0 c1 c2 c3 off) ≡ modulo {lane_ref(i)} (2 ^ 32)")
            child_q = " ".join(sorted({f"q_{p['a']}", f"q_{p['b']}", f"q_{i}"}))
            out.append(f"unfolding m_{i} bits_at lane {child_q}")
            out.append(f"lane_m_{i} c0 c1 c2 c3 off k hk v0 v1 v2 v3 =")
            calls = [lane_call(pieces, p["a"])]
            if p["b"] != p["a"]:
                calls.append(lane_call(pieces, p["b"]))
            out.append(f"    rw (lane-joined size32 k 16 _ hk, {', '.join(calls)})")
            if p["op"] == "mul":
                terms = " ".join(mul_operand(pieces, x) for x in (p["a"], p["b"]))
                out.append(f"      (grind_qf only (hk, v0, v1, v2, v3, modulo-mul (2 ^ 32) (grind) {terms}))")
            else:
                out.append("      (grind_qf only (hk, v0, v1, v2, v3))")
        elif p["kind"] == "cmp":
            out.append(f"bit_m_{i} : (c0 c1 c2 c3 : List ℤ) (off k : ℕ) → k < 16")
            out.append("    → IsValid (signed size32) (get_or c0 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c1 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c2 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c3 (off + k) (pos 0))")
            out.append(f"    → has_bit (m_{i} c0 c1 c2 c3 off) k ≡ {pred_lane(p['pred'])}")
            out.append(f"unfolding m_{i} is_in_order precedes signed_less lane bits_at")
            out.append(f"bit_m_{i} c0 c1 c2 c3 off k hk v0 v1 v2 v3 =")
            out.append(
                f"    rw (has_bit-with_bits 16 _ k hk, {lane_call(pieces, p['left'])}, {lane_call(pieces, p['right'])})"
            )
            out.append("      (grind_qf only (hk, v0, v1, v2, v3))")
        elif p["kind"] == "blend":
            out.append(f"lane_m_{i} : (c0 c1 c2 c3 : List ℤ) (off k : ℕ) → k < 16")
            out.append("    → IsValid (signed size32) (get_or c0 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c1 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c2 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c3 (off + k) (pos 0))")
            out.append(f"    → machine_lane size32 k (m_{i} c0 c1 c2 c3 off) ≡ modulo {lane_ref(i)} (2 ^ 32)")
            child_q = " ".join(sorted({f"q_{p['setv']}", f"q_{p['clear']}", f"q_{i}"}))
            out.append(f"unfolding m_{i} bits_at lane {child_q}")
            out.append(f"lane_m_{i} c0 c1 c2 c3 off k hk v0 v1 v2 v3 =")
            out.append(f"    rw (lane-joined size32 k 16 _ hk, bit_m_{p['mask']} c0 c1 c2 c3 off k hk v0 v1 v2 v3)")
            out.append(f"      (elim (bool_cases {pred_lane(pieces[p['mask'] - 1]['pred'])}) [")
            out.append(f"        inl hit ↦ rw (hit, {lane_call(pieces, p['setv'])}) grind_qf")
            out.append(f"      | inr miss ↦ rw (miss, {lane_call(pieces, p['clear'])}) grind_qf")
            out.append("      ])")
        elif p["kind"] == "madd":
            out.append(f"lane_m_{i} : (c0 c1 c2 c3 : List ℤ) (off k : ℕ) → k < 16")
            out.append("    → IsValid (signed size32) (get_or c0 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c1 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c2 (off + k) (pos 0))")
            out.append("    → IsValid (signed size32) (get_or c3 (off + k) (pos 0))")
            out.append(f"    → machine_lane size32 k (m_{i} c0 c1 c2 c3 off) ≡ modulo {lane_ref(i)} (2 ^ 32)")
            child_q = " ".join(sorted({f"q_{p['a']}", f"q_{p['b']}", f"q_{p['clear']}", f"q_{i}"}))
            out.append(f"unfolding m_{i} bits_at lane {child_q}")
            out.append(f"lane_m_{i} c0 c1 c2 c3 off k hk v0 v1 v2 v3 =")
            out.append(f"    rw (lane-joined size32 k 16 _ hk, bit_m_{p['mask']} c0 c1 c2 c3 off k hk v0 v1 v2 v3)")
            out.append(f"      (elim (bool_cases {pred_lane(pieces[p['mask'] - 1]['pred'])}) [")
            calls = [lane_call(pieces, p["a"])]
            if p["b"] != p["a"]:
                calls.append(lane_call(pieces, p["b"]))
            out.append(f"        inl hit ↦ rw (hit, {', '.join(calls)}) (grind_qf only (hk, v0, v1, v2, v3))")
            out.append(f"      | inr miss ↦ rw (miss, {lane_call(pieces, p['clear'])}) grind_qf")
            out.append("      ])")
        out.append("")
    leaf_text, same = dag_same(expr, low, pruned)
    out.append(leaf_text)
    out.append(machine_helpers())
    # first compare, if any
    cmps = [i for i, p in enumerate(pieces, 1) if p["kind"] == "cmp"]
    rewrites = []
    if cmps:
        first = cmps[0]
        p = pieces[first - 1]
        out.append(f"first_mask : (c0 c1 c2 c3 : List ℤ) (off : ℕ)")
        out.append(
            "    → with_bits (lane_count bits512 size32)"
            f" (λ k. is_le (compare (suc {bias(pieces, p['right'], True)}) {bias(pieces, p['left'], True)}))"
        )
        out.append(f"      ≡ m_{first} c0 c1 c2 c3 off")
        unfolds = " ".join(
            [f"m_{first}", f"m_{p['left']}", f"m_{p['right']}", "lane_count", "byte_count", "bytes", "bits", "with_bits", "is_in_order", "machine_lane", "loaded", "bits_at", "precedes", "signed_less"]
        )
        out.append(f"unfolding {unfolds}")
        out.append("first_mask c0 c1 c2 c3 off = refl")
        out.append("")
    for i, p in enumerate(pieces, 1):
        if p["kind"] == "load":
            out.append(f"load_m_{i} : (c0 c1 c2 c3 : List ℤ) (off : ℕ) → loaded size32 off 16 (bits_at c{p['col']}) ≡ m_{i} c0 c1 c2 c3 off")
            out.append(f"unfolding m_{i}")
            out.append(f"load_m_{i} c0 c1 c2 c3 off = refl")
            out.append("")
            if p["col"] in used_columns(pruned.impl if pruned is not None else expr):
                rewrites.append(f"load_m_{i} c0 c1 c2 c3 i")
    for i, p in enumerate(pieces, 1):
        if p["kind"] != "cmp":
            continue
        out.append(f"mask_m_{i} : (c0 c1 c2 c3 : List ℤ) (off : ℕ)")
        out.append(
            "    → with_bits (lane_count bits512 size32)"
            f" (λ k. is_le (compare (suc {bias(pieces, p['right'], False)}) {bias(pieces, p['left'], False)})) ≡ m_{i} c0 c1 c2 c3 off"
        )
        out.append(
            f"unfolding m_{i} m_{p['left']} m_{p['right']} lane_count byte_count bytes bits with_bits is_in_order precedes signed_less machine_lane"
        )
        out.append(f"mask_m_{i} c0 c1 c2 c3 off = refl")
        out.append("")
        rewrites.append(f"mask_m_{i} c0 c1 c2 c3 i")
    for i, p in enumerate(pieces, 1):
        if p["kind"] == "arith":
            op = LANE_OP[p["op"]]
            a_off = "0" if pieces[p["a"] - 1]["kind"] == "const" else "off"
            b_off = "0" if pieces[p["b"] - 1]["kind"] == "const" else "off"
            unfold_c = "".join(f" m_{n}" for n in dict.fromkeys(p[r] for r in ("a", "b") if pieces[p[r] - 1]["kind"] == "const"))
            out.append(
                f"op_m_{i} : (c0 c1 c2 c3 : List ℤ) (off : ℕ) → joined size32 (lane_count bits512 size32) "
                f"(λ k. on_integers {op} size32 (machine_lane size32 k (m_{p['a']} c0 c1 c2 c3 {a_off})) "
                f"(machine_lane size32 k (m_{p['b']} c0 c1 c2 c3 {b_off}))) ≡ m_{i} c0 c1 c2 c3 off"
            )
            out.append(f"unfolding m_{i} lane_count byte_count bytes machine_lane on_integers{unfold_c}")
            out.append(f"op_m_{i} c0 c1 c2 c3 off = refl")
            out.append("")
            rewrites.append(f"op_m_{i} c0 c1 c2 c3 i")
        elif p["kind"] == "blend":
            offs = {r: ("0" if pieces[p[r] - 1]["kind"] == "const" else "off") for r in ("setv", "clear")}
            unfold_c = "".join(f" m_{n}" for n in dict.fromkeys(p[r] for r in ("setv", "clear") if pieces[p[r] - 1]["kind"] == "const"))
            out.append(
                f"op_m_{i} : (c0 c1 c2 c3 : List ℤ) (off : ℕ) → joined size32 (lane_count bits512 size32) "
                f"(λ k. cond (has_bit (m_{p['mask']} c0 c1 c2 c3 off) k) (machine_lane size32 k (m_{p['setv']} c0 c1 c2 c3 {offs['setv']})) "
                f"(machine_lane size32 k (m_{p['clear']} c0 c1 c2 c3 {offs['clear']}))) ≡ m_{i} c0 c1 c2 c3 off"
            )
            out.append(f"unfolding m_{i} lane_count byte_count bytes machine_lane has_bit{unfold_c}")
            out.append(f"op_m_{i} c0 c1 c2 c3 off = refl")
            out.append("")
            rewrites.append(f"op_m_{i} c0 c1 c2 c3 i")
        elif p["kind"] == "madd":
            op = LANE_OP[p["op"]]
            offs = {r: ("0" if pieces[p[r] - 1]["kind"] == "const" else "off") for r in ("a", "b", "clear")}
            unfold_c = "".join(f" m_{n}" for n in dict.fromkeys(p[r] for r in ("a", "b", "clear") if pieces[p[r] - 1]["kind"] == "const"))
            out.append(
                f"op_m_{i} : (c0 c1 c2 c3 : List ℤ) (off : ℕ) → joined size32 (lane_count bits512 size32) "
                f"(λ k. cond (has_bit (m_{p['mask']} c0 c1 c2 c3 off) k) "
                f"(on_integers {op} size32 (machine_lane size32 k (m_{p['a']} c0 c1 c2 c3 {offs['a']})) (machine_lane size32 k (m_{p['b']} c0 c1 c2 c3 {offs['b']}))) "
                f"(machine_lane size32 k (m_{p['clear']} c0 c1 c2 c3 {offs['clear']}))) ≡ m_{i} c0 c1 c2 c3 off"
            )
            out.append(f"unfolding m_{i} lane_count byte_count bytes machine_lane has_bit on_integers{unfold_c}")
            out.append(f"op_m_{i} c0 c1 c2 c3 off = refl")
            out.append("")
    out.append(same)
    impl = pruned.impl if pruned is not None else expr
    out.append(batch_tail(low, root, fits_root, rewrites, used_columns(impl)))
    text = with_mul("\n".join(out) + "\n", expr)
    used = [op for op in MINMAX if any(p["kind"] == "arith" and p["op"] == op for p in pieces)]
    if used:
        names = {"max": "greatest", "min": "least"}
        text = text.replace("on_integers, difference, sum,", "on_integers, difference, sum, " + ", ".join(names[op] for op in used) + ",", 1)
    if pruned is not None and (pruned.inner or pruned.alg_used):
        line = next(l for l in text.split("\n") if l.startswith("from RattleIntegers.Proofs.Modulo use "))
        names = line.split(" use ", 1)[1].split(", ")
        names += [n for n in pruned.modulo_names() if n not in names]
        new = "from RattleIntegers.Proofs.Modulo use " + ", ".join(names)
        if pruned.alg_used:
            new += "\nfrom native.Nat use add-mod-mod, mod-add-mod, mod-eq_of_lt, mod-mul-mod, mul-mod-mod"
        text = text.replace(line, new, 1)
    return text


def scalar_sched(pieces: list[dict], n: int) -> str:
    p = pieces[n - 1]
    if p["kind"] == "const":
        return z(p["signed"])
    if p["kind"] == "load":
        return f"c{p['col']}"
    if p["kind"] == "arith":
        sign = Z_OP[p["op"]]
        return f"(wrapped 32 ({scalar_sched(pieces, p['a'])} {sign} {scalar_sched(pieces, p['b'])}))"
    if p["kind"] == "blend":
        pred = pieces[p["mask"] - 1]["pred"]
        return f"(cond {pred} {scalar_result(pieces, p['setv'])} {scalar_result(pieces, p['clear'])})"
    raise ValueError(p)


def scalar_result(pieces: list[dict], n: int) -> str:
    if pieces[n - 1]["kind"] in ("const", "load"):
        return f"(wrapped 32 {scalar_sched(pieces, n)})"
    return scalar_sched(pieces, n)


def pred_lane(pred: str) -> str:
    return re.sub(r"\bc(\d+)\b", r"(lane c\1 (off + k))", pred)


def batch_tail(low: Lower, root: int, fits_root: str, rewrites: list[str], columns: set[int]) -> str:
    nconst = len(low.consts)
    const_fields = "\n".join(
        f"      × (s.vector {i} ≡ m_{i} c0 c1 c2 c3 0)" if i else f"      (s.vector {i} ≡ m_{i} c0 c1 c2 c3 0)"
        for i in range(1, nconst + 1)
    )
    # fix first line
    lines = []
    for i in range(1, nconst + 1):
        prefix = "      " if i == 1 else "      × "
        lines.append(f"{prefix}(s.vector {i - 1} ≡ m_{i} c0 c1 c2 c3 0)")
    const_fields = "\n".join(lines)
    if nconst == 0:
        const_fields = "      ⊤"
        const_rw = ""
        bind = "let constants_ready = now.constants in"
        unfold_consts = "tt"
    elif nconst == 1:
        const_rw = "z0"
        bind = "let z0 = now.constants in"
        unfold_consts = "(unfold m_1 joined in refl)"
    else:
        names = ", ".join(f"z{i}" for i in range(nconst))
        const_rw = ", ".join(f"z{i}" for i in range(nconst))
        bind = f"let ({names}) = now.constants in"
        unfold_consts = ",\n                  ".join(f"(unfold m_{i} joined in refl)" for i in range(1, nconst + 1))
    rw = ", ".join(rewrites)
    same_value_rw = f"rw ({rw}) refl" if rw else "refl"
    root_kind = low.pieces[root - 1]["kind"]
    if root_kind == "load":
        col = low.pieces[root - 1]["col"]
        root_lane = f"lane_m_{root} c0 c1 c2 c3 i k hk"
        root_bridge = (
            f"∙ bits_are_wrapped c{col} (i + k) "
            f"v{col}"
        )
    elif root_kind == "const":
        root_lane = f"lane_m_{root} c0 c1 c2 c3 i k hk"
        imm = low.pieces[root - 1]["imm"]
        signed = low.pieces[root - 1]["signed"]
        root_bridge = f"∙ const_root_bits"
    else:
        root_lane = f"lane_m_{root} c0 c1 c2 c3 i k hk v0 v1 v2 v3"
        root_bridge = ""
    has_name = {0: "has_c0", 1: "has_c1", **{col: f"has_c{col}s" for col in range(2, NCOL)}}
    load_rw = ", ".join(
        f"same_loaded i (c {col + 1}) c{col} now.{has_name[col]}" for col in range(NCOL) if col in columns
    )
    # One rw of every constant searches the whole tile term once per constant.
    # Groups of five keep that search inside the checker's default budget.
    rewrite_groups: list[str] = []
    if nconst:
        names = [f"z{i}" for i in range(nconst)]
        for start in range(0, nconst, 5):
            rewrite_groups.append(", ".join(names[start : start + 5]))
    if load_rw:
        rewrite_groups.append(load_rw)
    if rewrite_groups:
        tile_rewrite_open = "\n                              ".join(
            f"rw ({group}) (" for group in rewrite_groups
        )
        tile_rewrite_close = ")" * len(rewrite_groups)
    else:
        tile_rewrite_open = ""
        tile_rewrite_close = ""
    text = f"""
record BatchProgress (entry : Entry) (i : ℕ) (s : Registers) (c : Contents)
    (c0 c1 c2 c3 : List ℤ) (n : ℕ) : Type 0 where
  kept : saved s ≡ saved (registers_at entry)
  registers :
      (s.general rdi ≡ entry.general rdi)
      × (s.general rdx ≡ entry.general rdx)
      × (s.general r8 ≡ entry.general r8)
      × (s.general rsi ≡ n)
      × (s.general rax ≡ i)
      × (i ≤ n)
      × (i % 16 ≡ 0)
  has_c2 : s.general r10 ≡ c 6 0
  has_c3 : s.general r11 ≡ c 6 2
  stack_c2 : c 6 0 ≡ element (on_stack entry 0) entry.memory 0
  stack_c3 : c 6 2 ≡ element (on_stack entry 0) entry.memory 2
  constants :
{const_fields}
  has_c0 : (j : ℕ) → c 1 j ≡ bits_at c0 j
  has_c1 : (j : ℕ) → c 2 j ≡ bits_at c1 j
  has_c2s : (j : ℕ) → c 3 j ≡ bits_at c2 j
  has_c3s : (j : ℕ) → c 4 j ≡ bits_at c3 j
  filled : (j : ℕ) → j < i → c 0 j ≡ bits_at (tab_rows n λ t. case_row (lane c0 t) (lane c1 t) (lane c2 t) (lane c3 t)) j

bits_are_wrapped : (xs : List ℤ) (t : ℕ)
    → IsValid (signed size32) (get_or xs t (pos 0))
    → bits_at xs t ≡ modulo (wrapped 32 (lane xs t)) (2 ^ 32)
unfolding bits_at lane
bits_are_wrapped xs t valid = grind

const_root_bits : {low.pieces[root - 1]['imm'] if low.pieces[root - 1]['kind'] == 'const' else 0} ≡ modulo (wrapped 32 {z(low.pieces[root - 1]['signed']) if low.pieces[root - 1]['kind'] == 'const' else '(pos 0)'}) (2 ^ 32)
const_root_bits = grind

fresh_lane :
    (c0 c1 c2 c3 : List ℤ) (n i j k : ℕ) (answer : List ℤ) (value : ℕ) (elements : ℕ → ℕ)
    → k ≡ j - i
    → k < 16
    → i ≤ j
    → j < i + 16
    → i + k < n
    → answer ≡ tab_rows n (λ t. case_row (lane c0 t) (lane c1 t) (lane c2 t) (lane c3 t))
    → IsValid (signed size32) (get_or c0 (i + k) (pos 0))
    → IsValid (signed size32) (get_or c1 (i + k) (pos 0))
    → IsValid (signed size32) (get_or c2 (i + k) (pos 0))
    → IsValid (signed size32) (get_or c3 (i + k) (pos 0))
    → value ≡ m_{root} c0 c1 c2 c3 i
    → machine_lane size32 (j - i) value ≡ bits_at answer j
unfolding machine_lane m_{root} joined with_bits has_bit bits_at tab_rows
fresh_lane c0 c1 c2 c3 n i j k answer value elements same_k hk low high in_n answer_is v0 v1 v2 v3 same_value =
    let j_in : j < n = omega (in_n, same_k, low) in
    let same_j : i + k ≡ j = omega (same_k, low) in
    rw same_value (
      rw (sym same_k) ({root_lane})
      {root_bridge}
      ∙ ap (λ e. modulo e (2 ^ 32))
          (same_row (lane c0 (i + k)) (lane c1 (i + k)) (lane c2 (i + k)) (lane c3 (i + k)))
      ∙ ap (λ t. modulo (case_row (lane c0 t) (lane c1 t) (lane c2 t) (lane c3 t)) (2 ^ 32)) same_j
      ∙ ap (λ e. modulo e (2 ^ 32))
          (sym (get_or_tab_rows n (λ t. case_row (lane c0 t) (lane c1 t) (lane c2 t) (lane c3 t)) j j_in))
      ∙ ap (λ xs. modulo (get_or xs j (pos 0)) (2 ^ 32)) (sym answer_is))

by_batch_blocks {{𝓁}} :
    (entry : Entry)
    (out c0 c1 c2 c3 : List ℤ)
    (n : ℕ)
    (answer : List ℤ)
    (valid_c0 : (j : ℕ) → j < n → IsValid (signed size32) (get_or c0 j (pos 0)))
    (valid_c1 : (j : ℕ) → j < n → IsValid (signed size32) (get_or c1 j (pos 0)))
    (valid_c2 : (j : ℕ) → j < n → IsValid (signed size32) (get_or c2 j (pos 0)))
    (valid_c3 : (j : ℕ) → j < n → IsValid (signed size32) (get_or c3 j (pos 0)))
    (same_len : n % 16 ≡ 0)
    (length_out : length out ≡ n)
    (length_c0 : length c0 ≡ n)
    (length_c1 : length c1 ≡ n)
    (length_c2 : length c2 ≡ n)
    (length_c3 : length c3 ≡ n)
    (length_answer : length answer ≡ n)
    (answer_is : answer ≡ tab_rows n λ t. case_row (lane c0 t) (lane c1 t) (lane c2 t) (lane c3 t))
    (known : IsEntry entry
      (passed
        (unique_slice (signed size32) out
          ∷ shared_slice (signed size32) c0
          ∷ shared_slice (signed size32) c1
          ∷ shared_slice (signed size32) c2
          ∷ shared_slice (signed size32) c3
          ∷ [])
        (answer, tt)))
    (left i : ℕ) (s : Registers) (c : Contents)
    → n < i + left
    → BatchProgress entry i s c c0 c1 c2 c3 n
    → From (job (assembly.case_batch-body {{𝓁}}).code
        (passed
          (unique_slice (signed size32) out
            ∷ shared_slice (signed size32) c0
            ∷ shared_slice (signed size32) c1
            ∷ shared_slice (signed size32) c2
            ∷ shared_slice (signed size32) c3
            ∷ [])
          (answer, tt))
        none entry) blocks s c
unfolding bits_at tab_rows stored
by_batch_blocks entry out c0 c1 c2 c3 n answer valid_c0 valid_c1 valid_c2 valid_c3 same_len length_out length_c0 length_c1 length_c2 length_c3 length_answer answer_is known zero i s c enough now =
    absurd (omega (now.registers, enough))
by_batch_blocks entry out c0 c1 c2 c3 n answer valid_c0 valid_c1 valid_c2 valid_c3 same_len length_out length_c0 length_c1 length_c2 length_c3 length_answer answer_is known (suc left) i s c enough now =
    run
      (λ taken.
        run (now.kept, tt,
          (λ j hj.
            let past : n < i + 16 = above_of_flag (i + 16) n (grind (taken, now.registers, known.are_words)) in
            let (same_rdi, same_rdx, same_r8, same_rsi, same_rax, below, aligned) = now.registers in
            let done : i ≡ n = past_block i n below aligned same_len past in
            let stored = now.filled j (omega (hj, done, count_i32 (length out), length_out)) in
            let same_length : length answer ≡ length out =
                length_answer ∙ sym length_out in
            subst (λ m. c 0 j ≡ number_at (array (signed size32) m) answer j) same_length
              (subst (λ xs. c 0 j ≡ bits_at xs j) (sym answer_is) stored
                ∙ sym (number_i32 answer j)), tt)),
      λ more.
        within 1 i (grind (known.are_words, known.passes, now.registers, more)) (
          within 2 i (grind (known.are_words, known.passes, now.registers, now.has_c2, more)) (
            within 3 i (grind (known.are_words, known.passes, now.registers, now.has_c2, now.stack_c2, more, length_c2)) (
              within 4 i (grind (known.are_words, known.passes, now.registers, now.has_c3, now.stack_c3, more, length_c3)) (
                within 0 i (grind (known.are_words, known.passes, now.registers, more)) (
                  (by_batch_blocks entry out c0 c1 c2 c3 n answer valid_c0 valid_c1 valid_c2 valid_c3 same_len length_out length_c0 length_c1 length_c2 length_c3 length_answer answer_is known
                    left (i + 16) _ _ (grind (enough, more, now.registers)) (record {{
                      kept = now.kept;
                      registers = grind (now.registers, more, same_len, known.are_words);
                      has_c2 = now.has_c2;
                      has_c3 = now.has_c3;
                      stack_c2 = now.stack_c2;
                      stack_c3 = now.stack_c3;
                      constants = now.constants;
                      has_c0 = now.has_c0;
                      has_c1 = now.has_c1;
                      has_c2s = now.has_c2s;
                      has_c3s = now.has_c3s;
                      filled = λ j hj.
                        let previous : j < i ⊎ i ≤ j = omega in
                        elim previous [
                          | inl earlier ↦
                              stored_keeps i j _ (c 0) earlier ∙ now.filled j earlier
                          | inr fresh ↦
                              let k = j - i in
                              let room : i + 16 ≤ n =
                                  at_most_of_flag (i + 16) n (grind (more, now.registers, known.are_words)) in
                              let hk : k < 16 = omega (hj, fresh, room, count_i32 (length out), length_out) in
                              let in_n : i + k < n = omega (hk, room) in
                              {bind}
                              {tile_rewrite_open}
                                (let same_value : _ ≡ m_{root} c0 c1 c2 c3 i =
                                    {same_value_rw} in
                                  hit_lane i j (byte_count bits512 / bytes size32) _ _ (c 0)
                                    tile_width fresh (rw tile_width (omega (hk, fresh))) refl
                                  ∙ fresh_lane c0 c1 c2 c3 n i j k answer _ (c 0)
                                      refl hk fresh (omega (hk, fresh)) in_n answer_is
                                      (valid_c0 (i + k) in_n)
                                      (valid_c1 (i + k) in_n)
                                      (valid_c2 (i + k) in_n)
                                      (valid_c3 (i + k) in_n)
                                      same_value
                                  ∙ ap (λ xs. bits_at xs j) answer_is){tile_rewrite_close}
                        ];
                    }}))))))))

pub case_batch-asm-by_hand {{𝓁}} : assembly.case_batch {{𝓁}}
unfolding case_batch_post case_row joined machine_lane with_bits
    has_bit is_in_order is_negative lane_count on_integers
    set_vector set_mask set_general low_part wrap loaded bits_at lane
case_batch-asm-by_hand _ out c0 c1 c2 c3 valid same =
    let n = length out.old in
    let wanted : ℕ → ℤ = λ k. case_row (lane c0.now k) (lane c1.now k) (lane c2.now k) (lane c3.now k) in
    let answer = tab_rows n wanted in
    record {{
      result = tt;
      left = (answer, tt);
      is_valid = (tt, ((length_tab_rows n wanted,
          λ i hi. rw (get_or_tab_rows n wanted i hi) ({fits_root} (lane c0.now i) (lane c1.now i) (lane c2.now i) (lane c3.now i))), tt));
      is_allowed = λ k hk.
          let hk_n : k < n = omega (hk, length_tab_rows n wanted) in
          rw (get_or_tab_rows n wanted k hk_n) refl;
      is_only = λ _ others fit each.
          let same_len : length others.0 ≡ n = fit.1.0.0 in
          let same_list = same_rows n others.0 answer same_len (length_tab_rows n wanted)
              (λ k hk.
                let hk_out : k < length out.old = omega (hk, same_len) in
                let hk_n : k < n = omega hk in
                each k (omega (hk, same_len)) ∙ sym (rw (get_or_tab_rows n wanted k hk_n) refl)) in
          (refl, λ i. (same_list i, tt));
      computes = begin omega λ entry known.
        within 6 0 (grind known.passes) (
          within 6 2 (grind known.passes) (
            let (len0, len1, len2, len3, aligned) = same in
            by_batch_blocks {{𝓁}} entry out.old c0.now c1.now c2.now c3.now (length out.old) answer
              (λ j hj. valid.1.0.1 j (grind (hj, same)))
              (λ j hj. valid.1.1.0.1 j (grind (hj, same)))
              (λ j hj. valid.1.1.1.0.1 j (grind (hj, same)))
              (λ j hj. valid.1.1.1.1.0.1 j (grind (hj, same)))
              aligned
              refl
              (grind (len0, len1, len2, len3))
              (grind (len0, len1, len2, len3))
              (grind (len0, len1, len2, len3))
              (grind (len0, len1, len2, len3))
              (length_tab_rows (length out.old) wanted)
              refl
              known
              (suc (length out.old)) 0 _ _ (grind known.passes) (record {{
                kept = refl;
                registers = grind (known.passes, same);
                has_c2 = refl;
                has_c3 = refl;
                stack_c2 = grind (known.holds 6 0);
                stack_c3 = grind (known.holds 6 2);
                constants = (
                  {unfold_consts});
                has_c0 = λ _. refl;
                has_c1 = λ _. refl;
                has_c2s = λ _. refl;
                has_c3s = λ _. refl;
                filled = λ j hj. absurd (omega hj);
              }})));
    }}
"""
    return text


def emit_specs(expr) -> str:
    return with_mul(_emit_specs(expr), expr)


def _emit_specs(expr) -> str:
    return f"""from Prim.Native.Nat use ℕ, ◌<◌
from RattleGenerated.Prelude use Bool, List, ℤ, pos, ◌+ℤ◌, ◌-ℤ◌, ◌≡◌
from Rattle.core.specs.Numbers.Int use wrapped
from RattleIntegers.Integer use ltb_ℤ, neg_ℤ
from std.Bool use cond
from native.List use get_or, length

abbrev pub lane : List ℤ → ℕ → ℤ
lane xs k = get_or xs k (pos 0)

{named_specs(expr)}abbrev pub case_row : ℤ → ℤ → ℤ → ℤ → ℤ
case_row c0 c1 c2 c3 = e_{dag_nodes(expr)[1][id(expr)]} c0 c1 c2 c3

abbrev pub blocks : ℕ
blocks = 0

abbrev pub finish : ℕ
finish = 1

unfoldable pub case_batch_post : (c0 c1 c2 c3 out : List ℤ) → Type 0
case_batch_post c0 c1 c2 c3 out =
    (k : ℕ) → k < length out → lane out k ≡ case_row (lane c0 k) (lane c1 k) (lane c2 k) (lane c3 k)
"""


def emit_invariants() -> str:
    return """from RattleGenerated.Prelude use ThisTarget
mod invariants ⦃this_target : ThisTarget⦄ where

from Rattle.kernel.crate.given use main-given, case_batch-given
from Prim.Native.Nat use ◌≤◌, ◌-◌, ◌<◌
from Rattle.kernel.specs use lane, case_row
from native.List use length
from std.Path use ◌≡◌

abbrev pub case_batch {𝓁} : case_batch-given {𝓁, _}
case_batch = record {
  loop-i = λ now.
    (now.i ≤ length now.args.out.old)
    × ((k : _) → k < now.i →
        lane now.out.old k ≡ case_row (lane now.args.c0.now k) (lane now.args.c1.now k) (lane now.args.c2.now k) (lane now.args.c3.now k));
  loop-i-measure = λ now. length now.out - now.i;
}

abbrev pub main {𝓁} : main-given {𝓁, _}
main = record {
  loop-i = λ now.
    (now.i ≤ 64)
    × (length now.c0 ≡ 64)
    × (length now.c1 ≡ 64)
    × (length now.c2 ≡ 64)
    × (length now.c3 ≡ 64);
  loop-i-2 = λ now. now.i ≤ 64;
}
"""


def emit_main(expr, low: Lower) -> str:
    names = [
        "at", "eax", "imm", "machine_code", "mov", "r8", "r10", "r11", "rcx", "rdi", "rdx", "ret",
        "rsi", "rsp", "rax", "cmp", "ja", "jmp", "lea", "label", "vmovdqu32", "vpaddd", "vpblendmd",
        "vpbroadcastd", "vpcmpgtd", "vpsubd", "vzeroupper", "indexed",
    ]
    if low.remat_piece:
        names.append("r9d")
    if NCOL > 4:
        names.append("r9")
    if any(insn.startswith("vpmulld ") for insn in low.insns):
        names.append("vpmulld")
    for op in ("vpmaxsd", "vpminsd"):
        if any(insn.startswith(op + " ") for insn in low.insns):
            names.append(op)
    for op in ("vpaddd_masked", "vpsubd_masked"):
        if any(insn.startswith(op + " ") for insn in low.insns):
            names.append(op)
    names += [f"k{i}" for i in range(1, 8)]
    names += [f"zmm{i}" for i in range(0, 32)]
    broadcasts = []
    for i, value in enumerate(low.consts):
        broadcasts.append(f"            mov eax (imm {u32(value)}),")
        broadcasts.append(f"            vpbroadcastd zmm{i} eax,")
    loads = []
    for col in range(NCOL):
        if col < 4:
            ptr = ("rdx", "r8", "r10", "r11")[col]
        else:
            # Columns past the fourth are on the stack. Their address passes through r9.
            loads.append(f"            mov r9 (at rsp {8 + 16 * (col - 2)}),")
            ptr = "r9"
        loads.append(f"            vmovdqu32 zmm{low.load_base + col} (indexed {ptr} rax 4 0),")
    loads = "\n".join(loads)
    body = "\n".join("            " + insn + "," for insn in low.insns)
    return f"""#![dialect(Rust)]
#![targets("x86_64-linux")]

ghost {{ from Rattle.kernel.specs use blocks, finish }};
ghost {{ from RattleAssembly.Mnemonics use {", ".join(names)} }};
ghost {{ from native.List use get_or, length }};
ghost {{ from Prim.Native.Nat use ℕ }};
ghost {{ from std.Path use ◌≡◌ }};

{rust_helpers(expr)}
#[total]
#[never_panics]
fn case_row(c0: i32, c1: i32, c2: i32, c3: i32) -> i32
    ensures {{ result ≡ specs.case_row c0 c1 c2 c3 }}
{{
    e_{dag_nodes(expr)[1][id(expr)]}(c0, c1, c2, c3)
}}

#[total]
#[never_panics]
asm fn case_batch(out: &mut [i32], c0: &[i32], c1: &[i32], c2: &[i32], c3: &[i32])
    requires {{
        (length out.old ≡ length c0.now)
        × (length c0.now ≡ length c1.now)
        × (length c1.now ≡ length c2.now)
        × (length c2.now ≡ length c3.now)
        × (length out.old % 16 ≡ 0)
    }}
    ensures {{ specs.case_batch_post c0.now c1.now c2.now c3.now out.new }}
    for "x86-64-v4+vbmi2+vnni+vpopcntdq" {{
        machine_code [
            mov r10 (at rsp 8),
            mov r11 (at rsp 24),
{chr(10).join(broadcasts)}
            mov rax (imm 0),
            label blocks,
            lea rcx (at rax 16),
            cmp rcx rsi,
            ja finish,
{loads}
{body}
            mov rax rcx,
            jmp blocks,
            label finish,
            vzeroupper,
            ret
        ]
    }}
{{
    let n = out.len();
    let mut i = 0;
    while i < n {{
        out[i] = case_row(c0[i], c1[i], c2[i], c3[i]);
        i = i + 1;
    }}
}}

fn main() -> u8 {{
    let mut c0 = vec![0i32; 64];
    let mut c1 = vec![0i32; 64];
    let mut c2 = vec![0i32; 64];
    let mut c3 = vec![0i32; 64];
    let mut out = vec![0i32; 64];
    let mut state: u32 = 7;
    let mut i = 0usize;
    while i < 64 {{
        state = state.wrapping_mul(1664525).wrapping_add(1013904223);
        c0[i] = state as i32;
        state = state.wrapping_mul(1664525).wrapping_add(1013904223);
        c1[i] = state as i32;
        state = state.wrapping_mul(1664525).wrapping_add(1013904223);
        c2[i] = state as i32;
        state = state.wrapping_mul(1664525).wrapping_add(1013904223);
        c3[i] = state as i32;
        i = i + 1;
    }}
    case_batch(out.as_mut_slice(), c0.as_slice(), c1.as_slice(), c2.as_slice(), c3.as_slice());
    i = 0;
    while i < 64 {{
        if out[i] != case_row(c0[i], c1[i], c2[i], c3[i]) {{
            return 1;
        }}
        i = i + 1;
    }}
    0
}}
"""


EXPRESSIONS = {
    # Development expression. Used while repairing the generator.
    "d1": ("if", ("gt", 0, 2), ("add", ("col", 2), ("const", 3)), ("if", ("lt", 1, 5), ("sub", ("col", 3), ("const", 4)), ("add", ("col", 0), ("const", 1)))),
    # Second development expression: column-to-column arithmetic, which d1 does not use.
    "d2": ("if", ("gt", 2, 1), ("sub", ("col", 0), ("col", 1)), ("add", ("col", 2), ("col", 3))),
    # Held until the generator is frozen. Different comparison columns and arithmetic shape.
    "u1": ("if", ("lt", 1, -3), ("sub", ("col", 0), ("col", 2)), ("if", ("gt", 3, 9), ("add", ("col", 1), ("const", 7)), ("add", ("col", 2), ("col", 3)))),
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?", choices=sorted(EXPRESSIONS))
    parser.add_argument("--expr", type=Path, help="JSON expression tree to compile")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.expr is not None:
        import json
        expr = json.loads(args.expr.read_text())
    elif args.name is not None:
        expr = EXPRESSIONS[args.name]
    else:
        raise SystemExit("provide a named expression or --expr")
    low = Lower()
    root = low.run(expr)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "main.rt").write_text(emit_main(expr, low))
    (args.out / "specs.antt").write_text(emit_specs(expr))
    (args.out / "invariants.antt").write_text(emit_invariants())
    (args.out / "proofs.antt").write_text(emit_proofs(expr, low, root))
    label = args.name or args.expr.name
    print(f"emitted {label} pieces={len(low.pieces)} root={root} insns={len(low.insns)} consts={len(low.consts)} loads={low.load_base}")


if __name__ == "__main__":
    main()
