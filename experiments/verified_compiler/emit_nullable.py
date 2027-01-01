#!/usr/bin/env python3
"""Emit a CASE kernel over nullable columns, with a proof that rewrites one instruction at a time.

Every column has an Arrow validity bitmap, passed as a `&[u16]`: row t is valid when bit t % 16
of word t / 16 is set. The kernel also writes an output bitmap. The semantics are Spark's:
arithmetic is null when an operand is null, a constant is valid, and `if (c cmp k) a b` takes
the else branch when c is null, so its validity is the chosen branch's. Values are still
computed at null rows, with the effective condition, so the contract fixes every output bit.

The tile computes three kinds of lanes. A comparison reads a filled column, the column where
it is valid and INT32_MIN (for `>`) or INT32_MAX (for `<`) where it is null, so a null row
fails the comparison. Validity is a lane of all ones or zero: `vpmovm2d` spreads a column's
bitmap, `vpandd` joins two operands, and `vpblendmd` selects a branch under the effective
condition. `vpmovd2m` turns the result into the output word.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import emit_case_batch as gen
import emit_factored as fac

ONES = 4294967295
FILL = {"gt": -2147483648, "lt": 2147483647}
REG = fac.REG
VEC = fac.VEC
AVX = fac.AVX
GENR = fac.GENR
PLACE = fac.PLACE
MACH = fac.MACH
CHUNK = fac.CHUNK
NCOL = 4
# With constants in the frame, the kernel moves rsp down by SHIFT bytes at entry and back before
# `ret`, and keeps the constants at non-negative offsets from it. Nothing it uses then lies below
# rsp, where a signal handler running on the same stack would write.
SHIFT = 0
# Lower each node's validity right after its value, so one mask serves both blends.
PAIR = True
# Keep each column's validity in a mask register and AND it into each comparison, rather than
# comparing a filled copy of the column.
KAND = False
# Compare each nullable column under its validity mask, `vpcmpgtd k{v}`, rather than a filled copy.
# The masked compare is in the extended assembly model only (`--masked-compare`).
MCMP = False
# A constant that does not fit in a register, and is only ever the last operand of a compare,
# add, sub or mul, is kept in a 64-byte slot of the frame and read as a memory operand, rather
# than reloaded with two instructions at each use.
FRAMED = True
FRAME_SLOTS = 16


def z(n: int) -> str:
    return gen.z(n)


def cols(fmt: str, sep: str = " ") -> str:
    return sep.join(fmt.format(k=k) for k in range(NCOL))


def CS() -> str:
    return cols("c{k}")


def VS() -> str:
    return cols("v{k}")


def BS() -> str:
    return cols("b{k}")


def ARGS() -> str:
    return CS() + " " + VS()


def SARGS() -> str:
    return CS() + " " + BS()


def VCS() -> str:
    return cols("vc{k}")


def binders() -> str:
    return f"({CS()} : List ℤ) ({VS()} : List ℕ)"


def sbinders() -> str:
    return f"({CS()} : ℤ) ({BS()} : Bool)"


def sfun(result: str) -> str:
    return " → ".join(["ℤ"] * NCOL + ["Bool"] * NCOL + [result])


def mfun() -> str:
    return " → ".join(["List ℤ"] * NCOL + ["List ℕ"] * NCOL + ["ℕ", "ℕ"])


def lanes(at: str) -> str:
    return cols("(lane c{k} (" + at + "))") + " " + cols("(nb v{k} (" + at + "))")


def lanes_of(at: str, cs: str = "c", vs: str = "v") -> str:
    return " ".join(f"(lane {cs}{k} ({at}))" for k in range(NCOL)) + " " + " ".join(
        f"(nb {vs}{k} ({at}))" for k in range(NCOL)
    )


def valid_hyps(at: str = "off + k") -> str:
    return "".join(f"\n    → IsValid (signed size32) (get_or c{k} ({at}) (pos 0))" for k in range(NCOL))


def pred_lane(pred: str) -> str:
    pred = gen.re.sub(r"\bc(\d+)\b", r"(lane c\1 (off + k))", pred)
    return gen.re.sub(r"\bb(\d+)\b", r"(nb v\1 (off + k))", pred)


def pred_of(cmp) -> str:
    return f"(b{cmp[1]} && {gen.pred_of(cmp)})"


# ---------------------------------------------------------------- expressions


def columns_of(expr) -> int:
    return fac.columns_of(expr)


class Validity:
    """The validity of each node, as a lane expression, or None when the node is always valid."""

    def __init__(self, expr) -> None:
        self.memo: dict[int, object] = {}
        self.vb: dict[int, list] = {}
        self.cmps: dict[int, list] = {}
        self.ones = ["ones"]
        self.root = self.of(expr)

    def of(self, node):
        key = id(node)
        if key in self.memo:
            return self.memo[key]
        kind = node[0]
        if kind == "col":
            out = self.vb.setdefault(node[1], ["vb", node[1]])
        elif kind == "const":
            out = None
        elif kind in gen.ARITH:
            a, b = self.of(node[1]), self.of(node[2])
            if a is None:
                out = b
            elif b is None:
                out = a
            else:
                out = ["vand", a, b]
        elif kind == "if":
            a, b = self.of(node[2]), self.of(node[3])
            if a is None and b is None:
                out = None
            else:
                cmp = node[1] if PAIR else self.cmps.setdefault(id(node[1]), list(node[1]))
                out = ["vif", cmp, a if a is not None else self.ones, b if b is not None else self.ones]
        else:
            raise ValueError(node)
        self.memo[key] = out
        return out


def frameable(expr) -> set[int]:
    """Constants whose every use can read memory: a threshold, or an arithmetic operand that is
    already the instruction's last one. A first operand stays out of the frame, so that no
    operand is swapped and each piece keeps the specification's order. So do the constants the
    lowering adds itself: the fill values INT32_MIN and INT32_MAX of compared columns, and -1
    for all-ones validity lanes. A blend takes them as its first source, which cannot be memory."""
    ok: set[int] = set()
    bad: set[int] = set()
    seen: set[int] = set()

    def use(node, fine: bool) -> None:
        if node[0] == "const":
            (ok if fine else bad).add(node[1])

    def walk(node) -> None:
        if id(node) in seen:
            return
        seen.add(id(node))
        kind = node[0]
        if kind in gen.ARITH:
            left, right = node[1], node[2]
            use(right, True)
            use(left, False)
            walk(left)
            walk(right)
        elif kind == "if":
            if node[1][0] != "valid":
                # A masked compare reads both operands from registers.
                (bad if MCMP else ok).add(node[1][2])
            use(node[2], False)
            use(node[3], False)
            walk(node[2])
            walk(node[3])
        elif kind == "const":
            pass

    walk(expr)
    if expr[0] == "const":
        bad.add(expr[1])
    bad |= {FILL[op] for _, op in comparisons(expr)}
    vz = Validity(expr)
    if vz.root is None or uses_ones(vz.root):
        # All-ones validity lanes are a register operand of vpblendmd as well.
        bad.add(-1)
    return ok - bad


def strip_valid(expr):
    """For the base class's constant counting: a bare validity test has no threshold, so its `if`
    is counted as a node that only walks its two branches."""
    memo = {}

    def walk(n):
        if id(n) in memo:
            return memo[id(n)]
        if n[0] in gen.ARITH:
            out = [n[0], walk(n[1]), walk(n[2])]
        elif n[0] == "if":
            if n[1][0] == "valid":
                out = ["add", walk(n[2]), walk(n[3])]
            else:
                out = ["if", n[1], walk(n[2]), walk(n[3])]
        else:
            out = n
        memo[id(n)] = out
        return out

    return walk(expr)


def valid_tests(expr) -> set[int]:
    found: set[int] = set()
    seen: set[int] = set()

    def walk(node) -> None:
        if id(node) in seen:
            return
        seen.add(id(node))
        if node[0] in gen.ARITH:
            walk(node[1])
            walk(node[2])
        elif node[0] == "if":
            if node[1][0] == "valid":
                found.add(node[1][1])
            walk(node[2])
            walk(node[3])

    walk(expr)
    return found


def comparisons(expr) -> set[tuple[int, str]]:
    found: set[tuple[int, str]] = set()
    seen: set[int] = set()

    def walk(node) -> None:
        if id(node) in seen:
            return
        seen.add(id(node))
        if node[0] in gen.ARITH:
            walk(node[1])
            walk(node[2])
        elif node[0] == "if":
            if node[1][0] != "valid":
                found.add((node[1][1], node[1][0]))
            walk(node[2])
            walk(node[3])

    walk(expr)
    return found


def uses_ones(vz) -> bool:
    seen: set[int] = set()

    def walk(node) -> bool:
        if node is None or id(node) in seen:
            return False
        seen.add(id(node))
        if node[0] == "ones":
            return True
        if node[0] == "vand":
            return walk(node[1]) or walk(node[2])
        if node[0] == "vif":
            return walk(node[2]) or walk(node[3])
        return False

    return walk(vz)


def vb_columns(vz) -> set[int]:
    found: set[int] = set()
    seen: set[int] = set()

    def walk(node) -> None:
        if node is None or id(node) in seen:
            return
        seen.add(id(node))
        if node[0] == "vb":
            found.add(node[1])
        elif node[0] == "vand":
            walk(node[1])
            walk(node[2])
        elif node[0] == "vif":
            walk(node[2])
            walk(node[3])

    walk(vz)
    return found


# ---------------------------------------------------------------- lowering


class NullLower(fac.Track):
    """Lowers the value expression and then its validity, in one tile."""

    evicts = False

    def consts_needed(self, expr) -> list[int]:
        found = gen.Lower.consts_needed(self, strip_valid(expr))
        fills = set() if MCMP else comparisons(expr)
        for op in ("gt", "lt"):
            if any(o == op for _, o in fills) and FILL[op] not in found:
                found.append(FILL[op])
        vz = Validity(expr)
        if (vz.root is None or uses_ones(vz.root)) and -1 not in found:
            found.append(-1)
        return found

    @classmethod
    def lower_expr(cls, expr, allow_remat: bool = False, fuse: bool = False):
        # Evict constants that can live in the frame first, the least used first; only then
        # constants that would have to be reloaded.
        values = cls().consts_needed(expr)
        uses = cls.const_uses(expr)
        framable = frameable(expr) if FRAMED else set()
        order = sorted(values, key=lambda v: (v not in framable, uses.get(v, 0), -values.index(v)))
        resident = set(values)
        while True:
            low = cls(resident=resident, allow_remat=allow_remat)
            low.fuse = fuse
            try:
                root = low.run(expr)
                return low, root
            except RuntimeError:
                if not allow_remat or not order:
                    raise
                resident = resident - {order.pop(0)}

    @staticmethod
    def const_uses(expr) -> dict[int, int]:
        uses = gen.Lower.const_uses(strip_valid(expr))
        for col, op in set() if MCMP else comparisons(expr):
            uses[FILL[op]] = uses.get(FILL[op], 0) + 1
        uses[-1] = uses.get(-1, 0) + 1
        return uses

    def opnd(self, reg: int) -> str:
        if reg >= 100:
            return f"(at rsp {64 * (reg - 100)})"
        return f"zmm{reg}"

    def const_reg(self, value: int) -> int:
        slot = self.frame_slot.get(value) if hasattr(self, "frame_slot") else None
        if slot is not None:
            return 100 + slot
        return super().const_reg(value)

    def const_piece(self, value: int) -> int:
        slot = self.frame_slot.get(value) if hasattr(self, "frame_slot") else None
        if slot is not None:
            return self.vec[100 + slot]
        return super().const_piece(value)

    def bind(self, key, reg, fields, table) -> None:
        if fields["kind"] == "arith":
            parts = self.insns[-1].split()
            a, b = int(parts[2][3:]), int(parts[3][3:])
            if a >= 100:
                raise SystemExit("a framed constant can only be the last operand")
            self.insns[-1] = f"{parts[0]} {parts[1]} zmm{a} {self.opnd(b)}"
            fields["mem"] = b >= 100
        gen.Lower.bind(self, key, reg, fields, table)
        insn = self.insns[-1]
        at = len(self.insns)
        if self.steps and self.steps[-1].get("at") == at:
            return
        kind = "mask" if fields["kind"] in ("cmpn", "signs", "cmp", "kand", "mcmp") else "vec"
        self.steps.append({"insn": insn, "kind": kind, "reg": reg, "piece": table[reg], "off": "i", "at": at})

    @staticmethod
    def children(node) -> tuple:
        if node[0] in gen.ARITH or node[0] == "vand":
            return (node[1], node[2])
        if node[0] in ("if", "vif"):
            return (node[1], node[2], node[3])
        return ()

    def prepare_both(self, expr, vz) -> None:
        self.count_uses([expr, vz])

    def release_mask(self, mask: int) -> None:
        # A column's validity mask that bare validity tests read stays for the whole tile.
        if mask in getattr(self, "resident_masks", ()):
            return
        super().release_mask(mask)

    def lower_pred(self, cmp) -> int:
        cached = self.memo_mask.get(id(cmp))
        if cached is not None:
            return cached
        if cmp[0] == "valid":
            # A condition that pruning reduced to the column's validity reads its resident mask.
            m, p = self.vmask[cmp[1]]
            self.memo_mask[id(cmp)] = m
            self.node_piece[id(cmp)] = p
            return m
        op, col, imm = cmp
        if KAND:
            return self.lower_pred_kand(cmp)
        if MCMP:
            return self.lower_pred_mcmp(cmp)
        src = self.fill_reg[(col, op)]
        cst_piece = self.const_piece(imm)
        left, right = (self.vec[src], cst_piece) if op == "gt" else (cst_piece, self.vec[src])
        if FRAMED and op == "lt":
            left, right = self.vec[src], cst_piece
        key = ("cmp", op, left, right)
        reused = self.reuse(key)
        if reused is not None:
            self.memo_mask[id(cmp)] = reused
            self.node_piece[id(cmp)] = self.mask[reused]
            return reused
        cst = self.const_reg(imm)
        mask = self.alloc_mask()
        if op == "gt":
            self.insns.append(f"vpcmpgtd k{mask} zmm{src} {self.opnd(cst)}")
            order = "after"
        elif FRAMED:
            self.insns.append(f"vpcmpltd k{mask} zmm{src} {self.opnd(cst)}")
            left, right, order = self.vec[src], cst_piece, "before"
        else:
            self.insns.append(f"vpcmpgtd k{mask} zmm{cst} zmm{src}")
            order = "after"
        self.release(cst)
        fields = {"kind": "cmpn", "left": left, "right": right, "pred": pred_of(cmp), "col": col, "op": op, "imm": imm,
                  "order": order, "mem": cst >= 100}
        self.bind(key, mask, fields, self.mask)
        self.memo_mask[id(cmp)] = mask
        self.node_piece[id(cmp)] = self.mask[mask]
        return mask

    def lower_pred_kand(self, cmp) -> int:
        op, col, imm = cmp
        src = self.load_base + col
        cst_piece = self.const_piece(imm)
        left, right = (self.vec[src], cst_piece) if op == "gt" else (cst_piece, self.vec[src])
        vm, vp = self.vmask[col]
        raw_key = ("cmp", left, right)
        key = ("kand", vp, raw_key)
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
        self.bind(raw_key, mask, {"kind": "cmp", "left": left, "right": right, "pred": gen.pred_of(cmp)}, self.mask)
        raw_piece = self.mask[mask]
        self.insns.append(f"kandq k{mask} k{vm} k{mask}")
        self.bind(key, mask, {"kind": "kand", "a": vp, "b": raw_piece, "pred": pred_of(cmp)}, self.mask)
        self.memo_mask[id(cmp)] = mask
        self.node_piece[id(cmp)] = self.mask[mask]
        return mask

    def lower_pred_mcmp(self, cmp) -> int:
        op, col, imm = cmp
        src = self.load_base + col
        cst_piece = self.const_piece(imm)
        vm, vp = self.vmask[col]
        left, right = self.vec[src], cst_piece
        key = ("mcmp", vp, op, left, right)
        reused = self.reuse(key)
        if reused is not None:
            self.memo_mask[id(cmp)] = reused
            self.node_piece[id(cmp)] = self.mask[reused]
            return reused
        cst = self.const_reg(imm)
        if cst >= 100:
            raise SystemExit("a masked compare reads its threshold from a register")
        mask = self.alloc_mask()
        name, order = ("vpcmpgtd_masked", "after") if op == "gt" else ("vpcmpltd_masked", "before")
        self.insns.append(f"{name} k{mask} k{vm} zmm{src} zmm{cst}")
        self.release(cst)
        fields = {"kind": "mcmp", "valid": vp, "left": left, "right": right, "pred": pred_of(cmp), "col": col,
                  "op": op, "imm": imm, "order": order}
        self.bind(key, mask, fields, self.mask)
        self.memo_mask[id(cmp)] = mask
        self.node_piece[id(cmp)] = self.mask[mask]
        return mask

    def lower_value(self, expr) -> int:
        kind = expr[0]
        if kind == "vb":
            reg = self.vb_reg[expr[1]]
            self.memo_vec[id(expr)] = reg
            self.node_piece[id(expr)] = self.vec[reg]
            return reg
        if kind == "ones":
            cached = self.memo_vec.get(id(expr))
            if cached is not None:
                return cached
            reg = self.const_reg(-1)
            self.memo_vec[id(expr)] = reg
            self.node_piece[id(expr)] = self.vec[reg]
            return reg
        if kind == "vand":
            cached = self.memo_vec.get(id(expr))
            if cached is not None:
                return cached
            left = self.lower_value(expr[1])
            right = self.lower_value(expr[2])
            key = ("vand", self.vec[left], self.vec[right])
            reused = self.reuse(key)
            if reused is not None:
                self.consume_value(expr[1], left)
                self.consume_value(expr[2], right)
                self.memo_vec[id(expr)] = reused
                self.node_piece[id(expr)] = self.vec[reused]
                return reused
            pa, pb = self.vec[left], self.vec[right]
            self.consume_value(expr[1], left)
            self.consume_value(expr[2], right)
            dst = self.alloc()
            self.insns.append(f"vpandd zmm{dst} zmm{left} zmm{right}")
            self.bind(key, dst, {"kind": "vand", "a": pa, "b": pb}, self.vec)
            self.memo_vec[id(expr)] = dst
            self.node_piece[id(expr)] = self.vec[dst]
            return dst
        if kind == "vif":
            cached = self.memo_vec.get(id(expr))
            if cached is not None:
                return cached
            taken = self.lower_value(expr[2])
            other = self.lower_value(expr[3])
            mask = self.lower_pred(expr[1])
            key = ("vblend", self.mask[mask], self.vec[taken], self.vec[other])
            reused = self.reuse(key)
            if reused is not None:
                self.consume_value(expr[2], taken)
                self.consume_value(expr[3], other)
                self.consume_mask(expr[1], mask)
                self.memo_vec[id(expr)] = reused
                self.node_piece[id(expr)] = self.vec[reused]
                return reused
            fields = {"kind": "vblend", "mask": self.mask[mask], "setv": self.vec[taken], "clear": self.vec[other]}
            self.consume_value(expr[2], taken)
            self.consume_value(expr[3], other)
            self.consume_mask(expr[1], mask)
            dst = self.alloc()
            self.insns.append(f"vpblendmd zmm{dst} k{mask} zmm{other} zmm{taken}")
            self.bind(key, dst, fields, self.vec)
            self.memo_vec[id(expr)] = dst
            self.node_piece[id(expr)] = self.vec[dst]
            return dst
        if PAIR and kind in ("if",) + gen.ARITH and id(expr) not in self.memo_vec:
            kids = (expr[2], expr[3]) if kind == "if" else (expr[1], expr[2])
            for child in kids:
                self.lower_value(child)
            z = self.validity.memo[id(expr)]
            if id(expr) == self.root_id:
                self.emit_signs()
            elif z is not None:
                self.lower_value(z)
        return super().lower_value(expr)

    def emit_signs(self) -> None:
        vz = self.vz
        dz = self.lower_value(vz)
        kf = self.alloc_mask()
        self.insns.append(f"vpmovd2m k{kf} zmm{dz}")
        self.bind(("signs", self.vec[dz]), kf, {"kind": "signs", "src": self.vec[dz]}, self.mask)
        self.valid_reg = dz
        self.final_mask = kf
        self.valid_root = self.vec[dz]
        self.final_piece = self.mask[kf]
        self.consume_value(vz, dz)

    def run(self, expr) -> int:
        validity = Validity(expr)
        vz = validity.root if validity.root is not None else validity.ones
        self.validity = validity
        self.vz = vz
        self.prepare_both(expr, vz)
        needed = self.consts_needed(expr)
        self.frame_slot: dict[int, int] = {}
        if FRAMED:
            # Only a constant that does not fit in a register goes to the frame; a register
            # operand costs no load.
            evicted = [v for v in needed if self.resident is not None and v not in self.resident]
            for value in [v for v in evicted if v in frameable(expr)][:FRAME_SLOTS]:
                self.frame_slot[value] = len(self.frame_slot)
        for value in needed:
            if value in self.frame_slot:
                continue
            if self.resident is None or value in self.resident:
                self.consts.append(value)
            elif not self.allow_remat:
                raise RuntimeError(f"constant {value} is not resident")
        for i, value in enumerate(self.consts):
            self.piece(kind="const", imm=gen.u32(value), signed=value)
            self.vec[i] = len(self.pieces)
        self.load_base = len(self.consts)
        for col in range(gen.NCOL):
            self.piece(kind="load", col=col)
            self.vec[self.load_base + col] = len(self.pieces)
        for value, slot in self.frame_slot.items():
            self.vec[100 + slot] = self.piece(kind="const", imm=gen.u32(value), signed=value, slot=slot)
        for value in needed:
            if value not in self.consts and value not in self.frame_slot:
                self.remat_piece[value] = self.piece(kind="const", imm=gen.u32(value), signed=value)
        fills = [] if KAND or MCMP else sorted(comparisons(expr))
        cmp_cols = {c for c, _ in comparisons(expr)}
        vbs = sorted(vb_columns(vz))
        valid_cols = valid_tests(expr)
        self.resident_masks: set[int] = set()
        self.null_cols = sorted(cmp_cols | set(vbs) | valid_cols)
        if len(self.null_cols) > 7:
            raise SystemExit("more than seven nullable columns need more mask registers")
        self.vmask: dict[int, tuple[int, int]] = {}
        for col in self.null_cols:
            m = self.alloc_mask()
            p = self.piece(kind="vmask", col=col, pred=f"b{col}")
            self.mask[m] = p
            self.vmask[col] = (m, p)
        virt = [("fill", c, o) for c, o in fills] + [("vb", c) for c in vbs]
        first_virt = self.load_base + gen.NCOL
        first_temp = first_virt + len(virt)
        if first_temp > 32:
            raise RuntimeError("constants, loads and filled columns exhaust the vector registers")
        self.free_vec = list(range(first_temp, 32))
        self.temps = set(self.free_vec)
        self.fill_reg: dict[tuple[int, str], int] = {}
        self.vb_reg: dict[int, int] = {}
        for n, item in enumerate(virt):
            reg = first_virt + n
            if item[0] == "fill":
                _, col, op = item
                m, p = self.vmask[col]
                cst = self.const_reg(FILL[op])
                cpiece = self.vec[cst]
                self.insns.append(f"vpblendmd zmm{reg} k{m} zmm{cst} zmm{self.load_base + col}")
                self.release(cst)
                fields = {"kind": "fill", "mask": p, "setv": self.vec[self.load_base + col], "clear": cpiece, "col": col, "op": op}
                self.bind(("fill", col, op), reg, fields, self.vec)
                self.fill_reg[(col, op)] = reg
            else:
                _, col = item
                m, p = self.vmask[col]
                self.insns.append(f"vpmovm2d zmm{reg} k{m}")
                self.bind(("vb", col), reg, {"kind": "vb", "mask": p, "col": col}, self.vec)
                self.vb_reg[col] = reg
        for col in self.null_cols:
            if col in valid_cols:
                self.resident_masks.add(self.vmask[col][0])
            elif not (KAND or MCMP) or col not in cmp_cols:
                self.release_mask(self.vmask[col][0])
        # The output validity is formed before the root's value, so that the tile ends by
        # writing the value that the store reads.
        self.root_id = id(expr)
        if not PAIR or expr[0] not in ("if",) + gen.ARITH:
            self.emit_signs()
        dst = self.lower_value(expr)
        if self.steps[-1]["reg"] != dst or self.steps[-1]["kind"] != "vec":
            raise SystemExit("the value must come from the tile's last instruction")
        self.value_reg = dst
        self.value_root = self.vec[dst]
        return self.vec[dst]


# ---------------------------------------------------------------- machine code


def stack_index(word: int) -> int:
    """The element of the stack area that holds argument word `word` (0 = rdi)."""
    return word - 6


def col_word(k: int) -> int:
    return 2 + 2 * k


def outv_word() -> int:
    return 2 + 2 * NCOL


def v_word(k: int) -> int:
    return 4 + 2 * NCOL + 2 * k


def stack_area() -> int:
    return 2 * NCOL + 3


def outv_area() -> int:
    return NCOL + 1


def v_area(k: int) -> int:
    return NCOL + 2 + k


def rsp_offset(word: int) -> int:
    return 8 + 8 * stack_index(word) + SHIFT


def validity_loads(low: NullLower) -> list[str]:
    # rcx holds the byte offset of the tile's bitmap word while the words load, then is reset to
    # the next row, as the loop expects.
    if not low.null_cols:
        return []
    if len(low.null_cols) == 1:
        # One word: computing its address in r9 takes 5 instructions, against 6 with a shared index.
        m, _ = low.vmask[low.null_cols[0]]
        return ["mov r9 rax", "shr r9 3", f"add r9 (at rsp {rsp_offset(v_word(low.null_cols[0]))})",
                "movzx r9d (word (at r9 0))", f"kmovq k{m} r9"]
    lines = ["mov rcx rax", "shr rcx 3"]
    for col in low.null_cols:
        m, _ = low.vmask[col]
        lines += [
            f"mov r9 (at rsp {rsp_offset(v_word(col))})",
            "movzx r9d (word (indexed r9 rcx 1 0))",
            f"kmovq k{m} r9",
        ]
    return lines + ["lea rcx (at rax 16)"]


def tail(low: NullLower) -> list[str]:
    return [
        f"label cut{len(low.steps)}",
        f"vmovdqu32 (indexed rdi rax 4 0) zmm{low.value_reg}",
        f"kmovq rcx k{low.final_mask}",
        "mov r9 rax",
        "shr r9 3",
        f"add r9 (at rsp {rsp_offset(outv_word())})",
        "mov (at r9 0) cx",
        "lea rcx (at rax 16)",
        "mov rax rcx",
        "jmp blocks",
        "label finish",
    ] + ([f"add rsp (imm {SHIFT})"] if SHIFT else []) + [
        "vzeroupper",
        "ret",
    ]


def qualify(insn: str) -> str:
    if "(at rsp " in insn and insn.split()[0] in ("vpcmpgtd", "vpcmpltd", "vpaddd", "vpsubd", "vpmulld"):
        head, offset = insn.split("(at rsp ")
        offset = offset.rstrip(")")
        hp = head.split()
        space = AVX if hp[0] == "vpcmpltd" else VEC
        return f"{space}.{hp[0]} {REG}.{hp[1]} {REG}.{hp[2]} ({PLACE}.at {REG}.rsp {offset})"
    if insn.startswith("vmovdqu32 (at rsp "):
        offset = insn.split("(at rsp ")[1].split(")")[0]
        return f"{VEC}.vmovdqu32 ({PLACE}.at {REG}.rsp {offset}) {REG}.{insn.split()[-1]}"
    parts = insn.replace("(", " ").replace(")", " ").split()
    op = parts[0]
    if op == "vpmovm2d" or op == "vpmovd2m":
        return f"{AVX}.{op} {REG}.{parts[1]} {REG}.{parts[2]}"
    if op == "vpandd":
        return f"{VEC}.vpandd {REG}.{parts[1]} {REG}.{parts[2]} {REG}.{parts[3]}"
    if op == "vpcmpltd":
        return f"{AVX}.vpcmpltd {REG}.{parts[1]} {REG}.{parts[2]} {REG}.{parts[3]}"
    if op == "kandq":
        return f"{AVX}.kandq {REG}.{parts[1]} {REG}.{parts[2]} {REG}.{parts[3]}"
    if op in ("vpcmpgtd_masked", "vpcmpltd_masked"):
        return f"{AVX}.{op} {REG}.{parts[1]} {REG}.{parts[2]} {REG}.{parts[3]} {REG}.{parts[4]}"
    if op == "kmovq":
        return f"{AVX}.kmovq {REG}.{parts[1]} {REG}.{parts[2]}"
    if op == "shr":
        return f"{GENR}.shr {REG}.{parts[1]} {parts[2]}"
    if op in ("add", "sub") and parts[2] == "imm":
        return f"{GENR}.{op} {REG}.{parts[1]} ({PLACE}.imm {parts[3]})"
    if op == "add":
        return f"{GENR}.add {REG}.{parts[1]} ({PLACE}.at {REG}.{parts[3]} {parts[4]})"
    if op == "lea":
        return f"{GENR}.lea {REG}.{parts[1]} ({PLACE}.at {REG}.{parts[3]} {parts[4]})"
    if op == "movzx":
        return f"{GENR}.movzx {REG}.{parts[1]} ({PLACE}.word ({PLACE}.at {REG}.{parts[4]} {parts[5]}))"
    if op == "mov" and parts[1] == "at":
        return f"{GENR}.mov ({PLACE}.at {REG}.{parts[2]} {parts[3]}) {REG}.{parts[4]}"
    return fac.qualify(insn)


def emit_main_rt(expr, low: NullLower) -> str:
    names = [
        "at", "eax", "imm", "machine_code", "mov", "r8", "r9", "r9d", "r10", "r11", "rcx", "cx", "rdi", "rdx",
        "ret", "rsi", "rsp", "rax", "cmp", "ja", "jmp", "lea", "label", "shr", "add", "movzx", "word", "kmovq",
        "vmovdqu32", "vpaddd", "vpblendmd", "vpbroadcastd", "vpcmpgtd", "vpsubd", "vpandd", "vpmovm2d", "vpmovd2m",
        "vzeroupper", "indexed", "kandq", "vpcmpltd", "sub",
    ]
    if any(insn.startswith("vpmulld ") for insn in low.insns):
        names.append("vpmulld")
    for masked in ("vpcmpgtd_masked", "vpcmpltd_masked"):
        if any(insn.startswith(masked + " ") for insn in low.insns):
            names.append(masked)
    names += [f"k{i}" for i in range(1, 8)]
    names += [f"zmm{i}" for i in range(0, 32)]
    broadcasts = []
    for value, slot in low.frame_slot.items():
        broadcasts.append(f"            mov eax (imm {gen.u32(value)}),")
        broadcasts.append("            vpbroadcastd zmm31 eax,")
        broadcasts.append(f"            vmovdqu32 (at rsp {slot_offset(slot)}) zmm31,")
    for i, value in enumerate(low.consts):
        broadcasts.append(f"            mov eax (imm {gen.u32(value)}),")
        broadcasts.append(f"            vpbroadcastd zmm{i} eax,")
    loads = []
    used = gen.used_columns(low.impl)
    for col in range(NCOL):
        if col not in used:
            continue
        if col < 4:
            ptr = ("rdx", "r8", "r10", "r11")[col]
        else:
            loads.append(f"            mov r9 (at rsp {rsp_offset(col_word(col))}),")
            ptr = "r9"
        loads.append(f"            vmovdqu32 zmm{low.load_base + col} (indexed {ptr} rax 4 0),")
    loads += [f"            {x}," for x in validity_loads(low)]
    body = []
    for n, step in enumerate(low.steps):
        for insn in fac.step_insns(step):
            body.append(f"            {insn},")
        body.append(f"            label cut{n},")
    used = sum(len(fac.step_insns(s)) for s in low.steps)
    if used != len(low.insns):
        raise SystemExit(f"steps cover {used} of {len(low.insns)} instructions")
    end = [f"            {x}," for x in tail(low)]
    end[-1] = end[-1].rstrip(",")
    cuts = ", ".join(f"cut{i}" for i in range(len(low.steps) + 1))
    sig_cols = ", ".join(f"c{k}: &[i32]" for k in range(NCOL))
    sig_vs = ", ".join(f"v{k}: &[u16]" for k in range(NCOL))
    scal = ", ".join([f"c{k}: i32" for k in range(NCOL)] + [f"b{k}: bool" for k in range(NCOL)])
    call_s = ", ".join([f"c{k}" for k in range(NCOL)] + [f"b{k}" for k in range(NCOL)])
    req = ["(length out.old ≡ length c0.now)"]
    req += [f"(length c{k - 1}.now ≡ length c{k}.now)" for k in range(1, NCOL)]
    req += ["(length out.old % 16 ≡ 0)", "(length outv.old * 16 ≡ length out.old)"]
    req += [f"(length v{k}.now * 16 ≡ length out.old)" for k in range(NCOL)]
    reqs = "\n        × ".join(req)
    cs_now = " ".join(f"c{k}.now" for k in range(NCOL))
    vs_now = " ".join(f"v{k}.now" for k in range(NCOL))
    bits = "\n        ".join(f"let b{k} = bit(v{k}, i);" for k in range(NCOL))
    elems = ", ".join(f"c{k}[i]" for k in range(NCOL))
    belems = ", ".join(f"b{k}" for k in range(NCOL))
    main_decl = "\n    ".join(f"let mut c{k} = vec![0i32; 64];" for k in range(NCOL))
    patterns = [0xFFFF, 0x5555, 0x0F0F, 0x3CC3, 0xAAAA, 0xF00F, 0x6996, 0x00FF]
    main_v = "\n    ".join(f"let v{k} = vec![{patterns[k % len(patterns)]}u16; 4];" for k in range(NCOL))
    fill_lines = "\n        ".join(
        f"state = state.wrapping_mul(1664525).wrapping_add(1013904223);\n        c{k}[i] = state as i32;" for k in range(NCOL)
    )
    call_args = ", ".join(["out.as_mut_slice()"] + [f"c{k}.as_slice()" for k in range(NCOL)] + ["outv.as_mut_slice()"] + [f"v{k}.as_slice()" for k in range(NCOL)])
    check_bits = ", ".join(f"bit(v{k}.as_slice(), i)" for k in range(NCOL))
    return f"""#![dialect(Rust)]
#![targets("x86_64-linux")]

ghost {{ from Rattle.kernel.specs use blocks, finish, {cuts} }};
ghost {{ from RattleAssembly.Mnemonics use {", ".join(names)} }};
ghost {{ from native.List use get_or, length }};
ghost {{ from Prim.Native.Nat use ℕ }};
ghost {{ from std.Path use ◌≡◌ }};

{rust_helpers(expr, low)}
#[total]
#[never_panics]
fn case_row({scal}) -> i32
    ensures {{ result ≡ specs.case_row {SARGS()} }}
{{
    e_{low.spec_index[id(expr)]}({call_s})
}}

#[total]
#[never_panics]
fn valid_row({scal}) -> bool
    ensures {{ result ≡ specs.valid_row {SARGS()} }}
{{
    {valid_call(expr, low)}
}}

#[total]
#[never_panics]
fn bit(v: &[u16], t: usize) -> bool
    requires {{ t / 16 < length v.now }}
    ensures {{ result ≡ specs.nb v.now t }}
{{
    (v[t / 16] >> ((t % 16) as u32)) % 2 == 1
}}

#[total]
#[never_panics]
fn with_bit(w: u16, j: u32, b: bool) -> u16
    requires {{ specs.small j }}
    ensures {{ specs.WithBit w j b result }}
{{
    if b {{ w | (1u16 << j) }} else {{ w & !(1u16 << j) }}
}}

#[total]
#[never_panics]
asm fn case_batch(out: &mut [i32], {sig_cols}, outv: &mut [u16], {sig_vs})
    requires {{
        {reqs}
    }}
    ensures {{ specs.case_batch_post {cs_now} {vs_now} out.new outv.new }}
    for "x86-64-v4+vbmi2+vnni+vpopcntdq" {{
        machine_code [
            mov r10 (at rsp 8),
            mov r11 (at rsp 24),{chr(10) + f"            sub rsp (imm {SHIFT})," if SHIFT else ""}
{chr(10).join(broadcasts)}
            mov rax (imm 0),
            label blocks,
            lea rcx (at rax 16),
            cmp rcx rsi,
            ja finish,
{chr(10).join(loads)}
{chr(10).join(body)}
{chr(10).join(end)}
        ]
    }}
{{
    let n = out.len();
    let mut i = 0;
    while i < n {{
        {bits}
        out[i] = case_row({elems}, {belems});
        let w = outv[i / 16];
        outv[i / 16] = with_bit(w, (i % 16) as u32, valid_row({elems}, {belems}));
        i = i + 1;
    }}
}}

fn main() -> u8 {{
    {main_decl}
    {main_v}
    let mut out = vec![0i32; 64];
    let mut outv = vec![0u16; 4];
    let mut state: u32 = 7;
    let mut i = 0usize;
    while i < 64 {{
        {fill_lines}
        i = i + 1;
    }}
    case_batch({call_args});
    i = 0;
    while i < 64 {{
        if out[i] != case_row({", ".join(f"c{k}[i]" for k in range(NCOL))}, {check_bits}) {{
            return 1;
        }}
        i = i + 1;
    }}
    0
}}
"""


def valid_call(expr, low) -> str:
    v = low.sval.memo[id(expr)]
    if v is None:
        return "true"
    call_s = ", ".join([f"c{k}" for k in range(NCOL)] + [f"b{k}" for k in range(NCOL)])
    return f"ve_{low.spec_index[id(expr)]}({call_s})"


def rust_imm(n: int) -> str:
    return f"{n}i32" if n >= 0 else f"({n}i32)"


def rust_helpers(expr, low) -> str:
    order, index = low.spec_order, low.spec_index
    call_s = ", ".join([f"c{k}" for k in range(NCOL)] + [f"b{k}" for k in range(NCOL)])
    scal = ", ".join([f"c{k}: i32" for k in range(NCOL)] + [f"b{k}: bool" for k in range(NCOL)])

    def atom(node) -> str:
        if node[0] == "col":
            return f"c{node[1]}"
        if node[0] == "const":
            return rust_imm(node[1])
        return f"e_{index[id(node)]}({call_s})"

    def vatom(node) -> str | None:
        if low.sval.memo[id(node)] is None:
            return None
        return f"ve_{index[id(node)]}({call_s})"

    blocks = []
    for node in order:
        i = index[id(node)]
        kind = node[0]
        if kind == "col":
            body = f"c{node[1]}"
        elif kind == "const":
            body = rust_imm(node[1])
        elif kind in gen.ARITH:
            body = f"{atom(node[1])}.{gen.RUST_OP[kind]}({atom(node[2])})"
        else:
            op, col, imm = node[1]
            sign = ">" if op == "gt" else "<"
            body = f"(if b{col} && (c{col} {sign} {rust_imm(imm)}) {{ {atom(node[2])} }} else {{ {atom(node[3])} }})"
        blocks.append(
            "#[total]\n#[never_panics]\n"
            f"fn e_{i}({scal}) -> i32\n"
            f"    ensures {{ result ≡ specs.e_{i} {SARGS()} }}\n"
            "{\n"
            f"    {body}\n"
            "}\n"
        )
        if low.sval.memo[id(node)] is None:
            continue
        if kind == "col":
            vbody = f"b{node[1]}"
        elif kind in gen.ARITH:
            a, b = vatom(node[1]), vatom(node[2])
            vbody = a if b is None else b if a is None else f"{a} && {b}"
        else:
            op, col, imm = node[1]
            sign = ">" if op == "gt" else "<"
            a, b = vatom(node[2]) or "true", vatom(node[3]) or "true"
            vbody = f"(if b{col} && (c{col} {sign} {rust_imm(imm)}) {{ {a} }} else {{ {b} }})"
        blocks.append(
            "#[total]\n#[never_panics]\n"
            f"fn ve_{i}({scal}) -> bool\n"
            f"    ensures {{ result ≡ specs.ve_{i} {SARGS()} }}\n"
            "{\n"
            f"    {vbody}\n"
            "}\n"
        )
    return "\n".join(blocks)


# ---------------------------------------------------------------- specs


def spec_ref(index, node) -> str:
    return f"(e_{index[id(node)]} {SARGS()})"


def value_ref(index, node) -> str:
    if node[0] == "col":
        return f"c{node[1]}"
    if node[0] == "const":
        return z(node[1])
    return spec_ref(index, node)


def spec_body(index, node) -> str:
    kind = node[0]
    if kind == "col":
        return f"(wrapped 32 c{node[1]})"
    if kind == "const":
        return f"(wrapped 32 {z(node[1])})"
    if kind in gen.ARITH:
        return gen.wrap_op(kind, value_ref(index, node[1]), value_ref(index, node[2]))
    return f"(cond {pred_of(node[1])} {spec_ref(index, node[2])} {spec_ref(index, node[3])})"


def vspec_body(low, node) -> str:
    index = low.spec_index

    def ref(n):
        if low.sval.memo[id(n)] is None:
            return None
        return f"(ve_{index[id(n)]} {SARGS()})"

    kind = node[0]
    if kind == "col":
        return f"b{node[1]}"
    if kind in gen.ARITH:
        a, b = ref(node[1]), ref(node[2])
        return a if b is None else b if a is None else f"({a} && {b})"
    a, b = ref(node[2]) or "true", ref(node[3]) or "true"
    return f"(cond {pred_of(node[1])} {a} {b})"


def emit_specs(expr, low: NullLower) -> str:
    lines = []
    for node in low.spec_order:
        i = low.spec_index[id(node)]
        lines.append(f"unfoldable pub e_{i} : {sfun('ℤ')}")
        lines.append(f"e_{i} {SARGS()} = {spec_body(low.spec_index, node)}")
        lines.append("")
        if low.sval.memo[id(node)] is not None:
            lines.append(f"unfoldable pub ve_{i} : {sfun('Bool')}")
            lines.append(f"ve_{i} {SARGS()} = {vspec_body(low, node)}")
            lines.append("")
    root = low.spec_index[id(expr)]
    valid = f"ve_{root} {SARGS()}" if low.sval.memo[id(expr)] is not None else "true"
    cuts = "".join(f"abbrev pub cut{i} : ℕ\ncut{i} = {i + 2}\n" for i in range(len(low.steps) + 1))
    lk = " ".join(f"(lane c{k} k)" for k in range(NCOL)) + " " + " ".join(f"(nb v{k} k)" for k in range(NCOL))
    text = f"""from Prim.Native.Nat use ℕ, ◌<◌, ◌/◌, ◌%◌
from RattleGenerated.Prelude use Bool, List, ℤ, pos, ◌+ℤ◌, ◌-ℤ◌, ◌≡◌
from Rattle.core.specs.Numbers.Int use wrapped
from RattleIntegers.Integer use ltb_ℤ, neg_ℤ
from std.Bool use cond, true, ◌&&◌
from native.List use get_or, length
from native.Bits use test_bit
from native.Bool use eqb

abbrev pub lane : List ℤ → ℕ → ℤ
lane xs k = get_or xs k (pos 0)

-- Row t of an Arrow validity bitmap, as 16-bit words.
abbrev pub nb : List ℕ → ℕ → Bool
nb xs t = test_bit (get_or xs (t / 16) 0) (t % 16)

abbrev pub small : ℕ → Type 0
small j = j < 16

abbrev pub WithBit : ℕ → ℕ → Bool → ℕ → Type 0
WithBit w j b result = (k : ℕ) → k < 16 → test_bit result k ≡ cond (eqb k j) b (test_bit w k)

{chr(10).join(lines)}
abbrev pub case_row : {sfun('ℤ')}
case_row {SARGS()} = e_{root} {SARGS()}

abbrev pub valid_row : {sfun('Bool')}
valid_row {SARGS()} = {valid}

abbrev pub blocks : ℕ
blocks = 0

{cuts}
abbrev pub finish : ℕ
finish = 1

unfoldable pub case_batch_post : ({CS()} : List ℤ) ({VS()} : List ℕ) (out : List ℤ) (outv : List ℕ) → Type 0
case_batch_post {CS()} {VS()} out outv =
    ((k : ℕ) → k < length out → lane out k ≡ case_row {lk})
    × ((k : ℕ) → k < length out → nb outv k ≡ valid_row {lk})
"""
    return gen.with_mul(text, expr)


def emit_invariants() -> str:
    now_l = " ".join(f"(lane now.args.c{k}.now k)" for k in range(NCOL)) + " " + " ".join(
        f"(nb now.args.v{k}.now k)" for k in range(NCOL)
    )
    lens = "\n".join(f"    × (length now.c{k} ≡ 64)" for k in range(NCOL))
    return f"""from RattleGenerated.Prelude use ThisTarget
mod invariants ⦃this_target : ThisTarget⦄ where

from Rattle.kernel.crate.given use main-given, case_batch-given
from Prim.Native.Nat use ◌≤◌, ◌-◌, ◌<◌
from Rattle.kernel.specs use lane, nb, case_row, valid_row
from native.List use length
from std.Path use ◌≡◌

abbrev pub case_batch {{𝓁}} : case_batch-given {{𝓁, _}}
case_batch = record {{
  loop-i = λ now.
    (now.i ≤ length now.args.out.old)
    × ((k : _) → k < now.i →
        lane now.out.old k ≡ case_row {now_l})
    × ((k : _) → k < now.i →
        nb now.outv.old k ≡ valid_row {now_l});
  loop-i-measure = λ now. length now.out - now.i;
}}

abbrev pub main {{𝓁}} : main-given {{𝓁, _}}
main = record {{
  loop-i = λ now.
    (now.i ≤ 64)
{lens};
  loop-i-2 = λ now.
    (now.i ≤ 64)
{chr(10).join(f"    × (length now.v{k} ≡ 4)" for k in range(NCOL))};
}}
"""


# ---------------------------------------------------------------- proofs: names


VALUE_KINDS = ("const", "load", "arith", "blend")
VALID_KINDS = ("vb", "vand", "vblend")


def is_ones(pieces, n: int) -> bool:
    p = pieces[n - 1]
    return p["kind"] == "const" and p["signed"] == -1


def qref(n: int) -> str:
    return f"(q_{n} {SARGS()})"


def q_result(pieces, n: int) -> str:
    if pieces[n - 1]["kind"] in ("const", "load"):
        return f"(wrapped 32 {qref(n)})"
    return qref(n)


def vqref(pieces, n: int) -> str:
    return "true" if is_ones(pieces, n) else f"(vq_{n} {SARGS()})"


def vq_lanes(pieces, n: int, at: str = "off + k") -> str:
    return "true" if is_ones(pieces, n) else f"(vq_{n} {lanes(at)})"


def q_body(pieces, n: int) -> str:
    p = pieces[n - 1]
    if p["kind"] == "const":
        return z(p["signed"])
    if p["kind"] == "load":
        return f"c{p['col']}"
    if p["kind"] == "arith":
        return f"(wrapped 32 ({qref(p['a'])} {gen.Z_OP[p['op']]} {qref(p['b'])}))"
    if p["kind"] == "blend":
        pred = pieces[p["mask"] - 1]["pred"]
        return f"(cond {pred} {q_result(pieces, p['setv'])} {q_result(pieces, p['clear'])})"
    raise ValueError(p)


def vq_body(pieces, n: int) -> str:
    p = pieces[n - 1]
    if p["kind"] == "vb":
        return f"b{p['col']}"
    if p["kind"] == "vand":
        return f"({vqref(pieces, p['a'])} && {vqref(pieces, p['b'])})"
    if p["kind"] == "vblend":
        pred = pieces[p["mask"] - 1]["pred"]
        return f"(cond {pred} {vqref(pieces, p['setv'])} {vqref(pieces, p['clear'])})"
    raise ValueError(p)


def m_ref(n: int, off: str = "off") -> str:
    return f"(m_{n} {ARGS()} {off})"


def m_body(pieces, n: int) -> str:
    p = pieces[n - 1]
    k = p["kind"]
    if k == "const":
        return f"(joined size32 16 λ _. {p['imm']})"
    if k == "load":
        return f"(loaded size32 off 16 (bits_at c{p['col']}))"
    if k == "vmask":
        return f"(get_or v{p['col']} (off / 16) 0)"
    if k in ("arith", "vand"):
        op = "both_bits" if k == "vand" else gen.LANE_OP[p["op"]]
        return (f"(joined size32 16 λ j. on_integers {op} size32 "
                f"(machine_lane size32 j {m_ref(p['a'])}) (machine_lane size32 j {m_ref(p['b'])}))")
    if k in ("fill", "blend", "vblend"):
        return (f"(joined size32 16 λ j. cond (has_bit {m_ref(p['mask'])} j) "
                f"(machine_lane size32 j {m_ref(p['setv'])}) (machine_lane size32 j {m_ref(p['clear'])}))")
    if k == "kand":
        return f"(on_integers both_bits size64 {m_ref(p['a'])} {m_ref(p['b'])})"
    if k == "mcmp":
        return (f"(with_bits 16 λ j. has_bit {m_ref(p['valid'])} j && is_in_order {p['order']} true size32 "
                f"(machine_lane size32 j {m_ref(p['left'])}) (machine_lane size32 j {m_ref(p['right'])}))")
    if k in ("cmpn", "cmp"):
        return (f"(with_bits 16 λ j. is_in_order {p.get('order', 'after')} true size32 "
                f"(machine_lane size32 j {m_ref(p['left'])}) (machine_lane size32 j {m_ref(p['right'])}))")
    if k == "vb":
        return f"(joined size32 16 λ j. lane_mask size32 (has_bit {m_ref(p['mask'])} j))"
    if k == "signs":
        return f"(with_bits 16 λ j. is_negative size32 (machine_lane size32 j {m_ref(p['src'])}))"
    raise ValueError(p)


def lane_call(pieces, n: int, off: str = "off", k: str = "k", hk: str = "hk", al: str = "al", vcs: str | None = None) -> str:
    vcs = VCS() if vcs is None else vcs
    kind = pieces[n - 1]["kind"]
    if kind in ("const", "load"):
        return f"lane_m_{n} {ARGS()} {off} {k} {hk}"
    if kind in ("fill", "vb", "vmask"):
        name = "bit_m" if kind == "vmask" else "lane_m"
        return f"{name}_{n} {ARGS()} {off} {k} {hk} {al}"
    name = "bit_m" if kind in ("cmpn", "signs", "cmp", "kand", "mcmp") else "lane_m"
    return f"{name}_{n} {ARGS()} {off} {k} {hk} {al} {vcs}"


def mul_operand(pieces, n: int) -> str:
    p = pieces[n - 1]
    if p["kind"] == "load":
        return f"(lane c{p['col']} (off + k))"
    if p["kind"] == "const":
        return z(p["signed"])
    return f"(q_{n} {lanes('off + k')})"


def lane_lemma(pieces, n: int) -> str:
    p = pieces[n - 1]
    k = p["kind"]
    head = f"{binders()} (off k : ℕ) → k < 16"
    if k == "const":
        return f"""lane_m_{n} : {head}
    → machine_lane size32 k {m_ref(n)} ≡ {p['imm']}
unfolding m_{n}
lane_m_{n} {ARGS()} off k hk = rw (lane-joined size32 k 16 _ hk) grind_qf
"""
    if k == "load":
        return f"""lane_m_{n} : {head}
    → machine_lane size32 k {m_ref(n)} ≡ bits_at c{p['col']} (off + k)
unfolding m_{n} loaded machine_lane bits_at
lane_m_{n} {ARGS()} off k hk = rw (lane-joined size32 k 16 _ hk) (grind_qf only (hk))
"""
    if k == "vmask":
        col = p["col"]
        return f"""bit_m_{n} : {head} → off % 16 ≡ 0
    → has_bit {m_ref(n)} k ≡ nb v{col} (off + k)
unfolding m_{n}
bit_m_{n} {ARGS()} off k hk al =
    let q : (off + k) / 16 ≡ off / 16 = omega (hk, al) in
    let r : (off + k) % 16 ≡ k = omega (hk, al) in
    rw (q, r, test_bit_def (get_or v{col} (off / 16) 0) k) refl
"""
    if k == "fill":
        col = p["col"]
        fill = gen.u32(FILL[p["op"]])
        return f"""lane_m_{n} : {head} → off % 16 ≡ 0
    → machine_lane size32 k {m_ref(n)} ≡ cond (nb v{col} (off + k)) (bits_at c{col} (off + k)) {fill}
unfolding m_{n} bits_at
lane_m_{n} {ARGS()} off k hk al =
    rw (lane-joined size32 k 16 _ hk, {lane_call(pieces, p['mask'])})
      (elim (bool_cases (nb v{col} (off + k))) [
        inl hit ↦ rw ({lane_call(pieces, p['setv'])}, hit) grind_qf
      | inr miss ↦ rw ({lane_call(pieces, p['clear'])}, miss) grind_qf
      ])
"""
    vh = valid_hyps()
    if k == "cmpn":
        col = p["col"]
        fill_piece = p["left"] if pieces[p["left"] - 1]["kind"] == "fill" else p["right"]
        cst = p["right"] if fill_piece == p["left"] else p["left"]
        return f"""bit_m_{n} : {head} → off % 16 ≡ 0{vh}
    → has_bit {m_ref(n)} k ≡ {pred_lane(p['pred'])}
unfolding m_{n} is_in_order precedes signed_less lane bits_at
bit_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (has_bit-with_bits 16 _ k hk, {lane_call(pieces, fill_piece)}, {lane_call(pieces, cst)})
      (elim (bool_cases (nb v{col} (off + k))) [
        inl h ↦ rw h (grind_qf only (hk, vc{col}))
      | inr h ↦ rw h grind_qf
      ])
"""
    if k == "mcmp":
        return f"""bit_m_{n} : {head} → off % 16 ≡ 0{vh}
    → has_bit {m_ref(n)} k ≡ {pred_lane(p['pred'])}
unfolding m_{n} is_in_order precedes signed_less lane bits_at
bit_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (has_bit-with_bits 16 _ k hk, {lane_call(pieces, p['valid'])}, {lane_call(pieces, p['left'])},
        {lane_call(pieces, p['right'])})
      (grind_qf only (hk, {', '.join(f'vc{j}' for j in range(NCOL))}))
"""
    if k == "cmp":
        return f"""bit_m_{n} : {head} → off % 16 ≡ 0{vh}
    → has_bit {m_ref(n)} k ≡ {pred_lane(p['pred'])}
unfolding m_{n} is_in_order precedes signed_less lane bits_at
bit_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (has_bit-with_bits 16 _ k hk, {lane_call(pieces, p['left'])}, {lane_call(pieces, p['right'])})
      (grind_qf only (hk, {', '.join(f'vc{j}' for j in range(NCOL))}))
"""
    if k == "kand":
        a, b = m_ref(p["a"]), m_ref(p["b"])
        return f"""bit_m_{n} : {head} → off % 16 ≡ 0{vh}
    → has_bit {m_ref(n)} k ≡ {pred_lane(p['pred'])}
unfolding m_{n} on_integers
bit_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (sym (test_bit_def (bit_and {a} {b}) k), test_bit-bit_and {a} {b} k,
        test_bit_def {a} k, test_bit_def {b} k, {lane_call(pieces, p['a'])}, {lane_call(pieces, p['b'])}) refl
"""
    if k == "arith":
        child_q = " ".join(sorted({f"q_{p['a']}", f"q_{p['b']}", f"q_{n}"}))
        calls = [lane_call(pieces, p["a"])]
        if p["b"] != p["a"]:
            calls.append(lane_call(pieces, p["b"]))
        # Two blend operands unfold into two conditionals, which can need more than grind_qf's
        # default 4000000 steps; other pieces keep the default.
        budget = " steps 12800000" if all(pieces[x - 1]["kind"] == "blend" for x in (p["a"], p["b"])) else ""
        if p["op"] == "mul":
            terms = " ".join(mul_operand(pieces, x) for x in (p["a"], p["b"]))
            close = f"(grind_qf only (hk, {', '.join(f'vc{j}' for j in range(NCOL))}, modulo-mul (2 ^ 32) (grind) {terms}){budget})"
        else:
            close = f"(grind_qf only (hk, {', '.join(f'vc{j}' for j in range(NCOL))}){budget})"
        return f"""lane_m_{n} : {head} → off % 16 ≡ 0{vh}
    → machine_lane size32 k {m_ref(n)} ≡ modulo (q_{n} {lanes('off + k')}) (2 ^ 32)
unfolding m_{n} bits_at lane {child_q}
lane_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (lane-joined size32 k 16 _ hk, {', '.join(calls)})
      {close}
"""
    if k == "blend":
        child_q = " ".join(sorted({f"q_{p['setv']}", f"q_{p['clear']}", f"q_{n}"}))
        pl = pred_lane(pieces[p["mask"] - 1]["pred"])
        return f"""lane_m_{n} : {head} → off % 16 ≡ 0{vh}
    → machine_lane size32 k {m_ref(n)} ≡ modulo (q_{n} {lanes('off + k')}) (2 ^ 32)
unfolding m_{n} bits_at lane {child_q}
lane_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (lane-joined size32 k 16 _ hk, {lane_call(pieces, p['mask'])})
      (elim (bool_cases {pl}) [
        inl hit ↦ rw ({lane_call(pieces, p['setv'])}, hit) grind_qf
      | inr miss ↦ rw ({lane_call(pieces, p['clear'])}, miss) grind_qf
      ])
"""
    if k == "vb":
        col = p["col"]
        return f"""lane_m_{n} : {head} → off % 16 ≡ 0
    → machine_lane size32 k {m_ref(n)} ≡ cond (vq_{n} {lanes('off + k')}) 4294967295 0
unfolding m_{n} vq_{n}
lane_m_{n} {ARGS()} off k hk al =
    rw (lane-joined size32 k 16 _ hk, {lane_call(pieces, p['mask'])}) (ones_mod (nb v{col} (off + k)))
"""
    if k == "vand":
        return f"""lane_m_{n} : {head} → off % 16 ≡ 0{vh}
    → machine_lane size32 k {m_ref(n)} ≡ cond (vq_{n} {lanes('off + k')}) 4294967295 0
unfolding m_{n} vq_{n}
lane_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (lane-joined size32 k 16 _ hk, {', '.join(dict.fromkeys([lane_call(pieces, p['a']), lane_call(pieces, p['b'])]))})
      (and_lanes {vq_lanes(pieces, p['a'])} {vq_lanes(pieces, p['b'])})
"""
    if k == "vblend":
        pl = pred_lane(pieces[p["mask"] - 1]["pred"])
        return f"""lane_m_{n} : {head} → off % 16 ≡ 0{vh}
    → machine_lane size32 k {m_ref(n)} ≡ cond (vq_{n} {lanes('off + k')}) 4294967295 0
unfolding m_{n} vq_{n}
lane_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (lane-joined size32 k 16 _ hk, {lane_call(pieces, p['mask'])})
      (elim (bool_cases {pl}) [
        inl hit ↦ rw ({lane_call(pieces, p['setv'])}, hit) (ones_mod {'true' if is_ones(pieces, p['setv']) else '_'})
      | inr miss ↦ rw ({lane_call(pieces, p['clear'])}, miss) (ones_mod {'true' if is_ones(pieces, p['clear']) else '_'})
      ])
"""
    if k == "signs":
        return f"""bit_m_{n} : {head} → off % 16 ≡ 0{vh}
    → has_bit {m_ref(n)} k ≡ {vq_lanes(pieces, p['src'])}
unfolding m_{n}
bit_m_{n} {ARGS()} off k hk al {VCS()} =
    rw (has_bit-with_bits 16 _ k hk, {lane_call(pieces, p['src'])}) (neg_lane {vq_lanes(pieces, p['src'])})
"""
    raise ValueError(p)


# ---------------------------------------------------------------- proofs: tile steps


def off_of(pieces, n: int) -> str:
    return "0" if pieces[n - 1]["kind"] == "const" else "off"


def semantic(pieces, n: int, regs: list[str] | None = None) -> str:
    """The value that the step's instruction gives, over `regs`, or over the pieces' names."""
    p = pieces[n - 1]
    k = p["kind"]

    def r(i: int, child: int) -> str:
        return regs[i] if regs is not None else m_ref(child, off_of(pieces, child))

    if k in ("arith", "vand"):
        op = "both_bits" if k == "vand" else gen.LANE_OP[p["op"]]
        return (f"joined size32 (lane_count bits512 size32) (λ k. on_integers {op} size32 "
                f"(machine_lane size32 k {r(0, p['a'])}) (machine_lane size32 k {r(1, p['b'])}))")
    if k in ("fill", "blend", "vblend"):
        return (f"joined size32 (lane_count bits512 size32) (λ k. cond (has_bit {r(0, p['mask'])} k) "
                f"(machine_lane size32 k {r(1, p['setv'])}) (machine_lane size32 k {r(2, p['clear'])}))")
    if k == "kand":
        return f"on_integers both_bits size64 {r(0, p['a'])} {r(1, p['b'])}"
    if k == "mcmp":
        return (f"with_bits (lane_count bits512 size32) (λ k. has_bit {r(0, p['valid'])} k && is_in_order {p['order']} true size32 "
                f"(machine_lane size32 k {r(1, p['left'])}) (machine_lane size32 k {r(2, p['right'])}))")
    if k in ("cmpn", "cmp"):
        return (f"with_bits (lane_count bits512 size32) (λ k. is_in_order {p.get('order', 'after')} true size32 "
                f"(machine_lane size32 k {r(0, p['left'])}) (machine_lane size32 k {r(1, p['right'])}))")
    if k == "vb":
        return f"joined size32 (lane_count bits512 size32) (λ k. lane_mask size32 (has_bit {r(0, p['mask'])} k))"
    if k == "signs":
        return f"with_bits (lane_count bits512 size32) (λ k. is_negative size32 (machine_lane size32 k {r(0, p['src'])}))"
    raise ValueError(p)


def operands(pieces, n: int) -> list[int]:
    p = pieces[n - 1]
    k = p["kind"]
    if k in ("arith", "vand"):
        return [p["a"], p["b"]]
    if k in ("fill", "blend", "vblend"):
        return [p["mask"], p["setv"], p["clear"]]
    if k in ("cmpn", "cmp"):
        return [p["left"], p["right"]]
    if k == "mcmp":
        return [p["valid"], p["left"], p["right"]]
    if k == "kand":
        return [p["a"], p["b"]]
    if k == "vb":
        return [p["mask"]]
    if k == "signs":
        return [p["src"]]
    raise ValueError(p)


def op_lemma(pieces, n: int) -> str:
    consts = " ".join(dict.fromkeys(f"m_{c}" for c in operands(pieces, n) if pieces[c - 1]["kind"] == "const"))
    return f"""op_m_{n} : {binders()} (off : ℕ) → {semantic(pieces, n)} ≡ {m_ref(n)}
unfolding m_{n} lane_count byte_count bytes {consts}
op_m_{n} {ARGS()} off = refl
"""


def piece_lemma(step_n: int, step: dict, pieces) -> str:
    if step.get("remat"):
        return ""
    n = step["piece"]
    ops = operands(pieces, n)
    names = ["x0", "x1", "x2"][: len(ops)]
    hyps = "".join(f"\n    → {x} ≡ {m_ref(c, off_of(pieces, c))}" for x, c in zip(names, ops))
    sames = ", ".join(f"same_{x}" for x in names)
    return f"""
piece_{step_n} :
    {binders()} (off : ℕ) ({' '.join(names)} : ℕ){hyps}
    → {semantic(pieces, n, names)}
      ≡ {m_ref(n)}
piece_{step_n} {ARGS()} off {' '.join(names)} {' '.join('same_' + x for x in names)} =
    rw ({sames}, op_m_{n} {ARGS()} off) refl
"""


def job() -> str:
    slices = ["unique_slice (signed size32) out"]
    slices += [f"shared_slice (signed size32) c{k}" for k in range(NCOL)]
    slices += ["unique_slice (unsigned size16) outv"]
    slices += [f"shared_slice (unsigned size16) v{k}" for k in range(NCOL)]
    body = "\n            ∷ ".join(slices)
    return f"""(job (assembly.case_batch-body {{𝓁}}).code
        (passed
          ({body}
            ∷ [])
          (answer, (answer_v, tt)))
        none entry)"""


def job_params() -> str:
    return f"(out {CS()} : List ℤ) (outv {VS()} : List ℕ) (answer : List ℤ) (answer_v : List ℕ)"


def job_args() -> str:
    return f"out {CS()} outv {VS()} answer answer_v"


def hold(n: int, step: dict) -> str:
    setter = "set_vector" if step["kind"] == "vec" else "set_mask"
    field = "s.vector" if step["kind"] == "vec" else "s.mask"
    ident = "set_same" if step["kind"] == "vec" else "mask_same"
    piece = f"m_{step['piece']}"
    reg = step["reg"]
    J = job()
    return f"""
unfoldable hold_{n} {{𝓁}} :
    (entry : Entry)
    {job_params()}
    (rest : List Instruction)
    (s : Registers)
    (c : Contents)
    (off : ℕ)
    (same : {field} {reg} ≡ {piece} {ARGS()} off)
    → Block {J} rest ({setter} {reg} ({piece} {ARGS()} off) s) c
    → Block {J} rest s c
hold_{n} entry {job_args()} rest s c off same later =
    subst
      (λ r. Block {J} rest r c)
      ({ident} {reg} s)
      (subst
        (λ v. Block {J} rest ({setter} {reg} v s) c)
        (sym same)
        later)
"""


def reg_of(name: str) -> tuple[str, int]:
    return fac.reg_of(name)


def step_reads(step: dict) -> list[tuple[str, int]]:
    if step.get("remat"):
        return []
    text = step["insn"]
    if "(at rsp " in text:
        offset = int(text.split("(at rsp ")[1].rstrip(")"))
        insn = text.split("(at rsp ")[0].split()
        return [reg_of(insn[2]), ("frame", offset // 64)]
    insn = text.split()
    op = insn[0]
    if op in ("vpaddd", "vpsubd", "vpmulld", "vpcmpgtd", "vpcmpltd", "vpandd"):
        return [reg_of(insn[2]), reg_of(insn[3])]
    if op == "vpblendmd":
        return [reg_of(insn[2]), reg_of(insn[4]), reg_of(insn[3])]
    if op in ("vpmovm2d", "vpmovd2m"):
        return [reg_of(insn[2])]
    if op == "kandq":
        return [reg_of(insn[2]), reg_of(insn[3])]
    if op in ("vpcmpgtd_masked", "vpcmpltd_masked"):
        return [reg_of(insn[2]), reg_of(insn[3]), reg_of(insn[4])]
    raise ValueError(step["insn"])


def step_write(step: dict) -> tuple[str, int]:
    return ("vector" if step["kind"] == "vec" else "mask", step["reg"])


def fact_name(reg: tuple[str, int]) -> str:
    return fac.fact_name(reg)


class Plan:
    def __init__(self, low: NullLower) -> None:
        self.low = low
        steps = low.steps
        self.ranges = [(s, min(s + CHUNK, len(steps)) - 1) for s in range(0, len(steps), CHUNK)]
        resident = {("vector", i) for i in range(len(low.consts))}
        value: dict[tuple[str, int], tuple[int, str]] = {}
        for i in range(len(low.consts)):
            value[("vector", i)] = (i + 1, "0")
        for col in range(NCOL):
            reg = low.load_base + col
            value[("vector", reg)] = (low.vec_load_piece[col], "i")
        for col in low.null_cols:
            m, p = low.vmask[col]
            value[("mask", m)] = (p, "i")
        self.entry = dict(value)
        self.values: list[dict] = []
        for start, end in self.ranges:
            self.values.append(dict(value))
            for n in range(start, end + 1):
                value[step_write(steps[n])] = (steps[n]["piece"], steps[n]["off"])
        self.values.append(dict(value))
        final = [("vector", low.value_reg), ("mask", low.final_mask)]
        final += sorted(resident - {("vector", low.value_reg)}, key=lambda r: r[1])
        live: list[list] = [[] for _ in range(len(self.ranges) + 1)]
        live[-1] = final
        for k in range(len(self.ranges) - 1, -1, -1):
            start, end = self.ranges[k]
            need: list = []
            written: set = set()
            for n in range(start, end + 1):
                for r in step_reads(steps[n]):
                    if r[0] == "frame":
                        continue
                    if r not in written and r not in need:
                        need.append(r)
                written.add(step_write(steps[n]))
            for r in live[k + 1]:
                if r not in written and r not in need:
                    need.append(r)
            live[k] = need
        self.live = live
        for r in live[0]:
            if r not in self.entry:
                raise SystemExit(f"register {r} is read before it is written")

    def fact_type(self, k: int, state: str, reg: tuple[str, int]) -> str:
        piece, off = self.values[k][reg]
        return f"{state}.{reg[0]} {reg[1]} ≡ m_{piece} {ARGS()} {off}"


FRAME = fac.FRAME.replace("  kept : saved u ≡ saved base\n", "  rsp : u.general rsp ≡ base.general rsp\n  kept : saved u ≡ saved base\n")
FRAME_FIELDS = tuple(f for f in fac.FRAME_FIELDS if f != "kept") + ("rsp", "kept")


def frame_area() -> int:
    return 2 * NCOL + 2


def slot_index(slot: int) -> int:
    return 8 * slot


def slot_offset(slot: int) -> int:
    return 64 * slot


def slot_fact(low, slot: int) -> str:
    piece = low.vec[100 + slot]
    return f"loaded size64 {slot_index(slot)} 8 (c {frame_area()}) ≡ m_{piece} {ARGS()} 0"


def frame_hyps(low) -> str:
    out = [f"base.general rsp ≡ entry.general rsp - {SHIFT}", "8 * 128 ≤ entry.general rsp", "entry.general rsp < 2 ^ 64"]
    out += [slot_fact(low, slot) for slot in range(len(low.frame_slot))]
    return "\n".join(f"    → {x}" for x in out)


def frame_names(low) -> str:
    return " ".join(["rsp_base", "deep", "word_rsp"] + [f"fr{j}" for j in range(len(low.frame_slot))])


def frame_copy(name: str) -> str:
    return "(record { " + "; ".join(f"{f} = {name}.{f}" for f in FRAME_FIELDS) + " })"


def emit_rests(low: NullLower) -> str:
    lines = []
    steps = low.steps
    for n in range(len(steps) - 1, -1, -1):
        if n == len(steps) - 1:
            body = "(" + " ∷ ".join(qualify(x) for x in tail(low)) + " ∷ [])"
        else:
            nxt = " ∷ ".join(qualify(x) for x in fac.step_insns(steps[n + 1]))
            body = nxt + f" ∷ {MACH}.label cut{n + 1} ∷ rest_{n + 1}"
        lines.append(f"abbrev rest_{n} : List Instruction")
        lines.append(f"rest_{n} = {body}")
        lines.append("")
    first = " ∷ ".join(qualify(x) for x in fac.step_insns(steps[0]))
    lines.append("abbrev rest_m1 : List Instruction")
    lines.append(f"rest_m1 = {first} ∷ {MACH}.label cut0 ∷ rest_0")
    lines.append("")
    return "\n".join(lines)


def rest_before(n: int) -> str:
    return "rest_m1" if n == 0 else f"rest_{n - 1}"


def emit_chunks(plan: Plan) -> str:
    low = plan.low
    J = job()
    steps = low.steps
    J = job()
    blocks = []
    for k, (start, end) in enumerate(plan.ranges):
        hyps = [f"    → {plan.fact_type(k, 't', r)}" for r in plan.live[k]]
        nexts = [plan.fact_type(k + 1, "u", r) for r in plan.live[k + 1]]
        later_ty = "((u : Registers) → Frame base next u" + "".join(f" → {x}" for x in nexts) + f" → Block {J} rest_{end} u c)"
        names = " ".join(fact_name(r) for r in plan.live[k])
        written: set = set()
        body = []
        closes = 0
        for n in range(start, end + 1):
            step = steps[n]
            memory = []
            if step.get("remat"):
                proof = f"(unfold m_{step['piece']} joined in refl)"
            else:
                ops = []
                for r in step_reads(step):
                    if r[0] == "frame":
                        ops.append(f"fr{r[1]}")
                        memory.append(r[1])
                    else:
                        ops.append("refl" if r in written else fact_name(r))
                holes = " ".join("_" for _ in ops)
                proof = f"(piece_{n} {ARGS()} i {holes} {' '.join(ops)})"
            for slot in memory:
                body.append(f"    within {frame_area()} {slot_index(slot)} (grind (frame.rsp, rsp_base, deep, word_rsp)) (")
                closes += 1
            body.append(f"    run (hold_{n} {{𝓁}} entry {job_args()} rest_{n} _ _ {step['off']} {proof} (")
            written.add(step_write(step))
        passed = ["refl" if r in written else fact_name(r) for r in plan.live[k + 1]]
        close = ")" * (2 * (end - start + 1) + closes)
        body.append(f"    later _ {frame_copy('frame')} {' '.join(passed)}{close}")
        blocks.append(
            f"""
chunk_{k} {{𝓁}} :
    (entry : Entry)
    {job_params()}
    (base : Registers) (next : ℕ) (t : Registers) (c : Contents) (i : ℕ)
    → Frame base next t
{frame_hyps(low)}
{chr(10).join(hyps)}
    → {later_ty}
    → Block {J} {rest_before(start)} t c
chunk_{k} entry {job_args()} base next t c i frame {frame_names(low)} {names} later =
{chr(10).join(body)}
"""
        )
    return "\n".join(blocks)


# ---------------------------------------------------------------- proofs: the file


def header(expr, low: NullLower) -> str:
    e_names = ", ".join(f"e_{low.spec_index[id(nd)]}" for nd in low.spec_order)
    ve_names = ", ".join(f"ve_{low.spec_index[id(nd)]}" for nd in low.spec_order if low.sval.memo[id(nd)] is not None)
    goals = [f"e_{low.spec_index[id(nd)]}-returns-goal" for nd in low.spec_order]
    goals += [f"ve_{low.spec_index[id(nd)]}-returns-goal" for nd in low.spec_order if low.sval.memo[id(nd)] is not None]
    goals += ["bit-returns-goal", "with_bit-returns-goal", "case_batch-loop-i-preserved-goal", "case_batch-returns-goal"]
    cuts = ", ".join(f"cut{i}" for i in range(len(low.steps) + 1))
    spec_names = ", ".join(x for x in ["case_batch_post, case_row, valid_row, lane, nb, WithBit, blocks, finish", cuts, e_names, ve_names] if x)
    return f"""from Prim.Native.Nat use suc, zero, ℕ, ◌+◌, ◌-◌, ◌*◌, ◌/◌, ◌<◌, ◌≤◌, ◌^◌, ◌%◌, bit_and
from RattleGenerated.Prelude use Bool, ThisTarget, List, pos, ℤ, ◌+ℤ◌, ◌-ℤ◌, ⊤
mod proofs ⦃this_target : ThisTarget⦄ where

use Rattle.kernel.crate.assembly as assembly
from Rattle.kernel.crate.needs use {", ".join(goals)}
from Rattle.kernel.specs use {spec_names}
pub from Rattle.core.specs.Lemmas.Auto use auto as default_tactic
from native.List use get_elem?, get_or, get_or-set-ne, get_or-set_same, length, length-set, set, ext_get_or
from std.List use [], ◌∷◌
from std.Option use some, none
from std.Bool use Bool, cond, false, true
from std.Logic use inl, inr, ◌⊎◌
from std.Path use ap, refl, subst, sym, ◌∙◌, ◌≡◌
from RattleAssembly.Proofs.Running use begin, within, run, From, Contents, Job, Block
from RattleAssembly.Machine use Instruction
from RattleAssembly.Proofs.Running use job
from RattleAssembly.Calls use Entry, IsEntry, registers_at, saved, on_stack, element
from RattleAssembly.State use Registers, rdi, rsi, rdx, rax, rcx, r8, r10, r11, rsp
from RattleAssembly.Body use IsValid, signed, unsigned, passed, shared_slice, unique_slice
from RattleAssembly.State use joined, lane as machine_lane, set_general, set_mask, set_vector, size32, size16
from RattleAssembly.Wide use after, before, has_bit, is_in_order, with_bits
from RattleAssembly.State use bits
from Prim.Native.Nat use compare
from native.Bool use is_le
from RattleAssembly.Vector use lane_count, on_integers, difference, sum, product, both_bits, precedes, bits512, byte_count
from RattleAssembly.Vector use mask as lane_mask
from RattleAssembly.Proofs.Lanes use lane-joined, joined-cong, joined-lanes, joined-lt
from RattleAssembly.Proofs.Masks use has_bit-with_bits, with_bits-lt
from RattleAssembly.Proofs.Bits use with_bits-cong
from RattleAssembly.Operands use is_negative, low_part, signed_less, wrap
from RattleAssembly.Proofs.Running use loaded, stored, with_area
from Rattle.core.specs.Numbers.Int use wrapped
from RattleIntegers.Integer use ltb_ℤ, modulo, neg_ℤ
from RattleIntegers.Proofs.Modulo use modulo-lt
from native.Nat use mod-eq_of_lt, one-mul
from native.Bool use ltb, eqb, leb, ltb-eq-true_iff, ltb-eq-false_iff, eqb-eq-true_iff, eqb-eq-false_iff
from native.Bits use test_bit, test_bit_def, test_bit-bit_or, test_bit-bit_and, test_bit-mod-two-pow, test_bit-two-pow, test_bit-bit_not, bit_not_of_lt, bit_not, bit_and_self, bit_and-zero, zero-bit_and, eq_of_test_bit-eq_of_lt
from std.Bool use not, ◌||◌, ◌&&◌
from RattleAssembly.Calls use address_of, Fits
from RattleAssembly.Body use array, count_of, size_of, number_at
from RattleAssembly.State use size64, bytes
"""


HELPERS = """
get_or_of_some {ℓ} : {A : Type ℓ} → (l : List A) → (i : ℕ) → (x d : A)
    → get_elem? l i ≡ some x → get_or l i d ≡ x
get_or_of_some [] i x d h = grind only (h)
get_or_of_some (a ∷ xs) zero x d h = grind only (h)
get_or_of_some (a ∷ xs) (suc i) x d h = get_or_of_some xs i x d h

wrapped_fits : (x : ℤ) → IsValid (signed size32) (wrapped 32 x)
wrapped_fits x = grind

bool_cases : (b : Bool) → (b ≡ true) ⊎ (b ≡ false)
bool_cases true = inl refl
bool_cases false = inr refl

unfoldable bits_at : List ℤ → ℕ → ℕ
bits_at xs i = modulo (get_or xs i (pos 0)) (2 ^ 32)

ones_mod : (b : Bool) → cond b 4294967295 0 % 2 ^ 32 ≡ cond b 4294967295 0
ones_mod true = grind_qf
ones_mod false = grind_qf

and_lanes : (a b : Bool)
    → bit_and (cond a 4294967295 0) (cond b 4294967295 0) % 2 ^ 32 ≡ cond (a && b) 4294967295 0
and_lanes true true = rw (bit_and_self 4294967295) grind_qf
and_lanes true false = rw (bit_and-zero 4294967295) grind_qf
and_lanes false b = rw (zero-bit_and (cond b 4294967295 0)) grind_qf

neg_lane : (b : Bool) → is_negative size32 (cond b 4294967295 0) ≡ b
neg_lane true = grind_qf
neg_lane false = grind_qf

same_mod : (t i : ℕ) → t / 16 ≡ i / 16 → eqb (t % 16) (i % 16) ≡ eqb t i
same_mod t i sw =
    elim (bool_cases (eqb t i)) [
      | inl e ↦
          let te : t ≡ i = (eqb-eq-true_iff t i).0 e in
          rw e ((eqb-eq-true_iff (t % 16) (i % 16)).1 (ap (λ x. x % 16) te))
      | inr ne ↦
          rw ne ((eqb-eq-false_iff (t % 16) (i % 16)).1 (λ m. (eqb-eq-false_iff t i).0 ne (omega (sw, m))))
    ]

nb_after : (xs : List ℕ) (i t r : ℕ) (b : Bool)
    → i / 16 < length xs
    → WithBit (get_or xs (i / 16) 0) (i % 16) b r
    → nb (set xs (i / 16) r) t ≡ cond (eqb t i) b (nb xs t)
nb_after xs i t r b room with_r =
    elim (bool_cases (eqb (t / 16) (i / 16))) [
      | inl same_word ↦
          let sw : t / 16 ≡ i / 16 = (eqb-eq-true_iff (t / 16) (i / 16)).0 same_word in
          let got : get_or (set xs (i / 16) r) (t / 16) 0 ≡ r = rw sw (get_or-set_same xs (i / 16) r 0 room) in
          let bit = with_r (t % 16) omega in
          rw (got, bit, same_mod t i sw, sw) refl
      | inr other_word ↦
          let ow = (eqb-eq-false_iff (t / 16) (i / 16)).0 other_word in
          let kept : get_or (set xs (i / 16) r) (t / 16) 0 ≡ get_or xs (t / 16) 0 =
              get_or-set-ne xs (i / 16) (t / 16) r 0 (λ e. ow (sym e)) in
          let not_same : eqb t i ≡ false = (eqb-eq-false_iff t i).1 (λ e. ow (ap (λ x. x / 16) e)) in
          rw (kept, not_same) refl
    ]

nb_at : (xs : List ℕ) (w j : ℕ) → j < 16 → nb xs (16 * w + j) ≡ test_bit (get_or xs w 0) j
nb_at xs w j hj =
    let q : (16 * w + j) / 16 ≡ w = omega hj in
    let r : (16 * w + j) % 16 ≡ j = omega hj in
    rw (q, r) refl

tab_nat : ℕ → (ℕ → ℕ) → List ℕ
tab_nat zero _ = []
tab_nat (suc count) f = f 0 ∷ tab_nat count λ i. f (suc i)

length_tab_nat : (count : ℕ) (f : ℕ → ℕ) → length (tab_nat count f) ≡ count
unfolding tab_nat
length_tab_nat zero f = refl
length_tab_nat (suc count) f = grind only (length_tab_nat count λ i. f (suc i))

get_or_tab_nat : (count : ℕ) (f : ℕ → ℕ) (i : ℕ) → i < count → get_or (tab_nat count f) i 0 ≡ f i
unfolding tab_nat
get_or_tab_nat zero f i is_in = absurd (omega is_in)
get_or_tab_nat (suc count) f zero _ = refl
get_or_tab_nat (suc count) f (suc i) is_in = get_or_tab_nat count (λ j. f (suc j)) i omega

stored16_keeps : (index j value : ℕ) (elements : ℕ → ℕ)
    → j < index
    → stored size16 index 1 value elements j ≡ elements j
unfolding stored
stored16_keeps index j value elements earlier = grind only (earlier)

stored16_hit : (index value : ℕ) (elements : ℕ → ℕ)
    → stored size16 index 1 value elements index ≡ machine_lane size16 0 value
unfolding stored
stored16_hit index value elements = grind_qf

abbrev rest_of : List ℕ → List ℕ
rest_of [] = []
rest_of (_ ∷ xs) = xs

saved_back : (s : Registers) (e : Entry) (x : ℕ) → x ≡ e.general rsp
    → rest_of (saved s) ≡ rest_of (saved (registers_at e))
    → saved (set_general rsp x s) ≡ saved (registers_at e)
saved_back s e x hx hk = λ i. hx i ∷ hk i

slot_after : (e : ℕ → ℕ) (idx value : ℕ) → value < 2 ^ 512
    → loaded size64 idx 8 (stored size64 idx 8 value e) ≡ value
unfolding stored
slot_after e idx value small =
    joined-cong size64 8 _ (λ k. machine_lane size64 (0 + k) value) (λ k hk. grind_qf only (hk))
      ∙ joined-lanes size64 0 8 value ∙ grind_qf only (small)

slot_at : (e : ℕ → ℕ) (idx value w : ℕ) → value ≡ w → w < 2 ^ 512
    → loaded size64 idx 8 (stored size64 idx 8 value e) ≡ w
slot_at e idx value w same small = rw (sym same) (slot_after e idx value (rw same small))

slot_keep : (e : ℕ → ℕ) (idx at value : ℕ) → (idx + 8 ≤ at) ⊎ (at + 8 ≤ idx)
    → loaded size64 idx 8 (stored size64 at 8 value e) ≡ loaded size64 idx 8 e
unfolding stored
slot_keep e idx at value apart =
    joined-cong size64 8 _ _ (λ k hk. elim apart [ inl a ↦ grind_qf only (hk, a) | inr b ↦ grind_qf only (hk, b) ])

word_value : (x y : ℕ) → x ≡ y → y < 2 ^ 16 → machine_lane size16 0 (x % 2 ^ 16) ≡ y
unfolding machine_lane
word_value x y same small = rw same (grind_qf only (small))
"""


def rust_proofs(expr, low: NullLower) -> str:
    out = []
    for node in low.spec_order:
        i = low.spec_index[id(node)]
        unfolds = [f"e_{i}"]
        # The Rust body inlines a leaf branch, so the lemma has to see the leaf's specification.
        if node[0] == "if" and any(c[0] in ("const", "col") for c in node[2:]):
            unfolds += [f"e_{low.spec_index[id(c)]}" for c in node[2:]]
        unfolds = list(dict.fromkeys(unfolds))
        out.append(f"pub e_{i}-returns {{𝓁}} : e_{i}-returns-goal {{𝓁}}\nunfolding {' '.join(unfolds)}\ne_{i}-returns = λ way. grind default_tactic\n")
        if low.sval.memo[id(node)] is not None:
            out.append(f"pub ve_{i}-returns {{𝓁}} : ve_{i}-returns-goal {{𝓁}}\nunfolding ve_{i}\nve_{i}-returns = λ way. grind default_tactic\n")
    elem_eqs = "\n".join(
        f"  let c{k}_eq = get_or_of_some known.args.c{k}.now known.loop-i.i known.element-c{k}.value (pos 0) known.element-c{k}.is in"
        for k in range(NCOL)
    )
    ceqs = ", ".join(f"c{k}_eq" for k in range(NCOL))
    beqs = ", ".join(f"known.bit-b{k}.ensures.value" for k in range(NCOL))
    if low.sval.memo[id(expr)] is None:
        valid_now = "grind (known.valid_row.ensures.value)"
    else:
        valid_now = f"rw same (grind ({ceqs}, {beqs}, known.valid_row.ensures.value))"
    out.append(f"""pub bit-returns {{𝓁}} : bit-returns-goal {{𝓁}}
bit-returns known =
    let x_eq = get_or_of_some known.args.v.now (known.args.t / 16) known.element-v.value 0 known.element-v.is in
    let m : (known.args.t % 16) % (2 ^ 32) ≡ known.args.t % 16 = omega in
    rw (x_eq, m, test_bit_def known.element-v.value (known.args.t % 16)) refl

pub with_bit-returns {{𝓁}} : with_bit-returns-goal {{𝓁}}
with_bit-returns known = λ k hk.
    elim known.if-b.branch [
      | inl it ↦
          grind (it.if-b.is, it.value-is, test_bit-bit_or known.args.w (1 * 2 ^ known.args.j % 2 ^ 16) k,
            test_bit-mod-two-pow 16 (1 * 2 ^ known.args.j) k, test_bit-two-pow known.args.j k, one-mul (2 ^ known.args.j))
      | inr it ↦
          let x = 1 * 2 ^ known.args.j % 2 ^ 16 in
          let small : x < 2 ^ 16 = grind in
          grind (it.if-b.is, it.value-is, sym (bit_not_of_lt 16 x small), test_bit-bit_and known.args.w (bit_not 16 x) k,
            test_bit-bit_not 16 x k, test_bit-mod-two-pow 16 (1 * 2 ^ known.args.j) k, test_bit-two-pow known.args.j k,
            one-mul (2 ^ known.args.j))
    ]

pub case_batch-loop-i-preserved {{𝓁}} : case_batch-loop-i-preserved-goal {{𝓁}}
unfolding lane
case_batch-loop-i-preserved known =
  let (bound, rows, valids) = known.loop-i.invariant in
  let same_n : known.len-n.result ≡ length known.args.out.old = known.len-n.ensures.value in
  let next_le : known.loop-i.i + 1 ≤ length known.args.out.old =
    omega (bound, known.loop-i-test.is, same_n) in
{elem_eqs}
  let w_eq = get_or_of_some known.loop-i.outv (known.loop-i.i / 16) known.element-outv.value 0 known.element-outv.is in
  let room : known.loop-i.i / 16 < length known.loop-i.outv = known.check_bound-{NCOL + 2}.ensures.value in
  let j_eq : (known.loop-i.i % 16) % (2 ^ 32) ≡ known.loop-i.i % 16 = omega in
  let with_r : WithBit (get_or known.loop-i.outv (known.loop-i.i / 16) 0) (known.loop-i.i % 16) known.valid_row.result known.with_bit-outv.result =
    rw (w_eq, sym j_eq) known.with_bit-outv.ensures.value in
  ( next_le
  , (λ k hk.
      let earlier : k < known.loop-i.i ⊎ k ≡ known.loop-i.i = grind only (hk) in
      elim earlier [
        inl earlier_row ↦
          let old_row = rows k earlier_row in
          grind only (old_row, earlier_row, get_or-set-ne)
      | inr same ↦
          rw same (grind ({ceqs}, {beqs}, known.case_row-out.ensures.value, get_or-set_same))
      ])
  , λ k hk.
      let after = nb_after known.loop-i.outv known.loop-i.i k known.with_bit-outv.result known.valid_row.result room with_r in
      let earlier : k < known.loop-i.i ⊎ k ≡ known.loop-i.i = grind only (hk) in
      elim earlier [
        inl earlier_row ↦
          let ne : eqb k known.loop-i.i ≡ false = (eqb-eq-false_iff k known.loop-i.i).1 (λ e. omega (e, earlier_row)) in
          rw (after, ne) (valids k earlier_row)
      | inr same ↦
          let eq : eqb k known.loop-i.i ≡ true = (eqb-eq-true_iff k known.loop-i.i).1 same in
          rw (after, eq) ({valid_now})
      ]
  )

pub case_batch-returns {{𝓁}} : case_batch-returns-goal {{𝓁}}
unfolding case_batch_post lane
case_batch-returns known =
  let (bound, rows, valids) = known.loop-i.invariant in
  let same_n : known.len-n.result ≡ length known.args.out.old = known.len-n.ensures.value in
  let done : length known.args.out.old ≤ known.loop-i.i = rw (sym same_n) known.loop-i-test.is in
  let same : known.loop-i.i ≡ length known.args.out.old = grind only (bound, done) in
  ( λ k hk.
      let in_old : k < length known.args.out.old = rw (sym known.ranges.out-last_length) hk in
      rw known.end-out (rows k (rw same in_old))
  , λ k hk.
      let in_old : k < length known.args.out.old = rw (sym known.ranges.out-last_length) hk in
      rw known.end-outv (valids k (rw same in_old)) )
""")
    return "\n".join(out)


def fits_block(low: NullLower) -> tuple[str, str]:
    lines = []
    index = low.spec_index
    for node in low.spec_order:
        i = index[id(node)]
        lines.append(f"fits_{i} : {sbinders()} → IsValid (signed size32) (e_{i} {SARGS()})")
        lines.append(f"unfolding e_{i}")
        if node[0] == "if":
            lines.append(f"fits_{i} {SARGS()} =")
            lines.append(f"    elim (bool_cases {pred_of(node[1])}) [")
            lines.append(f"      inl hit ↦ rw hit (fits_{index[id(node[2])]} {SARGS()})")
            lines.append(f"    | inr miss ↦ rw miss (fits_{index[id(node[3])]} {SARGS()})")
            lines.append("    ]")
        else:
            arg = spec_body(index, node)[len("(wrapped 32 "): -1]
            lines.append(f"fits_{i} {SARGS()} = wrapped_fits ({arg})")
        lines.append("")
    return "\n".join(lines), None


def definitions(low: NullLower) -> str:
    pieces = low.pieces
    out = []
    for n, p in enumerate(pieces, 1):
        if p["kind"] in VALUE_KINDS:
            out.append(f"unfoldable q_{n} : {sfun('ℤ')}\nq_{n} {SARGS()} = {q_body(pieces, n)}\n")
        elif p["kind"] in VALID_KINDS:
            out.append(f"unfoldable vq_{n} : {sfun('Bool')}\nvq_{n} {SARGS()} = {vq_body(pieces, n)}\n")
    for n, p in enumerate(pieces, 1):
        out.append(f"unfoldable m_{n} : {mfun()}\nm_{n} {ARGS()} off = {m_body(pieces, n)}\n")
    out.append(f"abbrev sched : {sfun('ℤ')}\nsched {SARGS()} = {q_result(pieces, low.value_root)}\n")
    out.append(f"abbrev vsched : {sfun('Bool')}\nvsched {SARGS()} = {vqref(pieces, low.valid_root)}\n")
    return "\n".join(out)


def node_eqs(expr, low: NullLower) -> str:
    pieces = low.pieces
    P = low.pruned
    names, vnames = P.names, P.vnames
    out = [P.definitions(), HELPERS_PRUNE, P.emit()]
    for node in P.impl_order:
        name = names[id(node)]
        piece = low.node_piece[id(node)]
        p = pieces[piece - 1]
        unfolds = [name, f"q_{piece}"]
        children = []
        if p["kind"] == "arith":
            children = [p["a"], p["b"]]
        elif p["kind"] == "blend":
            children = [p["setv"], p["clear"]]
        for child in children:
            if pieces[child - 1]["kind"] in ("const", "load") and f"q_{child}" not in unfolds:
                unfolds.append(f"q_{child}")
        out.append(f"node_eq_{name} : {sbinders()} → {name} {SARGS()} ≡ {q_result(pieces, piece)}")
        out.append("unfolding " + " ".join(unfolds))
        if node[0] in ("col", "const"):
            out.append(f"node_eq_{name} {SARGS()} = refl")
        elif node[0] in gen.ARITH:
            # A child used twice is rewritten once; a second rewrite would find nothing.
            rws = list(dict.fromkeys(f"node_eq_{names[id(c)]} {SARGS()}" for c in (node[1], node[2]) if c[0] not in ("col", "const")))
            out.append(f"node_eq_{name} {SARGS()} = " + (f"rw ({', '.join(rws)}) refl" if rws else "refl"))
        else:
            rws = list(dict.fromkeys(f"node_eq_{names[id(c)]} {SARGS()}" for c in (node[2], node[3])))
            out.append(f"node_eq_{name} {SARGS()} = rw ({', '.join(rws)}) refl")
        out.append("")
    memo = low.validity.memo
    for node in P.impl_order:
        v = memo[id(node)]
        if v is None:
            continue
        name = vnames[id(node)]
        piece = low.node_piece[id(v)]
        out.append(f"vnode_eq_{name} : {sbinders()} → {name} {SARGS()} ≡ vq_{piece} {SARGS()}")
        if node[0] == "col":
            out.append(f"unfolding {name} vq_{piece}")
            out.append(f"vnode_eq_{name} {SARGS()} = refl")
        elif node[0] in gen.ARITH and (memo[id(node[1])] is None or memo[id(node[2])] is None):
            other = node[2] if memo[id(node[1])] is None else node[1]
            out.append(f"unfolding {name}")
            out.append(f"vnode_eq_{name} {SARGS()} = vnode_eq_{vnames[id(other)]} {SARGS()}")
        else:
            kids = (node[1], node[2]) if node[0] in gen.ARITH else (node[2], node[3])
            rws = list(dict.fromkeys(f"vnode_eq_{vnames[id(c)]} {SARGS()}" for c in kids if memo[id(c)] is not None))
            out.append(f"unfolding {name} vq_{piece}")
            out.append(f"vnode_eq_{name} {SARGS()} = " + (f"rw ({', '.join(rws)}) refl" if rws else "refl"))
        out.append("")
    root = P.impl
    bridge = f" ∙ sym (br_{P.root_lemma[0]} {SARGS()})" if P.root_lemma is not None else ""
    vbridge = f"sym (vbr_{P.root_lemma[0]} {SARGS()})" if P.root_lemma is not None else None
    out.append(f"same_row : {sbinders()} → sched {SARGS()} ≡ case_row {SARGS()}")
    out.append("unfolding sched case_row")
    out.append(f"same_row {SARGS()} = sym (node_eq_{names[id(root)]} {SARGS()}){bridge}")
    out.append("")
    out.append(f"same_valid : {sbinders()} → vsched {SARGS()} ≡ valid_row {SARGS()}")
    out.append("unfolding vsched valid_row")
    parts = []
    if memo[id(root)] is not None:
        parts.append(f"sym (vnode_eq_{vnames[id(root)]} {SARGS()})")
    if vbridge and low.sval.memo[id(expr)] is not None:
        parts.append(vbridge)
    out.append(f"same_valid {SARGS()} = " + (" ∙ ".join(parts) if parts else "refl"))
    out.append("")
    return "\n".join(out)


HELPERS_PRUNE = """
and_true : (x : Bool) → (x && true) ≡ x
and_true true = refl
and_true false = refl

cond_cong {ℓ} : {A : Type ℓ} → (x : Bool) (a b c d : A) → (x ≡ true → a ≡ c) → (x ≡ false → b ≡ d)
    → cond x a b ≡ cond x c d
cond_cong true a b c d on_true on_false = on_true refl
cond_cong false a b c d on_true on_false = on_false refl

cond_same : (p x : Bool) → cond p x x ≡ x
cond_same true x = refl
cond_same false x = refl
"""


def lanes_t(t: str) -> str:
    return lanes_of(t)


def slices() -> str:
    s = ["unique_slice (signed size32) out"]
    s += [f"shared_slice (signed size32) c{k}" for k in range(NCOL)]
    s += ["unique_slice (unsigned size16) outv"]
    s += [f"shared_slice (unsigned size16) v{k}" for k in range(NCOL)]
    return "(passed\n        (" + "\n          ∷ ".join(s) + "\n          ∷ [])\n        (answer, (answer_v, tt)))"


def final_lemmas(low: NullLower) -> str:
    pieces = low.pieces
    root = low.value_root
    rk = pieces[root - 1]["kind"]
    valid_args = " ".join(f"(valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(NCOL))
    vcs_at = " ".join(f"(valid_c{k} (i + k) in_n)" for k in range(NCOL))
    if rk == "load":
        col = pieces[root - 1]["col"]
        root_lane = f"lane_m_{root} {ARGS()} i k hk"
        bridge = f"∙ bits_are_wrapped c{col} (i + k) vc{col}"
    elif rk == "const":
        root_lane = f"lane_m_{root} {ARGS()} i k hk"
        bridge = "∙ const_root_bits"
    else:
        root_lane = lane_call(pieces, root, off="i")
        bridge = ""
    const_root = (
        f"const_root_bits : {pieces[root - 1]['imm']} ≡ modulo (wrapped 32 {z(pieces[root - 1]['signed'])}) (2 ^ 32)\nconst_root_bits = grind\n"
        if rk == "const" else ""
    )
    zl = lane_call(pieces, low.valid_root, off="i", vcs=vcs_at, al="al")
    return f"""
bits_are_wrapped : (xs : List ℤ) (t : ℕ)
    → IsValid (signed size32) (get_or xs t (pos 0))
    → bits_at xs t ≡ modulo (wrapped 32 (lane xs t)) (2 ^ 32)
unfolding bits_at lane
bits_are_wrapped xs t valid = grind

{const_root}
fresh_lane :
    {binders()} (n i j k : ℕ) (answer : List ℤ) (value : ℕ)
    → k ≡ j - i
    → k < 16
    → i ≤ j
    → j < i + 16
    → i + k < n
    → i % 16 ≡ 0
    → answer ≡ tab_rows n (λ t. case_row {lanes_t('t')}){valid_hyps('i + k')}
    → value ≡ m_{root} {ARGS()} i
    → machine_lane size32 (j - i) value ≡ bits_at answer j
unfolding machine_lane m_{root} joined with_bits has_bit bits_at tab_rows
fresh_lane {ARGS()} n i j k answer value same_k hk low high in_n al answer_is {VCS()} same_value =
    let j_in : j < n = omega (in_n, same_k, low) in
    let same_j : i + k ≡ j = omega (same_k, low) in
    rw same_value (
      rw (sym same_k) ({root_lane})
      {bridge}
      ∙ ap (λ e. modulo e (2 ^ 32)) (same_row {lanes_t('i + k')})
      ∙ ap (λ t. modulo (case_row {lanes_t('t')}) (2 ^ 32)) same_j
      ∙ ap (λ e. modulo e (2 ^ 32))
          (sym (get_or_tab_rows n (λ t. case_row {lanes_t('t')}) j j_in))
      ∙ ap (λ xs. modulo (get_or xs j (pos 0)) (2 ^ 32)) (sym answer_is))

unfoldable vword : {binders()} → ℕ → ℕ
vword {ARGS()} t = with_bits 16 (λ k. valid_row {lanes_t('t + k')})

vword_lt : {binders()} (t : ℕ) → vword {ARGS()} t < 2 ^ 16
unfolding vword
vword_lt {ARGS()} t = with_bits-lt 16 _

word_bit : {binders()} (w j : ℕ) → j < 16 → test_bit (vword {ARGS()} (16 * w)) j ≡ valid_row {lanes_t('16 * w + j')}
unfolding vword
word_bit {ARGS()} w j hj = rw (test_bit_def (with_bits 16 (λ t. valid_row {lanes_t('16 * w + t')})) j) (has_bit-with_bits 16 _ j hj)

nb_answer : {binders()} (n k : ℕ) → n % 16 ≡ 0 → k < n
    → nb (tab_nat (n / 16) (λ w. vword {ARGS()} (16 * w))) k ≡ valid_row {lanes_t('k')}
nb_answer {ARGS()} n k aligned hk =
    let idx : 16 * (k / 16) + k % 16 ≡ k = omega in
    rw (get_or_tab_nat (n / 16) (λ w. vword {ARGS()} (16 * w)) (k / 16) (omega (aligned, hk)))
      (word_bit {ARGS()} (k / 16) (k % 16) omega ∙ ap (λ t. valid_row {lanes_t('t')}) idx)

same_words : {binders()} (n m : ℕ) (others : List ℕ)
    → n % 16 ≡ 0
    → length others ≡ m
    → m * 16 ≡ n
    → ((w : ℕ) → w < m → get_or others w 0 < 2 ^ 16)
    → ((k : ℕ) → k < n → nb others k ≡ valid_row {lanes_t('k')})
    → others ≡ tab_nat (n / 16) (λ w. vword {ARGS()} (16 * w))
same_words {ARGS()} n m others aligned len_m len fits each =
    ext_get_or 0 others (tab_nat (n / 16) (λ w. vword {ARGS()} (16 * w)))
      (rw (length_tab_nat (n / 16) (λ w. vword {ARGS()} (16 * w))) (omega (len, len_m, aligned)))
      (λ w hw.
        rw (get_or_tab_nat (n / 16) (λ x. vword {ARGS()} (16 * x)) w (omega (hw, len, len_m, aligned)))
          (eq_of_test_bit-eq_of_lt 16 (get_or others w 0) (vword {ARGS()} (16 * w)) (fits w (omega (hw, len_m))) (vword_lt {ARGS()} (16 * w))
            (λ j hj. sym (nb_at others w j hj) ∙ each (16 * w + j) (omega (hw, hj, len, len_m)) ∙ sym (word_bit {ARGS()} w j hj))))

final_word : {binders()} (n i : ℕ) → i % 16 ≡ 0 → i + 16 ≤ n
    → {valid_args}
    → m_{low.final_piece} {ARGS()} i ≡ vword {ARGS()} i
unfolding m_{low.final_piece} vword
final_word {ARGS()} n i al room {' '.join(f'valid_c{k}' for k in range(NCOL))} =
    with_bits-cong 16 _ _ (λ k hk.
      let in_n : i + k < n = omega (hk, room) in
      rw ({zl}) (neg_lane {vq_lanes(pieces, low.valid_root, 'i + k')} ∙ same_valid {lanes_t('i + k')}))
"""


def progress_record(low: NullLower) -> str:
    ST = stack_area()
    lines = [
        "record BatchProgress (entry : Entry) (i : ℕ) (s : Registers) (c : Contents)",
        f"    {binders()} (n : ℕ) : Type 0 where",
        "  kept : rest_of (saved s) ≡ rest_of (saved (registers_at entry))",
        "  registers :",
        "      (s.general rdi ≡ entry.general rdi)",
        "      × (s.general rdx ≡ entry.general rdx)",
        "      × (s.general r8 ≡ entry.general r8)",
        "      × (s.general rsi ≡ n)",
        "      × (s.general rax ≡ i)",
        "      × (i ≤ n)",
        "      × (i % 16 ≡ 0)",
        f"  has_c2 : s.general r10 ≡ c {ST} 0",
        f"  has_c3 : s.general r11 ≡ c {ST} 2",
    ]
    for name, idx in stack_facts(low):
        lines.append(f"  {name} : c {ST} {idx} ≡ element (on_stack entry 0) entry.memory {idx}")
    nconst = len(low.consts)
    if nconst == 0:
        lines.append("  constants : ⊤")
    else:
        lines.append("  constants :")
        for i in range(nconst):
            prefix = "      " if i == 0 else "      × "
            lines.append(f"{prefix}(s.vector {i} ≡ m_{i + 1} {ARGS()} 0)")
    for k in range(NCOL):
        lines.append(f"  hc{k} : (j : ℕ) → c {k + 1} j ≡ bits_at c{k} j")
    for k in range(NCOL):
        lines.append(f"  hv{k} : (j : ℕ) → c {v_area(k)} j ≡ get_or v{k} j 0")
    lines.append(f"  rsp_is : s.general rsp ≡ entry.general rsp - {SHIFT}")
    for slot in range(len(low.frame_slot)):
        lines.append(f"  fr{slot} : {slot_fact(low, slot)}")
    lines.append(f"  filled : (j : ℕ) → j < i → c 0 j ≡ bits_at (tab_rows n λ t. case_row {lanes_t('t')}) j")
    lines.append(f"  filledv : (w : ℕ) → w < i / 16 → c {outv_area()} w ≡ vword {ARGS()} (16 * w)")
    return "\n".join(lines) + "\n"


def stack_facts(low: NullLower) -> list[tuple[str, int]]:
    out = [(f"stack_c{k}", stack_index(col_word(k))) for k in range(2, NCOL)]
    out.append(("stack_ov", stack_index(outv_word())))
    out += [(f"stack_v{k}", stack_index(v_word(k))) for k in range(NCOL)]
    return out


def batch_blocks(low: NullLower, plan: Plan, used: set[int]) -> str:
    pieces = low.pieces
    ST = stack_area()
    J = job()
    S = slices()
    valid_params = "\n".join(f"    (valid_c{k} : (j : ℕ) → j < n → IsValid (signed size32) (get_or c{k} j (pos 0)))" for k in range(NCOL))
    len_params = "\n".join(f"    (length_c{k} : length c{k} ≡ n)" for k in range(NCOL))
    lenv_params = "\n".join(f"    (length_v{k} : length v{k} * 16 ≡ n)" for k in range(NCOL))
    names = (f"entry {job_args()} n " + " ".join(f"valid_c{k}" for k in range(NCOL)) + " same_len length_out "
             + " ".join(f"length_c{k}" for k in range(NCOL)) + " length_outv "
             + " ".join(f"length_v{k}" for k in range(NCOL)) + " length_answer answer_is answer_v_is known")
    frame_facts = ", ".join(f"frame.{f}" for f in FRAME_FIELDS if f != "kept")
    opens = []
    for col in range(NCOL):
        if col not in used:
            continue
        if col == 0:
            opens.append("within 1 i (grind (known.are_words, known.passes, now.registers, more)) (")
        elif col == 1:
            opens.append("within 2 i (grind (known.are_words, known.passes, now.registers, now.has_c2, more)) (")
        elif col in (2, 3):
            opens.append(f"within {col + 1} i (grind (known.are_words, known.passes, now.registers, now.has_c{col}, now.stack_c{col}, more, length_c{col})) (")
        else:
            opens.append(f"within {ST} {stack_index(col_word(col))} (grind (known.passes, now.rsp_is, deep, word_rsp)) (")
            opens.append(f"within {col + 1} i (grind (known.are_words, known.passes, now.registers, now.stack_c{col}, more, length_c{col})) (")
    for col in low.null_cols:
        opens.append(f"within {ST} {stack_index(v_word(col))} (grind (known.passes, now.rsp_is, deep, word_rsp)) (")
        opens.append(f"within {v_area(col)} (i / 16) (grind (known.are_words, known.passes, now.registers, now.stack_v{col}, now.rsp_is, deep, word_rsp, more, length_v{col})) (")
    nconst = len(low.consts)
    if nconst == 1:
        bind = "let z0 = now.constants in"
    elif nconst > 1:
        bind = f"let ({', '.join(f'z{i}' for i in range(nconst))}) = now.constants in"
    else:
        bind = ""

    def entry_fact(reg) -> str:
        piece, _ = plan.entry[reg]
        info = pieces[piece - 1]
        if info["kind"] == "const":
            return f"z{reg[1]}"
        if info["kind"] == "load":
            col = info["col"]
            return f"(rw (same_loaded i (c {col + 1}) c{col} now.hc{col}, load_m_{piece} {ARGS()} i) refl)"
        if info["kind"] == "vmask":
            return f"(unfold m_{piece} in now.hv{info['col']} (i / 16))"
        raise ValueError(reg)

    frame0 = "(record { " + "; ".join(f"{f} = refl" for f in FRAME_FIELDS) + " })"
    fargs = " ".join(["now.rsp_is", "deep", "word_rsp"] + [f"now.fr{j}" for j in range(len(low.frame_slot))])
    calls = [f"chunk_0 {{𝓁}} entry {job_args()} s _ _ _ i {frame0} {fargs} " + " ".join(entry_fact(r) for r in plan.live[0])]
    for k in range(1, len(plan.ranges)):
        nm = " ".join(fact_name(r) for r in plan.live[k])
        calls.append(f"(λ u frame {nm}. chunk_{k} {{𝓁}} entry {job_args()} s _ u _ i frame {fargs} {nm}")
    final_names = " ".join(fact_name(r) for r in plan.live[-1])
    calls.append(f"(λ u frame {final_names}. run (")
    root_fact = fact_name(("vector", low.value_reg))
    mask_fact = fact_name(("mask", low.final_mask))
    if nconst == 0:
        consts = "now.constants"
    elif nconst == 1:
        consts = fact_name(("vector", 0))
    else:
        consts = "(" + ", ".join(fact_name(("vector", i)) for i in range(nconst)) + ")"
    stack_keep = "\n".join(f"                      {nm} = now.{nm};" for nm, _ in stack_facts(low))
    stack_keep += "\n                      rsp_is = frame.rsp ∙ now.rsp_is;"
    stack_keep += "".join(f"\n                      fr{j} = now.fr{j};" for j in range(len(low.frame_slot)))
    hcs = "\n".join(f"                      hc{k} = now.hc{k};" for k in range(NCOL))
    hvs = "\n".join(f"                      hv{k} = now.hv{k};" for k in range(NCOL))
    vcs_fresh = "\n".join(f"                                      (valid_c{k} (i + k) in_n)" for k in range(NCOL))
    vfuns = " ".join(f"valid_c{k}" for k in range(NCOL))
    store_opens = [
        f"within 0 i (grind (known.are_words, known.passes, now.registers, more, {frame_facts})) (",
        f"within {ST} {stack_index(outv_word())} (grind (known.passes, now.rsp_is, frame.rsp, deep, word_rsp)) (",
        f"within {outv_area()} (i / 16) (grind (known.are_words, known.passes, now.registers, now.stack_ov, now.rsp_is, frame.rsp, deep, word_rsp, more, length_outv, {frame_facts})) (",
    ]
    nopen = len(opens) + len(store_opens) + len(plan.ranges) + 3
    pad = "                "
    body = "\n".join(pad + x for x in opens)
    if bind:
        body += "\n" + pad + bind
    body += "\n" + "\n".join(pad + x for x in calls)
    body += "\n" + "\n".join(pad + x for x in store_opens)
    return f"""
by_batch_blocks {{𝓁}} :
    (entry : Entry)
    {job_params()}
    (n : ℕ)
{valid_params}
    (same_len : n % 16 ≡ 0)
    (length_out : length out ≡ n)
{len_params}
    (length_outv : length outv * 16 ≡ n)
{lenv_params}
    (length_answer : length answer ≡ n)
    (answer_is : answer ≡ tab_rows n λ t. case_row {lanes_t('t')})
    (answer_v_is : answer_v ≡ tab_nat (n / 16) (λ w. vword {ARGS()} (16 * w)))
    (known : IsEntry entry
      {S})
    (left i : ℕ) (s : Registers) (c : Contents)
    → n < i + left
    → BatchProgress entry i s c {ARGS()} n
    → From {J} blocks s c
unfolding bits_at tab_rows stored
by_batch_blocks {names} zero i s c enough now =
    absurd (omega (now.registers, enough))
by_batch_blocks {names} (suc left) i s c enough now =
    run
      ((λ taken.
        let past : n < i + 16 = above_of_flag (i + 16) n (grind (taken, now.registers, known.are_words)) in
        let (same_rdi, same_rdx, same_r8, same_rsi, same_rax, below, aligned) = now.registers in
        let done : i ≡ n = past_block i n below aligned same_len past in
        run (saved_back s entry _ (grind (now.rsp_is, known.passes, known.are_words)) now.kept, tt,
          ((λ j hj.
            let stored = now.filled j (omega (hj, done, count_i32 (length out), length_out)) in
            let same_length : length answer ≡ length out =
                length_answer ∙ sym length_out in
            subst (λ m. c 0 j ≡ number_at (array (signed size32) m) answer j) same_length
              (subst (λ xs. c 0 j ≡ bits_at xs j) (sym answer_is) stored
                ∙ sym (number_i32 answer j)),
          ((λ w hw.
            let w_in : w < n / 16 = omega (hw, length_outv) in
            now.filledv w (omega (w_in, done))
              ∙ sym (subst (λ xs. get_or xs w 0 ≡ vword {ARGS()} (16 * w)) (sym answer_v_is)
                  (get_or_tab_nat (n / 16) (λ x. vword {ARGS()} (16 * x)) w w_in))),
          tt)))),
      λ more.
        let room : i + 16 ≤ n = at_most_of_flag (i + 16) n (grind (more, now.registers, known.are_words)) in
        let deep : 8 * 128 ≤ entry.general rsp = grind (known.passes) in
        let word_rsp : entry.general rsp < 2 ^ 64 = known.are_words rsp in
        let (same_rdi, same_rdx, same_r8, same_rsi, same_rax, below, aligned) = now.registers in
{body}
                  (by_batch_blocks {names}
                    left (i + 16) _ _ (grind (enough, more, now.registers)) (record {{
                      kept = ap rest_of frame.kept ∙ now.kept;
                      registers = grind (now.registers, more, same_len, known.are_words, {frame_facts});
                      has_c2 = frame.r10 ∙ now.has_c2;
                      has_c3 = frame.r11 ∙ now.has_c3;
{stack_keep}
                      constants = {consts};
{hcs}
{hvs}
                      filled = λ j hj.
                        let previous : j < i ⊎ i ≤ j = omega in
                        elim previous [
                          | inl earlier ↦
                              stored_keeps i j _ (c 0) earlier ∙ now.filled j earlier
                          | inr fresh ↦
                              let k = j - i in
                              let hk : k < 16 = omega (hj, fresh, room, count_i32 (length out), length_out) in
                              let in_n : i + k < n = omega (hk, room) in
                              hit_lane i j (byte_count bits512 / bytes size32) _ _ (c 0)
                                tile_width fresh (rw tile_width (omega (hk, fresh))) refl
                              ∙ fresh_lane {ARGS()} n i j k answer _
                                  refl hk fresh (omega (hk, fresh)) in_n aligned answer_is
{vcs_fresh}
                                  {root_fact}
                              ∙ ap (λ xs. bits_at xs j) answer_is
                        ];
                      filledv = λ w hw.
                        let previous : w < i / 16 ⊎ w ≡ i / 16 = omega hw in
                        elim previous [
                          | inl earlier ↦
                              stored16_keeps (i / 16) w _ (c {outv_area()}) earlier ∙ now.filledv w earlier
                          | inr fresh ↦
                              rw fresh (stored16_hit (i / 16) _ (c {outv_area()})
                                ∙ word_value _ _
                                    ({mask_fact} ∙ final_word {ARGS()} n i aligned room {vfuns} ∙ ap (vword {ARGS()}) (omega aligned))
                                    (vword_lt {ARGS()} (16 * (i / 16))))
                        ];
                    }})){')' * nopen}
"""


def asm_by_hand(low: NullLower, used: set[int]) -> str:
    ST = stack_area()
    cs_now = " ".join(f"c{k}.now" for k in range(NCOL))
    vs_now = " ".join(f"v{k}.now" for k in range(NCOL))
    nowargs = f"{cs_now} {vs_now}"
    lanes_now = " ".join(f"(lane c{k}.now k)" for k in range(NCOL)) + " " + " ".join(f"(nb v{k}.now k)" for k in range(NCOL))
    lanes_now_i = " ".join(f"(lane c{k}.now i)" for k in range(NCOL)) + " " + " ".join(f"(nb v{k}.now i)" for k in range(NCOL))
    lens = ", ".join(f"len{k}" for k in range(NCOL))
    lenvs = ", ".join(f"lenv{k}" for k in range(NCOL))
    valids = "\n".join(f"              (λ j hj. valid.{'1.' * (k + 1)}0.1 j (grind (hj, same)))" for k in range(NCOL))
    len_c = "\n".join(f"              (grind ({lens}))" for _ in range(NCOL))
    len_v = "\n".join(f"              lenv{k}" for k in range(NCOL))
    nconst = len(low.consts)
    if nconst == 0:
        unfold_consts = "tt"
    else:
        unfold_consts = ",\n                  ".join(f"(unfold m_{i} joined in refl)" for i in range(1, nconst + 1))
        unfold_consts = f"(\n                  {unfold_consts})"
    stack_init = "\n".join(f"                {nm} = grind (known.holds {ST} {idx});" for nm, idx in stack_facts(low))
    stack_init += "\n                rsp_is = grind (known.passes, known.are_words);"
    slots = sorted(low.frame_slot.values())
    for j in slots:
        chain = []
        for later in reversed([x for x in slots if x > j]):
            chain.append(f"slot_keep _ {slot_index(j)} {slot_index(later)} _ (inl omega)")
        imm = low.pieces[low.vec[100 + j] - 1]["imm"]
        chain.append(f"slot_at _ {slot_index(j)} _ _ refl (joined-lt size32 16 (λ _. {imm}))")
        stack_init += f"\n                fr{j} = " + " ∙ ".join(chain) + ";"
    frame_opens = "".join(f"\n          within {frame_area()} {slot_index(j)} (grind (known.passes, known.are_words)) (" for j in slots)
    hcs = "\n".join(f"                hc{k} = λ _. refl;" for k in range(NCOL))
    hvs = "\n".join(f"                hv{k} = λ _. refl;" for k in range(NCOL))
    root = low.spec_index[id(low.expr)]
    framed_m = "".join(f" m_{low.vec[100 + j]}" for j in slots)
    return f"""
pub case_batch-asm-by_hand {{𝓁}} : assembly.case_batch {{𝓁}}
unfolding case_batch_post case_row joined machine_lane with_bits
    has_bit is_in_order is_negative lane_count on_integers
    set_vector set_mask set_general low_part wrap loaded bits_at lane{framed_m}
case_batch-asm-by_hand _ out {CS()} outv {VS()} valid same =
    let n = length out.old in
    let wanted : ℕ → ℤ = λ k. case_row {lanes_now} in
    let words : ℕ → ℕ = λ w. vword {nowargs} (16 * w) in
    let answer = tab_rows n wanted in
    let answer_v = tab_nat (n / 16) words in
    let ({lens}, aligned, lenov, {lenvs}) = same in
    record {{
      result = tt;
      left = (answer, (answer_v, tt));
      is_valid = (tt, ((length_tab_rows n wanted,
          λ i hi. rw (get_or_tab_rows n wanted i hi) (fits_{root} {lanes_now_i})),
          ((rw (length_tab_nat (n / 16) words) (omega lenov),
            λ w hw. rw (get_or_tab_nat (n / 16) words w (omega (hw, lenov))) (vword_lt {nowargs} (16 * w))), tt)));
      is_allowed = (λ k hk.
          let hk_n : k < n = omega (hk, length_tab_rows n wanted) in
          rw (get_or_tab_rows n wanted k hk_n) refl,
        λ k hk. nb_answer {nowargs} n k aligned (omega (hk, length_tab_rows n wanted)));
      is_only = λ _ others fit each.
          let same_len : length others.0 ≡ n = fit.1.0.0 in
          let same_list = same_rows n others.0 answer same_len (length_tab_rows n wanted)
              (λ k hk.
                let hk_out : k < length out.old = omega (hk, same_len) in
                let hk_n : k < n = omega hk in
                each.0 k (omega (hk, same_len)) ∙ sym (rw (get_or_tab_rows n wanted k hk_n) refl)) in
          let same_vlist = same_words {nowargs} n (length outv.old) others.1.0 aligned fit.1.1.0.0 lenov fit.1.1.0.1
              (λ k hk. each.1 k (omega (hk, same_len))) in
          (refl, λ i. (same_list i, (same_vlist i, tt)));
      computes = begin omega λ entry known.
        within {ST} 0 (grind known.passes) (
          within {ST} 2 (grind known.passes) ({frame_opens}
            by_batch_blocks {{𝓁}} entry out.old {cs_now} outv.old {vs_now} answer answer_v (length out.old)
{valids}
              aligned
              refl
{len_c}
              lenov
{len_v}
              (length_tab_rows (length out.old) wanted)
              refl
              refl
              known
              (suc (length out.old)) 0 _ _ (grind known.passes) (record {{
                kept = refl;
                registers = grind (known.passes, same);
                has_c2 = refl;
                has_c3 = refl;
{stack_init}
                constants = {unfold_consts};
{hcs}
{hvs}
                filled = λ j hj. absurd (omega hj);
                filledv = λ w hw. absurd (omega hw);
              }}))){")" * len(slots)};
    }}
"""


def emit_proofs(expr, low: NullLower) -> str:
    pieces = low.pieces
    plan = Plan(low)
    used = gen.used_columns(low.impl)
    out = [header(expr, low), HELPERS, rust_proofs(expr, low), fits_block(low)[0], gen.machine_helpers()]
    out.append(definitions(low))
    for n in range(1, len(pieces) + 1):
        out.append(lane_lemma(pieces, n))
    for n, p in enumerate(pieces, 1):
        if p["kind"] == "load":
            out.append(f"load_m_{n} : {binders()} (off : ℕ) → loaded size32 off 16 (bits_at c{p['col']}) ≡ m_{n} {ARGS()} off\n"
                       f"unfolding m_{n}\nload_m_{n} {ARGS()} off = refl\n")
    out.append(node_eqs(expr, low))
    out.append(final_lemmas(low))
    out.append(progress_record(low))
    out.append("""
set_same : (index : ℕ) (s : Registers) → set_vector index (s.vector index) s ≡ s
unfolding set_vector
set_same index s = grind

mask_same : (index : ℕ) (s : Registers) → set_mask index (s.mask index) s ≡ s
unfolding set_mask
mask_same index s = grind
""")
    out.append(FRAME)
    for n, step in enumerate(low.steps):
        out.append(hold(n, step))
    out.append(emit_rests(low))
    done_ops: set[int] = set()
    for step in low.steps:
        if not step.get("remat") and step["piece"] not in done_ops:
            done_ops.add(step["piece"])
            out.append(op_lemma(pieces, step["piece"]))
    for n, step in enumerate(low.steps):
        out.append(piece_lemma(n, step, pieces))
    out.append(emit_chunks(plan))
    out.append(batch_blocks(low, plan, used))
    out.append(asm_by_hand(low, used))
    text = "\n".join(out) + "\n"
    if any(p["kind"] == "arith" and p["op"] == "mul" for p in pieces):
        text = text.replace("from RattleIntegers.Proofs.Modulo use modulo-lt", "from RattleIntegers.Proofs.Modulo use modulo-lt, modulo-mul", 1)
        text = text.replace("◌+ℤ◌, ◌-ℤ◌, ⊤", "◌+ℤ◌, ◌-ℤ◌, ◌*ℤ◌, ⊤", 1)
    elif "*ℤ" in text:
        # Pruning can drop every machine multiplication while the specification's lemmas keep one.
        text = text.replace("◌+ℤ◌, ◌-ℤ◌, ⊤", "◌+ℤ◌, ◌-ℤ◌, ◌*ℤ◌, ⊤", 1)
    extra = low.pruned.modulo_names() if hasattr(low.pruned, "modulo_names") else []
    if extra:
        line = next(l for l in text.split("\n") if l.startswith("from RattleIntegers.Proofs.Modulo use "))
        names = line[len("from RattleIntegers.Proofs.Modulo use "):].split(", ")
        text = text.replace(line, "from RattleIntegers.Proofs.Modulo use " + ", ".join(dict.fromkeys(names + extra)), 1)
    return text


def emit(expr, out: Path) -> NullLower:
    global NCOL
    NCOL = max(4, columns_of(expr))
    gen.NCOL = NCOL
    import os
    wrong = PRUNE_WRONG or os.environ.get("NULLABLE_PRUNE_WRONG") == "1"
    pruned = NullPruned(expr, wrong) if PRUNE else NullPruned.identity(expr)
    global MCMP
    asked = MCMP
    try:
        try:
            low, root = NullLower.lower_expr(pruned.impl, allow_remat=True, fuse=False)
        except RuntimeError as e:
            # Resident validity masks can leave too few mask registers; then the kernel compares
            # filled columns, as without the flag.
            if not MCMP or "mask registers" not in str(e):
                raise
            MCMP = False
            low, root = NullLower.lower_expr(pruned.impl, allow_remat=True, fuse=False)
        return finish(expr, out, pruned, low, asked)
    finally:
        MCMP = asked


def finish(expr, out: Path, pruned, low, asked: bool) -> NullLower:
    low.pruned = pruned
    low.sval = pruned.sval
    low.impl = pruned.impl
    low.expr = expr
    global SHIFT
    SHIFT = 1024 if low.frame_slot else 0
    low.spec_order, low.spec_index = gen.dag_nodes(expr)
    low.vec_load_piece = {}
    for n, p in enumerate(low.pieces, 1):
        if p["kind"] == "load":
            low.vec_load_piece[p["col"]] = n
    out.mkdir(parents=True, exist_ok=True)
    (out / "main.rt").write_text(emit_main_rt(expr, low))
    (out / "specs.antt").write_text(emit_specs(expr, low))
    (out / "invariants.antt").write_text(emit_invariants())
    (out / "proofs.antt").write_text(emit_proofs(expr, low))
    print(
        f"emitted nullable pruned={pruned.count} steps={len(low.steps)} pieces={len(low.pieces)} consts={len(low.consts)} "
        f"reloaded={len(low.remat_piece)} null_cols={low.null_cols} chunks={(len(low.steps) + CHUNK - 1) // CHUNK}"
        + (f" masked_compare={'on' if MCMP else 'fallback'}" if asked else "")
    )
    return low


# ---------------------------------------------------------------- pruning under nulls


PRUNE = True
# Fold (x ± A) ± B into x + K.
FOLD = True
# The forced-wrong-decision control (or NULLABLE_PRUNE_WRONG=1): treat the first undecided condition
# as decided false. The theorem has to reject the kernel.
PRUNE_WRONG = False
# The forced-wrong-leaf control (or NULLABLE_LEAF_WRONG=1): the first condition that pruning reduces
# to a leaf under arithmetic is replaced by a different leaf (the constant plus one, or the next
# column). The kernel then computes something else, and the leaf bridge must not prove.
LEAF_WRONG = False


class NullPruned:
    """Conditions decided by the enclosing ones, removed soundly under nulls, with bridge lemmas.

    A condition on column k is `b_k && P`. Whenever b_k holds, every enclosing fact about column k
    holds, from taken and else sides alike, and when b_k fails the condition is false. So the facts
    a lemma assumes are guarded: `b_k ≡ true → bound`, and `b_k ≡ true` once a taken side has
    shown it. A condition the facts decide false becomes its else branch. One they decide true
    becomes its taken branch if b_k is known, and otherwise the bare test b_k (["valid", k]).
    Each change has two lemmas: the value (`br_n`) and the validity (`vbr_n`) of the specification
    node equal those of the implementation node under the facts.
    """

    def __init__(self, expr, wrong: bool = False) -> None:
        self.spec = expr
        self.memo: dict = {}
        self.count = 0
        self.wrong = wrong
        self.forced = False
        self.leaf_wrong = LEAF_WRONG or os.environ.get("NULLABLE_LEAF_WRONG") == "1"
        self.leaf_of: dict[int, list] = {}
        self.sval = Validity(expr)
        self.impl, self.root_lemma = self.walk(expr, ((None,) * (2 * NCOL), (False,) * NCOL))
        self.ival = Validity(self.impl)
        self.spec_order, self.spec_index = gen.dag_nodes(expr)
        self.impl_order, _ = gen.dag_nodes(self.impl)
        self.names: dict[int, str] = {}
        self.vnames: dict[int, str] = {}
        self.new_nodes: list = []
        k = 0
        for node in self.impl_order:
            if id(node) in self.spec_index:
                i = self.spec_index[id(node)]
                self.names[id(node)] = f"e_{i}"
                self.vnames[id(node)] = f"ve_{i}"
            else:
                k += 1
                self.names[id(node)] = f"p_{k}"
                self.vnames[id(node)] = f"pv_{k}"
                self.new_nodes.append(node)
        # A lemma can still name a spec node that the forced-wrong-leaf control took out of the impl.
        for node in self.spec_order:
            self.names.setdefault(id(node), f"e_{self.spec_index[id(node)]}")
            self.vnames.setdefault(id(node), f"ve_{self.spec_index[id(node)]}")

    @staticmethod
    def refine(bounds, col, kind, value):
        b = list(bounds)
        slot = 2 * col + (0 if kind == "lo" else 1)
        old = b[slot]
        if old is None or (kind == "lo" and value > old) or (kind == "hi" and value < old):
            b[slot] = value
            return tuple(b), True
        return tuple(b), False

    @classmethod
    def identity(cls, expr):
        self = cls.__new__(cls)
        self.spec = expr
        self.memo = {}
        self.count = 0
        self.wrong = False
        self.forced = False
        self.leaf_wrong = False
        self.leaf_of = {}
        self.sval = Validity(expr)
        self.impl, self.root_lemma = expr, None
        self.ival = self.sval
        self.spec_order, self.spec_index = gen.dag_nodes(expr)
        self.impl_order = self.spec_order
        self.names = {id(n): f"e_{self.spec_index[id(n)]}" for n in self.spec_order}
        self.vnames = {id(n): f"ve_{self.spec_index[id(n)]}" for n in self.spec_order}
        self.new_nodes = []
        return self

    def walk(self, node, state):
        key = (id(node), state)
        if key in self.memo:
            return self.memo[key]
        bounds, known = state
        kind = node[0]
        result = (node, None)
        if kind == "if":
            op, col, imm = node[1]
            lo, hi = bounds[2 * col], bounds[2 * col + 1]
            if op == "gt":
                yes, no = ("lo", imm + 1), ("hi", imm)
                always, never = lo is not None and lo > imm, hi is not None and hi <= imm
            else:
                yes, no = ("hi", imm - 1), ("lo", imm)
                always, never = hi is not None and hi < imm, lo is not None and lo >= imm
            by, ty = self.refine(bounds, col, *yes)
            bn, tn = self.refine(bounds, col, *no)
            kv = known[:col] + (True,) + known[col + 1:]
            if self.wrong and not self.forced and not (always or never):
                self.forced = True
                never = True
            if never:
                impl, lemma = self.walk(node[3], state)
                result = (impl, ("never", node, state, lemma))
            elif always and known[col]:
                impl, lemma = self.walk(node[2], state)
                result = (impl, ("taken", node, state, lemma))
            else:
                iy, ly = self.walk(node[2], (by, kv))
                ino, ln = self.walk(node[3], (bn, known))
                if always:
                    impl = ["if", ["valid", col], iy, ino]
                    result = (impl, ("valid", node, state, (by, kv), (bn, known), ty, tn, ly, ln))
                elif iy is node[2] and ino is node[3]:
                    result = (node, None)
                else:
                    impl = ["if", node[1], iy, ino]
                    result = (impl, ("split", node, state, (by, kv), (bn, known), ty, tn, ly, ln))
        elif kind in gen.ARITH and FOLD and self.foldable(node):
            inner, b = node[1], node[2][1]
            a = inner[2][1]
            k = (a if inner[0] == "add" else -a) + (b if kind == "add" else -b)
            ix, lx = self.walk(inner[1], state)
            result = (["add", ix, ["const", k]], ("fold", node, state, lx))
        elif kind in gen.ARITH:
            il, ll = self.walk(node[1], state)
            ir, lr = self.walk(node[2], state)
            if self.leaf_wrong and not self.forced:
                kids = [il, ir]
                for i, spec_child in enumerate((node[1], node[2])):
                    leaf = kids[i]
                    if leaf[0] in ("col", "const") and spec_child[0] not in ("col", "const"):
                        if leaf[0] == "const":
                            wrong = ["const", leaf[1] + 1 if leaf[1] < 2 ** 31 - 1 else leaf[1] - 1]
                        else:
                            wrong = ["col", (leaf[1] + 1) % NCOL]
                        self.leaf_of[id(wrong)] = leaf
                        kids[i] = wrong
                        self.forced = True
                        break
                il, ir = kids
            if il is not node[1] or ir is not node[2]:
                result = ([kind, il, ir], ("arith", node, state, ll, lr))
        if result[1] is not None:
            self.count += 1
            result = (result[0], (f"{self.count}",) + result[1])
        self.memo[key] = result
        return result

    @staticmethod
    def foldable(node) -> bool:
        """(x ± A) ± B, with x not a constant and A ± B within INT32, so that it is x + K exactly."""
        if node[0] not in ("add", "sub") or node[2][0] != "const":
            return False
        inner = node[1]
        if inner[0] not in ("add", "sub") or inner[2][0] != "const" or inner[1][0] == "const":
            return False
        a, b = inner[2][1], node[2][1]
        k = (a if inner[0] == "add" else -a) + (b if node[0] == "add" else -b)
        return -2 ** 31 <= k < 2 ** 31

    # ------------------------------------------------------------ text

    @staticmethod
    def facts(state):
        bounds, known = state
        out = []
        for col in range(NCOL):
            if known[col]:
                out.append((col, "v", None))
            if bounds[2 * col] is not None:
                out.append((col, "lo", bounds[2 * col]))
            if bounds[2 * col + 1] is not None:
                out.append((col, "hi", bounds[2 * col + 1]))
        return out

    @staticmethod
    def fact_type(col, kind, value) -> str:
        if kind == "v":
            return f"b{col} ≡ true"
        if kind == "lo":
            return f"((b{col} ≡ true) → ((ltb_ℤ c{col} {z(value)}) ≡ false))"
        return f"((b{col} ≡ true) → ((ltb_ℤ {z(value)} c{col}) ≡ false))"

    def args(self, state, given) -> str:
        return " ".join([SARGS()] + [given[(c, k)] for c, k, _ in self.facts(state)])

    def term(self, lemma, state, given, v=False) -> str:
        if lemma is None:
            return "refl"
        return f"({'vbr' if v else 'br'}_{lemma[0]} {self.args(state, given)})"

    def spec_v(self, node) -> str:
        return "true" if self.sval.memo[id(node)] is None else f"(ve_{self.spec_index[id(node)]} {SARGS()})"

    def impl_v(self, node) -> str:
        memo = self.ival.memo if id(node) in self.ival.memo else self.sval.memo
        return "true" if memo[id(node)] is None else f"({self.vnames[id(node)]} {SARGS()})"

    def applied(self, col, given, hb) -> str:
        return ", ".join(f"{given[(c, k)]} {hb}" for c, k, _ in self.facts(self.cur_state) if c == col and k != "v")

    def emit(self) -> str:
        if self.root_lemma is None:
            return ""
        self.inner_used: set = set()
        text = self.emit_lemmas()
        return self.inner_text() + text

    def inner_text(self) -> str:
        if not self.inner_used:
            return ""
        out = [
            "wrap_mod : (b : ℤ) → modulo (wrapped 32 b) (2 ^ 32) ≡ modulo b (2 ^ 32)",
            "unfolding wrapped",
            "wrap_mod b = grind (modulo-lt (2 ^ 32) (grind) b)",
            "",
        ]
        for op, side in sorted(self.inner_used):
            o = gen.Z_OP[op]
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
        return sorted({f"modulo-{op}" for op, _ in getattr(self, "inner_used", ())})

    def emit_lemmas(self) -> str:
        done: set = set()
        out: list[str] = []

        def visit(lemma) -> None:
            if lemma is None or lemma[0] in done:
                return
            done.add(lemma[0])
            name, tag, node, state = lemma[0], lemma[1], lemma[2], lemma[3]
            for sub in lemma[4:]:
                if isinstance(sub, tuple) and sub and isinstance(sub[0], str):
                    visit(sub)
            self.cur_state = state
            facts = self.facts(state)
            given = {(c, k): f"f{c}{k}" for c, k, _ in facts}
            hyps = "".join(f"\n    → {self.fact_type(c, k, v)}" for c, k, v in facts)
            params = " ".join([SARGS()] + [given[(c, k)] for c, k, _ in facts])
            impl = self.memo[(id(node), state)][0]
            spec_e = f"e_{self.spec_index[id(node)]}"
            value_goal = f"{spec_e} {SARGS()} ≡ {self.names[id(impl)]} {SARGS()}"
            valid_goal = f"{self.spec_v(node)} ≡ {self.impl_v(impl)}"
            unfold_v = [spec_e] + ([self.names[id(impl)]] if self.names[id(impl)].startswith("p_") and tag in ("valid", "split", "arith", "fold") else [])
            vunfold = ([f"ve_{self.spec_index[id(node)]}"] if self.sval.memo[id(node)] is not None else [])
            if self.vnames[id(impl)].startswith("pv_") and self.ival.memo[id(impl)] is not None and tag in ("valid", "split", "arith", "fold"):
                vunfold.append(self.vnames[id(impl)])
            bodies = []
            if tag in ("never", "taken", "valid", "split"):
                op, col, imm = node[1]
                pred = pred_of(node[1])
                facts_k = self.applied(col, given, "hb")
                decide = f"grind only ({facts_k})" if facts_k else "grind"
            if tag == "never":
                d = (f"let d : {pred} ≡ false = elim (bool_cases b{col}) [ inl hb ↦ rw hb ({decide}) | inr hb ↦ rw hb refl ] in")
                sub = lemma[4]
                bodies = [f"{d}\n    rw d {self.term(sub, state, given)}", f"{d}\n    rw d {self.term(sub, state, given, True)}"]
            elif tag == "taken":
                fv = given[(col, "v")]
                facts_v = self.applied(col, given, fv)
                d = f"let d : {pred} ≡ true = rw {fv} ({'grind only (' + facts_v + ')' if facts_v else 'grind'}) in"
                sub = lemma[4]
                bodies = [f"{d}\n    rw d {self.term(sub, state, given)}", f"{d}\n    rw d {self.term(sub, state, given, True)}"]
            elif tag in ("valid", "split"):
                _, _, _, _, sy, sn, ty, tn, ly, ln = lemma
                yes = ("lo", imm + 1) if op == "gt" else ("hi", imm - 1)
                no = ("hi", imm) if op == "gt" else ("lo", imm)
                gy, gn = dict(given), dict(given)
                prey = f"let v : b{col} ≡ true = grind only (h) in "
                gy[(col, "v")] = "v"
                if ty:
                    gy[(col, yes[0])] = "gy"
                    prey += f"let gy : {self.fact_type(col, yes[0], yes[1])} = λ _. grind only (h) in "
                pren = ""
                if tn:
                    gn[(col, no[0])] = "gn"
                    pren = f"let gn : {self.fact_type(col, no[0], no[1])} = λ hb. grind only (h, hb) in "
                for v in (False, True):
                    cy = self.term(ly, sy, gy, v)
                    cn = self.term(ln, sn, gn, v)
                    if tag == "split":
                        bodies.append(
                            f"elim (bool_cases {pred}) [\n"
                            f"      inl h ↦ rw h ({prey}{cy})\n"
                            f"    | inr h ↦ rw h ({pren}{cn})\n"
                            "    ]")
                    else:
                        d = f"let d : {pred} ≡ b{col} = elim (bool_cases b{col}) [ inl hb ↦ rw hb ({decide}) | inr hb ↦ rw hb refl ] in"
                        bodies.append(
                            f"{d}\n    rw d (cond_cong b{col} _ _ _ _\n"
                            f"      (λ hb. let h : {pred} ≡ true = d ∙ hb in {prey}{cy})\n"
                            f"      (λ hb. let h : {pred} ≡ false = d ∙ hb in {pren}{cn}))")
            elif tag == "fold":
                inner = node[1]
                x = inner[1]
                lx = lemma[4]
                ix = impl[1]
                if ix[0] in ("col", "const") and x[0] not in ("col", "const"):
                    raise SystemExit("a condition decided to a leaf under a folded chain is not supported")
                xi = f"c{x[1]}" if x[0] == "col" else f"({self.names[id(ix)]} {SARGS()})"
                ai, bi, ki = z(inner[2][1]), z(node[2][1]), z(impl[2][1])
                unfold_v.append(f"e_{self.spec_index[id(inner)]}")
                self.inner_used.add((node[0], "l"))
                inner_term = f"({xi} {gen.Z_OP[inner[0]]} {ai})"
                rws = [f"inner_{node[0]}_l {inner_term} {bi}"]
                if lx is not None:
                    rws.insert(0, self.term(lx, state, given))
                ring = f"let r : ({inner_term} {gen.Z_OP[node[0]]} {bi}) ≡ ({xi} +ℤ {ki}) = grind in"
                bodies = [f"{ring}\n    rw ({', '.join(rws)}) (ap (λ t. wrapped 32 t) r)"]
                vparts = [self.term(lx, state, given, True)] if lx is not None else []
                if self.sval.memo[id(node)] is not None:
                    vunfold.append(f"ve_{self.spec_index[id(inner)]}")
                bodies.append(f"rw ({', '.join(vparts)}) (grind)" if vparts else "grind")
            else:
                _, _, _, _, ll, lr = lemma
                # A shared child used on both sides is rewritten once.
                raws = list(dict.fromkeys(self.term(x, state, given) for x in (ll, lr) if x is not None))
                # A child that is always valid does not appear in the parent's validity; its vbr_ is
                # `true ≡ true` and has nothing to rewrite.
                vraws = list(dict.fromkeys(self.term(x, state, given, True) for c, x in zip((node[1], node[2]), (ll, lr))
                                           if x is not None and self.sval.memo[id(c)] is not None))
                # A child that a decided condition reduced to a leaf is wrapped in the specification
                # (its e_ unfolds to `wrapped 32 c` or `wrapped 32 k`) but raw in the implementation,
                # as in emit_case_batch.Pruned. Its validity is the leaf's, b_k or true, which the
                # child's vbr_ already rewrites to.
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
                        shown = self.leaf_of.get(id(impl_child), impl_child)
                        cur.append(f"(wrapped 32 {text})")
                        unfold_v.append(f"e_{self.spec_index[id(shown)]}")
                    else:
                        cur.append(f"({self.names[id(impl_child)]} {SARGS()})")
                if folded[0]:
                    raws.append(f"inner_{op}_l {raw[0]} {cur[1]}")
                    self.inner_used.add((op, "l"))
                    cur[0] = raw[0]
                if folded[1]:
                    raws.append(f"inner_{op}_r {cur[0]} {raw[1]}")
                    self.inner_used.add((op, "r"))
                vclose = "grind (and_true, cond_same)"
                bodies = [f"rw ({', '.join(raws)}) refl", f"rw ({', '.join(vraws)}) ({vclose})" if vraws else vclose]
            out.append(f"br_{name} : {sbinders()}{hyps}\n    → {value_goal}")
            out.append("unfolding " + " ".join(dict.fromkeys(unfold_v)))
            out.append(f"br_{name} {params} =\n    {bodies[0]}")
            out.append("")
            out.append(f"vbr_{name} : {sbinders()}{hyps}\n    → {valid_goal}")
            if vunfold:
                out.append("unfolding " + " ".join(dict.fromkeys(vunfold)))
            out.append(f"vbr_{name} {params} =\n    {bodies[1] if self.sval.memo[id(node)] is not None else 'refl'}")
            out.append("")

        visit(self.root_lemma)
        return "\n".join(out)

    def definitions(self) -> str:
        lines = []
        for node in self.new_nodes:
            lines.append(f"unfoldable {self.names[id(node)]} : {sfun('ℤ')}")
            lines.append(f"{self.names[id(node)]} {SARGS()} = {self.value_body(node)}")
            lines.append("")
            if self.ival.memo[id(node)] is not None:
                lines.append(f"unfoldable {self.vnames[id(node)]} : {sfun('Bool')}")
                lines.append(f"{self.vnames[id(node)]} {SARGS()} = {self.valid_body(node)}")
                lines.append("")
        return "\n".join(lines)

    def cond_text(self, c) -> str:
        return f"b{c[1]}" if c[0] == "valid" else pred_of(c)

    def value_body(self, node) -> str:
        def val(n):
            if n[0] == "col":
                return f"c{n[1]}"
            if n[0] == "const":
                return z(n[1])
            return f"({self.names[id(n)]} {SARGS()})"

        if node[0] == "const":
            return f"(wrapped 32 {z(node[1])})"
        if node[0] == "col":
            return f"(wrapped 32 c{node[1]})"
        if node[0] in gen.ARITH:
            return gen.wrap_op(node[0], val(node[1]), val(node[2]))
        return f"(cond {self.cond_text(node[1])} ({self.names[id(node[2])]} {SARGS()}) ({self.names[id(node[3])]} {SARGS()}))"

    def valid_body(self, node) -> str:
        def ref(n):
            return None if self.ival.memo[id(n)] is None else f"({self.vnames[id(n)]} {SARGS()})"

        if node[0] == "col":
            return f"b{node[1]}"
        if node[0] in gen.ARITH:
            a, b = ref(node[1]), ref(node[2])
            return a if b is None else b if a is None else f"({a} && {b})"
        return f"(cond {self.cond_text(node[1])} {ref(node[2]) or 'true'} {ref(node[3]) or 'true'})"
