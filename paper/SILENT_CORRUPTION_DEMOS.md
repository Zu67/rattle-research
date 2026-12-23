# Silent Data-Corruption Demonstrations

Every item below comes from bugs caught during development and differential testing of [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd). Each item includes its minimal reproducer and whether the proof layer could catch it.

**Honest framing:** these bugs were mostly found by **differential testing against live PySpark and by adversarial review**, not by the theorem prover alone. The formal proofs reject *kernel* mutations (wrong lane value, wrong validity, dropped overflow gate); the *front-end and harness* bugs were outside the proof boundary. The paper must say this.

| # | Finding | Where | Caught by | Formal proof involved? | Status |
|---|---|---|---|---|---|
| 1 | F-046 / EXT-05 left-NULL overflow | Evaluator, codegen, specs | Differential testing vs live Spark | Yes, after fix: eager-right-error mutant rejected by `rattle theorem` | Fixed in [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) |
| 2 | F-054 ANSI overflow/NULL via Catalyst reassociation | Extractor (`analyzed()` vs `optimizedPlan()`) | Differential testing vs live Spark | No (front end is trusted) | Fixed in [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) |
| 3 | F-067 duplicate alias positional mismatch | Spark fallback | Differential testing | No (fallback outside verified path) | Fixed in [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) |
| 4 | F-036 unsound constant-fold helper binding | Helper/spec binding | Code & proof audit | Intended: mutation rejected by `rattle theorem`; evidence weakened by F-086 | Fixed in [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) |
| 5 | F-083 / EXT-09 integer width-casting parity | Demo/benchmark comparator | Comparator audit | No (test oracle) | Fixed in [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd) |

---

## 1. F-046 — right-child overflow evaluated when the left child is NULL

Spark evaluates null-intolerant binary operators left first. If the left operand is NULL, the right operand is not evaluated, so its overflow cannot fire.

```sql
-- ANSI mode, row (a, b) = (NULL, 2147483647)
SELECT a - (b + 1) FROM t;   -- Spark: NULL
SELECT (b + 1) - a FROM t;   -- Spark: ARITHMETIC_OVERFLOW
SELECT a - (b + 1) FROM t;   -- row (0, 2147483647): ARITHMETIC_OVERFLOW
```

In an earlier revision of rattle-spark, `evaluate.py`, `codegen.py` and `specs.py` evaluated both children eagerly, so `a - (b + 1)` on `(NULL, INT_MAX)` raised overflow instead of returning NULL. Because the spec and the implementation shared the mistake, a proof against that spec would not have caught it; live Spark comparison did. After the fix, audit confirmed an `ovf_drop_left_null_gate` mutation of `eval_tile8` is rejected (`kind=proof`), and an `eager_right_error` mutant was rejected under compositional proofs (G1-B re-audit at `b471ec9d`).

Frozen semantics: `left_over OR ((left_null = false) AND (right_over OR op_over))`.

## 2. F-054 — extracting the analyzed plan instead of the plan Spark executes

Catalyst rewrites `(b + 1) + a` into `(b + a) + 1`. With `analyzed()`, the extractor saw the original order.

```sql
-- ANSI, INT32, row (a, b) = (NULL, 2147483647)
SELECT (b + 1) + a FROM t;
-- Spark (optimized plan (b + a) + 1): NULL
-- Rattle A/C/E proved kernels before fix: ARITHMETIC_OVERFLOW (at 7, 8 and 9 rows)
```

Also diverged: `(b + 1) + (a + 0)`, `((b + 1) + a) - 0`, `(b + 1) + a + 0`. Not rewritten: `(b + 1) * a`, `(b + 1) - a`. The pre-extraction checker compared against the same analyzed snapshot, so it could not see the rewrite. Fix: extract `optimizedPlan()`. Side effects F-058 (P0, view inlining gave silent wrong answers) and F-059 were fixed in PR #12.

## 3. F-067 — duplicate output names rebuilt by name in the Spark fallback

```python
# engine.py:152 at a5e1ce7 (buggy)
rows = [tuple(row[name] for name in columns) for row in collected]
# after fix
rows = [tuple(row) for row in collected]
```

```sql
SELECT 1 AS x, 10 AS x;                 -- buggy fallback: (1, 1)     Spark: (1, 10)
SELECT CAST(NULL AS INT) AS x, 10 AS x; -- buggy fallback: (NULL, NULL) Spark: (NULL, 10)
SELECT a.c, b.c FROM t a JOIN t b;      -- buggy fallback: (1,1),(1,1),(2,2)
```

PySpark `Row.__getitem__(str)` returns the first field with that name. Multi-output queries always take the fallback in Milestone 1. The Rattle path (single output) was unaffected.

## 4. F-036 — helper binding under constant folding, and a mutation test that can lie

F-036: when the optimizer folded `a + (1 + 2)` inside a surviving helper subtree, `aligned_plans` found no canonical match and bundle generation failed closed. Fixed in rattle-spark with origin-based binding; `add_chain_12/20/50_inner_fold` prove under `rattle verdict -O3`.

The regression test mutates a helper body to return a constant:

```python
# tests/test_helpers.py:165-173
def _mutate_first_helper(source: str) -> str:
    ...
    head, _tail = chunk.rsplit("Ok((", 1)
    return source[:body_open] + head + "Ok((false, 0i32))" + source[close:]
```

```python
# tests/test_f036.py in rattle-spark (earlier revision)
mutated = _mutate_first_helper(source)
ok, log, _seconds = run_theorem(post, source_text=mutated, spec_project=pre)
self.assertFalse(ok, log[-2000:])
self.assertTrue("FAIL_THEOREM" in log or "grind found no proof" in log or "found 1 error" in log, ...)
```

F-086 (P2, EXT-10): the test submits only the mutant and accepts "found 1 error". If proof generation itself is broken (as in F-084, where a missing contract field ends in "found 1 error"), the test still reports "mutation detected". Required gate: prove the unmodified program first and assert it passes; credit a kill only if the original passes and the mutant fails a functional obligation. Until the subsequent fix lands and audit verifies it, do not present the F-036 mutation kill as validated evidence.

## 5. F-083 / EXT-09 — parity comparator accepts different integers

```python
# rattle_spark/demo.py in rattle-spark (earlier revision)
got_vals = np.asarray(harness_result.numpy_values)
...
if got_vals.dtype != spark_vals.dtype:
    got_vals = got_vals.astype(spark_vals.dtype, copy=False)
```

```python
# benchmarks/g1b_breakdown_bench.py:221-223
ok = (
    got_vals.dtype == spark_vals.dtype or True
) and len(got_vals) == len(spark_vals)
...
ok_vals = bool(np.array_equal(got_vals[spark_mask], spark_vals[spark_mask].astype(got_vals.dtype, copy=False)))
```

Reproduction: native INT64 `4294967297` vs Spark INT32 `1` passes as "bit-identical"; float64 `1.5` vs INT32 `1` passes in `results_match`. Not a proof-soundness hole; recorded 75/75 checks were unaffected because inputs were small and same-width. It does weaken the harness as evidence.

---

## Demo script mapping
- Beat "silent bug": run F-054 or F-046 repro on the pre-fix commit vs live Spark, then show the fixed kernel matching Spark. Show an `eval_tile8` mutation being rejected by `rattle theorem`.
- Beat "honest limits": show F-083 (comparator) to make the point that the test oracle is trusted too.
