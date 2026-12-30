# Plan: grouping versus store width

Frozen before new data. Hashes are in `FROZEN.sha256`, relative to `experiments/proved_blocks`.

## Arms
- `current`: existing compiler.
- `unroll4`: four interleaved 16-bit stores.
- `grouped16`: the wide loop, masks kept in `rcx` until the end, then four adjacent 16-bit stores from one computed address (`grouped.py`).
- `wide`: one 64-bit store.
- `grouped16_aa`: identical copy.

No range rule. `grouped16` keeps the masks packed in `rcx`, the only scratch register the frozen tile proofs carry across tiles, and unpacks them with three `shr rcx, 16`. Those shifts and the extra code bytes are part of the measured width effect. The grouping effect includes computing the address once instead of four times.

## Data and measurement
50 new expressions from the natural generator, seeded from this freeze commit and a later drand round, excluding all earlier expressions. Measurement as before: 2048 and 8192 rows, 41 interleaved samples, 10th percentile, core 2.

The runner clears inherited environment variables, pins and records the compiler hash, rebuilds the library in its own cache, fails an arm whose reference spec is missing or whose spec, contract or invariants differ, and rechecks binary hashes before timing.

## Analysis
Speedup = baseline time / treatment time, geometric mean, paired bootstrap over expressions (20000 resamples).
- Primary: grouping (`grouped16` over `unroll4`) and width (`wide` over `grouped16`) at each row count. Decisions use a Bonferroni-adjusted 98.75% interval for these four comparisons. 95% intervals are also shown.
- Helps at a row count: speedup >= 1.03 and adjusted lower end > 1. Grouping overall: helps, mixed or does not help.
- Width at each row count: helps; otherwise equivalent if the adjusted interval lies wholly inside (0.97, 1.03); otherwise hurts if speedup <= 1/1.03 and adjusted upper end < 1; otherwise inconclusive.
- Secondary, descriptive: median, mean without the top two, and a split at the median cost of the `current` kernel at 2048 rows into cheap and expensive halves; `wide` over `unroll4`; each arm over `current`.
- Noise is acceptable if the control's 95% interval is within 1% of 1.
- Failures, fallbacks and excluded expressions are listed.
