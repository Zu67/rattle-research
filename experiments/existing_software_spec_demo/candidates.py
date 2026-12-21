"""Optimization stand-ins.

preserve: semantic-preserving rewrite (3*a → a+a+a, still wrapping).
bug_saturating: intended-looking unbounded arithmetic then clamp — NOT
    behavioral equivalence (drops wrap).
bug_unsigned_clamp: clamp using unsigned compares.
bug_exclusive_hi: off-by-one exclusive upper bound (returns hi-1 when r == hi).
"""

from __future__ import annotations

from spec import wrap_i32


def preserve(a: int, b: int, lo: int, hi: int) -> int:
    """Equivalent under wrapping i32:  a+a+a+b  vs  3*a+b."""
    r = wrap_i32(wrap_i32(wrap_i32(wrap_i32(a) + wrap_i32(a)) + wrap_i32(a)) + wrap_i32(b))
    if r < lo:
        return lo
    if r > hi:
        return hi
    return r


def bug_saturating(a: int, b: int, lo: int, hi: int) -> int:
    """Human-'intended' saturating scale: no wrap. Diverges on overflow."""
    r = a * 3 + b
    if r < lo:
        return lo
    if r > hi:
        return hi
    return r


def bug_unsigned_clamp(a: int, b: int, lo: int, hi: int) -> int:
    """Same wrap, but clamp treats bits as unsigned. Diverges on negatives."""
    r = wrap_i32(wrap_i32(a) * 3 + wrap_i32(b))
    ru, lou, hiu = r & 0xFFFFFFFF, lo & 0xFFFFFFFF, hi & 0xFFFFFFFF
    if ru < lou:
        return lo
    if ru > hiu:
        return hi
    return r


def bug_exclusive_hi(a: int, b: int, lo: int, hi: int) -> int:
    """Off-by-one: r == hi is mapped to hi-1 (undefined if hi == INT32_MIN)."""
    r = wrap_i32(wrap_i32(a) * 3 + wrap_i32(b))
    if r < lo:
        return lo
    if r >= hi:
        return hi - 1
    return r
