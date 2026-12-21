#!/usr/bin/env python3
"""Deterministic RSK1 batch generator for the EXP-008 (Run #4, f29e4c0c) CASE benchmark.

Writes two INT32 columns (a, b) in the RSK1 layout that the proved Rattle
static-PIE kernels and benchmarks/native_case.c read:

    b"RSK1" | u32 nrows | u32 ncols=2 | per column: u8 type=1 (INT32)
    | validity bitmap ceil(nrows/8) bytes (LSB-first, 1 = valid) | nrows x i32 LE

Null payloads are stored as 0, which is the canonical form produced by
rattle_spark/codec.py at f29e4c0c (encode_arrow_table). No PySpark or PyArrow
is needed.

Distributions
  periodic : the Milestone 1 benchmark data from benchmarks/run_milestone1.py
             a = NULL if id % 17 == 0 else id % 250
             b = NULL if id % 19 == 0 else id % 80
             (non-negative, periodic; branch outcomes repeat)
  random   : seeded non-periodic signed data with random NULLs
             a NULL with probability 0.06, b NULL with probability 0.05,
             otherwise uniform integer in [-1000, 1000]; random.Random(seed),
             default seed 12345 (same definition used in
             incremental review #5).

Usage:
  python3 generate_batches.py --out DIR [--rows 200000 1000000]
                              [--kinds periodic random] [--seed 12345]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import struct
from pathlib import Path

DEFAULT_SEED = 12345


def encode_case_batch(nrows: int, kind: str, seed: int = DEFAULT_SEED) -> bytes:
    vlen = (nrows + 7) // 8
    valid = [bytearray(vlen), bytearray(vlen)]
    values = [bytearray(), bytearray()]
    rng = random.Random(seed)
    for i in range(nrows):
        if kind == "periodic":
            nulls = (i % 17 == 0, i % 19 == 0)
            xs = (0 if nulls[0] else i % 250, 0 if nulls[1] else i % 80)
        elif kind == "random":
            nulls = (rng.random() < 0.06, rng.random() < 0.05)
            xs = (
                0 if nulls[0] else rng.randint(-1000, 1000),
                0 if nulls[1] else rng.randint(-1000, 1000),
            )
        else:
            raise ValueError(f"unknown kind {kind!r}")
        for col in (0, 1):
            if not nulls[col]:
                valid[col][i // 8] |= 1 << (i % 8)
            values[col] += struct.pack("<i", xs[col])
    out = bytearray(b"RSK1")
    out += struct.pack("<II", nrows, 2)
    for col in (0, 1):
        out.append(1)
        out += valid[col]
        out += values[col]
    return bytes(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--rows", nargs="+", type=int, default=[200_000, 1_000_000])
    ap.add_argument("--kinds", nargs="+", default=["periodic", "random"], choices=["periodic", "random"])
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    manifest = {"seed": args.seed, "batches": {}}
    for kind in args.kinds:
        for n in args.rows:
            payload = encode_case_batch(n, kind, args.seed)
            path = args.out / f"{kind}_{n}.rsk1"
            path.write_bytes(payload)
            manifest["batches"][path.name] = {
                "rows": n,
                "kind": kind,
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
            print(f"{path} {len(payload)} bytes sha256={manifest['batches'][path.name]['sha256']}")
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
