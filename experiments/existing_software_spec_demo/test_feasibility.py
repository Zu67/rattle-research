"""Differential tests for the Item 6 toy demo.

Run from repo root:
  python3 -m unittest discover -s experiments/existing_software_spec_demo -v
"""

from __future__ import annotations

import ast
import ctypes
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import candidates
import extract_spec
import original
import spec as spec_mod

INT32_MIN = original.INT32_MIN
INT32_MAX = original.INT32_MAX

# Domain for exhaustive-ish checks (small, includes wrap and clamp edges).
VALUES = (
    0,
    1,
    -1,
    2,
    3,
    100,
    -100,
    1073741824,  # 2^30
    -1073741824,
    INT32_MIN,
    INT32_MAX,
    INT32_MIN + 1,
    INT32_MAX - 1,
)
BOUNDS = (
    (0, 0),
    (0, 10),
    (-5, 5),
    (INT32_MIN, INT32_MAX),
    (-1000, 1000),
    (INT32_MIN, 0),
    (0, INT32_MAX),
)


def _gcc() -> str | None:
    for name in ("gcc", "cc"):
        path = _which(name)
        if path:
            return path
    return None


def _which(name: str) -> str | None:
    for d in os.environ.get("PATH", "").split(os.pathsep):
        cand = Path(d) / name
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _load_c_fn():
    gcc = _gcc()
    if gcc is None:
        return None
    so_path = Path(tempfile.mkdtemp(prefix="item6_")) / "libscale.so"
    subprocess.check_call(
        [gcc, "-O2", "-shared", "-fPIC", "-o", str(so_path), str(HERE / "original.c")],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    lib = ctypes.CDLL(str(so_path))
    lib.scale_then_clamp.argtypes = [
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
    ]
    lib.scale_then_clamp.restype = ctypes.c_int32
    return lib.scale_then_clamp


class TestSpecFreeze(unittest.TestCase):
    def test_extractor_matches_frozen_hash(self):
        frozen = extract_spec.freeze_from_original()
        self.assertEqual(frozen.spec_hash, spec_mod.spec_hash())
        self.assertEqual(frozen.spec_hash, spec_mod.load_frozen_spec().spec_hash)

    def test_spec_hash_is_stable(self):
        self.assertEqual(len(spec_mod.spec_hash()), 64)
        self.assertEqual(spec_mod.spec_hash(), spec_mod.spec_hash())

    def test_spec_hash_includes_wrap_ast(self):
        dump = spec_mod.wrap_ast_dump()
        self.assertIn("FunctionDef", dump)
        self.assertIn("wrap_i32", dump)
        self.assertIn("BitAnd", dump)
        src = Path(original.__file__).read_text(encoding="utf-8")
        self.assertEqual(dump, extract_spec.wrap_ast_dump(ast.parse(src)))

    def test_mutated_wrap_i32_body_is_rejected(self):
        src_path = Path(original.__file__).resolve()
        src = src_path.read_text(encoding="utf-8")
        mutated = src.replace(
            "return u - 0x100000000 if u >= 0x80000000 else u",
            "return u",
        )
        self.assertNotEqual(mutated, src)
        with self.assertRaises(extract_spec.ExtractionError) as ctx:
            extract_spec.freeze_from_source(mutated)
        self.assertIn("wrap_i32", str(ctx.exception))
        # Canonical freeze still matches the frozen spec hash.
        self.assertEqual(
            extract_spec.freeze_from_original().spec_hash, spec_mod.spec_hash()
        )

    def test_mutated_wrap_ast_dump_differs(self):
        src = Path(original.__file__).read_text(encoding="utf-8")
        mutated = src.replace(
            "return u - 0x100000000 if u >= 0x80000000 else u",
            "return u",
        )
        orig_dump = extract_spec.wrap_ast_dump(ast.parse(src))
        mut_dump = extract_spec.wrap_ast_dump(ast.parse(mutated))
        self.assertNotEqual(orig_dump, mut_dump)
        self.assertEqual(orig_dump, spec_mod.wrap_ast_dump())


class TestBehavioralMatch(unittest.TestCase):
    def setUp(self):
        self.spec = spec_mod.load_frozen_spec()

    def test_original_python_matches_spec(self):
        for a in VALUES:
            for b in VALUES:
                for lo, hi in BOUNDS:
                    got = original.scale_then_clamp(a, b, lo, hi)
                    exp = self.spec.eval(a, b, lo, hi)
                    self.assertEqual(got, exp, msg=(a, b, lo, hi))

    def test_preserve_candidate_matches_spec(self):
        for a in VALUES:
            for b in VALUES:
                for lo, hi in BOUNDS:
                    got = candidates.preserve(a, b, lo, hi)
                    exp = self.spec.eval(a, b, lo, hi)
                    self.assertEqual(got, exp, msg=(a, b, lo, hi))

    def test_lo_gt_hi_rejected_by_spec(self):
        with self.assertRaises(ValueError):
            self.spec.eval(0, 0, 1, 0)


class TestDeliberateBugsRejected(unittest.TestCase):
    """Verification stand-in: a candidate that diverges from the frozen spec
    is rejected. These are the documented falsifying inputs."""

    def setUp(self):
        self.spec = spec_mod.load_frozen_spec()

    def test_saturating_diverges_on_wrap(self):
        # 3 * INT32_MAX + 0 wraps in the spec; saturating clamp stays at INT32_MAX
        # only after a *unbounded* 3*INT32_MAX, which is not wrap32.
        a, b, lo, hi = INT32_MAX, 0, INT32_MIN, INT32_MAX
        spec_v = self.spec.eval(a, b, lo, hi)
        sat_v = candidates.bug_saturating(a, b, lo, hi)
        orig_v = original.scale_then_clamp(a, b, lo, hi)
        self.assertEqual(spec_v, orig_v)
        self.assertNotEqual(sat_v, spec_v)
        # spec wraps to 3*INT32_MAX mod 2^32, interpreted signed:
        # INT32_MAX * 3 = 6442450941; wrap32 → 2147483645? Let us just check inequality.
        self.assertEqual(sat_v, INT32_MAX)

    def test_unsigned_clamp_diverges_on_negative(self):
        a, b, lo, hi = -3, 0, -10, 10
        spec_v = self.spec.eval(a, b, lo, hi)
        # wrap(3*(-3)+0) = -9, signed clamp stays -9.
        self.assertEqual(spec_v, -9)
        unsigned_v = candidates.bug_unsigned_clamp(a, b, lo, hi)
        self.assertNotEqual(unsigned_v, spec_v)

    def test_exclusive_hi_diverges_on_boundary(self):
        # Choose a,b so wrap(3a+b) == hi.
        # a=1, b=2 → r=5; lo=0, hi=5 → spec returns 5; exclusive returns 4.
        spec_v = self.spec.eval(1, 2, 0, 5)
        self.assertEqual(spec_v, 5)
        bug_v = candidates.bug_exclusive_hi(1, 2, 0, 5)
        self.assertEqual(bug_v, 4)
        self.assertNotEqual(bug_v, spec_v)

    def test_intended_vs_behavioral_is_documented(self):
        """Saturating arithmetic can match a human 'intent' spec and still
        fail the extracted behavioral spec. Item 6 freezes the latter."""
        a, b, lo, hi = INT32_MAX, INT32_MAX, INT32_MIN, INT32_MAX
        behavioral = self.spec.eval(a, b, lo, hi)
        intended_saturating = candidates.bug_saturating(a, b, lo, hi)
        self.assertNotEqual(behavioral, intended_saturating)
        self.assertEqual(original.scale_then_clamp(a, b, lo, hi), behavioral)


class TestCMatchesPython(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c_fn = _load_c_fn()

    def test_c_matches_python_and_spec(self):
        if self.c_fn is None:
            self.skipTest("gcc/cc not on PATH; C equivalence not shown")
        spec = spec_mod.load_frozen_spec()
        for a in VALUES:
            for b in VALUES:
                for lo, hi in BOUNDS:
                    c_v = int(self.c_fn(a, b, lo, hi))
                    py_v = original.scale_then_clamp(a, b, lo, hi)
                    sp_v = spec.eval(a, b, lo, hi)
                    self.assertEqual(c_v, py_v, msg=(a, b, lo, hi))
                    self.assertEqual(c_v, sp_v, msg=(a, b, lo, hi))


if __name__ == "__main__":
    unittest.main()
