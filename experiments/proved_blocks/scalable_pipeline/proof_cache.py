#!/usr/bin/env python3
"""Pillar C: Content-Addressed Stage/Sub-Kernel Proof Cache & Memory-Bounded Parallel Scheduler.

Inspired by:
  - Dafny/Boogie fine-grained verification caching (Leino & Wüstholz, CAV 2015)
  - Nix/Bazel content-addressed builds (Dolstra et al., LISA 2004) & cHash (Dietrich et al., ATC 2017)

Soundness invariants:
  1. Every cache key includes SHA-256 of:
       - emitted specs.antt, src/lib.rt, invariants.antt, proofs.antt (exact bytes)
       - CaseBlocks logic.hashes & linux_logic.hashes (exact bytes)
       - RATTLE_BIN executable SHA-256
       - EMITTER_VERSION tag
  2. Before reusing any cached artifact, we re-verify SHA-256 of every cached output
     (.rti, .rtc, .contracts, .theorem, .bodies) against manifest.json, and re-verify
     that all input hashes match the freshly emitted crate.
  3. Tampering with any cached file raises CacheIntegrityError (or forces a cache miss
     when strict=False), and the final rattle verdict STILL checks all linked .theorem
     files against the top-level kernel.
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

_EMIT_LOCK = threading.Lock()
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PB = HERE.parent
for p in (HERE, PB / "lib", PB / "staged_composition"):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import tool
import wide_stage as WS

EMITTER_VERSION = "wide-v2"
ARTIFACTS = ("rti", "rtc", "contracts", "theorem", "bodies")


class CacheIntegrityError(RuntimeError):
    """Raised when a cached proof entry fails SHA-256 integrity verification."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


_TOOLCHAIN_HASH_CACHE = {}


def get_toolchain_hashes() -> dict:
    opt_c_flag = os.environ.get("RATTLE_STAGE_OPT_C", "0") == "1"
    key = (str(tool.R), str(tool.CACHE), str(tool.PROC), opt_c_flag)
    if key not in _TOOLCHAIN_HASH_CACHE:
        d = {
            "rattle_sha256": sha256_file(Path(tool.R)),
            "logic_hashes_sha256": sha256_file(Path(tool.CACHE) / "logic.hashes"),
            "linux_logic_hashes_sha256": sha256_file(Path(tool.CACHE) / "linux_logic.hashes"),
            "emitter_version": EMITTER_VERSION,
            "proc": tool.PROC,
        }
        if opt_c_flag:
            d["stage_opt_c"] = True
        _TOOLCHAIN_HASH_CACHE[key] = d
    return _TOOLCHAIN_HASH_CACHE[key]


def mem_available_gb() -> float:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / (1024 * 1024)
    except Exception:
        pass
    return 8.0


def run_timed(cmd, cwd=None, timeout=1800):
    t0 = time.perf_counter()
    with tempfile.TemporaryFile(mode="w+b") as out_f:
        p = subprocess.Popen(
            [str(c) for c in cmd],
            cwd=cwd or tool.root,
            stdout=out_f,
            stderr=subprocess.STDOUT,
        )
        _, status, rusage = os.wait4(p.pid, 0)
        wall = round(time.perf_counter() - t0, 3)
        rc = os.waitstatus_to_exitcode(status)
        out_f.seek(0)
        log = out_f.read().decode("utf-8", errors="replace")
        rss_kb = int(rusage.ru_maxrss)
    return rc, log, wall, rss_kb


def canonical_stage_crate_id(st_expr, K: int) -> str:
    """Deterministic content-addressed crate name st_<12-hex> for (st_expr, K, toolchain)."""
    tc = get_toolchain_hashes()
    payload = json.dumps(
        {"expr": st_expr, "K": K, "tc": tc},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return "st_" + sha256_bytes(payload)[:12]


def emit_stage_lib_files(crate_name: str, st_expr, K: int, out_dir: Path) -> dict:
    """Emit library-crate files (src/lib.rt, specs.antt, invariants.antt, proofs.antt) and return input SHA-256s."""
    raw = out_dir / "_raw"
    if raw.exists():
        shutil.rmtree(raw)
    raw.mkdir(parents=True, exist_ok=True)
    (out_dir / "src").mkdir(parents=True, exist_ok=True)

    c_res = WS.compile_wide_stage(st_expr, K, max_steps=1000)
    if c_res is None:
        raise RuntimeError(f"compile_wide_stage failed for {crate_name} (K={K})")
    s, kp = c_res
    WS.emit_wide_stage(s, kp, raw)

    rt = (raw / "main.rt").read_text().replace("Rattle.kernel.", f"Rattle.{crate_name}.")
    rt = rt.replace("asm fn case_batch(", "pub asm fn case_batch(")
    rt = rt[:rt.index("fn main() -> u8")]
    (out_dir / "src/lib.rt").write_text(rt)

    sp = (raw / "specs.antt").read_text().replace("Rattle.kernel.", f"Rattle.{crate_name}.")
    (out_dir / "specs.antt").write_text(sp)

    inv = (raw / "invariants.antt").read_text().replace("Rattle.kernel.", f"Rattle.{crate_name}.")
    inv = inv.replace("main-given, case_batch-given", "case_batch-given")
    inv = inv[:inv.index("abbrev pub main")]
    (out_dir / "invariants.antt").write_text(inv)

    pr = (raw / "proofs.antt").read_text().replace("Rattle.kernel.", f"Rattle.{crate_name}.")
    (out_dir / "proofs.antt").write_text(pr)

    shutil.rmtree(raw, ignore_errors=True)

    return {
        "src/lib.rt": sha256_file(out_dir / "src/lib.rt"),
        "specs.antt": sha256_file(out_dir / "specs.antt"),
        "invariants.antt": sha256_file(out_dir / "invariants.antt"),
        "proofs.antt": sha256_file(out_dir / "proofs.antt"),
    }


def verify_cache_entry(entry_dir: Path, crate_name: str, expected_inputs: dict, strict: bool = False) -> bool:
    """Verify manifest, toolchain hashes, input file hashes, and output artifact hashes."""
    mf_path = entry_dir / "manifest.json"
    if not mf_path.exists():
        return False
    try:
        mf = json.loads(mf_path.read_text())
    except Exception as e:
        if strict:
            raise CacheIntegrityError(f"Corrupt manifest in {entry_dir}: {e}")
        return False

    tc = get_toolchain_hashes()
    if mf.get("toolchain") != tc:
        if strict:
            raise CacheIntegrityError("Toolchain hash mismatch in cache manifest")
        return False
    if mf.get("crate_name") != crate_name:
        if strict:
            raise CacheIntegrityError("Crate name mismatch in cache manifest")
        return False
    if mf.get("inputs") != expected_inputs:
        if strict:
            raise CacheIntegrityError("Input file hash mismatch in cache manifest")
        return False
    outs = mf.get("outputs", {})
    for ext in ARTIFACTS:
        p = entry_dir / f"{crate_name}.{ext}"
        if not p.exists():
            if strict:
                raise CacheIntegrityError(f"Missing cached artifact {p.name}")
            return False
        actual = sha256_file(p)
        if outs.get(p.name) != actual:
            if strict:
                raise CacheIntegrityError(f"Artifact SHA-256 mismatch for {p.name}: expected {outs.get(p.name)}, got {actual}")
            return False
    return True


@contextlib.contextmanager
def _entry_lock(cache_dir: Path, crate_name: str):
    """Exclusive per-key lock (fcntl.flock) serializing publication of one cache entry."""
    lock_dir = Path(cache_dir) / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with open(lock_dir / f"{crate_name}.lock", "a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def publish_cache_entry(
    tmp_dir: Path,
    entry_dir: Path,
    crate_name: str,
    input_hashes: dict,
    cache_dir: Path,
    force: bool = False,
) -> Path:
    """Publish a freshly proved entry without ever deleting a live, valid entry.

    Under a per-key flock: if a valid entry already exists and force is False, the
    first writer wins and tmp_dir is discarded. Otherwise the existing entry (absent
    or invalid, or force=True) is swapped out by rename and removed only after the
    new entry is in place. Returns the directory that holds the published entry.
    """
    tmp_dir = Path(tmp_dir)
    entry_dir = Path(entry_dir)
    with _entry_lock(cache_dir, crate_name):
        if entry_dir.exists():
            if not force and verify_cache_entry(entry_dir, crate_name, input_hashes, strict=False):
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return entry_dir
            retired = Path(tempfile.mkdtemp(prefix=f".retired_{crate_name}_", dir=cache_dir))
            retired.rmdir()
            entry_dir.rename(retired)
            try:
                tmp_dir.rename(entry_dir)
            except BaseException:
                if not entry_dir.exists():
                    retired.rename(entry_dir)
                raise
            shutil.rmtree(retired, ignore_errors=True)
            return entry_dir
        tmp_dir.rename(entry_dir)
        return entry_dir


def prove_or_fetch_stage(
    st_expr,
    K: int,
    cache_dir: Path,
    threads: int = 2,
    force: bool = False,
    strict_cache: bool = False,
) -> dict:
    """Prove a wide K-input stage crate or soundly reuse it from content-addressed cache."""
    crate_name = canonical_stage_crate_id(st_expr, K)
    cache_dir.mkdir(parents=True, exist_ok=True)
    entry_dir = cache_dir / crate_name

    # Emit to a staging temp dir first to compute exact input hashes
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"{crate_name}_", dir=cache_dir))
    try:
        t_emit = time.perf_counter()
        with _EMIT_LOCK:
            input_hashes = emit_stage_lib_files(crate_name, st_expr, K, tmp_dir)
        emit_s = round(time.perf_counter() - t_emit, 3)

        if not force and entry_dir.exists():
            if verify_cache_entry(entry_dir, crate_name, input_hashes, strict=strict_cache):
                mf = json.loads((entry_dir / "manifest.json").read_text())
                return {
                    "crate_name": crate_name,
                    "ok": True,
                    "cached": True,
                    "entry_dir": str(entry_dir),
                    "emit_s": emit_s,
                    "total_sec": 0.0,
                    "orig_total_sec": mf.get("total_sec", 0.0),
                    "peak_rss_mb": 0.0,
                    "orig_peak_rss_mb": mf.get("peak_rss_mb", 0.0),
                }

        # Cache miss: prove crate in tmp_dir, then atomically publish to entry_dir
        R = tool.R
        IF = tool.IF
        CIF = ["--codegen-interface", tool.L("core", "rtc"), "--codegen-interface", tool.L("std", "rtc")]
        CON = tool.CON
        PROC = tool.PROC
        lib_crates = ",".join(tool.LIBRARY_CRATES)
        root_rt = tmp_dir / "src/lib.rt"
        th = str(max(1, threads))

        steps = [
            ("interface", [R, "interface", "--crate-name", crate_name, "--output", tmp_dir / f"{crate_name}.rti",
                           "--codegen-output", tmp_dir / f"{crate_name}.rtc", *IF, *CIF, "--untracked", root_rt]),
            ("contracts", [R, "contracts", "--crate-name", crate_name, "--library-crates", lib_crates,
                           "--output", tmp_dir / f"{crate_name}.contracts", "--threads", th,
                           *tool.logic(True, False), *IF, *CON, "--antt", f"Lib.antt={tmp_dir}/specs.antt",
                           "--untracked", root_rt]),
            ("theorem", [R, "theorem", "--crate-name", crate_name, "--output", tmp_dir / f"{crate_name}.untyped-theorem",
                         "--threads", th, *tool.logic(True, False), *IF, "--processor", PROC, *CON,
                         "--contracts", tmp_dir / f"{crate_name}.contracts",
                         "--antt", f"Lib.antt={tmp_dir}/proofs.antt",
                         "--antt", f"Invariants.antt={tmp_dir}/invariants.antt",
                         "--untracked", root_rt]),
            ("typing", [R, "typing", "--crate-name", crate_name, "--output", tmp_dir / f"{crate_name}.theorem",
                        "--threads", th, *tool.logic(True, False), *CON,
                        "--contracts", tmp_dir / f"{crate_name}.contracts", tmp_dir / f"{crate_name}.untyped-theorem"]),
            ("bodies", [R, "bodies", "--crate-name", crate_name, "--threads", "1",
                        "--output", tmp_dir / f"{crate_name}.bodies", *IF, *CIF,
                        "--export-output", tmp_dir / f"{crate_name}.rtg", root_rt]),
        ]

        step_times = {}
        peak_rss_mb = 0.0
        total_sec = 0.0
        for sname, cmd in steps:
            rc, log, wall, rss_kb = run_timed(cmd)
            step_times[sname] = wall
            total_sec += wall
            peak_rss_mb = max(peak_rss_mb, round(rss_kb / 1024.0, 1))
            if rc != 0:
                return {
                    "crate_name": crate_name,
                    "ok": False,
                    "cached": False,
                    "failed_step": sname,
                    "error": log[:3000],
                    "emit_s": emit_s,
                    "total_sec": round(total_sec, 3),
                    "peak_rss_mb": peak_rss_mb,
                }

        # Prune untyped-theorem and rtg to save disk
        (tmp_dir / f"{crate_name}.untyped-theorem").unlink(missing_ok=True)
        (tmp_dir / f"{crate_name}.rtg").unlink(missing_ok=True)

        outputs = {f"{crate_name}.{ext}": sha256_file(tmp_dir / f"{crate_name}.{ext}") for ext in ARTIFACTS}
        manifest = {
            "crate_name": crate_name,
            "K": K,
            "toolchain": get_toolchain_hashes(),
            "inputs": input_hashes,
            "outputs": outputs,
            "steps": step_times,
            "total_sec": round(total_sec, 3),
            "peak_rss_mb": peak_rss_mb,
        }
        (tmp_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))

        published = publish_cache_entry(tmp_dir, entry_dir, crate_name, input_hashes, cache_dir, force=force)
        if published == tmp_dir:
            tmp_dir = None
        entry_dir = published

        return {
            "crate_name": crate_name,
            "ok": True,
            "cached": False,
            "entry_dir": str(entry_dir),
            "emit_s": emit_s,
            "total_sec": round(total_sec, 3),
            "peak_rss_mb": peak_rss_mb,
            "steps": step_times,
        }
    finally:
        if tmp_dir is not None and tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)


def prove_stages_parallel(
    stages: list[dict],
    cache_dir: Path,
    max_workers: int = 3,
    min_free_gb: float = 3.0,
    threads_per_worker: int = 2,
    force: bool = False,
) -> dict:
    """Deduplicate stages by content hash and prove unique uncached stages in parallel under a RAM budget."""
    t0 = time.perf_counter()
    unique_jobs = {}  # crate_name -> (expr, K)
    stage_to_crate = []
    for st in stages:
        cid = canonical_stage_crate_id(st["expr"], st["K"])
        st["crate_name"] = cid
        stage_to_crate.append(cid)
        if cid not in unique_jobs:
            unique_jobs[cid] = (st["expr"], st["K"])

    n_total = len(stages)
    n_distinct = len(unique_jobs)
    dedup_saved = n_total - n_distinct

    results_by_crate = {}
    mem_lock = threading.Lock()

    def _run_one(cid, expr, K):
        # Memory-bounded admission: wait briefly if MemAvailable < min_free_gb
        waited = 0
        while waited < 60:
            with mem_lock:
                avail = mem_available_gb()
            if avail >= min_free_gb:
                break
            time.sleep(0.5)
            waited += 1
        return cid, prove_or_fetch_stage(expr, K, cache_dir, threads=threads_per_worker, force=force)

    eff_workers = max(1, min(max_workers, n_distinct))
    if eff_workers == 1:
        for cid, (expr, K) in unique_jobs.items():
            _, r = _run_one(cid, expr, K)
            results_by_crate[cid] = r
            if not r["ok"]:
                break
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=eff_workers) as ex:
            futs = [ex.submit(_run_one, cid, expr, K) for cid, (expr, K) in unique_jobs.items()]
            for fut in concurrent.futures.as_completed(futs):
                cid, r = fut.result()
                results_by_crate[cid] = r

    wall_s = round(time.perf_counter() - t0, 3)
    failed = [cid for cid, r in results_by_crate.items() if not r["ok"]]
    cache_hits_unique = sum(1 for r in results_by_crate.values() if r.get("cached"))
    cache_hits_total = sum(1 for cid in stage_to_crate if results_by_crate.get(cid, {}).get("cached")) + dedup_saved
    # Count unique misses proved this run
    cache_misses = sum(1 for r in results_by_crate.values() if not r.get("cached"))
    serial_cpu_s = round(sum(r.get("total_sec", 0.0) for r in results_by_crate.values()), 3)
    max_stage_s = round(max((r.get("total_sec", 0.0) for r in results_by_crate.values()), default=0.0), 3)
    max_rss_mb = max((r.get("peak_rss_mb", 0.0) for r in results_by_crate.values()), default=0.0)
    emit_s = round(sum(r.get("emit_s", 0.0) for r in results_by_crate.values()), 3)

    return {
        "ok": len(failed) == 0,
        "failed": failed,
        "n_stages": n_total,
        "n_distinct": n_distinct,
        "dedup_saved": dedup_saved,
        "cache_hits_unique": cache_hits_unique,
        "cache_misses_unique": cache_misses,
        "effective_hit_rate": round(1.0 - (cache_misses / max(1, n_total)), 4),
        "wall_s": wall_s,
        "serial_cpu_s": serial_cpu_s,
        "parallel_speedup": round(serial_cpu_s / max(0.001, wall_s), 2) if cache_misses > 0 else 1.0,
        "max_stage_s": max_stage_s,
        "max_stage_rss_mb": max_rss_mb,
        "emit_s": emit_s,
        "workers": eff_workers,
        "crates": results_by_crate,
    }
