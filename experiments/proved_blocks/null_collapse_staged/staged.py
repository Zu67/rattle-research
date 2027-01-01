"""Probe B: Staged separately proved chunk splitter for irreducible chains and balanced trees.

Citations:
- Vectorwise (Boncz et al., CIDR 2005) / DuckDB (Raasveldt & Muehleisen, SIGMOD 2019):
  staged mini-batch columnar execution into L1-resident scratch buffers.
- Sethi & Ullman (JACM 1970) / Appel & Supowit (1987): expression scheduling.
- Rideau & Leroy (CC 2010): translation validation (referenced as prior work; here each
  stage is proved directly in released rattle@3237c1496 against its own unmodified spec_core).
"""
import random


def make_pressure_stress_ops(length, seed=42):
    rng = random.Random(seed)
    ops = []
    for j in range(length):
        ops.append((rng.choice(["add", "sub", "mul"]), 1 + j % 3))
    return ops


def make_pressure_stress_expr(length, seed=42):
    ops = make_pressure_stress_ops(length, seed=seed)
    e = ["col", 0]
    for op, col in ops:
        e = [op, e, ["col", col]]
    return ["if", ["gt", 0, 0], e, ["const", 0]]


def split_pressure_stress(length, stage_size, seed=42):
    """Split pressure_stress(length) into bounded stages of <= stage_size ops + epilogue.

    Each stage has 4 inputs (src0..src3) and 1 output (dst), using the exact unmodified
    4-column Rattle kernel ABI:
      - Stage 0:   inputs (c0, c1, c2, c3) -> scratch 4 (slot 0)
      - Stage k>0: inputs (prev_slot, c1, c2, c3) -> ping-pong scratch 4/5
      - Epilogue:  inputs (c0, last_slot, c2, c3), expr = if(gt(0,0), col 1, const 0) -> out (-1)
    """
    ops = make_pressure_stress_ops(length, seed=seed)
    stages = []
    slot = 4  # scratch slot 0 (encoded as 4)
    prev_slot = None
    for idx, start in enumerate(range(0, length, stage_size)):
        chunk = ops[start : start + stage_size]
        e = ["col", 0]
        for op, col in chunk:
            e = [op, e, ["col", col]]
        if idx == 0:
            srcs = (0, 1, 2, 3)
            dst = 4
        else:
            srcs = (prev_slot, 1, 2, 3)
            dst = 5 if prev_slot == 4 else 4
        stages.append({
            "name": f"st{idx:03d}",
            "expr": e,
            "srcs": srcs,
            "dst": dst,
            "n_ops": len(chunk),
        })
        prev_slot = dst
    # Epilogue stage: if(c0 > 0, prev_slot, 0)
    stages.append({
        "name": "epilogue",
        "expr": ["if", ["gt", 0, 0], ["col", 1], ["const", 0]],
        "srcs": (0, prev_slot, 2, 3),
        "dst": -1,
        "n_ops": 1,
    })
    return stages


def gen_bal_irred(n_leaves):
    leaves = [["col", i % 4] for i in range(n_leaves)]
    step = 0
    while len(leaves) > 1:
        nxt = []
        for i in range(0, len(leaves), 2):
            op = ["add", "sub", "mul"][(step + i // 2) % 3]
            nxt.append([op, leaves[i], leaves[i + 1]])
        leaves = nxt
        step += 1
    return leaves[0]


def split_bal_tree(n_leaves):
    """Split a 64- or 128-leaf irreducible balanced tree into 16-leaf stages + combine stages.

    Each 16-leaf subtree has depth 4 (5 GPRs <= 6), so even fix_ab (without null collapse)
    can emit and prove every stage with 0 spills.
    """
    assert n_leaves in (64, 128)
    # Build the exact tree with level/index annotations so stage expressions match gen_bal_irred bit-for-bit.
    leaves = [["col", i % 4] for i in range(n_leaves)]
    levels = [leaves]
    step = 0
    cur = leaves
    while len(cur) > 1:
        nxt = []
        for i in range(0, len(cur), 2):
            op = ["add", "sub", "mul"][(step + i // 2) % 3]
            nxt.append([op, cur[i], cur[i + 1]])
        levels.append(nxt)
        cur = nxt
        step += 1

    # Level 4 has n_leaves // 16 nodes, each a 16-leaf subtree over c0..c3.
    stages = []
    n_sub = n_leaves // 16  # 4 for bal_64, 8 for bal_128
    for i in range(n_sub):
        stages.append({
            "name": f"sub16_{i:02d}",
            "expr": levels[4][i],
            "srcs": (0, 1, 2, 3),
            "dst": 4 + i,
            "n_ops": 15,
        })

    def combine_expr(start_level, group_idx, n_in):
        # Build the exact op tree from start_level combining n_in consecutive nodes (4 or 2)
        nodes = [["col", k] for k in range(n_in)]
        lv = start_level
        base = group_idx * n_in
        while len(nodes) > 1:
            nxt = []
            for j in range(0, len(nodes), 2):
                op = ["add", "sub", "mul"][(lv + (base + j) // 2) % 3]
                nxt.append([op, nodes[j], nodes[j + 1]])
            nodes = nxt
            lv += 1
            base //= 2
        return nodes[0]

    if n_leaves == 64:
        # 1 combine stage over scratch slots 4, 5, 6, 7 -> out (-1)
        stages.append({
            "name": "comb_root",
            "expr": combine_expr(4, 0, 4),
            "srcs": (4, 5, 6, 7),
            "dst": -1,
            "n_ops": 3,
        })
    else:
        # 2 combine-4 stages (4..7 -> 12, 8..11 -> 13), then final combine-2 (12, 13 -> out)
        stages.append({
            "name": "comb4_0",
            "expr": combine_expr(4, 0, 4),
            "srcs": (4, 5, 6, 7),
            "dst": 12,
            "n_ops": 3,
        })
        stages.append({
            "name": "comb4_1",
            "expr": combine_expr(4, 1, 4),
            "srcs": (8, 9, 10, 11),
            "dst": 13,
            "n_ops": 3,
        })
        stages.append({
            "name": "comb_root",
            "expr": combine_expr(6, 0, 2),
            "srcs": (12, 13, 0, 0),
            "dst": -1,
            "n_ops": 1,
        })
    return stages
