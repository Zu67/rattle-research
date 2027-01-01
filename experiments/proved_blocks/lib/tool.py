#!/usr/bin/env python3
"""Driver for released rattle. Same commands as verified_compiler/prove_case_batch.py and
generality/verdict_case.py; with a library, adds the pre-checked logic library CaseBlocks.

Locating the toolchain (no machine-specific paths):
  RATTLE_BIN   the released rattle executable (commit 3237c1496). Required unless it can be
               found at $RATTLE_ROOT/build/rattle.
  RATTLE_ROOT  the rattle source checkout that holds the Bazel outputs (bazel-bin/library/...,
               bazel-bin/bazel/checked_logic, bazel/hash_library.sh). Optional: if unset, the
               checkout is inferred from RATTLE_BIN when the binary is <root>/build/rattle or
               <root>/bazel-bin/rattle.
  BLOCKS_CACHE the pre-checked CaseBlocks logic cache (see ../hier_scale/build_blocks_cache.py).
               Defaults to ./blocks_cache next to this file.
"""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

H = Path(__file__).resolve().parent
PROC = "x86-64-v4+vbmi2+vnni+vpopcntdq"
LIBRARY_CRATES = ("core", "os", "access", "heap", "global", "alloc", "std")

_LOGIC = (
    ("std", "antt/lib/src"),
    ("native", "antt/lib/native/src"),
    ("collections", "antt/port/collections/src"),
    ("seplogic", "antt/port/seplogic/src"),
    ("RattleIntegers", "logic/semantics/integers/src"),
    ("RattleTrees", "logic/semantics/trees/src"),
    ("RattleIeee", "logic/semantics/ieee/src"),
    ("RattleLanguage", "logic/semantics/language/src"),
    ("RattleTypeCheck", "logic/guarantees/typecheck/src"),
    ("RattleMemory", "logic/semantics/memory/src"),
    ("RattleDenotation", "logic/semantics/denotation/src"),
    ("RattleMachine", "logic/semantics/machine/src"),
    ("RattleGuarantees", "logic/guarantees/src"),
    ("RattleLinuxInputs", "logic/linux/inputs/src"),
    ("RattleAssembly", "logic/assembly/src"),
    ("RattleRoutines", "logic/routines/src"),
    ("RattleCallTable", None),
    ("RattleLinux", "logic/linux/calls/src"),
    ("RattleAssertions", "logic/assertions/src"),
    ("RattleTriples", "logic/triples/src"),
    ("RattleOwnership", "logic/ownership/src"),
    ("RattleSpecs", "logic/specs/src"),
    ("RattleLinuxSignatures", "logic/linux/signatures/src"),
    ("RattleDescriptions", "logic/descriptions/src"),
    ("RattleGenerated", "logic/generated/src"),
    ("RattleSep", "logic/sep/src"),
    ("RattleTypes", "logic/types/src"),
    ("RattleContracts", "logic/contracts/src"),
    ("RattleStatements", "logic/statements/src"),
    ("RattleCoroutines", "logic/coroutines/src"),
    ("RattleTyping", "logic/typing/src"),
    ("RattleFutures", "logic/futures/src"),
    ("RattleGlue", "logic/glue/src"),
    ("reals", "antt/lib/reals/src"),
    ("RattleFloats", "logic/floats/src"),
    ("RattleForeign", "logic/foreign/src"),
    ("RattleSwapping", "logic/swapping/src"),
    ("text", "antt/lib/native-text/src"),
    ("RattleChecker", "logic/checker/src"),
    ("RattleLinuxDescriptors", "logic/linux/descriptors/src"),
    ("RattleReordering", "logic/reordering/src"),
)


def _proof_lib(root: Path):
    """Directory that holds library/*/ theorems and bazel/checked_logic (as in rattle_core.compile)."""
    for lib in (root / "bazel-out/k8-fastbuild/bin/external/rattle+", root / "bazel-bin", root / "bazel-out/k8-fastbuild/bin"):
        if (
            (lib / "library/std/std.theorem").is_file()
            and (lib / "library/std/std.rtb").is_file()
            and (lib / "bazel/checked_logic").is_dir()
            and (lib / "bazel/checked_linux_logic").is_dir()
            and (lib / "bazel/logic.hashes").is_file()
            and (lib / "bazel/linux_logic.hashes").is_file()
        ):
            return lib
    return None



def _bazel_external_call_table(root: Path):
    """Find <output base>/external/+call_table+call_table/src for this checkout, if present."""
    bases = []
    for link in ("bazel-out", "bazel-bin"):
        lp = root / link
        if lp.is_symlink():
            for parent in lp.resolve().parents:
                if parent.parent.name.startswith("_bazel_"):
                    bases.append(parent)
                    break
    cache = Path.home() / ".cache" / "bazel"
    if cache.is_dir():
        for user_dir in sorted(d for d in cache.iterdir() if d.name.startswith("_bazel_")):
            bases += sorted(d for d in user_dir.iterdir() if d.is_dir())
    want = (root / "bazel-bin").resolve() if (root / "bazel-bin").exists() else None
    for base in bases:
        src = base / "external" / "+call_table+call_table" / "src"
        if not src.is_dir():
            continue
        out = base / "execroot" / "_main" / "bazel-out"
        if want is None or (out.exists() and want.is_relative_to(out.resolve())):
            return src
    return None

def _find_root():
    cands = []
    for var in ("RATTLE_ROOT", "RATTLE_PROOF_EXECROOT"):
        if os.environ.get(var):
            cands.append(Path(os.environ[var]).expanduser().resolve())
    if os.environ.get("RATTLE_BIN"):
        b = Path(os.environ["RATTLE_BIN"]).expanduser().resolve()
        cands += [b.parent.parent, b.parent.parent.parent]
    for c in cands:
        if (c / "bazel/hash_library.sh").is_file() and _proof_lib(c) is not None:
            return c
    raise FileNotFoundError(
        "Cannot find the rattle checkout with built library proofs. Set RATTLE_ROOT to the "
        "anthropics/rattle checkout (commit 3237c1496) after building the library and checked "
        "logic with Bazel; see experiments/proved_blocks/hier_scale/README.md."
    )


def _find_bin(root: Path) -> str:
    if os.environ.get("RATTLE_BIN"):
        return str(Path(os.environ["RATTLE_BIN"]).expanduser().resolve())
    built = root / "build" / "rattle"
    if built.is_file():
        return str(built)
    raise FileNotFoundError("Set RATTLE_BIN to the released rattle executable")


def _logic_root(root: Path) -> Path:
    consuming = root / "external/rattle+"
    return consuming if consuming.is_dir() else root


def _logic_args(root: Path, linux_host: bool) -> list:
    args: list = []
    rattle = _logic_root(root)
    for name, rel in _LOGIC:
        if rel is None:
            path = root / "external/rattle++call_table+call_table/src"
            if not path.is_dir():
                path = rattle / "external/rattle++call_table+call_table/src"
            if not path.is_dir():
                path = rattle / "external/+call_table+call_table/src"
            if not path.is_dir():
                path = root / "external/+call_table+call_table/src"
            if not path.is_dir():
                # Bazel keeps the call-table sources in its output base; root/external is a
                # convenience symlink that "bazel clean --expunge" removes.
                path = _bazel_external_call_table(root) or path
        else:
            path = rattle / rel
            if not path.is_dir() and rel.startswith("antt/"):
                sibling = rattle.parent / rel
                if sibling.is_dir():
                    path = sibling
        args.extend(["--logic", f"{name}={path}"])
    if linux_host:
        args.extend(["--logic", f"RattleLinuxHost={rattle / 'logic/linux/host/src'}"])
    return args


root = _find_root(); lib = _proof_lib(root); R = _find_bin(root)
HASH = root / "bazel/hash_library.sh"
CACHE = Path(os.environ.get("BLOCKS_CACHE", str(H / "blocks_cache"))).expanduser().resolve()

def run(cmd, timeout=900):
    t = time.perf_counter()
    try:
        p = subprocess.run([str(c) for c in cmd], cwd=root, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr, round(time.perf_counter() - t, 2)
    except subprocess.TimeoutExpired:
        return 124, "timeout", round(time.perf_counter() - t, 2)

def logic(use_lib, linux):
    h, c = ("linux_logic.hashes", "checked_linux_logic") if linux else ("logic.hashes", "checked_logic")
    base = [str(x) for x in _logic_args(root, linux_host=linux)]
    if not use_lib: return ["--logic-hashes", lib / "bazel" / h, *base, "--checked-logic", lib / "bazel" / c]
    return ["--logic-hashes", CACHE / h, *base, "--logic", f"CaseBlocks={CACHE / 'src'}", "--checked-logic", CACHE / c]

def build_lib(src=H / "logic"):
    src = Path(src)
    if CACHE.exists(): shutil.rmtree(CACHE)
    shutil.copytree(src, CACHE / "src")
    files = sorted(p.name for p in (CACHE / "src").glob("*.antt"))
    line = subprocess.check_output(["bash", str(HASH), "CaseBlocks", str(CACHE / "src"), *files], text=True)
    out = {"hash": line.split()[1]}
    for linux, h, c in ((False, "logic.hashes", "checked_logic"), (True, "linux_logic.hashes", "checked_linux_logic")):
        (CACHE / h).write_text((lib / "bazel" / h).read_text() + line)
        subprocess.check_call(["cp", "-RL", str(lib / "bazel" / c), str(CACHE / c)])
        subprocess.check_call(["chmod", "-R", "u+w", str(CACHE / c)])
        code, log, s = run([R, "logic", "--crate-name", "blocks", "--output", CACHE / c, "--threads", "4", *logic(True, linux)[:-2]], 1800)
        out[c] = dict(code=code, seconds=s)
        if code: print(log[:12000]); out["ok"] = False; return out
    out["ok"] = True
    return out

def L(n, e): return lib / "library" / n / f"{n}.{e}"
IF = sum([["--interface", L(n, "rti")] for n in ("core", "std")], [])
CON = sum([["--contracts", L(n, "contracts")] for n in LIBRARY_CRATES], [])

def prove(d, use_lib, verdict=True):
    d = Path(d).resolve(); (d / "src").mkdir(exist_ok=True); m = d / "src/main.rt"
    m.write_text((d / "main.rt").read_text())
    r = {"ok": False}
    def step(name, cmd):
        code, log, s = run(cmd); (d / f"{name}.log").write_text(log); r[name] = s; r["stage"] = name
        if code: r["error"] = log[:3000]
        return code == 0
    if not step("contracts", [R, "contracts", "--crate-name", "kernel", "--library-crates", ",".join(LIBRARY_CRATES), "--output", d / "kernel.contracts", "--threads", "4", *logic(use_lib, False), *IF, *CON, "--antt", f"Lib.antt={d}/specs.antt", "--untracked", m]): return r
    if not step("theorem", [R, "theorem", "--crate-name", "kernel", "--output", d / "kernel.theorem", "--threads", "4", *logic(use_lib, False), *IF, "--processor", PROC, *CON, "--antt", f"Lib.antt={d}/proofs.antt", "--antt", f"Invariants.antt={d}/invariants.antt", "--spec", f"Lib.antt={d}/specs.antt", "--untracked", m]): return r
    if verdict:
        if not step("bodies", [R, "bodies", "--crate-name", "kernel", "--threads", "1", "--output", d / "kernel.bodies", *IF, "--codegen-interface", L("core", "rtc"), "--codegen-interface", L("std", "rtc"), "--export-output", d / "kernel.rtg", m]): return r
        cmd = [R, "verdict", "--crate-name", "kernel", "--output", d / "kernel", "--threads", "4", *logic(use_lib, True), "-O3", "--processor", PROC]
        for n in LIBRARY_CRATES: cmd += ["--bodies", L(n, "rtb")]
        cmd += ["--bodies", d / "kernel.bodies"] + [L(n, "theorem") for n in LIBRARY_CRATES] + [d / "kernel.theorem"]
        if not step("verdict", cmd): return r
        (d / "kernel").chmod(0o755)
        r["run"] = subprocess.run([str(d / "kernel")]).returncode
        if r["run"]: return r
    for c in d.glob("*.cache"): shutil.rmtree(c, ignore_errors=True)
    r["ok"] = True
    return r

if __name__ == "__main__":
    if sys.argv[1] == "lib": print(json.dumps(build_lib(*sys.argv[2:])))
    else: print(json.dumps(prove(sys.argv[1], sys.argv[2] == "1", len(sys.argv) < 4)))
