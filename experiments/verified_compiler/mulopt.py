#!/usr/bin/env python3
"""Rewrite an expression to need fewer multiplications, by identities of the ring of integers mod 2^32.

Every rewrite holds for wrapping 32-bit arithmetic: the generator proves each changed region
against the unchanged specification (`Pruned`, tag `alg`). The rewrites:

- a common factor of both branches leaves a select: `if p (A·X) (B·X)` → `(if p A B)·X`;
- a common term of both branches leaves it too: `if p (X + A) (X + B)` → `X + if p A B`;
- a common factor of terms of a sum: `A·X + B·X` → `(A + B)·X`;
- a constant multiplies a sum with one variable term: `(x ± T)·M` → `x·M ± T·M`;
- constants in a sum or product are combined;
- small multipliers become adds: `x·2` → `x + x`, `x·3` → `(x + x) + x`, `x·4` → `(x + x) + (x + x)`;
- a select against zero leaves a constant factor out, `if p (A·K) 0` → `(if p A 0)·K`, when the
  select that is left is one of the forms below;
- tiers: `if x > T then x − T else 0` → `max(x, T) − T`, and `if x < T then T − x else 0` → `T − min(x, T)`;
- a column against its threshold: `if x > T then T else x` → `min(x, T)` and the like, and a clamp
  `if x > H then H else max(x, L)` → `min(max(x, L), H)` when `L ≤ H`.

`max` and `min` nodes are `["max"|"min", a, b, form]`. Their operands are a column, a constant or
another such node. `form` names the comparison that the proof splits on, the specification's own:
"gt" compares `b < a`, "lt" compares `a < b`. Either way the value is the maximum or minimum, so the
machine's `vpmaxsd` and `vpminsd` compute it.

`optimize` returns a new tree, or the same object where nothing changes, and `cost` counts the
work of a tree with equal subtrees counted once, as the lowering shares them.
"""
from __future__ import annotations

ARITH = ("add", "sub", "mul")
MINMAX = ("max", "min")
MUL_COST, OP_COST, SELECT_COST, COMPARE_COST = 4, 1, 1, 1


def signed(v: int) -> int:
    return (v + 2 ** 31) % 2 ** 32 - 2 ** 31


def key(n, memo=None):
    if memo is None:
        memo = {}
    k = memo.get(id(n))
    if k is not None:
        return k
    if n[0] in ("col", "const"):
        k = (n[0], n[1])
    elif n[0] in MINMAX:
        k = (n[0], key(n[1], memo), key(n[2], memo), n[3])
    elif n[0] in ARITH:
        k = (n[0], key(n[1], memo), key(n[2], memo))
    else:
        k = ("if", tuple(n[1]), key(n[2], memo), key(n[3], memo))
    memo[id(n)] = k
    return k


def cost(n) -> int:
    seen: set = set()
    preds: set = set()
    memo: dict = {}
    total = 0

    def walk(x) -> None:
        nonlocal total
        k = key(x, memo)
        if k in seen:
            return
        seen.add(k)
        if x[0] in ARITH + MINMAX:
            total += MUL_COST if x[0] == "mul" else OP_COST
            walk(x[1])
            walk(x[2])
        elif x[0] == "if":
            total += SELECT_COST
            preds.add(tuple(x[1]))
            walk(x[2])
            walk(x[3])

    walk(n)
    return total + COMPARE_COST * len(preds)


def muls(n) -> int:
    seen: set = set()
    memo: dict = {}

    def walk(x) -> int:
        k = key(x, memo)
        if k in seen or x[0] in ("col", "const"):
            return 0
        seen.add(k)
        own = 1 if x[0] == "mul" else 0
        kids = (x[1], x[2]) if x[0] in ARITH + MINMAX else (x[2], x[3])
        return own + sum(walk(c) for c in kids)

    return walk(n)


def has_mul(n) -> bool:
    if n[0] == "mul":
        return True
    if n[0] in ARITH:
        return has_mul(n[1]) or has_mul(n[2])
    if n[0] == "if":
        return has_mul(n[2]) or has_mul(n[3])
    return False


# ---------------------------------------------------------------- products and sums


def factors(n) -> list:
    if n[0] == "mul":
        return factors(n[1]) + factors(n[2])
    return [n]


def terms(n, sign: int = 1) -> list:
    if n[0] == "add":
        return terms(n[1], sign) + terms(n[2], sign)
    if n[0] == "sub":
        return terms(n[1], sign) + terms(n[2], -sign)
    return [(sign, n)]


def mk_mul(fs: list):
    k = 1
    rest = []
    for f in fs:
        if f[0] == "const":
            k = signed(k * f[1])
        else:
            rest.append(f)
    if k == 0:
        return ["const", 0]
    if not rest:
        return ["const", k]
    out = rest[0]
    for f in rest[1:]:
        out = ["mul", out, f]
    if k != 1:
        out = ["mul", out, ["const", k]]
    return out


def mk_sum(ts: list):
    k = 0
    rest = []
    for s, t in ts:
        if t[0] == "const":
            k = signed(k + s * t[1])
        else:
            rest.append((s, t))
    if not rest:
        return ["const", k]
    pos = [t for s, t in rest if s > 0]
    neg = [t for s, t in rest if s < 0]
    out = pos[0] if pos else ["sub", ["const", 0], neg.pop(0)]
    for t in pos[1:]:
        out = ["add", out, t]
    for t in neg:
        out = ["sub", out, t]
    if k > 0:
        out = ["add", out, ["const", k]]
    elif k < 0:
        out = ["sub", out, ["const", -k]] if k != -2 ** 31 else ["add", out, ["const", k]]
    return out


def remove(items: list, gone: list) -> list:
    """`items` without one occurrence of each key in `gone`."""
    memo: dict = {}
    left = [key(g, memo) for g in gone]
    out = []
    for it in items:
        k = key(it, memo)
        if k in left:
            left.remove(k)
        else:
            out.append(it)
    return out


def common(a: list, b: list) -> list:
    memo: dict = {}
    kb = [key(x, memo) for x in b]
    out = []
    for x in a:
        k = key(x, memo)
        if x[0] != "const" and k in kb:
            kb.remove(k)
            out.append(x)
    return out


# ---------------------------------------------------------------- rewriting


def small_multiple(x, m: int):
    if m == 2:
        return ["add", x, x]
    if m == 3:
        return ["add", ["add", x, x], x]
    if m == 4:
        d = ["add", x, x]
        return ["add", d, d]
    return None


def opt_mul(n):
    fs = factors(n)
    consts = [f for f in fs if f[0] == "const"]
    rest = [f for f in fs if f[0] != "const"]
    m = 1
    for c in consts:
        m = signed(m * c[1])
    if len(rest) == 1 and rest[0][0] in ("add", "sub") and m not in (0, 1):
        ts = terms(rest[0])
        var = [(s, t) for s, t in ts if t[0] != "const"]
        if len(var) == 1 and len(ts) > 1:
            s, t = var[0]
            k = sum(s2 * t2[1] for s2, t2 in ts if t2[0] == "const")
            return opt_sum(mk_sum([(s, opt_mul(mk_mul([t, ["const", m]]))), (1, ["const", signed(k * m)])]))
    return mk_mul(fs)


def opt_sum(n):
    ts = terms(n)
    changed = True
    while changed:
        changed = False
        var = [(s, t) for s, t in ts if t[0] != "const"]
        # A non-constant factor shared by two or more terms.
        best = None
        for i, (_, t) in enumerate(var):
            for f in factors(t):
                if f[0] == "const":
                    continue
                users = [j for j, (_, u) in enumerate(var) if common(factors(u), [f])]
                if len(users) >= 2 and (best is None or len(users) > len(best[1])):
                    best = (f, users)
        if best is None:
            break
        f, users = best
        inner = [(var[j][0], opt_mul(mk_mul(remove(factors(var[j][1]), [f])))) for j in users]
        merged = (1, opt_mul(mk_mul([opt_sum(mk_sum(inner)), f])))
        ts = [var[j] for j in range(len(var)) if j not in users] + [merged] + [(s, t) for s, t in ts if t[0] == "const"]
        changed = True
    return mk_sum(ts)


def is_const(n, v=None) -> bool:
    return n[0] == "const" and (v is None or n[1] == v)


def against(p, t, f):
    """A `max`/`min` form of `if p t f`, for a column against its threshold, or None."""
    op, col, imm = p
    x, k = ["col", col], ["const", imm]
    memo: dict = {}
    same = lambda a, b: key(a, memo) == key(b, memo)
    is_x = lambda n: same(n, x)
    is_k = lambda n: is_const(n, imm)
    if op == "gt":
        if is_k(t) and is_x(f):
            return ["min", x, k, "gt"]
        if is_x(t) and is_k(f):
            return ["max", x, k, "gt"]
        if is_k(t) and f[0] == "max" and is_x(f[1]) and is_const(f[2]) and f[2][1] <= imm:
            return ["min", f, k, "gt"]
        if is_const(f, 0) and linear_in(t, x) == -imm:
            return ["sub", ["max", x, k, "gt"], k]
    else:
        if is_k(t) and is_x(f):
            return ["max", x, k, "lt"]
        if is_x(t) and is_k(f):
            return ["min", x, k, "lt"]
        if is_k(t) and f[0] == "min" and is_x(f[1]) and is_const(f[2]) and f[2][1] >= imm:
            return ["max", f, k, "lt"]
        if is_const(f, 0) and linear_in(t, x, sign=-1) == imm:
            return ["sub", k, ["min", x, k, "lt"]]
    return None


def linear_in(t, x, sign: int = 1):
    """K when `t` is `sign·x + K` exactly, else None."""
    if t[0] not in ("add", "sub"):
        return None
    ts = terms(t)
    memo: dict = {}
    var = [(s, u) for s, u in ts if u[0] != "const"]
    if len(var) != 1 or var[0][0] != sign or key(var[0][1], memo) != key(x, memo):
        return None
    return sum(s * u[1] for s, u in ts if u[0] == "const")


def select(p, t, f):
    memo: dict = {}
    if key(t, memo) == key(f, memo):
        return t
    mm = against(p, t, f)
    if mm is not None:
        return mm
    ft, ff = factors(t), factors(f)
    shared = common(ft, ff)
    if shared:
        rt, rf = opt_mul(mk_mul(remove(ft, shared))), opt_mul(mk_mul(remove(ff, shared)))
        return opt_mul(mk_mul([select(p, rt, rf)] + shared))
    tt, tf = terms(t), terms(f)
    if len(tt) > 1 or len(tf) > 1:
        kt = [(s, key(x, memo)) for s, x in tf]
        same = []
        for s, x in tt:
            if x[0] != "const" and (s, key(x, memo)) in kt:
                kt.remove((s, key(x, memo)))
                same.append((s, x))
        if same:
            def without(ts):
                out, left = [], [(s, key(x, memo)) for s, x in same]
                for s, x in ts:
                    if (s, key(x, memo)) in left:
                        left.remove((s, key(x, memo)))
                    else:
                        out.append((s, x))
                return out
            return opt_sum(mk_sum(same + [(1, select(p, mk_sum(without(tt)), mk_sum(without(tf))))]))
    return ["if", p, t, f]


def rewrite_minmax(n, factor: bool = False):
    """The `max`/`min` forms first, bottom-up on the tree as written; with `factor`, also a
    constant factor of a select against zero, so that a tier `(x − T)·M` is still seen whole."""
    if n[0] in ("col", "const") or n[0] in MINMAX:
        return n
    if n[0] == "if":
        t, f = rewrite_minmax(n[2], factor), rewrite_minmax(n[3], factor)
        mm = against(n[1], t, f)
        if mm is not None:
            return mm
        if factor:
            for side, other in ((t, f), (f, t)):
                if is_const(other, 0) and side[0] == "mul":
                    fs = factors(side)
                    ks = [g for g in fs if g[0] == "const"]
                    rest = [g for g in fs if g[0] != "const"]
                    if ks and rest:
                        inner = mk_mul(rest)
                        sel = ["if", n[1], inner, other] if side is t else ["if", n[1], other, inner]
                        mm = against(n[1], sel[2], sel[3])
                        if mm is not None:
                            return mk_mul([mm] + ks)
        return ["if", n[1], t, f]
    return [n[0], rewrite_minmax(n[1], factor), rewrite_minmax(n[2], factor)]


def has_if(n) -> bool:
    if n[0] == "if":
        return True
    if n[0] in ARITH:
        return has_if(n[1]) or has_if(n[2])
    return False


def rewrite(n):
    if n[0] in ("col", "const") or n[0] in MINMAX:
        return n
    if n[0] == "if":
        return select(n[1], rewrite(n[2]), rewrite(n[3]))
    a, b = rewrite(n[1]), rewrite(n[2])
    m = [n[0], a, b]
    if n[0] == "mul":
        return opt_mul(m)
    return opt_sum(m)


def reuse(new, old):
    """`new` with every subtree that equals one of `old`'s replaced by that object."""
    memo: dict = {}
    pool: dict = {}

    def index(x) -> None:
        pool.setdefault(key(x, memo), x)
        if x[0] in ARITH + MINMAX:
            index(x[1]); index(x[2])
        elif x[0] == "if":
            index(x[2]); index(x[3])

    index(old)
    built: dict = {}

    def walk(x):
        k = key(x, memo)
        if k in pool:
            return pool[k]
        if k in built:
            return built[k]
        if x[0] in MINMAX:
            y = [x[0], walk(x[1]), walk(x[2]), x[3]]
        elif x[0] in ARITH:
            y = [x[0], walk(x[1]), walk(x[2])]
        elif x[0] == "if":
            y = ["if", x[1], walk(x[2]), walk(x[3])]
        else:
            y = x
        built[k] = y
        return y

    return walk(new)


def strength(n):
    """Small multipliers as adds, after factoring has seen the products."""
    if n[0] in ("col", "const"):
        return n
    if n[0] == "if":
        return ["if", n[1], strength(n[2]), strength(n[3])]
    if n[0] in MINMAX:
        return n
    a, b = strength(n[1]), strength(n[2])
    if n[0] == "mul":
        fs = factors(["mul", a, b])
        m = 1
        for f in fs:
            if f[0] == "const":
                m = signed(m * f[1])
        rest = [f for f in fs if f[0] != "const"]
        if rest and m in (2, 3, 4):
            return small_multiple(mk_mul(rest), m)
    return [n[0], a, b]


def optimize(n):
    """A cheaper equal tree, or `n` itself."""
    if has_mul(n):
        new = strength(rewrite(rewrite_minmax(n, factor=True)))
    elif has_if(n):
        new = rewrite_minmax(n)
    else:
        return n
    if muls(new) > muls(n) or cost(new) >= cost(n):
        return n
    return reuse(new, n)


def evaluate(n, row) -> int:
    k = n[0]
    if k == "col":
        return row[n[1]]
    if k == "const":
        return n[1]
    if k in MINMAX:
        a, b = evaluate(n[1], row), evaluate(n[2], row)
        return max(a, b) if k == "max" else min(a, b)
    if k in ARITH:
        a, b = evaluate(n[1], row), evaluate(n[2], row)
        return signed(a + b if k == "add" else a - b if k == "sub" else a * b)
    op, col, imm = n[1]
    hit = row[col] > imm if op == "gt" else row[col] < imm
    return evaluate(n[2] if hit else n[3], row)
