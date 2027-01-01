#!/usr/bin/env python3
"""Codegen optimizations on top of gpr_spill_fix (simpfix):
  --opt-p : hoist v0..v3 and outv base pointers into free GPRs across the loop
  --opt-r : drop redundant NULL validity ops (self-AND, duplicate ANDs, same-validity mux)
  --opt-c : CSE of repeated compound subexpressions
  --opt-m : strength-reduce multiplication by small constants (-9..-1, 2..9)
  --opt-all : enable all four (P, R, C, M)

Imports ../gpr_spill_fix without modifying any frozen file.
"""
import argparse, json, re, sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
sys.path.insert(0, str(HERE.parent / "gpr_spill_fix"))

import compose as K0
from compose import (
    N, F, R, Decline, gen, A, S, B, SB, L, LK, HYP, HA, CHUNK,
    validate, M, Mi, key, fact, fn, JP, JA, J, SL, VC4,
    consts_t, consts_v, STACK, carried, after,
)
import gpr as G
import simp as SP

SMALL_MULS = set(range(2, 10)) | set(range(-9, 0))

def is_small_mul(n):
    """Return (x, k, commuted) if n is mul(x, const k) or mul(const k, x) with k in SMALL_MULS and x not const."""
    if not isinstance(n, list) or n[0] != "mul":
        return None
    a, b = n[1], n[2]
    if b[0] == "const" and b[1] in SMALL_MULS and a[0] != "const":
        return (a, b[1], False)
    if a[0] == "const" and a[1] in SMALL_MULS and b[0] != "const":
        return (b, a[1], True)
    return None

def canon_key(n):
    """Canonical structural key for CSE; commutative for add/mul."""
    if not isinstance(n, list):
        return n
    k = n[0]
    if k in ("const", "col"):
        return (k, n[1])
    if k == "keep":
        return ("keep", canon_key(n[1]), canon_key(n[2]))
    if k in ("add", "mul"):
        ka, kb = canon_key(n[1]), canon_key(n[2])
        return (k, ka, kb) if ka <= kb else (k, kb, ka)
    if k == "sub":
        return ("sub", canon_key(n[1]), canon_key(n[2]))
    if k == "if":
        c = n[1]
        ck = tuple(c)
        return ("if", ck, canon_key(n[2]), canon_key(n[3]))
    return tuple(canon_key(x) for x in n)

def is_compound(n):
    return isinstance(n, list) and n[0] in ("add", "sub", "mul", "if")

def prove_v_imp(target_tree, src_tree, hname="h"):
    """Build an AnTT proof of (target_term ≡ true) from (hname : src_term ≡ true),
    assuming every atom in target_tree occurs in src_tree."""
    def find_atom(atom, tree, h):
        k = tree[0]
        if k == "atom":
            return h if tree[1] == atom else None
        if k == "true_l":
            return find_atom(atom, tree[1], h)
        if k == "true_r":
            return find_atom(atom, tree[1], f"(and_l {tree[2]} true {h})")
        res = find_atom(atom, tree[1], f"(and_l {tree[3]} {tree[4]} {h})")
        if res is not None:
            return res
        return find_atom(atom, tree[2], f"(and_r {tree[3]} {tree[4]} {h})")

    def build(t):
        k = t[0]
        if k == "atom":
            p = find_atom(t[1], src_tree, hname)
            assert p is not None
            return p
        if k == "true_l":
            return build(t[1])
        if k == "true_r":
            return f"(and_intro {t[2]} true {build(t[1])} refl)"
        pl = build(t[1])
        pr = build(t[2])
        return f"(and_intro {t[3]} {t[4]} {pl} {pr})"

    return build(target_tree)

def vtree_atoms(t):
    k = t[0]
    if k == "atom":
        return {t[1]}
    if k in ("true_l", "true_r"):
        return vtree_atoms(t[1])
    return vtree_atoms(t[1]) | vtree_atoms(t[2])


class OptC(SP.SimpC):
    """SimpC extended with independent switches for P, R, C, M."""

    def __init__(self, orig_expr, opt_p=False, opt_r=False, opt_c=False, opt_m=False, mutate=None, pool=None):
        validate(orig_expr)
        N.NCOL = gen.NCOL = 4; N.SHIFT = 0
        self.opt_p, self.opt_r, self.opt_c, self.opt_m = opt_p, opt_r, opt_c, opt_m
        self.orig_expr = orig_expr
        self.orig_order, self.orig_idx = gen.dag_nodes(orig_expr)
        self.orig_sval = N.Validity(orig_expr)
        self.simp_engine = SP.Simplifier(mutate=mutate if mutate not in ("opt_p_wrong", "opt_r_wrong", "opt_c_wrong", "opt_m_wrong") else None)
        self.expr, self.eq_val_proof, self.eq_vld_proof = self.simp_engine.simplify(orig_expr)
        self.rules = dict(self.simp_engine.rules)
        self.declines = dict(self.simp_engine.declines)
        self.changed = not SP.expr_eq(orig_expr, self.expr)
        self.wide = True
        self.mut = mutate
        self.mut_fired = False
        self.pool = list(pool or G.POOL)
        self.order = SP.collect_nodes(self.expr)
        self.idx = {id(n): i for i, n in enumerate(self.order)}
        self.fused = {}
        self.opt_stats = {"p_hoisted": 0, "r_dropped": 0, "c_hits": 0, "m_reduced": 0}
        self.cse_allow_computed_v = True
        try:
            self._plan_all()
        except Decline:
            if self.opt_c and self.cse_allow_computed_v:
                self.cse_allow_computed_v = False
                self._plan_all()
            else:
                raise

    def _plan_all(self):
        # Reset per-attempt state
        for attr in ("loc", "held", "kspill", "kspill_started", "spills", "protect", "alias", "home"):
            if hasattr(self, attr):
                delattr(self, attr)
        self.opt_stats = {"p_hoisted": 0, "r_dropped": 0, "c_hits": 0, "m_reduced": 0}
        self.mut_fired = False
        self.vtree = {}        # id(n) -> validity tree for R
        self.cse_counts = {}   # canon_key -> total count in expr (when opt_c)
        self.cse_cache = {}    # canon_key -> (r, v, first_node, remaining, first_ab_order, vtree)
        self.vec_pins = {}     # reg_idx -> pin count (for CSE)
        self.v_pins = {}       # v_home_name -> pin count (for CSE)
        self.hoisted = []
        self.vreg_map = {}
        self.outv_reg = None
        self.extra_keep = []

        self._plan_body()

        # Fix (P): assign free GPRs to hoist v0..v3 and outv pointers across the loop
        if self.opt_p:
            self._assign_hoisted_ptrs()

    def _assign_hoisted_ptrs(self):
        # Registers touched by the body steps or loads/gather:
        used_cols = set(self.cols)
        # Unused data-column registers (in preference order):
        col_reg = {0: "rdx", 1: "r8", 2: "r10", 3: "r11"}
        free_regs = [col_reg[c] for c in (2, 3, 1, 0) if c not in used_cols]
        # Unused validity-pool registers (when no spills; r9 is POOL[0] scratch):
        used_pool_n = len(self.pool) if getattr(self, "spills", 0) > 0 else max(1, self.peak)
        # Double-check which pool regs actually appear in steps or final/greg:
        touched = set()
        for st in self.steps:
            for r in [st["dst"]] + st["reads"]:
                if r[0] == "general":
                    touched.add(r[1])
        for r in self.greg.values():
            touched.add(r[1])
        if self.final is not None:
            touched.add(self.final[1])
        # Never touch r9 (used as scratch by F.head(64, "blocks") and load_bits when c not in greg)
        touched.add("r9")
        # Also if outv is not hoisted, store16 uses rbx as scratch when final == r9
        pool_free = [r for r in reversed(self.pool[used_pool_n:]) if r not in touched]
        free_regs.extend(pool_free)

        # Assign to v_c (4 loads/iter each) first, then outv (1 load/iter + tail)
        targets = [("v", c, 6 + 2 * c, G.voff(c)) for c in self.vcols]
        targets.append(("outv", None, 4, F.OVOFF + G.SHIFT))

        for kind, c, slot, off in targets:
            if not free_regs:
                break
            reg = free_regs.pop(0)
            self.hoisted.append((kind, c, reg, slot, off))
            if kind == "v":
                self.vreg_map[c] = reg
            else:
                self.outv_reg = reg
        # If outv was NOT hoisted and final == r9, store16 uses rbx as scratch! Make sure rbx isn't hoisted.
        if self.outv_reg is None and self.final[1] == "r9" and any(h[2] == "rbx" for h in self.hoisted):
            self.hoisted = [h for h in self.hoisted if h[2] != "rbx"]
            self.vreg_map = {h[1]: h[2] for h in self.hoisted if h[0] == "v"}
            self.outv_reg = next((h[2] for h in self.hoisted if h[0] == "outv"), None)

        self.extra_keep = [h[2] for h in self.hoisted if f"k_{h[2]}" not in G.KEEP]
        self.opt_stats["p_hoisted"] = len(self.hoisted)

    def free(self, r):
        if r is None or r[2][:2] in ("kc", "ld", "vm", "sp"):
            return
        if r[0] == "vector" and self.vec_pins.get(r[1], 0) > 0:
            return
        super().free(r)

    def gfree(self, r):
        if r is None:
            return False
        self.spill_init()
        home = getattr(self, "home", {}).get(r[2], r[2])
        if self.v_pins.get(home, 0) > 0:
            return False
        return super().gfree(r)

    def _vhome(self, r):
        return getattr(self, "home", {}).get(r[2], r[2])

    def _pin_v(self, r):
        if r is not None:
            h = self._vhome(r)
            self.v_pins[h] = self.v_pins.get(h, 0) + 1

    def _unpin_v(self, r):
        if r is not None:
            h = self._vhome(r)
            self.v_pins[h] = max(0, self.v_pins.get(h, 0) - 1)

    def _pin_r(self, r):
        if r is not None and r[0] == "vector" and r[2][:2] not in ("kc", "ld", "vm", "sp"):
            self.vec_pins[r[1]] = self.vec_pins.get(r[1], 0) + 1

    def _unpin_r(self, r):
        if r is not None and r[0] == "vector" and r[2][:2] not in ("kc", "ld", "vm", "sp"):
            self.vec_pins[r[1]] = max(0, self.vec_pins.get(r[1], 0) - 1)

    def _plan_body(self):
        self.consts = []; self.cols = set(); self.vcols = set(); self.kcols = set(); self.uses = {}
        # Pre-count CSE candidates if opt_c
        if self.opt_c:
            def count_sub(n):
                if not isinstance(n, list): return
                if is_compound(n):
                    ek = canon_key(n)
                    self.cse_counts[ek] = self.cse_counts.get(ek, 0) + 1
                if n[0] == "keep":
                    return
                for x in n[1:]:
                    if isinstance(x, list):
                        count_sub(x)
            count_sub(self.expr)
            # Filter to keys with count >= 2 (and if not cse_allow_computed_v, only non-nullable or col-valid)
            self.cse_elig = {ek for ek, cnt in self.cse_counts.items() if cnt >= 2}
        else:
            self.cse_elig = set()

        seen_cse = set()
        def K(v):
            v = F.u32(v)
            if v not in self.consts: self.consts.append(v)
        def scan_valid(n):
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
            if self.opt_c and is_compound(n):
                ek = canon_key(n)
                if ek in self.cse_elig:
                    if ek in seen_cse:
                        return  # duplicate will reuse cached (r, v), no new col reads
                    seen_cse.add(ek)
            if k == "const":
                K(n[1])
            elif k == "col":
                self.cols.add(n[1]); self.vcols.add(n[1]); self.uses[n[1]] = self.uses.get(n[1], 0) + 1
            elif k == "keep":
                K(0); scan_valid(n[2])
            elif k == "mul" and self.opt_m and is_small_mul(n) is not None:
                x, _, _ = is_small_mul(n)
                scan(x)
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
        self.fg = list(self.pool); self.peak = 0; self.ng = 0; self.mutated = False; self.gcol = {}; self.dirty = {}; self.bound = {}
        self.canon = {}; self.inner = {}
        for c in self.vcols:
            if not self.uses.get(c): continue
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
        if not self.steps:
            t = self.galloc("gleaf")
            self.gcopy(t, vld)
            self.bound[t[2]] = f"(unfold gleaf {vld[2]} in lt_in v{self.gcol[vld[2]]} n off fit_v{self.gcol[vld[2]]} length_v{self.gcol[vld[2]]} room)"
            self.qlem("qleaf", f"has_bit {M(t)} k ≡ {self.V(self.expr)}", "gleaf", self.Q(self.expr))
            vld = t
        self.final = vld
        self.val, self.vld = val, vld

    def _raw_val(self, x, r_):
        if x[0] == "col": return f"(unfold ld{x[1]} in b_load c{x[1]} off k hk)"
        if x[0] == "const": return f"(unfold {r_[2]} in b_const {F.u32(x[1])} k hk omega)"
        return self.P(x)

    def _emit_small_mul(self, n, i, x, k, commuted):
        """Emit vpaddd/vpsubd chain for x * k (k in SMALL_MULS) and prove p{i}, q{i}."""
        rx, vx = self.low(x)
        tx = self.E(x)
        raw_x = self._raw_val(x, rx)
        self.opt_stats["m_reduced"] += 1

        unfs = []
        def vadd(name, r1, r2):
            dst = self.alloc("vector", name)
            self.op2(f"vpaddd zmm{dst[1]} zmm{r1[1]} zmm{r2[1]}", dst, "madd", r1, r2)
            unfs.append(name)
            return dst
        def vsub(name, r1, r2):
            dst = self.alloc("vector", name)
            self.op2(f"vpsubd zmm{dst[1]} zmm{r1[1]} zmm{r2[1]}", dst, "msub", r1, r2)
            unfs.append(name)
            return dst

        # Deliberately wrong mutation for M: emit wrong multiple (e.g. 2*x when k!=2, 3*x when k==2)
        if self.mut == "opt_m_wrong" and not self.mut_fired:
            self.mut_fired = True
            t2 = vadd(f"m{i}_2", rx, rx)
            if k == 2:
                r = vadd(f"m{i}", t2, rx)
                self.free(t2); self.free(rx)
                pr = f"(b_add {M(rx)} {M(rx)} k ({tx}) ({tx}) (wrap32 (({tx}) *ℤ pos 2)) hk {raw_x} {raw_x} (w_mul2 ({tx})))"
            else:
                r = t2; self.free(rx)
                pr = f"(b_add {M(rx)} {M(rx)} k ({tx}) ({tx}) (wrap32 (({tx}) *ℤ pos 2)) hk {raw_x} {raw_x} (w_mul2 ({tx})))"
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", " ".join(unfs), pr)
            if vx is not None:
                prq = f"({self.Q(x)} ∙ sym (and_true_r {self.V(x)}))" if not commuted else self.Q(x)
                self.qlem(f"q{i}", f"has_bit {M(vx)} k ≡ {self.V(n)}", "", prq)
                self.vtree[id(n)] = ("true_r", self.vtree[id(x)], self.V(x)) if not commuted else ("true_l", self.vtree[id(x)], self.V(x))
            return r, vx

        ak = abs(k)
        # Build positive multiple |k| * x (unless k == -1, where rx is 1*x)
        def p_mul(m_reg, mult, pr_prev):
            return (m_reg, f"(wrap32 (({tx}) *ℤ pos {mult}))", pr_prev)

        # Helper to chain b_add / b_sub
        def do_add(name, ra_, ta_, pa_, rb_, tb_, pb_, mult, wlem):
            dst = vadd(name, ra_, rb_)
            res_t = f"(wrap32 (({tx}) *ℤ pos {mult}))"
            pr = f"(b_add {M(ra_)} {M(rb_)} k {ta_} {tb_} {res_t} hk {pa_} {pb_} ({wlem} ({tx})))"
            return dst, res_t, pr

        def do_sub_pos(name, ra_, ta_, pa_, rb_, tb_, pb_, mult, wlem):
            dst = vsub(name, ra_, rb_)
            res_t = f"(wrap32 (({tx}) *ℤ pos {mult}))"
            pr = f"(b_sub {M(ra_)} {M(rb_)} k {ta_} {tb_} {res_t} hk {pa_} {pb_} ({wlem} ({tx})))"
            return dst, res_t, pr

        need_rx_for_neg = (k < 0)
        final_name = f"m{i}" if k > 0 else f"m{i}_p"

        if ak == 1:
            rp, tp, prp = rx, f"({tx})", raw_x
        elif ak == 2:
            rp, tp, prp = do_add(final_name, rx, f"({tx})", raw_x, rx, f"({tx})", raw_x, 2, "w_mul2")
            if not need_rx_for_neg: self.free(rx)
        elif ak == 3:
            t2, tp2, pr2 = do_add(f"m{i}_2", rx, f"({tx})", raw_x, rx, f"({tx})", raw_x, 2, "w_mul2")
            rp, tp, prp = do_add(final_name, t2, tp2, pr2, rx, f"({tx})", raw_x, 3, "w_mul3")
            self.free(t2)
            if not need_rx_for_neg: self.free(rx)
        elif ak == 4:
            t2, tp2, pr2 = do_add(f"m{i}_2", rx, f"({tx})", raw_x, rx, f"({tx})", raw_x, 2, "w_mul2")
            if not need_rx_for_neg: self.free(rx)
            rp, tp, prp = do_add(final_name, t2, tp2, pr2, t2, tp2, pr2, 4, "w_mul4")
            self.free(t2)
        elif ak == 5:
            t2, tp2, pr2 = do_add(f"m{i}_2", rx, f"({tx})", raw_x, rx, f"({tx})", raw_x, 2, "w_mul2")
            t4, tp4, pr4 = do_add(f"m{i}_4", t2, tp2, pr2, t2, tp2, pr2, 4, "w_mul4")
            self.free(t2)
            rp, tp, prp = do_add(final_name, t4, tp4, pr4, rx, f"({tx})", raw_x, 5, "w_mul5")
            self.free(t4)
            if not need_rx_for_neg: self.free(rx)
        elif ak == 6:
            t2, tp2, pr2 = do_add(f"m{i}_2", rx, f"({tx})", raw_x, rx, f"({tx})", raw_x, 2, "w_mul2")
            t3, tp3, pr3 = do_add(f"m{i}_3", t2, tp2, pr2, rx, f"({tx})", raw_x, 3, "w_mul3")
            self.free(t2)
            if not need_rx_for_neg: self.free(rx)
            rp, tp, prp = do_add(final_name, t3, tp3, pr3, t3, tp3, pr3, 6, "w_mul6")
            self.free(t3)
        elif ak == 7:
            t2, tp2, pr2 = do_add(f"m{i}_2", rx, f"({tx})", raw_x, rx, f"({tx})", raw_x, 2, "w_mul2")
            t4, tp4, pr4 = do_add(f"m{i}_4", t2, tp2, pr2, t2, tp2, pr2, 4, "w_mul4")
            self.free(t2)
            t8, tp8, pr8 = do_add(f"m{i}_8", t4, tp4, pr4, t4, tp4, pr4, 8, "w_mul8")
            self.free(t4)
            rp, tp, prp = do_sub_pos(final_name, t8, tp8, pr8, rx, f"({tx})", raw_x, 7, "w_mul7")
            self.free(t8)
            if not need_rx_for_neg: self.free(rx)
        elif ak == 8:
            t2, tp2, pr2 = do_add(f"m{i}_2", rx, f"({tx})", raw_x, rx, f"({tx})", raw_x, 2, "w_mul2")
            if not need_rx_for_neg: self.free(rx)
            t4, tp4, pr4 = do_add(f"m{i}_4", t2, tp2, pr2, t2, tp2, pr2, 4, "w_mul4")
            self.free(t2)
            rp, tp, prp = do_add(final_name, t4, tp4, pr4, t4, tp4, pr4, 8, "w_mul8")
            self.free(t4)
        elif ak == 9:
            t2, tp2, pr2 = do_add(f"m{i}_2", rx, f"({tx})", raw_x, rx, f"({tx})", raw_x, 2, "w_mul2")
            t4, tp4, pr4 = do_add(f"m{i}_4", t2, tp2, pr2, t2, tp2, pr2, 4, "w_mul4")
            self.free(t2)
            t8, tp8, pr8 = do_add(f"m{i}_8", t4, tp4, pr4, t4, tp4, pr4, 8, "w_mul8")
            self.free(t4)
            rp, tp, prp = do_add(final_name, t8, tp8, pr8, rx, f"({tx})", raw_x, 9, "w_mul9")
            self.free(t8)
            if not need_rx_for_neg: self.free(rx)

        if k < 0:
            z0 = vsub(f"m{i}_z", rx, rx)
            prz = f"(b_sub {M(rx)} {M(rx)} k ({tx}) ({tx}) (pos 0) hk {raw_x} {raw_x} (w_zero_sub ({tx})))"
            r = vsub(f"m{i}", z0, rp)
            self.free(z0)
            if rp is not rx: self.free(rp)
            self.free(rx)
            kz = SP.Z(k)
            wlem = "w_mul_n1" if ak == 1 else f"w_mul_n{ak}"
            pr = f"(b_sub {M(z0)} {M(rp)} k (pos 0) {tp} (wrap32 (({tx}) *ℤ {kz})) hk {prz} {prp} ({wlem} ({tx})))"
        else:
            r = rp
            pr = prp
            kz = SP.Z(k)

        if commuted:
            pr = f"({pr} ∙ mul_comm_u32 ({tx}) {kz})"

        self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", " ".join(unfs), pr)
        if vx is not None:
            prq = f"({self.Q(x)} ∙ sym (and_true_r {self.V(x)}))" if not commuted else self.Q(x)
            self.qlem(f"q{i}", f"has_bit {M(vx)} k ≡ {self.V(n)}", "", prq)
            xt = self.vtree.get(id(x), ("atom", self.V(x)))
            self.vtree[id(n)] = ("true_r", xt, self.V(x)) if not commuted else ("true_l", xt, self.V(x))
        return r, vx

    def _combine_and_valid(self, n, i, a, va, b, vb):
        """Combine validity of a and b for add/sub/mul, applying Fix (R) when enabled."""
        ta = self.vtree.get(id(a), ("atom", self.V(a)))
        tb = self.vtree.get(id(b), ("atom", self.V(b)))
        # Deliberately wrong mutation for R: drop vb even when atoms differ!
        if self.mut == "opt_r_wrong" and not self.mut_fired:
            aa, ab = vtree_atoms(ta), vtree_atoms(tb)
            if not (aa <= ab or ab <= aa):
                self.mut_fired = True
                self.gfree(vb)
                self.qlem(f"q{i}", f"has_bit {M(va)} k ≡ {self.V(n)}", "", f"({self.Q(a)} ∙ sym (and_self {self.V(a)}))")
                self.vtree[id(n)] = ("and", ta, tb, self.V(a), self.V(b))
                return va

        if self.opt_r:
            aa, ab = vtree_atoms(ta), vtree_atoms(tb)
            if aa <= ab:
                # V(b) implies V(a), so V(a) && V(b) ≡ V(b): drop va, keep vb!
                self.opt_stats["r_dropped"] += 1
                self.gfree(va)
                imp = prove_v_imp(ta, tb, "h")
                self.qlem(f"q{i}", f"has_bit {M(vb)} k ≡ {self.V(n)}", "",
                          f"({self.Q(b)} ∙ sym (and_imp_l {self.V(a)} {self.V(b)} (λ h. {imp})))")
                self.vtree[id(n)] = ("and", ta, tb, self.V(a), self.V(b))
                return vb
            if ab <= aa:
                # V(a) implies V(b), so V(a) && V(b) ≡ V(a): drop vb, keep va!
                self.opt_stats["r_dropped"] += 1
                self.gfree(vb)
                imp = prove_v_imp(tb, ta, "h")
                self.qlem(f"q{i}", f"has_bit {M(va)} k ≡ {self.V(n)}", "",
                          f"({self.Q(a)} ∙ sym (and_imp_r {self.V(a)} {self.V(b)} (λ h. {imp})))")
                self.vtree[id(n)] = ("and", ta, tb, self.V(a), self.V(b))
                return va

        v = self.gbin("and", f"w{i}", va, vb)
        self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", f"w{i}",
                  f"g_and {M(va)} {M(vb)} k {self.V(a)} {self.V(b)} {self.Q(a)} {self.Q(b)}")
        xa, xb = self.dirty.get(va[2], False), self.dirty.get(vb[2], False)
        self.dirty[v[2]] = xa and xb
        if not (xa and xb):
            self.lim(v, f"(lt_andl {M(va)} {M(vb)} {self.bound[va[2]]})" if xb else f"(lt_and {M(va)} {M(vb)} {self.bound[vb[2]]})")
        self.vtree[id(n)] = ("and", ta, tb, self.V(a), self.V(b))
        return v

    def low_valid_only(self, n):
        i = self.idx[id(n)]; kind = n[0]
        if kind == "const":
            return None
        if kind == "col":
            c = n[1]
            g = self.reload(self.greg[c])
            unf = f"gv{c}" if g[2] == f"gv{c}" else f"{g[2]} gv{c}"
            self.qlem(f"q{i}", f"has_bit {M(g)} k ≡ {self.V(n)}", unf, f"b_vmask v{c} off k hk al")
            self.vtree[id(n)] = ("atom", self.V(n))
            return g
        if kind == "keep":
            v = self.low_valid_only(n[2])
            if v is not None:
                self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", "", self.Q(n[2]))
                self.vtree[id(n)] = self.vtree.get(id(n[2]), ("atom", self.V(n)))
            return v
        if kind in F.ARITH:
            va = self.low_valid_only(n[1])
            self._pin_v(va)
            vb = self.low_valid_only(n[2])
            self._unpin_v(va)
            a, b = n[1], n[2]
            if self.valid(a) != self.valid(b):
                x_, v_ = (a, va) if self.valid(a) else (b, vb)
                pr = f"({self.Q(x_)} ∙ sym (and_true_r {self.V(x_)}))" if self.valid(a) else self.Q(x_)
                self.qlem(f"q{i}", f"has_bit {M(v_)} k ≡ {self.V(n)}", "", pr)
                xt = self.vtree.get(id(x_), ("atom", self.V(x_)))
                self.vtree[id(n)] = ("true_r", xt, self.V(x_)) if self.valid(a) else ("true_l", xt, self.V(x_))
                return v_
            if not self.valid(a):
                return None
            return self._combine_and_valid(n, i, a, va, b, vb)
        if kind == "if":
            vt = self.low_valid_only(n[2])
            self._pin_v(vt)
            vf = self.low_valid_only(n[3])
            self._unpin_v(vt)
            if not self.valid(n):
                return None
            same_v = self._try_same_mux_valid(n, i, vt, vf)
            if same_v is not None:
                return same_v
            km, ht, small, free_km = self._emit_cond(n, i)
            v = self._emit_if_valid(n, i, km, ht, small, vt, vf)
            if free_km: self.free(km)
            self.vtree[id(n)] = ("atom", self.V(n))
            return v
        raise ValueError(kind)

    def _try_same_mux_valid(self, n, i, vt, vf):
        if not (self.opt_r and vt is not None and vf is not None):
            return None
        tt = self.vtree.get(id(n[2]), ("atom", self.V(n[2])))
        tf = self.vtree.get(id(n[3]), ("atom", self.V(n[3])))
        if vtree_atoms(tt) != vtree_atoms(tf):
            return None
        self.opt_stats["r_dropped"] += 1
        self.gfree(vf)
        pred = SP.pred_term(n[1])
        Vt, Vf = self.V(n[2]), self.V(n[3])
        if Vt == Vf:
            pr = f"({self.Q(n[2])} ∙ sym (r_same {pred} {Vt}))"
        else:
            imp_tf = prove_v_imp(tf, tt, "h")
            imp_ft = prove_v_imp(tt, tf, "h")
            eq_tf = f"(bool_eq_iff {Vt} {Vf} (λ h. {imp_tf}) (λ h. {imp_ft}))"
            pr = f"({self.Q(n[2])} ∙ sym (r_same {pred} {Vt}) ∙ ap (λ x. cond {pred} {Vt} x) {eq_tf})"
        self.qlem(f"q{i}", f"has_bit {M(vt)} k ≡ {self.V(n)}", "", pr)
        self.vtree[id(n)] = ("atom", self.V(n))
        return vt

    def _emit_if_valid(self, n, i, km, ht, small, vt, vf):
        same_v = self._try_same_mux_valid(n, i, vt, vf)
        if same_v is not None:
            return same_v
        shared = (vt is not None and vf is not None and self._vhome(vt) == self._vhome(vf))
        if shared:
            self._pin_v(vt)
        try:
            v = super()._emit_if_valid(n, i, km, ht, small, vt, vf)
        finally:
            if shared:
                self._unpin_v(vt)
        self.vtree[id(n)] = ("atom", self.V(n))
        return v

    def low(self, n):
        i = self.idx[id(n)]; kind = n[0]

        # Fix (C): check CSE cache on compound nodes
        if self.opt_c and is_compound(n):
            ek = canon_key(n)
            if ek in self.cse_cache:
                r, v, first_n, rem, first_dir, vt_cached = self.cse_cache[ek]
                self.opt_stats["c_hits"] += 1
                rem -= 1
                if rem == 0:
                    del self.cse_cache[ek]
                    self.vec_pins[r[1]] = self.vec_pins.get(r[1], 1) - 1
                    if v is not None:
                        home = getattr(self, "home", {}).get(v[2], v[2])
                        self.v_pins[home] = self.v_pins.get(home, 1) - 1
                else:
                    self.cse_cache[ek] = (r, v, first_n, rem, first_dir, vt_cached)

                # Deliberately wrong mutation for C: return a different register!
                if self.mut == "opt_c_wrong" and not self.mut_fired:
                    self.mut_fired = True
                    wrong_r = self.lreg[sorted(self.cols)[0]] if self.cols else self.creg[self.consts[0]]
                    self.lem(f"p{i}", f"machine_lane size32 k {M(wrong_r)} ≡ u32of {self.E(n)}", "", self.P(first_n))
                    if v is not None:
                        v = self.reload(v)
                        self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", "", self.Q(first_n))
                        self.vtree[id(n)] = vt_cached
                    return wrong_r, v

                # Check if commuted (for add/mul)
                commuted = (kind in ("add", "mul") and (canon_key(n[1]), canon_key(n[2])) != first_dir)
                if commuted:
                    clem = "add_comm_u32" if kind == "add" else "mul_comm_u32"
                    pr_p = f"({self.P(first_n)} ∙ {clem} {self.E(first_n[1])} {self.E(first_n[2])})"
                else:
                    pr_p = self.P(first_n)
                self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", "", pr_p)
                if v is not None:
                    v = self.reload(v)
                    if commuted and self.valid(n[1]) and self.valid(n[2]):
                        pr_q = f"({self.Q(first_n)} ∙ and_comm {self.V(first_n[1])} {self.V(first_n[2])})"
                    elif commuted and (self.valid(n[1]) != self.valid(n[2])):
                        # One side is true: V(first_n) == V(n) because vld_term omits non-nullable side?
                        # Wait: vld_term emits "(V(a) && true)" or "(true && V(b))" — check!
                        if self.V(first_n) == self.V(n):
                            pr_q = self.Q(first_n)
                        else:
                            pr_q = f"({self.Q(first_n)} ∙ and_comm {self.V(first_n[1])} {self.V(first_n[2])})"
                    else:
                        pr_q = self.Q(first_n)
                    self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", "", pr_q)
                    if commuted:
                        if vt_cached[0] == "and":
                            self.vtree[id(n)] = ("and", vt_cached[2], vt_cached[1], vt_cached[4], vt_cached[3])
                        elif vt_cached[0] == "true_l":
                            self.vtree[id(n)] = ("true_r", vt_cached[1], vt_cached[2])
                        elif vt_cached[0] == "true_r":
                            self.vtree[id(n)] = ("true_l", vt_cached[1], vt_cached[2])
                        else:
                            self.vtree[id(n)] = vt_cached
                    else:
                        self.vtree[id(n)] = vt_cached
                return r, v

        # Compute (r, v)
        if kind == "col":
            c = n[1]; r = self.lreg[c]
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"ld{c}", f"b_load c{c} off k hk")
            g = self.reload(self.greg[c])
            unf = f"gv{c}" if g[2] == f"gv{c}" else f"{g[2]} gv{c}"
            self.qlem(f"q{i}", f"has_bit {M(g)} k ≡ {self.V(n)}", unf, f"b_vmask v{c} off k hk al")
            self.vtree[id(n)] = ("atom", self.V(n))
            return r, g
        if kind == "const":
            r = self.K(n[1])
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"{r[2]}", f"b_wconst {F.u32(n[1])} k {gen.z(n[1])} hk omega refl")
            return r, None
        if kind == "keep":
            r = self.K(0)
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"{r[2]}", f"b_wconst 0 k (pos 0) hk omega refl")
            v = self.low_valid_only(n[2])
            if v is not None:
                self.qlem(f"q{i}", f"has_bit {M(v)} k ≡ {self.V(n)}", "", self.Q(n[2]))
                self.vtree[id(n)] = self.vtree.get(id(n[2]), ("atom", self.V(n)))
            return r, v

        if kind == "mul" and self.opt_m and is_small_mul(n) is not None:
            x, k_val, commuted = is_small_mul(n)
            r, v = self._emit_small_mul(n, i, x, k_val, commuted)
        elif kind in F.ARITH:
            a, b = n[1], n[2]
            ra, va = self.low(a)
            self._pin_r(ra); self._pin_v(va)
            rb, vb = self.low(b)
            self._unpin_r(ra); self._unpin_v(va)
            ta, tb = self.E(a), self.E(b)
            self.free(ra); self.free(rb); r = self.alloc("vector", f"m{i}")
            self.op2(f"{F.ARITH[kind]} zmm{r[1]} zmm{ra[1]} zmm{rb[1]}", r, "m" + kind, ra, rb)
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"m{i}",
                     f"b_{kind} {M(ra)} {M(rb)} k ({ta}) ({tb}) (wrap32 (({ta}) {gen.Z_OP[kind]} ({tb}))) hk {self._raw_val(a, ra)} {self._raw_val(b, rb)} (w_{kind} ({ta}) ({tb}))")
            if self.valid(a) != self.valid(b):
                x_, v_ = (a, va) if self.valid(a) else (b, vb)
                pr = f"({self.Q(x_)} ∙ sym (and_true_r {self.V(x_)}))" if self.valid(a) else self.Q(x_)
                self.qlem(f"q{i}", f"has_bit {M(v_)} k ≡ {self.V(n)}", "", pr)
                xt = self.vtree.get(id(x_), ("atom", self.V(x_)))
                self.vtree[id(n)] = ("true_r", xt, self.V(x_)) if self.valid(a) else ("true_l", xt, self.V(x_))
                v = v_
            elif not self.valid(a):
                v = None
            else:
                v = self._combine_and_valid(n, i, a, va, b, vb)
        elif kind == "if":
            t, f = n[2], n[3]
            rt, vt = self.low(t)
            self._pin_r(rt); self._pin_v(vt)
            rf, vf = self.low(f)
            self._unpin_r(rt); self._unpin_v(vt)
            km, ht, small, free_km = self._emit_cond(n, i)
            pred = SP.pred_term(n[1])
            self.free(rt); self.free(rf); r = self.alloc("vector", f"m{i}"); self.ops(r, km, rt, rf)
            sel = f"b_select {M(km)} {M(rt)} {M(rf)} k {pred} {self.E(t)} {self.E(f)} hk {ht} (λ _. {self.P(t)}) (λ _. {self.P(f)})"
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"m{i}", sel)
            v = None
            if self.valid(n):
                v = self._emit_if_valid(n, i, km, ht, small, vt, vf)
            if free_km: self.free(km)
        else:
            raise ValueError(kind)

        # Register in CSE cache if eligible
        if self.opt_c and is_compound(n):
            ek = canon_key(n)
            if ek in self.cse_elig and ek not in self.cse_cache:
                cnt = self.cse_counts[ek]
                allow_v = (v is None) or (getattr(self, "home", {}).get(v[2], v[2]) in self.gcol) or self.cse_allow_computed_v
                if allow_v:
                    self.vec_pins[r[1]] = self.vec_pins.get(r[1], 0) + 1
                    if v is not None:
                        home = getattr(self, "home", {}).get(v[2], v[2])
                        self.v_pins[home] = self.v_pins.get(home, 0) + 1
                    first_dir = (canon_key(n[1]), canon_key(n[2])) if kind in ("add", "mul") else None
                    self.cse_cache[ek] = (r, v, n, cnt - 1, first_dir, self.vtree.get(id(n), ("atom", self.V(n))))
        return r, v


# ==================== Emission with Fix (P) support ====================

def keep_type(s):
    return "OKeep" if s.extra_keep else "GKeep"

def keep_fields(s):
    return G.KEEP + [f"k_{r}" for r in s.extra_keep]

def keep_rec(s, src=None):
    return "(record { " + "; ".join(f"{k} = {src + '.' + k if src else 'refl'}" for k in keep_fields(s)) + " })"


def okeep_def(s):
    if not s.extra_keep:
        return ""
    fields = "".join(f"  {k} : u.general {k[2:]} ≡ base.general {k[2:]}\n" for k in keep_fields(s))
    return f"record OKeep (base : Registers) (u : Registers) : Type 0 where\n{fields}\n"

def opt_prologue(s):
    p = []
    if not s.opt_p or 2 in s.cols:
        p.append("mov r10 (at rsp 8)")
    if not s.opt_p or 3 in s.cols:
        p.append("mov r11 (at rsp 24)")
    p += [f"sub rsp (imm {G.SHIFT})"]
    p += [f"mov (at rsp {8*k}) {r}" for k, r in enumerate(G.SAVED)]
    p += [f"mov {G.IDX} (imm 0)"]
    for idx_h, (kind, c, reg, slot, off) in enumerate(s.hoisted):
        use_off = off
        if s.mut == "opt_p_wrong" and idx_h == 0:
            use_off = G.voff((c + 1) % 4) if kind == "v" else G.voff(0)
            s.mut_fired = True
        p.append(f"mov {reg} (at rsp {use_off})")
    return p

def opt_load_bits(s, t, c, j, k=None):
    if c in s.vreg_map:
        reg = s.vreg_map[c]
        return [f"movzx {G.r32(t)} (word (indexed {reg} {G.IDX} 1 {2*j}))"] + ([f"kmovq k{k} {t}"] if k else [])
    return G.load_bits(t, c, j, k)

def opt_loads(s, j):
    out = [F.load_col(s.lreg[c][1], c, j) for c in s.cols]
    for c in G.order(s):
        t = s.greg[c][1] if c in s.greg else s.pool[0]
        src_ = c
        if s.mut == "swap" and c == s.vcols[0]: src_ = (c + 1) % 4
        out += opt_load_bits(s, t, src_, j, s.mreg[c][1] if c in s.mreg else None)
    return out

def opt_store(s, t, w, step, lab):
    reg = "rcx" if w == 64 else G.r16(t)
    if s.outv_reg is not None:
        return [f"mov (indexed {s.outv_reg} {G.IDX} 1 0) {reg}", f"lea rax (at rax {step})", f"lea {G.IDX} (at {G.IDX} {step // 8})", f"jmp {lab}"]
    return G.store(t, w, step, lab)

def opt_store64(s):
    o = opt_store(s, s.final[1], 64, 64, "wide")
    if s.mut == "store":
        idx = 0 if s.outv_reg is not None else 1
        o[idx] = o[idx].replace("rcx", "ecx")
    return o

def opt_tilecode(s, j, wide, cont):
    return G.code(opt_loads(s, j) + [x["insn"] for x in s.steps] + after(s, j, wide), cont)

def opt_record(s):
    hoisted_regs = {h[2] for h in s.hoisted}
    reg_parts = ["(s.general rdi ≡ entry.general rdi)"]
    if "rdx" not in hoisted_regs: reg_parts.append("(s.general rdx ≡ entry.general rdx)")
    if "r8" not in hoisted_regs: reg_parts.append("(s.general r8 ≡ entry.general r8)")
    reg_parts += ["(s.general rsi ≡ n)", "(s.general rax ≡ i)", "(s.general rsp ≡ entry.general rsp - 64)", "(i ≤ n)", "(i % 16 ≡ 0)"]
    f = [f"kept : s.general {G.IDX} ≡ i / 8"] + [f"sv_{r} : c 10 {G.SLOT0+k} ≡ entry.general {r}" for k, r in enumerate(G.SAVED)]
    f.append("regs : " + " × ".join(reg_parts))
    if not s.opt_p or 2 in s.cols: f.append("has_c2 : s.general r10 ≡ c 11 0")
    if not s.opt_p or 3 in s.cols: f.append("has_c3 : s.general r11 ≡ c 11 2")
    for kind, c, reg, slot, _ in s.hoisted:
        nm = f"has_v{c}" if kind == "v" else "has_outv"
        f.append(f"{nm} : s.general {reg} ≡ c 11 {slot}")
    f += [f"{nm} : c 11 {ix} ≡ element (on_stack entry 0) entry.memory {ix}" for nm, ix in STACK]
    f += [f"constants : {consts_t(s, 's')}"]
    f += [f"hc{k} : (j : ℕ) → c {k+1} j ≡ bits_at c{k} j" for k in range(4)]
    f += [f"hv{k} : (j : ℕ) → c {k+6} j ≡ get_or v{k} j 0" for k in range(4)]
    f += [f"filled : (j : ℕ) → j < i → c 0 j ≡ bits_at (tab_rows n (rows {A})) j",
          f"filledv : (w : ℕ) → w < i / 16 → c 5 w ≡ words_of (bitsrow {A}) w"]
    return f"record Prog (entry : Entry) (i : ℕ) (s : Registers) (c : Contents) {B} (n : ℕ) : Type 0 where\n" + "".join(f"  {x}\n" for x in f)

def opt_body(s):
    txt = G.body(s)
    if not s.extra_keep:
        return txt
    txt = txt.replace("GKeep", "OKeep")
    extra_rec = "".join(f"; k_{r} = kp.k_{r}" for r in s.extra_keep)
    txt = txt.replace("k_r15 = kp.k_r15 }", f"k_r15 = kp.k_r15{extra_rec} }}")
    return txt

def opt_eq_regs(s):
    base = "rdi rdx r8 rsi rax rsp r10 r11 r15".split()
    return base + list(s.extra_keep)

def opt_rn(s):
    m = {"rdi": "e_di", "rdx": "e_dx", "r8": "e_8", "rsi": "e_si", "rax": "e_ax", "rsp": "e_sp", "r10": "e_10", "r11": "e_11", "r15": "e_sv"}
    return [m.get(r, f"e_{r}") for r in opt_eq_regs(s)]

def opt_nextprog(s, filled, filledv):
    hoisted_regs = {h[2] for h in s.hoisted}
    reg_eqs = ["e_di"] + ([] if "rdx" in hoisted_regs else ["e_dx"]) + ([] if "r8" in hoisted_regs else ["e_8"]) + ["e_si", "e_ax", "e_sp"]
    regs = f"grind (now.regs, same_len, known.are_words, {', '.join(reg_eqs)})"
    has_parts = []
    if not s.opt_p or 2 in s.cols: has_parts.append(" has_c2 = e_10 ∙ now.has_c2 ∙ sym (ot 11 0 omega);")
    if not s.opt_p or 3 in s.cols: has_parts.append(" has_c3 = e_11 ∙ now.has_c3 ∙ sym (ot 11 2 omega);")
    rn_map = dict(zip(opt_eq_regs(s), opt_rn(s)))
    for kind, c, reg, slot, _ in s.hoisted:
        nm = f"has_v{c}" if kind == "v" else "has_outv"
        has_parts.append(f" {nm} = {rn_map[reg]} ∙ now.{nm} ∙ sym (ot 11 {slot} omega);")
    return f"(record {{ kept = grind (now.kept, e_sv, al);{G.KEPT} regs = {regs};{''.join(has_parts)}{G.carried()} constants = zs; filled = {filled}; filledv = {filledv}; }})"

def opt_prog_copy(s):
    parts = ["kept = now.kept", "regs = now.regs"]
    if not s.opt_p or 2 in s.cols: parts.append("has_c2 = now.has_c2")
    if not s.opt_p or 3 in s.cols: parts.append("has_c3 = now.has_c3")
    for kind, c, _, _, _ in s.hoisted:
        nm = f"has_v{c}" if kind == "v" else "has_outv"
        parts.append(f"{nm} = now.{nm}")
    parts += ["constants = now.constants", "filled = now.filled", "filledv = now.filledv"]
    parts += [f"{x} = now.{x}" for x in [y for y, _ in STACK] + ["sv_" + r for r in G.SAVED] + [f"h{t}{k}" for t in "cv" for k in range(4)]]
    return "(record { " + "; ".join(parts) + "; })"

def opt_tile(s, name, j, wide):
    o = "i" if j == 0 else f"(i + {16*j})"
    w = "(i / 16)" if j == 0 else f"((i + {16*j}) / 16)"
    kt = keep_type(s)
    eq_regs = opt_eq_regs(s)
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
    calls = [f"chunk0 {{𝓁}} entry {JA} {cont} s _ c {o} {keep_rec(s)} refl refl " + " ".join(ent(r) for r in s.live[0])]
    for k in range(1, len(s.cuts)):
        nm = " ".join(map(fn, s.live[k]))
        calls.append(f"(λ u kp kx {nm}. chunk{k} {{𝓁}} entry {JA} {cont} s u c {o} kp kx {nm}")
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
  later _ _ {ch} {cs} (kx) {fn(s.final)}
    (tile_rows {A} n {o} (u.vector {s.val[1]}) (c 0) {VC4} al2 room old {fn(s.val)}) (λ a j ha. other_area a j _ c ha))

{name} {{𝓁}} : {sig} (zin : {consts_t(s, 's')}){mid}
  → Block {J} ({opt_tilecode(s, j, wide, 'cont')}) s c
{name} {G.CN} cont i b0 s c now kb zin room acc old later =
  {pre}
  {txt}{close}
"""

def opt_loops(s):
    out = [opt_tile(s, "tile", 0, False)]
    kt = keep_type(s)
    eq_regs = opt_eq_regs(s)
    rn_list = opt_rn(s)
    rn_str = " ".join(rn_list)
    rn_map = dict(zip(eq_regs, rn_list))
    hoisted_regs = {h[2] for h in s.hoisted}
    n_regs_tuple = 8 - ("rdx" in hoisted_regs) - ("r8" in hoisted_regs)
    unders_ba = ", ".join(["_"] * (n_regs_tuple - 2) + ["below", "al"])
    G_hyp = "known.are_words, known.passes, now.regs, now.kept, e_ax, e_sp, e_sv, deep, word_rsp"
    pre = f"let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in\n  let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in\n  let ({unders_ba}) = now.regs in"
    sig = f"{G.CTX} (left i : ℕ) (s : Registers) (c : Contents) → n < i + left → Prog entry i s c {A} n"
    TC = G.code(opt_store(s, s.final[1], 16, 16, "blocks"), 'RattleAssembly.Machine.label finish ∷ ' + G.code(G.epilogue(s.mut)))
    eq_sig = " → ".join(f"u.general {r} ≡ s.general {r}" for r in eq_regs)
    if s.outv_reg is not None:
        w11_open, w11_close, w5_extra = "", "", f", now.has_outv, {rn_map[s.outv_reg]}"
    else:
        w11_open = "within 11 4 (grind (known.passes, now.regs, e_sp, deep, word_rsp)) (\n  "
        w11_close = ")"
        w5_extra = ""
    out.append(f"""
abbrev tcode : List Instruction
tcode = {TC}

ntail {{𝓁}} : {G.CTX} (i : ℕ) (s u : Registers) (c cc : Contents) (now : Prog entry i s c {A} n) → i + 16 ≤ n
  → {eq_sig} → ({consts_t(s, 'u')}) → {fact(s.final, 'u', 'i')}
  → ((j : ℕ) → j < i + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j) → ((a j : ℕ) → 0 < a → cc a j ≡ c a j)
  → ((s2 : Registers) (d2 : Contents) → Prog entry (i + 16) s2 d2 {A} n → From {J} blocks s2 d2) → Block {J} tcode u cc
ntail {G.CN} i s u c cc now room {rn_str} zs fm fr ot back =
  {pre}
  {w11_open}within 5 (i / 16) (grind ({G_hyp}, now.sov{w5_extra}, room, length_outv)) (
  back _ _ {opt_nextprog(s, 'fr', f'(b_store16 (bitsrow {A}) i _ (cc 5) al (λ w hw. ot 5 w omega ∙ now.filledv w hw) (fm ∙ tile_word {A} n i {G.TW} al room))')}){w11_close}

narrow {{𝓁}} : {sig} → From {J} blocks s c
unfolding bits_at
narrow {G.CN} zero i s c enough now = absurd (omega (now.regs, enough))
narrow {G.CN} (suc left) i s c enough now =
  {pre}
  run
  ((λ taken.
    let past : n < i + 16 = above_of_flag (i + 16) n (grind (taken, now.regs, known.are_words)) in
    let done : i ≡ n = past_block i n below al same_len past in
    run ({''.join(f'within 10 {G.SLOT0+k} (grind (known.passes, now.regs, deep, word_rsp)) (' for k in range(6))}
    (restore _ _ _ _ _ _ _ _ _ _ _ _ _ _ (grind (now.regs, known.passes, known.are_words)) {' '.join('now.sv_' + r for r in G.SAVED)}, tt,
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
    tile {{𝓁}} entry {G.CN[6:]} tcode i s (tested s 16) c now {keep_rec(s)} now.constants room tt now.filled
    (λ u cc {rn_str} zs acc fm fr ot. ntail {{𝓁}} entry {G.CN[6:]} i s u c cc now room {rn_str} zs fm fr ot
      (λ s2 d2 nx. narrow {G.CN} left (i + 16) s2 d2 (omega enough) nx)))
""")
    for j in range(4):
        out.append(opt_tile(s, f"wt{j}", j, True))
    b = [x["insn"] for x in s.steps]
    tailc = G.code(opt_store64(s) + ["label blocks"] + F.head(16, "finish") + opt_loads(s, 0) + b + after(s, 0, False) + opt_store(s, s.final[1], 16, 16, "blocks") + ["label finish"] + G.epilogue(s.mut))
    out.append(f"abbrev wc4 : List Instruction\nwc4 = {tailc}")
    for j in (3, 2, 1, 0):
        out.append(f"abbrev wg{j} : List Instruction\nwg{j} = {G.code(G.gather(s.final[1], j), f'wc{j+1}')}")
        out.append(f"abbrev wc{j} : List Instruction\nwc{j} = {opt_tilecode(s, j, True, f'wg{j}')}")
    W_ = lambda d: f"(word_of (bitsrow {A}) {'i' if d == 0 else f'(i + {d})'})"
    pk = lambda m: W_(0) if m == 0 else f"(pack{m} " + " ".join(W_(16 * d) for d in range(m + 1)) + ")"
    back = f"((i2 : ℕ) (s2 : Registers) (c2_ : Contents) → i2 ≡ i + 64 → Prog entry i2 s2 c2_ {A} n → From {J} wide s2 c2_)"
    keepv = "(λ w hw. ot 5 w omega ∙ now.filledv w hw)"
    for j in (3, 2, 1, 0):
        acc_in = "⊤" if j == 0 else f"t.general rcx ≡ {pk(j-1)}"
        o = "i" if j == 0 else f"(i + {16*j})"
        word = f"(fm ∙ tile_word {A} n {o} {G.TW} (omega al) (omega room))"
        accn = word if j == 0 else f"(push_eq {16*j} (u.general rcx) (u.general {s.final[1]}) {pk(j-1)} {W_(16*j)} (acc2 ∙ acc) {word})"
        g = (f"gat{j} {{𝓁}} : {G.CTX} (left i : ℕ) (s p u : Registers) (c cc : Contents) → n < i + left → i + 64 ≤ n → Prog entry i s c {A} n → {acc_in.replace('t.general','p.general')} → {back}\n"
             f"  → {eq_sig} → ({consts_t(s, 'u')}) → u.general rcx ≡ p.general rcx → {fact(s.final, 'u', o)}\n"
             f"  → ((j : ℕ) → j < {o} + 16 → cc 0 j ≡ bits_at (tab_rows n (rows {A})) j) → ((a j : ℕ) → 0 < a → cc a j ≡ c a j) → Block {J} wg{j} u cc\n"
             f"gat{j} {G.CN} left i s p u c cc enough room now acc back {rn_str} zs acc2 fm fr ot =\n  {pre}\n")
        if j < 3:
            has_p = []
            if not s.opt_p or 2 in s.cols: has_p.append(" has_c2 = now.has_c2 ∙ sym (ot 11 0 omega);")
            if not s.opt_p or 3 in s.cols: has_p.append(" has_c3 = now.has_c3 ∙ sym (ot 11 2 omega);")
            for kind, c, _, slot, _ in s.hoisted:
                nm = f"has_v{c}" if kind == "v" else "has_outv"
                has_p.append(f" {nm} = now.{nm} ∙ sym (ot 11 {slot} omega);")
            pr = f"(record {{ kept = now.kept;{G.KEPT} regs = now.regs;{''.join(has_p)}{G.carried()} constants = now.constants; filled = λ j hj. fr j (omega hj); filledv = {keepv}; }})"
            kn = "(record { " + "; ".join(f"k_{r} = {rn_map[r]}" for r in eq_regs) + " })"
            nx_ = f"(set_general rcx (u.general {s.final[1]}) u)" if j == 0 else f"(gpushed {s.final[1]} {16*j} (u.general {s.final[1]}) u)"
            g += f"  stage{j+1} {{𝓁}} entry {G.CN[6:]} left i s {nx_} cc enough room {pr} {kn} zs (u.general rcx) (u.general {s.final[1]}) refl {'tt' if j == 0 else '(acc2 ∙ acc)'} {word} (λ j hj. fr j (omega hj)) back\n"
        else:
            g += f"  {w11_open}within 5 (i / 16) (grind ({G_hyp}, now.sov{w5_extra}, room, length_outv)) (\n  back (i + 64) _ _ refl {opt_nextprog(s, '(λ j hj. fr j (omega hj))', f'(b_store64p (bitsrow {A}) i _ (cc 5) al {keepv} {accn})')}){w11_close}\n"
        out.append(g)
        if j == 0: ain, an, ap_ = "⊤", "acc", "acc"
        else:
            prev = "⊤" if j == 1 else f"pa ≡ {pk(j-2)}"
            val = "pm" if j == 1 else f"push {16*(j-1)} pa pm"
            ain = f"(pa pm : ℕ) → t.general rcx ≡ {val} → {prev} → pm ≡ {W_(16*(j-1))}"
            an = "pa pm hx hp hm"
            ap_ = "(hx ∙ hm)" if j == 1 else f"(hx ∙ push_eq {16*(j-1)} pa pm {pk(j-2)} {W_(16*(j-1))} hp hm)"
        out.append(f"stage{j} {{𝓁}} : {G.CTX} (left i : ℕ) (s t : Registers) (c : Contents) → n < i + left → i + 64 ≤ n → Prog entry i s c {A} n → {kt} s t → ({consts_t(s, 't')}) → {ain} → ((j : ℕ) → j < {o} → c 0 j ≡ bits_at (tab_rows n (rows {A})) j) → {back} → Block {J} wc{j} t c\n"
                   f"stage{j} {G.CN} left i s t c enough room now kt zt {an} old back =\n"
                   f"  wt{j} {{𝓁}} entry {G.CN[6:]} wg{j} i s t c now kt zt (omega room) tt old (λ u cc. gat{j} {{𝓁}} entry {G.CN[6:]} left i s t u c cc enough room now {ap_} back)\n")
    out.append(f"""
broad {{𝓁}} : {sig} → From {J} wide s c
broad {G.CN} zero i s c enough now = absurd (omega (now.regs, enough))
broad {G.CN} (suc left) i s c enough now =
  run
  ((λ taken. narrow {{𝓁}} entry {G.CN[6:]} (suc left) i (tested s 64) c enough {opt_prog_copy(s)}),
  λ more.
    let room : i + 64 ≤ n = at_most_of_flag (i + 64) n (grind (more, now.regs, known.are_words)) in
    stage0 {{𝓁}} entry {G.CN[6:]} (suc left) i s (tested s 64) c enough room now {keep_rec(s)} now.constants tt now.filled
      (λ i2 s2 c2_ same nx. broad {G.CN} left i2 s2 c2_ (omega (enough, same)) nx))
""")
    return "\n".join(out)

def opt_entry(s):
    se, si = s.expr, s.idx
    s.expr, s.idx = s.orig_expr, s.orig_idx
    try:
        now = "c0.now c1.now c2.now c3.now v0.now v1.now v2.now v3.now"
        ln = lambda t: " ".join([f"(lane c{k}.now {t})" for k in range(4)] + [f"(nb v{k}.now {t})" for k in range(4)])
        r = s.idx[id(s.expr)]
        init = "refl;" + "".join(f" sv_{r_} = " + " ∙ ".join([f"gslot_keep {G.SLOT0+m} {G.SLOT0+k} _ _ omega" for m in range(5, k, -1)] + [f"gslot_hit {G.SLOT0+k} _ _ (known.are_words {r_})"]) + ";" for k, r_ in enumerate(G.SAVED))
        cs = consts_v([f"(unfold kc{k} joined in refl)" for k in range(len(s.consts))])
        opens = ""
        closes = ""
        if not s.opt_p or 2 in s.cols:
            opens += "within 11 0 (grind known.passes) ("
            closes += ")"
        if not s.opt_p or 3 in s.cols:
            opens += "within 11 2 (grind known.passes) ("
            closes += ")"
        for k in range(6):
            opens += f"within 10 {G.SLOT0+k} (grind (known.passes, known.are_words)) ("
            closes += ")"
        for kind, c, reg, slot, _ in s.hoisted:
            opens += f"within 11 {slot} (grind (known.passes, known.are_words)) ("
            closes += ")"
        has_init = ""
        if not s.opt_p or 2 in s.cols: has_init += "has_c2 = refl; "
        if not s.opt_p or 3 in s.cols: has_init += "has_c3 = refl; "
        for kind, c, _, _, _ in s.hoisted:
            nm = f"has_v{c}" if kind == "v" else "has_outv"
            has_init += f"{nm} = refl; "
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
      {opens}
        broad {{𝓁}} entry out.old c0.now c1.now c2.now c3.now outv.old v0.now v1.now v2.now v3.now answer answer_v (length out.old)
        {' '.join(f"(λ j hj. valid.{'1.'*(k+1)}0.1 j (grind (hj, same)))" for k in range(4))}
        aligned refl {' '.join(['(grind (len0, len1, len2, len3))']*4)} lenov lenv0 lenv1 lenv2 lenv3
        (length_tab_rows (length out.old) wanted) refl refl known {' '.join(f"(λ w hw. valid.{'1.'*(6+k)}0.1 w hw)" for k in range(4))} (suc (length out.old)) 0 _ _ (grind known.passes) (record {{
          kept = {init} regs = grind (known.passes, same); {has_init}{"".join(f"{nm} = grind (known.holds 11 {ix}); " for nm, ix in STACK)}constants = {cs}; {"".join(f"hc{k} = λ _. refl; hv{k} = λ _. refl; " for k in range(4))}filled = λ j hj. absurd (omega hj); filledv = λ w hw. absurd (omega hw);
        }}){closes};
  }}
"""
    finally:
        s.expr, s.idx = se, si

def opt_program(s):
    p = opt_prologue(s)
    for i, v in enumerate(s.consts):
        p += [f"mov eax (imm {v})", f"vpbroadcastd zmm{i} eax"]
    p.append("mov rax (imm 0)")
    b = [x["insn"] for x in s.steps]
    p += ["label wide"] + F.head(64, "blocks")
    for j in range(4):
        p += opt_loads(s, j) + b + after(s, j, True) + G.gather(s.final[1], j)
    p += opt_store64(s)
    p += ["label blocks"] + F.head(16, "finish") + opt_loads(s, 0) + b + after(s, 0, False) + opt_store(s, s.final[1], 16, 16, "blocks") + ["label finish"] + G.epilogue(s.mut)
    return p

def opt_emit(s, out):
    low = SimpleNamespace(
        steps=[], consts=[], frame_slot={}, impl=s.orig_expr, expr=s.orig_expr, null_cols=[],
        vmask={}, load_base=0, insns=[], value_reg=0, final_mask=1,
        spec_order=s.orig_order, spec_index=s.orig_idx, sval=s.orig_sval,
    )
    lab = ", wide"
    rt = N.emit_main_rt(s.orig_expr, low)
    have = set(re.search(r"Mnemonics use (.*?) \}", rt).group(1).split(", "))
    extra = sorted({t for x in opt_program(s) for t in re.findall(r"[a-z]\w*", x)} - have - {"wide", "blocks", "finish"})
    rt = rt.replace("blocks, finish, cut0", "blocks, finish" + lab).replace(
        "vpcmpltd, sub,", "vpcmpltd, sub, " + ", ".join("not as invert_bits" if x == "not" else x for x in extra) + ","
    )
    rt = re.sub(
        r"machine_code \[.*?\n        \]",
        lambda _: "machine_code [\n" + ",\n".join("            " + re.sub(r"^not ", "invert_bits ", x) for x in opt_program(s)) + "\n        ]",
        rt, flags=re.S,
    )
    sp = N.emit_specs(s.orig_expr, low).replace("abbrev pub cut0 : ℕ\ncut0 = 2\n", "abbrev pub wide : ℕ\nwide = 2\n")
    hd = N.header(s.orig_expr, low).replace(", cut0", lab).replace("use modulo-lt", "use modulo-lt, modulo-mul").replace("◌-ℤ◌, ⊤", "◌-ℤ◌, ◌*ℤ◌, ⊤")
    hd += f"from CaseBlocks.Base use {', '.join(K0.pubnames('Base'))}\nfrom CaseBlocks.Blocks use {', '.join(K0.pubnames('Blocks'))}\n"
    hd += "from CaseBlocks.Gpr use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (HERE.parent / "gpr_spill_fix/Gpr.antt").read_text(), re.M)) + "\n"
    hd += "from CaseBlocks.Simp use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (HERE.parent / "gpr_spill_fix/Simp.antt").read_text(), re.M)) + "\n"
    hd += "from CaseBlocks.Opt use " + ", ".join(re.findall(r"^(?:abbrev |unfoldable )?pub (?:record )?([\w-]+)", (HERE / "Opt.antt").read_text(), re.M)) + "\n"
    hd += "from RattleAssembly.State use r9, rbx, rbp, r12, r13, r14, r15\n"
    hd += "from RattleIntegers.Integer use neg_ℤ\n"
    nb = N.HELPERS[N.HELPERS.index("nb_after :"):N.HELPERS.index("nb_at :")]
    fits = N.fits_block(low)[0].replace("wrapped_fits", "wrap32_fits")
    defs = "".join((f"unfoldable {nm} : ℕ\n{nm} = {bd}\n" if nm.startswith("kc") else f"unfoldable {nm} : {B} → ℕ → ℕ\n{nm} {A} off = {bd}\n") for nm, bd in s.defs)
    pr = "\n".join([
        hd, nb, N.rust_proofs(s.orig_expr, low), fits, defs, *s.lemmas,
        SP.simp_finals(s), opt_record(s), okeep_def(s), opt_body(s), opt_loops(s), opt_entry(s),
    ])
    out.mkdir(parents=True, exist_ok=True)
    for f, t in (("main.rt", rt), ("specs.antt", sp), ("invariants.antt", N.emit_invariants()), ("proofs.antt", pr)):
        (out / f).write_text(t)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("case"); ap.add_argument("out")
    ap.add_argument("--opt-p", action="store_true")
    ap.add_argument("--opt-r", action="store_true")
    ap.add_argument("--opt-c", action="store_true")
    ap.add_argument("--opt-m", action="store_true")
    ap.add_argument("--opt-all", action="store_true")
    ap.add_argument("--mutate")
    a = ap.parse_args()
    p, r, c, m = a.opt_p or a.opt_all, a.opt_r or a.opt_all, a.opt_c or a.opt_all, a.opt_m or a.opt_all
    e = json.loads(Path(a.case).read_text())
    e = e["expr"] if isinstance(e, dict) else e
    try:
        s = OptC(e, opt_p=p, opt_r=r, opt_c=c, opt_m=m, mutate=a.mutate)
        opt_emit(s, Path(a.out))
    except Decline as d:
        print(json.dumps({"declined": str(d)})); sys.exit(3)
    print(json.dumps({
        "changed": s.changed, "rules": s.rules, "declines": s.declines,
        "peak_gpr": s.peak, "spills": getattr(s, "spills", 0),
        "n_steps": len(s.steps), "opt": s.opt_stats,
    }))

if __name__ == "__main__":
    main()
