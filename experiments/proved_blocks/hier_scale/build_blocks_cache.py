#!/usr/bin/env python3
"""Build the pre-checked CaseBlocks logic cache that the hierarchical pipeline loads.

The cache holds five AnTT modules, checked once by released rattle:
  lib/logic/Base.antt, lib/logic/Blocks.antt,
  gpr_spill_fix/Gpr.antt, gpr_spill_fix/Simp.antt, codegen_opts/Opt.antt.

Usage:
  export RATTLE_BIN=/path/to/rattle/build/rattle
  export RATTLE_ROOT=/path/to/rattle            # checkout with Bazel-built library proofs
  export BLOCKS_CACHE=/path/to/blocks_cache     # output directory (must not exist yet, or is replaced)
  python3 build_blocks_cache.py
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PB = HERE.parent
sys.path.insert(0, str(PB / "lib"))
import tool  # noqa: E402

RELEASED_SHA256 = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
FILES = [
    ("lib/logic", "Base.antt"),
    ("lib/logic", "Blocks.antt"),
    ("gpr_spill_fix", "Gpr.antt"),
    ("gpr_spill_fix", "Simp.antt"),
    ("codegen_opts", "Opt.antt"),
]
LIB_ANTT = "pub mod Base\npub mod Blocks\npub mod Gpr\npub mod Simp\npub mod Opt\n"


def main() -> int:
    if "BLOCKS_CACHE" not in os.environ:
        print("Set BLOCKS_CACHE to the directory where the cache should be written.", file=sys.stderr)
        return 2
    got = hashlib.sha256(Path(tool.R).read_bytes()).hexdigest()
    if got != RELEASED_SHA256:
        print(f"warning: rattle binary sha256 {got} differs from released 3237c1496 ({RELEASED_SHA256})", file=sys.stderr)
    if (tool.CACHE / "checked_linux_logic").exists() and "--force" not in sys.argv[1:]:
        print(f"{tool.CACHE} already holds a cache; pass --force to rebuild it.")
        return 0
    with tempfile.TemporaryDirectory() as t:
        for sub, fn in FILES:
            shutil.copy(PB / sub / fn, Path(t) / fn)
        Path(t, "Lib.antt").write_text(LIB_ANTT)
        res = tool.build_lib(Path(t))
    print(json.dumps(res))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
