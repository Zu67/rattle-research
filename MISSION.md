# Mission

## Core Research Objective

Determine whether Anthropic's **Rattle** (`https://github.com/anthropics/rattle`)—a Rust-like, dependently-typed systems language with AnTT formal verification down to x86-64 Linux executable bytes—can serve as a practical, high-performance, formally verified foundation for native data-processing execution and Apache Spark / Databricks acceleration.

## Two Parallel Research Tracks

### Project A — Rattle Native Execution (`rattle-native`)
Investigate Rattle interoperability, verified computational primitives, columnar execution, Apache Arrow integration, SIMD (AVX2 / AVX-512), compression, and native execution performance relative to C/Rust/Python baselines (`zlib`, `libdeflate`, `pyarrow`). Implementation: [rattle-columnar](https://github.com/Zu67/rattle-columnar/tree/d967723a6575563e3757828e3d8c39629a11928c).

### Project B — Rattle Spark Compiler (`rattle-compiler`)
Investigate automatic Spark expression compilation to Rattle/MIR, Spark SQL semantic preservation, operator fusion, AnTT formal verification, compiler optimization, compilation/verification latency, and Databricks runtime integration (Project Rattle-Spark). Implementation: [rattle-spark](https://github.com/Zu67/rattle-spark/tree/02d985e7be6f8fe6c68094d9729a95210ea4abbd).

## Operating Principles

1. **Evidence over speculation:** Clearly separate verified measurements from architectural hypotheses. Preserve negative results and bottlenecks.
2. **Independent experimentation before convergence:** Share verified primitives, benchmarks, and interface contracts where natural, but do not force premature architectural unification before experimental evidence supports it.
3. **Adversarial technical review:** Treat an external reviewer as an independent technical reviewer empowered to challenge architectural assumptions, formal verification claims, and benchmark methodology.
