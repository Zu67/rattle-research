#!/usr/bin/env python3
"""gpr composer: the wide loop of ../lib/compose.py with NULL validity tracked in general registers.

usage: gpr.py CASE.json OUTDIR [--mutate NAME]
Exit 3 means the composer declined (for example, out of general registers); the caller falls back to wide.
Imports the frozen composer without editing it. The specification comes unchanged from emit_nullable.py.
"""
import argparse, json, re, sys
from pathlib import Path
from types import SimpleNamespace
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import compose as K0
from compose import N, F, R, Decline, gen, A, S, B, SB, L, LK, HYP, HA, CHUNK, validate, M, Mi, key, fact, fn, JP, JA, J, SL, VC4, consts_t, consts_v, STACK, carried, after

SHIFT = 64
SAVED = ["rbx", "rbp", "r12", "r13", "r14", "r15"]
POOL = ["r9", "rbx", "rbp", "r12", "r13", "r14"]
IDX = "r15"
SLOT0 = 128 - SHIFT // 8
def r32(r): return r + "d" if r[1].isdigit() else "e" + r[1:]
def r16(r): return r + "w" if r[1].isdigit() else r[1:]
SPACE = {**F.SPACE, **{o: F.M + "General." for o in "and or not andn sub".split()}}
def q(insn):
    toks = re.findall(r"\(|\)|\w+", insn)
    op, rest = toks[0], toks[1:]
    if op in ("label", "ret", "jmp", "ja"): return F.q(insn)
    out = []
    for t in rest:
        if t in "()" or t.isdigit(): out.append(t)
        elif t in ("at", "indexed", "word", "imm"): out.append(F.M + "Places." + t)
        else: out.append(F.M + "Registers." + t)
    return " ".join([SPACE[op] + op] + out)
def code(ins, tail="[]"): return "".join(q(x) + " ∷ " for x in ins) + tail
def voff(c): return F.voff(c) + SHIFT
def load_bits(t, c, j, k=None):
    return [f"mov {t} (at rsp {voff(c)})", f"movzx {r32(t)} (word (indexed {t} {IDX} 1 {2*j}))"] + ([f"kmovq k{k} {t}"] if k else [])
def gather(t, j): return [f"mov rcx {t}"] if j == 0 else [f"shl {t} {16*j}", "add rcx " + t]
def store(t, w, step, lab):
    sc = "r9" if t != "r9" or w == 64 else "rbx"
    reg = "rcx" if w == 64 else r16(t)
    return [f"mov {sc} (at rsp {F.OVOFF + SHIFT})", f"mov (indexed {sc} {IDX} 1 0) {reg}", f"lea rax (at rax {step})", f"lea {IDX} (at {IDX} {step // 8})", f"jmp {lab}"]
def prologue(): return ["mov r10 (at rsp 8)", "mov r11 (at rsp 24)", f"sub rsp (imm {SHIFT})"] + [f"mov (at rsp {8*k}) {r}" for k, r in enumerate(SAVED)] + [f"mov {IDX} (imm 0)"]
def epilogue(mut=None):
    return [f"mov {r} (at rsp {8*k})" if not (mut == "restore" and r == "rbx") else "mov r9 (at rsp 0)" for k, r in enumerate(SAVED)] + [f"add rsp (imm {SHIFT})", "vzeroupper", "ret"]

class C:
    def __init__(s, expr, mutate=None, pool=None):
        validate(expr)
        if expr[0] in ("col", "const"): raise Decline("bare leaf")
        N.NCOL = gen.NCOL = 4; N.SHIFT = 0
        s.expr, s.wide, s.mut = expr, True, mutate
        s.pool = list(pool or POOL)
        s.order, s.idx = gen.dag_nodes(expr)
        s.sval = N.Validity(expr)
        s.fused = {}
        s.plan()

    # ---------- lowering ----------
    def valid(s, n): return s.sval.memo[id(n)] is not None
    def plan(s):
        s.consts = []; s.cols = set(); s.vcols = set(); s.kcols = set(); s.uses = {}
        def K(v):
            v = F.u32(v)
            if v not in s.consts: s.consts.append(v)
        def scan(n):
            if n[0] == "const": K(n[1])
            elif n[0] == "col":
                s.cols.add(n[1]); s.vcols.add(n[1]); s.uses[n[1]] = s.uses.get(n[1], 0) + 1
            else:
                if n[0] == "if":
                    s.cols.add(n[1][1]); s.vcols.add(n[1][1]); s.kcols.add(n[1][1]); K(n[1][2])
                for k in R.kids(n): scan(k)
        scan(s.expr)
        s.cols, s.vcols, s.kcols = sorted(s.cols), sorted(s.vcols), sorted(s.kcols)
        s.defs = []; s.lemmas = []; s.steps = []; s.creg = {}
        for i, v in enumerate(s.consts):
            s.creg[v] = ("vector", i, f"kc{i}"); s.d(f"kc{i}", f"mconst {v}")
        nxt = len(s.consts); s.lreg = {}; s.mreg = {}; s.greg = {}
        for c in s.cols:
            s.lreg[c] = ("vector", nxt, f"ld{c}"); s.d(f"ld{c}", f"mload c{c} off"); nxt += 1
        for i, c in enumerate(s.kcols):
            s.mreg[c] = ("mask", i + 1, f"vm{c}"); s.d(f"vm{c}", f"mvmask v{c} off")
        s.fv = list(range(nxt, 32)); s.fm = list(range(len(s.kcols) + 1, 8))
        s.fg = list(s.pool); s.peak = 0; s.dirty = {}; s.bound = {}; s.gcol = {}; s.ng = 0; s.mutated = False; s.canon = {}; s.inner = {}
        for c in sorted(s.uses):
            r = s.galloc(f"gv{c}"); s.greg[c] = r; s.gcol[r[2]] = c
            s.d(r[2], f"mvmask v{c} off"); s.lim(r, f"(lt_in v{c} n off fit_v{c} length_v{c} room)")
        val, vld = s.low(s.expr)
        if vld is None:
            vld = s.galloc("gall")
            s.step(f"mov {r32(vld[1])} (imm 65535)", vld, [], "65535", lambda f: "(unfold gall in refl)")
            s.lim(vld, "lt_all")
        elif s.dirty.get(vld[2]):
            vld = s.reload(vld)
            s.gfree(vld); v = s.galloc("gcl", [vld])
            s.op1(f"and {v[1]} (imm 65535)", v, "gclear", vld); s.lim(v, f"(lt_clear {M(vld)})")
            i = s.idx[id(s.expr)]
            s.lem("qcl", f"has_bit {M(v)} k ≡ {s.V(s.expr)}", "gcl", f"g_clear {M(vld)} k {s.V(s.expr)} hk {s.Q(s.expr)}")
            vld = v
        s.final = vld
        s.val, s.vld = val, vld
    def lim(s, v, proof):
        s.bound[v[2]] = f"(lt_is _ {M(v)} (unfold {v[2]} in refl) {proof})"

    # ---------- general registers ----------
    # ---------- spilling column validity to unused mask registers ----------
    # Column validity words gv{c} are loaded once per tile and otherwise kept in a general register
    # until their last use. When no general register is free, a resident column validity word that is
    # not an operand of the instruction being emitted is copied with kmovq into a mask register that
    # the kernel does not otherwise use (k7, then k6), and its general register is reused. The next
    # use of that column copies it back with kmovq into a general register. Both moves preserve the
    # 64-bit value, so every lemma about the column word still names gv{c}.
    def spill_init(s):
        if hasattr(s, "loc"): return
        s.loc = {}          # definition name -> ("g", reg) or ("k", mask index)
        s.held = []         # resident general-register values, as tuples
        s.kspill = []       # mask registers available for spills, filled on first spill
        s.spills = 0
        s.protect = set()   # names that must not be spilled right now

    def cur(s, r):
        """Current location of a general-register value."""
        if r is None or r[0] != "general": return r
        s.spill_init()
        l = s.loc.get(r[2])
        if l is None: return r
        if l[0] == "g": return ("general", l[1], l[2] if len(l) > 2 else r[2])
        return r

    def galloc(s, name, prefer=()):
        s.spill_init()
        if not s.fg:
            s.spill_for(name)
        if not s.fg: raise Decline(f"general registers exhausted ({len(s.pool)} available)")
        prefer = [s.cur(p) for p in prefer]
        r = next((p[1] for p in prefer if p[1] in s.fg), s.fg[0])
        s.fg.remove(r); s.peak = max(s.peak, len(s.pool) - len(s.fg))
        t = ("general", r, name)
        s.loc[name] = ("g", r, name); s.held.append(t)
        return t

    def free_spill_mask(s):
        if not s.kspill and not getattr(s, "kspill_started", False):
            s.kspill_started = True
            used = set(s.mreg[c][1] for c in s.mreg)
            s.kspill = [k for k in (7, 6, 5) if k not in used]
        for k in s.kspill:
            # only a mask that holds no spill
            if all(not (l[0] == "k" and l[1] == k) for l in s.loc.values()):
                return k
        return None

    def spill_for(s, name):
        """Free one general register by spilling a resident column validity word."""
        cands = [h for h in s.held if h[2] in s.gcol and h[2] not in s.protect and s.loc.get(h[2], ("g",))[0] == "g"]
        if not cands: raise Decline(f"general registers exhausted ({len(s.pool)} available)")
        k = s.free_spill_mask()
        if k is None: raise Decline(f"general registers exhausted ({len(s.pool)} available)")
        v = cands[-1]
        reg = s.loc[v[2]][1]
        if s.mut == "spill_wrong_source" and not s.mutated:
            others = [h for h in s.held if h[2] not in s.gcol]
            if others:
                s.mutated = True; reg = s.loc[others[-1][2]][1]   # deliberately spill a computed validity instead of the column; the proof follows the wrong instruction
        sn = s.tmp("s")
        d = ("mask", k, sn)
        s.step(f"kmovq k{k} {reg}", d, [("general", reg, v[2])], s.C_(v),
               lambda f: f"eq1 gmov {f[1]} {M(v)} {M(d)} {f[0]} (unfold {sn} in refl)", lambda f: f"(gmov {f[0]})")
        s.canon[sn] = s.C_(v); s.inner[sn] = s.U_(v) + [sn]
        s.alias = getattr(s, "alias", {}); s.alias[sn] = v[2]
        s.loc[v[2]] = ("k", k, sn)
        s.held = [h for h in s.held if h[2] != v[2]]
        s.fg.insert(0, reg)
        s.spills += 1

    def reload(s, r):
        """If general value r is spilled, copy it back into a general register."""
        if r is None or r[0] != "general": return r
        s.spill_init()
        l = s.loc.get(r[2])
        if l is None or l[0] == "g": return s.cur(r)
        k, sn = l[1], l[2]
        s.protect.add(r[2])
        rn = s.tmp("r")
        d = s.galloc(rn)
        s.protect.discard(r[2])
        src = ("mask", k, sn)
        if s.mut == "spill_wrong_reload" and not s.mutated:
            s.mutated = True; k = 1   # deliberately reload from the condition mask k1; the proof follows the wrong instruction
        # the reload is defined as the spill copy, so its step proof only unfolds the reload
        s.canon[rn] = f"({s.C_(r)})"; s.inner[rn] = s.U_(r) + [sn, rn]
        s.step(f"kmovq {d[1]} k{k}", d, [src], M(src), lambda f: f"eq1 gmov {f[1]} {M(src)} {M(d)} {f[0]} (unfold {rn} in refl)", lambda f: "(gmov " + f[0] + ")")
        s.alias = getattr(s, "alias", {}); s.alias[rn] = r[2]
        if r[2] in s.bound: s.bound[rn] = f"(lt_is _ {M(d)} (unfold {rn} {sn} {r[2]} in refl) {s.bound[r[2]].split(' in refl) ', 1)[1]}"
        if r[2] in s.dirty: s.dirty[rn] = s.dirty[r[2]]
        s.loc[r[2]] = ("g", d[1], rn)
        s.home = getattr(s, "home", {}); s.home[rn] = r[2]
        return ("general", d[1], rn)

    def gfree(s, r):
        """Release one use; True when the register is now free."""
        if r is None: return False
        s.spill_init()
        c = s.gcol.get(getattr(s, "home", {}).get(r[2], r[2]))
        if c is not None:
            s.uses[c] -= 1
            if s.uses[c]: return False
        home = getattr(s, "home", {}).get(r[2], r[2])
        l = s.loc.get(home)
        if l is not None and l[0] == "k":
            s.loc.pop(home, None); return True
        reg = l[1] if l is not None else r[1]
        s.held = [h for h in s.held if h[2] != home]
        s.loc.pop(home, None)
        s.fg.insert(0, reg); return True
    def tmp(s, tag):
        s.ng += 1; return f"g{tag}{s.ng}"
    def C_(s, r): return s.canon.get(r[2], M(r))
    def U_(s, r): return s.inner.get(r[2], [])
    def gstep(s, insn, d, reads, body, inner, eq, g):
        """d is named; body is canonical. inner lists the named temporaries the body hides."""
        s.canon[d[2]] = f"({body})"; s.inner[d[2]] = inner + [d[2]]
        unf = " ".join(dict.fromkeys([d[2]] + inner))
        s.step(insn, d, reads, body, lambda f: eq(f, f"(unfold {unf} in refl)"), lambda f: "(" + " ".join([g] + f) + ")")
    def gcopy(s, d, a):
        a = s.reload(a)
        ins = f"kmovq {d[1]} k{a[1]}" if a[0] == "mask" else f"mov {d[1]} {a[1]}"
        s.gstep(ins, d, [a], s.C_(a), s.U_(a), lambda f, u: f"eq1 gmov {f[1]} {M(a)} {M(d)} {f[0]} {u}", "gmov")
    def g1(s, insn, d, g, a):
        a = s.reload(a)
        insn = f"{insn.split()[0]} {d[1]}" if insn.split()[0] == "not" else insn
        s.gstep(insn, d, [a], f"{g} {s.C_(a)}", s.U_(a), lambda f, u: f"eq1 {g} {f[1]} {M(a)} {M(d)} {f[0]} {u}", g)
    def g2(s, insn, d, g, a, b):
        a = s.reload(a); b = s.reload(b)
        parts = insn.split()
        if parts[0] == "andn":
            insn = f"andn {d[1]} {a[1]} {b[1]}"
        s.gstep(insn, d, [a, b], f"{g} {s.C_(a)} {s.C_(b)}", s.U_(a) + s.U_(b), lambda f, u: f"eq2 {g} {f[2]} {f[3]} {M(a)} {M(b)} {M(d)} {f[0]} {f[1]} {u}", g)
    def gop(s, op, d, a, b, swap=False):
        real = op
        if s.mut == "andor" and not s.mutated and d[2][0] == "w":
            real = "or" if op == "and" else "and"; s.mutated = True; op = real   # the proof follows the wrong instruction
        if not swap: return s.g2(f"{real} {d[1]} {b[1]}", d, "g" + op, a, b)
        s.gstep(f"{real} {d[1]} {a[1]}", d, [b, a], f"g{op} {s.C_(a)} {s.C_(b)}", s.U_(a) + s.U_(b),
                lambda f, u: f"eq_{op}r {f[2]} {f[3]} {M(b)} {M(a)} {M(d)} {f[0]} {f[1]} {u}", "g" + op)
    def gbin(s, op, name, a, b):
        """d = a op b, overwriting a dead operand when there is one. a may be a mask."""
        if a[0] == "mask":
            t = s.galloc(s.tmp("c")); s.gcopy(t, a); return s.gbin(op, name, t, b)
        a = s.reload(a); b = s.reload(b)
        s.protect = getattr(s, "protect", set()) | {a[2], b[2], getattr(s, "home", {}).get(a[2], a[2]), getattr(s, "home", {}).get(b[2], b[2])}
        da = s.gfree(a); db = s.gfree(b)
        if da:
            d = s.galloc(name, [a]); s.gop(op, d, a, b)
        elif db and a[0] == "general":
            d = s.galloc(name, [b])
            if a[1] == b[1]: s.gop(op, d, a, b)
            else: s.gop(op, d, a, b, True)
        else:
            t = s.galloc(s.tmp("c")); s.gcopy(t, a); s.gfree(t); d = s.galloc(name, [t]); s.gop(op, d, t, b)
        s.protect = set()
        if name[0] == "w": del s.canon[name]; del s.inner[name]
        return d

    def d(s, name, body): s.defs.append((name, body))
    def spill_masks(s):
        """Mask registers that currently hold a spilled validity word."""
        s.spill_init()
        return {l[1] for l in s.loc.values() if l[0] == "k"}
    def alloc(s, kind, name):
        pool = s.fv if kind == "vector" else s.fm
        if kind == "mask":
            held = s.spill_masks()
            i = next((j for j, k in enumerate(pool) if k not in held), None)
            if i is None: raise Decline("mask registers exhausted")
            return (kind, pool.pop(i), name)
        if not pool: raise Decline(f"{kind} registers exhausted")
        return (kind, pool.pop(0), name)
    def free(s, r):
        if r is None or r[2][:2] in ("kc", "ld", "vm", "sp"): return
        pool = s.fv if r[0] == "vector" else s.fm
        pool.append(r[1]); pool.sort()
    def K(s, v): return s.creg[F.u32(v)]
    def step(s, insn, dst, reads, body, eq, raw=lambda f: "65535"):
        s.d(dst[2], body); s.steps.append(dict(insn=insn, dst=dst, reads=reads, eq=eq, raw=raw))
    def op1(s, insn, dst, g, a):
        s.step(insn, dst, [a], f"{g} {M(a)}", lambda f: f"eq1 {g} {f[1]} {M(a)} {M(dst)} {f[0]} (unfold {dst[2]} in refl)", lambda f: f"({g} {f[0]})")
    def op2(s, insn, dst, g, a, b):
        s.step(insn, dst, [a, b], f"{g} {M(a)} {M(b)}", lambda f: f"eq2 {g} {f[2]} {f[3]} {M(a)} {M(b)} {M(dst)} {f[0]} {f[1]} (unfold {dst[2]} in refl)", lambda f: f"({g} {f[0]} {f[1]})")
    def opc(s, insn, dst, o, sg, a, b):
        s.step(insn, dst, [a, b], f"mcmp {o} {sg} {M(a)} {M(b)}", lambda f: f"eq_cmp {o} {sg} {f[2]} {f[3]} {M(a)} {M(b)} {M(dst)} {f[0]} {f[1]} (unfold {dst[2]} in refl)", lambda f: f"(mcmp {o} {sg} {f[0]} {f[1]})")
    def ops(s, dst, m, t, f_):
        s.step(F.select(dst[1], m[1], t[1], f_[1]), dst, [m, t, f_], f"msel {M(m)} {M(t)} {M(f_)}",
               lambda f: f"eq_sel {f[3]} {f[4]} {f[5]} {M(m)} {M(t)} {M(f_)} {M(dst)} {f[0]} {f[1]} {f[2]} (unfold {dst[2]} in refl)", lambda f: f"(msel {f[0]} {f[1]} {f[2]})")

    def E(s, n): return f"(e_{s.idx[id(n)]} {LK})"
    def V(s, n): return f"(ve_{s.idx[id(n)]} {LK})" if s.valid(n) else "true"
    def lem(s, name, concl, unf, proof):
        al_ = " ".join(n for n in getattr(s, "alias", {}) if n not in unf.split())
        s.lemmas.append(f"{name} : {B} (off k : ℕ) → k < 16 → off % 16 ≡ 0 → {HYP} → {concl}\nunfolding {unf} {al_ + " " if al_ else ""}bits_at\n{name} {A} {HA} =\n    {proof}\n")
    def P(s, n): return f"(p{s.idx[id(n)]} {A} {HA})"
    def Q(s, n): return f"(q{s.idx[id(n)]} {A} {HA})"

    def low(s, n):
        i = s.idx[id(n)]; kind = n[0]
        if kind == "col":
            c = n[1]; r = s.lreg[c]
            s.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {s.E(n)}", f"ld{c} e_{i}", f"b_wload c{c} off k hk")
            g = s.reload(s.greg[c])
            unf = f"gv{c}" if g[2] == f"gv{c}" else f"{g[2]} gv{c}"
            s.lem(f"q{i}", f"has_bit {M(g)} k ≡ {s.V(n)}", f"{unf} ve_{i}", f"b_vmask v{c} off k hk al")
            return r, g
        if kind == "const":
            r = s.K(n[1])
            s.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {s.E(n)}", f"{r[2]} e_{i}", f"b_wconst {F.u32(n[1])} k {gen.z(n[1])} hk omega refl")
            return r, None
        if kind in F.ARITH:
            a, b = n[1], n[2]
            (ra, va), (rb, vb) = s.low(a), s.low(b)
            ta = N.value_ref(s.idx, a); tb = N.value_ref(s.idx, b)
            ta, tb = N.pred_lane(ta), N.pred_lane(tb)
            def raw(x, r_):
                if x[0] == "col": return f"(unfold ld{x[1]} in b_load c{x[1]} off k hk)"
                if x[0] == "const": return f"(unfold {r_[2]} in b_const {F.u32(x[1])} k hk omega)"
                return s.P(x)
            s.free(ra); s.free(rb); r = s.alloc("vector", f"m{i}")
            s.op2(f"{F.ARITH[kind]} zmm{r[1]} zmm{ra[1]} zmm{rb[1]}", r, "m" + kind, ra, rb)
            s.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {s.E(n)}", f"m{i} e_{i}",
                  f"b_{kind} {M(ra)} {M(rb)} k ({ta}) ({tb}) (wrap32 (({ta}) {gen.Z_OP[kind]} ({tb}))) hk {raw(a, ra)} {raw(b, rb)} (w_{kind} ({ta}) ({tb}))")
            if s.valid(a) != s.valid(b):
                x_, v_ = (a, va) if s.valid(a) else (b, vb)
                s.lem(f"q{i}", f"has_bit {M(v_)} k ≡ {s.V(n)}", f"ve_{i}", s.Q(x_))
                return r, v_
            if not s.valid(a): return r, None
            v = s.gbin("and", f"w{i}", va, vb)
            s.lem(f"q{i}", f"has_bit {M(v)} k ≡ {s.V(n)}", f"w{i} ve_{i}", f"g_and {M(va)} {M(vb)} k {s.V(a)} {s.V(b)} {s.Q(a)} {s.Q(b)}")
            xa, xb = s.dirty.get(va[2], False), s.dirty.get(vb[2], False)
            s.dirty[v[2]] = xa and xb
            if not (xa and xb): s.lim(v, f"(lt_andl {M(va)} {M(vb)} {s.bound[va[2]]})" if xb else f"(lt_and {M(va)} {M(vb)} {s.bound[vb[2]]})")
            return r, v
        t, f = n[2], n[3]
        (rt, vt), (rf, vf) = s.low(t), s.low(f)
        c = n[1][1]; x, vm = s.lreg[c], s.mreg[c]
        X, Bt = f"(lane c{c} (off + k))", f"(nb v{c} (off + k))"
        hx, hb = f"(unfold ld{c} in b_load c{c} off k hk)", f"(unfold vm{c} in b_vmask v{c} off k hk al)"
        km = s.alloc("mask", f"t{i}"); raw_m = ("mask", km[1], f"rw{i}")
        if True:
            op, _, imm = n[1]; rc = s.K(imm)
            i1, i2 = F.null_cmp(op, km[1], vm[1], x[1], rc[1])
            s.opc(i1, raw_m, "after" if op == "gt" else "before", "true", x, rc); s.op2(i2, km, "mand", vm, raw_m)
            pred = N.pred_lane(N.pred_of(n[1]))
            s.lem(f"t_{i}", f"has_bit {M(km)} k ≡ {pred}", f"t{i} rw{i}",
                  f"b_null_{op} {M(vm)} {M(x)} {M(rc)} k {Bt} {X} {gen.z(imm)} hk vc{c} grind {hb} {hx} (unfold {rc[2]} in b_const {F.u32(imm)} k hk omega)")
            uv = uq = ""
        ht = f"(t_{i} {A} {HA})"
        s.free(rt); s.free(rf); r = s.alloc("vector", f"m{i}"); s.ops(r, km, rt, rf)
        sel = f"b_select {M(km)} {M(rt)} {M(rf)} k {pred} {s.E(t)} {s.E(f)} hk {ht} (λ _. {s.P(t)}) (λ _. {s.P(f)})"
        s.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {s.E(n)}", f"m{i} e_{i}{uv}", sel)
        v = None
        small = f"(unfold t{i} rw{i} in mask_small {M(vm)} {M(raw_m)} (with_bits-lt 16 _))"
        if s.valid(n):
            dt, df = (vt is not None and s.dirty.get(vt[2], False)), (vf is not None and s.dirty.get(vf[2], False))
            if vt is None:
                v = s.gbin("or", f"w{i}", km, vf)
                s.lem(f"q{i}", f"has_bit {M(v)} k ≡ {s.V(n)}", f"w{i} ve_{i}", f"g_or {M(km)} {M(vf)} k {pred} {s.V(f)} {ht} {s.Q(f)}")
                s.dirty[v[2]] = df
                if not df: s.lim(v, f"(lt_or {M(km)} {M(vf)} {small} {s.bound[vf[2]]})")
            elif vf is None:
                g0 = s.galloc(s.tmp("m")); s.gcopy(g0, km); s.gfree(g0)
                g1 = s.galloc(s.tmp("n"), [g0])
                if s.mut == "not" and not s.mutated: s.mutated = True; s.gcopy(g1, g0)   # the proof follows the missing not
                else: s.g1(f"not {g1[1]}", g1, "gnot", g0)
                v = s.gbin("or", f"w{i}", g1, vt)
                s.lem(f"q{i}", f"has_bit {M(v)} k ≡ {s.V(n)}", f"w{i} ve_{i}", f"g_nor {M(km)} {M(vt)} k {pred} {s.V(t)} {small} hk {ht} {s.Q(t)}")
                s.dirty[v[2]] = True
            else:
                g0 = s.galloc(s.tmp("m")); s.gcopy(g0, km)
                vf = s.reload(vf)
                df_ = s.gfree(vf)
                g1 = s.galloc(s.tmp("x"), [vf] if df_ else [])
                s.g2(f"andn {g1[1]} {g0[1]} {vf[1]}", g1, "gandn", g0, vf)
                g2 = s.gbin("and", s.tmp("a"), g0, vt)
                v = s.gbin("or", f"w{i}", g2, g1)
                s.lem(f"q{i}", f"has_bit {M(v)} k ≡ {s.V(n)}", f"w{i} ve_{i}", f"g_mux {M(km)} {M(vt)} {M(vf)} k {pred} {s.V(t)} {s.V(f)} {small} hk {ht} {s.Q(t)} {s.Q(f)}")
                s.dirty[v[2]] = df
                if not df: s.lim(v, f"(lt_or (gand {M(km)} {M(vt)}) (gandn {M(km)} {M(vf)}) (lt_andl {M(km)} {M(vt)} {small}) (lt_andn {M(km)} {M(vf)} {s.bound[vf[2]]}))")
        s.free(km)
        return r, v

KEEP = "k_rdi k_rsi k_rdx k_r8 k_r10 k_r11 k_rax k_rsp k_r15".split()
def keep(src=None): return "(record { " + "; ".join(f"{k} = {src + '.' + k if src else 'refl'}" for k in KEEP) + " })"

def body(s):
    """Body chunks, generic in the continuation so that all copies share them."""
    st = s.steps
    cuts = [(a, min(a + CHUNK, len(st))) for a in range(0, len(st), CHUNK)]
    live = [None] * (len(cuts) + 1)
    live[-1] = [s.val, s.final] + [r for r in s.creg.values() if key(r) != key(s.val)]
    for n in range(len(cuts) - 1, -1, -1):
        a, b = cuts[n]; need = {}; wrote = set()
        for x in st[a:b]:
            for r in x["reads"]:
                if key(r) not in wrote: need.setdefault(key(r), r)
            wrote.add(key(x["dst"]))
        for r in live[n + 1]:
            if key(r) not in wrote: need.setdefault(key(r), r)
        live[n] = list(need.values())
    s.live, s.cuts = live, cuts
    out = []
    for n in range(len(st) - 1, -1, -1):
        nxt = "cont" if n == len(st) - 1 else f"(rest{n+1} cont)"
        out.append(f"abbrev rest{n} : List Instruction → List Instruction\nrest{n} cont = {q(st[n]['insn'])} ∷ {nxt}")
    for n, (a, b) in enumerate(cuts):
        end = "cont" if b == len(st) else f"(rest{b} cont)"
        hyps = "".join(f" → {fact(r, 't', 'i')}" for r in live[n])
        nx = "".join(f" → {fact(r, 'u', 'i')}" for r in live[n + 1])
        wrote = set(); txt = ""; cur = {}; S_ = "t"
        g = lambda r: "refl" if key(r) in wrote else fn(r)
        for j in range(a, b):
            x = st[j]; d = x["dst"]; nxt = "cont" if j == len(st) - 1 else f"(rest{j+1} cont)"
            rd = [cur.get(key(r), f'(t.{r[0]} {r[1]})') for r in x['reads']]
            eqt = x['eq']([g(r) for r in x['reads']] + rd).replace(' off)', ' i)')
            raw = x['raw'](rd).replace(' off)', ' i)')
            op_ = x["insn"].split()[0]
            fl = op_ in ("and", "or", "andn")
            h = "step_genf" if fl else {"vector": "step_vec", "mask": "step_mask", "general": "step_gen"}[d[0]]
            txt += f"\n  {h} {{rest = {nxt}}} {S_} {d[1]} {raw} {Mi(d, 'i')} ({eqt}) ("
            if fl: S_ = f"(gflags {raw} {S_})"
            S_ = f"(set_{d[0]} {d[1]} {Mi(d, 'i')} {S_})"
            wrote.add(key(d)); cur[key(d)] = Mi(d, 'off')
        txt += f"\n  later {S_} {keep('kp')} kcx {' '.join(g(r) for r in live[n+1])}" + ")" * (b - a)
        out.append(f"chunk{n} {{𝓁}} : (entry : Entry) {JP} (cont : List Instruction) (base t : Registers) (c : Contents) (i : ℕ) → GKeep base t → t.general rcx ≡ base.general rcx{' → t.flags ≡ base.flags' if n == 0 else ''}{hyps}\n"
                   f"  → ((u : Registers) → GKeep base u → u.general rcx ≡ base.general rcx{nx} → Block {J} {end} u c)\n  → Block {J} (rest{a} cont) t c\n"
                   f"chunk{n} entry {JA} cont base t c i kp kcx {'kfl ' if n == 0 else ''}{' '.join(map(fn, live[n]))} later ={txt}\n")
    return "\n".join(out)

FIT = " ".join(f"(fit_v{k} : (w : ℕ) → w < length v{k} → get_or v{k} w 0 < 2 ^ 16)" for k in range(4))
FITN = "fit_v0 fit_v1 fit_v2 fit_v3"
CTX = (f"(entry : Entry) {JP} (n : ℕ) " + " ".join(f"(valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(4))
       + " (same_len : n % 16 ≡ 0) (length_out : length out ≡ n) " + " ".join(f"(length_c{k} : length c{k} ≡ n)" for k in range(4))
       + " (length_outv : length outv * 16 ≡ n) " + " ".join(f"(length_v{k} : length v{k} * 16 ≡ n)" for k in range(4))
       + f" (length_answer : length answer ≡ n) (answer_is : answer ≡ tab_rows n (rows {A})) (answer_v_is : answer_v ≡ tab_nat (n / 16) (words_of (bitsrow {A})))"
       + f" (known : IsEntry entry {SL}) {FIT}")
CN = f"entry {JA} n " + " ".join(f"valid_c{k}" for k in range(4)) + " same_len length_out " + " ".join(f"length_c{k}" for k in range(4)) + " length_outv " + " ".join(f"length_v{k}" for k in range(4)) + " length_answer answer_is answer_v_is known " + FITN

def finals(s):
    i = s.idx[id(s.expr)]
    vc = " ".join(f"(valid_c{k} (off + k) (omega (hk, room)))" for k in range(4))
    vp = " ".join(f"(valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(4))
    vm = "".join(f"vm_is{c} : {B} (off : ℕ) → mvmask v{c} off ≡ (vm{c} {A} off)\nunfolding vm{c}\nvm_is{c} {A} off = refl\n" for c in s.kcols) + "".join(f"gv_is{c} : {B} (off : ℕ) → mvmask v{c} off ≡ (gv{c} {A} off)\nunfolding gv{c}\ngv_is{c} {A} off = refl\n" for c in s.greg)
    qq = "(unfold gall in g_all k hk)" if s.vld[2] == "gall" else f"(qcl {A} {HA})" if s.vld[2] == "gcl" else s.Q(s.expr)
    return vm + f"""
abbrev rows : {B} → ℕ → ℤ
rows {A} t = case_row {L('t')}
abbrev bitsrow : {B} → ℕ → Bool
bitsrow {A} t = valid_row {L('t')}
tile_rows : {B} (n off v : ℕ) (e : ℕ → ℕ) {vp} → off % 16 ≡ 0 → off + 16 ≤ n
    → ((j : ℕ) → j < off → e j ≡ bits_at (tab_rows n (rows {A})) j) → v ≡ {M(s.val)}
    → (j : ℕ) → j < off + 16 → stored size32 off 16 v e j ≡ bits_at (tab_rows n (rows {A})) j
tile_rows {A} n off v e valid_c0 valid_c1 valid_c2 valid_c3 al room old same =
    rw same (b_store_tile (rows {A}) n off {M(s.val)} e old room (λ k hk. p{i} {A} off k hk al {vc}))
tile_word : {B} (n off : ℕ) {vp} {FIT} {" ".join(f"(length_v{k} : length v{k} * 16 ≡ n)" for k in range(4))} → off % 16 ≡ 0 → off + 16 ≤ n → {M(s.final)} ≡ word_of (bitsrow {A}) off
{"unfolding " + " ".join(s.alias) + chr(10) if getattr(s, "alias", None) else ""}tile_word {A} n off valid_c0 valid_c1 valid_c2 valid_c3 {FITN} length_v0 length_v1 length_v2 length_v3 al room =
    g_word {M(s.vld)} off (bitsrow {A}) {s.bound[s.vld[2]]} (λ k hk. {qq.replace('hk al vc0 vc1 vc2 vc3', 'hk al ' + vc)})
"""
TW = f"{VC4} {FITN} length_v0 length_v1 length_v2 length_v3"

def record(s):
    f = [f"kept : s.general {IDX} ≡ i / 8"] + [f"sv_{r} : c 10 {SLOT0+k} ≡ entry.general {r}" for k, r in enumerate(SAVED)] + [
         "regs : (s.general rdi ≡ entry.general rdi) × (s.general rdx ≡ entry.general rdx) × (s.general r8 ≡ entry.general r8) × (s.general rsi ≡ n) × (s.general rax ≡ i) × (s.general rsp ≡ entry.general rsp - 64) × (i ≤ n) × (i % 16 ≡ 0)",
         "has_c2 : s.general r10 ≡ c 11 0", "has_c3 : s.general r11 ≡ c 11 2"]
    f += [f"{nm} : c 11 {ix} ≡ element (on_stack entry 0) entry.memory {ix}" for nm, ix in STACK]
    f += [f"constants : {consts_t(s, 's')}"]
    f += [f"hc{k} : (j : ℕ) → c {k+1} j ≡ bits_at c{k} j" for k in range(4)]
    f += [f"hv{k} : (j : ℕ) → c {k+6} j ≡ get_or v{k} j 0" for k in range(4)]
    f += [f"filled : (j : ℕ) → j < i → c 0 j ≡ bits_at (tab_rows n (rows {A})) j", f"filledv : (w : ℕ) → w < i / 16 → c 5 w ≡ words_of (bitsrow {A}) w"]
    return f"record Prog (entry : Entry) (i : ℕ) (s : Registers) (c : Contents) {B} (n : ℕ) : Type 0 where\n" + "".join(f"  {x}\n" for x in f)
def carried(): return "".join(f" {nm} = ot 11 {ix} omega ∙ now.{nm};" for nm, ix in STACK) + "".join(f" hc{k} = λ j. ot {k+1} j omega ∙ now.hc{k} j; hv{k} = λ j. ot {k+6} j omega ∙ now.hv{k} j;" for k in range(4))

def order(s): return [c for c in s.vcols if c not in s.greg] + [c for c in s.vcols if c in s.greg]
def loads(s, j):
    out = [F.load_col(s.lreg[c][1], c, j) for c in s.cols]
    for c in order(s):
        t = s.greg[c][1] if c in s.greg else s.pool[0]
        src_ = c
        if s.mut == "swap" and c == s.vcols[0]: src_ = (c + 1) % 4
        out += load_bits(t, src_, j, s.mreg[c][1] if c in s.mreg else None)
    return out
def tilecode(s, j, wide, cont): return code(loads(s, j) + [x["insn"] for x in s.steps] + after(s, j, wide), cont)

def tile(s, name, j, wide):
    """One tile at rax + 16j: loads, body, value store (and gather in the wide loop)."""
    o = "i" if j == 0 else f"(i + {16*j})"
    w = "(i / 16)" if j == 0 else f"((i + {16*j}) / 16)"
    G = "known.are_words, known.passes, now.regs, room, kb.k_rdi, kb.k_rdx, kb.k_r8, kb.k_r10, kb.k_r11, kb.k_rax, kb.k_rsp, kb.k_r15, now.kept"
    opens = []
    for c in s.cols:
        extra = f", now.has_c{c}, now.sc{c}" if c >= 2 else ""
        opens.append(f"within {c+1} {o} (grind ({G}{extra}, length_c{c})) (")
    for c in order(s):
        opens.append(f"within 11 {6+2*c} (grind (known.passes, now.regs, kb.k_rsp, deep, word_rsp)) (")
        opens.append(f"within {c+6} {w} (grind ({G}, now.sv{c}, deep, word_rsp, length_v{c})) (")
    nc = len(s.consts)
    bind = "" if nc == 0 else "let z0 = zin in" if nc == 1 else "let (" + ", ".join(f"z{k}" for k in range(nc)) + ") = zin in"
    def ent(r):
        if r[2].startswith("kc"): return f"z{r[1]}"
        c = r[2][2:]
        if r[2].startswith("ld"): return f"(b_load_is {o} (c {int(c)+1}) c{c} {Mi(r, o)} now.hc{c} (unfold ld{c} in refl))"
        return f"(now.hv{c} {w} ∙ {r[2][:2]}_is{c} {A} {o})"
    cont = f"({code(after(s, j, wide), 'cont')})"
    calls = [f"chunk0 {{𝓁}} entry {JA} {cont} s _ c {o} {keep()} refl refl " + " ".join(ent(r) for r in s.live[0])]
    for k in range(1, len(s.cuts)):
        nm = " ".join(map(fn, s.live[k]))
        calls.append(f"(λ u kp kx {nm}. chunk{k} {{𝓁}} entry {JA} {cont} s u c {o} kp kx {nm}")
    fns = " ".join(map(fn, s.live[-1]))
    calls.append(f"(λ u kp kx {fns}. {name}e {{𝓁}} entry {CN[6:]} cont i b0 s c now kb room acc old later u kp kx {fns}")
    acc_in, acc_out, acc_p = "⊤", "u2.general rcx ≡ s.general rcx", "kx"
    cs = consts_v([fn(r) for r in s.creg.values()])
    close = ")" * (len(opens) + len(s.cuts))
    txt = "\n  ".join(opens + [bind] + calls)
    sig = f"""{CTX} (cont : List Instruction) (i : ℕ) (b0 s : Registers) (c : Contents) (now : Prog entry i b0 c {A} n) (kb : GKeep b0 s)"""
    mid = f""" → {o} + 16 ≤ n → {acc_in} → ((j : ℕ) → j < {o} → c 0 j ≡ bits_at (tab_rows n (rows {A})) j)
  → ((u2 : Registers) (cc : Contents) → {' → '.join(f'(u2.general {r} ≡ b0.general {r})' for r in 'rdi rdx r8 rsi rax rsp r10 r11'.split())} → (u2.general r15 ≡ b0.general r15)
     → ({consts_t(s, 'u2')}) → ({acc_out}) → {fact(s.final, "u2", o)}
     → ((j : ℕ) → j < {o} + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j)
     → ((a j : ℕ) → 0 < a → cc a j ≡ c a j)
     → Block {J} cont u2 cc)"""
    pre = """let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in
  let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in
  let (_, _, _, _, _, _, _, al) = now.regs in"""
    ch = " ".join(f"(kp.k_{k} ∙ kb.k_{k})" for k in "rdi rdx r8 rsi rax rsp r10 r11 r15".split())
    return f"""
{name}e {{𝓁}} : {sig}{mid} → (u : Registers) → GKeep s u → u.general rcx ≡ s.general rcx{''.join(f" → {fact(r, 'u', o)}" for r in s.live[-1])} → Block {J} {cont} u c
{name}e {CN} cont i b0 s c now kb room acc old later u kp kx {fns} =
  {pre}
  let al2 : {o} % 16 ≡ 0 = omega al in
  within 0 {o} (grind ({G}, kp.k_rdi, kp.k_rax)) (
  later _ _ {ch} {cs} ({acc_p}) {fn(s.final)}
    (tile_rows {A} n {o} (u.vector {s.val[1]}) (c 0) {VC4} al2 room old {fn(s.val)}) (λ a j ha. other_area a j _ c ha))

{name} {{𝓁}} : {sig} (zin : {consts_t(s, 's')}){mid}
  → Block {J} ({tilecode(s, j, wide, 'cont')}) s c
{name} {CN} cont i b0 s c now kb zin room acc old later =
  {pre}
  {txt}{close}
"""

KEPT = "".join(f" sv_{r} = ot 10 {SLOT0+k} omega ∙ now.sv_{r};" for k, r in enumerate(SAVED))
RN = "e_di e_dx e_8 e_si e_ax e_sp e_10 e_11 e_sv"
def nextprog(s, ni, filled, filledv, same=False):
    regs = "grind (now.regs, same_len, known.are_words, e_di, e_dx, e_8, e_si, e_ax, e_sp)"
    return (f"(record {{ kept = grind (now.kept, e_sv, al);{KEPT} regs = {regs}; has_c2 = e_10 ∙ now.has_c2 ∙ sym (ot 11 0 omega); has_c3 = e_11 ∙ now.has_c3 ∙ sym (ot 11 2 omega);{carried()} constants = zs; filled = {filled}; filledv = {filledv}; }})")

def loops(s):
    out = [tile(s, "tile", 0, False)]
    G = "known.are_words, known.passes, now.regs, now.kept, e_ax, e_sp, e_sv, deep, word_rsp"
    pre = "let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in\n  let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in\n  let (_, _, _, _, _, _, below, al) = now.regs in"
    sig = f"{CTX} (left i : ℕ) (s : Registers) (c : Contents) → n < i + left → Prog entry i s c {A} n"
    TC = code(store(s.final[1], 16, 16, "blocks"), 'RattleAssembly.Machine.label finish ∷ ' + code(epilogue(s.mut)))
    out.append(f"abbrev tcode : List Instruction\ntcode = {TC}")
    out.append(f"""
ntail {{𝓁}} : {CTX} (i : ℕ) (s u : Registers) (c cc : Contents) (now : Prog entry i s c {A} n) → i + 16 ≤ n
  → {' → '.join(f'u.general {r} ≡ s.general {r}' for r in 'rdi rdx r8 rsi rax rsp r10 r11'.split())} → u.general r15 ≡ s.general r15
  → ({consts_t(s, 'u')}) → {fact(s.final, 'u', 'i')}
  → ((j : ℕ) → j < i + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j) → ((a j : ℕ) → 0 < a → cc a j ≡ c a j)
  → ((s2 : Registers) (d2 : Contents) → Prog entry (i + 16) s2 d2 {A} n → From {J} blocks s2 d2) → Block {J} tcode u cc
ntail {CN} i s u c cc now room {RN} zs fm fr ot back =
  {pre}
  within 11 4 (grind (known.passes, now.regs, e_sp, deep, word_rsp)) (
  within 5 (i / 16) (grind ({G}, now.sov, room, length_outv)) (
  back _ _ {nextprog(s, '', 'fr', f'(b_store16 (bitsrow {A}) i _ (cc 5) al (λ w hw. ot 5 w omega ∙ now.filledv w hw) (fm ∙ tile_word {A} n i {TW} al room))')}))
""")
    out.append(f"""
narrow {{𝓁}} : {sig} → From {J} blocks s c
unfolding bits_at
narrow {CN} zero i s c enough now = absurd (omega (now.regs, enough))
narrow {CN} (suc left) i s c enough now =
  {pre}
  run
  ((λ taken.
    let past : n < i + 16 = above_of_flag (i + 16) n (grind (taken, now.regs, known.are_words)) in
    let done : i ≡ n = past_block i n below al same_len past in
    run ({''.join(f'within 10 {SLOT0+k} (grind (known.passes, now.regs, deep, word_rsp)) (' for k in range(6))}
    (restore _ _ _ _ _ _ _ _ _ _ _ _ _ _ (grind (now.regs, known.passes, known.are_words)) {' '.join('now.sv_' + r for r in SAVED)}, tt,
      ((λ j hj.
        let st = now.filled j (omega (hj, done, count_i32 (length out), length_out)) in
        let sl : length answer ≡ length out = length_answer ∙ sym length_out in
        subst (λ m. c 0 j ≡ number_at (array (signed size32) m) answer j) sl
          (subst (λ xs. c 0 j ≡ bits_at xs j) (sym answer_is) st ∙ sym (number_i32 answer j)),
      (((λ w hw.
        let w_in : w < n / 16 = omega (hw, length_outv) in
        now.filledv w (omega (w_in, done)) ∙ sym (subst (λ xs. get_or xs w 0 ≡ words_of (bitsrow {A}) w) (sym answer_v_is)
          (get_or_tab_nat (n / 16) (words_of (bitsrow {A})) w w_in)))), tt)))))))))))),
  λ more.
    let room : i + 16 ≤ n = at_most_of_flag (i + 16) n (grind (more, now.regs, known.are_words)) in
    tile {{𝓁}} entry {CN[6:]} tcode i s (tested s 16) c now {keep()} now.constants room tt now.filled
    (λ u cc {RN} zs acc fm fr ot. ntail {{𝓁}} entry {CN[6:]} i s u c cc now room {RN} zs fm fr ot
      (λ s2 d2 nx. narrow {CN} left (i + 16) s2 d2 (omega enough) nx)))
""")
    if s.wide:
        for j in range(4): out.append(tile(s, f"wt{j}", j, True))
        b = [x["insn"] for x in s.steps]
        tailc = code(store64(s) + ["label blocks"] + F.head(16, "finish") + loads(s, 0) + b + after(s, 0, False) + store(s.final[1], 16, 16, "blocks") + ["label finish"] + epilogue(s.mut))
        out.append(f"abbrev wc4 : List Instruction\nwc4 = {tailc}")
        for j in (3, 2, 1, 0):
            out.append(f"abbrev wg{j} : List Instruction\nwg{j} = {code(gather(s.final[1], j), f'wc{j+1}')}")
            out.append(f"abbrev wc{j} : List Instruction\nwc{j} = {tilecode(s, j, True, f'wg{j}')}")
        W_ = lambda d: f"(word_of (bitsrow {A}) {'i' if d == 0 else f'(i + {d})'})"
        pk = lambda m: W_(0) if m == 0 else f"(pack{m} " + " ".join(W_(16 * d) for d in range(m + 1)) + ")"
        back = f"((i2 : ℕ) (s2 : Registers) (c2_ : Contents) → i2 ≡ i + 64 → Prog entry i2 s2 c2_ {A} n → From {J} wide s2 c2_)"
        eqs_ = ' → '.join(f'u.general {r} ≡ s.general {r}' for r in 'rdi rdx r8 rsi rax rsp r10 r11'.split())
        keepv = "(λ w hw. ot 5 w omega ∙ now.filledv w hw)"
        for j in (3, 2, 1, 0):
            acc_in = "⊤" if j == 0 else f"t.general rcx ≡ {pk(j-1)}"
            o = "i" if j == 0 else f"(i + {16*j})"
            word = f"(fm ∙ tile_word {A} n {o} {TW} (omega al) (omega room))"
            accn = word if j == 0 else f"(push_eq {16*j} (u.general rcx) (u.general {s.final[1]}) {pk(j-1)} {W_(16*j)} (acc2 ∙ acc) {word})"
            g = (f"gat{j} {{𝓁}} : {CTX} (left i : ℕ) (s p u : Registers) (c cc : Contents) → n < i + left → i + 64 ≤ n → Prog entry i s c {A} n → {acc_in.replace('t.general','p.general')} → {back}\n"
                 f"  → {eqs_} → u.general r15 ≡ s.general r15 → ({consts_t(s, 'u')}) → u.general rcx ≡ p.general rcx → {fact(s.final, 'u', o)}\n"
                 f"  → ((j : ℕ) → j < {o} + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j) → ((a j : ℕ) → 0 < a → cc a j ≡ c a j) → Block {J} wg{j} u cc\n"
                 f"gat{j} {CN} left i s p u c cc enough room now acc back {RN} zs acc2 fm fr ot =\n  {pre}\n")
            if j < 3:
                pr = (f"(record {{ kept = now.kept;{KEPT} regs = now.regs; has_c2 = now.has_c2 ∙ sym (ot 11 0 omega); has_c3 = now.has_c3 ∙ sym (ot 11 2 omega);{carried()}"
                      + f" constants = now.constants; filled = λ j hj. fr j (omega hj); filledv = {keepv}; }})")
                kn = "(record { " + "; ".join(f"k_{k} = {e}" for k, e in zip("rdi rdx r8 rsi rax rsp r10 r11 r15".split(), RN.split())) + " })"
                # The next stage takes the accumulator before this gather and the gathered word separately.
                nx_ = f"(set_general rcx (u.general {s.final[1]}) u)" if j == 0 else f"(gpushed {s.final[1]} {16*j} (u.general {s.final[1]}) u)"
                g += f"  stage{j+1} {{𝓁}} entry {CN[6:]} left i s {nx_} cc enough room {pr} {kn} zs (u.general rcx) (u.general {s.final[1]}) refl {'tt' if j == 0 else '(acc2 ∙ acc)'} {word} (λ j hj. fr j (omega hj)) back\n"
            else:
                g += f"""  within 11 4 (grind (known.passes, now.regs, e_sp, deep, word_rsp)) (
  within 5 (i / 16) (grind ({G}, now.sov, room, length_outv)) (
  back (i + 64) _ _ refl {nextprog(s, '', '(λ j hj. fr j (omega hj))', f'(b_store64p (bitsrow {A}) i _ (cc 5) al {keepv} {accn})')}))
"""
            out.append(g)
            if j == 0: ain, an, ap_ = "⊤", "acc", "acc"
            else:
                prev = "⊤" if j == 1 else f"pa ≡ {pk(j-2)}"
                val = "pm" if j == 1 else f"push {16*(j-1)} pa pm"
                ain = f"(pa pm : ℕ) → t.general rcx ≡ {val} → {prev} → pm ≡ {W_(16*(j-1))}"
                an = "pa pm hx hp hm"
                ap_ = "(hx ∙ hm)" if j == 1 else f"(hx ∙ push_eq {16*(j-1)} pa pm {pk(j-2)} {W_(16*(j-1))} hp hm)"
            out.append(f"stage{j} {{𝓁}} : {CTX} (left i : ℕ) (s t : Registers) (c : Contents) → n < i + left → i + 64 ≤ n → Prog entry i s c {A} n → GKeep s t → ({consts_t(s, 't')}) → {ain} → ((j : ℕ) → j < {o} → c 0 j ≡ bits_at (tab_rows n (rows {A})) j) → {back} → Block {J} wc{j} t c\n"
                    f"stage{j} {CN} left i s t c enough room now kt zt {an} old back =\n"
                    f"  wt{j} {{𝓁}} entry {CN[6:]} wg{j} i s t c now kt zt (omega room) tt old (λ u cc. gat{j} {{𝓁}} entry {CN[6:]} left i s t u c cc enough room now {ap_} back)\n")
        out.append(f"""
broad {{𝓁}} : {sig} → From {J} wide s c
broad {CN} zero i s c enough now = absurd (omega (now.regs, enough))
broad {CN} (suc left) i s c enough now =
  run
  ((λ taken. narrow {{𝓁}} entry {CN[6:]} (suc left) i (tested s 64) c enough (record {{ kept = now.kept; regs = now.regs; has_c2 = now.has_c2; has_c3 = now.has_c3; constants = now.constants; filled = now.filled; filledv = now.filledv;{''.join(f' {x} = now.{x};' for x in [y for y,_ in STACK]+['sv_'+r for r in SAVED]+[f'h{t}{k}' for t in 'cv' for k in range(4)])} }})),
  λ more.
    let room : i + 64 ≤ n = at_most_of_flag (i + 64) n (grind (more, now.regs, known.are_words)) in
    stage0 {{𝓁}} entry {CN[6:]} (suc left) i s (tested s 64) c enough room now {keep()} now.constants tt now.filled
      (λ i2 s2 c2_ same nx. broad {CN} left i2 s2 c2_ (omega (enough, same)) nx))
""")
    return "\n".join(out)

def entry(s):
    now = "c0.now c1.now c2.now c3.now v0.now v1.now v2.now v3.now"
    ln = lambda t: " ".join([f"(lane c{k}.now {t})" for k in range(4)] + [f"(nb v{k}.now {t})" for k in range(4)])
    r = s.idx[id(s.expr)]
    init = "refl;" + "".join(f" sv_{r} = " + " ∙ ".join([f"gslot_keep {SLOT0+m} {SLOT0+k} _ _ omega" for m in range(5, k, -1)] + [f"gslot_hit {SLOT0+k} _ _ (known.are_words {r})"]) + ";" for k, r in enumerate(SAVED))
    cs = consts_v([f"(unfold kc{k} joined in refl)" for k in range(len(s.consts))])
    return f"""
pub case_batch-asm-by_hand {{𝓁}} : assembly.case_batch {{𝓁}}
unfolding case_batch_post case_row joined machine_lane with_bits has_bit is_in_order is_negative lane_count on_integers set_vector set_mask set_general low_part wrap loaded bits_at lane
case_batch-asm-by_hand _ out c0 c1 c2 c3 outv v0 v1 v2 v3 valid same =
  let n = length out.old in
  let wanted : ℕ → ℤ = rows {now} in
  let words : ℕ → ℕ = words_of (bitsrow {now}) in
  let answer = tab_rows n wanted in
  let answer_v = tab_nat (n / 16) words in
  let (len0, len1, len2, len3, aligned, lenov, lenv0, lenv1, lenv2, lenv3) = same in
  record {{
    result = tt;
    left = (answer, (answer_v, tt));
    is_valid = (tt, ((length_tab_rows n wanted, λ i hi. rw (get_or_tab_rows n wanted i hi) (fits_{r} {ln('i')})),
        ((rw (length_tab_nat (n / 16) words) (omega lenov), λ w hw. rw (get_or_tab_nat (n / 16) words w (omega (hw, lenov))) (word_lt (bitsrow {now}) (16 * w))), tt)));
    is_allowed = (λ k hk. rw (get_or_tab_rows n wanted k (omega (hk, length_tab_rows n wanted))) refl,
        λ k hk. b_nb_answer (bitsrow {now}) n k aligned (omega (hk, length_tab_rows n wanted)));
    is_only = λ _ others fit each.
        let same_len : length others.0 ≡ n = fit.1.0.0 in
        let same_list = same_rows n others.0 answer same_len (length_tab_rows n wanted)
            (λ k hk. each.0 k (omega (hk, same_len)) ∙ sym (rw (get_or_tab_rows n wanted k hk) refl)) in
        let same_vlist = b_same_words (bitsrow {now}) n (length outv.old) others.1.0 aligned fit.1.1.0.0 lenov fit.1.1.0.1 (λ k hk. each.1 k (omega (hk, same_len))) in
        (refl, λ i. (same_list i, (same_vlist i, tt)));
    computes = begin omega λ entry known.
      within 11 0 (grind known.passes) (within 11 2 (grind known.passes) ({''.join(f'within 10 {SLOT0+k} (grind (known.passes, known.are_words)) (' for k in range(6))}
        {'broad' if s.wide else 'narrow'} {{𝓁}} entry out.old c0.now c1.now c2.now c3.now outv.old v0.now v1.now v2.now v3.now answer answer_v (length out.old)
        {' '.join(f"(λ j hj. valid.{'1.'*(k+1)}0.1 j (grind (hj, same)))" for k in range(4))}
        aligned refl {' '.join(['(grind (len0, len1, len2, len3))']*4)} lenov lenv0 lenv1 lenv2 lenv3
        (length_tab_rows (length out.old) wanted) refl refl known {' '.join(f"(λ w hw. valid.{'1.'*(6+k)}0.1 w hw)" for k in range(4))} (suc (length out.old)) 0 _ _ (grind known.passes) (record {{
          kept = {init} registers_placeholder
        }})))))))));
  }}
""".replace("registers_placeholder", "regs = grind (known.passes, same); has_c2 = refl; has_c3 = refl; "
        + "".join(f"{nm} = grind (known.holds 11 {ix}); " for nm, ix in STACK) + f"constants = {cs}; "
        + "".join(f"hc{k} = λ _. refl; hv{k} = λ _. refl; " for k in range(4)) + "filled = λ j hj. absurd (omega hj); filledv = λ w hw. absurd (omega hw);")

def store64(s):
    o = store(s.final[1], 64, 64, "wide")
    if s.mut == "store": o[1] = o[1].replace("rcx", "ecx")
    return o

def program(s):
    p = prologue()
    for i, v in enumerate(s.consts): p += [f"mov eax (imm {v})", f"vpbroadcastd zmm{i} eax"]
    p.append("mov rax (imm 0)")
    b = [x["insn"] for x in s.steps]
    if s.wide:
        p += ["label wide"] + F.head(64, "blocks")
        for j in range(4): p += loads(s, j) + b + after(s, j, True) + gather(s.final[1], j)
        p += store64(s)
    p += ["label blocks"] + F.head(16, "finish") + loads(s, 0) + b + after(s, 0, False) + store(s.final[1], 16, 16, "blocks") + ["label finish"] + epilogue(s.mut)
    return p

def emit(s, out):
    low = SimpleNamespace(steps=[], consts=[], frame_slot={}, impl=s.expr, expr=s.expr, null_cols=[], vmask={}, load_base=0, insns=[], value_reg=0, final_mask=1,
                          spec_order=s.order, spec_index=s.idx, sval=s.sval)
    lab = ", wide" if s.wide else ""
    rt = N.emit_main_rt(s.expr, low)
    have = set(re.search(r"Mnemonics use (.*?) \}", rt).group(1).split(", "))
    extra = sorted({t for x in program(s) for t in re.findall(r"[a-z]\w*", x)} - have - {"wide", "blocks", "finish"})
    rt = rt.replace("blocks, finish, cut0", "blocks, finish" + lab).replace("vpcmpltd, sub,", "vpcmpltd, sub, " + ", ".join("not as invert_bits" if x == "not" else x for x in extra) + ",")
    rt = re.sub(r"machine_code \[.*?\n        \]", lambda _: "machine_code [\n" + ",\n".join("            " + re.sub(r"^not ", "invert_bits ", x) for x in program(s)) + "\n        ]", rt, flags=re.S)
    sp = N.emit_specs(s.expr, low).replace("abbrev pub cut0 : ℕ\ncut0 = 2\n", "abbrev pub wide : ℕ\nwide = 2\n" if s.wide else "")
    hd = N.header(s.expr, low).replace(", cut0", lab).replace("use modulo-lt", "use modulo-lt, modulo-mul").replace("◌-ℤ◌, ⊤", "◌-ℤ◌, ◌*ℤ◌, ⊤")
    hd += f"from CaseBlocks.Base use {', '.join(K0.pubnames('Base'))}\nfrom CaseBlocks.Blocks use {', '.join(K0.pubnames('Blocks'))}\n"
    hd += "from CaseBlocks.Gpr use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (HERE / "Gpr.antt").read_text(), re.M)) + "\n"
    hd += "from RattleAssembly.State use r9, rbx, rbp, r12, r13, r14, r15\n"
    nb = N.HELPERS[N.HELPERS.index("nb_after :"):N.HELPERS.index("nb_at :")]
    fits = N.fits_block(low)[0].replace("wrapped_fits", "wrap32_fits")
    defs = "".join((f"unfoldable {nm} : ℕ\n{nm} = {bd}\n" if nm.startswith("kc") else f"unfoldable {nm} : {B} → ℕ → ℕ\n{nm} {A} off = {bd}\n") for nm, bd in s.defs)
    pr = "\n".join([hd, nb, N.rust_proofs(s.expr, low), fits, defs, *s.lemmas, finals(s), record(s), body(s), loops(s), entry(s)])
    out.mkdir(parents=True, exist_ok=True)
    for f, t in (("main.rt", rt), ("specs.antt", sp), ("invariants.antt", N.emit_invariants()), ("proofs.antt", pr)): (out / f).write_text(t)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("case"); ap.add_argument("out"); ap.add_argument("--mutate")
    a = ap.parse_args()
    e = json.loads(Path(a.case).read_text()); e = e["expr"] if isinstance(e, dict) else e
    try:
        s = C(e, a.mutate); emit(s, Path(a.out))
    except Decline as d:
        print(json.dumps({"declined": str(d)})); sys.exit(3)
    print(json.dumps({"steps": len(s.steps), "peak": s.peak, "consts": len(s.consts)}))
if __name__ == "__main__": main()
