# 90-Second Technical Demo Script

Walkthrough script using [`spark/scripts/demo.sh`](https://github.com/Zu67/rattle-spark/blob/02d985e7be6f8fe6c68094d9729a95210ea4abbd/scripts/demo.sh) with upstream Rattle `3237c1496`. See [`REPRODUCIBILITY.md`](REPRODUCIBILITY.md) and [`FINAL_VERDICT.md`](FINAL_VERDICT.md) for environment setup and full benchmark numbers.

## Setup
- Linux x86-64 machine with `RATTLE_ROOT` pointing to built `anthropics/rattle@3237c1496` and PySpark 4.0.1 installed.
- Warm the proof cache once so the walkthrough runs smoothly, while showing a cold proof at least once.

## Script

**0:00–0:10 — Hook**
"Query engines compile SQL to native code, but nothing checks that the machine code actually implements the query. I built a compiler that turns a Spark SQL projection into native SIMD code with a machine-checked proof down to the x86-64 executable, and then I tried hard to break it."

**0:10–0:40 — Live run: `cd rattle-spark && ./scripts/demo.sh --rows 10000`** (checkout [rattle-spark @ `02d985e7be6f8fe6c68094d9729a95210ea4abbd`](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd))
Narrate the printed steps (`prove=True` default):
1. Live PySpark table with NULLs and mixed `CASE` branches.
2. Ordinary Spark SQL.
3. Catalyst `optimizedPlan()` -> IR -> Variant E SIMD tiles (`can_lower`, `uses_simd`).
4. Compile `unproved-so` (`eval_tile8` `ctypes` ABI) and run `rattle theorem` + `rattle verdict -O3` on the static-PIE (~13–15 s cold).
5a. Execute proved static-PIE Variant E via public API `execute_sql(..., proved=True, variant='E')` with lossless PySpark parity and wall time.
5b. Execute `unproved-so` SIMD `ctypes` wrapper and compare every row to live PySpark.

Say explicitly: "Step 4 compiles the `unproved-so` and also proves the static-PIE. Step 5a *executes* that proved Variant E PIE through the public API. Step 5b times an in-process shared library labeled `unproved-so`, because Rattle's verdict mode refuses exported C functions. I don't call the shared library verified."

**0:40–1:05 — Silent-bug beat**
Show the analyzed-vs-optimized plan mismatch:
```sql
-- ANSI, (a, b) = (NULL, 2147483647)
SELECT (b + 1) + a FROM t;
```
"Spark's optimizer rewrites this to `(b + a) + 1`, so Spark returns NULL. My first extractor read the analyzed plan and raised overflow instead. The proof couldn't catch it, because the spec was generated from the same wrong plan. Differential testing against live Spark caught it."
Then show an `eval_tile8` mutation (e.g., dropping the left-NULL overflow gate) rejected by `rattle theorem`.

**1:05–1:25 — Honest boundaries beat**
- "The proof starts at the generated specification. The Spark extractor is trusted and tested."
- "Against `clang -O3` C, the generated SIMD kernels are 1.16x to 2.24x slower as cached `unproved-so` timings. FIFO-vs-C-file-I/O at 1M rows is descriptive only — different process and I/O boundary, high run-to-run variance, not a kernel win. In-process C is still ~10x faster. Variant E trails Variant A on the FIFO worker because Rattle does not inline `asm fn`."
- "On a frozen 120-query unseen suite the SIMD path proved 66 of 120 (55%), with 0 wrong answers in 1,026 live Spark batches. Completeness missed 95% across 8 distinct extractor/generator failure codes."
- "The public SQL API defaults to scalar Variant A; explicit `variant='E'` with `proved=True` runs the proved static-PIE Variant E."

**1:25–1:30 — Close**
"The result is a correctness result with an honest performance gap, and a record of the bugs that adversarial testing found."

## Do not say
- "Verified Spark SQL end to end."
- "Faster than C" or "beats optimized C."
- "The demo runs verified SIMD" for **step 5b** (that path times the `unproved-so`). Step 5a is the proved static-PIE Variant E execute.
- "We beat libdeflate" or "we beat Photon."
- Completeness 95% (measured 55.0%).
- Substituting `.so` or in-process C kernel times for verified-executable performance.
