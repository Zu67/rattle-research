"""Python twin of original.c — existing software under extraction.

Python integers are unbounded. Wrapping is written explicitly so the
source has a defined 32-bit behavior (the same choice as original.c).
"""

from __future__ import annotations

INT32_MIN = -2147483648
INT32_MAX = 2147483647
MASK32 = 0xFFFFFFFF


def wrap_i32(x: int) -> int:
    u = x & MASK32
    return u - 0x100000000 if u >= 0x80000000 else u


def scale_then_clamp(a: int, b: int, lo: int, hi: int) -> int:
    """wrap32(3*a + b), then signed clamp to [lo, hi]. Requires lo <= hi."""
    r = wrap_i32(wrap_i32(a) * 3 + wrap_i32(b))
    if r < lo:
        return lo
    if r > hi:
        return hi
    return r
