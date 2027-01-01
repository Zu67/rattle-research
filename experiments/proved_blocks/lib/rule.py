"""Matcher for the one fusion rule proved as CaseBlocks.Blocks.fuse_range.

if (x > lo) (if (x < hi) t f) f      or      if (x < hi) (if (x > lo) t f) f
becomes   if (valid(x) && (u32)(x - (lo+1)) < hi-lo-1) t f
"""
from fragments import MIN, MAX, u32

class Decline(Exception): pass

def kids(e):
    if e[0] == "if": return [e[2], e[3]]
    if e[0] in ("add", "sub", "mul"): return [e[1], e[2]]
    return []

def shape(e):
    """Two nested tests on one column, one '>' and one '<'. Returns (outer_gt, col, lo, hi) or None."""
    if e[0] != "if" or e[2][0] != "if": return None
    a, b = e[1], e[2][1]
    if a[1] != b[1] or {a[0], b[0]} != {"gt", "lt"}: return None
    g = a[0] == "gt"
    return g, a[1], (a if g else b)[2], (b if g else a)[2]

def check(e):
    """Side conditions, mirroring RangeOk. Raises Decline."""
    g, c, lo, hi = shape(e)
    if e[3] != e[2][3]: raise Decline("different fallback")
    if not (MIN <= lo <= MAX and MIN <= hi <= MAX): raise Decline("constant outside i32")
    if not lo + 1 < hi: raise Decline("empty or inverted range")
    return dict(outer_gt=g, col=c, lo=lo, hi=hi, start=u32(lo + 1), width=hi - lo - 1)

def candidate(e):
    """A site the rule is asked about: the nested shape with a shared fallback."""
    return shape(e) is not None and e[3] == e[2][3]

def sites(e):
    """Every candidate site in the tree, outermost first; a fused site's inner test is consumed."""
    out = []
    def walk(n):
        if candidate(n):
            try:
                out.append((n, check(n), None)); walk(n[2][2]); walk(n[3]); return
            except Decline as d:
                out.append((n, None, str(d)))
        for k in kids(n): walk(k)
    walk(e)
    return out
