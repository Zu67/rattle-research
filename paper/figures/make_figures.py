"""Render architecture diagrams as PNG + SVG with matplotlib (no mermaid CLI needed).
Run from repo root:  python3 paper/figures/make_figures.py
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from pathlib import Path

OUT = Path(__file__).resolve().parent

PROVED = dict(fc="#dff0d8", ec="#2e7d32")      # inside Rattle verdict
TRUSTED = dict(fc="#fde2e1", ec="#c62828")     # trusted, not proved
UNPROVED = dict(fc="#fff3cd", ec="#b8860b")    # checked at crate level only / unproved .so
NEUTRAL = dict(fc="#e8eef7", ec="#34507a")


def box(ax, x, y, w, h, text, style, fs=8.5, bold=False):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.08",
                                linewidth=1.4, **style))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fs,
            fontweight="bold" if bold else "normal", wrap=True)


def arrow(ax, p, q, text=None, color="#333", ls="-", rad=0.0):
    ax.add_patch(FancyArrowPatch(p, q, arrowstyle="-|>", mutation_scale=12, linewidth=1.2,
                                 color=color, linestyle=ls, connectionstyle=f"arc3,rad={rad}"))
    if text:
        mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
        ax.text(mx, my + 0.12, text, ha="center", va="bottom", fontsize=7.2, color=color)


def legend(ax, y):
    items = [(PROVED, "Proved by AnTT + rattle verdict -O3 (static-PIE machine code)"),
             (UNPROVED, "Crate-level checked only / unproved .so (NOT a verdict)"),
             (TRUSTED, "Trusted, outside every proof (TCB)")]
    x = 0.3
    for st, lab in items:
        ax.add_patch(FancyBboxPatch((x, y), 0.35, 0.25, boxstyle="round,pad=0.01", linewidth=1.2, **st))
        ax.text(x + 0.45, y + 0.12, lab, va="center", fontsize=7.5)
        x += 0.45 + 0.075 * len(lab) + 0.4


def spark():
    fig, ax = plt.subplots(figsize=(14, 8.2))
    ax.set_xlim(0, 14); ax.set_ylim(0, 8.2); ax.axis("off")
    ax.set_title("rattle-spark: Spark SQL -> verified x86-64 machine code (proof boundary as of main@18490b8e)",
                 fontsize=12, fontweight="bold")
    # trusted front half
    box(ax, 0.3, 6.3, 2.2, 0.9, "Spark SQL text\n(live PySpark 4.0.1)", NEUTRAL)
    box(ax, 3.0, 6.3, 2.4, 0.9, "Catalyst\noptimizedPlan()", TRUSTED)
    box(ax, 5.9, 6.3, 2.4, 0.9, "extract_sql\n-> rattle-spark-ir/1", TRUSTED)
    box(ax, 8.8, 6.3, 2.2, 0.9, "optimize()\n(rewrites)", TRUSTED)
    box(ax, 11.4, 6.3, 2.3, 0.9, "codegen + spec/proof\ngenerator (Python)", TRUSTED)
    for a, b in [(2.5, 3.0), (5.4, 5.9), (8.3, 8.8), (11.0, 11.4)]:
        arrow(ax, (a, 6.75), (b, 6.75))
    box(ax, 5.9, 4.9, 2.4, 0.8, "bounded sampled-row checker\n(check / gate: NOT a proof)", TRUSTED, fs=7.5)
    arrow(ax, (7.1, 6.3), (7.1, 5.7), ls="--")
    # generated artifacts
    box(ax, 8.8, 4.6, 2.2, 0.9, "pre-opt spec\n(agrees / batch_agrees)", NEUTRAL, fs=8)
    box(ax, 11.4, 4.6, 2.3, 0.9, "generated kernel\n(Variant A scalar /\nE SIMD tile8)", NEUTRAL, fs=8)
    arrow(ax, (12.55, 6.3), (12.55, 5.5))
    arrow(ax, (11.4, 5.05), (11.0, 5.05))
    # proved path
    box(ax, 6.2, 2.9, 3.2, 1.0, "rattle theorem\n(AnTT checks generated proofs\nagainst contracts)", PROVED, fs=8)
    box(ax, 9.8, 2.9, 3.9, 1.0, "rattle verdict -O3\nMIR -> x86-64 static-PIE,\nmachine-code refinement", PROVED, fs=8)
    arrow(ax, (12.0, 4.6), (8.4, 3.9))
    arrow(ax, (9.4, 3.4), (9.8, 3.4))
    box(ax, 9.8, 1.3, 3.9, 1.0, "proved static-PIE ELF\ncontracts on eval_row / run_batch /\neval_tile8; main = file I/O", PROVED, fs=8)
    arrow(ax, (11.75, 2.9), (11.75, 2.3))
    # unproved path
    box(ax, 1.2, 2.9, 3.6, 1.0, "rattle link --unproved --image\n-> .so  (label: unproved-so)", UNPROVED, fs=8)
    arrow(ax, (11.6, 4.6), (4.6, 3.8), ls="--", color="#8a6d00")
    box(ax, 1.2, 1.3, 3.6, 1.0, "Python ctypes + Arrow/NumPy buffers\ndemo.sh step 5 times THIS path", UNPROVED, fs=8)
    arrow(ax, (3.0, 2.9), (3.0, 2.3), color="#8a6d00")
    # execution boundary
    box(ax, 5.4, 1.3, 3.6, 1.0, "RSK1 batch file / RSO1 output\nhost marshaling, Spark fallback\n(engine.py)", TRUSTED, fs=8)
    arrow(ax, (9.8, 1.8), (9.0, 1.8), color="#c62828")
    arrow(ax, (5.4, 1.8), (4.8, 1.8), ls=":")
    legend(ax, 0.35)
    fig.tight_layout()
    for ext in ("png", "svg"):
        fig.savefig(OUT / f"spark_pipeline.{ext}", dpi=170)
    plt.close(fig)


def columnar():
    fig, ax = plt.subplots(figsize=(14, 7.6))
    ax.set_xlim(0, 14); ax.set_ylim(0, 7.6); ax.axis("off")
    ax.set_title("rattle-columnar: fused (de)compress/decode -> filter -> projection, and the Level-3 vs Level-5 boundary",
                 fontsize=12, fontweight="bold")
    box(ax, 0.3, 5.6, 2.6, 0.9, "compressed pages\n(zlib RFC 1950 / RLE /\nFOR bit-pack / dict)", NEUTRAL, fs=8)
    box(ax, 3.5, 5.6, 2.8, 0.9, "decompress / decode\n(upstream verified\nzip::decompress in 3B)", NEUTRAL, fs=8)
    box(ax, 6.9, 5.6, 2.3, 0.9, "predicate mask tile\nAVX-512 vpcmp*", NEUTRAL, fs=8)
    box(ax, 9.8, 5.6, 1.9, 0.9, "compact\nvpcompress{q,d}", NEUTRAL, fs=8)
    box(ax, 12.2, 5.6, 1.5, 0.9, "project\n(a*3+b)", NEUTRAL, fs=8)
    for a, b in [(2.9, 3.5), (6.3, 6.9), (9.2, 9.8), (11.7, 12.2)]:
        arrow(ax, (a, 6.05), (b, 6.05))
    ax.text(7.0, 5.25, "dataflow only (colors below show each artifact's proof level); no intermediate uncompressed column materialized (3B: 49.4 KB reusable scratch page)",
            ha="center", fontsize=8, style="italic")
    # artifact classes
    box(ax, 0.3, 3.2, 4.2, 1.4, "fused_zlib_stream / avx512_col_worker /\nsuperopt_worker / perf_worker\nstatic-PIE from rattle verdict -O3\nLevel-5 equality on filter outputs\n(perf study: 14 pure-Rattle fns)", PROVED, fs=8)
    box(ax, 4.9, 3.2, 4.2, 1.4, "fused_encoded / arrow_kernel .so\nrattle link --unproved\nLevel 3 (bounds, no panic) only;\nasm fn lowered to scalar reference", UNPROVED, fs=8)
    box(ax, 9.5, 3.2, 4.2, 1.4, "outer streaming pipeline (3B)\npage loop, framing, output ordering\nand completeness: Phase 2 target is\nLevel-5 (values, order, completeness)", UNPROVED, fs=8)
    # boundary
    box(ax, 0.3, 1.3, 6.4, 1.2, "Execution boundary (trusted):\n24-byte stdin/stdout pipe RPC + memfd staging;\npread64/pwrite64 copies (~84% of E2E on DRAM-bound\nuncompressed columns); C baselines timed in-process", TRUSTED, fs=8)
    box(ax, 7.3, 1.3, 6.4, 1.2, "Phase 2 baselines (expert native):\nlibdeflate, zlib-ng, hand-tuned AVX-512 C/C++\n(GCC and Clang), branchless compress-store", NEUTRAL, fs=8)
    legend(ax, 0.35)
    fig.tight_layout()
    for ext in ("png", "svg"):
        fig.savefig(OUT / f"columnar_fused_pipeline.{ext}", dpi=170)
    plt.close(fig)


if __name__ == "__main__":
    spark()
    columnar()
    print("wrote", sorted(p.name for p in OUT.iterdir()))
