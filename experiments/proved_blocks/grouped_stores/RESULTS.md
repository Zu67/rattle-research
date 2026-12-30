# Grouping versus store width: results

The 8192-row gain comes mainly from grouping the bitmap writes. Replacing four grouped 16-bit stores with one 64-bit store adds about 1%, inside the preset ±3% equivalence margin. The grouping gain is almost entirely in the cheaper half of the kernels.

## Verdicts
- Grouping: mixed. It helps at 8192 and is below the 3% bar at 2048.
- Width: equivalent within ±3% at both row counts. The effect is small but above zero.

Speedup over 50 new expressions. Rows marked * use the Bonferroni-adjusted 98.75% interval; the others use 95%.

| Comparison | 2048 rows | 8192 rows |
|---|---|---|
| Grouping: grouped16 over unroll4 * | 1.018 (1.012–1.026) | 1.143 (1.079–1.217) |
| Width: wide over grouped16 * | 1.012 (1.006–1.018) | 1.012 (1.007–1.018) |
| wide over unroll4 | 1.030 (1.022–1.039) | 1.157 (1.103–1.217) |
| Identical-copy control | 1.000 (1.000–1.001) | 1.000 (1.000–1.001) |
| unroll4 over current | 0.957 (0.929–0.981) | 0.990 (0.968–1.009) |
| grouped16 over current | 0.974 (0.947–0.998) | 1.131 (1.073–1.194) |
| wide over current | 0.985 (0.957–1.011) | 1.145 (1.086–1.210) |

Noise was negligible. Load during timing was 1.6 to 3.0 on 8 cores.

## Secondary figures
Cheap and expensive halves are split at the median cost of `current` at 2048 rows. At 8192 the median grouping gain is only 2.2%.

| Comparison | rows | 95% interval | median | without top 2 | faster | cheap half | expensive half |
|---|---|---|---|---|---|---|---|
| Grouping: grouped16 over unroll4 | 2048 | 1.013–1.024 | 1.013 | 1.015 | 43/50 | 1.021 (1.012–1.031) | 1.015 (1.009–1.021) |
| Width: wide over grouped16 | 2048 | 1.007–1.017 | 1.003 | 1.009 | 41/50 | 1.018 (1.010–1.026) | 1.006 (1.002–1.010) |
| wide over unroll4 | 2048 | 1.022–1.039 | 1.018 | 1.026 | 44/50 | 1.039 (1.026–1.053) | 1.021 (1.012–1.030) |
| unroll4 over current | 2048 | 0.929–0.981 | 0.991 | 0.951 | 19/50 | 0.961 (0.921–0.997) | 0.953 (0.914–0.984) |
| grouped16 over current | 2048 | 0.947–0.998 | 1.007 | 0.969 | 31/50 | 0.981 (0.941–1.016) | 0.967 (0.929–0.999) |
| wide over current | 2048 | 0.957–1.011 | 1.015 | 0.978 | 33/50 | 0.998 (0.955–1.037) | 0.973 (0.934–1.004) |
| Grouping: grouped16 over unroll4 | 8192 | 1.091–1.200 | 1.022 | 1.126 | 44/50 | 1.295 (1.211–1.381) | 1.009 (1.004–1.013) |
| Width: wide over grouped16 | 8192 | 1.008–1.017 | 1.008 | 1.010 | 41/50 | 1.016 (1.009–1.024) | 1.009 (1.004–1.014) |
| wide over unroll4 | 8192 | 1.103–1.217 | 1.043 | 1.139 | 45/50 | 1.316 (1.229–1.406) | 1.018 (1.010–1.025) |
| unroll4 over current | 8192 | 0.968–1.009 | 1.004 | 0.985 | 27/50 | 1.009 (0.992–1.027) | 0.971 (0.932–1.004) |
| grouped16 over current | 8192 | 1.073–1.194 | 1.054 | 1.114 | 40/50 | 1.307 (1.227–1.389) | 0.980 (0.941–1.012) |
| wide over current | 8192 | 1.086–1.210 | 1.067 | 1.127 | 42/50 | 1.328 (1.246–1.412) | 0.988 (0.949–1.022) |

## Proofs
All 200 kernels verified. There were no failures, fallbacks, exclusions or parity errors, and no duplicate expressions.

| arm | median theorem s | ratio to current | median total s |
|---|---|---|---|
| current | 4.17 | 1.000 | 7.13 |
| unroll4 | 3.99 | 0.991 | 7.00 |
| grouped16 | 3.97 | 0.983 | 6.96 |
| wide | 3.96 | 0.982 | 6.96 |

## Assembly diff and confounds
In all 50 pairs `grouped16` and `wide` differ only where the single 64-bit store is replaced.
- `grouped16` keeps the masks packed in `rcx` and unpacks them with three shifts, so the width effect includes those shifts and is, if anything, overstated.
- `grouped16` is 6 instructions and 28 bytes longer.
- The grouping effect includes computing the bitmap address once instead of four times.
- The identical-copy control does not capture code-placement effects.

## Scope and limits
- Proved: every timed kernel, under the inherited contract (matching lengths, row count a multiple of 16), for `x86-64-v4+vbmi2+vnni+vpopcntdq`, against the spec the current compiler emits.
- Tested only: rejection of swapped stores, output parity, timings. The timing harness is unverified.
- Uncertain: the hardware reason grouping helps, other CPUs, and real workloads.
- Deviations: none.
