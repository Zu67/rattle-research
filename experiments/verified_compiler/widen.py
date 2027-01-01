"""Widen the generator's four-column text to more input columns.

The generator writes its crate for four columns. A crate with more columns has
the same structure, with each per-column line, list, and type repeated. Columns
past the fourth are passed on the stack, whose area is the column count plus 2.
Their address goes through r9 just before each load.
"""
from __future__ import annotations

import re


def _cols(n: int, fmt: str, sep: str) -> str:
    return sep.join(fmt.format(k=k) for k in range(n))


def widen(text: str, n: int) -> str:
    if n <= 4:
        return text
    extra = range(4, n)
    area = n + 2

    # Lists and types of all columns.
    text = text.replace("c0 c1 c2 c3", _cols(n, "c{k}", " "))
    text = text.replace("(c0, c1, c2, c3)", "(" + _cols(n, "c{k}", ", ") + ")")
    text = text.replace("c0: i32, c1: i32, c2: i32, c3: i32", _cols(n, "c{k}: i32", ", "))
    text = text.replace("c3: &[i32])", ", ".join(["c3: &[i32]"] + [f"c{k}: &[i32]" for k in extra]) + ")")
    text = text.replace("ℤ → ℤ → ℤ → ℤ → ℤ", " → ".join(["ℤ"] * (n + 1)))
    text = text.replace("List ℤ → List ℤ → List ℤ → List ℤ → ℕ → ℕ", " → ".join(["List ℤ"] * n) + " → ℕ → ℕ")
    text = re.sub(r"\bv0 v1 v2 v3\b(?! v4)", _cols(n, "v{k}", " "), text)
    text = re.sub(r"\bv0, v1, v2, v3\b(?!, v4)", _cols(n, "v{k}", ", "), text)
    text = text.replace("valid_c0 valid_c1 valid_c2 valid_c3", _cols(n, "valid_c{k}", " "))
    text = text.replace("length_c0 length_c1 length_c2 length_c3", _cols(n, "length_c{k}", " "))
    text = text.replace("c0_eq, c1_eq, c2_eq, c3_eq", _cols(n, "c{k}_eq", ", "))
    text = text.replace("c0.now c1.now c2.now c3.now", _cols(n, "c{k}.now", " "))
    text = text.replace("c0.as_slice(), c1.as_slice(), c2.as_slice(), c3.as_slice()", _cols(n, "c{k}.as_slice()", ", "))
    text = text.replace("c0[i], c1[i], c2[i], c3[i]", _cols(n, "c{k}[i]", ", "))
    text = text.replace("(len0, len1, len2, len3, aligned)", "(" + _cols(n, "len{k}", ", ") + ", aligned)")
    text = text.replace("(grind (len0, len1, len2, len3))", "(grind (" + _cols(n, "len{k}", ", ") + "))")

    lane = re.compile(r"\(lane (\S*?)c0((?:\.now)?) ((?:[^()]|\([^()]*\))*?)\) \(lane \1c1\2 \3\) \(lane \1c2\2 \3\) \(lane \1c3\2 \3\)")
    text = lane.sub(lambda m: " ".join(f"(lane {m.group(1)}c{k}{m.group(2)} {m.group(3)})" for k in range(n)), text)

    # The stack area moves past the added columns' areas.
    text = re.sub(r"\b(c|within|known\.holds) 6 ", lambda m: f"{m.group(1)} {area} ", text)

    # Lines that come once per column: repeat the fourth column's line.
    per_column = [
        r"→ IsValid \(signed size32\) \(get_or c3 ",
        r"\(valid_c3 : ",
        r"\(length_c3 : length c3",
        r"∷ shared_slice \(signed size32\) c3$",
        r"\(valid_c3 \(i \+ k\) in_n\)",
        r"let c3_eq = ",
        r"let mut c3 = vec!",
        r"× \(length now\.c3 ≡ 64\)",
    ]
    out: list[str] = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        stripped = line.strip()
        if any(re.search(p, stripped) for p in per_column):
            end = ";" if stripped.startswith("×") and line.endswith(";") else ""
            if end:
                out[-1] = line[:-1]
            for k in extra:
                out.append(re.sub(r"(?<![0-9])c3(?![0-9])", f"c{k}", line[: len(line) - len(end)]))
            out[-1] += end
        elif stripped == "state = state.wrapping_mul(1664525).wrapping_add(1013904223);" and i + 1 < len(lines) and lines[i + 1].strip() == "c3[i] = state as i32;":
            out.append(lines[i + 1])
            i += 1
            for k in extra:
                out.append(line)
                out.append(lines[i].replace("c3[i]", f"c{k}[i]"))
        elif stripped.startswith("× (length c2.now ≡ length c3.now)"):
            for k in extra:
                out.append(line.replace("(length c2.now ≡ length c3.now)", f"(length c{k - 1}.now ≡ length c{k}.now)"))
        elif stripped.startswith("has_c3s : (j : ℕ) → c 4 j ≡ bits_at c3 j"):
            for k in extra:
                out.append(line.replace("has_c3s", f"has_c{k}s").replace("c 4 j", f"c {k + 1} j").replace("bits_at c3", f"bits_at c{k}"))
        elif stripped in ("has_c3s = now.has_c3s;", "has_c3s = λ _. refl;"):
            for k in extra:
                out.append(line.replace("has_c3s", f"has_c{k}s"))
        elif stripped.startswith(f"stack_c3 : c {area} 2 ≡"):
            for k in extra:
                idx = 2 * (k - 2)
                out.append(f"  stack_c{k} : c {area} {idx} ≡ element (on_stack entry 0) entry.memory {idx}")
        elif stripped == "stack_c3 = now.stack_c3;":
            for k in extra:
                out.append(line.replace("stack_c3", f"stack_c{k}"))
        elif stripped == f"stack_c3 = grind (known.holds {area} 2);":
            for k in extra:
                out.append(line.replace("stack_c3", f"stack_c{k}").replace(f" {area} 2)", f" {area} {2 * (k - 2)})"))
        elif stripped.startswith("(λ j hj. valid.1.1.1.1.0.1 j (grind (hj, same)))"):
            for k in extra:
                out.append(line.replace("valid.1.1.1.1.0.1", "valid." + "1." * (k + 1) + "0.1"))
        elif stripped == "(grind (" + _cols(n, "len{k}", ", ") + "))" and (i + 1 >= len(lines) or lines[i + 1].strip() != stripped):
            for _ in extra:
                out.append(line)
        elif stripped.startswith("within 4 i (grind (known.are_words, known.passes, now.registers, now.has_c3, now.stack_c3, more, length_c3)) ("):
            indent = line[: len(line) - len(line.lstrip())]
            for k in extra:
                out.append(f"{indent}within {area} {2 * (k - 2)} (grind (known.passes, now.kept)) (")
                out.append(f"{indent}within {k + 1} i (grind (known.are_words, known.passes, now.registers, now.stack_c{k}, more, length_c{k})) (")
        i += 1
    text = "\n".join(out)

    # Two more open parentheses per added column in the loop proof.
    closer = re.compile(r"^( {20}\}\)+)$", re.M)
    text = closer.sub(lambda m: m.group(1) + "))" * len(extra), text, count=1)

    # One more bounds check per added column; the last is the store.
    if "check_bound-5-allowed" in text:
        text = text.replace("check_bound-5-allowed", f"check_bound-{n + 1}-allowed")
        goals = ", ".join(f"case_batch-check_bound-{k}-allowed-goal" for k in range(5, n + 1))
        text = text.replace("case_batch-check_bound-4-allowed-goal,", "case_batch-check_bound-4-allowed-goal, " + goals + ",", 1)
        add = "".join(
            f"pub case_batch-check_bound-{k}-allowed {{𝓁}} : case_batch-check_bound-{k}-allowed-goal {{𝓁}}\n"
            f"case_batch-check_bound-{k}-allowed known = grind (known.requires, known.loop-i-test.is, known.loop-i.invariant.0)\n"
            for k in range(5, n + 1)
        )
        anchor = f"pub case_batch-check_bound-{n + 1}-allowed"
        text = text.replace(anchor, add + anchor, 1)
    return text


def drop_unused(main: str, proofs: str, n: int, load_base: int, used: set[int]) -> tuple[str, str]:
    """Remove the loads of columns the kernel never reads, and their memory proofs."""
    unused = [col for col in range(n) if col not in used]
    if not unused:
        return main, proofs
    area = n + 2
    lines = main.split("\n")
    for col in unused:
        load = [i for i, line in enumerate(lines) if line.strip().startswith(f"vmovdqu32 zmm{load_base + col} (indexed ")]
        if len(load) != 1:
            raise ValueError(f"load of column {col}")
        drop = load[:]
        if col >= 4:
            if not lines[load[0] - 1].strip().startswith("mov r9 (at rsp "):
                raise ValueError(f"address of column {col}")
            drop.append(load[0] - 1)
        lines = [line for i, line in enumerate(lines) if i not in drop]
    main = "\n".join(lines)

    lines = proofs.split("\n")
    removed = 0
    for col in unused:
        site = [i for i, line in enumerate(lines)
                if line.strip().startswith(f"within {col + 1} i (grind (known.are_words, known.passes, now.registers")]
        if len(site) != 1:
            raise ValueError(f"proof of column {col}")
        drop = site[:]
        if col >= 4:
            if lines[site[0] - 1].strip() != f"within {area} {2 * (col - 2)} (grind (known.passes, now.kept)) (":
                raise ValueError(f"stack proof of column {col}")
            drop.append(site[0] - 1)
        removed += len(drop)
        lines = [line for i, line in enumerate(lines) if i not in drop]
    proofs = "\n".join(lines)
    closer = re.compile(r"^( {20}\}\)+)$", re.M)
    found = closer.search(proofs)
    if not found or len(found.group(1)) - 21 < removed:
        raise ValueError("loop proof closer")
    proofs = proofs[: found.start()] + found.group(1)[: len(found.group(1)) - removed] + proofs[found.end():]
    return main, proofs
