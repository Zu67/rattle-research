# Why wide hits the proof step limit

*Corrected 2026-12-30 after independent review. Only the text changed; measurements, predictions and preset verdicts are unchanged.*

Diagnosis only. Released rattle `3237c1496` (binary SHA-256 `f33002fb…47e0`, unchanged), unmodified original spec, default limits. Predictions were pushed first as `ddaa067`. Earlier folders are untouched (`gpr_spill/FROZEN.sha256`: 22 of 22 OK).

## Conclusion

The limit is AnTT's default of 50,000,000 steps for one declaration. Wide spends it on its early chunk lemmas, almost always `chunk0`, which prove the first one or two `mspread` (validity-mask spread) steps of a tile and pass the rest of the tile to a continuation. Those lemmas do not mention the expression's result. Their cost correlates closely with the size of the fully unfolded symbolic result (`fin` in the emitted proof) and identically with the emitted instruction count (steps: <=42 pass, >=44 fail), both of which scale with expression size. On the 50 expressions of `gpr_spill`, that size separates the 29 failures from the 21 passes with no overlap: every pass has an unfolded `fin` of at most 2,610 characters, and every failure at least 2,760. The controlled series agrees. current and gpr+fix prove the same expressions in about 4–5 s. current checks each instruction's symbolic equation in its own small `piece_N` lemma, outside the chunk that walks the block. That split is the likely reason, but it was not tested by changing wide. Subsequent ablations in `wide_perstep` show the causal bottleneck is unfolding the remaining instruction-list tail (`rest{k}`) inside `chunk{k}`, not `fin` size or inline equations alone.

Exact step counts were not obtained. See "What could not be measured".

## 1. Which obligation uses the steps

- `rattle --help` has no verbosity, cost or step-limit option for the theorem step. The reference manual says: "AnTT's step limit, which `rattle` has no option to raise." The bundled AnTT checker (`antt report`) does give each declaration's cost and takes `--step-limit`, but only for an AnTT project. The modules rattle generates for a kernel exist only as checked artifacts, and the generated call-table sources are not in the release tree, so the proofs could not be rechecked as a standalone project. Attempts to rebuild that project failed on missing generated sources and on generated library names that contain hyphens.
- The error text names the declaration. Across the 29 failures, every log names `chunk0`. 25 also name `chunk2`, 8 name `chunk3`, and 3 name `chunk1`. None names a declaration outside `chunk0`–`chunk3`. About half of the exhausted steps are comparisons (unification) and about half are elaboration of terms.
- Isolation, default limit, diagnostic only: copies of a wide proof with every chunk lemma except one removed. The edited files are not proofs of the kernel, because the removed chunks leave "not in scope" errors.
  - p01 (failed), `chunk0` kept: step limit, 9.4–11.1 s. `chunk2` kept: step limit, 8.9 s. `chunk1` kept: no step limit, 3.0 s.
  - p00, p12, p13 (passed), `chunk0` or `chunk2` kept: no step limit, 2.9–6.6 s.
  - Series: `chunk0` alone reaches the step limit on D3 (10.3 s), D4 (22.1 s), N2 (9.5 s) and p01, and not on D1, D2, N4, N6, C2, p12 or p13 (2.4–6.5 s). C2's full proof failed at `chunk1`, and `chunk1` alone reaches the limit (9.2 s) while C2's `chunk0` alone does not (4.7 s).
- So the cost is inside single chunk lemmas, mostly `chunk0`, sometimes `chunk1`, `chunk2` or `chunk3`. At if-nesting depth 4 (series D4) it spreads: 21 chunk lemmas, `chunk0` through `chunk18` plus `chunk24` and `chunk28`, each stop at the limit, and the theorem step takes 96 s. In 18 of those, 99% of the steps went to comparisons.

## 2. Which features predict failure

Features of the 50 expressions, from `results/features50.json`. "Depth" is the if-nesting depth. "Unfolded fin" is the character count of `fin`, the final validity word, after unfolding every named definition it refers to.

| group | n | depth | leaves | unfolded fin | wide theorem |
|---|---|---|---|---|---|
| pressure, depth 2, passed | 9 | 2 | 4 | 1,025–1,499 | 3.9–4.4 s |
| natural, passed | 10 | 0–3 | 1–5 | 358–1,753 | 3.5–5.6 s |
| pressure, depth 3, passed: p12, p13 | 2 | 3 | 8 | 2,356 and 2,610 | 8.3 s and 10.5 s |
| pressure, depth 3, failed | 29 | 3 | 8 | 2,760–3,354 | 12.6–16.8 s |

- Depth alone does not decide it. n01 and n06 have nesting depth 3 and pass, with 4 and 5 leaves. All 29 failures have depth 3 and 8 leaves, but so do p12 and p13, which pass.
- Unfolded `fin` separates the two groups completely on these 50. It grows with the number of leaves and shrinks when a leaf is a constant, because constants need no validity.
- Nullable columns: the number of column references follows the same pattern (failures 10–15, p12 8, p13 9), but it is not independent of result size. Distinct column count does not decide it: p27 fails with 3 columns.
- Nested ifs with nullable arms: every depth-3 pressure expression has them. The difference between p12/p13 and the failures is how many leaves are constants, not whether nullable arms exist.
- Live validity count: the number of register equalities in `chunk0`'s statement is 40 for p12 and 44 for p13, against 36 for p01 and 38 for p30, both failures. More live values in the statement does not mean failure.
- Emitted proof size overlaps: p12 and p13 are 469 KB and 478 KB, and failures are 480–528 KB. Size is a weak predictor.
- Why current and gpr+fix are cheap: on the 29 failures, the median theorem time is 15.8 s for wide, 4.6 s for current, 4.9 s for gpr+fix and 4.8 s for simp+fix. current's expanded symbolic terms are not smaller; its largest unfolded definition on p01 is 4,673 characters, against 3,096 for wide's `fin`. The structural difference is that current's `chunk_0` calls `hold_N` lemmas, and each `hold_N` takes its equation from a separate `piece_N` lemma. `piece_N` states the equation over plain variables (`x0 ≡ m_11 …`) and proves it with `rw`, with no `Block` goal around it. Wide instead writes `eq1 mspread … (unfold sp0 in refl)` inline as an argument of `hold_vec`, inside the chunk whose goal is a `Block` of the whole remaining job. gpr+fix uses wide's inline style but keeps validity in general registers and does not emit the wide spread steps in its first chunks. That current's split is what makes it cheap is suggested by this structure, not shown by an experiment.

## 3. Controlled series

One factor at a time, balanced trees, conditions cycling over the four columns. Depth series: leaves are arithmetic on columns. Nullable series: the depth-3 tree with 0, 2, 4, 6 or 8 of its 8 leaves replaced by the constant 1. Column series: the depth-3 tree with leaves using 1, 2, 3 or 4 distinct columns. Each expression was emitted and proved with current, wide and gpr+fix, and every emitted spec matched current's. Results are in `results/series.jsonl`; the expressions are in `results/series_cases.json`.

| case | varied | unfolded fin | wide | wide theorem | wide failed at | current | gpr+fix |
|---|---|---|---|---|---|---|---|
| D1 | depth 1 | 691 | verified | 3.83 s | | 3.86 s | 3.84 s |
| D2 | depth 2 | 1,619 | verified | 4.29 s | | 4.16 s | 4.28 s |
| D3 | depth 3 | 3,475 | failed | 18.24 s | chunk0, chunk2, chunk3 | 4.83 s | 5.16 s |
| D4 | depth 4 | 7,187 | failed | 96.36 s | 21 chunks | 5.73 s | emitter declined: general registers exhausted |
| N2 | 2 constant leaves | 3,083 | failed | 15.01 s | chunk0, chunk2 | 4.38 s | 4.68 s |
| N4 | 4 constant leaves | 2,691 | verified | 9.26 s | | 4.36 s | 4.60 s |
| N6 | 6 constant leaves | 1,752 | verified | 5.36 s | | 4.20 s | 4.12 s |
| N8 | 8 constant leaves | 31 | verified | 3.78 s | | 3.66 s | 3.85 s |
| C1 | 1 column | 3,475 | failed | 15.56 s | chunk0, chunk3 | 4.44 s | 4.85 s |
| C2 | 2 columns | 3,475 | failed | 11.00 s | chunk1 | 4.70 s | 4.88 s |
| C3 | 3 columns | 3,475 | failed | 16.22 s | chunk0, chunk1, chunk4 | 4.56 s | 5.21 s |

Scaling: unfolded `fin` roughly doubles with each nesting level (691, 1,619, 3,475, 7,187). Wide's time on passing cases rises gently (3.8 s, 4.3 s), then the depth-3 case fails after 18 s and the depth-4 case after 96 s, with 21 lemmas each exhausting the limit. From the isolated `chunk0` runs, the time for `chunk0` alone is 2.4 s at depth 1, 3.0 s at depth 2, 10.3 s at depth 3 (limit hit) and 22.1 s at depth 4 (limit hit). Passing depth-3 cases that are close to the boundary are slow: N4 9.3 s, p13 10.5 s. The cost therefore rises smoothly with result size up to the limit, and the pass/fail boundary on these data lies between unfolded `fin` of about 2,690 and 2,760. Because failed runs stop at the limit, their times are not a measure of the steps they would need.

Predictions, written before the series (`ddaa067`):
1. Early chunk lemmas, above all `chunk0`: mostly right. `chunk0` is named in all 29 original failures, but C2 fails at `chunk1` only, and at depth 4 most chunks fail.
2. Depth 1 and 2 pass, depth 3 with nullable leaves fails, depth 4 fails and needs more: right.
3. Constant leaves lower the cost, and enough of them make a depth-3 expression pass: right. The change happens between 2 and 4 constant leaves.
4. Fewer columns lower the cost somewhat but less than constants: partly right. All three column cases fail, and unfolded `fin` is unchanged. C2 is faster (11.0 s) and fails only at `chunk1`, but one case does not show a trend.
5. A jump from depth 2 to depth 3: the pass/fail outcome jumps, while the isolated-`chunk0` time rises steadily.
6. current is cheaper because it splits equations into `piece_N` lemmas: still only suggested.

### What could not be measured

No step counts. The released rattle gives no per-declaration cost, and the generated modules could not be reassembled into a project for `antt report`. The bundled `antt check` and `antt report` accept `--step-limit N`, but rattle has no option to pass it, so the default is not configurable in normal use. No raised-limit run was made. Any such run would be a diagnostic only, not verification under default settings. The step counts that failing declarations would need are therefore unknown; only the 50,000,000-step ceiling is known for them.

## Established and suggested

Established:
- The failures are single wide chunk lemmas reaching 50,000,000 steps, mostly `chunk0`. Isolation reproduces the limit with that chunk alone.
- On the 50 expressions and the 11 series cases, failure follows the size of the unfolded symbolic result. The boundary is between about 2,690 and 2,760 characters of unfolded `fin`.
- If-nesting depth matters through the number of leaves. Constant leaves reduce the size and can make a depth-3 expression pass. Column count does not change the unfolded size and did not make a depth-3 expression pass.
- current, gpr+fix and simp+fix prove all of these expressions in about 4–6 s.

Suggested, not shown:
- Why an early chunk that only spreads column validity masks pays for the size of the final result. The chunk's goal is a `Block` of the whole remaining job, and the inline `eq1 … (unfold … in refl)` is elaborated inside it. The comparison work may then involve the job's symbolic content. The 99% comparison share at depth 4 fits this, but the mechanism was not isolated.
- That current's separate `piece_N` lemmas are why it stays cheap.

## 4. Remedy options (not implemented)

1. Prove each instruction equation in its own lemma, as current does with `piece_N`, and have wide's chunks use those lemmas. Expected effect: large, if the suggested mechanism is right, since current proves depth 4 in 5.7 s. Effort: medium. It is a change to wide's emitter, plus a retest on the frozen sets.
2. Split the early chunks further, one instruction per lemma, so each declaration carries less work. Expected effect: moderate to large for depth 3. It may not help if the cost comes from the `Block` goal rather than from the number of steps in the chunk. Effort: small to medium.
3. Keep the symbolic result folded, for example by making the large definitions opaque or `abbrev`s that do not unfold during the chunk checks, and unfold only in the final store lemmas that need it. Expected effect: unknown, possibly large, because the predictor is the unfolded size. Effort: medium, with a risk that later lemmas then fail.
4. Share validity computations across leaves and branches so the symbolic result is smaller. Expected effect: moderate. It helps only where subexpressions repeat. Effort: medium to large.
5. Raise the step limit. Not available: rattle has no such option. Even if it were added, it would only move the boundary, and depth 4 already exhausts the limit in 21 lemmas.

## Files

- `PREDICTIONS.md`: predictions, pushed before the series.
- `results/series_cases.json`, `results/series.jsonl`: controlled series.
- `results/isolation_series.log`: isolation runs on the series and on p01, p12, p13.
- `results/features50.json`: features of the 50 gpr_spill expressions.
