# Phase 3 VM measurements (this cloud VM, no Rattle)

**Not a `rattle verdict`.** `--skip-rattle-on-vm` / LLVM proxy + C file I/O only.
Reproduced 2026-12-21. See `docs/phase3_bottleneck_analysis.md`.

This table is the **proxy-only** run on a VM without Rattle. Verified static-PIE
timings are recorded in `docs/phase3_bottleneck_analysis.md` (live box section).
FIFO-vs-C-file-I/O there is **descriptive only**, not an apples-to-apples
comparison against C.

Phase 3 VM skip-Rattle breakdown (proxy + C file I/O; no verified PIE on this VM)
Times are never lumped. Verified claims require a live rattle verdict.

query                          rows  C fileio ms   proxy E ms
------------------------------------------------------------------------------------------------
int32_ansi_add              100,000        1.868        2.244
int32_ansi_mul_add          100,000        1.942        2.779
g1_case_gt100               100,000        1.713        2.347
g1_five_col_compound        100,000        2.437        3.296

proxy E = rustc -O3 of generated Variant E (NOT a verdict). This VM did not run
`rattle verdict`; skip-Rattle JSON labels are `skipped-no-rattle`.
