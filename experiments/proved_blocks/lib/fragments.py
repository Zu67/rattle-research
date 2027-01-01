"""Assembly fragments. Each is spliced into one asm fn; its proof is the CaseBlocks lemma named beside it."""
MIN, MAX = -2**31, 2**31 - 1
def u32(n): return n & 0xFFFFFFFF
def s32(n):
    n &= 0xFFFFFFFF
    return n - 2**32 if n >= 2**31 else n

def null_cmp(op, k, kv, x, c):          # b_null_gt / b_null_lt
    return [f"{'vpcmpgtd' if op == 'gt' else 'vpcmpltd'} k{k} zmm{x} zmm{c}", f"kandq k{k} k{kv} k{k}"]
def range_test(k, kv, tmp, x, start, width):   # b_range
    return [f"vpsubd zmm{tmp} zmm{x} zmm{start}", f"vpcmpltud k{k} zmm{tmp} zmm{width}", f"kandq k{k} k{kv} k{k}"]
def select(d, k, t, f):                 # b_select / b_vselect
    return f"vpblendmd zmm{d} k{k} zmm{f} zmm{t}"
def spread(d, k): return f"vpmovm2d zmm{d} k{k}"
def signs(k, v): return f"vpmovd2m k{k} zmm{v}"
ARITH = {"add": "vpaddd", "sub": "vpsubd", "mul": "vpmulld"}

PTR = ("rdx", "r8", "r10", "r11")
def voff(c): return 56 + 16 * c
OVOFF = 40

def load_col(reg, c, j=0): return f"vmovdqu32 zmm{reg} (indexed {PTR[c]} rax 4 {64*j})"
def load_bits(k, c, j=0):               # leaves rcx alone
    return ["mov r9 rax", "shr r9 3", f"add r9 (at rsp {voff(c)})", f"movzx r9d (word (at r9 {2*j}))", f"kmovq k{k} r9"]
def store_tile(reg, j=0): return f"vmovdqu32 (indexed rdi rax 4 {64*j}) zmm{reg}"
def head(step, out): return [f"lea r9 (at rax {step})", "cmp r9 rsi", f"ja {out}"]
def store16(k):                         # b_store16
    return [f"kmovq rcx k{k}", "mov r9 rax", "shr r9 3", f"add r9 (at rsp {OVOFF})", "mov (at r9 0) cx", "lea rax (at rax 16)", "jmp blocks"]
def gather(k, j):
    return [f"kmovq rcx k{k}"] if j == 0 else [f"kmovq r9 k{k}", f"shl r9 {16*j}", "add rcx r9"]
def store64(reg="rcx"):                 # b_store64
    return ["mov r9 rax", "shr r9 3", f"add r9 (at rsp {OVOFF})", f"mov (at r9 0) {reg}", "lea rax (at rax 64)", "jmp wide"]
EXIT = ["vzeroupper", "ret"]

M = "RattleAssembly.Mnemonics."
SPACE = {**{o: M+"General." for o in "mov movzx lea cmp jmp ja shr shl add".split()},
         **{o: M+"Vectors." for o in "vmovdqu32 vpaddd vpsubd vpmulld vpandd vpcmpgtd vzeroupper".split()},
         **{o: M+"Avx512." for o in "vpblendmd vpcmpltd vpcmpltud kandq kmovq vpmovm2d vpmovd2m".split()}}
def q(insn):
    import re
    toks = re.findall(r"\(|\)|\w+", insn)
    op, rest = toks[0], toks[1:]
    if op == "label": return f"RattleAssembly.Machine.label {rest[0]}"
    if op == "ret": return "RattleAssembly.Machine.ret"
    if op == "jmp": return SPACE[op] + f"jmp {rest[0]}"
    if op == "ja": return SPACE[op] + f"ja {rest[0]}"
    out = []
    for t in rest:
        if t in "()" or t.isdigit(): out.append(t)
        elif t in ("at", "indexed", "word", "imm"): out.append(M + "Places." + t)
        else: out.append(M + "Registers." + t)
    return " ".join([SPACE[op] + op] + out)
