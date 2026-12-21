# EXP-001: 25 MB Zlib Compression & Decompression (Rattle CLI vs. In-Process C/Python)

- **Experiment ID:** `EXP-001`
- **Responsible track:** `rattle-native` (recorded from upstream `anthropics/rattle@3237c1496` CLI benchmark harness)
- **Research Question:** How fast and compact are upstream Rattle's verified zlib implementations (unproved, proved default, proved AVX-512 assembly) compared to `c_zlib`, `c_libdeflate`, `python_zlib`, and `python_gzip` on 25 MB analytical-style payloads?
- **Hypothesis:** Rattle's verified O3/AVX-512 binaries will match or exceed `c_zlib` and approach `c_libdeflate`, with proof checking adding negligible runtime overhead, while CLI subprocess boundaries may penalize fast decompression.
- **Source Code Commit:** Upstream `https://github.com/anthropics/rattle.git` at `3237c1496` (`main`, "Initial release"); benchmark scripts run against upstream `anthropics/rattle@3237c1496` binaries.
- **Hardware Specifications:** 8 vCPU Intel(R) Xeon(R) Processor (x86_64) with `avx2`, `avx512f`, `avx512dq`, `avx512ifma`, `avx512cd`, `avx512bw`, `avx512vl`, `avx512vbmi`, `avx512_vbmi2`, `avx512_vnni`, `avx512_vpopcntdq`, `amx_tile`; 15 GiB RAM.
- **Software Versions:** Linux `6.12.115+` x86_64; Python `3.13.5`; GCC `14.2.0` (`Debian 14.2.0-19`); system `libz` and `libdeflate.so.0`.
- **Execution Commands:**
  - `python3 gen_data.py` (upstream Rattle benchmark harness)
  - `python3 bench.py` (invokes upstream `zlib-*` binaries via `subprocess.run`, Python `zlib`/`gzip` in-process, and `cbench` in-process)
- **Input Dataset Description:** Three synthetic ~25 MB files generated deterministically (`random.seed(7)`):
  1. `events.ndjson` (25,000,131 bytes): structured JSON event lines (`event_id`, `user`, `ts`, `action`, `amount`, `country`, `note`).
  2. `rows.csv` (25,000,031 bytes): CSV rows (`id,user,ts,amount,country`).
  3. `random.bin` (25,000,000 bytes): incompressible pseudorandom bytes.
  - Decompression input for all decompressors: Level-6 zlib stream produced by `python_zlib` (`events.ndjson`: 2,777,231 B; `rows.csv`: 6,618,989 B; `random.bin`: 25,007,636 B).
- **Baselines:** In-process `c_libdeflate`, `c_zlib`, `python_zlib`, and `python_gzip` (best time over >=5 runs / >=1.0–1.5s budget up to 50 runs).
- **Raw Measurements / Artifacts:** Summary recorded in this file and `BENCHMARKS.md`.
  - **Level 6 Compression (seconds, output bytes):**
    - `events.ndjson`: `rattle_faster_unproved` 0.1625s (2,415,929 B) | `rattle_faster_proved` 0.1637s (2,415,929 B) | `rattle_assembly_proved` 0.1706s (2,414,682 B) | `c_libdeflate` 0.1837s (2,620,838 B) | `python_gzip` 0.2490s (2,777,243 B) | `python_zlib` 0.2509s (2,777,231 B) | `c_zlib` 0.2697s (2,777,231 B)
    - `rows.csv`: `rattle_faster_unproved` 0.2494s (5,990,537 B) | `rattle_faster_proved` 0.2532s (5,990,537 B) | `rattle_assembly_proved` 0.2317s (5,990,542 B) | `c_libdeflate` 0.3061s (6,492,423 B) | `c_zlib` 0.7432s (6,618,989 B) | `python_zlib` 0.8356s (6,618,989 B) | `python_gzip` 0.8385s (6,619,001 B)
    - `random.bin`: `rattle_faster_unproved` 0.1344s (25,001,916 B) | `rattle_faster_proved` 0.1311s (25,001,916 B) | `rattle_assembly_proved` 0.1252s (25,001,916 B) | `c_libdeflate` 0.3093s (25,002,091 B) | `c_zlib` 0.5267s (25,007,636 B) | `python_zlib` 0.5665s (25,007,636 B) | `python_gzip` 0.5732s (25,007,648 B)
  - **Level 1 Compression (seconds, output bytes):**
    - `events.ndjson`: `rattle_assembly_proved` 0.0563s (3,243,165 B) vs `c_libdeflate` 0.0576s (3,598,874 B), `python_zlib` 0.0878s, `c_zlib` 0.1099s
    - `rows.csv`: `rattle_faster_unproved` 0.0886s (6,911,005 B), `rattle_assembly_proved` 0.0942s (6,871,670 B) vs `c_libdeflate` 0.0934s (6,725,256 B), `python_zlib` 0.1612s, `c_zlib` 0.1867s
    - `random.bin`: `rattle_faster_proved` 0.0898s (25,001,916 B) vs `c_libdeflate` 0.2106s, `c_zlib` 0.5213s, `python_zlib` 0.5330s
  - **Decompression of Level-6 Stream (seconds — NEGATIVE RESULT FOR RATTLE CLI):**
    - `events.ndjson`: `rattle_faster_unproved` 0.0736s | `rattle_faster_proved` 0.0726s | `rattle_assembly_proved` 0.0710s vs `python_zlib` 0.0524s | `c_zlib` 0.0383s | `c_libdeflate` **0.0114s**
    - `rows.csv`: `rattle_faster_unproved` 0.0612s | `rattle_faster_proved` 0.0528s | `rattle_assembly_proved` 0.0524s vs `python_zlib` 0.0690s | `c_zlib` 0.0748s | `c_libdeflate` **0.0293s**
    - `random.bin`: `rattle_faster_unproved` 0.0598s | `rattle_faster_proved` 0.0538s | `rattle_assembly_proved` 0.0582s vs `python_zlib` 0.0244s | `c_zlib` 0.0099s | `c_libdeflate` **0.0026s**
- **Correctness Validation:** Every compressed output was verified with `assert zlib.decompress(out) == raw`; every decompressed output was verified with `assert out == raw`. All assertions passed.
- **Formal Verification Status:**
  - `rattle_faster_unproved`: **Unproved** (`note: this build checks no proof, so no theorem covers it`).
  - `rattle_faster_proved`: **Proved** (default processor; AVX-512 functions fell back to non-machine-code bodies).
  - `rattle_assembly_proved`: **Proved** for `--processor x86-64-v4+vbmi2+vnni+vpopcntdq` (includes proved inline AVX-512 assembly).
- **Interpretation (Measured vs. Theoretical):**
  - *Measured:* Rattle's verified O3/AVX-512 compression kernel is genuinely faster and produces smaller streams than in-process `c_libdeflate` and `c_zlib` at level 6 across all 3 datasets, even while absorbing CLI process spawn + 25 MB stdin/stdout pipe copies. Proof checking introduces no measurable runtime penalty.
  - *Measured Negative Result:* On decompression, CLI process spawn + pipe I/O makes Rattle 6.2x slower than in-process `c_libdeflate` on `events.ndjson` and 22.1x slower on `random.bin`.
  - *Theoretical Expectation (Not Yet Measured):* Calling Rattle's verified decompressor in-process via C-ABI (`Q1`) should eliminate the ~50ms pipe/spawn floor and reveal true kernel throughput.
- **Limitations:** Asymmetric invocation boundary (Rattle via CLI subprocess vs C/Python in-process); synthetic 25 MB datasets only; single-threaded; best-of-5 timing (no p50/p95 distribution reported).
- **Reproduction Instructions:** With upstream `anthropics/rattle@3237c1496` zlib binaries built, run the generator and benchmark script against the `zlib-*` executables.
