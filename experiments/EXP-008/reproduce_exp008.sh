#!/usr/bin/env bash
# One-command reproduction of the EXP-008 (Run #4, Zu67/rattle-spark f29e4c0c)
# CASE file-to-file benchmark: seeded data generation, copy baseline, fused C,
# optional proved kernels, interleaved trials, optional PyArrow/codec timing.
#
# Usage:
#   ./reproduce_exp008.sh [OUT_DIR]
#
# Environment:
#   SPARK_SRC     rattle-spark checkout at f29e4c0c (default: auto-detected next
#                 to this repo is NOT assumed; required for fused C source and codec)
#   PROVED_F29    proved CASE static-PIE kernel built from f29e4c0c (optional)
#   EBE6DFC       proved CASE static-PIE kernel built from ebe6dfc (optional)
#   PYTHON        python interpreter (use one with PyArrow to get PyArrow timings)
#   TRIALS        interleaved trials (default 5)
#   REPEATS       timed repeats per engine per trial after 1 warmup (default 9)
#   SEED          seed for the non-periodic signed random batches (default 12345)
#   DISK_DIR      directory on a disk filesystem (default OUT_DIR/disk)
#   SHM_DIR       directory on tmpfs (default /dev/shm/exp008_repro)
#
# If PROVED_F29 is not set and SPARK_SRC plus a Rattle toolchain are available,
# the script does not build kernels itself; build them with the direct CLI as in
# rattle-spark docs/milestone-1-report.md and pass the binary path.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${1:-$HERE/repro_out}"
PYTHON="${PYTHON:-python3}"
TRIALS="${TRIALS:-5}"
REPEATS="${REPEATS:-9}"
SEED="${SEED:-12345}"
mkdir -p "$OUT"

NATIVE_C="$HERE/native_case.c"
if [ ! -f "$NATIVE_C" ]; then
  NATIVE_C="${SPARK_SRC:?set SPARK_SRC to a rattle-spark checkout at f29e4c0c}/benchmarks/native_case.c"
fi

"$PYTHON" "$HERE/generate_batches.py" --out "$OUT/data" --seed "$SEED"
gcc -O3 -march=native -o "$OUT/native_case" "$NATIVE_C"
gcc -O3 -march=native -o "$OUT/copy_baseline" "$HERE/copy_baseline.c"

ARGS=(--data "$OUT/data" --fused-c "$OUT/native_case" --copy "$OUT/copy_baseline"
      --trials "$TRIALS" --repeats "$REPEATS"
      --disk-dir "${DISK_DIR:-$OUT/disk}" --shm-dir "${SHM_DIR:-/dev/shm/exp008_repro}"
      --out "$OUT/raw_samples.json")
[ -n "${PROVED_F29:-}" ] && ARGS+=(--proved-f29 "$PROVED_F29")
[ -n "${EBE6DFC:-}" ] && ARGS+=(--ebe6dfc "$EBE6DFC")
if [ -n "${SPARK_SRC:-}" ] && "$PYTHON" -c "import pyarrow" 2>/dev/null; then
  ARGS+=(--pyarrow --spark-src "$SPARK_SRC")
fi
"$PYTHON" "$HERE/bench_exp008.py" "${ARGS[@]}"
echo "raw samples: $OUT/raw_samples.json"
