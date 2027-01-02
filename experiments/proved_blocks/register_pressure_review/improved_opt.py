#!/usr/bin/env python3
"""Clean, separate architectural improvements over experiment/register-pressure (849735e):
  - Fix A (sched_v2=True): Sethi-Ullman scheduling extended to 'if' branches and low_valid_only(),
    with validity-aware weights (const has 0 validity weight).
  - Fix B (remat_all=True): Generalized on-demand mov+vpbroadcastd rematerialization for BOTH
    comparison thresholds AND leaf 'const' values, supporting cap=0.
"""
import json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (PB / "lib", PB / "gpr_spill_fix", PB / "codegen_opts", PB / "scale"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import gpr as G
import simp as SP
import opt as O
from compose import F, M, Decline, gen


class ImprovedOptC(O.OptC):
    """Subclass of opt.OptC supporting Fix A (sched_v2) and Fix B (remat_all) independently."""

    def __init__(self, orig_expr, opt_p=True, opt_r=False, opt_c=False, opt_m=False, sched_v2=False, remat_all=False, cap=None):
        self.sched_v2 = sched_v2
        self.remat_all = remat_all
        self._cap = cap
        self.broadcasts = 0
        self.pending_thr = None
        self.cold = set()
        self.vweight = {}
        super().__init__(orig_expr, opt_p=opt_p, opt_r=opt_r, opt_c=opt_c, opt_m=opt_m)

    def _prepare_pressure(self):
        self.broadcasts = 0
        self.pending_thr = None
        self.cold = set()
        self.vweight = {}
        self.zweight = {}
        counts = {}

        def calc_w(n):
            k = n[0]
            if k == "const":
                v = F.u32(n[1])
                counts[v] = counts.get(v, 0) + 1
                self.vweight[id(n)] = 0; self.zweight[id(n)] = 1
                return (0, 1)
            if k == "col":
                self.vweight[id(n)] = 1; self.zweight[id(n)] = 1
                return (1, 1)
            if k == "keep":
                counts[0] = counts.get(0, 0) + 1
                vw, zw = calc_w(n[2])
                self.vweight[id(n)] = vw; self.zweight[id(n)] = zw
                return (vw, zw)
            if k in ("add", "sub", "mul"):
                (va, za), (vb, zb) = calc_w(n[1]), calc_w(n[2])
                vw = (va + 1) if (va == vb and va > 0) else max(va, vb)
                zw = (za + 1) if (za == zb) else max(za, zb)
                self.vweight[id(n)] = vw; self.zweight[id(n)] = zw
                return (vw, zw)
            if k == "if":
                if n[1][0] != "valid":
                    v = F.u32(n[1][2])
                    counts[v] = counts.get(v, 0) + 1
                (vt, zt), (vf, zf) = calc_w(n[2]), calc_w(n[3])
                vw = (vt + 1) if (vt == vf and vt > 0) else max(vt, vf)
                zw = (zt + 1) if (zt == zf) else max(zt, zf)
                self.vweight[id(n)] = vw; self.zweight[id(n)] = zw
                return (vw, zw)
            self.vweight[id(n)] = 1; self.zweight[id(n)] = 1
            return (1, 1)

        calc_w(self.expr)
        if self.remat_all and self._cap is not None:
            ranked = sorted(counts.keys(), key=lambda v: (-counts[v], v))
            self.cold = set(ranked[max(0, self._cap):])

    def _plan_body(self):
        self._prepare_pressure()
        # Run standard _plan_body logic with self.cold excluded from resident self.consts
        self.consts = []; self.cols = set(); self.vcols = set(); self.kcols = set(); self.uses = {}
        if self.opt_c:
            def count_sub(n):
                if not isinstance(n, list): return
                if O.is_compound(n):
                    ek = O.canon_key(n)
                    self.cse_counts[ek] = self.cse_counts.get(ek, 0) + 1
                if n[0] == "keep":
                    return
                for x in n[1:]:
                    if isinstance(x, list):
                        count_sub(x)
            count_sub(self.expr)
            self.cse_elig = {ek for ek, cnt in self.cse_counts.items() if cnt >= 2}
        else:
            self.cse_elig = set()
        seen_cse = set()
        def K(v):
            v = F.u32(v)
            if v not in self.consts and v not in self.cold:
                self.consts.append(v)
        def scan_valid(n):
            k = n[0]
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
            if self.opt_c and O.is_compound(n):
                ek = O.canon_key(n)
                if ek in self.cse_elig:
                    if ek in seen_cse:
                        return
                    seen_cse.add(ek)
            if k == "const":
                K(n[1])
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
        self.fg = list(self.pool); self.peak = 0; self.ng = 0; self.mutated = False; self.gcol = {}; self.dirty = {}; self.bound = {}
        self.canon = {}; self.inner = {}
        for c in self.vcols:
            if not self.uses.get(c): continue
            r = self.galloc(f"gv{c}"); self.greg[c] = r; self.gcol[r[2]] = c
            self.d(r[2], f"mvmask v{c} off"); self.lim(r, f"(lt_in v{c} n off fit_v{c} length_v{c} room)")
        val, vld = self.low(self.expr)
        assert self.pending_thr is None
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

    def _remat_vec(self, v_u):
        if not self.fg:
            raise Decline("general registers exhausted (no scratch for remat)")
        self.broadcasts += 1
        scalar = self.galloc(f"imm{self.broadcasts}")
        vec = self.alloc("vector", f"bc{self.broadcasts}")
        self.step(f"mov {G.r32(scalar[1])} (imm {v_u})", scalar, [], str(v_u),
                  lambda f: f"(unfold {scalar[2]} in refl)", lambda f: str(v_u))
        def eq_fn(f):
            return (f"eq1 (λ y. mconst (y % (2 ^ 32))) {f[1]} {M(scalar)} {M(vec)} "
                    f"{f[0]} (unfold {scalar[2]} {vec[2]} in refl)")
        self.step(f"vpbroadcastd zmm{vec[1]} {G.r32(scalar[1])}", vec,
                  [scalar], f"mconst {v_u}", eq_fn,
                  lambda f: f"(mconst ({f[0]} % (2 ^ 32)))")
        self.gfree(scalar)
        return vec

    def K(self, v):
        v_u = F.u32(v)
        if v_u not in self.cold:
            return super().K(v)
        return self._remat_vec(v_u)

    def _emit_cond(self, n, i):
        cond = n[1]
        if cond[0] != "valid" and F.u32(cond[2]) in self.cold:
            orig_K = self.K
            def K_thr(v):
                vec = orig_K(v)
                self.pending_thr = vec
                return vec
            self.K = K_thr
            try:
                return super()._emit_cond(n, i)
            finally:
                self.K = orig_K
        return super()._emit_cond(n, i)

    def opc(self, insn, dst, order, signed, a, b):
        super().opc(insn, dst, order, signed, a, b)
        if self.pending_thr is not None:
            assert b == self.pending_thr
            self.free(b)
            self.pending_thr = None

    def low_valid_only(self, n):
        if not self.sched_v2:
            return super().low_valid_only(n)
        i = self.idx[id(n)]; kind = n[0]
        if kind in F.ARITH:
            a, b = n[1], n[2]
            if (self.vweight[id(b)], self.zweight[id(b)]) > (self.vweight[id(a)], self.zweight[id(a)]):
                vb = self.low_valid_only(b); self._pin_v(vb)
                va = self.low_valid_only(a); self._unpin_v(vb)
            else:
                va = self.low_valid_only(a); self._pin_v(va)
                vb = self.low_valid_only(b); self._unpin_v(va)
            if self.valid(a) != self.valid(b):
                x_, v_ = (a, va) if self.valid(a) else (b, vb)
                pr = f"({self.Q(x_)} ∙ sym (and_true_r {self.V(x_)}))" if self.valid(a) else self.Q(x_)
                self.qlem(f"q{i}", f"has_bit {M(v_)} k ≡ {self.V(n)}", "", pr)
                xt = self.vtree.get(id(x_), ("atom", self.V(x_)))
                self.vtree[id(n)] = ("true_r", xt, self.V(x_)) if self.valid(a) else ("true_l", xt, self.V(x_))
                return v_
            if not self.valid(a): return None
            return self._combine_and_valid(n, i, a, va, b, vb)
        if kind == "if":
            t, f = n[2], n[3]
            if (self.vweight[id(f)], self.zweight[id(f)]) > (self.vweight[id(t)], self.zweight[id(t)]):
                vf = self.low_valid_only(f); self._pin_v(vf)
                vt = self.low_valid_only(t); self._unpin_v(vf)
            else:
                vt = self.low_valid_only(t); self._pin_v(vt)
                vf = self.low_valid_only(f); self._unpin_v(vt)
            if not self.valid(n): return None
            km, ht, small, free_km = self._emit_cond(n, i)
            v = self._emit_if_valid(n, i, km, ht, small, vt, vf)
            if free_km: self.free(km)
            self.vtree[id(n)] = ("atom", self.V(n))
            return v
        return super().low_valid_only(n)

    def low(self, n):
        if not self.sched_v2:
            return super().low(n)
        i = self.idx[id(n)]; kind = n[0]
        if self.opt_c and O.is_compound(n):
            ek = O.canon_key(n)
            if ek in self.cse_cache:
                return super().low(n)
        if kind in F.ARITH:
            a, b = n[1], n[2]
            if (self.vweight[id(b)], self.zweight[id(b)]) > (self.vweight[id(a)], self.zweight[id(a)]):
                rb, vb = self.low(b); self._pin_r(rb); self._pin_v(vb)
                ra, va = self.low(a); self._unpin_r(rb); self._unpin_v(vb)
            else:
                ra, va = self.low(a); self._pin_r(ra); self._pin_v(va)
                rb, vb = self.low(b); self._unpin_r(ra); self._unpin_v(va)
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
            elif not self.valid(a): v = None
            else: v = self._combine_and_valid(n, i, a, va, b, vb)
            self._cse_register(n, kind, r, v)
            return r, v
        if kind == "if":
            t, f = n[2], n[3]
            if (self.vweight[id(f)], self.zweight[id(f)]) > (self.vweight[id(t)], self.zweight[id(t)]):
                rf, vf = self.low(f); self._pin_r(rf); self._pin_v(vf)
                rt, vt = self.low(t); self._unpin_r(rf); self._unpin_v(vf)
            else:
                rt, vt = self.low(t); self._pin_r(rt); self._pin_v(vt)
                rf, vf = self.low(f); self._unpin_r(rt); self._unpin_v(vt)
            km, ht, small, free_km = self._emit_cond(n, i)
            pred = SP.pred_term(n[1])
            self.free(rt); self.free(rf); r = self.alloc("vector", f"m{i}"); self.ops(r, km, rt, rf)
            sel = f"b_select {M(km)} {M(rt)} {M(rf)} k {pred} {self.E(t)} {self.E(f)} hk {ht} (λ _. {self.P(t)}) (λ _. {self.P(f)})"
            self.lem(f"p{i}", f"machine_lane size32 k {M(r)} ≡ u32of {self.E(n)}", f"m{i}", sel)
            v = None
            if self.valid(n):
                v = self._emit_if_valid(n, i, km, ht, small, vt, vf)
            if free_km: self.free(km)
            self._cse_register(n, kind, r, v)
            return r, v
        return super().low(n)


    def _cse_register(self, n, kind, r, v):
        if self.opt_c and O.is_compound(n):
            ek = O.canon_key(n)
            if ek in self.cse_elig and ek not in self.cse_cache:
                cnt = self.cse_counts[ek]
                allow_v = (v is None) or (getattr(self, "home", {}).get(v[2], v[2]) in self.gcol) or self.cse_allow_computed_v
                if allow_v:
                    self.vec_pins[r[1]] = self.vec_pins.get(r[1], 0) + 1
                    if v is not None:
                        home = getattr(self, "home", {}).get(v[2], v[2])
                        self.v_pins[home] = self.v_pins.get(home, 0) + 1
                    first_dir = (O.canon_key(n[1]), O.canon_key(n[2])) if kind in ("add", "mul") else None
                    self.cse_cache[ek] = (r, v, n, cnt - 1, first_dir, self.vtree.get(id(n), ("atom", self.V(n))))


def recover_improved(expr, fix_a=True, fix_b=True, opt_c=False):
    """Fallback driver for Fix A, Fix B, or Fix AB (with optional verified in-stage CSE)."""
    attempts = [(False, False, None)]
    if fix_a:
        attempts.append((True, False, None))
    if fix_b:
        for cap in range(28, -1, -1):
            attempts.append((fix_a, True, cap))
    c_modes = [True, False] if opt_c else [False]
    last = None
    for use_c in c_modes:
        for sa, rb, cap in attempts:
            try:
                return ImprovedOptC(json.loads(json.dumps(expr)), opt_p=True, opt_r=use_c, opt_c=use_c, sched_v2=sa, remat_all=rb, cap=cap)
            except Decline as ex:
                last = ex
                if rb and "vector" not in str(ex):
                    break
    raise last


def emit_tail_safe(c, outdir):
    """Emit via opt_tail.emit_tail while restoring global G.SPACE on exit."""
    import opt_tail
    had = "vpbroadcastd" in G.SPACE
    prev = G.SPACE.get("vpbroadcastd")
    try:
        if getattr(c, "remat_all", False) or getattr(c, "broadcasts", 0) > 0:
            G.SPACE["vpbroadcastd"] = F.M + "Vectors."
        return opt_tail.emit_tail(c, outdir)
    finally:
        if had:
            G.SPACE["vpbroadcastd"] = prev
        else:
            G.SPACE.pop("vpbroadcastd", None)
