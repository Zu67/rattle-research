# EXP-008 Reproducibility Artifacts

Benchmark harness, deterministic data generator, single repro script, and raw
samples for EXP-008 (Spark compiler workspace Run #4, historical SHA `f29e4c0cf6ab8949bb5a3bd3bb7583241867ca17`; published as [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd)).
See [`../EXP-008-unchecked-rso1-writes-proved-case-kernel-run4.md`](../EXP-008-unchecked-rso1-writes-proved-case-kernel-run4.md).

## Files

| File | Purpose |
|---|---|
| `reproduce_exp008.sh` | One command: generate batches, build `copy_baseline` and fused C (`gcc -O3 -march=native`), run the harness, write `raw_samples.json`. |
| `generate_batches.py` | Deterministic RSK1 generator (no PySpark/PyArrow). `periodic` = Milestone 1 data (`a = id % 250` unless `id % 17 == 0`; `b = id % 80` unless `id % 19 == 0`). `random` = seeded non-periodic signed data, values in [-1000, 1000], a NULL p=0.06, b NULL p=0.05, `random.Random(seed)`, default seed `12345`. |
| `bench_exp008.py` | Interleaved, order-rotated file-to-file harness: copy, fused C, optional `ebe6dfc` and `proved_f29` kernels; records all samples, trial medians, IQR/min/max, filesystem, machine, SHA-256 of binaries and batches; checks outputs byte-identical to fused C. Optional PyArrow (Arrow-only and with `to_pylist()`) and Python codec timing. |
| `copy_baseline.c` | Copy baseline: read the input file fully and write the same bytes. |
| `native_case.c` | Verbatim `benchmarks/native_case.c` from `f29e4c0c` (sha256 `5cab76728195eabf52690b0550d42231259ffffc5c982f5a4855ab413bc2b504`). |
| `raw_samples.json` | Raw samples from the seeded rerun recorded in EXP-008. |
| `batch_manifest.json` | Seed and SHA-256 of the generated batches. |
| `unchecked-rso1.f29e4c0.json` | Verbatim `experiments/follow_on/unchecked-rso1.json` from `f29e4c0c`. |
| `run4_bench_audit.json` | Verbatim Run #4 benchmark audit output. |

## Reproduce

```bash
cd experiments/EXP-008
PROVED_F29=/path/to/proved_case_f29e4c0 \
EBE6DFC=/path/to/proved_case_ebe6dfc \
SPARK_SRC=/path/to/rattle-spark \
PYTHON=/path/to/python-with-pyarrow \
./reproduce_exp008.sh repro_out
```

- `PROVED_F29` / `EBE6DFC`: proved CASE static-PIE kernels built with the direct CLI (`rattle verdict -O3`) from `f29e4c0c` / `ebe6dfc`, as described in [`spark/docs/milestone-1-report.md`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/docs/milestone-1-report.md). Without them the script still runs copy and fused C.
- `SPARK_SRC` is only needed for the Python codec timing; PyArrow timings are skipped if PyArrow is missing.
- `SEED`, `TRIALS`, `REPEATS`, `DISK_DIR`, `SHM_DIR` override defaults (`12345`, `5`, `9`, `OUT/disk`, `/dev/shm/exp008_repro`).

Generated batch SHA-256 (seed 12345):

| Batch | sha256 |
|---|---|
| periodic_200000.rsk1 | `eb813987f353aba3328720740f9be6d3f4939684260cb2fb9847d02ce74e845a` |
| periodic_1000000.rsk1 | `cfc631307b6f72fd60218a160c3f2dd238e3015a0fe510e814b8395d8bc0d840` |
| random_200000.rsk1 | `400d74f3d7fd465947b843bd289c8ba399d58df9dc727a25966bbef028702dc9` |
| random_1000000.rsk1 | `8b1c699f3337985262f3a7a36e150324e7080d39c7357c97095c0f4a42994a68` |

The periodic batches are byte-identical to `rattle_spark.codec.encode_arrow_table` output at `f29e4c0c`.

Not covered: negative mutation / proof checks (`rattle theorem`, `rattle verdict`), which need the Rattle toolchain.
