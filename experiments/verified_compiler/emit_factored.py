#!/usr/bin/env python3
"""Emit a labeled CASE kernel whose proof rewrites one instruction at a time.

Each chunk proves five instructions from an arbitrary entry state. It assumes
only the general registers the loop needs and the vector and mask registers
that are live at its entry, and it hands the same kind of facts to the next
chunk. No chunk's states mention an earlier chunk.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import emit_case_batch as gen
from widen import drop_unused, widen

REG = "RattleAssembly.Mnemonics.Registers"
VEC = "RattleAssembly.Mnemonics.Vectors"
AVX = "RattleAssembly.Mnemonics.Avx512"
GENR = "RattleAssembly.Mnemonics.General"
PLACE = "RattleAssembly.Mnemonics.Places"
MACH = "RattleAssembly.Machine"
CHUNK = 5
FUSE = False
HAS = {0: "now.has_c0", 1: "now.has_c1", **{k: f"now.has_c{k}s" for k in range(2, 64)}}
JOB = """(job (assembly.case_batch-body {𝓁}).code
        (passed
          (unique_slice (signed size32) out
            ∷ shared_slice (signed size32) c0
            ∷ shared_slice (signed size32) c1
            ∷ shared_slice (signed size32) c2
            ∷ shared_slice (signed size32) c3
            ∷ [])
          (answer, tt))
        none entry)"""


class Track(gen.Lower):
    def __init__(self, resident: set[int] | None = None, allow_remat: bool = False) -> None:
        super().__init__(resident=resident, allow_remat=allow_remat)
        self.steps: list[dict] = []

    def bind(self, key, reg, fields, table) -> None:
        super().bind(key, reg, fields, table)
        insn = self.insns[-1]
        at = len(self.insns)
        if self.steps and self.steps[-1].get("at") == at:
            return
        kind = "mask" if insn.startswith("vpcmpgtd") else "vec"
        self.steps.append({"insn": insn, "kind": kind, "reg": reg, "piece": table[reg], "off": "i", "at": at})

    def on_remat(self, reg: int, piece: int) -> None:
        # A reloaded constant does not depend on the row offset, so its
        # register is named with offset 0, as the resident constants are.
        self.steps.append({
            "insn": self.insns[-1],
            "pre": self.insns[-2],
            "kind": "vec",
            "reg": reg,
            "piece": piece,
            "off": "0",
            "remat": True,
        })


def step_insns(step: dict) -> list[str]:
    return [step["pre"], step["insn"]] if step.get("remat") else [step["insn"]]


def qualify(insn: str) -> str:
    parts = insn.replace("(", " ").replace(")", " ").replace(",", " ").split()
    op = parts[0]
    if op in ("vpaddd", "vpsubd", "vpmulld", "vpmaxsd", "vpminsd", "vpcmpgtd", "vmovdqu32", "vpbroadcastd"):
        head = f"{VEC}.{op}"
    elif op in ("vpblendmd", "vpaddd_masked", "vpsubd_masked"):
        head = f"{AVX}.{op}"
    elif op in ("mov", "jmp"):
        head = f"{GENR}.{op}"
    elif op == "label":
        return f"{MACH}.label {parts[1]}"
    elif op == "ret":
        return f"{MACH}.ret"
    elif op == "vzeroupper":
        return "RattleAssembly.Notation.vzeroupper"
    else:
        raise ValueError(insn)
    if op == "vmovdqu32" and "indexed" in insn:
        if insn.strip().startswith("vmovdqu32 (indexed"):
            reg = insn.split()[-1]
            args = [f"({PLACE}.indexed {REG}.rdi {REG}.rax 4 0)", f"{REG}.{reg}"]
        else:
            reg = parts[1]
            args = [f"{REG}.{reg}", f"({PLACE}.indexed {REG}.{parts[3]} {REG}.{parts[4]} 4 0)"]
    elif op == "mov" and parts[2] == "imm":
        args = [f"{REG}.{parts[1]}", f"({PLACE}.imm {parts[3]})"]
    elif op == "mov":
        args = [f"{REG}.{parts[1]}", f"{REG}.{parts[2]}"]
    elif op == "jmp":
        args = [parts[1]]
    else:
        args = [f"{REG}.{p}" for p in parts[1:]]
    return head + " " + " ".join(args)


def labeled_main(expr, low: Track) -> str:
    main = gen.emit_main(expr, low)
    lines = []
    step_i = 0
    in_tile = False
    for line in main.splitlines():
        lines.append(line)
        stripped = line.strip()
        if stripped.startswith("vmovdqu32 zmm") and stripped.endswith(","):
            in_tile = True
            continue
        if in_tile and stripped.startswith("vmovdqu32 (indexed"):
            in_tile = False
            continue
        if in_tile and stripped and not stripped.startswith(("vmovdqu32", "mov r9d", "mov r9 (at")):
            lines.append(f"            label cut{step_i},")
            step_i += 1
    if step_i != len(low.steps):
        raise SystemExit(f"label count {step_i} != steps {len(low.steps)}")
    text = "\n".join(lines) + "\n"
    names = ", ".join(f"cut{i}" for i in range(step_i))
    return text.replace(
        "ghost { from Rattle.kernel.specs use blocks, finish };",
        "ghost { from Rattle.kernel.specs use blocks, finish, " + names + " };",
    )


def labeled_specs(expr, steps: int) -> str:
    specs = gen.emit_specs(expr)
    decls = "".join(f"abbrev pub cut{i} : ℕ\ncut{i} = {i + 2}\n" for i in range(steps))
    return specs.replace(
        "abbrev pub finish : ℕ\nfinish = 1\n",
        decls + "\nabbrev pub finish : ℕ\nfinish = 1\n",
    )


def off_of(pieces, piece: int) -> str:
    return "0" if pieces[piece - 1]["kind"] == "const" else "off"


def piece_lemma(n: int, step: dict, pieces: list[dict]) -> str:
    if step.get("remat"):
        return ""
    info = pieces[step["piece"] - 1]
    if info["kind"] == "arith":
        op = gen.LANE_OP[info["op"]]
        a, b = info["a"], info["b"]
        return f"""
piece_{n} :
    (c0 c1 c2 c3 : List ℤ) (off : ℕ) (left right : ℕ)
    → left ≡ m_{a} c0 c1 c2 c3 {off_of(pieces, a)}
    → right ≡ m_{b} c0 c1 c2 c3 {off_of(pieces, b)}
    → joined size32 (lane_count bits512 size32) (λ k. on_integers {op} size32 (machine_lane size32 k left) (machine_lane size32 k right))
      ≡ m_{step['piece']} c0 c1 c2 c3 off
piece_{n} c0 c1 c2 c3 off left right same_left same_right =
    rw (same_left, same_right, op_m_{step['piece']} c0 c1 c2 c3 off) refl
"""
    if info["kind"] == "cmp":
        left, right = info["left"], info["right"]
        return f"""
piece_{n} :
    (c0 c1 c2 c3 : List ℤ) (off : ℕ) (left right : ℕ)
    → left ≡ m_{left} c0 c1 c2 c3 {off_of(pieces, left)}
    → right ≡ m_{right} c0 c1 c2 c3 {off_of(pieces, right)}
    → with_bits (lane_count bits512 size32) (λ k. is_in_order after true size32 (machine_lane size32 k left) (machine_lane size32 k right))
      ≡ m_{step['piece']} c0 c1 c2 c3 off
unfolding mask_m_{step['piece']} is_in_order precedes
piece_{n} c0 c1 c2 c3 off left right same_left same_right =
    rw (same_left, same_right, mask_m_{step['piece']} c0 c1 c2 c3 off) refl
"""
    if info["kind"] == "blend":
        return f"""
piece_{n} :
    (c0 c1 c2 c3 : List ℤ) (off : ℕ) (mask setv clear : ℕ)
    → mask ≡ m_{info['mask']} c0 c1 c2 c3 off
    → setv ≡ m_{info['setv']} c0 c1 c2 c3 {off_of(pieces, info['setv'])}
    → clear ≡ m_{info['clear']} c0 c1 c2 c3 {off_of(pieces, info['clear'])}
    → joined size32 (lane_count bits512 size32) (λ k. cond (has_bit mask k) (machine_lane size32 k setv) (machine_lane size32 k clear))
      ≡ m_{step['piece']} c0 c1 c2 c3 off
piece_{n} c0 c1 c2 c3 off mask setv clear same_mask same_set same_clear =
    rw (same_mask, same_set, same_clear, op_m_{step['piece']} c0 c1 c2 c3 off) refl
"""
    if info["kind"] == "madd":
        op = "sum" if info["op"] == "add" else "difference"
        return f"""
piece_{n} :
    (c0 c1 c2 c3 : List ℤ) (off : ℕ) (mask a b clear : ℕ)
    → mask ≡ m_{info['mask']} c0 c1 c2 c3 off
    → a ≡ m_{info['a']} c0 c1 c2 c3 {off_of(pieces, info['a'])}
    → b ≡ m_{info['b']} c0 c1 c2 c3 {off_of(pieces, info['b'])}
    → clear ≡ m_{info['clear']} c0 c1 c2 c3 {off_of(pieces, info['clear'])}
    → joined size32 (lane_count bits512 size32) (λ k. cond (has_bit mask k) (on_integers {op} size32 (machine_lane size32 k a) (machine_lane size32 k b)) (machine_lane size32 k clear))
      ≡ m_{step['piece']} c0 c1 c2 c3 off
piece_{n} c0 c1 c2 c3 off mask a b clear same_mask same_a same_b same_clear =
    rw (same_mask, same_a, same_b, same_clear, op_m_{step['piece']} c0 c1 c2 c3 off) refl
"""
    raise ValueError(info)


def operand_proof(pieces, piece: int, nconst: int) -> tuple[str, bool]:
    info = pieces[piece - 1]
    if info["kind"] == "const" and piece <= nconst:
        return f"z{piece - 1}", True
    if info["kind"] == "load":
        col = info["col"]
        return (
            f"(rw (same_loaded i (c {col + 1}) c{col} {HAS[col]}, load_m_{piece} c0 c1 c2 c3 i) refl)",
            False,
        )
    return "refl", False


def piece_call(n: int, step: dict, pieces, nconst: int) -> str:
    if step.get("remat"):
        return f"(unfold m_{step['piece']} joined in refl)"
    info = pieces[step["piece"] - 1]
    if info["kind"] in ("arith", "cmp"):
        operands = (info["a"], info["b"]) if info["kind"] == "arith" else (info["left"], info["right"])
        holes = "_ _"
    else:
        operands = (info["mask"], info["setv"], info["clear"])
        holes = "_ _ _"
    proofs = []
    used_const = False
    for piece in operands:
        text, is_const = operand_proof(pieces, piece, nconst)
        proofs.append(text)
        used_const = used_const or is_const
    call = f"(piece_{n} c0 c1 c2 c3 i {holes} " + " ".join(proofs) + ")"
    if used_const:
        if nconst == 1:
            call = f"(let z0 = now.constants in {call})"
        else:
            names = ", ".join(f"z{i}" for i in range(nconst))
            call = f"(let ({names}) = now.constants in {call})"
    return call


def helper(n: int, step: dict) -> str:
    setter = "set_vector" if step["kind"] == "vec" else "set_mask"
    field = "s.vector" if step["kind"] == "vec" else "s.mask"
    ident = "set_same" if step["kind"] == "vec" else "mask_same"
    piece = f"m_{step['piece']}"
    reg = step["reg"]
    return f"""
unfoldable hold_{n} {{𝓁}} :
    (entry : Entry)
    (out c0 c1 c2 c3 : List ℤ)
    (answer : List ℤ)
    (rest : List Instruction)
    (s : Registers)
    (c : Contents)
    (off : ℕ)
    (same : {field} {reg} ≡ {piece} c0 c1 c2 c3 off)
    → Block {JOB} rest ({setter} {reg} ({piece} c0 c1 c2 c3 off) s) c
    → Block {JOB} rest s c
hold_{n} entry out c0 c1 c2 c3 answer rest s c off same later =
    subst
      (λ r. Block {JOB} rest r c)
      ({ident} {reg} s)
      (subst
        (λ v. Block {JOB} rest ({setter} {reg} v s) c)
        (sym same)
        later)
"""


def emit_rests(low: Track) -> str:
    tail = [low.insns[-1], "mov rax rcx", "jmp blocks", "label finish", "vzeroupper", "ret"]
    lines = []
    for n in range(len(low.steps) - 1, -1, -1):
        if n == len(low.steps) - 1:
            body = "(" + " ∷ ".join(qualify(x) for x in tail) + " ∷ [])"
        else:
            nxt = " ∷ ".join(qualify(x) for x in step_insns(low.steps[n + 1]))
            body = nxt + f" ∷ {MACH}.label cut{n + 1} ∷ rest_{n + 1}"
        lines.append(f"abbrev rest_{n} : List Instruction")
        lines.append(f"rest_{n} = {body}")
        lines.append("")
    first = " ∷ ".join(qualify(x) for x in step_insns(low.steps[0]))
    lines.append("abbrev rest_m1 : List Instruction")
    lines.append(f"rest_m1 = {first} ∷ {MACH}.label cut0 ∷ rest_0")
    lines.append("")
    return "\n".join(lines)


def reg_of(name: str) -> tuple[str, int]:
    if name.startswith("zmm"):
        return ("vector", int(name[3:]))
    if name.startswith("k"):
        return ("mask", int(name[1:]))
    raise ValueError(name)


def step_reads(step: dict) -> list[tuple[str, int]]:
    # Operands in the order the step's piece lemma takes them.
    if step.get("remat"):
        return []
    insn = step["insn"].split()
    op = insn[0]
    if op in ("vpaddd", "vpsubd", "vpmulld", "vpmaxsd", "vpminsd", "vpcmpgtd"):
        return [reg_of(insn[2]), reg_of(insn[3])]
    if op == "vpblendmd":
        return [reg_of(insn[2]), reg_of(insn[4]), reg_of(insn[3])]
    if op in ("vpaddd_masked", "vpsubd_masked"):
        return [reg_of(insn[2]), reg_of(insn[3]), reg_of(insn[4]), reg_of(insn[1])]
    raise ValueError(step["insn"])


def step_write(step: dict) -> tuple[str, int]:
    return ("vector" if step["kind"] == "vec" else "mask", step["reg"])


def fact_name(reg: tuple[str, int]) -> str:
    return f"f_{reg[0][0]}{reg[1]}"


class Plan:
    """Chunks, and the registers each chunk boundary must describe."""

    def __init__(self, low: Track) -> None:
        self.low = low
        steps = low.steps
        self.ranges = [(s, min(s + CHUNK, len(steps)) - 1) for s in range(0, len(steps), CHUNK)]
        root_reg = int(low.insns[-1].split()[-1][3:])
        self.root_reg = root_reg
        resident = {("vector", i) for i in range(len(low.consts))}
        # Values each register holds at each boundary, as (piece, offset).
        value: dict[tuple[str, int], tuple[int, str]] = {}
        for i in range(len(low.consts)):
            value[("vector", i)] = (i + 1, "0")
        for col in range(gen.NCOL):
            reg = low.load_base + col
            value[("vector", reg)] = (len(low.consts) + col + 1, "i")
        self.values: list[dict] = []
        for start, end in self.ranges:
            self.values.append(dict(value))
            for n in range(start, end + 1):
                value[step_write(steps[n])] = (steps[n]["piece"], steps[n]["off"])
        self.values.append(dict(value))
        live: list[list] = [[] for _ in range(len(self.ranges) + 1)]
        final = [("vector", root_reg)] + sorted(resident - {("vector", root_reg)}, key=lambda r: r[1])
        live[-1] = final
        for k in range(len(self.ranges) - 1, -1, -1):
            start, end = self.ranges[k]
            need: list = []
            written: set = set()
            for n in range(start, end + 1):
                for r in step_reads(steps[n]):
                    if r not in written and r not in need:
                        need.append(r)
                written.add(step_write(steps[n]))
            for r in live[k + 1]:
                if r not in written and r not in need:
                    need.append(r)
            live[k] = need
        self.live = live

    def fact_type(self, k: int, state: str, reg: tuple[str, int]) -> str:
        piece, off = self.values[k][reg]
        return f"{state}.{reg[0]} {reg[1]} ≡ m_{piece} c0 c1 c2 c3 {off}"


FRAME = """
record Frame (base : Registers) (next : ℕ) (u : Registers) : Type 0 where
  rdi : u.general rdi ≡ base.general rdi
  rsi : u.general rsi ≡ base.general rsi
  rdx : u.general rdx ≡ base.general rdx
  r8 : u.general r8 ≡ base.general r8
  r10 : u.general r10 ≡ base.general r10
  r11 : u.general r11 ≡ base.general r11
  rax : u.general rax ≡ base.general rax
  rcx : u.general rcx ≡ next
  kept : saved u ≡ saved base
"""

FRAME_FIELDS = ("rdi", "rsi", "rdx", "r8", "r10", "r11", "rax", "rcx", "kept")


def frame_copy(name: str) -> str:
    return "(record { " + "; ".join(f"{f} = {name}.{f}" for f in FRAME_FIELDS) + " })"


def rest_before(n: int) -> str:
    return "rest_m1" if n == 0 else f"rest_{n - 1}"


def emit_chunks(plan: Plan) -> str:
    low = plan.low
    steps = low.steps
    blocks = []
    for k, (start, end) in enumerate(plan.ranges):
        hyps = [f"    → {plan.fact_type(k, 't', r)}" for r in plan.live[k]]
        nexts = [plan.fact_type(k + 1, "u", r) for r in plan.live[k + 1]]
        later_ty = "((u : Registers) → Frame base next u" + "".join(f" → {x}" for x in nexts) + f" → Block {JOB} rest_{end} u c)"
        names = " ".join(fact_name(r) for r in plan.live[k])
        written: set = set()
        body = []
        for n in range(start, end + 1):
            step = steps[n]
            if step.get("remat"):
                proof = f"(unfold m_{step['piece']} joined in refl)"
            else:
                info = low.pieces[step["piece"] - 1]
                holes = {"blend": "_ _ _", "madd": "_ _ _ _"}.get(info["kind"], "_ _")
                ops = ["refl" if r in written else fact_name(r) for r in step_reads(step)]
                proof = f"(piece_{n} c0 c1 c2 c3 i {holes} {' '.join(ops)})"
            body.append(f"    run (hold_{n} {{𝓁}} entry out c0 c1 c2 c3 answer rest_{n} _ _ {step['off']} {proof} (")
            written.add(step_write(step))
        passed = ["refl" if r in written else fact_name(r) for r in plan.live[k + 1]]
        close = ")" * (2 * (end - start + 1))
        body.append(f"    later _ {frame_copy('frame')} {' '.join(passed)}{close}")
        blocks.append(
            f"""
chunk_{k} {{𝓁}} :
    (entry : Entry)
    (out c0 c1 c2 c3 : List ℤ)
    (answer : List ℤ)
    (base : Registers) (next : ℕ) (t : Registers) (c : Contents) (i : ℕ)
    → Frame base next t
{chr(10).join(hyps)}
    → {later_ty}
    → Block {JOB} {rest_before(start)} t c
chunk_{k} entry out c0 c1 c2 c3 answer base next t c i frame {names} later =
{chr(10).join(body)}
"""
        )
    return "\n".join(blocks)


def entry_fact(plan: Plan, reg: tuple[str, int]) -> str:
    low = plan.low
    piece, _ = plan.values[0][reg]
    info = low.pieces[piece - 1]
    if info["kind"] == "const":
        return f"z{reg[1]}"
    if info["kind"] == "load":
        col = info["col"]
        return f"(rw (same_loaded i (c {col + 1}) c{col} {HAS[col]}, load_m_{piece} c0 c1 c2 c3 i) refl)"
    raise ValueError(reg)


def loop_calls(plan: Plan) -> str:
    low = plan.low
    nconst = len(low.consts)
    lines = []
    if nconst == 1:
        lines.append("                let z0 = now.constants in")
    elif nconst > 1:
        lines.append(f"                let ({', '.join(f'z{i}' for i in range(nconst))}) = now.constants in")
    frame0 = "(record { " + "; ".join(f"{f} = refl" for f in FRAME_FIELDS) + " })"
    first = " ".join(entry_fact(plan, r) for r in plan.live[0])
    lines.append(f"                chunk_0 {{𝓁}} entry out c0 c1 c2 c3 answer s _ _ _ i {frame0} {first}")
    for k in range(1, len(plan.ranges)):
        names = " ".join(fact_name(r) for r in plan.live[k])
        lines.append(f"                (λ u frame {names}. chunk_{k} {{𝓁}} entry out c0 c1 c2 c3 answer s _ u _ i frame {names}")
    names = " ".join(fact_name(r) for r in plan.live[-1])
    lines.append(f"                (λ u frame {names}.")
    return "\n".join(lines)


def patch_proofs(expr, low: Track, root: int, pruned=None) -> str:
    steps = len(low.steps)
    plan = Plan(low)
    proofs = gen.emit_proofs(expr, low, root, pruned)
    cuts = ", ".join(f"cut{i}" for i in range(steps))
    proofs = proofs.replace(
        "from Rattle.kernel.specs use case_batch_post, case_row, lane, blocks",
        "from Rattle.kernel.specs use case_batch_post, case_row, lane, blocks, finish, " + cuts,
    )
    proofs = proofs.replace(
        "from RattleAssembly.Proofs.Running use begin, within, run, From, Contents, Job",
        "from RattleAssembly.Proofs.Running use begin, within, run, From, Contents, Job, Block\n"
        "from RattleAssembly.Machine use Instruction\n"
        "from RattleAssembly.State use rcx",
    )
    helpers = ["""
set_same : (index : ℕ) (s : Registers) → set_vector index (s.vector index) s ≡ s
unfolding set_vector
set_same index s = grind

mask_same : (index : ℕ) (s : Registers) → set_mask index (s.mask index) s ≡ s
unfolding set_mask
mask_same index s = grind
""", FRAME]
    for n, step in enumerate(low.steps):
        helpers.append(helper(n, step))
    helpers.append(emit_rests(low))
    for n, step in enumerate(low.steps):
        helpers.append(piece_lemma(n, step, low.pieces))
    helpers.append(emit_chunks(plan))
    proofs = proofs.replace("by_batch_blocks {𝓁} :", "\n".join(helpers) + "\nby_batch_blocks {𝓁} :", 1)

    idx = proofs.find("              within 4 i")
    if idx < 0:
        raise SystemExit("tile proof missing")
    head, tail = proofs[:idx], proofs[idx:]
    old = "                within 0 i (grind (known.are_words, known.passes, now.registers, more)) ("
    if old not in tail:
        raise SystemExit("store site missing")
    frame_facts = ", ".join(f"frame.{f}" for f in FRAME_FIELDS if f != "kept")
    store = f"                within 0 i (grind (known.are_words, known.passes, now.registers, more, {frame_facts})) ("
    tail = tail.replace(old, loop_calls(plan) + "\n" + store, 1)

    marker = "                              let in_n : i + k < n = omega (hk, room) in\n"
    at = tail.find(marker)
    hit = tail.find("                                  hit_lane", at)
    if at < 0 or hit < 0:
        raise SystemExit("rewrite block missing")
    root_fact = fact_name(("vector", plan.root_reg))
    tail = (
        tail[: at + len(marker)]
        + f"                              let same_value : _ ≡ m_{root} c0 c1 c2 c3 i = {root_fact} in\n"
        + tail[hit:]
    )
    nconst = len(low.consts)
    if nconst == 0:
        consts = "now.constants"
    elif nconst == 1:
        consts = fact_name(("vector", 0))
    else:
        consts = "(" + ", ".join(fact_name(("vector", i)) for i in range(nconst)) + ")"
    swaps = [
        ("                      kept = now.kept;", "                      kept = frame.kept ∙ now.kept;"),
        ("                      registers = grind (now.registers, more, same_len, known.are_words);",
         f"                      registers = grind (now.registers, more, same_len, known.are_words, {frame_facts});"),
        ("                      has_c2 = now.has_c2;", "                      has_c2 = frame.r10 ∙ now.has_c2;"),
        ("                      has_c3 = now.has_c3;", "                      has_c3 = frame.r11 ∙ now.has_c3;"),
        ("                      constants = now.constants;", f"                      constants = {consts};"),
    ]
    for a, b in swaps:
        if a not in tail:
            raise SystemExit("tail line missing: " + a.strip())
        tail = tail.replace(a, b, 1)
    lines = tail.splitlines()
    for i, line in enumerate(lines):
        if "∙ ap (λ xs. bits_at xs j) answer_is" in line and "fresh_lane" not in line:
            indent = line[: len(line) - len(line.lstrip())]
            lines[i] = indent + "∙ ap (λ xs. bits_at xs j) answer_is"
            break
    else:
        raise SystemExit("answer line missing")
    tail = "\n".join(lines) + ("\n" if tail.endswith("\n") else "")
    closer = None
    for line in tail.splitlines():
        if line.strip().startswith("}") and line.strip().endswith(")"):
            closer = line
            break
    if closer is None:
        raise SystemExit("closer missing")
    tail = tail.replace(closer, closer + ")" * len(plan.ranges), 1)
    return head + tail


def columns_of(expr) -> int:
    found = {0}

    def walk(node) -> None:
        if node[0] == "col":
            found.add(node[1])
        elif node[0] in gen.ARITH:
            walk(node[1])
            walk(node[2])
        elif node[0] == "if":
            found.add(node[1][1])
            walk(node[2])
            walk(node[3])

    walk(expr)
    return max(found) + 1


def emit(expr, out: Path) -> None:
    n = max(4, columns_of(expr))
    gen.NCOL = n
    pruned = gen.prune(expr)
    low, root = Track.lower_expr(pruned.impl, allow_remat=True, fuse=FUSE)
    if not low.steps:
        raise SystemExit("expression produced no tile instructions")
    out.mkdir(parents=True, exist_ok=True)
    main, proofs = drop_unused(widen(labeled_main(expr, low), n), widen(patch_proofs(expr, low, root, pruned), n),
                               n, low.load_base, gen.used_columns(pruned.impl))
    (out / "main.rt").write_text(main)
    (out / "specs.antt").write_text(widen(labeled_specs(expr, len(low.steps)), n))
    (out / "invariants.antt").write_text(widen(gen.emit_invariants(), n))
    (out / "proofs.antt").write_text(proofs)
    print(
        f"emitted steps={len(low.steps)} root={root} pieces={len(low.pieces)} "
        f"pruned={pruned.count} consts={len(low.consts)} reloaded={len(low.remat_piece)} chunks={(len(low.steps) + CHUNK - 1) // CHUNK}"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expr", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--masked", action="store_true", help="use vpaddd_masked; needs the extended assembly model")
    parser.add_argument("--masked-compare", action="store_true",
                        help="compare nullable columns under their validity masks; needs the extended assembly model")
    args = parser.parse_args()
    global FUSE
    FUSE = args.masked
    source = json.loads(args.expr.read_text())
    if args.masked_compare and not (isinstance(source, dict) and source.get("nullable")):
        raise SystemExit("--masked-compare is for nullable kernels")
    if isinstance(source, dict):
        if not source.get("nullable"):
            source = source["expr"]
        else:
            if args.masked:
                raise SystemExit("nullable kernels take --masked-compare, not --masked")
            import emit_nullable
            emit_nullable.MCMP = args.masked_compare
            emit_nullable.emit(source["expr"], args.out)
            return
    emit(source, args.out)


if __name__ == "__main__":
    main()
