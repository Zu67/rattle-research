#!/usr/bin/env python3
"""grouped16: the wide loop of the proved-blocks composer, with the masks kept in rcx as before and then
written by four adjacent 16-bit stores from one computed address. The composer is not in this dump."""
import json, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
_LIB = HERE.parent / "lib"
if not (_LIB / "compose.py").exists():
    raise ImportError("the proved-blocks composer is not included in this public dump; see README.md")
sys.path.insert(0, str(_LIB))
import compose as K
from compose import F

def stores(mut=False):
    o = [0, 4, 2, 6] if mut else [0, 2, 4, 6]
    out = ["mov r9 rax", "shr r9 3", f"add r9 (at rsp {F.OVOFF})", f"mov (at r9 {o[0]}) cx"]
    for d in o[1:]: out += ["shr rcx 16", f"mov (at r9 {d}) cx"]
    return out + ["lea rax (at rax 64)", "jmp wide"]

W = ["(word_of g i)"] + [f"(word_of g (i + {16*j}))" for j in (1, 2, 3)]
PK = f"(pack3 {' '.join(W)})"
X = ["x"] + ["(" * j + "x" + " / 2 ^ 16)" * j for j in (1, 2, 3)]
I = ["i"] + [f"(i + {16*j})" for j in (1, 2, 3)]
E = ["e"]
for j in range(4): E.append(f"(stored size16 ({I[j]} / 16) 1 ({X[j]} % 2 ^ 16) {E[j]})")
PROOF = f"(b_store16 g i x e al old l0)"
for j in (1, 2, 3): PROOF = f"(b_store16 g {I[j]} {X[j]} {E[j]} (omega al) (λ w hw. {PROOF} w (omega hw)) l{j})"
LEM = f"""
unpack : (a b c d : ℕ) → a < 65536 → b < 65536 → c < 65536 → d < 65536
    → pack3 a b c d % 2 ^ 16 ≡ a × pack3 a b c d / 2 ^ 16 % 2 ^ 16 ≡ b
      × pack3 a b c d / 2 ^ 16 / 2 ^ 16 % 2 ^ 16 ≡ c × pack3 a b c d / 2 ^ 16 / 2 ^ 16 / 2 ^ 16 % 2 ^ 16 ≡ d
unpack a b c d ha hb hc hd = (grind_qf only (ha, hb, hc, hd), grind_qf only (ha, hb, hc, hd), grind_qf only (ha, hb, hc, hd), grind_qf only (ha, hb, hc, hd))
low16 : (x y : ℕ) → x ≡ y → y < 2 ^ 16 → machine_lane size16 0 x ≡ y
unfolding machine_lane
low16 x y same small = rw same (grind_qf only (small))
put16 : (g : ℕ → Bool) (i x : ℕ) (e : ℕ → ℕ) → i % 16 ≡ 0
    → ((w : ℕ) → w < i / 16 → e w ≡ words_of g w)
    → x % 2 ^ 16 ≡ word_of g i
    → (w : ℕ) → w < (i + 16) / 16 → stored size16 (i / 16) 1 (x % 2 ^ 16) e w ≡ words_of g w
put16 g i x e al old same w hw =
    let previous : w < i / 16 ⊎ w ≡ i / 16 = omega hw in
    elim previous [
      inl earlier ↦ stored16_keeps (i / 16) w (x % 2 ^ 16) e earlier ∙ old w earlier
    | inr fresh ↦ rw fresh (stored16_hit (i / 16) (x % 2 ^ 16) e
        ∙ low16 (x % 2 ^ 16) (words_of g (i / 16)) (same ∙ ap (word_of g) (omega al)) (word_lt g (16 * (i / 16))))
    ]
b_group16 : (g : ℕ → Bool) (i x : ℕ) (e : ℕ → ℕ) → i % 16 ≡ 0
    → ((w : ℕ) → w < i / 16 → e w ≡ words_of g w)
    → x ≡ {PK}
    → (w : ℕ) → w < (i + 64) / 16 → {E[4]} w ≡ words_of g w
b_group16 g i x e al old hx =
    let (m0, m1, m2, m3) = unpack {' '.join(W)} {' '.join(f'(word_lt g {t})' for t in I)} in
    let l0 : {X[0]} % 2 ^ 16 ≡ {W[0]} = rw hx m0 in
    let l1 : {X[1]} % 2 ^ 16 ≡ {W[1]} = rw hx m1 in
    let l2 : {X[2]} % 2 ^ 16 ≡ {W[2]} = rw hx m2 in
    let l3 : {X[3]} % 2 ^ 16 ≡ {W[3]} = rw hx m3 in
    λ w hw. {PROOF.replace('b_store16', 'put16')} w (omega hw)
"""

def emit(e, d, mut=False):
    s = K.C(e, True, False)
    orig_s, orig_l = F.store64, K.loops
    F.store64 = lambda reg="rcx": stores(mut)
    def loops(s):
        t = orig_l(s); assert t.count("(b_store64p ") == 1
        t = t.replace("(b_store64p ", "(b_group16 ")
        a = t.index("(b_group16 "); b = t.index("within 5 (i / 16)", t.rindex("gat3 ", 0, a))
        c = t.index("(\n", b) + 2; end = t.index("\n", a) - 2
        more = "".join(f"  within 5 ((i + {16*j}) / 16) (grind (known.are_words, known.passes, now.regs, e_ax, e_sp, deep, word_rsp, now.sov, room, length_outv)) (\n" for j in (1, 2, 3))
        return LEM + t[:c] + more + t[c:end] + ")))" + t[end:]
    K.loops = loops
    try: K.emit(s, Path(d))
    finally: F.store64, K.loops = orig_s, orig_l
    return s

if __name__ == "__main__":
    e = json.loads(Path(sys.argv[1]).read_text()); e = e["expr"] if isinstance(e, dict) else e
    emit(e, sys.argv[2], len(sys.argv) > 3)
