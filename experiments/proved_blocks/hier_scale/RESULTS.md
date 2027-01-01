# Study 2 Results — Multi-Level Hierarchical Scaling Past 20k Nodes

**Branch:** `study/hier-scale`
**Plan freeze:** `5d6ab8b` | **Post-freeze unseen seed:** `2026123103`
**Verifier:** Released `rattle` (`sha256: f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`, default 50M step limit, 0 axioms/admits/escapes)

---

## 1. Conclusion First

Hierarchical composition proved all four post-freeze low-reuse cases, up to **28,917 nodes with 580/580 distinct stages**, in **2,495.5 s cold / 431.4 s warm** at **6.90 GB peak RSS**, with no proof wall in the successful run. Every low-reuse exponent increased at the fourth point (**cold 0.863 → 0.929**, **peak RSS 0.580 → 0.690**, **top-kernel 0.986 → 1.177**), and between the two largest points every time metric grew at least roughly linearly.

### Proved (Mechanically Verified via Released `rattle verdict`)
- **20,015-node wall broken:** The exact `scale_20k_wide_shared_dag` expression (20,015 nodes, 274 stages) that previously hit Rattle's 50M-step elaboration limit under flat composition now proves end-to-end via 2-level hierarchy (`levels=[24, 9]`) in **185.2 s cold / 57.6 s warm** at **2.12 GB peak RSS** against byte-identical unmodified `specs.antt` (`spec_identical=True`, `run_rc=0`).
- **End-to-end proofs up to 50,166 nodes:** All 5 points of the high-reuse irreducible ladder (`2,508` to `50,166` nodes) proved end-to-end at default limits. At **50,166 nodes** (`irred_chain_50000`, 1,792 stages, depth 2, `levels=[112, 7]`), cold proof took **954.1 s** (**920.6 s warm**) at **6.57 GB peak RSS**.
- **Post-freeze zero-reuse ladder (3,601 to 28,917 nodes, 100% distinct stages, 99.99%–100% simplification retention):** Proved end-to-end at 3,601 nodes (77/77 distinct stages, **362.8 s cold / 33.7 s warm**, 1.65 GB), 7,217 nodes (140/140 distinct, **619.7 s cold / 62.1 s warm**, 2.24 GB), 14,451 nodes (288/288 distinct, **1,203.6 s cold / 165.7 s warm**, 3.70 GB), and 28,917 nodes (580/580 distinct, depth 2, `levels=[40, 3]`, **2,495.5 s cold / 431.4 s warm**, top-kernel **245.2 s**, 6.90 GB). Both the cold and warm runs of the 28,917-node case finished with `ok=True`, `spec_identical=True` and `run_rc=0`; the cold run started from an empty cache (0 stage or sub-kernel cache hits).
- **Post-freeze unseen suite (2/2 proved):** `unseen_irred_sum_15k` (15,255 nodes, 2,031 stages / 38 distinct, **358.8 s cold / 113.7 s warm**, 2.43 GB) and `unseen_irred_tree_25k` (25,287 nodes, 905 stages / 13 distinct, **408.5 s cold / 269.4 s warm**, 3.99 GB).
- **Negative controls (2/2 rejected):** Both `mut_level1_spec_mismatch` (rejected at Level-2 theorem) and `mut_level2_spec_mismatch` (rejected at top-kernel theorem) were rejected by `rattle theorem`.

### Tested (Measured Empirically)
- **Differential testing (12/12 proved ELFs clean):** Every proved binary across the direct wall-breaker, 5-point high-reuse ladder, 4-point low-reuse ladder, and 2 unseen shapes passed 112 runs / **31,360 rows** (`diff` + `diff-fast`, 0 mismatches) plus the `SIGTRAP` stack-guard trap (**376,320 rows** total).
- **Split scaling exponents (two distinct regimes):**
  - **High-reuse ladder (2.5k–50k nodes, 3 distinct stages):** `cold_wall_s ~ N^1.064` (`R²=0.9748`), `warm_wall_s ~ N^1.312` (`R²=0.9927`), `kernel_sec ~ N^1.190` (`R²=0.9665`), `stage_wall_s ~ N^0.008` (flat at ~10 s), `peak_rss_mb ~ N^0.654` (`R²=0.9510`). At **50k nodes**, warm ≈ cold (**920.6 s vs 954.1 s**): greedy partitioning (**404.2 s**, 42.4%) and top-level kernel proof (**394.9 s**, 41.4% — `theorem` 329.0 s) dominate, while stage proving is only 1.1%.
  - **Low-reuse ladder (3.6k–28.9k nodes, 4 points, 100% distinct stages):** `cold_wall_s ~ N^0.929` (`R²=0.9953`), `stage_wall_s ~ N^0.876` (`R²=0.9969`), `warm_wall_s ~ N^1.243` (`R²=0.9899`), `kernel_sec ~ N^1.177` (`R²=0.9575`), `peak_rss_mb ~ N^0.690` (`R²=0.9780`). On zero-reuse expressions, **stage proving dominates cold wall time (74.5%–83.6%)**, giving a **5.8–10.8× warm-cache speedup** (5.8× at 28,917 nodes).
    - Doubling from 14,451 to 28,917 nodes increased cold time **2.07×** (local exponent 1.051), warm time **2.60×** (1.380), top-kernel time **2.73×** (1.449) and peak RSS **1.87×** (0.899). The sublinear three-point fits therefore understate growth at the larger sizes. The 28,917-node low-reuse case used more memory (**6,895.5 MB**, in `contracts`) than the 50,166-node high-reuse case (6,567.7 MB). Its warm run was dominated by the top-kernel proof (**241.9 s**, 56.1%) and partitioning (**152.5 s**, 35.4%).

### Uncertain / Open Gaps / Walls
- **100k nodes (`irred_chain_100000`) not attempted:** At 50,166 nodes, top-kernel `theorem` already uses **6.57 GB RSS** and **329 s**, and greedy partitioning takes **404 s** (growing superlinearly). Extrapolating to 100k nodes approaches the 16 GB host memory ceiling (~13 GB for `kernel theorem`) and exceeds the `K2` >15-minute single-step budget. The next scaling bottleneck is **not** stage proving or Rattle's 50M-step limit, but (a) superlinear Python greedy partitioning (`part_s`) and (b) top-level whole-expression `kernel/specs.antt` + `theorem` memory/time.
- **Simplification retention on primary & unseen shapes was 75.8%–86.4% (below the 90% target in `PLAN.md`):** `irred_chain_*` retained 85.8%–86.4% of nodes and the two unseen shapes retained 75.8% and 85.9% (compiled unsimplified). The post-freeze `low_reuse_chain_*` family achieved **99.99%–100.0% retention** (`ret = 0.9999` at 28,917 nodes, which simplifies to 28,914; `ret = 1.0000` for the other three).
- **`low_reuse_chain_20000` (28,917 nodes, `ret = 0.9999`):** The fresh run with `BLOCKS_CACHE` set succeeded, and no proof wall was reached. An earlier run failed immediately at `stage_proof` because `$BLOCKS_CACHE` was unset; that environment failure recorded no proof wall time, and the fit uses only the successful run. `low_reuse_chain_50000` (supported by the driver) was not run.

---

## 2. Predictions vs Outcomes (`PLAN.md` frozen at `5d6ab8b`)

| ID | Preregistered Prediction | Outcome | Verdict |
|---|---|---|---|
| **P1 (Break 20k Wall)** | `scale_20k` (20,015 nodes) and `irred_20k` prove E2E, RSS `<= 5 GB`, 0 diff mismatches | `scale_20k`: 185.2 s, **2.12 GB**; `irred_chain_20000`: 293.5 s, **3.25 GB**; both 31,360-row diff clean | **Met** (note `irred_20k` retention was 0.858 vs 0.90 target) |
| **P2 (50k Irreducible E2E)** | `irred_50k` proves E2E via 2–3 levels, RSS `<= 12 GB` | `irred_chain_50000` (50,166 nodes, depth 2): **954.1 s cold / 920.6 s warm**, **6.57 GB RSS**, diff clean | **Met** (retention 0.858 vs 0.90 target) |
| **P3 (100k Probe & Exponents)** | Probe 100k; fit `alpha <= 1.45`, `beta <= 1.25` | High-reuse `alpha = 1.064` (warm `1.312`), `beta = 0.654`; low-reuse (4 points) `alpha = 0.929` (warm `1.243`), `beta = 0.690`; 100k not run (near 16 GB / K2 wall) | **Partial** (point estimates below bounds, though 95% CIs on n=4–5 points are wide — e.g. high-reuse cold [0.75, 1.38], warm [1.11, 1.52]; low-reuse cold [0.74, 1.12], kernel [0.42, 1.93]; 100k wall characterized by extrapolation) |
| **P4 (Unseen Suite, seed 2026123103)** | 15k and 25k unseen irreducible shapes prove E2E + diff clean | Both proved (`358.8 s / 2.43 GB` and `408.5 s / 3.99 GB`), 31,360-row diff clean | **Met** (retentions 0.758 and 0.859 vs 0.90 target) |
| **P5 (Negative Controls)** | 2/2 sub-kernel spec-mismatch controls (L1, L2) rejected at `theorem` | 2/2 rejected (`mut_level1` at L2 theorem; `mut_level2` at kernel theorem) | **Met** |

---

## 3. Complete Benchmark Results (`study2_results.json`)

All 12 proved binaries verified `spec_identical=True`, `run_rc=0`, 112 runs / 31,360 differential rows (0 mismatches), and `SIGTRAP` stack trap.

| Family | Case | Raw / Simp (Ret) | Stages (Distinct) | Depth / Levels | Part (s) | Stage (s) | Sub-K (s) | Kernel (s) | Cold (s) | Warm (s) | Peak RSS (MB) |
|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|
| Wall-breaker | `scale_20k_wide_shared_dag` | 20,015 / 717 (0.036) | 274 (28) | 2 / `[24, 9]` | 3.3 | 60.9 | 70.2 | 49.8 | **185.2** | **57.6** | 2,119.5 |
| High-reuse | `irred_chain_2500` | 2,508 / 2,166 (0.864) | 90 (3) | 1 / `[6]` | 8.5 | 10.1 | 11.4 | 13.8 | **44.0** | **19.3** | 1,040.5 |
| High-reuse | `irred_chain_5000` | 5,016 / 4,316 (0.860) | 179 (3) | 1 / `[12]` | 18.4 | 9.9 | 11.7 | 15.8 | **56.4** | **35.2** | 1,076.2 |
| High-reuse | `irred_chain_10000` | 10,033 / 8,616 (0.859) | 359 (3) | 2 / `[23, 2]` | 42.0 | 9.9 | 31.4 | 45.2 | **131.4** | **91.4** | 1,785.1 |
| High-reuse | `irred_chain_20000` | 20,066 / 17,216 (0.858) | 717 (3) | 2 / `[45, 3]` | 100.7 | 9.9 | 50.6 | 120.1 | **293.5** | **240.2** | 3,253.5 |
| High-reuse | `irred_chain_50000` | 50,166 / 43,016 (0.858) | 1,792 (3) | 2 / `[112, 7]` | 404.2 | 10.3 | 52.9 | 394.9 | **954.1** | **920.6** | 6,567.7 |
| Low-reuse* | `low_reuse_chain_2500` | 3,601 / 3,601 (1.000) | 77 (77) | 1 / `[6]` | 12.5 | 296.8 | 30.4 | 22.8 | **362.8** | **33.7** | 1,651.4 |
| Low-reuse* | `low_reuse_chain_5000` | 7,217 / 7,217 (1.000) | 140 (140) | 1 / `[10]` | 25.8 | 517.8 | 44.3 | 31.4 | **619.7** | **62.1** | 2,240.0 |
| Low-reuse* | `low_reuse_chain_10000` | 14,451 / 14,451 (1.000) | 288 (288) | 2 / `[21, 2]` | 65.3 | 923.3 | 123.1 | 89.8 | **1,203.6** | **165.7** | 3,696.2 |
| Low-reuse* | `low_reuse_chain_20000` | 28,917 / 28,914 (0.9999) | 580 (580) | 2 / `[40, 3]` | 142.4 | 1,858.8 | 239.4 | 245.2 | **2,495.5** | **431.4** | 6,895.5 |
| Unseen | `unseen_irred_sum_15k` | 15,255 / 11,557 (0.758) | 2,031 (38) | 2 / `[135, 13]` | 40.9 | 94.7 | 153.7 | 68.8 | **358.8** | **113.7** | 2,429.9 |
| Unseen | `unseen_irred_tree_25k` | 25,287 / 21,716 (0.859) | 905 (13) | 2 / `[61, 5]` | 98.4 | 39.9 | 100.8 | 165.5 | **408.5** | **269.4** | 3,987.5 |

*Post-freeze addition: 100% distinct stages (0% within-expression stage reuse). Note: `Sub-K (s)` includes `hier_group_s` (e.g., `153.7 = 0.7 + 153.0` on `unseen_irred_sum_15k` and `100.8 = 1.2 + 99.6` on `unseen_irred_tree_25k`).*

---

## 4. Split Scaling Fits (`T(N) ~ c · N^α`, `RSS(N) ~ c' · N^β`)

*Note: These are small-sample empirical fits (`n=4–5` points) with wide 95% confidence intervals, not asymptotic scaling laws.*

| Regime (Points) | Metric | Exponent | Coeff | R² | Dominant Bottleneck |
|---|---|---:|---:|---:|---|
| High-reuse (`n=5`, 2.5k–50k) | `cold_wall_s` | **1.064** | 8.18e-3 | 0.9748 | At 50k: `part_s` (42.4%) + `kernel_sec` (41.4%) |
| High-reuse (`n=5`, 2.5k–50k) | `warm_wall_s` | **1.312** | 5.63e-4 | 0.9927 | Warm ≈ cold at 50k (920.6 s vs 954.1 s) |
| High-reuse (`n=5`, 2.5k–50k) | `stage_wall_s` | **0.008** | 9.35 | 0.2818 | Flat (~10 s, only 3 distinct stages) |
| High-reuse (`n=5`, 2.5k–50k) | `kernel_sec` | **1.190** | 8.91e-4 | 0.9665 | Top-level `rattle theorem` (329.0 s at 50k) |
| High-reuse (`n=5`, 2.5k–50k) | `peak_rss_mb` | **0.654** | 4.97 | 0.9510 | 6.57 GB at 50k (top-level `theorem`) |
| Low-reuse* (post-freeze, n=4, 3.6k–28.9k) | `cold_wall_s` | **0.929** | 1.72e-1 | 0.9953 | Stage proving (74.5%–83.6% of cold wall) |
| Low-reuse* (post-freeze, n=4, 3.6k–28.9k) | `stage_wall_s` | **0.876** | 2.21e-1 | 0.9969 | ~3.2–3.9 s/distinct stage across 3 workers |
| Low-reuse* (post-freeze, n=4, 3.6k–28.9k) | `warm_wall_s` | **1.243** | 1.15e-3 | 0.9899 | 5.8–10.8× faster than cold when cached |
| Low-reuse* (post-freeze, n=4, 3.6k–28.9k) | `kernel_sec` | **1.177** | 1.20e-3 | 0.9575 | 9.8% of cold wall at 28.9k; 148.3 s in `theorem` |
| Low-reuse* (post-freeze, n=4, 3.6k–28.9k) | `peak_rss_mb` | **0.690** | 5.36 | 0.9780 | 6.90 GB at 28.9k (top-level `contracts`) |

---

## 5. Negative Controls

| Control | Mutated Crate | Level | Rejected? | Failed Phase |
|---|---|---:|---|---|
| `mut_level1_spec_mismatch` | `l1_4b9215c253b7` | 1 | **Yes** | `level_2_l2_a88d6f89cf30` (`rattle theorem`) |
| `mut_level2_spec_mismatch` | `l2_a88d6f89cf30` | 2 | **Yes** | `kernel_theorem` (`rattle theorem`) |
