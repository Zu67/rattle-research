# Benchmarks Summary

> **Policy:** Only measured, reproducible results are listed in tables below. Theoretical expectations are never mixed with measurements. Negative results are preserved explicitly.

## Hardware & Software Environment (x86-64 Linux, Intel Xeon AVX-512)
- **CPU:** 8 vCPU Intel(R) Xeon(R) Processor (x86_64) with `avx2`, `avx512f`, `avx512dq`, `avx512ifma`, `avx512cd`, `avx512bw`, `avx512vl`, `avx512vbmi`, `avx512_vbmi2`, `avx512_vnni`, `avx512_vpopcntdq`, `amx_tile`
- **Memory:** 15 GiB RAM
- **OS / Kernel:** Linux `6.12.115+` x86_64
- **Compilers / Runtime:** Python `3.13.5`, GCC `14.2.0` (`Debian 14.2.0-19`), upstream `anthropics/rattle@3237c1496`

## EXP-001: 25 MB Zlib Compression & Decompression (CLI Rattle vs. In-Process C/Python)
Full record: [`experiments/EXP-001-zlib-cli-compression-benchmarks.md`](experiments/EXP-001-zlib-cli-compression-benchmarks.md).
> **Methodology note:** Rattle variants ran via CLI subprocess (`stdin` -> `stdout`, best of 5 runs), which *includes* process spawn and 25 MB pipe I/O. `c_zlib`, `c_libdeflate`, `python_zlib`, and `python_gzip` ran **in-process**. All outputs were validated byte-for-byte via `zlib.decompress(out) == raw` / `out == raw`.

### Level 6 Compression (25 MB raw input; lower time & smaller bytes are better)

| Dataset (Raw Bytes) | `rattle_faster_unproved` | `rattle_faster_proved` | `rattle_assembly_proved` | `c_libdeflate` (in-proc) | `c_zlib` (in-proc) | `python_zlib` (in-proc) |
|---|---|---|---|---|---|---|
| `events.ndjson` (25,000,131 B) | 0.1625s (2,415,929 B) | 0.1637s (2,415,929 B) | 0.1706s (2,414,682 B) | 0.1837s (2,620,838 B) | 0.2697s (2,777,231 B) | 0.2509s (2,777,231 B) |
| `rows.csv` (25,000,031 B) | 0.2494s (5,990,537 B) | 0.2532s (5,990,537 B) | **0.2317s** (5,990,542 B) | 0.3061s (6,492,423 B) | 0.7432s (6,618,989 B) | 0.8356s (6,618,989 B) |
| `random.bin` (25,000,000 B) | 0.1344s (25,001,916 B) | 0.1311s (25,001,916 B) | **0.1252s** (25,001,916 B) | 0.3093s (25,002,091 B) | 0.5267s (25,007,636 B) | 0.5665s (25,007,636 B) |

### Level 1 Compression (25 MB raw input)

| Dataset | `rattle_faster_unproved` | `rattle_faster_proved` | `rattle_assembly_proved` | `c_libdeflate` (in-proc) | `c_zlib` (in-proc) | `python_zlib` (in-proc) |
|---|---|---|---|---|---|---|
| `events.ndjson` | 0.0604s (3,243,165 B) | 0.0590s (3,243,165 B) | **0.0563s** (3,243,165 B) | 0.0576s (3,598,874 B) | 0.1099s (3,786,459 B) | 0.0878s (3,786,459 B) |
| `rows.csv` | **0.0886s** (6,911,005 B) | 0.0929s (6,911,005 B) | 0.0942s (6,871,670 B) | 0.0934s (6,725,256 B) | 0.1867s (7,805,921 B) | 0.1612s (7,805,921 B) |
| `random.bin` | 0.0990s (25,001,916 B) | **0.0898s** (25,001,916 B) | 0.0926s (25,001,916 B) | 0.2106s (25,001,916 B) | 0.5213s (25,007,611 B) | 0.5330s (25,007,611 B) |

### Decompression of Level-6 Streams (25 MB raw output — Negative Result for CLI Mode)

| Dataset | `rattle_faster_unproved` (CLI) | `rattle_faster_proved` (CLI) | `rattle_assembly_proved` (CLI) | `python_zlib` (in-proc) | `c_zlib` (in-proc) | `c_libdeflate` (in-proc) |
|---|---|---|---|---|---|---|
| `events.ndjson` | 0.0736s | 0.0726s | 0.0710s | 0.0524s | 0.0383s | **0.0114s** (6.2x faster than Rattle CLI) |
| `rows.csv` | 0.0612s | 0.0528s | 0.0524s | 0.0690s | 0.0748s | **0.0293s** (1.79x faster than Rattle CLI) |
| `random.bin` | 0.0598s | 0.0538s | 0.0582s | 0.0244s | 0.0099s | **0.0026s** (22.1x faster than Rattle CLI) |

## EXP-002: Bazel Proof-Checking & Build Latency
Full record: [`experiments/EXP-002-bazel-proof-build-and-isa-scope.md`](experiments/EXP-002-bazel-proof-build-and-isa-scope.md).
- **Cold full proof-checked build** (`//examples/zlib:programs`, default processor): **402.280s** elapsed, **251.69s** critical path, 146 actions.
- **Incremental proof-checked AVX-512 build** (`--processor x86-64-v4+vbmi2+vnni+vpopcntdq`): **42.794s** elapsed, **35.94s** critical path, 43 actions executed (103 cache hits).

## EXP-005: Verified Rattle Columnar Execution Library (Phase 1 + Phase 2)
Full record: [`experiments/EXP-005-verified-rattle-columnar-execution-library.md`](experiments/EXP-005-verified-rattle-columnar-execution-library.md). Implementation: [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c) (raw JSON: [`phase1/q4_results.json`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase1/q4_results.json), [`phase1/q5_q6_results.json`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/phase1/q5_q6_results.json), [`phase2/results/`](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c/phase2/results)). Baselines: PyArrow 26.0.1, GCC 14.2.0 `-O3 -march=native`, C AVX-512 intrinsics, Python `zlib`. All p50; all outputs bit-for-bit equal to PyArrow.

### Phase 1 Q4: PyArrow <-> Rattle transport (`SELECT (a*3+b) WHERE a > 100 AND b IS NOT NULL AND c < 500`)

No-op control overhead: in-process `.so` (`ctypes`) **0.359 µs** | persistent `verdict` worker pipe ping **10.461 µs** | spawn-per-call `verdict` ELF **247.242 µs**.

| Rows | In-process Rattle `.so` (zero-copy) | Persistent `verdict` worker (`memfd`) | Persistent worker (pipe) | Spawn-per-call (`memfd`) | PyArrow compute |
|---|---:|---:|---:|---:|---:|
| 1K | **3.33 µs** (41.0x vs PyArrow) | 16.68 µs (8.2x) | 24.22 µs | 352.52 µs | 136.49 µs |
| 128K | **126.39 µs** (25.72 GB/s, 4.6x) | 451.98 µs (7.19 GB/s, 1.29x) | 1,425.26 µs | 2,724.62 µs | 584.58 µs |
| 8M | **17.88 ms** (11.36 GB/s, 2.74x) | 68.27 ms (2.98 GB/s, 0.72x) | 142.99 ms | 192.91 ms | 49.00 ms |

Build/verify: `.so` build 88 ms; crate verification of Arrow kernel 2.30 s; 111 KB persistent worker `rattle verdict -O3` 4.81 s; programmatic compile+verify 2.02-2.15 s (mutated body rejected in 1.16 s); `col_primitives` library 1.82 s, downstream `col_query` 2.29 s.

### Phase 2: `col_lib` primitives (N = 1M rows; UTF-8 = 500K strings / 7.3 MB)

21 primitives; crate AnTT verification 3.44 s; `.so` 182 ms.

| Primitive | Rattle `.so` | C `-O3 -march=native` | PyArrow | Rattle vs PyArrow | Rattle vs C |
|---|---:|---:|---:|---:|---:|
| `bitmap_and` | 4.5 µs | 4.2 µs | 8.7 µs | 1.96x | 0.93x |
| `bitmap_popcount` | 4.2 µs | 2.7 µs | 12.3 µs | 2.97x | 0.64x |
| `cmp_gt_i64_bitmap` | 425.8 µs | 393.2 µs | 523.2 µs | 1.23x | 0.92x |
| `mul3_add_i64` | 800.3 µs | 859.6 µs | 1,595.7 µs | 1.99x | 1.07x |
| `filter_gt_to_sel` | 463.6 µs | 866.6 µs | 1,995.4 µs | 4.30x | 1.87x |
| `take_i64` | 351.3 µs | 354.2 µs | 439.1 µs | 1.25x | 1.01x |
| `filter_by_bitmap_i64` | 543.0 µs | 635.4 µs | 1,103.9 µs | 2.03x | 1.17x |
| `case_when_i64` | 818.3 µs | 884.4 µs | 1,301.6 µs | 1.59x | 1.08x |
| `utf8_prefix_match` | 1,382.5 µs | 1,224.5 µs | 1,519.0 µs | 1.10x | 0.89x |
| `utf8_byte_scan` | 205.9 µs | 2,218.6 µs | N/A | N/A | 10.78x |
| `pack_u10` | 452.1 µs | 503.1 µs | N/A | N/A | 1.11x |
| `unpack_u10` | 359.6 µs | 434.4 µs | N/A | N/A | 1.21x |
| `dict_decode_i32_i64` | 425.5 µs | 632.6 µs | 973.6 µs | 2.29x | 1.49x |
| `rle_decode_i64` | 334.9 µs | 339.3 µs | N/A | N/A | 1.01x |

### Phase 2: 5-tier A-E benchmark (same query, 16.9% selectivity)

| Tier | 128K rows (L3) | vs PyArrow | 8M rows (DRAM) | vs PyArrow |
|---|---:|---:|---:|---:|
| A PyArrow unfused (8 intermediates) | 546.3 µs | 1.00x | 52.42 ms | 1.00x |
| B1 C fused scalar | 129.1 µs | 4.23x | 20.18 ms | 2.60x |
| B2 C AVX-512 `vpcompressq` | 83.6 µs | 6.54x | 10.32 ms | 5.08x |
| C separate Rattle primitives (`.so`) | 273.9 µs | 1.99x | 43.77 ms | 1.20x |
| D1 fused scalar Rattle (`.so`) | 114.0 µs | 4.79x | 16.89 ms | 3.10x |
| D2-c fused scalar Rattle (`verdict`, compute) | 110.8 µs | 4.93x | 18.24 ms | 2.87x |
| D2-e fused scalar Rattle (`memfd` e2e) | 586.5 µs | 0.93x | 97.28 ms | 0.54x |
| **E-c verified AVX-512 `asm fn` (`verdict`, compute)** | **86.1 µs** (38.79 GB/s) | **6.35x** | **14.43 ms** (14.81 GB/s) | **3.63x** |
| E-e verified AVX-512 `asm fn` (`memfd` e2e) | 545.0 µs | 1.00x | 87.81 ms | 0.60x |

Tier E build+verify: 5.86 s, 121,968-byte static-PIE, zero `--unproved`. Negative: the unproved `.so` build of the same `asm fn` crate contained 0 ZMM instructions. Rust baseline not measured (no `rustc`).

### Phase 2: fused decode/decompress + filter + project

| 3A: RLE + 10-bit FOR + dictionary (4.2x compression) | 128K | 8M | Intermediates (8M) |
|---|---:|---:|---:|
| Unfused decode-all -> PyArrow | 832.8 µs | 84.37 ms | 235.93 MB |
| Unfused decode-all -> fused Rattle `.so` | 332.3 µs | 55.98 ms | 235.93 MB |
| C `-O3 -march=native` fused-on-encoded | 64.8 µs | 4.39 ms | 0 |
| **Crate-checked Rattle fused-on-encoded `.so` (`--unproved` link)** | **62.8 µs** (13.26x) | **4.21 ms** (20.06x) | **0** |

| 3B: verified streaming RFC 1950 `zip::decompress` + filter + project | 1M rows (5.59 -> 25.3 MB) | 4M rows (22.36 -> 101.2 MB) | Peak uncompressed RAM |
|---|---:|---:|---:|
| Python `zlib` -> PyArrow | 74.41 ms | 285.32 ms | 25.30 / 101.19 MB |
| Python `zlib` -> fused Rattle `.so` | 69.62 ms | 269.62 ms | 25.30 / 101.19 MB |
| **Rattle `verdict` stream (`memfd` e2e)** | **19.19 ms** (3.88x) | **80.90 ms** (3.53x) | **49.4 KB** |
| **Rattle `verdict` stream (compute)** | **17.78 ms** (4.18x) | **71.55 ms** (3.99x) | **49.4 KB** |

## Additional Benchmark Reports

- **Spark SQL projection benchmarks (G1-B):** [`spark/benchmarks/G1B_BENCHMARK_REPORT.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/benchmarks/G1B_BENCHMARK_REPORT.md)
- **Fused zlib SOTA comparison (`libdeflate`, `zlib-ng`, `zlib`):** [`columnar/rattle_fused_sota/PHASE2_SOTA_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/rattle_fused_sota/PHASE2_SOTA_REPORT.md)
- **Phase 3 superoptimization & templates:** [`columnar/PHASE3_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/PHASE3_REPORT.md)
- **Native-language & engine baselines (C, C++, Rust, DuckDB, Polars, PyArrow):** [`columnar/rattle_native_bench/results/track1_results.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/rattle_native_bench/results/track1_results.md)
- **Trillion-row benchmark:** [`columnar/rattle_trillion_row/TRILLION_ROW_REPORT.md`](https://github.com/Zu67/rattle-columnar/blob/d967723a6575563e3757828e3d8c39629a11928c/rattle_trillion_row/TRILLION_ROW_REPORT.md)
- **Databricks Free Edition (ARM64):** [`benchmarks/phase4_databricks/README.md`](benchmarks/phase4_databricks/README.md)
