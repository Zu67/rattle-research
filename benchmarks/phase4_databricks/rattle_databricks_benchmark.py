# Databricks notebook source
# MAGIC %md
# MAGIC # Rattle vs Spark / Photon / optimized C — Databricks benchmark
# MAGIC
# MAGIC Reproducible, self-contained benchmark comparing **standard Spark**, **Photon**, **verified Rattle**
# MAGIC (G2-B `compress_worker`, SHA-256 pinned) and **optimized C** (scalar branchless, scalar branchy,
# MAGIC AVX-512 branchless/branchy incl. 16-lane i32) on identical, seeded inputs.
# MAGIC
# MAGIC It separates four cost components (compile/verify, data movement, pure kernel, end-to-end),
# MAGIC verifies **actual** Photon execution from the physical plan, probes the hardware (CPU arch, SIMD flags,
# MAGIC compilers, native execution) and **flags unsupported comparisons honestly** instead of faking them.
# MAGIC
# MAGIC Every engine output is checked for exact equality (ordered SHA-256 for order-preserving engines,
# MAGIC order-insensitive canonical SHA-256 against Spark).

# COMMAND ----------

import base64
import ctypes
import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import zlib
from pathlib import Path

import numpy as np

try:
    import pyarrow as pa
    HAVE_PYARROW = True
except Exception:  # pragma: no cover
    pa = None
    HAVE_PYARROW = False

BENCH_VERSION = "0.2.0-phase4"

# COMMAND ----------

# ------------------------------- configuration ------------------------------

def _param(name, default):
    """Read a Databricks widget if present, else env var DBX_<NAME>, else default."""
    try:
        dbutils.widgets.text(name, str(default))  # noqa: F821
        v = dbutils.widgets.get(name)  # noqa: F821
        return v if v not in (None, "") else str(default)
    except Exception:
        return os.environ.get("DBX_" + name.upper(), str(default))

SEED = int(_param("seed", 20261220))
ROW_COUNTS = [int(x) for x in _param("row_counts", "1000000").split(",") if x.strip()]  # default 1M; pass "1000000,10000000" for 10M
WARMUP = int(_param("warmup", 1))
ITERS = int(_param("iters", 5))
NULL_RATE_A = float(_param("null_rate_a", 0.10))
NULL_RATE_B = float(_param("null_rate_b", 0.05))
FILTER_NULL_RATE = float(_param("filter_null_rate", 0.05))
STORAGE_FORMAT = _param("storage_format", "delta")  # delta or parquet
OUTPUT_DIR_PARAM = _param("output_dir", "")
QUICK = _param("quick", "false").lower() == "true"
if QUICK:
    ROW_COUNTS = [min(ROW_COUNTS[0], 200_000)]
    WARMUP, ITERS = 1, 3

# G2-B selectivity thresholds on values uniform in [-500000, 500000)
SELECTIVITIES = [("1pct", 490_000), ("10pct", 400_000), ("50pct", 0), ("90pct", -400_000)]

# Projection workloads (nullable). ANSI overflow -> error.
PROJ_WORKLOADS = {
    "P_ADD": "a + b",
    "P_SUB": "a - (b + 1)",
    "P_CASE": "CASE WHEN a IS NULL OR b IS NULL THEN NULL WHEN a > 100 AND b < 50 THEN a + b ELSE a - b END",
}
PROJ_SQL = {
    "P_ADD": "a + b",
    "P_SUB": "a - (b + 1)",
    "P_CASE": "CASE WHEN a IS NULL OR b IS NULL THEN NULL WHEN a > 100 AND b < 50 THEN a + b ELSE a - b END",
}

RESULTS = {
    "bench_version": BENCH_VERSION,
    "config": {
        "seed": SEED, "row_counts": ROW_COUNTS, "warmup": WARMUP, "iters": ITERS,
        "null_rate_a": NULL_RATE_A, "null_rate_b": NULL_RATE_B, "filter_null_rate": FILTER_NULL_RATE,
        "storage_format": STORAGE_FORMAT, "quick": QUICK,
    },
    "environment": {},
    "capabilities": {},
    "photon": {},
    "engines": {},
    "data": {},
    "measurements": [],
    "correctness": [],
    "unsupported": [],
    "notes": [],
}


def note_unsupported(component, reason, remediation):
    RESULTS["unsupported"].append({"component": component, "reason": reason, "remediation": remediation})
    print(f"[UNSUPPORTED] {component}: {reason} | remediation: {remediation}")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


PROGRESS = []
T_START = time.time()


def progress(msg):
    """Record cell/stage progress and persist it to the UC volume so a long run can be inspected."""
    PROGRESS.append({"t_s": round(time.time() - T_START, 1), "msg": str(msg)})
    log("[progress]", msg)
    try:
        base = STORAGE.get("base") if STORAGE.get("kind") == "uc_volume" else None
    except NameError:
        base = None
    if base:
        try:
            Path(base).mkdir(parents=True, exist_ok=True)
            (Path(base) / "progress_latest.json").write_text(json.dumps(PROGRESS, indent=0))
        except Exception:
            pass


log("benchmark version", BENCH_VERSION, "config", json.dumps(RESULTS["config"]))

# COMMAND ----------

# ------------------------------ hardware probe ------------------------------

def sh(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:
        return -1, f"{type(e).__name__}: {e}"


def cpu_flags():
    flags = set()
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("flags") or line.startswith("Features"):
                flags.update(line.split(":", 1)[1].split())
    except Exception:
        pass
    alias = {"avx512_vbmi2": "avx512vbmi2", "avx512_vpopcntdq": "avx512vpopcntdq", "avx512_vnni": "avx512vnni", "avx512_bitalg": "avx512bitalg"}
    for k, v in alias.items():
        if k in flags:
            flags.add(v)
    return flags


def cpu_model():
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name") or line.startswith("Model"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or "unknown"


def mem_total_gb():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal"):
                return round(int(line.split()[1]) / 1024 / 1024, 2)
    except Exception:
        pass
    return None


def affinity_cpus():
    try:
        return len(os.sched_getaffinity(0))
    except Exception:
        return os.cpu_count()


FLAGS = cpu_flags()
ENV = RESULTS["environment"]
ENV.update({
    "uname_m": platform.machine(),
    "platform": platform.platform(),
    "cpu_model": cpu_model(),
    "logical_cpus_visible": os.cpu_count(),
    "cpus_in_affinity": affinity_cpus(),
    "mem_total_gb": mem_total_gb(),
    "python": sys.version.split()[0],
    "numpy": np.__version__,
    "pyarrow": getattr(pa, "__version__", None),
    "simd": {k: (k in FLAGS) for k in ["avx2", "bmi2", "avx512f", "avx512vl", "avx512bw", "avx512dq", "avx512cd", "avx512vbmi", "avx512vbmi2", "avx512vpopcntdq"]},
    "is_x86_64": platform.machine() in ("x86_64", "amd64"),
    "is_aarch64": platform.machine() in ("aarch64", "arm64"),
})
rc, out = sh("lscpu")
ENV["lscpu"] = out.strip()[:3000] if rc == 0 else f"unavailable ({out.strip()[:200]})"
rc, out = sh(["gcc", "--version"])
ENV["gcc"] = out.splitlines()[0] if rc == 0 else None
rc, out = sh(["clang", "--version"])
ENV["clang"] = out.splitlines()[0] if rc == 0 else None
ENV["objdump"] = shutil.which("objdump") is not None
ENV["cc"] = "gcc" if ENV["gcc"] else ("clang" if ENV["clang"] else None)

# Spark / Databricks runtime info
try:
    spark  # noqa: F821  (injected by Databricks)
    HAVE_SPARK = True
except NameError:
    spark = None
    HAVE_SPARK = False

if HAVE_SPARK:
    ENV["spark_version"] = spark.version
    for k in ["spark.databricks.clusterUsageTags.sparkVersion", "spark.databricks.clusterUsageTags.clusterId"]:
        try:
            ENV[k] = spark.conf.get(k)
        except Exception as e:
            ENV[k] = f"unavailable ({type(e).__name__})"
    try:
        ENV["ansi_enabled"] = spark.conf.get("spark.sql.ansi.enabled")
    except Exception as e:
        ENV["ansi_enabled"] = f"unavailable ({type(e).__name__})"
    ENV["spark_connect"] = type(spark).__module__.startswith("pyspark.sql.connect")
ENV["databricks_runtime_version_env"] = os.environ.get("DATABRICKS_RUNTIME_VERSION")
ENV["is_serverless_env"] = os.environ.get("IS_SERVERLESS")
ENV["serverless_env_version"] = os.environ.get("DATABRICKS_SERVERLESS_ENVIRONMENT_VERSION") or os.environ.get("DATABRICKS_ENVIRONMENT_VERSION")
ENV["on_databricks"] = bool(os.environ.get("DATABRICKS_RUNTIME_VERSION") or os.environ.get("IS_SERVERLESS") or os.path.exists("/databricks"))

log(json.dumps(ENV, indent=1, default=str))

# COMMAND ----------

# --------------------- native execution capability probes --------------------

CAPS = RESULTS["capabilities"]
WORK = Path(tempfile.mkdtemp(prefix="rattle_dbx_bench_"))
CAPS["work_dir"] = str(WORK)

# 1. Can this Python process spawn subprocesses (shell access)?
rc, out = sh("echo subprocess_ok")
CAPS["subprocess"] = (rc == 0 and "subprocess_ok" in out)
CAPS["user"] = sh("id")[1].strip()[:200]

# 2. Can we execute a freshly written native binary from the work dir / tmp (noexec mounts)?
def probe_exec_from(d: Path):
    try:
        src = d / "probe_exec.c"
        exe = d / "probe_exec"
        src.write_text("int main(void){return 42;}\n")
        if not ENV["cc"]:
            return "no_compiler"
        rc, out = sh([ENV["cc"], "-O0", "-o", str(exe), str(src)])
        if rc != 0:
            return f"compile_failed: {out.strip()[:200]}"
        rc, out = sh([str(exe)])
        return "ok" if rc == 42 else f"exec_failed rc={rc} {out.strip()[:200]}"
    except Exception as e:
        return f"error {type(e).__name__}: {e}"

CAPS["native_exec_workdir"] = probe_exec_from(WORK)
shm = Path("/dev/shm")
CAPS["native_exec_dev_shm"] = probe_exec_from(shm) if shm.is_dir() and os.access(shm, os.W_OK) else "no /dev/shm"

# 3. ctypes loading of a shared library
def probe_ctypes():
    if not ENV["cc"]:
        return "no_compiler"
    try:
        src = WORK / "probe_so.c"
        so = WORK / "probe_so.so"
        src.write_text("int probe_add(int a, int b){return a+b;}\n")
        rc, out = sh([ENV["cc"], "-O2", "-shared", "-fPIC", "-o", str(so), str(src)])
        if rc != 0:
            return f"compile_failed: {out.strip()[:200]}"
        lib = ctypes.CDLL(str(so))
        return "ok" if lib.probe_add(2, 3) == 5 else "wrong_result"
    except Exception as e:
        return f"error {type(e).__name__}: {e}"

CAPS["ctypes_so"] = probe_ctypes()

# 4. memfd_create (needed by the Rattle worker IPC)
try:
    fd = os.memfd_create("probe", 0)
    os.close(fd)
    CAPS["memfd_create"] = "ok"
except Exception as e:
    CAPS["memfd_create"] = f"error {type(e).__name__}: {e}"

# 5. SIMD capability summary
S = ENV["simd"]
CAPS["avx512_available"] = bool(ENV["is_x86_64"] and S["avx512f"] and S["avx512vl"] and S["avx512bw"] and S["avx512dq"])
CAPS["avx2_available"] = bool(ENV["is_x86_64"] and S["avx2"])
if not CAPS["avx512_available"]:
    if ENV["is_aarch64"]:
        note_unsupported("AVX-512 C and verified Rattle kernels",
                         "host CPU architecture is aarch64 (ARM); AVX-512 and the x86-64 Rattle binary cannot run",
                         "Databricks serverless may schedule aarch64 or x86_64 and can change between runs: rerun until uname -m is x86_64, or run the native comparison on a fixed x86-64 AVX-512 host")
    else:
        note_unsupported("AVX-512 C and verified Rattle kernels",
                         "x86_64 host lacks avx512f/vl/bw/dq flags",
                         "use a host with AVX-512; scalar C, Spark and Photon still run; AVX2 is not a drop-in for vpcompress without AVX-512VL")

log(json.dumps(CAPS, indent=1))

# COMMAND ----------

# ------------------- embedded sources and verified Rattle artifact -----------
# Embedded (zlib + base64) so a single notebook import is fully reproducible, even
# though Free Edition restricts outbound internet to trusted domains.
#   c_compress_baseline.c : Zu67/rattle-columnar@main rattle_simd_compress/bench/c_compress_baseline.c (G2-B)
#   compress_worker       : verified G2-B worker, sha256 a3769992...4d6b (matches committed G2-B results meta)
C_COMPRESS_SRC_Z = (
    "eNrtV1lv20YQftevGMCoQUqiI54i4QNIXCMo4KSFDRdpgpagyJW0CLVUeeho4//eWV6iZNGxFElGGvNBFHfnnm9mZ4880qeM"
    "gP32/Z19++vdzeVV44j2IVv2BNuemYZtaLYtwpcvlWWq4rotIjFz/cQjcEZHI8rikLKT4UXjiDCP9iu7UezhbrpVXUOBfK3x"
    "qgk/k5iEKIJGMXXht8u3hgbCh9tr6eZGBBYwaUxCGni4F9EBGgEojwxICAPCSOjEQRjhEnyS9A5/2pC9xRNovmpEscOlUuZz"
    "bxNkRZ9iGLsDfDMyi4VyrRnZQ9qG6rcfiPBvA/BJWK4cI8BiWTEhiuEcBOHBhiikgkQ4OwNDw+hBDQ0KP62RPUr8GuGKrlmK"
    "1bUsXdV1TVYtRbu7vl7o0kwD1zu6pXdlTVMUVZNxP9OTWow/zVR+CziBYekdrWOapmWoWqdb0qY+cBuKcIgCcl5ccDUlhR8s"
    "UURx7k8RwVmNAPhrHVfha5hy5V8Fl6woud6QxEnIQJjx5TCN74z7LwgSfh2DoYpIed9oTALqcYzYWbKpoQllaoMkbiOc/iH4"
    "wSo5jwiqLFJeLmah4HtoeWdmEbXbtXpWt685XVfWy6BVONLQpBxN5Oj1dVPrGp7sEo3oPYunDONfMvaDEITcHK6qc4qvM2D4"
    "arUKe5Y0JEhVAfFxht3jCqr4g25+on/yeJZJSOAnkNMC6aB6EaS8XApT7teFTlW4AFX5UUPHPa8PXSVw2M7Od/g0MASIW3jz"
    "+vbq+pf3V7cg9EKHuUOfRBGGIfuYQ+Q6vhO2Ye3m698/SLqsiFzYLo3j7ZU7LDsn8GahOLMlNbtPfWztILjBaEx9TOiUxkOQ"
    "+iyQ4pAQaUJc7N6Yu7xXZ1l07UyEvfAmLd40ym7AsCGUdRySCE8eNwannW4XG/EQd4bLawtiDuGsI+YwbhRAyRemKZA2w1eh"
    "xuFUDmJnGUtTjiWHLhan0DovJIsCcl3kVosFnirdbnqao0vuFcGe7zzS8+88zDi+LMWxwlVmodVazcN9XbQ3GocwNcpyHQwd"
    "5klxwk+0y6IGwZR8B+eQaso+vnuHXZRhxD0a04A5PkzGPI/oQ/T3Sr6cyQzFPEdlZOJte4T6KUz4KGGP+IcdkVi2yZgbsgTg"
    "h0leyu8i7TzVLTDh7DzNN68Ls5q8UqmzUOoHjpfYEcX/gpDZlh5aTSwlFEbFSitH/pETfcaxasHvjsaDOLPa5pvCxGmjV1Wu"
    "jJBv2kU6IiwikuTOYqxQ07QNI+R0xJrKtu1egpmmeJYGmNaExYuxThwt1XoZjOdrL0qlvWwE4EHihB5S9uZpGY7Ex4A7f0Ht"
    "vlCbBX+l820P5e3gvNpWtwX2rht6ejcFhDk28xLRHMqfSciIHxUTzc5HOFXZyQiHaDsG2djbJKeun+TQ+h1OcniXWK787Fqx"
    "pvLTjZXKXyHe14iRqtlvq1XXTHK7ivT8Ow/zM09y2gaTXCVlfzw2yXlfn+QwGuZBklaeiopuLE5F/ChPRUTP3k7FTKmzUFqc"
    "ivi/OBULsqccjFxEeTCqSv04xwlrzkD09+Dj3AF6jPbUcW4VxZuOcy/Q3SN062a6LfF8mJnuQK0dQa4/oVvLxkOgf/z2di0b"
    "hwV97S3mG0EvG1XU44S5+3sMqlh3kXmsXz9yZ/mf9mv9a/26FsdbNOwX8O4NvFvcwn+Ujr3+El65gP8HPsqZsA=="
)
C_PROJ_SRC_Z = (
    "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"
    "YTv/B4U7mDk="
)
RATTLE_WORKER_Z = (
    "eNrsvQt8VNW1MD6TTGBMgmcioFFjHZtRY2PbSLSCg20mTMI+4QwPRaU+ER+lrfcWwwygYiWZGWE8HMVK1fbaFm/bW616tWoxIMpM"
    "EvJCJYCPiLUGfM1xtAZQEghkvrXW3ufMIwEft/3/vwfzS+ac2e+99t5rrb3W2mvfUaPU5litFuOTa/m+BX9Fc3lYlQgv7k2lqbJM"
    "tIyGb4dFsoyC37a0dNnPFdbMp12EW0W+w34qsp6OVL68keKN5wJr5jMtH7bVskaEZz8dRsU5jvTfOaKd9hzR/qznGkvm0+jfrPf9"
    "14+yfPWPTfx3iGZlP4stmU9b2tNO42exTJ1+iWVu9QXvrZ836jeHq8cq/o3PYDL5s/QujLZkwt3ol11kOiarHUZfjWlSkBWfJ56P"
    "CLjlp7UjvR8DVsvRz9HP0c/Rz9HP0c/Rz9HP0c/Rz9HP0c/Rz7/iI/a/xv5u2RVi25cVXvUafzqz07/Dn6uywh27RfFZ4d39/PlU"
    "VviCAf6MZoXPPSjyZYVbDon9ZnZ7RHhfVnivCLc8nFWvCH/p6Ofo5+jn6Ofo5+jn6Ofo5+jn6Ofo5+jn6Ofo5//izxEkAzkjqWKH"
    "LCm9eJZGOSdbp3ykT67FTuntI+ilv0r6L2r/l22PVaTP+bKFi/S2L91fy/9T7f8/vXybSO/4F6U/QjlfNM4Z689Ib8rdxNNpyO0M"
    "udjRAv6vKsD4HKVgRz9HP0c/Rz9HP0c/Rz9HP0c/X+XDtJBr5lAyKbvbpZVbXrNYLr7EM9tzCdP+4FoCwazd5kJedNPAZdFNA0Ve"
    "l521e13OjKAyDKrKCGIYNDcjaD5rD7mWCdZWhIZcK+AHRqzJjniEfsBLFF8G4aVbJGWCd66pfK+m8hMMmShC8H2+eK98S7/azoN6"
    "4WcSPpVvMe3ZEvz1ArLZrDyxERMz9bX48W/BMxyV7l4zHl7cm6TlD+BLbg8LDtrrO6CwIsiiRP7gqoIs0zXXy1gH/p5pxRKudDnU"
    "kKsVS4uEXHj0QHb/TWrcRMUrrgrZ/ZLUeKNIOlN2vyk1oh2CrP3YjiELmPttqdELmwFf+D3/NZVvKarLpURWuioo0bklTH2c11Se"
    "YOoGqgCazdTN8Zt2iJa3WUTLX7Dwlrsfoiz1GxWVF6SovLm+cKcUGp+LRRS6FBXGTg4edEjBhVB/ZVRRx8V8kXFRlozK7lh9n57I"
    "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"
    "BsAPAN5YRIEEwD9m/CmmAEwHKJ8x/sx3SPMbQ6xcgB+FdBLHA17ikOYPxzH8RorDdIxyKeCNC+XyfgXwlFK5f8kYz+YhwQ4BPZkP"
    "+OJbKP4axC8EvOA22T5ZMJ7NK1IcxEK5DXD/NyiwC/BKwDeDIVYJ+DJG57dBHpj9xuIDfgbir2U4THi8C7iP0QMTh2AWKD9g8SHD"
    "myD9xwB3V0F/CvhvAF8D+J8gnWcYH6op8BbE/zOjfwnFQZ0p+xg/aygAwzPlZYbDwJ3Nz7zJ6FkK4w7ADwKeXkeBe8BwPMzKVQ/8"
    "Z+MOJieAvwrpxE+Adt1IgeWAjwW8pIkCT7D5QMCVFgo8AvhVgG+CBH4MeBbgBSsc0nzODMDTV0G/DHR6AE+5i+LfgfiLAN98NwV+"
    "DngZ4IvvBb0N+B0s39UU6AT+LGflXUvxu9hwnZW3neK/YvPhrLwdFM8C/IcsfcDZfMvPGZ33w3gK0v8/gIc2OKR5uW0TsN0ezwcE"
    "m2G+Yh+j5wFZf77J+OOT7dhPAHc/SPEMaL9hls53KQ7moBJzAeiHjRQ4CPg4wBc/RIF2NuFS2bCsscnb3Fy2oqFpqbdp+vRl5bX1"
    "SnldXUPl9OmtXvSvYnl1NQ5AsWrv8qZmTs2blledlVM9NTMvIyO3XIrrraptqa1fMn167bLGusk3eysnL5o8i786dWpGRebU8uzs"
    "iury7PSpmRGyKWtoKiuvaGhqSc3NSa+orM6eVunN8k5D70WTX0vTqjKUjrep1ZuanZ2RMy0zI72yapo3p7o66xzozZmWnZeZVZWT"
    "mZ5XWVGZW21mVm3O1LKWhrKKVS3e5nMlrDq9vLIqKyuzPCe3OruyPP1cCMvLqc7LzcuoqM6smJaVlW4mrKK8pbKmrLq2rsXbVLak"
    "paw2i3MbvkjCs/Dv8paGpsnV6G9eXUNFeR3EKG/xRv9Glffc32FvlN3lbWrwVkX/YpNdZg3LW8oaqsuWeZc1NK1SmspbWuq8Zc21"
    "y6rKGH8Qd/nvMlR5UURCjBMj1dVWkPBljWV1LcOFogxqvOWNkQql6eG4QDXSI6rApuYWS3BKcw1qHZXLWSiWC/S/sbzSW1VWUVuP"
    "GAEh+C2R3Uu89d6m2koIbVpeP316dZPXW1bnreZZVZTXVzXUe6swsyvrymuXlS2tb1hRbw5urW2ubWnGmTQstQ8tb2qqbWWFq6mt"
    "x1hlnbe8qay+Abcc2xdbaqtW2Yc26qX3LlnmrW+ZPn15/bLyRgBbyyvLMdZc01Rbv1TOHedbRtKRuUQ4UeWtK1+FJNLIoYaWGm+T"
    "HL/J21Lb5LVIo7F8iRGura8iTboZFbyyJmKgWBnGGHXe+qoyVMHeWoEcgTskvKmhYZn8fvMKr7exrLa6rGq5176aUboty5tYRdcR"
    "ntagWGUV5ZVLLYrpXdbYsooUtll6p6V8qW3xW8qbWmzIxmnaE4dDqwxSXVUlsprLgYUUtHiNkB6J01hXVwZpyCEtTbXLLIqPKDNF"
    "JQFLvY0tNu2vvK52ST0vh6gZsC5oFmI21zWsqFslR8QJY46g1tPstQoSOG+Rtl5kCERABIqsdJWg66UC6jhiy7KGFqtWYV+ipV5v"
    "oxWOpQK91WIVRhShReiSpoYVRNTwDzsekSayyp5TiMViIUnQnKaGRsKJQpDlKgRESoJzqgErsxoEoD6Csau5palhVWp6eU5VZo63"
    "Oi8rNzsvLycH9eVNSJPXL1+GenGi5kiSy7MykQyjtFCHbh9lchYqdDnRCzZxcqYOm0zOVCEZuYctKpwzr3AhlFgrnFUCPwvnz/HM"
    "nydzAgeXylq3eNbCGwyQp7QMo4VzZHjRTQvny0jpolkLF8nQXE9REX+xuaa8CSuLUm3WQh1EsoEi3jLLs8hEHxWFGwpLFsk4VWBz"
    "PQtLLQNKC69fMH+OVUjRrNJFZaWebxTa17ZFSGVDfQvWIbYhU1pqlqPuyyJNJHxYoZfXW6W7sHCep3RRIeYFredKb10dVPFN9c3l"
    "1d7rETB5EYLqkQlbW1/PJSKKmEAUjY8MLiRGSDc3l5EGQdEG3ARwi6GUNuO+HlXcEh7cUtuAetYF8M0b2D8V3coKa0ZKspLYaKii"
    "mpdNrmyo8lrGW16BTbWyyhpv5VIsQpEi4w4HpXgOkaNNednyOpLyiqbyxkaiXaKhI7rYjBW49Q9LAyI4ylSBcdHF1k3mKFKNumS6"
    "qR0dd6OqCkZCVJExBd47h6eACUP05cKp2nLLcrSyrLx56bDxGxsaKxuW17fknkvK9sWzGzYJ0cuozVfW0OptqkYmgFKGzQ5qNZYR"
    "k509oAEMGmaUrShHhjn6j0yZMmSbIA1QVl6JG76CItajwQs2MYS3vC14tIx+1dajQUFZBSpeVTOOVF6FkmmqRT1wWSN+QiOyskYC"
    "4F8t5RWoFOnsRwb7kcl+ZLEfPHI2+5HDfkxjP3LZjzyeoJ40TzuDJ57BU8/gyWfw9DN4Bhk8hwyeRQbPI5PnkanTz/PI5Hlk8jwy"
    "eR6ZPI9MnkcmzyOT55HF88jieWTpTOJ5ZPE8sngeWTyPLJ5HFs8ji+cxlecxlecxlecxVa8JnsdUnsdUnsdUnsdUnsdUnkc2zyOb"
    "55HN88jmeWTr1c3zyOZ5ZPM8snke2TyPHJ5HDs8jh+eRw/PQ5S9HlymeRw7PI4fnkcPzmMbzmMbzmMbzmMbzmMbzmMbzmKYLLs9j"
    "Gs9jGs8jl+eRy/PI5Xnk8jxyeR65PI9cnkeu3jp4Hrk8jzyeRx7PI4/nkcfzyON55PE88ngeeTyPPL0JCm1Qb4TpeitM15thut4O"
    "0/WGmK63xHS9KabrbTFdb4zpem5ik9dzExq90OqFZi+0e6HhCy1faPp6269YXov7vnr2TOy/1vKmWjS8ZRhRduj3Eqa0Kxsa+eQY"
    "HvDq+LJGZEKzR6xg0ZAdGYXKFDxbMmVJ/fIpOMOqybVVypSqVfXNq5YpU2rKm2vIU/kypJYJ3NKkTEGjp3L8gH41VJW3lCtTWrwr"
    "W1A4+V3R3Ez+TSEkst/EfFWmoGQRjL5bmuh3Dfz6PD542jte2I/D1unZd7IhfozheTzskWfv+x3yN3s/FvJi++oYPhHC2Pthh/zt"
    "VuT9+TGG7yvwHhwhPMEpf29S5H32LH+WbhrsmWLvs32L7NsxjF+FLKCFvc8Thm+2Puo05M/Kfx2kyd9Pkb97Yg0ZuuXHQng/jgHp"
    "8neo0hHx/RvgfbZvjG9wh2+3I3L+N0KZ+Ptsnyp8p//F4Y70/s3G9+E8A/t2K5HzrzC+D/s3+bc78vv1Iu/FD9BfcxF9HG0jv61i"
    "3sKn5nlYr78gsvzcZ/P+g3+nMTcMI3//F8bSNxo="
)

C_COMPRESS_SRC = zlib.decompress(base64.b64decode(C_COMPRESS_SRC_Z)).decode()
C_PROJ_SRC = zlib.decompress(base64.b64decode(C_PROJ_SRC_Z)).decode()
RATTLE_WORKER_BYTES = zlib.decompress(base64.b64decode(RATTLE_WORKER_Z))

EXPECTED_SHA256 = {
    "c_compress_baseline.c": "551ac53725429a518f057f1f118ef8101b483c4cbdcdc44d51dfe9f363f1d504",
    "c_proj_baseline.c": "573db081acaca425ddcf49cbd11e01fbe81516e899f7540647ffe5500bdaab59",
    "compress_worker": "a376999233c69448fee71a1d99e2b50498d06d00ec28b0ef87d278bc44214d6b",
}
RATTLE_MANIFEST = {
    "artifact": "compress_worker",
    "sha256": EXPECTED_SHA256["compress_worker"],
    "source_repo": "Zu67/rattle-columnar",
    "source_path": "rattle_simd_compress/bench/worker/src/main.rt",
    "milestone": "G2-B (branchless verified AVX-512 batch filter, independent review approved 5fde5f83)",
    "target": "x86-64-v4+vbmi2+vnni+vpopcntdq (static-pie ELF x86-64)",
    "kernels": {"i64": "batch_filter_gt_i64 (a[i] > thresh, non-null dense column)", "i32": "batch_filter_gt_i32 (a[i] > thresh, non-null dense column)"},
    "verification": "rattle verdict -O3 passed when built by the G2-B benchmark; compress_worker total 2.90 s",
    "recorded_verify_timings_s": {
        "rattle_simd_lib_total": 4.06738114298787,
        "rattle_simd_compress_total": 3.767121647993917,
        "compress_worker_total": 2.8991567869961727,
        "compress_worker_verdict_O3": 1.251444392997655
    },
    "protocol": "stdin 24-byte request <op_fd, n, aux>; memfd shared buffers; ops 1/2 load+run, 11/12 cached compute-only, 21/22 dump",
}

EMBED_CHECK = {
    "c_compress_baseline.c": hashlib.sha256(C_COMPRESS_SRC.encode()).hexdigest() == EXPECTED_SHA256["c_compress_baseline.c"],
    "c_proj_baseline.c": hashlib.sha256(C_PROJ_SRC.encode()).hexdigest() == EXPECTED_SHA256["c_proj_baseline.c"],
    "compress_worker": hashlib.sha256(RATTLE_WORKER_BYTES).hexdigest() == EXPECTED_SHA256["compress_worker"],
}
log("embedded artifact integrity:", EMBED_CHECK)
assert all(EMBED_CHECK.values()), "embedded artifact checksum mismatch"

# COMMAND ----------

# ------------------------ timing helpers and statistics ----------------------

def summarize(samples_s):
    xs = sorted(float(x) * 1000.0 for x in samples_s)  # ms
    if not xs:
        return None
    def pct(p):
        if len(xs) == 1:
            return xs[0]
        k = (len(xs) - 1) * p
        f = math.floor(k)
        c = min(f + 1, len(xs) - 1)
        return xs[f] + (xs[c] - xs[f]) * (k - f)
    return {"median_ms": round(statistics.median(xs), 4), "iqr_ms": round(pct(0.75) - pct(0.25), 4),
            "min_ms": round(xs[0], 4), "samples": len(xs)}


def time_calls(fn, warmup=None, iters=None):
    warmup = WARMUP if warmup is None else warmup
    iters = ITERS if iters is None else iters
    for _ in range(warmup):
        fn()
    out = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t0)
    return out


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def canon_proj_hash(vals, valid):
    """Order-insensitive canonical hash of a nullable integer projection (NULL -> sentinel)."""
    v = np.where(np.asarray(valid, dtype=bool), np.asarray(vals, dtype=np.int64), np.int64(-(2**63))).astype("<i8")
    v.sort()
    return sha_bytes(v.tobytes())


def canon_filter_hash(vals):
    v = np.asarray(vals).astype(np.int64).astype("<i8")
    v.sort()
    return sha_bytes(v.tobytes())


def ordered_hash(vals, elem_bytes):
    dt = "<i8" if elem_bytes == 8 else "<i4"
    return sha_bytes(np.asarray(vals).astype(dt).tobytes())

# COMMAND ----------

# ------------------------------ build C baselines ----------------------------

C_LIBS = {}
BUILD = RESULTS["engines"].setdefault("c_build", {})


def compile_shared(src_path, out_path, extra):
    cmd = [ENV["cc"], "-O3", "-march=native", *extra, "-shared", "-fPIC", "-o", str(out_path), str(src_path)]
    t0 = time.perf_counter()
    rc, out = sh(cmd, timeout=300)
    dt = time.perf_counter() - t0
    return rc, out, dt, " ".join(cmd)


def vec_insn_count(path, symbol_prefix=None):
    if not ENV["objdump"]:
        return None
    rc, out = sh(["objdump", "-d", str(path)])
    if rc != 0:
        return None
    cnt = {"zmm": 0, "ymm": 0, "xmm": 0, "vpcompress": 0, "neon_asimd": 0, "sve": 0}
    cur_ok = symbol_prefix is None
    for line in out.splitlines():
        if line.endswith(">:") and "<" in line:
            name = line.split("<")[-1][:-2]
            cur_ok = symbol_prefix is None or name.startswith(symbol_prefix)
            continue
        if not cur_ok:
            continue
        for k in ("zmm", "ymm", "xmm"):
            if "%" + k in line:
                cnt[k] += 1
        if "vpcompress" in line:
            cnt["vpcompress"] += 1
        # aarch64: NEON/ASIMD operands are vN.<lanes>; SVE operands are zN./pN.
        if platform.machine() in ("aarch64", "arm64"):
            if re.search(r"\bv\d+\.(?:\d+)?[bhsd]\b", line):
                cnt["neon_asimd"] += 1
            if re.search(r"\bz\d+\.[bhsdq]\b", line):
                cnt["sve"] += 1
    return cnt


if ENV["cc"] and CAPS["ctypes_so"] == "ok":
    p_comp = WORK / "c_compress_baseline.c"
    p_proj = WORK / "c_proj_baseline.c"
    p_comp.write_text(C_COMPRESS_SRC)
    p_proj.write_text(C_PROJ_SRC)
    builds = [
        ("filter_vec", p_comp, WORK / "libfilter_vec.so", []),
        ("filter_novec", p_comp, WORK / "libfilter_novec.so", ["-fno-tree-vectorize"]),
        ("proj_scalar", p_proj, WORK / "libproj_scalar.so", ["-fno-tree-vectorize"]),
        ("proj_autovec", p_proj, WORK / "libproj_autovec.so", []),
    ]
    if CAPS["avx512_available"]:
        builds.append(("proj_avx512", p_proj, WORK / "libproj_avx512.so", ["-DDBX_HAVE_AVX512"]))
    for name, src, dst, extra in builds:
        rc, out, dt, cmd = compile_shared(src, dst, extra)
        BUILD[name] = {"ok": rc == 0, "compile_s": round(dt, 4), "cmd": cmd, "stderr": out.strip()[:500],
                       "sha256": sha_bytes(dst.read_bytes()) if rc == 0 else None}
        if rc == 0:
            C_LIBS[name] = ctypes.CDLL(str(dst))
            BUILD[name]["vec_insns"] = vec_insn_count(dst)
        else:
            note_unsupported(f"C baseline {name}", f"compile failed: {out.strip()[:200]}", "check compiler output")
    # If the host is x86 but the AVX-512 proj build failed for another reason, record it.
else:
    note_unsupported("optimized C baselines", f"no usable C compiler / ctypes shared-library loading (cc={ENV['cc']}, ctypes_so={CAPS['ctypes_so']})",
                     "install gcc via a supported path or run the native comparison on a host with gcc and dlopen")

# AVX-512 filter kernels live in the G2-B baseline compiled with -march=native; they SIGILL without AVX-512,
# so they are only bound when the CPU actually has AVX-512.
FILTER_AVX512_OK = CAPS["avx512_available"] and "filter_vec" in C_LIBS
PROJ_AVX512_OK = "proj_avx512" in C_LIBS
log(json.dumps(BUILD, indent=1))

# COMMAND ----------

# ----------------------- verified Rattle G2-B worker -------------------------

class CompressWorkerClient:
    """Client for the verified G2-B compress_worker (persistent process, memfd IPC)."""

    def __init__(self, binary: Path):
        self.fd = os.memfd_create("dbx_compress_worker", 0)
        os.set_inheritable(self.fd, True)
        self.proc = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, pass_fds=(self.fd,))

    def call(self, op: int, n: int, aux_u64: int = 0) -> int:
        op_fd = (op & 0xFFFF_FFFF) | ((self.fd & 0xFFFF_FFFF) << 32)
        self.proc.stdin.write(struct.pack("<QQQ", op_fd, n, aux_u64 & 0xFFFF_FFFF_FFFF_FFFF))
        self.proc.stdin.flush()
        resp = self.proc.stdout.read(8)
        if len(resp) != 8:
            raise RuntimeError("compress_worker exited unexpectedly")
        return struct.unpack("<Q", resp)[0]

    def stage_input(self, raw: bytes, n: int, elem_bytes: int):
        col_bytes = n * elem_bytes
        os.ftruncate(self.fd, col_bytes * 2)
        os.pwrite(self.fd, raw, 0)

    def read_output(self, w: int, n: int, elem_bytes: int) -> bytes:
        return os.pread(self.fd, w * elem_bytes, n * elem_bytes) if w > 0 else b""

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        finally:
            try:
                os.close(self.fd)
            except Exception:
                pass


RATTLE = {"available": False}
RESULTS["engines"]["rattle"] = RATTLE
ERR_SENTINEL = 0xFFFF_FFFF_FFFF_FFFF


def prepare_rattle():
    info = RATTLE
    info["manifest"] = RATTLE_MANIFEST
    sha = hashlib.sha256(RATTLE_WORKER_BYTES).hexdigest()
    info["sha256"] = sha
    info["sha256_matches_manifest"] = sha == RATTLE_MANIFEST["sha256"]
    if not info["sha256_matches_manifest"]:
        info["reason"] = "artifact SHA-256 does not match manifest"
        return
    if not (ENV["is_x86_64"] and CAPS["avx512_available"]):
        info["reason"] = f"requires x86_64 + AVX-512 (host {platform.machine()}, avx512={CAPS['avx512_available']})"
        note_unsupported("verified Rattle G2-B worker", info["reason"], "rerun on x86_64 AVX-512 hardware")
        return
    if CAPS["memfd_create"] != "ok":
        info["reason"] = f"memfd_create unavailable: {CAPS['memfd_create']}"
        note_unsupported("verified Rattle G2-B worker", info["reason"], "worker IPC needs memfd_create")
        return
    candidates = [WORK / "compress_worker", Path("/dev/shm") / f"compress_worker_{os.getpid()}"]
    last = None
    for dst in candidates:
        try:
            dst.write_bytes(RATTLE_WORKER_BYTES)
            os.chmod(dst, 0o755)
            t0 = time.perf_counter()
            cli = CompressWorkerClient(dst)
            # smoke test: 64 i64 values
            a = np.arange(64, dtype=np.int64) - 32
            cli.stage_input(a.tobytes(), 64, 8)
            w = cli.call(1, 64, 0)
            ok = w != ERR_SENTINEL and w == int((a > 0).sum())
            if ok:
                info.update({"available": True, "binary_path": str(dst), "spawn_and_smoke_s": round(time.perf_counter() - t0, 4)})
                info["client"] = cli
                return
            cli.close()
            last = f"smoke test failed (w={w})"
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
    info["reason"] = f"could not execute verified worker: {last}"
    note_unsupported("verified Rattle G2-B worker", info["reason"],
                     "native binary execution may be blocked (noexec mount or sandbox); copy to an executable directory or run outside serverless")


prepare_rattle()
log({k: v for k, v in RATTLE.items() if k not in ("client", "manifest")})

# COMMAND ----------

# ------------------------- deterministic data generation ---------------------
# Same seed + schema for every engine. Generated once per (N) with NumPy PCG64,
# written to Parquet with row ids, loaded by Spark into a Delta/Parquet table, and
# read back so the native engines consume exactly the bytes Spark stored.

def gen_proj(n, bits, seed):
    rng = np.random.default_rng(seed)
    dt = np.int32 if bits == 32 else np.int64
    a = rng.integers(-100_000, 100_000, n).astype(dt)
    b = rng.integers(-100_000, 100_000, n).astype(dt)
    va = rng.random(n) >= NULL_RATE_A
    vb = rng.random(n) >= NULL_RATE_B
    return a, va, b, vb


def gen_filter(n, bits, seed, null_rate):
    rng = np.random.default_rng(seed)
    dt = np.int32 if bits == 32 else np.int64
    a = rng.integers(-500_000, 500_000, n).astype(dt)
    va = rng.random(n) >= null_rate if null_rate > 0 else np.ones(n, dtype=bool)
    return a, va


def arrow_table_proj(a, va, b, vb):
    n = len(a)
    typ = pa.int32() if a.dtype == np.int32 else pa.int64()
    return pa.table({
        "rid": pa.array(np.arange(n, dtype=np.int64)),
        "a": pa.array(a, mask=~va, type=typ),
        "b": pa.array(b, mask=~vb, type=typ),
    })


def arrow_table_filter(a, va):
    n = len(a)
    typ = pa.int32() if a.dtype == np.int32 else pa.int64()
    return pa.table({"rid": pa.array(np.arange(n, dtype=np.int64)), "a": pa.array(a, mask=~va, type=typ)})


def input_fingerprint(arrays):
    h = hashlib.sha256()
    for x in arrays:
        x = np.ascontiguousarray(x)
        h.update(str(x.dtype).encode())
        h.update(x.tobytes())
    return h.hexdigest()


DATA = {}  # (kind, bits, n) -> dict
for n in ROW_COUNTS:
    for bits in (32, 64):
        a, va, b, vb = gen_proj(n, bits, SEED + 1000 * bits + 1)
        DATA[("proj", bits, n)] = {"a": a, "va": va, "b": b, "vb": vb,
                                  "fingerprint": input_fingerprint([a, va, b, vb])}
        for variant, nr in (("nonnull", 0.0), ("nullable", FILTER_NULL_RATE)):
            fa, fva = gen_filter(n, bits, SEED + 1000 * bits + (2 if variant == "nonnull" else 3), nr)
            DATA[("filter_" + variant, bits, n)] = {"a": fa, "va": fva, "fingerprint": input_fingerprint([fa, fva])}

RESULTS["data"]["generated_fingerprints"] = {"|".join(map(str, k)): v["fingerprint"] for k, v in DATA.items()}
log("generated datasets:", len(DATA))

# COMMAND ----------

# --------------------- locate storage visible to Spark -----------------------

STORAGE = {"kind": None, "base": None, "errors": []}
USER_NAME = None
if HAVE_SPARK:
    try:
        USER_NAME = spark.sql("SELECT current_user()").collect()[0][0]
    except Exception as e:
        STORAGE["errors"].append(f"current_user: {e}")


def _spark_can_write_read(base):
    """Check Spark can write and read a tiny parquet dataset at base."""
    p = f"{base}/probe_{int(time.time())}"
    df = spark.range(3).selectExpr("id AS rid", "CAST(id AS INT) AS a")
    df.write.mode("overwrite").parquet(p)
    c = spark.read.parquet(p).count()
    return c == 3


if HAVE_SPARK:
    candidates = []
    if OUTPUT_DIR_PARAM:
        candidates.append(("param", OUTPUT_DIR_PARAM))
    # UC volume first: on Free Edition serverless, files the Python process writes into
    # /Workspace/... are not visible to Spark in the same session (PATH_NOT_FOUND), while
    # files written into a UC volume are.
    candidates.append(("uc_volume", "/Volumesrattle_bench_vol/data"))
    if USER_NAME:
        candidates.append(("workspace_files", f"/Workspace/Users/{USER_NAME}/rattle_databricks_bench_data"))
    candidates.append(("local_tmp", f"file://{WORK}/spark_data"))
    candidates.append(("dbfs_tmp", "dbfs:/tmp/rattle_databricks_bench_data"))
    for kind, base in candidates:
        try:
            if kind == "uc_volume":
                spark.sql("CREATE VOLUME IF NOT EXISTS workspace.default.rattle_bench_vol").collect()
            if _spark_can_write_read(base):
                STORAGE.update({"kind": kind, "base": base})
                break
        except Exception as e:
            STORAGE["errors"].append(f"{kind} {base}: {type(e).__name__}: {str(e)[:300]}")
    log("spark storage:", STORAGE)

TABLES = {}  # key -> table name or path

# COMMAND ----------

# --------------- materialize identical inputs as Spark tables ----------------

def fs_put_bytes(path_local: Path, dest: str):
    """Copy a local file to dest (workspace path, dbfs, or file://)."""
    if dest.startswith("file:"):
        dest_p = Path(dest[7:])
    elif dest.startswith("dbfs:/"):
        dest_p = Path("/dbfs/" + dest[6:])
    else:
        dest_p = Path(dest)
    dest_p.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path_local, dest_p)
    return str(dest_p)


def write_table_from_arrow(tbl, name):
    """Write Arrow table to parquet in storage, load with Spark, save as Delta (or parquet). Returns (spark_df, info)."""
    import pyarrow.parquet as pq
    local_dir = WORK / f"src_{name}"
    local_dir.mkdir(parents=True, exist_ok=True)
    pq.write_table(tbl, local_dir / "part-00000.parquet", compression="snappy", row_group_size=1_000_000)
    dest = f"{STORAGE['base']}/src_{name}"
    fs_put_bytes(local_dir / "part-00000.parquet", f"{dest}/part-00000.parquet")
    src = spark.read.parquet(dest)
    fmt = STORAGE_FORMAT
    target = f"{STORAGE['base']}/tbl_{name}"
    try:
        src.write.mode("overwrite").format(fmt).save(target)
    except Exception as e:
        RESULTS["notes"].append(f"{fmt} write failed for {name} ({type(e).__name__}: {str(e)[:200]}); using parquet")
        fmt = "parquet"
        src.write.mode("overwrite").format(fmt).save(target)
    return target, fmt


if HAVE_SPARK and STORAGE["base"] and HAVE_PYARROW:
    for (kind, bits, n), d in DATA.items():
        name = f"{kind}_i{bits}_{n}"
        try:
            tbl = arrow_table_proj(d["a"], d["va"], d["b"], d["vb"]) if kind == "proj" else arrow_table_filter(d["a"], d["va"])
            target, fmt = write_table_from_arrow(tbl, name)
            d["spark_path"] = target
            d["spark_format"] = fmt
        except Exception as e:
            d["spark_error"] = f"{type(e).__name__}: {e}"
            log("table write failed", name, d["spark_error"][:300])
elif HAVE_SPARK:
    note_unsupported("Spark/Photon measurements", f"no writable storage visible to Spark or pyarrow missing (storage={STORAGE}, pyarrow={HAVE_PYARROW})",
                     "pass output_dir widget pointing at a writable UC volume, e.g. /Volumes/<catalog>/<schema>/<volume>/rattle_bench")

# COMMAND ----------

# -------- read back Spark-stored data so native engines use identical bytes --


def arrow_col(tbl, key):
    """Return a single pyarrow Array from a Table/RecordBatch column (ChunkedArray or Array)."""
    col = tbl.column(key) if not isinstance(key, int) else tbl.column(key)
    return col.combine_chunks() if isinstance(col, pa.ChunkedArray) else col


def _arrow_col_to_numpy(col, bits):
    col = col.combine_chunks() if isinstance(col, pa.ChunkedArray) else col
    dt = np.int32 if bits == 32 else np.int64
    valid = np.asarray(col.is_valid().to_numpy(zero_copy_only=False), dtype=bool) if col.null_count else np.ones(len(col), dtype=bool)
    vals = np.asarray(col.fill_null(0).to_numpy(zero_copy_only=False), dtype=dt)
    return vals.copy(), valid.copy()


READBACK = {}
if HAVE_SPARK and STORAGE["base"] and HAVE_PYARROW:
    for (kind, bits, n), d in DATA.items():
        if "spark_path" not in d:
            continue
        try:
            t0 = time.perf_counter()
            sdf = spark.read.format(d["spark_format"]).load(d["spark_path"]).orderBy("rid")
            at = sdf.toArrow()
            t_read = time.perf_counter() - t0
            idx = np.asarray(arrow_col(at, "rid").to_numpy(zero_copy_only=False))
            a2, va2 = _arrow_col_to_numpy(arrow_col(at, "a"), bits)
            same = np.array_equal(a2, np.where(d["va"], d["a"], 0)) and np.array_equal(va2, d["va"])
            if kind == "proj":
                b2, vb2 = _arrow_col_to_numpy(arrow_col(at, "b"), bits)
                same = same and np.array_equal(b2, np.where(d["vb"], d["b"], 0)) and np.array_equal(vb2, d["vb"])
                d["b"], d["vb"] = b2, vb2
            d["a"], d["va"] = a2, va2
            d["rid_sorted"] = bool(np.array_equal(idx, np.arange(n)))
            READBACK["|".join(map(str, (kind, bits, n)))] = {"identical_to_generated": bool(same), "rows": int(at.num_rows),
                                                             "readback_s": round(t_read, 4), "format": d["spark_format"]}
            if not same:
                log("WARNING: Spark readback differs from generated data for", kind, bits, n)
        except Exception as e:
            READBACK["|".join(map(str, (kind, bits, n)))] = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
RESULTS["data"]["spark_readback"] = READBACK
RESULTS["data"]["storage"] = STORAGE
log(json.dumps(READBACK, indent=1))

# COMMAND ----------

# ----------------------- physical plan capture + Photon ----------------------

import re

PHOTON_OP_RE = re.compile(r"\bPhoton[A-Z][A-Za-z]*")
SPARK_OP_HINTS = ["WholeStageCodegen", "Project ", "Filter ", "ColumnarToRow", "Scan parquet", "Scan delta", "BatchScan", "FileScan"]


def _df_for_sql(sql):
    return spark.sql(sql)


def capture_plan(sql):
    """Return dict of plan texts from every available mechanism.
    Classic PySpark exposes df._jdf.queryExecution().executedPlan(); Spark Connect
    (serverless) does not, so fall back to EXPLAIN FORMATTED / EXTENDED / COST."""
    plans = {}
    df = spark.sql(sql)
    # Force execution so the executed plan reflects AQE / runtime fallback decisions.
    # Use a no-return sink (noop / count) instead of df.collect(): collect() ships every
    # result row to the client over Spark Connect and dominated runtime on serverless.
    try:
        try:
            df.write.format("noop").mode("overwrite").save()
        except Exception:
            df.count()
    except Exception as e:
        plans["collect_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    try:
        plans["executedPlan_jdf"] = df._jdf.queryExecution().executedPlan().toString()
    except Exception as e:
        plans["executedPlan_jdf"] = None
        plans["executedPlan_jdf_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    for mode in ("formatted", "extended", "cost"):
        try:
            rows = spark.sql(f"EXPLAIN {mode.upper()} {sql}").collect()
            plans[f"explain_{mode}"] = "\n".join(str(r[0]) for r in rows)
        except Exception as e:
            plans[f"explain_{mode}"] = None
            plans[f"explain_{mode}_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    return plans


def classify_plan(plans):
    text = "\n".join(v for k, v in plans.items() if isinstance(v, str) and not k.endswith("_error"))
    photon_ops = sorted(set(PHOTON_OP_RE.findall(text)))
    spark_ops = sorted(set(h.strip() for h in SPARK_OP_HINTS if h in text))
    return {
        "photon_operators": photon_ops,
        "spark_operators_seen": spark_ops,
        "uses_photon": bool(photon_ops),
        "has_wholestagecodegen": "WholeStageCodegen" in text,
        "plan_chars": len(text),
    }


def photon_conf_state():
    out = {}
    for k in ("spark.databricks.photon.enabled",):
        try:
            out[k] = spark.conf.get(k)
        except Exception as e:
            out[k] = f"unreadable ({type(e).__name__}: {str(e)[:120]})"
    return out


PHOTON = RESULTS["photon"]
STD_SPARK_AVAILABLE = False
PHOTON_AVAILABLE = False

if HAVE_SPARK and STORAGE["base"]:
    sample_key = next((k for k in DATA if k[0] == "proj" and "spark_path" in DATA[k]), None)
    if sample_key:
        d = DATA[sample_key]
        spark.read.format(d["spark_format"]).load(d["spark_path"]).createOrReplaceTempView("probe_proj")
        probe_sql = "SELECT a + b AS result FROM probe_proj"
        PHOTON["conf_before"] = photon_conf_state()
        plans_default = capture_plan(probe_sql)
        PHOTON["default_mode"] = classify_plan(plans_default)
        PHOTON["default_mode_plan_excerpt"] = {k: (v[:2500] if isinstance(v, str) else v) for k, v in plans_default.items()}
        PHOTON_AVAILABLE = PHOTON["default_mode"]["uses_photon"]

        # Attempt to disable Photon for the standard-Spark comparison.
        attempt = {}
        try:
            spark.conf.set("spark.databricks.photon.enabled", "false")
            attempt["set_result"] = "accepted"
        except Exception as e:
            attempt["set_result"] = f"rejected ({type(e).__name__}: {str(e)[:250]})"
        try:
            spark.sql("SET spark.databricks.photon.enabled = false")
            attempt["sql_set_result"] = "accepted"
        except Exception as e:
            attempt["sql_set_result"] = f"rejected ({type(e).__name__}: {str(e)[:250]})"
        attempt["conf_after"] = photon_conf_state()
        plans_off = capture_plan(probe_sql)
        attempt["plan_after_disable"] = classify_plan(plans_off)
        attempt["plan_after_disable_excerpt"] = {k: (v[:2500] if isinstance(v, str) else v) for k, v in plans_off.items()}
        PHOTON["disable_attempt"] = attempt
        still_photon = attempt["plan_after_disable"]["uses_photon"]
        STD_SPARK_AVAILABLE = (not still_photon) and attempt["plan_after_disable"]["plan_chars"] > 0
        # remember which mode we are in now
        PHOTON["standard_spark_available_here"] = STD_SPARK_AVAILABLE
        PHOTON["photon_available_here"] = PHOTON_AVAILABLE
        if PHOTON_AVAILABLE and not STD_SPARK_AVAILABLE:
            note_unsupported(
                "standard Spark (Photon disabled) on this compute",
                "Photon stayed active after spark.conf.set('spark.databricks.photon.enabled','false') / SET; "
                "on Databricks serverless, Photon is enabled by the platform and spark.databricks.photon.enabled is not a user-settable serverless property",
                "run the standard-Spark leg on classic compute with 'Use Photon Acceleration' unchecked (runtime_engine=STANDARD), "
                "or on open-source Apache Spark on the same host; this notebook will run that leg automatically when launched there")
        if not PHOTON_AVAILABLE:
            RESULTS["notes"].append("Default mode shows no Photon operators: the default leg is recorded as 'spark_default'.")
        # restore: nothing to restore if set was rejected; if accepted, leave as-is for the std leg and re-enable later if possible.
        log(json.dumps({k: v for k, v in PHOTON.items() if not k.endswith("excerpt")}, indent=1, default=str))
else:
    log("Spark not available or no storage; skipping Photon probe")

# COMMAND ----------

# ----------------------------- native kernel wrappers ------------------------

VP = ctypes.c_void_p
SZ = ctypes.c_size_t


def bind(lib, name, argtypes, restype):
    f = getattr(lib, name)
    f.argtypes = argtypes
    f.restype = restype
    return f


def ptr(x):
    return x.ctypes.data


class ProjBufs:
    def __init__(self, d):
        self.a = np.ascontiguousarray(d["a"])
        self.b = np.ascontiguousarray(d["b"])
        self.va = np.ascontiguousarray(d["va"].astype(np.uint8))
        self.vb = np.ascontiguousarray(d["vb"].astype(np.uint8))
        self.n = len(self.a)
        self.o = np.zeros(self.n + 16, dtype=self.a.dtype)
        self.vo = np.zeros(self.n + 16, dtype=np.uint8)


def c_proj_engines(bits):
    """Return {engine_name: callable(kind, bufs)->status} for available C projection variants."""
    sfx = f"i{bits}"
    out = {}
    specs = []
    if "proj_scalar" in C_LIBS:
        specs.append(("c_scalar_novec", C_LIBS["proj_scalar"], "scalar"))
    if "proj_autovec" in C_LIBS:
        specs.append(("c_O3_native", C_LIBS["proj_autovec"], "scalar"))
    if PROJ_AVX512_OK:
        specs.append(("c_avx512_intrinsics", C_LIBS["proj_avx512"], "avx512"))
    for label, lib, variant in specs:
        fns = {}
        for kind in ("add", "sub", "case"):
            fns[kind] = bind(lib, f"proj_{kind}_{variant}_{sfx}", [VP] * 6 + [SZ], ctypes.c_int)

        def run(kind, bufs, fns=fns):
            return fns[kind](ptr(bufs.a), ptr(bufs.va), ptr(bufs.b), ptr(bufs.vb), ptr(bufs.o), ptr(bufs.vo), bufs.n)
        out[label] = run
    return out


class FiltBufs:
    def __init__(self, d):
        self.a = np.ascontiguousarray(d["a"])
        self.va = np.ascontiguousarray(d["va"].astype(np.uint8))
        self.n = len(self.a)
        self.o = np.zeros(self.n + 16, dtype=self.a.dtype)


def c_filter_engines(bits, nullable):
    """Filter engines. Non-null input: exact G2-B C baselines. Nullable input: validity-aware C variants."""
    sfx = f"i{bits}"
    ct = ctypes.c_int64 if bits == 64 else ctypes.c_int32
    out = {}
    if not nullable:
        if "filter_novec" in C_LIBS:
            for variant in ("branchless", "branchy"):
                f = bind(C_LIBS["filter_novec"], f"c_scalar_{variant}_{sfx}", [VP, ct, VP, SZ], SZ)
                out[f"c_scalar_{variant}"] = (lambda fb, thr, f=f: f(ptr(fb.a), thr, ptr(fb.o), fb.n))
        if FILTER_AVX512_OK:
            names = ["c_avx512_branchless_i64", "c_avx512_branchy_i64"] if bits == 64 else [
                "c_avx512_branchless_i32_8", "c_avx512_branchy_i32_8", "c_avx512_branchless_i32_16", "c_avx512_branchy_i32_16"]
            for nm in names:
                f = bind(C_LIBS["filter_vec"], nm, [VP, ct, VP, SZ], SZ)
                out[nm.replace("c_", "c_")] = (lambda fb, thr, f=f: f(ptr(fb.a), thr, ptr(fb.o), fb.n))
            # GCC auto-vectorized scalar? include branchless scalar from vectorized build too
            for variant in ("branchless", "branchy"):
                f = bind(C_LIBS["filter_vec"], f"c_scalar_{variant}_{sfx}", [VP, ct, VP, SZ], SZ)
                out[f"c_scalar_{variant}_vecbuild"] = (lambda fb, thr, f=f: f(ptr(fb.a), thr, ptr(fb.o), fb.n))
    else:
        if "proj_scalar" in C_LIBS:
            f = bind(C_LIBS["proj_scalar"], f"c_filter_nullable_scalar_{sfx}", [VP, VP, ct, VP, SZ], SZ)
            out["c_nullable_scalar"] = (lambda fb, thr, f=f: f(ptr(fb.a), ptr(fb.va), thr, ptr(fb.o), fb.n))
        if PROJ_AVX512_OK:
            nm = "c_filter_nullable_avx512_i64" if bits == 64 else "c_filter_nullable_avx512_i32_16"
            f = bind(C_LIBS["proj_avx512"], nm, [VP, VP, ct, VP, SZ], SZ)
            out["c_nullable_avx512"] = (lambda fb, thr, f=f: f(ptr(fb.a), ptr(fb.va), thr, ptr(fb.o), fb.n))
    return out


def decode_arrow_inputs_proj(d):
    """Simulate the Arrow -> native buffer decode (values + validity bytes). Returns (bufs, seconds)."""
    t0 = time.perf_counter()
    bufs = ProjBufs(d)
    return bufs, time.perf_counter() - t0

# COMMAND ----------

# ------------------------------ benchmark driver -----------------------------

MEAS = RESULTS["measurements"]
CORR = RESULTS["correctness"]


def add_meas(workload, n, engine, component, samples, extra=None):
    row = {"workload": workload, "n": n, "engine": engine, "component": component}
    s = summarize(samples) if isinstance(samples, list) else None
    if s:
        row.update(s)
    elif isinstance(samples, (int, float)):
        row.update({"median_ms": round(samples * 1000.0, 4), "iqr_ms": None, "samples": 1})
    else:
        row.update({"median_ms": None, "status": str(samples)})
    if extra:
        row.update(extra)
    MEAS.append(row)
    return row


def rotated(engine_fns, warmup, iters):
    """Rotated all-engine sampling: each round rotates the engine order. Returns {engine: [seconds]}."""
    names = list(engine_fns)
    res = {k: [] for k in names}
    for r in range(warmup + iters):
        order = names[r % len(names):] + names[: r % len(names)] if names else []
        for k in order:
            t0 = time.perf_counter()
            engine_fns[k]()
            dt = time.perf_counter() - t0
            if r >= warmup:
                res[k].append(dt)
    return res


# ---------------------------- Spark leg helpers ------------------------------

NOOP_STATE = {"method": None}


def spark_noop(df):
    """Execute the query without returning rows to the client (noop sink), falling back to count()."""
    if NOOP_STATE["method"] != "count":
        try:
            df.write.format("noop").mode("overwrite").save()
            NOOP_STATE["method"] = "noop_sink"
            return
        except Exception as e:
            NOOP_STATE["method"] = "count"
            NOOP_STATE["noop_error"] = f"{type(e).__name__}: {str(e)[:200]}"
            RESULTS["notes"].append("noop sink unavailable, using count() as the execution sink: " + NOOP_STATE["noop_error"])
    df.count()


def spark_view(d, name):
    spark.read.format(d["spark_format"]).load(d["spark_path"]).createOrReplaceTempView(name)


def set_photon(enabled):
    val = "true" if enabled else "false"
    try:
        spark.conf.set("spark.databricks.photon.enabled", val)
    except Exception:
        pass
    try:
        spark.sql(f"SET spark.databricks.photon.enabled = {val}")
    except Exception:
        pass


def spark_engine_modes():
    """Which Spark legs to run, based on the probe."""
    modes = []
    if PHOTON_AVAILABLE:
        modes.append("photon")
    if STD_SPARK_AVAILABLE:
        modes.append("standard_spark")
    if not modes:
        modes.append("spark_default")
    return modes


def run_spark_leg(mode, sql, materialize_arrow=True):
    """Measure one Spark SQL query. Returns dict of component samples and result Arrow table."""
    if mode == "photon":
        set_photon(True)
    elif mode == "standard_spark":
        set_photon(False)
    plans = capture_plan(sql)
    cls = classify_plan(plans)
    # cold first run (new plan each time is not guaranteed; recorded as first-execution latency)
    df = spark.sql(sql)
    t0 = time.perf_counter()
    spark_noop(df)
    cold = time.perf_counter() - t0
    warm = time_calls(lambda: spark_noop(spark.sql(sql)))
    warm_med = statistics.median(warm)
    e2e_arrow = time_calls(lambda: spark.sql(sql).toArrow()) if materialize_arrow else []
    # NOTE: .collect() returns Python Row objects and is very slow over Spark Connect for
    # millions of rows; time it with a single warmup + 2 samples only.
    collect_t = time_calls(lambda: spark.sql(sql).collect(), warmup=1, iters=min(2, ITERS))
    res = spark.sql(sql).toArrow()
    return {
        "plan": cls,
        "cold_first_s": cold,
        "warm_noop_s": warm,
        "cold_minus_warm_s": max(cold - warm_med, 0.0),
        "e2e_toarrow_s": e2e_arrow,
        "e2e_collect_s": collect_t,
        "result": res,
    }


def check_plan_for_mode(mode, cls):
    if mode == "photon":
        return "PASS" if cls["uses_photon"] else "FAIL: Photon operators absent"
    if mode == "standard_spark":
        return "PASS" if not cls["uses_photon"] else "FAIL: Photon still active"
    return "INFO: photon" if cls["uses_photon"] else "INFO: no photon"

# COMMAND ----------

# ----------------------------- projection suite ------------------------------

def proj_reference(kind, a, va, b, vb, bits):
    lo, hi = -(2 ** (bits - 1)), 2 ** (bits - 1) - 1
    A = a.astype(object) if bits == 64 else a.astype(np.int64)
    B = b.astype(object) if bits == 64 else b.astype(np.int64)
    v = va & vb
    if kind == "add":
        r = A + B
    elif kind == "sub":
        r = A - (B + 1)
    else:
        cond = (A > 100) & (B < 50)
        r = np.where(cond, A + B, A - B)
    return r, v


def run_projection_suite():
    for n in ROW_COUNTS:
        for bits in (32, 64):
            d = DATA[("proj", bits, n)]
            engines = c_proj_engines(bits)
            view = f"proj_i{bits}_{n}"
            if HAVE_SPARK and "spark_path" in d:
                spark_view(d, view)
            for wl, kind in (("P_ADD", "add"), ("P_SUB", "sub"), ("P_CASE", "case")):
                wlname = f"{wl}_i{bits}"
                progress(f"projection {wlname} n={n}")
                ref_hash = None
                # ---------- Spark legs ----------
                spark_hashes = {}
                if HAVE_SPARK and "spark_path" in d:
                    sql = f"SELECT {PROJ_SQL[wl]} AS result FROM {view}"
                    for mode in spark_engine_modes():
                        try:
                            r = run_spark_leg(mode, sql)
                            col = arrow_col(r["result"], 0)
                            vals, valid = _arrow_col_to_numpy(col, bits)
                            h = canon_proj_hash(vals, valid)
                            spark_hashes[mode] = h
                            status = check_plan_for_mode(mode, r["plan"])
                            extra = {"plan_check": status, "photon_operators": r["plan"]["photon_operators"],
                                     "spark_operators_seen": r["plan"]["spark_operators_seen"]}
                            add_meas(wlname, n, mode, "compile_planning_cold_minus_warm", r["cold_minus_warm_s"], extra)
                            add_meas(wlname, n, mode, "cold_first_execution", r["cold_first_s"], extra)
                            add_meas(wlname, n, mode, "kernel_plus_scan_warm_noop", r["warm_noop_s"], extra)
                            add_meas(wlname, n, mode, "end_to_end_toarrow", r["e2e_toarrow_s"], extra)
                            add_meas(wlname, n, mode, "end_to_end_collect_rows", r["e2e_collect_s"], extra)
                            mv = [max(x - y, 0.0) for x, y in zip(r["e2e_toarrow_s"], [statistics.median(r["warm_noop_s"])] * len(r["e2e_toarrow_s"]))]
                            add_meas(wlname, n, mode, "data_movement_toarrow_minus_warm_noop_estimate", mv,
                                     {"note": "estimate: end-to-end toArrow minus warm noop execution"})
                            if status.startswith("FAIL"):
                                RESULTS["notes"].append(f"{wlname} n={n} {mode}: {status}")
                        except Exception as e:
                            add_meas(wlname, n, mode, "error", f"{type(e).__name__}: {str(e)[:300]}")
                if spark_hashes:
                    ref_hash = next(iter(spark_hashes.values()))
                    for m, h in spark_hashes.items():
                        CORR.append({"workload": wlname, "n": n, "engine": m, "matches_reference": h == ref_hash})

                # ---------- native C legs ----------
                bufs, decode_s = decode_arrow_inputs_proj(d)
                fns = {}
                for label, run in engines.items():
                    fns[label] = (lambda run=run: run(kind, bufs))
                timings = rotated(fns, WARMUP, ITERS) if fns else {}
                for label, run in engines.items():
                    rc = run(kind, bufs)
                    h = canon_proj_hash(bufs.o[: bufs.n], bufs.vo[: bufs.n].astype(bool))
                    if ref_hash is None:
                        ref_hash = h
                    ok = (rc == 0) and (h == ref_hash)
                    CORR.append({"workload": wlname, "n": n, "engine": label, "matches_reference": bool(ok),
                                 "overflow_status": int(rc), "reference": "spark" if spark_hashes else "first native engine"})
                    add_meas(wlname, n, label, "kernel_cached", timings[label], {"correct": bool(ok)})
                    add_meas(wlname, n, label, "data_movement_decode_buffers", decode_s)
                    bname = {"c_scalar_novec": "proj_scalar", "c_O3_native": "proj_autovec", "c_avx512_intrinsics": "proj_avx512"}[label]
                    add_meas(wlname, n, label, "compile_gcc", BUILD.get(bname, {}).get("compile_s"))
                    k = statistics.median(timings[label])
                    add_meas(wlname, n, label, "end_to_end_cached_source_estimate", k + decode_s,
                             {"note": "decode Arrow buffers + kernel; excludes Spark read"})

                # ---------- verified Rattle projection ----------
                CORR.append({"workload": wlname, "n": n, "engine": "rattle_verified", "matches_reference": None,
                             "status": "NOT RUN: no verdict-checked Rattle projection artifact bundled (G1-B SQL-to-SIMD lowering is still on open PR #10; CASE/INT64 tile proofs open)"})
                note_unsupported(f"verified Rattle projection {wlname}",
                                 "no shipped, verdict-checked projection binary with a stable C/IPC ABI is available to bundle",
                                 "after PR #10 merges, export the proved kernel + manifest and add an adapter here") if n == ROW_COUNTS[0] and bits == 32 else None
                log(f"done {wlname} n={n}")


run_projection_suite()

# COMMAND ----------

# ------------------------------- filter suite --------------------------------

def spark_arrow_input_load_time(d):
    """Time Spark table -> driver Arrow for the input columns (data movement out of Spark)."""
    samples = []
    for i in range(max(3, ITERS // 3)):
        t0 = time.perf_counter()
        spark.read.format(d["spark_format"]).load(d["spark_path"]).toArrow()
        samples.append(time.perf_counter() - t0)
    return samples


def run_filter_suite():
    rattle_cli = RATTLE.get("client") if RATTLE.get("available") else None
    for n in ROW_COUNTS:
        for bits in (32, 64):
            eb = bits // 8
            dt = np.int64 if bits == 64 else np.int32
            for variant in ("nonnull", "nullable"):
                d = DATA[("filter_" + variant, bits, n)]
                nullable = variant == "nullable"
                view = f"filt_{variant}_i{bits}_{n}"
                if HAVE_SPARK and "spark_path" in d:
                    spark_view(d, view)
                spark_load = None
                for sel_name, thr in SELECTIVITIES:
                    wlname = f"F_{variant}_i{bits}_{sel_name}"
                    progress(f"filter {wlname} n={n}")
                    ref_canon = None
                    ref_ordered = None
                    expected = d["a"][(d["a"] > thr) & d["va"]]
                    ref_ordered = ordered_hash(expected, eb)
                    ref_canon = canon_filter_hash(expected)

                    # ---------- Spark legs ----------
                    if HAVE_SPARK and "spark_path" in d:
                        sql = f"SELECT a FROM {view} WHERE a > {thr}"
                        for mode in spark_engine_modes():
                            try:
                                r = run_spark_leg(mode, sql)
                                col = arrow_col(r["result"], 0)
                                vals = np.asarray(col.to_numpy(zero_copy_only=False))
                                h = canon_filter_hash(vals)
                                status = check_plan_for_mode(mode, r["plan"])
                                extra = {"plan_check": status, "photon_operators": r["plan"]["photon_operators"],
                                         "spark_operators_seen": r["plan"]["spark_operators_seen"]}
                                CORR.append({"workload": wlname, "n": n, "engine": mode, "matches_reference": h == ref_canon,
                                             "rows": int(len(vals)), "expected_rows": int(len(expected)),
                                             "note": "Spark output order is not guaranteed; order-insensitive canonical hash"})
                                add_meas(wlname, n, mode, "compile_planning_cold_minus_warm", r["cold_minus_warm_s"], extra)
                                add_meas(wlname, n, mode, "cold_first_execution", r["cold_first_s"], extra)
                                add_meas(wlname, n, mode, "kernel_plus_scan_warm_noop", r["warm_noop_s"], extra)
                                add_meas(wlname, n, mode, "end_to_end_toarrow", r["e2e_toarrow_s"], extra)
                                add_meas(wlname, n, mode, "end_to_end_collect_rows", r["e2e_collect_s"], extra)
                                med_warm = statistics.median(r["warm_noop_s"])
                                add_meas(wlname, n, mode, "data_movement_toarrow_minus_warm_noop_estimate",
                                         [max(x - med_warm, 0.0) for x in r["e2e_toarrow_s"]],
                                         {"note": "estimate"})
                                if status.startswith("FAIL"):
                                    RESULTS["notes"].append(f"{wlname} n={n} {mode}: {status}")
                            except Exception as e:
                                add_meas(wlname, n, mode, "error", f"{type(e).__name__}: {str(e)[:300]}")
                        if spark_load is None:
                            try:
                                spark_load = spark_arrow_input_load_time(d)
                            except Exception as e:
                                spark_load = None
                                RESULTS["notes"].append(f"spark input toArrow failed: {type(e).__name__}: {str(e)[:200]}")

                    # ---------- native C legs ----------
                    t0 = time.perf_counter()
                    fb = FiltBufs(d)
                    decode_s = time.perf_counter() - t0
                    ceng = c_filter_engines(bits, nullable)
                    timings = rotated({k: (lambda f=f: f(fb, thr)) for k, f in ceng.items()}, WARMUP, ITERS) if ceng else {}
                    for label, f in ceng.items():
                        w = int(f(fb, thr))
                        h = ordered_hash(fb.o[:w], eb)
                        ok = h == ref_ordered and w == len(expected)
                        CORR.append({"workload": wlname, "n": n, "engine": label, "matches_reference": bool(ok), "rows": w})
                        add_meas(wlname, n, label, "kernel_cached", timings[label], {"correct": bool(ok)})
                        add_meas(wlname, n, label, "data_movement_decode_buffers", decode_s)
                        if spark_load:
                            add_meas(wlname, n, label, "data_movement_spark_table_to_arrow", spark_load)
                        bname = "filter_novec" if "scalar" in label and "vecbuild" not in label else ("proj_scalar" if label == "c_nullable_scalar" else ("proj_avx512" if label == "c_nullable_avx512" else "filter_vec"))
                        add_meas(wlname, n, label, "compile_gcc", BUILD.get(bname, {}).get("compile_s"))
                        mv = decode_s + (statistics.median(spark_load) if spark_load else 0.0)
                        add_meas(wlname, n, label, "end_to_end_from_spark_table_estimate", statistics.median(timings[label]) + mv,
                                 {"note": "Spark table -> Arrow + decode + kernel" if spark_load else "decode + kernel (Spark unavailable)"})

                    # ---------- verified Rattle ----------
                    if nullable:
                        CORR.append({"workload": wlname, "n": n, "engine": "rattle_verified_g2b", "matches_reference": None,
                                     "status": "NOT RUN: G2-B compress_worker contract is a non-null dense column (WHERE a > thresh on nullable input is only run for C/Spark)"})
                    elif rattle_cli is None:
                        CORR.append({"workload": wlname, "n": n, "engine": "rattle_verified_g2b", "matches_reference": None,
                                     "status": "NOT RUN: " + str(RATTLE.get("reason", "unavailable"))})
                    else:
                        try:
                            op_load, op_cached, op_dump = (1, 11, 21) if bits == 64 else (2, 12, 22)
                            thr_u = int(thr) & 0xFFFF_FFFF_FFFF_FFFF
                            # data movement: copy input column into memfd
                            raw = np.ascontiguousarray(d["a"]).tobytes()
                            mv = []
                            for _ in range(ITERS):
                                t0 = time.perf_counter()
                                rattle_cli.stage_input(raw, n, eb)
                                mv.append(time.perf_counter() - t0)
                            rattle_cli.stage_input(raw, n, eb)
                            w = rattle_cli.call(op_load, n, thr_u)
                            if w == ERR_SENTINEL:
                                raise RuntimeError("worker error sentinel on load")
                            cached = time_calls(lambda: rattle_cli.call(op_cached, n))
                            # end-to-end: stage + load/run + read output back
                            e2e = []
                            for _ in range(ITERS):
                                t0 = time.perf_counter()
                                rattle_cli.stage_input(raw, n, eb)
                                ww = rattle_cli.call(op_load, n, thr_u)
                                _ = rattle_cli.read_output(ww, n, eb)
                                e2e.append(time.perf_counter() - t0)
                            wd = rattle_cli.call(op_dump, n)
                            out = np.frombuffer(rattle_cli.read_output(wd, n, eb), dtype=dt)
                            ok = wd == len(expected) and ordered_hash(out, eb) == ref_ordered
                            CORR.append({"workload": wlname, "n": n, "engine": "rattle_verified_g2b", "matches_reference": bool(ok),
                                         "rows": int(wd), "sha256_matches_manifest": RATTLE.get("sha256_matches_manifest")})
                            add_meas(wlname, n, "rattle_verified_g2b", "kernel_cached", cached, {"correct": bool(ok),
                                     "note": "includes one stdin/stdout pipe round-trip per call (same as G2-B protocol)"})
                            add_meas(wlname, n, "rattle_verified_g2b", "data_movement_stage_memfd", mv)
                            if spark_load:
                                add_meas(wlname, n, "rattle_verified_g2b", "data_movement_spark_table_to_arrow", spark_load)
                            add_meas(wlname, n, "rattle_verified_g2b", "end_to_end_worker", e2e)
                            vt = RATTLE_MANIFEST["recorded_verify_timings_s"]
                            add_meas(wlname, n, "rattle_verified_g2b", "verify_recorded_not_live", None,
                                     {"recorded_total_s": round(sum([vt["rattle_simd_lib_total"], vt["rattle_simd_compress_total"], vt["compress_worker_total"]]), 3),
                                      "note": "verification is not re-run here (Rattle toolchain not shipped to Databricks); SHA-256 pins the verified binary"})
                        except Exception as e:
                            add_meas(wlname, n, "rattle_verified_g2b", "error", f"{type(e).__name__}: {str(e)[:300]}")
                    log(f"done {wlname} n={n} matched={len(expected)}")


run_filter_suite()

# COMMAND ----------

# ---------------- Phase 4: DuckDB and PyArrow baselines on the same workloads ---------------
# Added for the final research charter, Phase 4 (real-world validation). Runs the exact same
# projection and filter workloads, on the exact same Spark-written tables / read-back arrays,
# through DuckDB (SQL, in-process) and PyArrow (compute kernels), and checks every output
# against the same reference used for Photon and C (order-insensitive canonical SHA-256 plus
# exact row counts, and exact Arrow result dtype).
#
# Timing scopes (medians over ITERS samples after WARMUP warmups):
#   *_from_spark_table : read the Spark table (Delta/Parquet on the UC volume) + compute + Arrow result
#   *_in_memory_arrow  : compute on the already-materialized Arrow input + Arrow result
# Photon end_to_end_toarrow = SQL on the same table + .toArrow(); C end_to_end_from_spark_table_estimate
# = Spark table -> Arrow + decode + kernel.

import importlib

DUCK = {"available": False}
try:
    duckdb = importlib.import_module("duckdb")
    DUCK.update({"available": True, "install": "preinstalled"})
except Exception as e:
    _errs = [f"import: {type(e).__name__}: {str(e)[:200]}"]
    for _cmd in ([sys.executable, "-m", "pip", "install", "--quiet", "duckdb"],
                 ["uv", "pip", "install", "--quiet", "--python", sys.executable, "duckdb"]):
        try:
            _rc, _out = sh(_cmd, timeout=600)
            _errs.append(f"{' '.join(_cmd)} -> rc={_rc} {str(_out).strip()[-300:]}")
            duckdb = importlib.import_module("duckdb")
            DUCK.update({"available": True, "install": "installed at runtime: " + " ".join(_cmd)})
            break
        except Exception as e2:
            _errs.append(f"{' '.join(_cmd)} -> {type(e2).__name__}: {str(e2)[:200]}")
    DUCK["attempts"] = _errs
if DUCK["available"]:
    DUCK["version"] = duckdb.__version__
DUCK["pyarrow_version"] = pa.__version__ if HAVE_PYARROW else None
RESULTS["engines"]["duckdb_pyarrow"] = DUCK
log("duckdb/pyarrow availability:", json.dumps(DUCK))
if not DUCK["available"]:
    note_unsupported("DuckDB baseline", "duckdb not importable and runtime install failed: " + " | ".join(DUCK.get("attempts", [])),
                     "preinstall duckdb in the serverless environment")

try:
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    HAVE_PC = HAVE_PYARROW
except Exception:
    pc = None
    HAVE_PC = False


def _strict_proj_check(col, bits, ref_hash):
    """Exact check: dtype must equal the workload integer type; values+NULLs must match canonically."""
    want = pa.int32() if bits == 32 else pa.int64()
    dtype_ok = col.type == want
    vals, valid = _arrow_col_to_numpy(col, bits)
    h = canon_proj_hash(vals, valid)
    return bool(dtype_ok and h == ref_hash), {"dtype": str(col.type), "dtype_ok": bool(dtype_ok),
                                              "rows": int(len(col)), "nulls": int(col.null_count)}


def _strict_filter_check(col, bits, ref_hash, expected_rows):
    want = pa.int32() if bits == 32 else pa.int64()
    dtype_ok = col.type == want
    vals = np.asarray(col.fill_null(0).to_numpy(zero_copy_only=False)) if col.null_count else np.asarray(col.to_numpy(zero_copy_only=False))
    h = canon_filter_hash(vals)
    return bool(dtype_ok and h == ref_hash and len(vals) == expected_rows and col.null_count == 0), {
        "dtype": str(col.type), "dtype_ok": bool(dtype_ok), "rows": int(len(vals)), "expected_rows": int(expected_rows),
        "nulls": int(col.null_count)}


def _duck_conn(threads=None):
    c = duckdb.connect()
    if threads is not None:
        c.execute(f"SET threads TO {int(threads)}")
    return c


def _duck_arrow(con, sql):
    res = con.execute(sql)
    try:
        return res.to_arrow_table()
    except AttributeError:
        return res.fetch_arrow_table()


def _pa_proj(kind, a, b):
    if kind == "add":
        return pc.add_checked(a, b)
    if kind == "sub":
        return pc.subtract_checked(a, pc.add_checked(b, pa.scalar(1, type=b.type)))
    cond = pc.and_(pc.greater(a, 100), pc.less(b, 50))
    return pc.if_else(cond, pc.add_checked(a, b), pc.subtract_checked(a, b))



DUCK_SOURCES = {}


def _duck_bind_table(con, d):
    """Bind view t to the same table Spark queries. Prefer the Delta/Parquet table itself; if the
    Delta extension cannot be loaded (e.g. no outbound network), fall back to the identical
    snappy Parquet source files Spark loaded into that table, and record which source was used."""
    path = d["spark_path"]
    fmt = d["spark_format"]
    key = path
    if fmt == "delta":
        try:
            con.execute(f"CREATE VIEW t AS SELECT * FROM delta_scan('{path}')")
            DUCK_SOURCES[key] = "delta_scan(spark table)"
            return
        except Exception as e:
            DUCK_SOURCES[key] = f"delta_scan failed ({type(e).__name__}: {str(e)[:160]}); "
    files = _local_parquet_for(d)
    if fmt != "delta":
        try:
            con.execute(f"CREATE VIEW t AS SELECT * FROM read_parquet('{path}/*.parquet')")
            DUCK_SOURCES[key] = "read_parquet(spark parquet table)"
            return
        except Exception as e:
            DUCK_SOURCES[key] = f"read_parquet table failed ({type(e).__name__}: {str(e)[:160]}); "
    if not files:
        raise RuntimeError("no readable source for DuckDB: " + str(DUCK_SOURCES.get(key)))
    lst = ", ".join("'" + f + "'" for f in files)
    con.execute(f"CREATE VIEW t AS SELECT * FROM read_parquet([{lst}])")
    DUCK_SOURCES[key] = DUCK_SOURCES.get(key, "") + "read_parquet(identical Parquet source loaded by Spark)"


RESULTS["engines"]["duckdb_table_sources"] = DUCK_SOURCES

def run_phase4_duck_pyarrow_suite():
    duck_threads = None
    if DUCK["available"]:
        try:
            _c = _duck_conn()
            duck_threads = int(_c.execute("SELECT current_setting('threads')").fetchone()[0])
            DUCK["default_threads"] = duck_threads
            DUCK["explain_examples"] = {}
            _c.close()
        except Exception as e:
            DUCK["threads_error"] = str(e)[:200]
    for n in ROW_COUNTS:
        for bits in (32, 64):
            # ======================= projections =======================
            d = DATA[("proj", bits, n)]
            path = d.get("spark_path")
            fmt = d.get("spark_format")
            for wl, kind in (("P_ADD", "add"), ("P_SUB", "sub"), ("P_CASE", "case")):
                wlname = f"{wl}_i{bits}"
                progress(f"phase4 duckdb/pyarrow projection {wlname} n={n}")
                ref_vals, ref_valid = proj_reference(kind, d["a"], d["va"], d["b"], d["vb"], bits)
                ref_hash = canon_proj_hash(np.asarray(ref_vals, dtype=object) if bits == 64 else ref_vals, ref_valid)
                sql_expr = PROJ_SQL[wl]

                # ---- DuckDB ----
                if DUCK["available"]:
                    for scope, threads in (("duckdb", None), ("duckdb_threads1", 1)):
                        try:
                            con = _duck_conn(threads)
                            if path:
                                _duck_bind_table(con, d)
                                q_tbl = f"SELECT {sql_expr} AS result FROM t"
                                if "explain" not in DUCK or wlname not in DUCK.get("explain_examples", {}):
                                    try:
                                        DUCK.setdefault("explain_examples", {})[f"{scope}:{wlname}"] = "\n".join(
                                            str(r[-1]) for r in con.execute("EXPLAIN " + q_tbl).fetchall())[:1500]
                                    except Exception:
                                        pass
                                tbl_s = time_calls(lambda: _duck_arrow(con, q_tbl))
                                out = _duck_arrow(con, q_tbl)
                                ok, info = _strict_proj_check(arrow_col(out, 0), bits, ref_hash)
                                CORR.append({"workload": wlname, "n": n, "engine": scope + "_from_spark_table",
                                             "matches_reference": ok, **info})
                                add_meas(wlname, n, scope, "from_spark_table_to_arrow", tbl_s, {"correct": ok})
                            # in-memory: same Arrow input registered zero-copy
                            at = arrow_table_proj(d["a"], d["va"], d["b"], d["vb"])
                            con.register("m", at)
                            q_mem = f"SELECT {sql_expr} AS result FROM m"
                            mem_s = time_calls(lambda: _duck_arrow(con, q_mem))
                            out = _duck_arrow(con, q_mem)
                            ok, info = _strict_proj_check(arrow_col(out, 0), bits, ref_hash)
                            CORR.append({"workload": wlname, "n": n, "engine": scope + "_in_memory_arrow",
                                         "matches_reference": ok, **info})
                            add_meas(wlname, n, scope, "in_memory_arrow_to_arrow", mem_s, {"correct": ok})
                            con.close()
                        except Exception as e:
                            add_meas(wlname, n, scope, "error", f"{type(e).__name__}: {str(e)[:300]}")
                            CORR.append({"workload": wlname, "n": n, "engine": scope, "matches_reference": False,
                                         "error": f"{type(e).__name__}: {str(e)[:300]}"})

                # ---- PyArrow ----
                if HAVE_PC:
                    try:
                        at = arrow_table_proj(d["a"], d["va"], d["b"], d["vb"])
                        a_arr, b_arr = arrow_col(at, "a"), arrow_col(at, "b")
                        mem_s = time_calls(lambda: _pa_proj(kind, a_arr, b_arr))
                        out = _pa_proj(kind, a_arr, b_arr)
                        ok, info = _strict_proj_check(out, bits, ref_hash)
                        CORR.append({"workload": wlname, "n": n, "engine": "pyarrow_in_memory_arrow", "matches_reference": ok, **info})
                        add_meas(wlname, n, "pyarrow", "in_memory_arrow_to_arrow", mem_s, {"correct": ok})
                        src_files = _local_parquet_for(d)
                        if src_files:
                            def _read_compute():
                                t = pq.read_table(src_files)
                                return _pa_proj(kind, arrow_col(t, "a"), arrow_col(t, "b"))
                            rd_s = time_calls(_read_compute)
                            out = _read_compute()
                            ok, info = _strict_proj_check(out, bits, ref_hash)
                            CORR.append({"workload": wlname, "n": n, "engine": "pyarrow_from_source_parquet",
                                         "matches_reference": ok, "source": src_files, **info})
                            add_meas(wlname, n, "pyarrow", "from_source_parquet_to_arrow", rd_s,
                                     {"correct": ok, "note": "reads the snappy Parquet source that Spark loaded into the table"})
                    except Exception as e:
                        add_meas(wlname, n, "pyarrow", "error", f"{type(e).__name__}: {str(e)[:300]}")
                        CORR.append({"workload": wlname, "n": n, "engine": "pyarrow", "matches_reference": False,
                                     "error": f"{type(e).__name__}: {str(e)[:300]}"})

            # ======================= filters =======================
            for variant in ("nonnull", "nullable"):
                d = DATA[("filter_" + variant, bits, n)]
                path = d.get("spark_path")
                fmt = d.get("spark_format")
                for sel_name, thr in SELECTIVITIES:
                    wlname = f"F_{variant}_i{bits}_{sel_name}"
                    progress(f"phase4 duckdb/pyarrow filter {wlname} n={n}")
                    expected = d["a"][(d["a"] > thr) & d["va"]]
                    ref_canon = canon_filter_hash(expected)
                    n_exp = len(expected)

                    if DUCK["available"]:
                        for scope, threads in (("duckdb", None), ("duckdb_threads1", 1)):
                            try:
                                con = _duck_conn(threads)
                                if path:
                                    _duck_bind_table(con, d)
                                    q_tbl = f"SELECT a FROM t WHERE a > {thr}"
                                    tbl_s = time_calls(lambda: _duck_arrow(con, q_tbl))
                                    out = _duck_arrow(con, q_tbl)
                                    ok, info = _strict_filter_check(arrow_col(out, 0), bits, ref_canon, n_exp)
                                    CORR.append({"workload": wlname, "n": n, "engine": scope + "_from_spark_table",
                                                 "matches_reference": ok, **info})
                                    add_meas(wlname, n, scope, "from_spark_table_to_arrow", tbl_s, {"correct": ok})
                                at = arrow_table_filter(d["a"], d["va"])
                                con.register("m", at)
                                q_mem = f"SELECT a FROM m WHERE a > {thr}"
                                mem_s = time_calls(lambda: _duck_arrow(con, q_mem))
                                out = _duck_arrow(con, q_mem)
                                ok, info = _strict_filter_check(arrow_col(out, 0), bits, ref_canon, n_exp)
                                CORR.append({"workload": wlname, "n": n, "engine": scope + "_in_memory_arrow",
                                             "matches_reference": ok, **info})
                                add_meas(wlname, n, scope, "in_memory_arrow_to_arrow", mem_s, {"correct": ok})
                                con.close()
                            except Exception as e:
                                add_meas(wlname, n, scope, "error", f"{type(e).__name__}: {str(e)[:300]}")
                                CORR.append({"workload": wlname, "n": n, "engine": scope, "matches_reference": False,
                                             "error": f"{type(e).__name__}: {str(e)[:300]}"})

                    if HAVE_PC:
                        try:
                            at = arrow_table_filter(d["a"], d["va"])
                            a_arr = arrow_col(at, "a")
                            # Kleene AND would keep NULL rows as NULL; SQL WHERE drops them, so use drop_nulls.
                            f_mem = lambda: pc.drop_null(pc.filter(a_arr, pc.greater(a_arr, thr)))
                            mem_s = time_calls(f_mem)
                            out = f_mem()
                            ok, info = _strict_filter_check(out, bits, ref_canon, n_exp)
                            CORR.append({"workload": wlname, "n": n, "engine": "pyarrow_in_memory_arrow", "matches_reference": ok, **info})
                            add_meas(wlname, n, "pyarrow", "in_memory_arrow_to_arrow", mem_s, {"correct": ok})
                            src_files = _local_parquet_for(d)
                            if src_files:
                                def _read_filter():
                                    t = pq.read_table(src_files)
                                    x = arrow_col(t, "a")
                                    return pc.drop_null(pc.filter(x, pc.greater(x, thr)))
                                rd_s = time_calls(_read_filter)
                                out = _read_filter()
                                ok, info = _strict_filter_check(out, bits, ref_canon, n_exp)
                                CORR.append({"workload": wlname, "n": n, "engine": "pyarrow_from_source_parquet",
                                             "matches_reference": ok, **info})
                                add_meas(wlname, n, "pyarrow", "from_source_parquet_to_arrow", rd_s,
                                         {"correct": ok, "note": "reads the snappy Parquet source that Spark loaded into the table"})
                        except Exception as e:
                            add_meas(wlname, n, "pyarrow", "error", f"{type(e).__name__}: {str(e)[:300]}")
                            CORR.append({"workload": wlname, "n": n, "engine": "pyarrow", "matches_reference": False,
                                         "error": f"{type(e).__name__}: {str(e)[:300]}"})
                    log(f"done phase4 {wlname} n={n}")


def _local_parquet_for(d):
    """Locate the Parquet source file(s) that Spark loaded into this table, visible to the driver."""
    sp = d.get("spark_path")
    if not sp:
        return None
    base = sp.rsplit("/tbl_", 1)
    if len(base) != 2:
        return None
    root = base[0][7:] if base[0].startswith("file://") else base[0]
    src_dir = Path(root + "/src_" + base[1])
    files = sorted(str(p) for p in src_dir.glob("*.parquet")) if src_dir.exists() else []
    return files or None


run_phase4_duck_pyarrow_suite()

# COMMAND ----------

# COMMAND ----------

# --------------------------------- report ------------------------------------

def fmt_ms(row):
    if row.get("median_ms") is None:
        return str(row.get("status", "n/a"))[:60]
    iqr = row.get("iqr_ms")
    return f"{row['median_ms']:.3f}" + (f" ± {iqr:.3f}" if isinstance(iqr, (int, float)) else "")


def print_table(rows, cols):
    if not rows:
        print("(no rows)")
        return
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    print(" | ".join(c.ljust(widths[c]) for c in cols))
    print("-+-".join("-" * widths[c] for c in cols))
    for r in rows:
        print(" | ".join(str(r.get(c, "")).ljust(widths[c]) for c in cols))


summary_rows = []
for m in MEAS:
    summary_rows.append({
        "workload": m["workload"], "n": m["n"], "engine": m["engine"], "component": m["component"],
        "median_ms ± iqr": fmt_ms(m), "plan_check": m.get("plan_check", ""),
    })

print("=" * 100)
print("ENVIRONMENT")
print(json.dumps({k: v for k, v in ENV.items() if k != "lscpu"}, indent=1, default=str))
print("CAPABILITIES")
print(json.dumps(CAPS, indent=1, default=str))
print("PHOTON")
print(json.dumps({k: v for k, v in PHOTON.items() if "excerpt" not in k}, indent=1, default=str))
print("=" * 100)
print("MEASUREMENTS (median ms ± IQR)")
print_table(summary_rows, ["workload", "n", "engine", "component", "median_ms ± iqr", "plan_check"])
print("=" * 100)
print("CORRECTNESS")
print_table(CORR, ["workload", "n", "engine", "matches_reference", "status"])
print("=" * 100)
print("UNSUPPORTED / FLAGGED")
seen = set()
uniq = []
for u in RESULTS["unsupported"]:
    key = (u["component"], u["reason"])
    if key not in seen:
        seen.add(key)
        uniq.append(u)
RESULTS["unsupported"] = uniq
print_table(uniq, ["component", "reason", "remediation"])

failures = [c for c in CORR if c.get("matches_reference") is False]
plan_failures = [m for m in MEAS if str(m.get("plan_check", "")).startswith("FAIL")]
RESULTS["summary"] = {
    "correctness_failures": len(failures),
    "photon_plan_check_failures": len(plan_failures),
    "unsupported_count": len(uniq),
    "rattle_available": bool(RATTLE.get("available")),
    "photon_available": PHOTON_AVAILABLE,
    "standard_spark_available": STD_SPARK_AVAILABLE,
}
print("SUMMARY", json.dumps(RESULTS["summary"]))

# persist results
out_dir = None
if STORAGE.get("base") and STORAGE["kind"] in ("workspace_files", "param", "uc_volume"):
    out_dir = Path(STORAGE["base"]) if not STORAGE["base"].startswith("file:") else Path(STORAGE["base"][7:])
else:
    out_dir = WORK
try:
    out_dir.mkdir(parents=True, exist_ok=True)
    rattle_client = RATTLE.pop("client", None)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    p = out_dir / f"rattle_dbx_benchmark_results_{stamp}.json"
    RESULTS["progress"] = PROGRESS
    RESULTS["wall_time_s"] = round(time.time() - T_START, 1)
    p.write_text(json.dumps(RESULTS, indent=1, default=str))
    print("results written to", p)
    RESULTS_PATH = str(p)
    if rattle_client is not None:
        rattle_client.close()
except Exception as e:
    print("could not write results:", e)

if failures:
    raise AssertionError(f"{len(failures)} correctness mismatches; see CORRECTNESS table")

# Return the full structured results through the job run output.
try:
    _exit_payload = dict(RESULTS)
    _exit_payload["results_path"] = globals().get("RESULTS_PATH")
    _txt = json.dumps(_exit_payload, default=str)
    if len(_txt) > 4_500_000:
        _exit_payload.pop("progress", None)
        _txt = json.dumps(_exit_payload, default=str)
    dbutils.notebook.exit(_txt)  # noqa: F821
except NameError:
    pass
