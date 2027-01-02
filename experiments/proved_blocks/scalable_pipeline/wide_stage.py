#!/usr/bin/env python3
"""Parametric K-input (K >= 4) AVX-512 nullable stage compiler & proof emitter.

Extends improved_opt (fix_ab) + opt_tail (O(1)-tail per-step proofs) from fixed NCOL=4
to arbitrary K >= 4 (tested K=4..8) without modifying Rattle or any CaseBlocks .antt library.

Architecture (inspired by Rideau & Leroy CC 2010 untrusted-allocator + verified-checker):
  - c0..c3 keep their fast pointer registers (rdx, r8, r10, r11).
  - c4..c{K-1} load their base pointer on demand from caller stack args into scratch r9
    at the start of each 16-row tile before validity loads or body steps use r9.
  - v0..v{K-1} reuse gpr_spill_fix's 6-GPR pool + k5..k7 mask spill/reload and opt_p hoisting.
  - emit_nullable.py is already parametric in NCOL = K.
"""
import re
import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (
    PB / "register_pressure_review",
    PB / "scale",
    PB / "codegen_opts",
    PB / "gpr_spill_fix",
    PB / "lib",
    PB.parent / "verified_compiler",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import emit_nullable as N
import fragments as F
import rule as R
import compose as K0
import gpr as G
import simp as SP
import opt as O
import improved_opt as IO
from rule import Decline

gen = N.gen


def k_params(K: int):
    """Compute all K-dependent ABI offsets, area indices, and AnTT binder strings."""
    assert K >= 4, f"K must be >= 4, got {K}"
    outv_area = K + 1
    v_area = lambda c: K + 2 + c
    local_area = 2 * K + 2
    args_area = 2 * K + 3

    c_slot = lambda c: 2 * (c - 2)
    ov_slot = 2 * (K - 2)
    v_slot = lambda c: 2 * (K - 1 + c)

    coff = lambda c: G.SHIFT + 8 + 16 * (c - 2)
    ovoff = G.SHIFT + 8 + 16 * (K - 2)
    voff = lambda c: G.SHIFT + 8 + 16 * (K - 1 + c)

    cs = " ".join(f"c{k}" for k in range(K))
    vs = " ".join(f"v{k}" for k in range(K))
    bs = " ".join(f"b{k}" for k in range(K))
    A = f"{cs} {vs}"
    S = f"{cs} {bs}"
    B = f"({cs} : List ℤ) ({vs} : List ℕ)"
    SB = f"({cs} : ℤ) ({bs} : Bool)"
    L = lambda t: " ".join([f"(lane c{k} ({t}))" for k in range(K)] + [f"(nb v{k} ({t}))" for k in range(K)])
    LK = L("off + k")
    HYP = " ".join(f"(vc{k} : I32 (lane c{k} (off + k)))" for k in range(K))
    HA = "off k hk al " + " ".join(f"vc{k}" for k in range(K))

    JP = f"(out {cs} : List ℤ) (outv {vs} : List ℕ) (answer : List ℤ) (answer_v : List ℕ)"
    JA = f"out {cs} outv {vs} answer answer_v"
    _old_n, _old_g = N.NCOL, gen.NCOL
    N.NCOL = gen.NCOL = K
    try:
        J = N.job()
        SL = N.slices()
    finally:
        N.NCOL, gen.NCOL = _old_n, _old_g
    VC = " ".join(f"valid_c{k}" for k in range(K))
    FIT = " ".join(f"(fit_v{k} : (w : ℕ) → w < length v{k} → get_or v{k} w 0 < 2 ^ 16)" for k in range(K))
    FITN = " ".join(f"fit_v{k}" for k in range(K))
    TW = f"{VC} {FITN} " + " ".join(f"length_v{k}" for k in range(K))

    CTX = (
        f"(entry : Entry) {JP} (n : ℕ) "
        + " ".join(f"(valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(K))
        + " (same_len : n % 16 ≡ 0) (length_out : length out ≡ n) "
        + " ".join(f"(length_c{k} : length c{k} ≡ n)" for k in range(K))
        + " (length_outv : length outv * 16 ≡ n) "
        + " ".join(f"(length_v{k} : length v{k} * 16 ≡ n)" for k in range(K))
        + f" (length_answer : length answer ≡ n) (answer_is : answer ≡ tab_rows n (rows {A})) (answer_v_is : answer_v ≡ tab_nat (n / 16) (words_of (bitsrow {A})))"
        + f" (known : IsEntry entry {SL}) {FIT}"
    )
    CN = (
        f"entry {JA} n {VC} same_len length_out "
        + " ".join(f"length_c{k}" for k in range(K))
        + " length_outv "
        + " ".join(f"length_v{k}" for k in range(K))
        + f" length_answer answer_is answer_v_is known {FITN}"
    )

    STACK = (
        [(f"sc{c}", c_slot(c)) for c in range(2, K)]
        + [("sov", ov_slot)]
        + [(f"sv{c}", v_slot(c)) for c in range(K)]
    )

    return SimpleNamespace(
        K=K, outv_area=outv_area, v_area=v_area, local_area=local_area, args_area=args_area,
        c_slot=c_slot, ov_slot=ov_slot, v_slot=v_slot,
        coff=coff, ovoff=ovoff, voff=voff,
        A=A, S=S, B=B, SB=SB, L=L, LK=LK, HYP=HYP, HA=HA,
        JP=JP, JA=JA, J=J, SL=SL, VC=VC, FIT=FIT, FITN=FITN, TW=TW,
        CTX=CTX, CN=CN, STACK=STACK,
    )


def validate_k(e, K: int):
    if e[0] == "col":
        if not 0 <= e[1] < K:
            raise Decline(f"column {e[1]} out of range for K={K}")
    elif e[0] == "const":
        if not F.MIN <= e[1] <= F.MAX:
            raise Decline("constant outside i32")
    elif e[0] == "if":
        if e[1][0] not in ("gt", "lt"):
            raise Decline("unknown test")
        validate_k(["col", e[1][1]], K)
        validate_k(["const", e[1][2]], K)
    elif e[0] not in F.ARITH:
        raise Decline("unknown operator")
    for ch in R.kids(e):
        validate_k(ch, K)


def _safe_free_spill_mask(s):
    if not s.kspill and not getattr(s, "kspill_started", False):
        s.kspill_started = True
        used = set(s.mreg[c][1] for c in s.mreg)
        s.kspill = [k for k in (7, 6, 5) if k not in used]
    for k in s.kspill:
        if k in s.fm and all(not (l[0] == "k" and l[1] == k) for l in s.loc.values()):
            return k
    return None

G.C.free_spill_mask = _safe_free_spill_mask
G.SPACE["vpbroadcastd"] = "RattleAssembly.Mnemonics.Vectors."

def _patch_globals_for_k(kp):
    """Temporarily set N.NCOL and K0/G/SP/O module globals for K columns."""
    saved = {}
    def _set(mod, attr, val):
        saved[(mod, attr)] = getattr(mod, attr)
        setattr(mod, attr, val)

    _set(N, "NCOL", kp.K)
    _set(gen, "NCOL", kp.K)
    _set(N, "SHIFT", 0)

    def _M(r):
        return r[2] if r[2].startswith("kc") else f"({r[2]} {kp.A} off)"
    def _Mi(r, o):
        return r[2] if r[2].startswith("kc") else f"({r[2]} {kp.A} {o})"
    def _fact(r, s, o):
        return f"{s}.{r[0]} {r[1]} ≡ {_Mi(r, o)}"
    def _val_k(e):
        validate_k(e, kp.K)

    for mod in (K0, G, SP, O):
        for attr, val in (
            ("A", kp.A), ("S", kp.S), ("B", kp.B), ("SB", kp.SB),
            ("L", kp.L), ("LK", kp.LK), ("HYP", kp.HYP), ("HA", kp.HA),
            ("JP", kp.JP), ("JA", kp.JA), ("J", kp.J), ("SL", kp.SL),
            ("VC4", kp.VC), ("STACK", kp.STACK),
            ("M", _M), ("Mi", _Mi), ("fact", _fact),
            ("validate", _val_k),
        ):
            if hasattr(mod, attr):
                _set(mod, attr, val)

    _set(G, "FIT", kp.FIT)
    _set(G, "FITN", kp.FITN)
    _set(G, "TW", kp.TW)
    _set(G, "CTX", kp.CTX)
    _set(G, "CN", kp.CN)
    _set(G, "voff", kp.voff)
    _set(F, "OVOFF", kp.ovoff - G.SHIFT)
    _set(F, "voff", lambda c: kp.voff(c) - G.SHIFT)

    _vcs = " ".join(f"vc{j}" for j in range(kp.K))
    _lvs = " ".join(f"(length_v{j} : length v{j} * 16 ≡ n)" for j in range(kp.K))
    _lvns = " ".join(f"length_v{j}" for j in range(kp.K))

    def _qlem(self, name, concl, unf, proof):
        qsig = f"{kp.B} (n off k : ℕ) → k < 16 → off % 16 ≡ 0 → off + 16 ≤ n → {kp.HYP} → {kp.FIT} → {_lvs}"
        qargs = f"{kp.A} n off k hk al room {_vcs} {kp.FITN} {_lvns}"
        al_ = " ".join(nm for nm in getattr(self, "alias", {}) if nm not in unf.split())
        self.lemmas.append(f"{name} : {qsig} → {concl}\nunfolding {unf} {al_ + ' ' if al_ else ''}bits_at\n{name} {qargs} =\n    {proof}\n")

    def _Q(self, n):
        return f"(q{self.idx[id(n)]} {kp.A} n off k hk al room {_vcs} {kp.FITN} {_lvns})"

    _set(SP.SimpC, "qlem", _qlem)
    _set(SP.SimpC, "Q", _Q)

    return saved


def _restore_globals(saved):
    for (mod, attr), val in saved.items():
        setattr(mod, attr, val)


def compile_wide_stage(expr, K: int, max_steps: int = 250, opt_c: bool | None = None):
    """Compile expr as a K-input stage using ImprovedOptC (fix_ab). Returns (s, kp) or None."""
    import os as _os
    if opt_c is None:
        opt_c = _os.environ.get("RATTLE_STAGE_OPT_C", "0") == "1"
    kp = k_params(K)
    saved = _patch_globals_for_k(kp)
    try:
        s = IO.recover_improved(expr, fix_a=True, fix_b=True, opt_c=opt_c)
        if len(s.uses) > len(G.POOL):
            return None
        if len(s.steps) > max_steps:
            return None
        _reassign_hoisted_k(s, kp)
        return s, kp
    except Exception:
        return None
    finally:
        _restore_globals(saved)


def _reassign_hoisted_k(s, kp):
    """Recompute s.hoisted / s.vreg_map / s.outv_reg / s.extra_keep using K-specific stack slots."""
    s.hoisted = []
    s.vreg_map = {}
    s.outv_reg = None
    s.extra_keep = []
    if not s.opt_p:
        return
    used_cols = set(s.cols)
    col_reg = {0: "rdx", 1: "r8", 2: "r10", 3: "r11"}
    free_regs = [col_reg[c] for c in (2, 3, 1, 0) if c not in used_cols]
    used_pool_n = len(s.pool) if getattr(s, "spills", 0) > 0 else max(1, s.peak)
    touched = set()
    for st in s.steps:
        for r in [st["dst"]] + st["reads"]:
            if r[0] == "general":
                touched.add(r[1])
    for r in s.greg.values():
        touched.add(r[1])
    if s.final is not None:
        touched.add(s.final[1])
    touched.add("r9")
    pool_free = [r for r in reversed(s.pool[used_pool_n:]) if r not in touched]
    free_regs.extend(pool_free)

    targets = [("v", c, kp.v_slot(c), kp.voff(c)) for c in s.vcols]
    targets.append(("outv", None, kp.ov_slot, kp.ovoff))
    for kind, c, slot, off in targets:
        if not free_regs:
            break
        reg = free_regs.pop(0)
        s.hoisted.append((kind, c, reg, slot, off))
        if kind == "v":
            s.vreg_map[c] = reg
        else:
            s.outv_reg = reg
    if s.outv_reg is None and s.final[1] == "r9" and any(h[2] == "rbx" for h in s.hoisted):
        s.hoisted = [h for h in s.hoisted if h[2] != "rbx"]
        s.vreg_map = {h[1]: h[2] for h in s.hoisted if h[0] == "v"}
        s.outv_reg = next((h[2] for h in s.hoisted if h[0] == "outv"), None)
    s.extra_keep = [h[2] for h in s.hoisted if f"k_{h[2]}" not in G.KEEP]
    s.opt_stats["p_hoisted"] = len(s.hoisted)


def _wide_loads(s, j, kp):
    """Emit tile data & validity loads for K >= 4 columns.
    c0..c3 load from rdx/r8/r10/r11; c4..c{K-1} load ptr from stack into scratch r9 first.
    """
    out = []
    for c in s.cols:
        if c < 4:
            out.append(F.load_col(s.lreg[c][1], c, j))
        else:
            out.append(f"mov r9 (at rsp {kp.coff(c)})")
            out.append(f"vmovdqu32 zmm{s.lreg[c][1]} (indexed r9 rax 4 {64 * j})")
    for c in G.order(s):
        t = s.greg[c][1] if c in s.greg else s.pool[0]
        if c in s.vreg_map:
            reg = s.vreg_map[c]
            out += [f"movzx {G.r32(t)} (word (indexed {reg} {G.IDX} 1 {2 * j}))"]
            if c in s.mreg:
                out.append(f"kmovq k{s.mreg[c][1]} {t}")
        else:
            out += [
                f"mov {t} (at rsp {kp.voff(c)})",
                f"movzx {G.r32(t)} (word (indexed {t} {G.IDX} 1 {2 * j}))",
            ]
            if c in s.mreg:
                out.append(f"kmovq k{s.mreg[c][1]} {t}")
    return out


def _wide_store(s, t, w, step, lab, kp):
    reg = "rcx" if w == 64 else G.r16(t)
    if s.outv_reg is not None:
        return [
            f"mov (indexed {s.outv_reg} {G.IDX} 1 0) {reg}",
            f"lea rax (at rax {step})",
            f"lea {G.IDX} (at {G.IDX} {step // 8})",
            f"jmp {lab}",
        ]
    sc = "r9" if t != "r9" or w == 64 else "rbx"
    return [
        f"mov {sc} (at rsp {kp.ovoff})",
        f"mov (indexed {sc} {G.IDX} 1 0) {reg}",
        f"lea rax (at rax {step})",
        f"lea {G.IDX} (at {G.IDX} {step // 8})",
        f"jmp {lab}",
    ]


def _wide_program(s, kp):
    p = O.opt_prologue(s)
    for i, v in enumerate(s.consts):
        p += [f"mov eax (imm {v})", f"vpbroadcastd zmm{i} eax"]
    p.append("mov rax (imm 0)")
    p += ["label wide"] + F.head(64, "blocks")
    for j in range(4):
        p += _wide_loads(s, j, kp) + [x["insn"] for x in s.steps] + [F.store_tile(s.val[1], j)] + G.gather(s.final[1], j)
    p += _wide_store(s, s.final[1], 64, 64, "wide", kp)
    p += ["label blocks"] + F.head(16, "finish")
    p += _wide_loads(s, 0, kp) + [x["insn"] for x in s.steps] + [F.store_tile(s.val[1])]
    p += _wide_store(s, s.final[1], 16, 16, "blocks", kp) + ["label finish"] + G.epilogue(s.mut)
    return p


def _wide_record(s, kp):
    hoisted_regs = {h[2] for h in s.hoisted}
    reg_parts = ["(s.general rdi ≡ entry.general rdi)"]
    if "rdx" not in hoisted_regs:
        reg_parts.append("(s.general rdx ≡ entry.general rdx)")
    if "r8" not in hoisted_regs:
        reg_parts.append("(s.general r8 ≡ entry.general r8)")
    reg_parts += [
        "(s.general rsi ≡ n)",
        "(s.general rax ≡ i)",
        "(s.general rsp ≡ entry.general rsp - 64)",
        "(i ≤ n)",
        "(i % 16 ≡ 0)",
    ]
    f = [f"kept : s.general {G.IDX} ≡ i / 8"] + [
        f"sv_{r} : c {kp.local_area} {G.SLOT0 + k} ≡ entry.general {r}" for k, r in enumerate(G.SAVED)
    ]
    f.append("regs : " + " × ".join(reg_parts))
    if not s.opt_p or 2 in s.cols:
        f.append(f"has_c2 : s.general r10 ≡ c {kp.args_area} 0")
    if not s.opt_p or 3 in s.cols:
        f.append(f"has_c3 : s.general r11 ≡ c {kp.args_area} 2")
    for kind, c, reg, slot, _ in s.hoisted:
        nm = f"has_v{c}" if kind == "v" else "has_outv"
        f.append(f"{nm} : s.general {reg} ≡ c {kp.args_area} {slot}")
    f += [f"{nm} : c {kp.args_area} {ix} ≡ element (on_stack entry 0) entry.memory {ix}" for nm, ix in kp.STACK]
    f += [f"constants : {K0.consts_t(s, 's')}"]
    f += [f"hc{k} : (j : ℕ) → c {k + 1} j ≡ bits_at c{k} j" for k in range(kp.K)]
    f += [f"hv{k} : (j : ℕ) → c {kp.v_area(k)} j ≡ get_or v{k} j 0" for k in range(kp.K)]
    f += [
        f"filled : (j : ℕ) → j < i → c 0 j ≡ bits_at (tab_rows n (rows {kp.A})) j",
        f"filledv : (w : ℕ) → w < i / 16 → c {kp.outv_area} w ≡ words_of (bitsrow {kp.A}) w",
    ]
    return (
        f"record Prog (entry : Entry) (i : ℕ) (s : Registers) (c : Contents) {kp.B} (n : ℕ) : Type 0 where\n"
        + "".join(f"  {x}\n" for x in f)
    )


def _wide_carried(kp):
    return (
        "".join(f" {nm} = ot {kp.args_area} {ix} omega ∙ now.{nm};" for nm, ix in kp.STACK)
        + "".join(f" hc{k} = λ j. ot {k + 1} j omega ∙ now.hc{k} j;" for k in range(kp.K))
        + "".join(f" hv{k} = λ j. ot {kp.v_area(k)} j omega ∙ now.hv{k} j;" for k in range(kp.K))
    )


def _wide_kept(kp):
    return "".join(f" sv_{r} = ot {kp.local_area} {G.SLOT0 + k} omega ∙ now.sv_{r};" for k, r in enumerate(G.SAVED))


def _wide_nextprog(s, filled, filledv, kp):
    hoisted_regs = {h[2] for h in s.hoisted}
    reg_eqs = (
        ["e_di"]
        + ([] if "rdx" in hoisted_regs else ["e_dx"])
        + ([] if "r8" in hoisted_regs else ["e_8"])
        + ["e_si", "e_ax", "e_sp"]
    )
    regs = f"grind (now.regs, same_len, known.are_words, {', '.join(reg_eqs)})"
    has_parts = []
    if not s.opt_p or 2 in s.cols:
        has_parts.append(f" has_c2 = e_10 ∙ now.has_c2 ∙ sym (ot {kp.args_area} 0 omega);")
    if not s.opt_p or 3 in s.cols:
        has_parts.append(f" has_c3 = e_11 ∙ now.has_c3 ∙ sym (ot {kp.args_area} 2 omega);")
    rn_map = dict(zip(O.opt_eq_regs(s), O.opt_rn(s)))
    for kind, c, reg, slot, _ in s.hoisted:
        nm = f"has_v{c}" if kind == "v" else "has_outv"
        has_parts.append(f" {nm} = {rn_map[reg]} ∙ now.{nm} ∙ sym (ot {kp.args_area} {slot} omega);")
    return (
        f"(record {{ kept = grind (now.kept, e_sv, al);{_wide_kept(kp)} regs = {regs};"
        f"{''.join(has_parts)}{_wide_carried(kp)} constants = zs; filled = {filled}; filledv = {filledv}; }})"
    )


def _wide_prog_copy(s, kp):
    parts = ["kept = now.kept", "regs = now.regs"]
    if not s.opt_p or 2 in s.cols:
        parts.append("has_c2 = now.has_c2")
    if not s.opt_p or 3 in s.cols:
        parts.append("has_c3 = now.has_c3")
    for kind, c, _, _, _ in s.hoisted:
        nm = f"has_v{c}" if kind == "v" else "has_outv"
        parts.append(f"{nm} = now.{nm}")
    parts += ["constants = now.constants", "filled = now.filled", "filledv = now.filledv"]
    parts += [
        f"{x} = now.{x}"
        for x in [y for y, _ in kp.STACK] + ["sv_" + r for r in G.SAVED] + [f"h{t}{k}" for t in "cv" for k in range(kp.K)]
    ]
    return "(record { " + "; ".join(parts) + "; })"


def _wide_tile_tail(s, name, j, wide, kp):
    o = "i" if j == 0 else f"(i + {16 * j})"
    w = "(i / 16)" if j == 0 else f"((i + {16 * j}) / 16)"
    kt = O.keep_type(s)
    eq_regs = O.opt_eq_regs(s)
    G_hyp = "known.are_words, known.passes, now.regs, room, " + ", ".join(f"kb.k_{r}" for r in eq_regs) + ", now.kept"
    opens = []
    for c in s.cols:
        if c < 4:
            extra = f", now.has_c{c}, now.sc{c}" if c >= 2 else ""
            opens.append(f"within {c + 1} {o} (grind ({G_hyp}{extra}, length_c{c})) (")
        else:
            opens.append(f"within {kp.args_area} {kp.c_slot(c)} (grind (known.passes, now.regs, kb.k_rsp, deep, word_rsp)) (")
            opens.append(f"within {c + 1} {o} (grind ({G_hyp}, now.sc{c}, deep, word_rsp, length_c{c})) (")
    for c in G.order(s):
        if c in s.vreg_map:
            opens.append(f"within {kp.v_area(c)} {w} (grind ({G_hyp}, now.has_v{c}, now.sv{c}, deep, word_rsp, length_v{c})) (")
        else:
            opens.append(f"within {kp.args_area} {kp.v_slot(c)} (grind (known.passes, now.regs, kb.k_rsp, deep, word_rsp)) (")
            opens.append(f"within {kp.v_area(c)} {w} (grind ({G_hyp}, now.sv{c}, deep, word_rsp, length_v{c})) (")
    nc = len(s.consts)
    bind = "" if nc == 0 else "let z0 = zin in" if nc == 1 else "let (" + ", ".join(f"z{k}" for k in range(nc)) + ") = zin in"

    def ent(r):
        if r[2].startswith("kc"):
            return f"z{r[1]}"
        c = r[2][2:]
        if r[2].startswith("ld"):
            return f"(b_load_is {o} (c {int(c) + 1}) c{c} {K0.Mi(r, o)} now.hc{c} (unfold ld{c} in refl))"
        return f"(now.hv{c} {w} ∙ {r[2][:2]}_is{c} {kp.A} {o})"

    cont = f"({G.code(K0.after(s, j, wide), 'cont')})"
    nsteps = len(s.steps)
    tail = lambda k: cont if k >= nsteps else f"(rest{k} {cont})"
    calls = [f"chunk0 {{𝓁}} entry {kp.JA} {tail(1)} s _ c {o} {O.keep_rec(s)} refl refl " + " ".join(ent(r) for r in s.live[0])]
    for k in range(1, len(s.cuts)):
        nm = " ".join(map(K0.fn, s.live[k]))
        calls.append(f"(λ u kp kx {nm}. chunk{k} {{𝓁}} entry {kp.JA} {tail(k + 1)} s u c {o} kp kx {nm}")
    fns = " ".join(map(K0.fn, s.live[-1]))
    calls.append(f"(λ u kp kx {fns}. {name}e {{𝓁}} entry {kp.CN[6:]} cont i b0 s c now kb room acc old later u kp kx {fns}")
    cs = K0.consts_v([K0.fn(r) for r in s.creg.values()])
    close = ")" * (len(opens) + len(s.cuts))
    txt = "\n  ".join(opens + [bind] + calls)

    sig = f"{kp.CTX} (cont : List Instruction) (i : ℕ) (b0 s : Registers) (c : Contents) (now : Prog entry i b0 c {kp.A} n) (kb : {kt} b0 s)"
    eq_types = " → ".join(f"(u2.general {r} ≡ b0.general {r})" for r in eq_regs)
    mid = f""" → {o} + 16 ≤ n → ⊤ → ((j : ℕ) → j < {o} → c 0 j ≡ bits_at (tab_rows n (rows {kp.A})) j)
  → ((u2 : Registers) (cc : Contents) → {eq_types}
     → ({K0.consts_t(s, 'u2')}) → (u2.general rcx ≡ s.general rcx) → {K0.fact(s.final, "u2", o)}
     → ((j : ℕ) → j < {o} + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {kp.A})) j)
     → ((a j : ℕ) → 0 < a → cc a j ≡ c a j)
     → Block {kp.J} cont u2 cc)"""
    hoisted_regs = {h[2] for h in s.hoisted}
    n_regs_tuple = 8 - ("rdx" in hoisted_regs) - ("r8" in hoisted_regs)
    unders = ", ".join(["_"] * (n_regs_tuple - 1) + ["al"])
    pre = f"""let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in
  let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in
  let ({unders}) = now.regs in"""
    ch = " ".join(f"(kp.k_{r} ∙ kb.k_{r})" for r in eq_regs)
    tcode_str = G.code(_wide_loads(s, j, kp) + [x["insn"] for x in s.steps] + K0.after(s, j, wide), "cont")
    return f"""
{name}e {{𝓁}} : {sig}{mid} → (u : Registers) → {kt} s u → u.general rcx ≡ s.general rcx{''.join(f" → {K0.fact(r, 'u', o)}" for r in s.live[-1])} → Block {kp.J} {cont} u c
{name}e {kp.CN} cont i b0 s c now kb room acc old later u kp kx {fns} =
  {pre}
  let al2 : {o} % 16 ≡ 0 = omega al in
  within 0 {o} (grind ({G_hyp}, kp.k_rdi, kp.k_rax)) (
  later _ _ {ch} {cs} kx {K0.fn(s.final)}
    (tile_rows {kp.A} n {o} (u.vector {s.val[1]}) (c 0) {kp.VC} al2 room old {K0.fn(s.val)}) (λ a j ha. other_area a j _ c ha))

{name} {{𝓁}} : {sig} (zin : {K0.consts_t(s, 's')}){mid}
  → Block {kp.J} ({tcode_str}) s c
{name} {kp.CN} cont i b0 s c now kb zin room acc old later =
  {pre}
  {txt}{close}
"""


def _wide_loops(s, kp):
    out = [_wide_tile_tail(s, "tile", 0, False, kp)]
    kt = O.keep_type(s)
    eq_regs = O.opt_eq_regs(s)
    rn_list = O.opt_rn(s)
    rn_str = " ".join(rn_list)
    rn_map = dict(zip(eq_regs, rn_list))
    hoisted_regs = {h[2] for h in s.hoisted}
    n_regs_tuple = 8 - ("rdx" in hoisted_regs) - ("r8" in hoisted_regs)
    unders_ba = ", ".join(["_"] * (n_regs_tuple - 2) + ["below", "al"])
    G_hyp = "known.are_words, known.passes, now.regs, now.kept, e_ax, e_sp, e_sv, deep, word_rsp"
    pre = (
        f"let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in\n"
        f"  let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in\n"
        f"  let ({unders_ba}) = now.regs in"
    )
    sig = f"{kp.CTX} (left i : ℕ) (s : Registers) (c : Contents) → n < i + left → Prog entry i s c {kp.A} n"
    TC = G.code(_wide_store(s, s.final[1], 16, 16, "blocks", kp), "RattleAssembly.Machine.label finish ∷ " + G.code(G.epilogue(s.mut)))
    eq_sig = " → ".join(f"u.general {r} ≡ s.general {r}" for r in eq_regs)
    if s.outv_reg is not None:
        w11_open, w11_close, w5_extra = "", "", f", now.has_outv, {rn_map[s.outv_reg]}"
    else:
        w11_open = f"within {kp.args_area} {kp.ov_slot} (grind (known.passes, now.regs, e_sp, deep, word_rsp)) (\n  "
        w11_close = ")"
        w5_extra = ""
    out.append(f"""
abbrev tcode : List Instruction
tcode = {TC}

ntail {{𝓁}} : {kp.CTX} (i : ℕ) (s u : Registers) (c cc : Contents) (now : Prog entry i s c {kp.A} n) → i + 16 ≤ n
  → {eq_sig} → ({K0.consts_t(s, 'u')}) → {K0.fact(s.final, 'u', 'i')}
  → ((j : ℕ) → j < i + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {kp.A})) j) → ((a j : ℕ) → 0 < a → cc a j ≡ c a j)
  → ((s2 : Registers) (d2 : Contents) → Prog entry (i + 16) s2 d2 {kp.A} n → From {kp.J} blocks s2 d2) → Block {kp.J} tcode u cc
ntail {kp.CN} i s u c cc now room {rn_str} zs fm fr ot back =
  {pre}
  {w11_open}within {kp.outv_area} (i / 16) (grind ({G_hyp}, now.sov{w5_extra}, room, length_outv)) (
  back _ _ {_wide_nextprog(s, 'fr', f'(b_store16 (bitsrow {kp.A}) i _ (cc {kp.outv_area}) al (λ w hw. ot {kp.outv_area} w omega ∙ now.filledv w hw) (fm ∙ tile_word {kp.A} n i {kp.TW} al room))', kp)}){w11_close}

narrow {{𝓁}} : {sig} → From {kp.J} blocks s c
unfolding bits_at
narrow {kp.CN} zero i s c enough now = absurd (omega (now.regs, enough))
narrow {kp.CN} (suc left) i s c enough now =
  {pre}
  run
  ((λ taken.
    let past : n < i + 16 = above_of_flag (i + 16) n (grind (taken, now.regs, known.are_words)) in
    let done : i ≡ n = past_block i n below al same_len past in
    run ({''.join(f'within {kp.local_area} {G.SLOT0 + k} (grind (known.passes, now.regs, deep, word_rsp)) (' for k in range(6))}
    (restore _ _ _ _ _ _ _ _ _ _ _ _ _ _ (grind (now.regs, known.passes, known.are_words)) {' '.join('now.sv_' + r for r in G.SAVED)}, tt,
      ((λ j hj.
        let st = now.filled j (omega (hj, done, count_i32 (length out), length_out)) in
        let sl : length answer ≡ length out = length_answer ∙ sym length_out in
        subst (λ m. c 0 j ≡ number_at (array (signed size32) m) answer j) sl
          (subst (λ xs. c 0 j ≡ bits_at xs j) (sym answer_is) st ∙ sym (number_i32 answer j)),
      (((λ w hw.
        let w_in : w < n / 16 = omega (hw, length_outv) in
        now.filledv w (omega (w_in, done)) ∙ sym (subst (λ xs. get_or xs w 0 ≡ words_of (bitsrow {kp.A}) w) (sym answer_v_is)
          (get_or_tab_nat (n / 16) (words_of (bitsrow {kp.A})) w w_in)))), tt)))))))))))),
  λ more.
    let room : i + 16 ≤ n = at_most_of_flag (i + 16) n (grind (more, now.regs, known.are_words)) in
    tile {{𝓁}} entry {kp.CN[6:]} tcode i s (tested s 16) c now {O.keep_rec(s)} now.constants room tt now.filled
      (λ u cc {rn_str} zs acc fm fr ot. ntail {{𝓁}} entry {kp.CN[6:]} i s u c cc now room {rn_str} zs fm fr ot
        (λ s2 d2 nx. narrow {kp.CN} left (i + 16) s2 d2 (omega enough) nx)))
""")
    for j in range(4):
        out.append(_wide_tile_tail(s, f"wt{j}", j, True, kp))
    b = [x["insn"] for x in s.steps]
    st64 = _wide_store(s, s.final[1], 64, 64, "wide", kp)
    tailc = G.code(
        st64
        + ["label blocks"]
        + F.head(16, "finish")
        + _wide_loads(s, 0, kp)
        + b
        + K0.after(s, 0, False)
        + _wide_store(s, s.final[1], 16, 16, "blocks", kp)
        + ["label finish"]
        + G.epilogue(s.mut)
    )
    out.append(f"abbrev wc4 : List Instruction\nwc4 = {tailc}")
    for j in (3, 2, 1, 0):
        out.append(f"abbrev wg{j} : List Instruction\nwg{j} = {G.code(G.gather(s.final[1], j), f'wc{j + 1}')}")
        out.append(f"abbrev wc{j} : List Instruction\nwc{j} = {G.code(_wide_loads(s, j, kp) + b + K0.after(s, j, True), f'wg{j}')}")
    W_ = lambda d: f"(word_of (bitsrow {kp.A}) {'i' if d == 0 else f'(i + {d})'})"
    pk = lambda m: W_(0) if m == 0 else f"(pack{m} " + " ".join(W_(16 * d) for d in range(m + 1)) + ")"
    back = f"((i2 : ℕ) (s2 : Registers) (c2_ : Contents) → i2 ≡ i + 64 → Prog entry i2 s2 c2_ {kp.A} n → From {kp.J} wide s2 c2_)"
    keepv = f"(λ w hw. ot {kp.outv_area} w omega ∙ now.filledv w hw)"
    for j in (3, 2, 1, 0):
        acc_in = "⊤" if j == 0 else f"t.general rcx ≡ {pk(j - 1)}"
        o = "i" if j == 0 else f"(i + {16 * j})"
        word = f"(fm ∙ tile_word {kp.A} n {o} {kp.TW} (omega al) (omega room))"
        accn = word if j == 0 else f"(push_eq {16 * j} (u.general rcx) (u.general {s.final[1]}) {pk(j - 1)} {W_(16 * j)} (acc2 ∙ acc) {word})"
        g = (
            f"gat{j} {{𝓁}} : {kp.CTX} (left i : ℕ) (s p u : Registers) (c cc : Contents) → n < i + left → i + 64 ≤ n → Prog entry i s c {kp.A} n → {acc_in.replace('t.general', 'p.general')} → {back}\n"
            f"  → {eq_sig} → ({K0.consts_t(s, 'u')}) → u.general rcx ≡ p.general rcx → {K0.fact(s.final, 'u', o)}\n"
            f"  → ((j : ℕ) → j < {o} + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {kp.A})) j) → ((a j : ℕ) → 0 < a → cc a j ≡ c a j) → Block {kp.J} wg{j} u cc\n"
            f"gat{j} {kp.CN} left i s p u c cc enough room now acc back {rn_str} zs acc2 fm fr ot =\n  {pre}\n"
        )
        if j < 3:
            has_p = []
            if not s.opt_p or 2 in s.cols:
                has_p.append(f" has_c2 = now.has_c2 ∙ sym (ot {kp.args_area} 0 omega);")
            if not s.opt_p or 3 in s.cols:
                has_p.append(f" has_c3 = now.has_c3 ∙ sym (ot {kp.args_area} 2 omega);")
            for kind, c, _, slot, _ in s.hoisted:
                nm = f"has_v{c}" if kind == "v" else "has_outv"
                has_p.append(f" {nm} = now.{nm} ∙ sym (ot {kp.args_area} {slot} omega);")
            pr = f"(record {{ kept = now.kept;{_wide_kept(kp)} regs = now.regs;{''.join(has_p)}{_wide_carried(kp)} constants = now.constants; filled = λ j hj. fr j (omega hj); filledv = {keepv}; }})"
            kn = "(record { " + "; ".join(f"k_{r} = {rn_map[r]}" for r in eq_regs) + " })"
            nx_ = f"(set_general rcx (u.general {s.final[1]}) u)" if j == 0 else f"(gpushed {s.final[1]} {16 * j} (u.general {s.final[1]}) u)"
            g += f"  stage{j + 1} {{𝓁}} entry {kp.CN[6:]} left i s {nx_} cc enough room {pr} {kn} zs (u.general rcx) (u.general {s.final[1]}) refl {'tt' if j == 0 else '(acc2 ∙ acc)'} {word} (λ j hj. fr j (omega hj)) back\n"
        else:
            g += f"  {w11_open}within {kp.outv_area} (i / 16) (grind ({G_hyp}, now.sov{w5_extra}, room, length_outv)) (\n  back (i + 64) _ _ refl {_wide_nextprog(s, '(λ j hj. fr j (omega hj))', f'(b_store64p (bitsrow {kp.A}) i _ (cc {kp.outv_area}) al {keepv} {accn})', kp)}){w11_close}\n"
        out.append(g)
        if j == 0:
            ain, an, ap_ = "⊤", "acc", "acc"
        else:
            prev = "⊤" if j == 1 else f"pa ≡ {pk(j - 2)}"
            val = "pm" if j == 1 else f"push {16 * (j - 1)} pa pm"
            ain = f"(pa pm : ℕ) → t.general rcx ≡ {val} → {prev} → pm ≡ {W_(16 * (j - 1))}"
            an = "pa pm hx hp hm"
            ap_ = "(hx ∙ hm)" if j == 1 else f"(hx ∙ push_eq {16 * (j - 1)} pa pm {pk(j - 2)} {W_(16 * (j - 1))} hp hm)"
        out.append(
            f"stage{j} {{𝓁}} : {kp.CTX} (left i : ℕ) (s t : Registers) (c : Contents) → n < i + left → i + 64 ≤ n → Prog entry i s c {kp.A} n → {kt} s t → ({K0.consts_t(s, 't')}) → {ain} → ((j : ℕ) → j < {o} → c 0 j ≡ bits_at (tab_rows n (rows {kp.A})) j) → {back} → Block {kp.J} wc{j} t c\n"
            f"stage{j} {kp.CN} left i s t c enough room now kt zt {an} old back =\n"
            f"  wt{j} {{𝓁}} entry {kp.CN[6:]} wg{j} i s t c now kt zt (omega room) tt old (λ u cc. gat{j} {{𝓁}} entry {kp.CN[6:]} left i s t u c cc enough room now {ap_} back)\n"
        )
    out.append(f"""
broad {{𝓁}} : {sig} → From {kp.J} wide s c
broad {kp.CN} zero i s c enough now = absurd (omega (now.regs, enough))
broad {kp.CN} (suc left) i s c enough now =
  run
  ((λ taken. narrow {{𝓁}} entry {kp.CN[6:]} (suc left) i (tested s 64) c enough {_wide_prog_copy(s, kp)}),
  λ more.
    let room : i + 64 ≤ n = at_most_of_flag (i + 64) n (grind (more, now.regs, known.are_words)) in
    stage0 {{𝓁}} entry {kp.CN[6:]} (suc left) i s (tested s 64) c enough room now {O.keep_rec(s)} now.constants tt now.filled
      (λ i2 s2 c2_ same nx. broad {kp.CN} left i2 s2 c2_ (omega (enough, same)) nx))
""")
    return "\n".join(out)


def _wide_simp_finals(s, kp):
    i = s.idx[id(s.expr)]
    unf_e = " ".join(f"e_{s.orig_idx[id(nd)]}" for nd in s.orig_order)
    unf_ve = " ".join(f"ve_{s.orig_idx[id(nd)]}" for nd in s.orig_order if s.orig_sval.memo[id(nd)] is not None)
    vc = " ".join(f"(valid_c{k} (off + k) (omega (hk, room)))" for k in range(kp.K))
    vp = " ".join(f"(valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(kp.K))
    vm = (
        "".join(f"vm_is{c} : {kp.B} (off : ℕ) → mvmask v{c} off ≡ (vm{c} {kp.A} off)\nunfolding vm{c}\nvm_is{c} {kp.A} off = refl\n" for c in s.kcols)
        + "".join(f"gv_is{c} : {kp.B} (off : ℕ) → mvmask v{c} off ≡ (gv{c} {kp.A} off)\nunfolding gv{c}\ngv_is{c} {kp.A} off = refl\n" for c in s.greg)
    )
    vcs = " ".join(f"vc{k}" for k in range(kp.K))
    lvs = " ".join(f"(length_v{j} : length v{j} * 16 ≡ n)" for j in range(kp.K))
    lvns = " ".join(f"length_v{j}" for j in range(kp.K))
    qargs = f"{kp.A} n off k hk al room {vcs} {kp.FITN} {lvns}"
    qq_simp = (
        "(unfold gall in g_all k hk)" if s.vld[2] == "gall"
        else f"(qcl {qargs})" if s.vld[2] == "gcl"
        else f"(qleaf {qargs})" if s.vld[2] == "gleaf"
        else s.Q(s.expr)
    )
    eq_block = f"""
eq_val : {kp.B} (off k : ℕ) → k < 16 → off % 16 ≡ 0 → {kp.HYP} → case_row {kp.LK} ≡ {SP.val_term(s.expr)}
unfolding case_row {unf_e} bits_at
eq_val {kp.A} {kp.HA} =
    {s.eq_val_proof}

eq_vld : {kp.B} (off k : ℕ) → k < 16 → off % 16 ≡ 0 → {kp.HYP} → valid_row {kp.LK} ≡ {SP.vld_term(s.expr)}
unfolding valid_row {unf_ve} {(" ".join(s.alias) + " ") if getattr(s, 'alias', None) else ""}bits_at
eq_vld {kp.A} {kp.HA} =
    {s.eq_vld_proof}

p_final : {kp.B} (off k : ℕ) → k < 16 → off % 16 ≡ 0 → {kp.HYP} → machine_lane size32 k {K0.M(s.val)} ≡ u32of (case_row {kp.LK})
p_final {kp.A} {kp.HA} =
    p{i} {kp.A} {kp.HA} ∙ ap u32of (sym (eq_val {kp.A} {kp.HA}))

q_final : {kp.B} (n off k : ℕ) → k < 16 → off % 16 ≡ 0 → off + 16 ≤ n → {kp.HYP} → {kp.FIT} → {lvs} → has_bit {K0.M(s.vld)} k ≡ valid_row {kp.LK}
q_final {qargs} =
    {qq_simp} ∙ sym (eq_vld {kp.A} {kp.HA})
"""
    return vm + eq_block + f"""
abbrev rows : {kp.B} → ℕ → ℤ
rows {kp.A} t = case_row {kp.L('t')}
abbrev bitsrow : {kp.B} → ℕ → Bool
bitsrow {kp.A} t = valid_row {kp.L('t')}
tile_rows : {kp.B} (n off v : ℕ) (e : ℕ → ℕ) {vp} → off % 16 ≡ 0 → off + 16 ≤ n
    → ((j : ℕ) → j < off → e j ≡ bits_at (tab_rows n (rows {kp.A})) j) → v ≡ {K0.M(s.val)}
    → (j : ℕ) → j < off + 16 → stored size32 off 16 v e j ≡ bits_at (tab_rows n (rows {kp.A})) j
tile_rows {kp.A} n off v e {kp.VC} al room old same =
    rw same (b_store_tile (rows {kp.A}) n off {K0.M(s.val)} e old room (λ k hk. p_final {kp.A} off k hk al {vc}))
tile_word : {kp.B} (n off : ℕ) {vp} {kp.FIT} {lvs} → off % 16 ≡ 0 → off + 16 ≤ n → {K0.M(s.final)} ≡ word_of (bitsrow {kp.A}) off
{"unfolding " + " ".join(s.alias) + chr(10) if getattr(s, "alias", None) else ""}tile_word {kp.A} n off {kp.VC} {kp.FITN} {lvns} al room =
    g_word {K0.M(s.vld)} off (bitsrow {kp.A}) {s.bound[s.vld[2]]} (λ k hk. q_final {kp.A} n off k hk al room {vc} {kp.FITN} {lvns})
"""

def _wide_entry(s, kp):
    se, si = s.expr, s.idx
    s.expr, s.idx = s.orig_expr, s.orig_idx
    try:
        now_c = " ".join(f"c{k}.now" for k in range(kp.K))
        now_v = " ".join(f"v{k}.now" for k in range(kp.K))
        now = f"{now_c} {now_v}"
        ln = lambda t: " ".join([f"(lane c{k}.now {t})" for k in range(kp.K)] + [f"(nb v{k}.now {t})" for k in range(kp.K)])
        r = s.idx[id(s.expr)]
        init = "refl;" + "".join(
            f" sv_{r_} = "
            + " ∙ ".join([f"gslot_keep {G.SLOT0 + m} {G.SLOT0 + k} _ _ omega" for m in range(5, k, -1)] + [f"gslot_hit {G.SLOT0 + k} _ _ (known.are_words {r_})"])
            + ";"
            for k, r_ in enumerate(G.SAVED)
        )
        cs = K0.consts_v([f"(unfold kc{k} joined in refl)" for k in range(len(s.consts))])
        opens = ""
        closes = ""
        if not s.opt_p or 2 in s.cols:
            opens += f"within {kp.args_area} 0 (grind known.passes) ("
            closes += ")"
        if not s.opt_p or 3 in s.cols:
            opens += f"within {kp.args_area} 2 (grind known.passes) ("
            closes += ")"
        for k in range(6):
            opens += f"within {kp.local_area} {G.SLOT0 + k} (grind (known.passes, known.are_words)) ("
            closes += ")"
        for kind, c, reg, slot, _ in s.hoisted:
            opens += f"within {kp.args_area} {slot} (grind (known.passes, known.are_words)) ("
            closes += ")"
        has_init = ""
        if not s.opt_p or 2 in s.cols:
            has_init += "has_c2 = refl; "
        if not s.opt_p or 3 in s.cols:
            has_init += "has_c3 = refl; "
        for kind, c, _, _, _ in s.hoisted:
            nm = f"has_v{c}" if kind == "v" else "has_outv"
            has_init += f"{nm} = refl; "

        c_params = " ".join(f"c{k}" for k in range(kp.K))
        v_params = " ".join(f"v{k}" for k in range(kp.K))
        len_names = ", ".join(
            [f"len{k}" for k in range(kp.K)]
            + ["aligned", "lenov"]
            + [f"lenv{k}" for k in range(kp.K)]
        )
        len_all = ", ".join(f"len{k}" for k in range(kp.K))
        len_c_args = " ".join([f"(grind ({len_all}))"] * kp.K)
        len_v_args = " ".join(f"lenv{k}" for k in range(kp.K))
        valid_cs = " ".join(f"(λ j hj. valid.{'1.' * (k + 1)}0.1 j (grind (hj, same)))" for k in range(kp.K))
        fit_vs = " ".join(f"(λ w hw. valid.{'1.' * (kp.K + 2 + k)}0.1 w hw)" for k in range(kp.K))
        stack_init = "".join(f"{nm} = grind (known.holds {kp.args_area} {ix}); " for nm, ix in kp.STACK)
        hc_hv_init = "".join(f"hc{k} = λ _. refl; hv{k} = λ _. refl; " for k in range(kp.K))

        return f"""
pub case_batch-asm-by_hand {{𝓁}} : assembly.case_batch {{𝓁}}
unfolding case_batch_post case_row joined machine_lane with_bits has_bit is_in_order is_negative lane_count on_integers set_vector set_mask set_general low_part wrap loaded bits_at lane
case_batch-asm-by_hand _ out {c_params} outv {v_params} valid same =
  let n = length out.old in
  let wanted : ℕ → ℤ = rows {now} in
  let words : ℕ → ℕ = words_of (bitsrow {now}) in
  let answer = tab_rows n wanted in
  let answer_v = tab_nat (n / 16) words in
  let ({len_names}) = same in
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
      {opens}
      broad {{𝓁}} entry out.old {now_c} outv.old {now_v} answer answer_v (length out.old)
        {valid_cs}
        aligned refl {len_c_args} lenov {len_v_args}
        (length_tab_rows n wanted) refl refl known
        {fit_vs}
        (suc n) 0 _ _ (grind known.passes) (record {{
          kept = {init} regs = grind (known.passes, same); {has_init}{stack_init}constants = {cs}; {hc_hv_init}filled = λ j hj. absurd (omega hj); filledv = λ w hw. absurd (omega hw);
        }}){closes};
  }}
"""
    finally:
        s.expr, s.idx = se, si


def emit_wide_stage(s, kp, outdir: Path):
    """Emit a complete K-input stage crate (main.rt, specs.antt, invariants.antt, proofs.antt)."""
    saved = _patch_globals_for_k(kp)
    try:
        import opt_tail as OT
        out = Path(outdir)
        low = SimpleNamespace(
            steps=[], consts=[], frame_slot={}, impl=s.orig_expr, expr=s.orig_expr, null_cols=[], vmask={}, load_base=0, insns=[], value_reg=0, final_mask=1,
            spec_order=s.orig_order, spec_index=s.orig_idx, sval=s.orig_sval,
        )
        prog_insns = _wide_program(s, kp)
        lab = ", wide"
        rt = N.emit_main_rt(s.orig_expr, low)
        have = set(re.search(r"Mnemonics use (.*?) \}", rt).group(1).split(", "))
        extra = sorted({t for x in prog_insns for t in re.findall(r"[a-z]\w*", x)} - have - {"wide", "blocks", "finish"})
        rt = rt.replace("blocks, finish, cut0", "blocks, finish" + lab).replace(
            "vpcmpltd, sub,", "vpcmpltd, sub, " + ", ".join("not as invert_bits" if x == "not" else x for x in extra) + ","
        )
        rt = re.sub(
            r"machine_code \[.*?\n        \]",
            lambda _: "machine_code [\n" + ",\n".join("            " + re.sub(r"^not ", "invert_bits ", x) for x in prog_insns) + "\n        ]",
            rt, flags=re.S,
        )
        sp = N.emit_specs(s.orig_expr, low).replace("abbrev pub cut0 : ℕ\ncut0 = 2\n", "abbrev pub wide : ℕ\nwide = 2\n")
        hd = N.header(s.orig_expr, low).replace(", cut0", lab).replace("use modulo-lt", "use modulo-lt, modulo-mul").replace("◌-ℤ◌, ⊤", "◌-ℤ◌, ◌*ℤ◌, ⊤")
        hd += f"from CaseBlocks.Base use {', '.join(K0.pubnames('Base'))}\nfrom CaseBlocks.Blocks use {', '.join(K0.pubnames('Blocks'))}\n"
        hd += "from CaseBlocks.Gpr use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (PB / "gpr_spill_fix/Gpr.antt").read_text(), re.M)) + "\n"
        hd += "from CaseBlocks.Simp use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (PB / "gpr_spill_fix/Simp.antt").read_text(), re.M)) + "\n"
        hd += "from CaseBlocks.Opt use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (PB / "codegen_opts/Opt.antt").read_text(), re.M)) + "\n"
        hd += "from RattleAssembly.State use r9, rbx, rbp, r12, r13, r14, r15\n"
        hd += "from RattleIntegers.Integer use neg_ℤ\n"
        nb = N.HELPERS[N.HELPERS.index("nb_after :"):N.HELPERS.index("nb_at :")]
        fits = N.fits_block(low)[0].replace("wrapped_fits", "wrap32_fits")
        defs = "".join(
            (f"unfoldable {nm} : ℕ\n{nm} = {bd}\n" if nm.startswith("kc") else f"unfoldable {nm} : {kp.B} → ℕ → ℕ\n{nm} {kp.A} off = {bd}\n")
            for nm, bd in s.defs
        )
        ot_saved = {}
        for attr, val in (
            ("A", kp.A), ("B", kp.B), ("JP", kp.JP), ("JA", kp.JA), ("J", kp.J),
            ("M", K0.M), ("Mi", K0.Mi), ("fact", K0.fact),
        ):
            if hasattr(OT, attr):
                ot_saved[attr] = getattr(OT, attr)
                setattr(OT, attr, val)
        try:
            body_txt = OT.body_tail(s)
        finally:
            for attr, val in ot_saved.items():
                setattr(OT, attr, val)

        pr = "\n".join([
            hd, nb, N.rust_proofs(s.orig_expr, low), fits, defs, *s.lemmas,
            _wide_simp_finals(s, kp), _wide_record(s, kp), O.okeep_def(s), body_txt,
            _wide_loops(s, kp), _wide_entry(s, kp),
        ])
        out.mkdir(parents=True, exist_ok=True)
        for fname, txt in (("main.rt", rt), ("specs.antt", sp), ("invariants.antt", N.emit_invariants()), ("proofs.antt", pr)):
            (out / fname).write_text(txt)
        return out
    finally:
        _restore_globals(saved)
