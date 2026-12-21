"""Immutable specification (stage 3 stand-in).

Optimization / candidates must import this module and must not rewrite it
to make a mutant pass. extract_spec.freeze_from_original() re-derives the
same SpecHash; a mismatch means the original drifted without a new freeze.

This file deliberately does not import original.py: after freeze the spec
is the source of truth, not the existing software.
"""

from __future__ import annotations

import ast
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

SPEC_VERSION = 2
SCALE = 3
WIDTH_BITS = 32
CLAMP = "signed_inclusive"
MASK32 = 0xFFFFFFFF


def wrap_i32(x: int) -> int:
    u = x & MASK32
    return u - 0x100000000 if u >= 0x80000000 else u


def wrap_ast_dump() -> str:
    """Canonical AST of wrap_i32 in this file. Mutating the body changes SpecHash."""
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "wrap_i32":
            return ast.dump(node, include_attributes=False)
    raise RuntimeError("wrap_i32 missing from spec.py")


def spec_hash() -> str:
    payload = json.dumps(
        {
            "version": SPEC_VERSION,
            "op": "scale_then_clamp",
            "scale": SCALE,
            "width_bits": WIDTH_BITS,
            "wrap": "uint32_then_signed_reinterpret",
            "wrap_ast": wrap_ast_dump(),
            "clamp": CLAMP,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FrozenSpec:
    """Content-addressed behavioral spec. Frozen after construction."""

    spec_hash: str
    scale: int = SCALE
    width_bits: int = WIDTH_BITS
    clamp: str = CLAMP

    def eval(self, a: int, b: int, lo: int, hi: int) -> int:
        if lo > hi:
            raise ValueError("lo <= hi required")
        r = wrap_i32(wrap_i32(a) * self.scale + wrap_i32(b))
        if r < lo:
            return lo
        if r > hi:
            return hi
        return r


def load_frozen_spec() -> FrozenSpec:
    return FrozenSpec(spec_hash=spec_hash())
