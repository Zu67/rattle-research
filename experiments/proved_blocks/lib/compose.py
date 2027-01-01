#!/usr/bin/env python3
"""Composer: splices library fragments into one asm fn and proves it with the CaseBlocks lemmas.

usage: compose.py CASE.json OUTDIR [--wide] [--rule] [--mutate NAME]
Exit 3 means the composer declined; the caller falls back to the current compiler.
The Rust scaffolding and the specification come unchanged from verified_compiler/emit_nullable.py.
"""
import argparse, json, re, sys
from pathlib import Path
from types import SimpleNamespace
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parents[1] / "verified_compiler"))
import emit_nullable as N
import fragments as F
import rule as R
from rule import Decline
gen = N.gen
A = "c0 c1 c2 c3 v0 v1 v2 v3"; S = "c0 c1 c2 c3 b0 b1 b2 b3"
B = "(c0 c1 c2 c3 : List ℤ) (v0 v1 v2 v3 : List ℕ)"; SB = "(c0 c1 c2 c3 : ℤ) (b0 b1 b2 b3 : Bool)"
def L(t): return " ".join([f"(lane c{k} ({t}))" for k in range(4)] + [f"(nb v{k} ({t}))" for k in range(4)])
LK = L("off + k")
HYP = " ".join(f"(vc{k} : I32 (lane c{k} (off + k)))" for k in range(4))
HA = "off k hk al vc0 vc1 vc2 vc3"
CHUNK = 2

def validate(e):
    if e[0] == "col":
        if not 0 <= e[1] < 4: raise Decline("more than four columns")
    elif e[0] == "const":
        if not F.MIN <= e[1] <= F.MAX: raise Decline("constant outside i32")
    elif e[0] == "if":
        if e[1][0] not in ("gt", "lt"): raise Decline("unknown test")
        validate(["col", e[1][1]]); validate(["const", e[1][2]])
    elif e[0] not in F.ARITH: raise Decline("unknown operator")
    for k in R.kids(e): validate(k)

class C:
    def __init__(s, expr, wide=False, rule=False, mutate=None):
        validate(expr)
        if expr[0] in ("col", "const"): raise Decline("bare leaf")
        N.NCOL = gen.NCOL = 4; N.SHIFT = 0
        s.expr, s.wide, s.mut = expr, wide, mutate
        s.order, s.idx = gen.dag_nodes(expr)
        s.sval = N.Validity(expr)
        s.fused = {}
        if rule:
            sites = R.sites(expr)
            if mutate == "fallback":
                g, c, lo, hi = R.shape(expr)
                sites = [(expr, dict(outer_gt=g, col=c, lo=lo, hi=hi, start=F.u32(lo + 1), width=hi - lo - 1), None)]
            if mutate == "empty":
                g, c, lo, hi = R.shape(expr)
                sites = [(expr, dict(outer_gt=g, col=c, lo=lo, hi=hi, start=F.u32(lo + 1), width=F.u32(hi - lo - 1)), None)]
            if not sites: raise Decline("rule does not apply")
            for n, m, why in sites:
                if mutate == "const" and m: m = dict(m, width=m["width"] + 1)
                if why: raise Decline(why)
                s.fused[id(n)] = m
        s.plan()

    # ---------- lowering ----------
    def valid(s, n): return s.sval.memo[id(n)] is not None
    def plan(s):
        s.consts = []; s.cols = set(); s.vcols = set()
        def K(v):
            v = F.u32(v)
            if v not in s.consts: s.consts.append(v)
        def scan(n):
            m = s.fused.get(id(n))
            if n[0] == "const": K(n[1])
            elif n[0] == "col": s.cols.add(n[1]); s.vcols.add(n[1])
            elif m:
                s.cols.add(m["col"]); s.vcols.add(m["col"]); K(m["start"]); K(m["width"])
                scan(n[2][2]); scan(n[3])
                if s.valid(n) and not (s.valid(n[2][2]) and s.valid(n[3])): K(-1)
            else:
                if n[0] == "if":
                    s.cols.add(n[1][1]); s.vcols.add(n[1][1]); K(n[1][2])
                    if s.valid(n) and not (s.valid(n[2]) and s.valid(n[3])): K(-1)
                for k in R.kids(n): scan(k)
        scan(s.expr)
        if not s.valid(s.expr): K(-1)
        s.cols, s.vcols = sorted(s.cols), sorted(s.vcols)
        s.defs = []      # (name, body)
        s.lemmas = []
        s.steps = []     # dict(insn, kind, reg, name, proof(facts))
        s.creg = {}
        for i, v in enumerate(s.consts):
            s.creg[v] = ("vector", i, f"kc{i}"); s.d(f"kc{i}", f"mconst {v}")
        nxt = len(s.consts); s.lreg = {}; s.mreg = {}
        for c in s.cols:
            s.lreg[c] = ("vector", nxt, f"ld{c}"); s.d(f"ld{c}", f"mload c{c} off"); nxt += 1
        for i, c in enumerate(s.vcols):
            s.mreg[c] = ("mask", i + 1, f"vm{c}"); s.d(f"vm{c}", f"mvmask v{c} off")
        s.fv = list(range(nxt, 32)); s.fm = list(range(len(s.vcols) + 1, 8))
        s.spread = {}
        for c in s.vcols:
            if s.needs_spread(s.expr, c):
                r = s.alloc("vector", f"sp{c}"); s.spread[c] = r
                s.op1(F.spread(r[1], s.mreg[c][1]), r, "mspread", s.mreg[c])
        val, vld = s.low(s.expr)
        s.final = s.alloc("mask", "fin"); s.op1(F.signs(s.final[1], vld[1]), s.final, "msigns", vld)
        s.val, s.vld = val, vld

    def needs_spread(s, n, c):
        if n[0] == "col": return n[1] == c
        return any(s.needs_spread(k, c) for k in R.kids(n))
    def d(s, name, body): s.defs.append((name, body))
    def alloc(s, kind, name):
        pool = s.fv if kind == "vector" else s.fm
        if not pool: raise Decline(f"{kind} registers exhausted")
        return (kind, pool.pop(0), name)
    def free(s, r):
        if r is None or r[2][:2] in ("kc", "ld", "vm", "sp"): return
        pool = s.fv if r[0] == "vector" else s.fm
        pool.append(r[1]); pool.sort()
    def K(s, v): return s.creg[F.u32(v)]
    def step(s, insn, dst, reads, body, eq):
        s.d(dst[2], body); s.steps.append(dict(insn=insn, dst=dst, reads=reads, eq=eq))
    def op1(s, insn, dst, g, a):
        s.step(insn, dst, [a], f"{g} {M(a)}", lambda f: f"eq1 {g} {f[1]} {M(a)} {M(dst)} {f[0]} (unfold {dst[2]} in refl)")
    def op2(s, insn, dst, g, a, b):
        s.step(insn, dst, [a, b], f"{g} {M(a)} {M(b)}", lambda f: f"eq2 {g} {f[2]} {f[3]} {M(a)} {M(b)} {M(dst)} {f[0]} {f[1]} (unfold {dst[2]} in refl)")
    def opc(s, insn, dst, o, sg, a, b):
        s.step(insn, dst, [a, b], f"mcmp {o} {sg} {M(a)} {M(b)}", lambda f: f"eq_cmp {o} {sg} {f[2]} {f[3]} {M(a)} {M(b)} {M(dst)} {f[0]} {f[1]} (unfold {dst[2]} in refl)")
    def ops(s, dst, m, t, f_):
        s.step(F.select(dst[1], m[1], t[1], f_[1]), dst, [m, t, f_], f"msel {M(m)} {M(t)} {M(f_)}",
               lambda f: f"eq_sel {f[3]} {f[4]} {f[5]} {M(m)} {M(t)} {M(f_)} {M(dst)} {f[0]} {f[1]} {f[2]} (unfold {dst[2]} in refl)")

    def E(s, n): return f"(e_{s.idx[id(n)]} {LK})"
    def V(s, n): return f"(ve_{s.idx[id(n)]} {LK})" if s.valid(n) else "true"
    def lem(s, name, concl, unf, proof):
        s.lemmas.append(f"{name} : {B} (off k : ℕ) → k < 16 → off % 16 ≡ 0 → {HYP} → {concl}\nunfolding {unf} bits_at\n{name} {A} {HA} =\n    {proof}\n")
    def P(s, n): return f"(p{s.idx[id(n)]} {A} {HA})"
    def Q(s, n): return f"(q{s.idx[id(n)]} {A} {HA})" if s.valid(n) else f"(unfold {s.K(-1)[2]} in b_const 4294967295 k hk omega)"

    def low(s, n):
        i = s.idx[id(n)]; kind = n[0]
        if kind == "col":
            c = n[1]; r = s.lreg[c]
            s.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {s.E(n)}", f"ld{c} e_{i}", f"b_wload c{c} off k hk")
            s.lem(f"q{i}", f"machine_lane size32 k {M(s.spread[c])} ≡ ones {s.V(n)}", f"sp{c} vm{c} ve_{i}", f"b_spread (mvmask v{c} off) k (nb v{c} (off + k)) hk (b_vmask v{c} off k hk al)")
            return r, s.spread[c]
        if kind == "const":
            r = s.K(n[1])
            s.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {s.E(n)}", f"{r[2]} e_{i}", f"b_wconst {F.u32(n[1])} k {gen.z(n[1])} hk omega refl")
            return r, s.creg.get(0xFFFFFFFF)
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
                s.lem(f"q{i}", f"machine_lane size32 k {M(v_)} ≡ ones {s.V(n)}", f"ve_{i}", s.Q(x_))
                return r, v_
            if not s.valid(a): return r, vb
            s.free(va); s.free(vb); v = s.alloc("vector", f"w{i}")
            s.op2(f"vpandd zmm{v[1]} zmm{va[1]} zmm{vb[1]}", v, "mvand", va, vb)
            s.lem(f"q{i}", f"machine_lane size32 k {M(v)} ≡ ones {s.V(n)}", f"w{i} ve_{i}",
                  f"b_vand {M(va)} {M(vb)} k {s.V(a)} {s.V(b)} hk {s.Q(a)} {s.Q(b)}")
            return r, v
        m = s.fused.get(id(n))
        t, f = (n[2][2] if m else n[2]), n[3]
        (rt, vt), (rf, vf) = s.low(t), s.low(f)
        c = n[1][1]; x, vm = s.lreg[c], s.mreg[c]
        X, Bt = f"(lane c{c} (off + k))", f"(nb v{c} (off + k))"
        hx, hb = f"(unfold ld{c} in b_load c{c} off k hk)", f"(unfold vm{c} in b_vmask v{c} off k hk al)"
        km = s.alloc("mask", f"t{i}"); raw_m = ("mask", km[1], f"rw{i}")
        if m:
            st, wd = m["start"], m["width"]
            rs, rw_ = s.K(st), s.K(wd)
            tmp = s.alloc("vector", f"s{i}")
            i1, i2, i3 = F.range_test(km[1], vm[1], tmp[1], x[1], rs[1], rw_[1])
            s.op2(i1, tmp, "msub", x, rs); s.opc(i2, raw_m, "before", "false", tmp, rw_); s.free(tmp)
            if s.mut == "null": s.op2(i3.replace(f"k{vm[1]} k{km[1]}", f"k{km[1]} k{km[1]}"), km, "mand", raw_m, raw_m)
            else: s.op2(i3, km, "mand", vm, raw_m)
            pred = f"(range_test false {Bt} {X} {st} {wd})"
            s.lem(f"t_{i}", f"has_bit {M(km)} k ≡ {pred}", f"t{i} rw{i} s{i}",
                  f"b_range {M(vm)} {M(x)} {M(rs)} {M(rw_)} k {Bt} {X} {st} {wd} hk {hb} {hx} (unfold {rs[2]} in b_const {st} k hk omega) (unfold {rw_[2]} in b_const {wd} k hk omega)")
            o = "true" if m["outer_gt"] else "false"; lo, hi = gen.z(m["lo"]), gen.z(m["hi"])
            inner = s.idx[id(n[2])]
            def fuse(T, T_, F2, F1):
                return (f"fuse_range {{A = {T}}} {o} {Bt} {Bt} {X} {X} {lo} {hi} {T_} {F2} {F1} false {st} {wd} "
                        f"(record {{ same_column = refl; same_validity = refl; shared_fallback = refl; x_i32 = vc{c}; lo_i32 = grind; hi_i32 = grind; "
                        f"nonempty = omega; unsigned_test = refl; start_is = refl; width_is = refl }})")
            fv = fuse("ℤ", s.E(t), s.E(n[2][3]), s.E(f)); fq = fuse("Bool", s.V(t), s.V(n[2][3]), s.V(f))
            sub_ = gen.dag_nodes(n[2][3])[0] + gen.dag_nodes(f)[0]
            uv = f" e_{inner}" + "".join(f" e_{s.idx[id(z)]}" for z in sub_)
            uq = (f" ve_{inner}" if s.valid(n[2]) else "") + "".join(f" ve_{s.idx[id(z)]}" for z in sub_ if s.valid(z))
        else:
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
        if m: sel = f"via_fuse ℤ u32of _ {s.E(n)} (cond {pred} {s.E(t)} {s.E(f)}) ({sel}) ({fv})"
        s.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {s.E(n)}", f"m{i} e_{i}{uv}", sel)
        v = s.creg.get(0xFFFFFFFF)
        if s.valid(n):
            s.free(vt); s.free(vf); v = s.alloc("vector", f"w{i}"); s.ops(v, km, vt, vf)
            sel = f"b_vselect {M(km)} {M(vt)} {M(vf)} k {pred} {s.V(t)} {s.V(f)} hk {ht} (λ _. {s.Q(t)}) (λ _. {s.Q(f)})"
            if m: sel = f"via_fuse Bool ones _ {s.V(n)} (cond {pred} {s.V(t)} {s.V(f)}) ({sel}) ({fq})"
            s.lem(f"q{i}", f"machine_lane size32 k {M(v)} ≡ ones {s.V(n)}", f"w{i} ve_{i}{uq}", sel)
        s.free(km)
        return r, v

def M(r): return f"({r[2]})" if r[2].startswith('kc') else f"({r[2]} {A} off)"

def Mi(r, i): return f"({r[2]})" if r[2].startswith('kc') else f"({r[2]} {A} {i})"
def key(r): return (r[0], r[1])
def fact(r, st, i): return f"{st}.{r[0]} {r[1]} ≡ {Mi(r, i)}"
def fn(r): return f"f{r[0][0]}{r[1]}"
KEEP = "k_rdi k_rsi k_rdx k_r8 k_r10 k_r11 k_rax k_rsp k_saved".split()
def keep(src=None): return "(record { " + "; ".join(f"{k} = {src + '.' + k if src else 'refl'}" for k in KEEP) + " })"
JP = "(out c0 c1 c2 c3 : List ℤ) (outv v0 v1 v2 v3 : List ℕ) (answer : List ℤ) (answer_v : List ℕ)"
JA = "out c0 c1 c2 c3 outv v0 v1 v2 v3 answer answer_v"
J = N.job(); SL = N.slices()
def code(ins, tail="[]"): return "".join(F.q(x) + " ∷ " for x in ins) + tail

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
        out.append(f"abbrev rest{n} : List Instruction → List Instruction\nrest{n} cont = {F.q(st[n]['insn'])} ∷ {nxt}")
    for n, (a, b) in enumerate(cuts):
        end = "cont" if b == len(st) else f"(rest{b} cont)"
        hyps = "".join(f" → {fact(r, 't', 'i')}" for r in live[n])
        nx = "".join(f" → {fact(r, 'u', 'i')}" for r in live[n + 1])
        wrote = set(); txt = ""; cur = {}
        g = lambda r: "refl" if key(r) in wrote else fn(r)
        for j in range(a, b):
            x = st[j]; d = x["dst"]; nxt = "cont" if j == len(st) - 1 else f"(rest{j+1} cont)"
            h = "hold_vec" if d[0] == "vector" else "hold_mask"
            txt += f"\n  {h} {{rest = {nxt}}} {d[1]} {Mi(d, 'i')} ({x['eq']([g(r) for r in x['reads']] + [cur.get(key(r), f'(t.{r[0]} {r[1]})') for r in x['reads']]).replace(' off)', ' i)')}) ("
            wrote.add(key(d)); cur[key(d)] = Mi(d, 'off')
        txt += f"\n  later _ {keep('kp')} kcx {' '.join(g(r) for r in live[n+1])}" + ")" * (b - a)
        out.append(f"chunk{n} {{𝓁}} : (entry : Entry) {JP} (cont : List Instruction) (base t : Registers) (c : Contents) (i : ℕ) → Keep base t → t.general rcx ≡ base.general rcx{hyps}\n"
                   f"  → ((u : Registers) → Keep base u → u.general rcx ≡ base.general rcx{nx} → Block {J} {end} u c)\n  → Block {J} (rest{a} cont) t c\n"
                   f"chunk{n} entry {JA} cont base t c i kp kcx {' '.join(map(fn, live[n]))} later ={txt}\n")
    return "\n".join(out)

CTX = (f"(entry : Entry) {JP} (n : ℕ) " + " ".join(f"(valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(4))
       + " (same_len : n % 16 ≡ 0) (length_out : length out ≡ n) " + " ".join(f"(length_c{k} : length c{k} ≡ n)" for k in range(4))
       + " (length_outv : length outv * 16 ≡ n) " + " ".join(f"(length_v{k} : length v{k} * 16 ≡ n)" for k in range(4))
       + f" (length_answer : length answer ≡ n) (answer_is : answer ≡ tab_rows n (rows {A})) (answer_v_is : answer_v ≡ tab_nat (n / 16) (words_of (bitsrow {A})))"
       + f" (known : IsEntry entry {SL})")
CN = f"entry {JA} n " + " ".join(f"valid_c{k}" for k in range(4)) + " same_len length_out " + " ".join(f"length_c{k}" for k in range(4)) + " length_outv " + " ".join(f"length_v{k}" for k in range(4)) + " length_answer answer_is answer_v_is known"

def finals(s):
    i = s.idx[id(s.expr)]
    vc = " ".join(f"(valid_c{k} (off + k) (omega (hk, room)))" for k in range(4))
    vp = " ".join(f"(valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(4))
    vm = "".join(f"vm_is{c} : {B} (off : ℕ) → mvmask v{c} off ≡ (vm{c} {A} off)\nunfolding vm{c}\nvm_is{c} {A} off = refl\n" for c in s.vcols)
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
tile_word : {B} (n off : ℕ) {vp} → off % 16 ≡ 0 → off + 16 ≤ n → {M(s.final)} ≡ word_of (bitsrow {A}) off
unfolding fin
tile_word {A} n off valid_c0 valid_c1 valid_c2 valid_c3 al room =
    b_word {M(s.vld)} off (bitsrow {A}) (λ k hk. b_signs {M(s.vld)} k {s.Q(s.expr) and s.V(s.expr)} hk {s.Q(s.expr).replace('hk al vc0 vc1 vc2 vc3', 'hk al ' + vc)})
"""
VC4 = "valid_c0 valid_c1 valid_c2 valid_c3"

def consts_t(s, st):
    return " × ".join(f"({fact(r, st, '0')})" for r in s.creg.values()) or "⊤"
def consts_v(xs): return "tt" if not xs else xs[0] if len(xs) == 1 else "(" + ", ".join(xs) + ")"
STACK = [("sc2", 0), ("sc3", 2), ("sov", 4)] + [(f"sv{k}", 6 + 2 * k) for k in range(4)]

def record(s):
    f = ["kept : saved s ≡ saved (registers_at entry)",
         "regs : (s.general rdi ≡ entry.general rdi) × (s.general rdx ≡ entry.general rdx) × (s.general r8 ≡ entry.general r8) × (s.general rsi ≡ n) × (s.general rax ≡ i) × (s.general rsp ≡ entry.general rsp) × (i ≤ n) × (i % 16 ≡ 0)",
         "has_c2 : s.general r10 ≡ c 11 0", "has_c3 : s.general r11 ≡ c 11 2"]
    f += [f"{nm} : c 11 {ix} ≡ element (on_stack entry 0) entry.memory {ix}" for nm, ix in STACK]
    f += [f"constants : {consts_t(s, 's')}"]
    f += [f"hc{k} : (j : ℕ) → c {k+1} j ≡ bits_at c{k} j" for k in range(4)]
    f += [f"hv{k} : (j : ℕ) → c {k+6} j ≡ get_or v{k} j 0" for k in range(4)]
    f += [f"filled : (j : ℕ) → j < i → c 0 j ≡ bits_at (tab_rows n (rows {A})) j", f"filledv : (w : ℕ) → w < i / 16 → c 5 w ≡ words_of (bitsrow {A}) w"]
    return f"record Prog (entry : Entry) (i : ℕ) (s : Registers) (c : Contents) {B} (n : ℕ) : Type 0 where\n" + "".join(f"  {x}\n" for x in f)
def carried(): return "".join(f" {nm} = ot 11 {ix} omega ∙ now.{nm};" for nm, ix in STACK) + "".join(f" hc{k} = λ j. ot {k+1} j omega ∙ now.hc{k} j; hv{k} = λ j. ot {k+6} j omega ∙ now.hv{k} j;" for k in range(4))

def loads(s, j): return [F.load_col(s.lreg[c][1], c, j) for c in s.cols] + [x for c in s.vcols for x in F.load_bits(s.mreg[c][1], c, j)]
def after(s, j, wide):
    return [F.store_tile(s.val[1], j)]
def tilecode(s, j, wide, cont): return code(loads(s, j) + [x["insn"] for x in s.steps] + after(s, j, wide), cont)

def tile(s, name, j, wide):
    """One tile at rax + 16j: loads, body, value store (and gather in the wide loop)."""
    o = "i" if j == 0 else f"(i + {16*j})"
    w = "(i / 16)" if j == 0 else f"((i + {16*j}) / 16)"
    G = "known.are_words, known.passes, now.regs, room, kb.k_rdi, kb.k_rdx, kb.k_r8, kb.k_r10, kb.k_r11, kb.k_rax, kb.k_rsp"
    opens = []
    for c in s.cols:
        extra = f", now.has_c{c}, now.sc{c}" if c >= 2 else ""
        opens.append(f"within {c+1} {o} (grind ({G}{extra}, length_c{c})) (")
    for c in s.vcols:
        opens.append(f"within 11 {6+2*c} (grind (known.passes, now.regs, kb.k_rsp, deep, word_rsp)) (")
        opens.append(f"within {c+6} {w} (grind ({G}, now.sv{c}, deep, word_rsp, length_v{c})) (")
    nc = len(s.consts)
    bind = "" if nc == 0 else "let z0 = zin in" if nc == 1 else "let (" + ", ".join(f"z{k}" for k in range(nc)) + ") = zin in"
    def ent(r):
        if r[2].startswith("kc"): return f"z{r[1]}"
        c = r[2][2:]
        if r[2].startswith("ld"): return f"(b_load_is {o} (c {int(c)+1}) c{c} {Mi(r, o)} now.hc{c} (unfold ld{c} in refl))"
        return f"(now.hv{c} {w} ∙ vm_is{c} {A} {o})"
    cont = f"({code(after(s, j, wide), 'cont')})"
    calls = [f"chunk0 {{𝓁}} entry {JA} {cont} s _ c {o} {keep()} refl " + " ".join(ent(r) for r in s.live[0])]
    for k in range(1, len(s.cuts)):
        nm = " ".join(map(fn, s.live[k]))
        calls.append(f"(λ u kp kx {nm}. chunk{k} {{𝓁}} entry {JA} {cont} s u c {o} kp kx {nm}")
    fns = " ".join(map(fn, s.live[-1]))
    calls.append(f"(λ u kp kx {fns}. {name}e {{𝓁}} entry {CN[6:]} cont i b0 s c now kb room acc old later u kp kx {fns}")
    word = f"({fn(s.final)} ∙ tile_word {A} n {o} {VC4} al2 room)"
    acc_in, acc_out, acc_p = "⊤", "u2.general rcx ≡ s.general rcx", "kx"
    cs = consts_v([fn(r) for r in s.creg.values()])
    close = ")" * (len(opens) + len(s.cuts))
    txt = "\n  ".join(opens + [bind] + calls)
    sig = f"""{CTX} (cont : List Instruction) (i : ℕ) (b0 s : Registers) (c : Contents) (now : Prog entry i b0 c {A} n) (kb : Keep b0 s)"""
    mid = f""" → {o} + 16 ≤ n → {acc_in} → ((j : ℕ) → j < {o} → c 0 j ≡ bits_at (tab_rows n (rows {A})) j)
  → ((u2 : Registers) (cc : Contents) → {' → '.join(f'(u2.general {r} ≡ b0.general {r})' for r in 'rdi rdx r8 rsi rax rsp r10 r11'.split())} → (saved u2 ≡ saved b0)
     → ({consts_t(s, 'u2')}) → ({acc_out}) → {fact(s.final, "u2", o)}
     → ((j : ℕ) → j < {o} + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j)
     → ((a j : ℕ) → 0 < a → cc a j ≡ c a j)
     → Block {J} cont u2 cc)"""
    pre = """let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in
  let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in
  let (_, _, _, _, _, _, _, al) = now.regs in"""
    ch = " ".join(f"(kp.k_{k} ∙ kb.k_{k})" for k in "rdi rdx r8 rsi rax rsp r10 r11 saved".split())
    return f"""
{name}e {{𝓁}} : {sig}{mid} → (u : Registers) → Keep s u → u.general rcx ≡ s.general rcx{''.join(f" → {fact(r, 'u', o)}" for r in s.live[-1])} → Block {J} {cont} u c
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

RN = "e_di e_dx e_8 e_si e_ax e_sp e_10 e_11 e_sv"
def nextprog(s, ni, filled, filledv, same=False):
    regs = "grind (now.regs, same_len, known.are_words, e_di, e_dx, e_8, e_si, e_ax, e_sp)"
    return (f"(record {{ kept = e_sv ∙ now.kept; regs = {regs}; has_c2 = e_10 ∙ now.has_c2 ∙ sym (ot 11 0 omega); has_c3 = e_11 ∙ now.has_c3 ∙ sym (ot 11 2 omega);{carried()} constants = zs; filled = {filled}; filledv = {filledv}; }})")

def loops(s):
    out = [tile(s, "tile", 0, False)]
    G = "known.are_words, known.passes, now.regs, e_ax, e_sp, deep, word_rsp"
    pre = "let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in\n  let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in\n  let (_, _, _, _, _, _, below, al) = now.regs in"
    sig = f"{CTX} (left i : ℕ) (s : Registers) (c : Contents) → n < i + left → Prog entry i s c {A} n"
    TC = code(F.store16(s.final[1]), 'RattleAssembly.Machine.label finish ∷ ' + code(F.EXIT))
    out.append(f"abbrev tcode : List Instruction\ntcode = {TC}")
    out.append(f"""
ntail {{𝓁}} : {CTX} (i : ℕ) (s u : Registers) (c cc : Contents) (now : Prog entry i s c {A} n) → i + 16 ≤ n
  → {' → '.join(f'u.general {r} ≡ s.general {r}' for r in 'rdi rdx r8 rsi rax rsp r10 r11'.split())} → saved u ≡ saved s
  → ({consts_t(s, 'u')}) → {fact(s.final, 'u', 'i')}
  → ((j : ℕ) → j < i + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j) → ((a j : ℕ) → 0 < a → cc a j ≡ c a j)
  → ((s2 : Registers) (d2 : Contents) → Prog entry (i + 16) s2 d2 {A} n → From {J} blocks s2 d2) → Block {J} tcode u cc
ntail {CN} i s u c cc now room {RN} zs fm fr ot back =
  {pre}
  within 11 4 (grind (known.passes, now.regs, e_sp, deep, word_rsp)) (
  within 5 (i / 16) (grind ({G}, now.sov, room, length_outv)) (
  back _ _ {nextprog(s, '', 'fr', f'(b_store16 (bitsrow {A}) i _ (cc 5) al (λ w hw. ot 5 w omega ∙ now.filledv w hw) (fm ∙ tile_word {A} n i {VC4} al room))')}))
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
    run (now.kept, tt,
      ((λ j hj.
        let st = now.filled j (omega (hj, done, count_i32 (length out), length_out)) in
        let sl : length answer ≡ length out = length_answer ∙ sym length_out in
        subst (λ m. c 0 j ≡ number_at (array (signed size32) m) answer j) sl
          (subst (λ xs. c 0 j ≡ bits_at xs j) (sym answer_is) st ∙ sym (number_i32 answer j)),
      (((λ w hw.
        let w_in : w < n / 16 = omega (hw, length_outv) in
        now.filledv w (omega (w_in, done)) ∙ sym (subst (λ xs. get_or xs w 0 ≡ words_of (bitsrow {A}) w) (sym answer_v_is)
          (get_or_tab_nat (n / 16) (words_of (bitsrow {A})) w w_in)))), tt))))),
  λ more.
    let room : i + 16 ≤ n = at_most_of_flag (i + 16) n (grind (more, now.regs, known.are_words)) in
    tile {{𝓁}} entry {CN[6:]} tcode i s (tested s 16) c now {keep()} now.constants room tt now.filled
    (λ u cc {RN} zs acc fm fr ot. ntail {{𝓁}} entry {CN[6:]} i s u c cc now room {RN} zs fm fr ot
      (λ s2 d2 nx. narrow {CN} left (i + 16) s2 d2 (omega enough) nx)))
""")
    if s.wide:
        for j in range(4): out.append(tile(s, f"wt{j}", j, True))
        b = [x["insn"] for x in s.steps]
        tailc = code(F.store64("ecx" if s.mut == "width" else "rcx") + ["label blocks"] + F.head(16, "finish") + loads(s, 0) + b + after(s, 0, False) + F.store16(s.final[1]) + ["label finish"] + F.EXIT)
        out.append(f"abbrev wc4 : List Instruction\nwc4 = {tailc}")
        for j in (3, 2, 1, 0):
            out.append(f"abbrev wg{j} : List Instruction\nwg{j} = {code(F.gather(s.final[1], j), f'wc{j+1}')}")
            out.append(f"abbrev wc{j} : List Instruction\nwc{j} = {tilecode(s, j, True, f'wg{j}')}")
        W_ = lambda d: f"(word_of (bitsrow {A}) {'i' if d == 0 else f'(i + {d})'})"
        pk = lambda m: W_(0) if m == 0 else f"(pack{m} " + " ".join(W_(16 * d) for d in range(m + 1)) + ")"
        back = f"((i2 : ℕ) (s2 : Registers) (c2_ : Contents) → i2 ≡ i + 64 → Prog entry i2 s2 c2_ {A} n → From {J} wide s2 c2_)"
        eqs_ = ' → '.join(f'u.general {r} ≡ s.general {r}' for r in 'rdi rdx r8 rsi rax rsp r10 r11'.split())
        keepv = "(λ w hw. ot 5 w omega ∙ now.filledv w hw)"
        for j in (3, 2, 1, 0):
            acc_in = "⊤" if j == 0 else f"t.general rcx ≡ {pk(j-1)}"
            o = "i" if j == 0 else f"(i + {16*j})"
            word = f"(fm ∙ tile_word {A} n {o} {VC4} (omega al) (omega room))"
            accn = word if j == 0 else f"(push_eq {16*j} (u.general rcx) (u.mask {s.final[1]}) {pk(j-1)} {W_(16*j)} (acc2 ∙ acc) {word})"
            g = (f"gat{j} {{𝓁}} : {CTX} (left i : ℕ) (s p u : Registers) (c cc : Contents) → n < i + left → i + 64 ≤ n → Prog entry i s c {A} n → {acc_in.replace('t.general','p.general')} → {back}\n"
                 f"  → {eqs_} → saved u ≡ saved s → ({consts_t(s, 'u')}) → u.general rcx ≡ p.general rcx → {fact(s.final, 'u', o)}\n"
                 f"  → ((j : ℕ) → j < {o} + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j) → ((a j : ℕ) → 0 < a → cc a j ≡ c a j) → Block {J} wg{j} u cc\n"
                 f"gat{j} {CN} left i s p u c cc enough room now acc back {RN} zs acc2 fm fr ot =\n  {pre}\n")
            if j < 3:
                pr = (f"(record {{ kept = now.kept; regs = now.regs; has_c2 = now.has_c2 ∙ sym (ot 11 0 omega); has_c3 = now.has_c3 ∙ sym (ot 11 2 omega);{carried()}"
                      + f" constants = now.constants; filled = λ j hj. fr j (omega hj); filledv = {keepv}; }})")
                kn = "(record { " + "; ".join(f"k_{k} = {e}" for k, e in zip("rdi rdx r8 rsi rax rsp r10 r11 saved".split(), RN.split())) + " })"
                # The next stage takes the accumulator before this gather and the gathered word separately.
                nx_ = f"(set_general rcx (u.mask {s.final[1]}) u)" if j == 0 else f"(pushed {16*j} (u.mask {s.final[1]}) u)"
                g += f"  stage{j+1} {{𝓁}} entry {CN[6:]} left i s {nx_} cc enough room {pr} {kn} zs (u.general rcx) (u.mask {s.final[1]}) refl {'tt' if j == 0 else '(acc2 ∙ acc)'} {word} (λ j hj. fr j (omega hj)) back\n"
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
            out.append(f"stage{j} {{𝓁}} : {CTX} (left i : ℕ) (s t : Registers) (c : Contents) → n < i + left → i + 64 ≤ n → Prog entry i s c {A} n → Keep s t → ({consts_t(s, 't')}) → {ain} → ((j : ℕ) → j < {o} → c 0 j ≡ bits_at (tab_rows n (rows {A})) j) → {back} → Block {J} wc{j} t c\n"
                    f"stage{j} {CN} left i s t c enough room now kt zt {an} old back =\n"
                    f"  wt{j} {{𝓁}} entry {CN[6:]} wg{j} i s t c now kt zt (omega room) tt old (λ u cc. gat{j} {{𝓁}} entry {CN[6:]} left i s t u c cc enough room now {ap_} back)\n")
        out.append(f"""
broad {{𝓁}} : {sig} → From {J} wide s c
broad {CN} zero i s c enough now = absurd (omega (now.regs, enough))
broad {CN} (suc left) i s c enough now =
  run
  ((λ taken. narrow {{𝓁}} entry {CN[6:]} (suc left) i (tested s 64) c enough (record {{ kept = now.kept; regs = now.regs; has_c2 = now.has_c2; has_c3 = now.has_c3; constants = now.constants; filled = now.filled; filledv = now.filledv;{''.join(f' {x} = now.{x};' for x in [y for y,_ in STACK]+[f'h{t}{k}' for t in 'cv' for k in range(4)])} }})),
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
      within 11 0 (grind known.passes) (within 11 2 (grind known.passes) (
        {'broad' if s.wide else 'narrow'} {{𝓁}} entry out.old c0.now c1.now c2.now c3.now outv.old v0.now v1.now v2.now v3.now answer answer_v (length out.old)
        {' '.join(f"(λ j hj. valid.{'1.'*(k+1)}0.1 j (grind (hj, same)))" for k in range(4))}
        aligned refl {' '.join(['(grind (len0, len1, len2, len3))']*4)} lenov lenv0 lenv1 lenv2 lenv3
        (length_tab_rows (length out.old) wanted) refl refl known (suc (length out.old)) 0 _ _ (grind known.passes) (record {{
          kept = refl; registers_placeholder
        }})));
  }}
""".replace("registers_placeholder", "regs = grind (known.passes, same); has_c2 = refl; has_c3 = refl; "
        + "".join(f"{nm} = grind (known.holds 11 {ix}); " for nm, ix in STACK) + f"constants = {cs}; "
        + "".join(f"hc{k} = λ _. refl; hv{k} = λ _. refl; " for k in range(4)) + "filled = λ j hj. absurd (omega hj); filledv = λ w hw. absurd (omega hw);")

def program(s):
    p = ["mov r10 (at rsp 8)", "mov r11 (at rsp 24)"]
    for i, v in enumerate(s.consts): p += [f"mov eax (imm {v})", f"vpbroadcastd zmm{i} eax"]
    p.append("mov rax (imm 0)")
    b = [x["insn"] for x in s.steps]
    if s.wide:
        p += ["label wide"] + F.head(64, "blocks")
        for j in range(4): p += loads(s, j) + b + after(s, j, True) + F.gather(s.final[1], j)
        p += F.store64("ecx" if s.mut == "width" else "rcx")
    p += ["label blocks"] + F.head(16, "finish") + loads(s, 0) + b + after(s, 0, False) + F.store16(s.final[1]) + ["label finish"] + F.EXIT
    return p

def pubnames(mod): return re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (HERE / "logic" / f"{mod}.antt").read_text(), re.M)

def emit(s, out):
    low = SimpleNamespace(steps=[], consts=[], frame_slot={}, impl=s.expr, expr=s.expr, null_cols=[], vmask={}, load_base=0, insns=[], value_reg=0, final_mask=1,
                          spec_order=s.order, spec_index=s.idx, sval=s.sval)
    lab = ", wide" if s.wide else ""
    rt = N.emit_main_rt(s.expr, low)
    rt = rt.replace("blocks, finish, cut0", "blocks, finish" + lab).replace("vpcmpltd, sub,", "vpcmpltd, sub, shl, vpcmpltud, ecx, vpmulld,")
    rt = re.sub(r"machine_code \[.*?\n        \]", lambda _: "machine_code [\n" + ",\n".join("            " + x for x in program(s)) + "\n        ]", rt, flags=re.S)
    sp = N.emit_specs(s.expr, low).replace("abbrev pub cut0 : ℕ\ncut0 = 2\n", "abbrev pub wide : ℕ\nwide = 2\n" if s.wide else "")
    hd = N.header(s.expr, low).replace(", cut0", lab).replace("use modulo-lt", "use modulo-lt, modulo-mul").replace("◌-ℤ◌, ⊤", "◌-ℤ◌, ◌*ℤ◌, ⊤")
    hd += f"from CaseBlocks.Base use {', '.join(pubnames('Base'))}\nfrom CaseBlocks.Blocks use {', '.join(pubnames('Blocks'))}\n"
    nb = N.HELPERS[N.HELPERS.index("nb_after :"):N.HELPERS.index("nb_at :")]
    fits = N.fits_block(low)[0].replace("wrapped_fits", "wrap32_fits")
    defs = "".join((f"unfoldable {nm} : ℕ\n{nm} = {bd}\n" if nm.startswith("kc") else f"unfoldable {nm} : {B} → ℕ → ℕ\n{nm} {A} off = {bd}\n") for nm, bd in s.defs)
    pr = "\n".join([hd, nb, N.rust_proofs(s.expr, low), fits, defs, *s.lemmas, finals(s), record(s), body(s), loops(s), entry(s)])
    out.mkdir(parents=True, exist_ok=True)
    for f, t in (("main.rt", rt), ("specs.antt", sp), ("invariants.antt", N.emit_invariants()), ("proofs.antt", pr)): (out / f).write_text(t)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("case"); ap.add_argument("out")
    ap.add_argument("--wide", action="store_true"); ap.add_argument("--rule", action="store_true"); ap.add_argument("--mutate")
    a = ap.parse_args()
    e = json.loads(Path(a.case).read_text()); e = e["expr"] if isinstance(e, dict) else e
    try:
        s = C(e, a.wide, a.rule, a.mutate); emit(s, Path(a.out))
    except Decline as d:
        print(json.dumps({"declined": str(d)})); sys.exit(3)
    print(json.dumps({"steps": len(s.steps), "fused": len(s.fused), "consts": len(s.consts)}))
if __name__ == "__main__": main()
