#!/usr/bin/env python3
"""simpfix_p_tail: simpfix+P with wide_perstep's O(1)-tail per-step proof structure.

Identical lowering and identical emitted assembly (main.rt) to codegen_opts/opt.py
with opt_p=True. Only the proof structure in proofs.antt changes:
  1. CHUNK = 1 (one chunk per instruction, instead of CHUNK = 2)
  2. Continuation tail parameter: chunk_n's cont starts right after its own
     instruction (Block J (insn_n :: cont) t c -> ... -> Block J cont u c),
     instead of carrying rest_{n+1}..rest_{N-1} inside chunk_n's type/body.
  3. Per-step piece_j lemmas factoring out each instruction's semantic equality
     proof from chunk_j.
"""
import sys
from pathlib import Path

H = Path(__file__).resolve().parent
for p in (H.parent / "lib", H.parent / "gpr_spill_fix", H.parent / "codegen_opts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import gpr as G
import opt as O
from compose import A, B, M, Mi, key, fact, fn, JP, JA, J, after, consts_t, consts_v, N

def q(ins):
    return G.q(ins)

def pieces(s):
    """Emit standalone piece_j lemmas for every body step, outside chunk_j."""
    out = []
    for j, x in enumerate(s.steps):
        d = x["dst"]
        rds = x["reads"]
        xs = [f"x{k}" for k in range(len(rds))]
        hs = [f"h{k}" for k in range(len(rds))]
        hyps = "".join(f" → {xs[k]} ≡ {M(rds[k])}" for k in range(len(rds)))
        raw = x["raw"](xs)
        eqt = x["eq"](hs + xs)
        params = f" ({' '.join(xs)} : ℕ)" if xs else ""
        args_l = (" " + " ".join(xs)) if xs else ""
        hs_l = (" " + " ".join(hs)) if hs else ""
        out.append(
            f"piece_{j} : {B} (off : ℕ){params}{hyps} → {raw} ≡ {M(d)}\n"
            f"piece_{j} {A} off{args_l}{hs_l} =\n  {eqt}\n"
        )
    return "\n".join(out)

def body_tail(s):
    """Per-step (CHUNK=1) body chunks with O(1) continuation tail."""
    st = s.steps
    cuts = [(j, j + 1) for j in range(len(st))]
    live = [set() for _ in range(len(cuts) + 1)]
    live[-1] = {key(s.val), key(s.final)} | {key(r) for r in s.creg.values()}
    for n in range(len(cuts) - 1, -1, -1):
        need = set(live[n + 1])
        x = st[n]
        need.discard(key(x["dst"]))
        need.update(key(r) for r in x["reads"])
        live[n] = need
    cur = {key(r): r for r in list(s.creg.values()) + list(s.lreg.values()) + list(s.mreg.values()) + list(s.greg.values())}
    states = [dict(cur)]
    for x in st:
        cur[key(x["dst"])] = x["dst"]
        states.append(dict(cur))
    s.cuts = cuts
    s.live = [[states[n][k] for k in sorted(lv)] for n, lv in enumerate(live)]

    kt = O.keep_type(s)
    keep_rec_kp = O.keep_rec(s, "kp")

    out = [pieces(s)]
    for n in range(len(st) - 1, -1, -1):
        nxt = "cont" if n == len(st) - 1 else f"(rest{n+1} cont)"
        out.append(f"abbrev rest{n} : List Instruction → List Instruction\nrest{n} cont = {q(st[n]['insn'])} ∷ {nxt}")
    for n, (a, b) in enumerate(cuts):
        assert b - a == 1
        x = st[a]
        d = x["dst"]
        start = f"({q(x['insn'])} ∷ cont)"
        end = "cont"
        hyps = "".join(f" → {fact(r, 't', 'i')}" for r in s.live[n])
        nx = "".join(f" → {fact(r, 'u', 'i')}" for r in s.live[n + 1])
        g = lambda r: "refl" if key(r) == key(d) else fn(r)
        rd = [f"(t.{r[0]} {r[1]})" for r in x["reads"]]
        raw = x["raw"](rd).replace(" off)", " i)")
        pargs = (" " + " ".join(rd)) if rd else ""
        hargs = (" " + " ".join(fn(r) for r in x["reads"])) if x["reads"] else ""
        eqt = f"(piece_{a} {A} i{pargs}{hargs})"
        op_ = x["insn"].split()[0]
        fl = op_ in ("and", "or", "andn")
        h = "step_genf" if fl else {"vector": "step_vec", "mask": "step_mask", "general": "step_gen"}[d[0]]
        S_ = "t"
        txt = f"\n  {h} {{rest = cont}} {S_} {d[1]} {raw} {Mi(d, 'i')} {eqt} ("
        if fl:
            S_ = f"(gflags {raw} {S_})"
        S_ = f"(set_{d[0]} {d[1]} {Mi(d, 'i')} {S_})"
        txt += f"\n  later {S_} {keep_rec_kp} kcx {' '.join(g(r) for r in s.live[n+1])})"
        out.append(
            f"chunk{n} {{𝓁}} : (entry : Entry) {JP} (cont : List Instruction) (base t : Registers) (c : Contents) (i : ℕ) → {kt} base t → t.general rcx ≡ base.general rcx{' → t.flags ≡ base.flags' if n == 0 else ''}{hyps}\n"
            f"  → ((u : Registers) → {kt} base u → u.general rcx ≡ base.general rcx{nx} → Block {J} {end} u c)\n"
            f"  → Block {J} {start} t c\n"
            f"chunk{n} entry {JA} cont base t c i kp kcx {'kfl ' if n == 0 else ''}{' '.join(map(fn, s.live[n]))} later ={txt}\n"
        )
    return "\n".join(out)

def tile_tail(s, name, j, wide):
    """Same as opt.opt_tile, except chunk_k receives tail(k+1) instead of post-body cont."""
    o = "i" if j == 0 else f"(i + {16*j})"
    w = "(i / 16)" if j == 0 else f"((i + {16*j}) / 16)"
    kt = O.keep_type(s)
    eq_regs = O.opt_eq_regs(s)
    G_hyp = "known.are_words, known.passes, now.regs, room, " + ", ".join(f"kb.k_{r}" for r in eq_regs) + ", now.kept"
    opens = []
    for c in s.cols:
        extra = f", now.has_c{c}, now.sc{c}" if c >= 2 else ""
        opens.append(f"within {c+1} {o} (grind ({G_hyp}{extra}, length_c{c})) (")
    for c in G.order(s):
        if c in s.vreg_map:
            opens.append(f"within {c+6} {w} (grind ({G_hyp}, now.has_v{c}, now.sv{c}, deep, word_rsp, length_v{c})) (")
        else:
            opens.append(f"within 11 {6+2*c} (grind (known.passes, now.regs, kb.k_rsp, deep, word_rsp)) (")
            opens.append(f"within {c+6} {w} (grind ({G_hyp}, now.sv{c}, deep, word_rsp, length_v{c})) (")
    nc = len(s.consts)
    bind = "" if nc == 0 else "let z0 = zin in" if nc == 1 else "let (" + ", ".join(f"z{k}" for k in range(nc)) + ") = zin in"
    def ent(r):
        if r[2].startswith("kc"): return f"z{r[1]}"
        c = r[2][2:]
        if r[2].startswith("ld"): return f"(b_load_is {o} (c {int(c)+1}) c{c} {Mi(r, o)} now.hc{c} (unfold ld{c} in refl))"
        return f"(now.hv{c} {w} ∙ {r[2][:2]}_is{c} {A} {o})"
    cont = f"({G.code(after(s, j, wide), 'cont')})"
    nsteps = len(s.steps)
    tail = lambda k: cont if k >= nsteps else f"(rest{k} {cont})"
    calls = [f"chunk0 {{𝓁}} entry {JA} {tail(1)} s _ c {o} {O.keep_rec(s)} refl refl " + " ".join(ent(r) for r in s.live[0])]
    for k in range(1, len(s.cuts)):
        nm = " ".join(map(fn, s.live[k]))
        calls.append(f"(λ u kp kx {nm}. chunk{k} {{𝓁}} entry {JA} {tail(k+1)} s u c {o} kp kx {nm}")
    fns = " ".join(map(fn, s.live[-1]))
    calls.append(f"(λ u kp kx {fns}. {name}e {{𝓁}} entry {G.CN[6:]} cont i b0 s c now kb room acc old later u kp kx {fns}")
    cs = consts_v([fn(r) for r in s.creg.values()])
    close = ")" * (len(opens) + len(s.cuts))
    txt = "\n  ".join(opens + [bind] + calls)
    sig = f"{G.CTX} (cont : List Instruction) (i : ℕ) (b0 s : Registers) (c : Contents) (now : Prog entry i b0 c {A} n) (kb : {kt} b0 s)"
    eq_types = " → ".join(f"(u2.general {r} ≡ b0.general {r})" for r in eq_regs)
    mid = f""" → {o} + 16 ≤ n → ⊤ → ((j : ℕ) → j < {o} → c 0 j ≡ bits_at (tab_rows n (rows {A})) j)
  → ((u2 : Registers) (cc : Contents) → {eq_types}
     → ({consts_t(s, 'u2')}) → (u2.general rcx ≡ s.general rcx) → {fact(s.final, "u2", o)}
     → ((j : ℕ) → j < {o} + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j)
     → ((a j : ℕ) → 0 < a → cc a j ≡ c a j)
     → Block {J} cont u2 cc)"""
    hoisted_regs = {h[2] for h in s.hoisted}
    n_regs_tuple = 8 - ("rdx" in hoisted_regs) - ("r8" in hoisted_regs)
    unders = ", ".join(["_"] * (n_regs_tuple - 1) + ["al"])
    pre = f"""let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in
  let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in
  let ({unders}) = now.regs in"""
    ch = " ".join(f"(kp.k_{r} ∙ kb.k_{r})" for r in eq_regs)
    return f"""
{name}e {{𝓁}} : {sig}{mid} → (u : Registers) → {kt} s u → u.general rcx ≡ s.general rcx{''.join(f" → {fact(r, 'u', o)}" for r in s.live[-1])} → Block {J} {cont} u c
{name}e {G.CN} cont i b0 s c now kb room acc old later u kp kx {fns} =
  {pre}
  let al2 : {o} % 16 ≡ 0 = omega al in
  within 0 {o} (grind ({G_hyp}, kp.k_rdi, kp.k_rax)) (
  later _ _ {ch} {cs} kx {fn(s.final)}
    (tile_rows {A} n {o} (u.vector {s.val[1]}) (c 0) {G.VC4} al2 room old {fn(s.val)}) (λ a j ha. other_area a j _ c ha))

{name} {{𝓁}} : {sig} (zin : {consts_t(s, 's')}){mid}
  → Block {J} ({O.opt_tilecode(s, j, wide, 'cont')}) s c
{name} {G.CN} cont i b0 s c now kb zin room acc old later =
  {pre}
  {txt}{close}
"""

def emit_tail(s, outdir):
    orig_body = O.opt_body
    orig_tile = O.opt_tile
    O.opt_body = body_tail
    O.opt_tile = tile_tail
    try:
        return O.opt_emit(s, outdir)
    finally:
        O.opt_body = orig_body
        O.opt_tile = orig_tile
