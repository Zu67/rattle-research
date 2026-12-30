#!/usr/bin/env python3
"""Grouping versus store width. usage: study.py dev | gen COMMIT | build | time | analyze | smoke

Local toolchain and work-directory paths from the original run are omitted.
Set RATTLE_ROOT, RATTLE_BIN, RATTLE_PROOF_EXECROOT, and GROUPED_STORES_WORK to
reproduce generate/build/time. Those commands also need the unpublished
proved-blocks composer, eval generator, unroll emitter, and timing harness
(see README.md). `analyze` uses only the files in this directory.
"""
import difflib, hashlib, json, math, os, random, re, shutil, statistics as S, subprocess, sys, tempfile, time
from pathlib import Path
KEEP = {"PATH", "HOME", "LANG", "TMPDIR", "USER",
        "RATTLE_ROOT", "RATTLE_BIN", "RATTLE_PROOF_EXECROOT", "GROUPED_STORES_WORK", "BLOCKS_CACHE"}
for k in list(os.environ):
    if k not in KEEP: del os.environ[k]
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
RATTLE_SHA = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
H = Path(__file__).resolve().parent
CMD = sys.argv[1]
BASE = Path(os.environ.get("GROUPED_STORES_WORK", str(H / "work")))
RES, WORK = (BASE / CMD / "res", BASE / CMD / "work") if CMD in ("dev", "smoke") else (H / "results", BASE / "run")
os.environ["BLOCKS_CACHE"] = str(WORK / "libcache")
sys.dont_write_bytecode = True
# Originally imported from the unpublished eval/common.py; inlined so analyze runs here.
ROWS = {2048: 8000, 8192: 2000}
SAMPLES = 41
def canon(e): return json.dumps(e, separators=(",", ":"))
ARMS = ["current", "unroll4", "grouped16", "wide"]; CORE = 2; N = 50
def sha(b): return hashlib.sha256(b).hexdigest()

def _private():
    """Imports used only by generate/build/time; those modules are not in this dump."""
    for p in (H.parent / "eval", H.parent / "store_vs_unroll", H.parent / "lib", H):
        sys.path.insert(0, str(p))
    import fresh, build, timing, tool, compose, unroll, grouped  # noqa: F401
    assert sha(Path(tool.R).read_bytes()) == RATTLE_SHA, "unexpected rattle binary"
    assert tool.CACHE == WORK / "libcache"
    return fresh, build, timing, tool, compose, unroll, grouped

def load(f):
    p = RES / f
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []
def log(f, r):
    with (RES / f).open("a") as o: o.write(json.dumps(r) + "\n")
def cases(): return json.loads((RES / "fresh.json").read_text())["cases"]
def devex():
    return json.loads((H.parent / "eval/dev_exprs.json").read_text())

def fresh_lib():
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    r = tool.build_lib(); assert r["ok"], r
    assert r["hash"] == json.loads((H.parent / "lib/lib_build.json").read_text())["hash"]
    log("lib_build.jsonl", r)

def dev():
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    fresh_lib(); ex = devex(); res = {}
    for name, e, mut in [("dev_n1", ex[2], False), ("dev_g1", ex[0], False), ("dev_n2", ex[3], False), ("swapped_stores", ex[2], True)]:
        d = WORK / name; shutil.rmtree(d, ignore_errors=True)
        grouped.emit(e, d, mut); r = tool.prove(d, True, verdict=False)
        res[name] = dict(proved=r["ok"], stage=r["stage"], seconds=r.get("theorem"), error=r.get("error", "")[:300],
                         as_expected=(not r["ok"] and r["stage"] == "theorem") if mut else r["ok"])
        print(name, res[name], flush=True)
    (H / "devtest.json").write_text(json.dumps(res, indent=1))
    sys.exit(0 if all(v["as_expected"] for v in res.values()) else 1)

def gen(commit):
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    assert not (RES / "fresh.json").exists()
    subprocess.check_call(["git", "-C", str(H), "merge-base", "--is-ancestor", commit, "origin/main"])
    b = fresh.beacon(commit); seen = fresh.known()
    for f in ("eval", "store_vs_unroll"): seen |= {canon(e) for e in fresh.find(json.loads((H.parent / f / "results/fresh.json").read_text()))}
    nk, rng, cs, dup = len(seen), random.Random(b["seed"]), {}, 0
    while len(cs) < N:
        src, e = fresh.natural(rng, len(cs))
        if not fresh.has_if(e): continue
        if canon(e) in seen: dup += 1; continue
        seen.add(canon(e)); cs[f"g{len(cs):02d}"] = dict(src=src, expr=e)
    (RES / "fresh.json").write_text(json.dumps(dict(seedinfo=b, known=nk, duplicates_dropped=dup, cases=cs), indent=1))

def emit(arm, e, d):
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    if arm == "current": return build.emit_current(e, d)
    if arm == "wide": return build.emit_blocks(e, d, ["--wide"])
    t = time.perf_counter()
    try:
        c = (unroll if arm == "unroll4" else grouped).emit(json.loads(json.dumps(e)), d)
        return dict(emit="ok", steps=len(c.steps), emit_s=round(time.perf_counter() - t, 4))
    except compose.Decline as x: return dict(emit="declined", why=str(x))
    except (Exception, SystemExit) as x: return dict(emit="error", why=repr(x)[:300])

def contract(d):
    """Everything in main.rt except the ghost imports and the machine code: signatures, requires, ensures, processor."""
    t = (d / "main.rt").read_text()
    t, n = re.subn(r"machine_code \[.*?\n        \]", "", t, flags=re.S)
    assert n == 1 and "requires" in t and "ensures" in t
    return re.sub(r"^ghost \{.*\n", "", t, flags=re.M)
def same(cur, d):
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    try:
        return (build.spec_core((cur / "specs.antt").read_text()) == build.spec_core((d / "specs.antt").read_text())
                and contract(cur) == contract(d) and (cur / "invariants.antt").read_text() == (d / "invariants.antt").read_text())
    except (OSError, AssertionError): return False
def codehash(k):
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    s, e = timing.bounds(str(k)); return sha(k.read_bytes()[s:e])

def do_build():
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    fresh_lib()
    done = {(r["id"], r["arm"]): r for r in load("build.jsonl")}
    for n, (i, case) in enumerate(cases().items()):
        order = ["current"] + ARMS[1:][n % 3:] + ARMS[1:][:n % 3]
        for arm in order:
            if (i, arm) in done: continue
            d = WORK / i / arm; shutil.rmtree(d, ignore_errors=True)
            r = emit(arm, case["expr"], d); r.update(id=i, arm=arm, rattle_sha256=RATTLE_SHA, status="fallback" if r["emit"] == "declined" else "failed")
            if r["emit"] == "ok":
                ref = done.get((i, "current"))
                r["same_spec"] = arm == "current" or (ref is not None and ref["emit"] == "ok" and same(WORK / i / "current", d))
                if r["same_spec"]:
                    p = tool.prove(d, arm != "current")
                    if "error" in p: p["error"] = p["error"][:600]
                    r.update(p)
                    if p["ok"]: r.update(status="verified", sha256=sha((d / "kernel").read_bytes()), code_sha256=codehash(d / "kernel"))
                else: r["why"] = "no reference spec or spec/contract differs"
            log("build.jsonl", r); done[i, arm] = r
            print(i, arm, r["status"], r.get("theorem"), r.get("why", ""), r.get("error", "")[:150], flush=True)

def dis(k):
    s, e = timing_bounds(str(k)); b = k.parent / "code.bin"; b.write_bytes(k.read_bytes()[s:e])
    o = subprocess.check_output(["objdump", "-D", "-b", "binary", "-mi386:x86-64", "-M", "intel", "--no-show-raw-insn", str(b)], text=True)
    return [re.sub(r"^(j\w+) 0x[0-9a-f]+$", r"\1 L", re.sub(r"\s+", " ", l.split("\t", 1)[1]).strip()) for l in o.splitlines() if "\t" in l], e - s

def timing_bounds(k):
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    return timing.bounds(k)

STORE = re.compile(r"^(shr rcx,0x10|mov WORD PTR \[r9(\+0x[246])?\],cx|mov QWORD PTR \[r9\],rcx)$")
def diff(i):
    A, na = dis(WORK / i / "grouped16/kernel"); B, nb = dis(WORK / i / "wide/kernel"); hunks, other = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, A, B, autojunk=False).get_opcodes():
        if op == "equal": continue
        hunks.append(dict(grouped16=A[i1:i2], wide=B[j1:j2])); other += [y for y in A[i1:i2] + B[j1:j2] if not STORE.match(y)]
    return dict(id=i, bytes=dict(grouped16=na, wide=nb), insns=dict(grouped16=len(A), wide=len(B)), hunks=hunks, other=other)

def do_time():
    fresh, build, timing, tool, compose, unroll, grouped = _private()
    cs = cases(); ok = {(r["id"], r["arm"]): r for r in load("build.jsonl") if r["status"] == "verified"}
    for (i, arm), r in ok.items():
        k = WORK / i / arm / "kernel"
        if sha(k.read_bytes()) != r["sha256"] or codehash(k) != r["code_sha256"]: sys.exit(f"binary changed: {k}")
    done = {(r["id"], r["rows"]) for r in load("timing.jsonl")}
    hn = WORK / "harness"
    subprocess.check_call(["gcc", "-O2", str(H.parent / "step2/harness.c"), "-ldl", "-o", str(hn)])
    (RES / "diff.json").write_text(json.dumps([diff(i) for i in cs if (i, "grouped16") in ok and (i, "wide") in ok], indent=1))
    for i, case in cs.items():
        if all((i, n) in done for n in ROWS): continue
        sides, bad = [], {}
        for arm in ARMS:
            if (i, arm) not in ok: continue
            k = WORK / i / arm / "kernel"; s, e = timing.bounds(str(k))
            err = timing.oracle(case["expr"], k, s, e, k.parent)
            if err: bad[arm] = err; continue
            sides.append(f"{arm} v {k} {s} {e} 1")
            if arm == "grouped16": sides.append(f"grouped16_aa v {k} {s} {e} 1")
        lf = WORK / i / "list"; lf.parent.mkdir(parents=True, exist_ok=True); lf.write_text("\n".join(sides) + "\n")
        if sides:
            for n in (16, 48, 80, 112):
                p = subprocess.run([str(hn), str(lf), "4", str(n), "1", "0"], capture_output=True, text=True)
                if p.returncode: bad[f"tail{n}"] = p.stderr.strip() or p.stdout.strip()
        for n, reps in ROWS.items():
            if (i, n) in done: continue
            rec = dict(id=i, rows=n, reps=reps, samples=SAMPLES, core=CORE, loadavg=[round(x, 2) for x in os.getloadavg()], parity_errors=dict(bad), raw={})
            if sides and not any(b.startswith("tail") for b in bad):
                p = subprocess.run(["taskset", "-c", str(CORE), str(hn), str(lf), "4", str(n), str(reps), str(SAMPLES)], capture_output=True, text=True)
                if p.returncode: rec["parity_errors"]["harness"] = p.stderr.strip() or p.stdout.strip()
                else: rec["raw"] = json.loads(p.stdout)
            log("timing.jsonl", rec); print(i, n, rec["parity_errors"] or "ok", flush=True)

CMP = {"grouping": ("unroll4", "grouped16"), "width": ("grouped16", "wide"), "combined": ("unroll4", "wide"), "aa": ("grouped16", "grouped16_aa"),
       "unroll4_vs_current": ("current", "unroll4"), "grouped16_vs_current": ("current", "grouped16"), "wide_vs_current": ("current", "wide")}
def gm(x): return math.exp(sum(map(math.log, x)) / len(x))
def ci(x, level=0.95, B=20000):
    L = [math.log(v) for v in x]; r = random.Random(1); n = len(L)
    b = sorted(math.exp(sum(r.choices(L, k=n)) / n) for _ in range(B))
    q = int(B * (1 - level) / 2)
    return [round(b[q], 4), round(b[B - 1 - q], 4)]
def est(x): return sorted(x)[len(x) // 10]
def r4(v): return round(v, 4)

def do_analyze():
    cs = cases(); by = {(r["id"], r["arm"]): r for r in load("build.jsonl")}; T = load("timing.jsonl")
    o = dict(coverage={}, proof={}, timing={})
    tot = lambda r: r["contracts"] + r["theorem"] + r["bodies"] + r["verdict"]
    for arm in ARMS:
        rs = [by[i, arm] for i in cs]; v = [r for r in rs if r["status"] == "verified"]
        o["coverage"][arm] = dict(denominator=len(cs), **{k: sum(r["status"] == k for r in rs) for k in ("verified", "fallback", "failed")},
                                  reasons={r["id"]: r.get("why") or r.get("error") or "failed" for r in rs if r["status"] != "verified"})
        if v: o["proof"][arm] = dict(theorem=r4(S.median(r["theorem"] for r in v)), total=r4(S.median(tot(r) for r in v)),
            theorem_ratio=r4(gm([r["theorem"] / by[r["id"], "current"]["theorem"] for r in v if by[r["id"], "current"]["status"] == "verified"])))
    M = {n: {r["id"]: {k: est(v) for k, v in r["raw"].items()} for r in T if r["rows"] == n} for n in ROWS}
    cost = {i: m["current"] for i, m in M[2048].items() if "current" in m}
    cut = S.median(cost.values())
    for n in ROWS:
        rs = [r for r in T if r["rows"] == n]
        t = o["timing"][n] = dict(parity_errors={r["id"]: r["parity_errors"] for r in rs if r["parity_errors"]},
                                  load1=[min(r["loadavg"][0] for r in rs), max(r["loadavg"][0] for r in rs)], cmp={}, per_expr=M[n])
        for c, (a, b) in CMP.items():
            ids = [i for i, m in M[n].items() if a in m and b in m]
            x = [M[n][i][a] / M[n][i][b] for i in ids]
            if not x: t["cmp"][c] = dict(n=0, excluded=list(cs)); continue
            g = gm(x); e = t["cmp"][c] = dict(n=len(x), excluded=[i for i in cs if i not in ids], speedup=r4(g), ci95=ci(x), median=r4(S.median(x)),
                drop_top2=r4(gm(sorted(x)[:-2])) if len(x) > 2 else None, faster=sum(y > 1 for y in x))
            for nm, f in (("cheap", lambda v: v < cut), ("expensive", lambda v: v >= cut)):
                y = [v for i, v in zip(ids, x) if i in cost and f(cost[i])]
                if y: e[nm] = dict(n=len(y), speedup=r4(gm(y)), ci95=ci(y))
            if c in ("grouping", "width"):
                adj = e["ci_adj"] = ci(x, 1 - 0.05 / 4)
                e["helps"] = g >= 1.03 and adj[0] > 1.0
                if c == "width":
                    e["equivalent"] = adj[0] > 0.97 and adj[1] < 1.03
                    e["outcome"] = "helps" if e["helps"] else "equivalent" if e["equivalent"] else "hurts" if g <= 1 / 1.03 and adj[1] < 1 else "inconclusive"
            if c == "aa": e["noise_ok"] = max(abs(v - 1) for v in e["ci95"]) < 0.01
    h = [o["timing"][n]["cmp"]["grouping"].get("helps", False) for n in ROWS]
    o["verdict"] = dict(grouping="helps" if all(h) else "mixed" if any(h) else "does not help",
                        width={n: o["timing"][n]["cmp"]["width"].get("outcome") for n in ROWS})
    (RES / "summary.json").write_text(json.dumps(o, indent=1))
    for t in o["timing"].values(): t.pop("per_expr")
    print(json.dumps(o, indent=1))

def smoke():
    for f in RES.glob("*"): f.unlink()
    (RES / "fresh.json").write_text(json.dumps(dict(cases={"x": dict(expr=devex()[2])})))
    do_build(); assert not same(WORK / "nope", WORK / "x/wide"); do_time(); do_analyze()

if __name__ == "__main__":
    RES.mkdir(parents=True, exist_ok=True); WORK.mkdir(parents=True, exist_ok=True)
    {"dev": dev, "gen": gen, "build": do_build, "time": do_time, "analyze": do_analyze, "smoke": smoke}[CMD](*sys.argv[2:])
