# EXP-003: Arrow IPC `mapInArrow`-Style Decompression Harness (Pending Measurement)

- **Experiment ID:** `EXP-003`
- **Responsible track:** `rattle-native`
- **Research Question:** What is the end-to-end throughput of decompressing Apache Arrow IPC binary column batches (10,000 and 50,000 NDJSON lines per blob) using Rattle CLI binaries vs. in-process `python_zlib` and `pyarrow` IPC round-trip baseline?
- **Hypothesis:** Spawning one Rattle CLI subprocess per Arrow binary blob will show severe spawn + IPC overhead compared to in-process `python_zlib`, quantifying the urgency of in-process C-ABI FFI (`Q1`).
- **Source Code Commit:** Arrow IPC decompression harness script (uses binaries from `anthropics/rattle@3237c1496`).
- **Hardware Specifications:** 8 vCPU Intel(R) Xeon(R) Processor (x86_64, AVX-512/VBMI2), 15 GiB RAM.
- **Software Versions:** Python `3.13.5`, `pyarrow` (installed on box), Linux `6.12.115+`.
- **Execution Commands:** `python3 bench_arrow.py` (with `RATTLE_ROOT` binaries)
- **Input Dataset Description:** `events.ndjson` (25,000,131 B) chunked into 10,000-line and 50,000-line zlib level-6 blobs serialized into an Arrow IPC stream (`pa.ipc.new_stream`).
- **Baselines:** `/bin/true` spawn overhead, `pyarrow` IPC round-trip only, and in-process `python_zlib` per blob.
- **Raw Measurements / Artifacts:** **Not yet measured / no saved output artifact recorded.**
- **Correctness Validation:** Script includes SHA-256 hash comparison against `python_zlib` reference output and `assert == raw`.
- **Formal Verification Status:** Uses `zlib-faster-proved-decompress` and `zlib-assembly-proved-decompress` from `EXP-002`.
- **Interpretation:** *Structural finding already verified from code:* `bench_arrow.py` documents that *"one persistent rattle process is not possible: the CLI reads stdin to EOF as one stream."* Timing conclusions await actual execution and saved artifacts.
- **Limitations:** Not yet executed and archived; reflects CLI subprocess overhead rather than in-process FFI.
- **Reproduction Instructions:** Run `bench_arrow.py` with upstream Rattle `3237c1496` binaries on `events.ndjson`.
