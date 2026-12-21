#!/usr/bin/env python3
"""Interleaved file-to-file benchmark harness for EXP-008 (Run #4, rattle-spark f29e4c0c).

For every (location, distribution, rows) configuration the harness runs each
engine as a fresh process: input RSK1 file -> engine -> output file. Engines:

  copy        copy_baseline (raw byte read+write of the input file)
  fused_c     benchmarks/native_case.c from f29e4c0c, gcc -O3 -march=native
  ebe6dfc     previous proved CASE static-PIE kernel (EXP-007), if supplied
  proved_f29  proved CASE static-PIE kernel from f29e4c0c, if supplied

Protocol: TRIALS trials; within a trial every engine gets 1 warmup + REPEATS
timed runs and the trial median is kept; engine order rotates by one position
each trial (interleaved, order-rotated). All timed samples are recorded.
Before timing, every engine's output is compared byte-for-byte with fused C.

Optional in-process measurements (need PyArrow, no PySpark):
  pyarrow_arrow_only      Milestone 1 CASE with pyarrow.compute, result kept as Arrow
  pyarrow_with_to_pylist  same, plus result.to_pylist() (what run_milestone1.py timed)
  python_encode_arrow_table / python_decode_output  Python RSK1/RSO1 codec
  (codec functions are imported from --spark-src/rattle_spark/codec.py at f29e4c0c)

Usage:
  python3 bench_exp008.py --data DIR --fused-c BIN --copy BIN \
      [--proved-f29 BIN] [--ebe6dfc BIN] [--trials 5] [--repeats 9] \
      [--locations shm disk] [--disk-dir DIR] [--shm-dir DIR] \
      [--pyarrow --spark-src PATH] --out raw_samples.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import statistics
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(cmd: list[str]) -> float:
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t1 = time.perf_counter()
    if proc.returncode != 0:
        raise SystemExit(f"engine failed ({proc.returncode}): {cmd}")
    return t1 - t0


def stats(xs: list[float]) -> dict:
    q = statistics.quantiles(xs, n=4, method="inclusive") if len(xs) > 1 else [xs[0]] * 3
    return {
        "median": round(statistics.median(xs), 6),
        "min": round(min(xs), 6),
        "max": round(max(xs), 6),
        "iqr": round(q[2] - q[0], 6),
        "q1": round(q[0], 6),
        "q3": round(q[2], 6),
    }


def fs_type(path: Path) -> str:
    best = ("", "")
    rp = str(path.resolve())
    for line in Path("/proc/mounts").read_text().splitlines():
        parts = line.split()
        if len(parts) > 2 and (rp == parts[1] or rp.startswith(parts[1].rstrip("/") + "/")):
            if len(parts[1]) > len(best[0]):
                best = (parts[1], parts[2])
    return best[1]


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def read_rsk1_int32(path: Path):
    data = path.read_bytes()
    assert data[:4] == b"RSK1"
    nrows, ncols = struct.unpack_from("<II", data, 4)
    assert ncols == 2
    vlen = (nrows + 7) // 8
    at = 12
    cols = []
    for _ in range(2):
        assert data[at] == 1
        at += 1
        valid = data[at : at + vlen]
        at += vlen
        vals = struct.unpack_from(f"<{nrows}i", data, at)
        at += 4 * nrows
        mask = [not ((valid[i // 8] >> (i % 8)) & 1) for i in range(nrows)]
        cols.append((vals, mask))
    return nrows, cols


def bench_files(args, engines: dict[str, str]) -> dict:
    locations = {}
    if "shm" in args.locations:
        locations["shm"] = Path(args.shm_dir)
    if "disk" in args.locations:
        locations["disk"] = Path(args.disk_dir)
    batches = sorted(Path(args.data).glob("*.rsk1"))
    results = {}
    checks = {}
    names = list(engines)
    for loc, root in locations.items():
        root.mkdir(parents=True, exist_ok=True)
        for batch in batches:
            kind, n = batch.stem.rsplit("_", 1)
            src = root / batch.name
            shutil.copyfile(batch, src)
            key = f"{loc}_{kind}_{n}"
            # correctness: outputs identical to fused C
            ref = root / "out_fused_c.bin"
            subprocess.run([engines["fused_c"], str(src), str(ref)], check=True)
            ref_bytes = ref.read_bytes()
            checks[key] = {}
            for name in names:
                if name in ("copy", "fused_c"):
                    continue
                dst = root / f"out_{name}.bin"
                subprocess.run([engines[name], str(src), str(dst)], check=True)
                checks[key][name] = dst.read_bytes() == ref_bytes
                if not checks[key][name]:
                    raise SystemExit(f"{name} output differs from fused C on {key}")
            pooled = {k: [] for k in names}
            trial_meds = {k: [] for k in names}
            orders = []
            for t in range(args.trials):
                order = names[t % len(names):] + names[: t % len(names)]
                orders.append(order)
                for name in order:
                    dst = root / f"out_{name}.bin"
                    cmd = [engines[name], str(src), str(dst)]
                    run(cmd)  # warmup
                    xs = [run(cmd) for _ in range(args.repeats)]
                    pooled[name] += xs
                    trial_meds[name].append(statistics.median(xs))
            entry = {"filesystem": fs_type(root), "path": str(root), "orders": orders}
            for name in names:
                s = stats(pooled[name])
                s["trial_medians"] = [round(x, 6) for x in trial_meds[name]]
                s["samples"] = [round(x, 6) for x in pooled[name]]
                entry[name] = s
            if "proved_f29" in names:
                entry["proved_vs_fused_c_pct"] = round(
                    100 * (entry["proved_f29"]["median"] / entry["fused_c"]["median"] - 1), 2
                )
                entry["proved_faster_trials"] = sum(
                    1 for p, c in zip(entry["proved_f29"]["trial_medians"], entry["fused_c"]["trial_medians"]) if p < c
                )
                if "ebe6dfc" in names:
                    entry["proved_vs_ebe6dfc_pct"] = round(
                        100 * (entry["proved_f29"]["median"] / entry["ebe6dfc"]["median"] - 1), 2
                    )
            results[key] = entry
            print(key, {k: entry[k]["median"] for k in names},
                  "proved_vs_c_pct=", entry.get("proved_vs_fused_c_pct"), flush=True)
        for p in root.glob("out_*.bin"):
            p.unlink()
    return {"results": results, "output_identical_to_fused_c": checks}


def bench_pyarrow(args) -> dict:
    import pyarrow as pa
    import pyarrow.compute as pc

    sys.path.insert(0, str(Path(args.spark_src).resolve()))
    from rattle_spark.codec import decode_output, encode_arrow_table
    from rattle_spark.types import DataType, Field

    def case_arrow(table):
        a = table.column("a")
        b = table.column("b")
        missing = pc.or_(pc.is_null(a), pc.is_null(b))
        taken = pc.and_(pc.greater(a, 100), pc.less(b, 50))
        chosen = pc.if_else(taken, pc.add(a, b), pc.subtract(a, b))
        return pc.if_else(missing, pa.scalar(None, type=pa.int32()), chosen)

    fields = [Field("a", DataType.INT32, True), Field("b", DataType.INT32, True)]
    out = {"pyarrow_version": pa.__version__, "python": sys.version.split()[0]}
    reps = args.pyarrow_repeats
    for batch in sorted(Path(args.data).glob("*.rsk1")):
        kind, n = batch.stem.rsplit("_", 1)
        nrows, cols = read_rsk1_int32(batch)
        table = pa.table({
            "a": pa.array(cols[0][0], mask=cols[0][1], type=pa.int32()),
            "b": pa.array(cols[1][0], mask=cols[1][1], type=pa.int32()),
        })
        timings = {k: [] for k in ("pyarrow_arrow_only", "pyarrow_with_to_pylist",
                                   "python_encode_arrow_table", "python_decode_output")}
        for r in range(reps + 1):
            t0 = time.perf_counter(); res = case_arrow(table); t1 = time.perf_counter()
            t2 = time.perf_counter(); res2 = case_arrow(table); lst = res2.to_pylist(); t3 = time.perf_counter()
            t4 = time.perf_counter(); payload = encode_arrow_table(fields, table); t5 = time.perf_counter()
            if r > 0:
                timings["pyarrow_arrow_only"].append(t1 - t0)
                timings["pyarrow_with_to_pylist"].append(t3 - t2)
                timings["python_encode_arrow_table"].append(t5 - t4)
        assert payload == batch.read_bytes(), "codec output differs from generated batch"
        # decode a real RSO1 produced by fused C
        tmp_out = Path(args.disk_dir) / "codec_ref.rso1"
        tmp_out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([args.fused_c, str(batch), str(tmp_out)], check=True)
        rso1 = tmp_out.read_bytes()
        for r in range(reps + 1):
            t0 = time.perf_counter(); status, _dt, vals = decode_output(rso1); t1 = time.perf_counter()
            if r > 0:
                timings["python_decode_output"].append(t1 - t0)
        tmp_out.unlink()
        assert status == 0 and vals == case_arrow(table).to_pylist()
        entry = {k: dict(stats(v), samples=[round(x, 6) for x in v]) for k, v in timings.items()}
        entry["python_codec_encode_plus_decode_median_sum"] = round(
            entry["python_encode_arrow_table"]["median"] + entry["python_decode_output"]["median"], 6
        )
        out[f"{kind}_{n}"] = entry
        print(f"pyarrow {kind}_{n}", {k: entry[k]["median"] for k in timings},
              "codec_sum=", entry["python_codec_encode_plus_decode_median_sum"], flush=True)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--fused-c", required=True)
    ap.add_argument("--copy", required=True)
    ap.add_argument("--proved-f29")
    ap.add_argument("--ebe6dfc")
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--repeats", type=int, default=9)
    ap.add_argument("--locations", nargs="+", default=["shm", "disk"], choices=["shm", "disk"])
    ap.add_argument("--shm-dir", default="/dev/shm/exp008_repro")
    ap.add_argument("--disk-dir", default=str(Path.cwd() / "exp008_disk"))
    ap.add_argument("--pyarrow", action="store_true")
    ap.add_argument("--pyarrow-repeats", type=int, default=9)
    ap.add_argument("--spark-src")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    engines = {"copy": args.copy, "fused_c": args.fused_c}
    if args.ebe6dfc:
        engines["ebe6dfc"] = args.ebe6dfc
    if args.proved_f29:
        engines["proved_f29"] = args.proved_f29

    report = {
        "experiment": "EXP-008",
        "source_commit": "Zu67/rattle-spark@f29e4c0cf6ab8949bb5a3bd3bb7583241867ca17",
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "command": " ".join([Path(sys.executable).name] + sys.argv),
        "protocol": {
            "trials": args.trials,
            "warmup_per_engine_per_trial": 1,
            "repeats_per_engine_per_trial": args.repeats,
            "interleaved": True,
            "order_rotated_each_trial": True,
            "timing": "wall clock around a fresh subprocess (time.perf_counter)",
        },
        "machine": {
            "hostname": platform.node(),
            "platform": platform.platform(),
            "cpu_model": cpu_model(),
            "cpu_count": os.cpu_count(),
            "loadavg_start": [round(x, 2) for x in os.getloadavg()],
            "python": sys.version.split()[0],
            "gcc": subprocess.run(["gcc", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
            if shutil.which("gcc") else None,
        },
        "binaries": {k: {"path": v, "sha256": sha256(Path(v))} for k, v in engines.items()},
        "batches": {p.name: sha256(p) for p in sorted(Path(args.data).glob("*.rsk1"))},
    }
    report.update(bench_files(args, engines))
    if args.pyarrow:
        if not args.spark_src:
            raise SystemExit("--pyarrow needs --spark-src (rattle-spark checkout at f29e4c0c)")
        report["pyarrow_and_python_codec"] = bench_pyarrow(args)
    report["machine"]["loadavg_end"] = [round(x, 2) for x in os.getloadavg()]
    Path(args.out).write_text(json.dumps(report, indent=1) + "\n")
    for d in (args.shm_dir,):
        shutil.rmtree(d, ignore_errors=True)
    print("wrote", args.out)


if __name__ == "__main__":
    main()
