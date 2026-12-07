#!/usr/bin/env python3
"""Formal statistical tests on the experiment CSVs in results/.

Run:  python -m dropzone.stats_tests
Writes results/stats_tests.md (readable tables) and results/stats_tests.csv (one row per test).

No database needed: it only reads the CSV/JSON files the experiments produced.

Design notes
------------
* Every experiment has 3 trials per (strategy, load) cell, so samples are small and
  latency/abort counts are heavily skewed. We therefore use rank-based tests
  (Friedman, Wilcoxon signed-rank) for the drop experiment, and a two-way ANOVA on
  log10(throughput) for the sustained-throughput experiment, where the log transform
  makes the residuals close to normal (checked with Shapiro-Wilk below).
* Load level (buyers / clients) has a huge effect of its own, so we never pool runs
  across load levels as if they were replicates. Instead each (load, trial) pair is a
  block, and strategies are compared within blocks (paired designs).
* Pairwise follow-ups are planned comparisons, corrected with Holm's method.
* Effect sizes: Kendall's W for Friedman, matched-pairs rank-biserial r for Wilcoxon,
  partial eta squared for ANOVA, geometric-mean ratios with 95% CIs for throughput.
"""
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy import stats

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
ALPHA = 0.05

CORRECT = ["pessimistic", "optimistic", "atomic", "procedure", "repeatable_read", "serializable"]
INCORRECT = ["naive", "read_committed"]
LABEL = {
    "naive": "Naive", "read_committed": "Read Committed", "repeatable_read": "Repeatable Read",
    "serializable": "Serializable", "pessimistic": "FOR UPDATE", "optimistic": "Optimistic",
    "atomic": "Atomic UPDATE", "procedure": "place_order()",
    "cart_ordered": "Sorted lock order", "cart_unordered": "Random lock order",
    "none": "No index", "btree": "B+-tree", "hash": "Hash",
}

ROWS = []      # long-form results for stats_tests.csv
MD = []        # markdown report lines


# ---------------------------------------------------------------- helpers
def load(name):
    with open(RESULTS / name) as f:
        return list(csv.DictReader(f))


def fmt_p(p):
    if p is None or (isinstance(p, float) and math.isnan(p)):
        return "n/a"
    return "< 0.001" if p < 0.001 else f"{p:.3f}"


def pe(p):
    """p-value with its relation sign, for inline text: '< 0.001' or '= 0.042'."""
    s = fmt_p(p)
    return s if s.startswith("<") else "= " + s


def record(experiment, test, comparison, statistic, p, effect_name="", effect=None, note=""):
    ROWS.append(dict(experiment=experiment, test=test, comparison=comparison,
                     statistic="" if statistic is None or math.isnan(float(statistic)) else round(float(statistic), 4),
                     p_value=float(p) if p is not None else "",
                     significant=(p is not None and p < ALPHA),
                     effect_size_name=effect_name,
                     effect_size=round(float(effect), 4) if effect is not None else "",
                     note=note))


def holm(pvals):
    """Holm-Bonferroni adjusted p-values (same order as input)."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    adj = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvals[i]))
        adj[i] = running
    return adj


def rank_biserial(x, y):
    """Matched-pairs rank-biserial correlation for paired samples x, y (positive => x > y)."""
    d = np.asarray(x, float) - np.asarray(y, float)
    d = d[d != 0]
    if len(d) == 0:
        return 0.0
    r = stats.rankdata(np.abs(d))
    return (r[d > 0].sum() - r[d < 0].sum()) / r.sum()


def table(header, rows):
    MD.append("| " + " | ".join(header) + " |")
    MD.append("|" + "---|" * len(header))
    for r in rows:
        MD.append("| " + " | ".join(str(c) for c in r) + " |")
    MD.append("")


def blocks(rows, load_key, value_key, strategies):
    """{strategy: [value per (load, trial) block]} with blocks in the same order for every strategy."""
    cell = {}
    for r in rows:
        cell[(r["strategy"], int(r[load_key]), int(r["trial"]))] = float(r[value_key])
    keys = sorted({(l, t) for (s, l, t) in cell if s == strategies[0]})
    keys = [k for k in keys if all((s,) + k in cell for s in strategies)]
    return {s: np.array([cell[(s,) + k] for k in keys]) for s in strategies}, keys


# ---------------------------------------------------------------- H1: oversell
def test_oversell():
    rows = load("drop_experiment.csv")
    MD.append("## H1. Overselling (drop experiment, 120 runs)\n")

    over = {s: [int(r["oversold"]) for r in rows if r["strategy"] == s] for s in INCORRECT + CORRECT}
    a = sum(1 for s in INCORRECT for v in over[s] if v > 0)
    n_a = sum(len(over[s]) for s in INCORRECT)
    b = sum(1 for s in CORRECT for v in over[s] if v > 0)
    n_b = sum(len(over[s]) for s in CORRECT)
    _, p = stats.fisher_exact([[a, n_a - a], [b, n_b - b]])
    # Clopper-Pearson upper bound on the oversell rate of the correct strategies
    upper = stats.beta.ppf(0.975, b + 1, n_b - b) if b < n_b else 1.0
    record("drop", "Fisher exact", "runs with oversell > 0: read-then-write vs other 6", float("nan"), p,
           "difference in proportions", a / n_a - b / n_b)
    record("drop", "Clopper-Pearson 95% CI", "oversell rate of the 6 correct strategies", float("nan"), None,
           "upper bound", upper, note=f"{b}/{n_b} runs oversold")

    # oversell vs number of buyers for the two broken strategies
    xs, ys = [], []
    for r in rows:
        if r["strategy"] in INCORRECT:
            xs.append(int(r["buyers"]))
            ys.append(int(r["oversold"]))
    rho, p_rho = stats.spearmanr(xs, ys)
    lr = stats.linregress(xs, ys)
    exact = sum(1 for x, y in zip(xs, ys) if y == x - 50)
    record("drop", "Spearman correlation", "oversold vs buyers (naive + read committed)", rho, p_rho, "rho", rho)
    record("drop", "OLS regression", "oversold = a + b * buyers (naive + read committed)", lr.slope, lr.pvalue,
           "R^2", lr.rvalue ** 2, note=f"intercept {lr.intercept:.1f}")

    table(["Test", "Result", "p", "Effect size"], [
        ["Fisher exact: runs that oversold, read-then-write vs the 6 other strategies",
         f"{a}/{n_a} vs {b}/{n_b}", fmt_p(p), f"risk difference = {a / n_a - b / n_b:.2f}"],
        ["Clopper-Pearson 95% CI on the oversell rate of the 6 correct strategies",
         f"{b}/{n_b} runs", "n/a", f"rate ≤ {upper:.3f}"],
        ["Spearman: oversold pairs vs buyers (naive + RC, 30 runs)",
         f"rho = {rho:.3f}", fmt_p(p_rho), f"ρ = {rho:.2f}"],
        ["OLS: oversold = a + b·buyers (naive + RC)",
         f"b = {lr.slope:.3f}, a = {lr.intercept:.1f}", fmt_p(lr.pvalue), f"R² = {lr.rvalue ** 2:.4f}"],
    ])
    MD.append(f"In {exact} of {len(xs)} broken runs the oversell was exactly `buyers − 50`, "
              "i.e. every buyer received an order.\n")


# ---------------------------------------------------------------- H2: cost of strong isolation
def test_drop_latency():
    rows = load("drop_experiment.csv")
    MD.append("## H2. Cost of correctness in the drop (p95 latency and retries)\n")

    data, keys = blocks(rows, "buyers", "p95_ms", CORRECT)
    chi2, p = stats.friedmanchisquare(*[data[s] for s in CORRECT])
    n, k = len(keys), len(CORRECT)
    W = chi2 / (n * (k - 1))
    record("drop", "Friedman", f"p95 latency across {k} correct strategies ({n} blocks = buyers x trial)",
           chi2, p, "Kendall's W", W)
    mean_rank = {s: np.mean([stats.rankdata([data[t][i] for t in CORRECT])[CORRECT.index(s)] for i in range(n)])
                 for s in CORRECT}
    MD.append(f"**Friedman test** on p95 latency, {k} correct strategies, {n} blocks (5 buyer levels × 3 trials): "
              f"χ²({k - 1}) = {chi2:.1f}, p {pe(p)}, Kendall's W = {W:.2f}.\n")
    table(["Strategy", "Mean rank (1 = fastest p95)", "Median p95 across blocks (ms)"],
          [[LABEL[s], f"{mean_rank[s]:.2f}", f"{np.median(data[s]):,.0f}"]
           for s in sorted(CORRECT, key=mean_rank.get)])

    pairs = [("serializable", "atomic"), ("repeatable_read", "atomic"), ("optimistic", "atomic"),
             ("pessimistic", "atomic"), ("procedure", "atomic"), ("serializable", "repeatable_read")]
    raw, out = [], []
    for x, y in pairs:
        res = stats.wilcoxon(data[x], data[y])
        raw.append(res.pvalue)
        ratio = np.exp(np.median(np.log(data[x] / data[y])))
        out.append((x, y, res.statistic, res.pvalue, rank_biserial(data[x], data[y]), ratio,
                    int(np.sum(data[x] > data[y]))))
    adj = holm(raw)
    trows = []
    for (x, y, st, p_raw, rbc, ratio, wins), p_adj in zip(out, adj):
        record("drop", "Wilcoxon signed-rank (Holm)", f"p95: {x} vs {y}", st, p_adj, "rank-biserial r", rbc,
               note=f"raw p {p_raw:.4g}; median ratio {ratio:.2f}")
        trows.append([f"{LABEL[x]} vs {LABEL[y]}", f"{wins}/{n}", f"{ratio:.2f}×", f"{st:.0f}",
                      fmt_p(p_adj), f"{rbc:+.2f}"])
    MD.append("**Planned pairwise comparisons** (Wilcoxon signed-rank, paired by buyers × trial, Holm-corrected):\n")
    table(["Comparison", "Blocks where first is slower", "Median p95 ratio", "W", "p (Holm)", "Rank-biserial r"], trows)

    # how wasted work scales with N: log-log slope of retries vs buyers
    MD.append("**Scaling of wasted work.** OLS fit of log(total retries) on log(buyers); a slope of 1 means "
              "retries grow linearly with the number of buyers, 2 means quadratically.\n")
    srows = []
    for s in ["repeatable_read", "serializable", "optimistic"]:
        for lo, hi, tag in [(100, 1000, "100–1,000 buyers"), (100, 2000, "100–2,000 buyers")]:
            pts = [(int(r["buyers"]), int(r["retries"])) for r in rows
                   if r["strategy"] == s and lo <= int(r["buyers"]) <= hi and int(r["retries"]) > 0]
            lr = stats.linregress(np.log10([b for b, _ in pts]), np.log10([v for _, v in pts]))
            tcrit = stats.t.ppf(0.975, len(pts) - 2)
            lo_ci, hi_ci = lr.slope - tcrit * lr.stderr, lr.slope + tcrit * lr.stderr
            record("drop", "log-log OLS", f"retries vs buyers, {s}, {tag}", lr.slope, lr.pvalue, "R^2",
                   lr.rvalue ** 2, note=f"95% CI [{lo_ci:.2f}, {hi_ci:.2f}]")
            srows.append([LABEL[s], tag, f"{lr.slope:.2f}", f"[{lo_ci:.2f}, {hi_ci:.2f}]", f"{lr.rvalue ** 2:.3f}"])
    table(["Strategy", "Range", "Slope", "95% CI", "R²"], srows)


# ---------------------------------------------------------------- H3: sustained throughput
def two_way_anova(y, a, b):
    """Balanced two-way ANOVA with interaction. y, a, b are equal-length lists."""
    y = np.asarray(y, float)
    la, lb = sorted(set(a)), sorted(set(b))
    A = np.array([la.index(v) for v in a])
    B = np.array([lb.index(v) for v in b])
    grand = y.mean()
    ma = np.array([y[A == i].mean() for i in range(len(la))])
    mb = np.array([y[B == j].mean() for j in range(len(lb))])
    mab = np.array([[y[(A == i) & (B == j)].mean() for j in range(len(lb))] for i in range(len(la))])
    n_cell = len(y) / (len(la) * len(lb))
    ss_a = n_cell * len(lb) * ((ma - grand) ** 2).sum()
    ss_b = n_cell * len(la) * ((mb - grand) ** 2).sum()
    ss_ab = n_cell * ((mab - ma[:, None] - mb[None, :] + grand) ** 2).sum()
    resid = y - mab[A, B]
    ss_e = (resid ** 2).sum()
    df_a, df_b = len(la) - 1, len(lb) - 1
    df_ab, df_e = df_a * df_b, len(y) - len(la) * len(lb)
    ms_e = ss_e / df_e
    out = {}
    for name, ss, df in [("strategy", ss_a, df_a), ("clients", ss_b, df_b), ("strategy × clients", ss_ab, df_ab)]:
        F = (ss / df) / ms_e
        out[name] = dict(ss=ss, df=df, F=F, p=stats.f.sf(F, df, df_e), eta_p=ss / (ss + ss_e))
    out["residual"] = dict(ss=ss_e, df=df_e)
    return out, resid


def test_throughput():
    rows = [r for r in load("throughput_experiment.csv") if r["strategy"] in CORRECT]
    MD.append("## H3. Sustained throughput (throughput experiment, correct strategies only)\n")

    y = [math.log10(float(r["orders_per_s"])) for r in rows]
    res, resid = two_way_anova(y, [r["strategy"] for r in rows], [int(r["clients"]) for r in rows])
    sw, sw_p = stats.shapiro(resid)
    groups = defaultdict(list)
    for r, v in zip(rows, y):
        groups[(r["strategy"], r["clients"])].append(v)
    lev, lev_p = stats.levene(*groups.values(), center="median")
    trows = []
    for name in ["strategy", "clients", "strategy × clients"]:
        e = res[name]
        record("throughput", "Two-way ANOVA on log10(orders/s)", name, e["F"], e["p"], "partial eta^2", e["eta_p"],
               note=f"df = ({e['df']}, {res['residual']['df']})")
        trows.append([name, f"{e['df']}, {res['residual']['df']}", f"{e['F']:.1f}", fmt_p(e["p"]), f"{e['eta_p']:.3f}"])
    record("throughput", "Shapiro-Wilk", "ANOVA residuals", sw, sw_p)
    record("throughput", "Brown-Forsythe (Levene, median)", "equal variance across cells", lev, lev_p)
    MD.append(f"**Two-way ANOVA** on log10(orders/s), {len(CORRECT)} strategies × 6 client levels × 3 trials "
              f"(n = {len(y)}):\n")
    table(["Effect", "df", "F", "p", "Partial η²"], trows)
    MD.append(f"Assumption checks: Shapiro-Wilk on residuals W = {sw:.3f}, p {pe(sw_p)}; "
              f"Brown-Forsythe test for equal variances F = {lev:.2f}, p {pe(lev_p)}. "
              "With a balanced design and equal variances the F-test is robust to mild non-normality, "
              "and every pairwise result below is also checked with a rank-based test.\n")

    # planned comparisons: paired by (clients, trial), on log ratios -> geometric-mean ratio with CI
    data, keys = blocks(rows, "clients", "orders_per_s", CORRECT)
    pairs = [("procedure", "atomic"), ("atomic", "pessimistic"), ("atomic", "optimistic"),
             ("atomic", "serializable"), ("pessimistic", "serializable"), ("serializable", "repeatable_read")]
    raw, out = [], []
    for x, yv in pairs:
        d = np.log(data[x] / data[yv])
        t, p = stats.ttest_1samp(d, 0.0)
        w = stats.wilcoxon(data[x], data[yv]).pvalue
        se = d.std(ddof=1) / math.sqrt(len(d))
        tcrit = stats.t.ppf(0.975, len(d) - 1)
        raw.append(p)
        out.append((x, yv, t, p, w, math.exp(d.mean()), math.exp(d.mean() - tcrit * se),
                    math.exp(d.mean() + tcrit * se), d.mean() / d.std(ddof=1)))
    adj = holm(raw)
    prow = []
    for (x, yv, t, p, w, gm, lo, hi, dz), p_adj in zip(out, adj):
        record("throughput", "Paired t-test on log ratio (Holm)", f"{x} vs {yv}", t, p_adj, "Cohen's d_z", dz,
               note=f"geo-mean ratio {gm:.2f} [{lo:.2f}, {hi:.2f}]; Wilcoxon p {w:.3g}")
        prow.append([f"{LABEL[x]} / {LABEL[yv]}", f"{gm:.2f}×", f"[{lo:.2f}, {hi:.2f}]", f"{t:.2f}",
                     fmt_p(p_adj), fmt_p(w), f"{dz:.2f}"])
    MD.append(f"**Planned pairwise comparisons** (paired t-test on log throughput ratio, paired by clients × trial, "
              f"n = {len(keys)}, Holm-corrected; Wilcoxon signed-rank as a non-parametric check):\n")
    table(["Comparison", "Geometric-mean ratio", "95% CI", "t", "p (Holm)", "Wilcoxon p (raw)", "Cohen's d_z"], prow)

    # scalability: slope of log throughput on log clients, per strategy
    MD.append("**Scalability.** Slope of log10(orders/s) on log10(clients), 4 → 128 clients "
              "(0 = flat; −1 = throughput falls 10× for every 10× more clients). "
              "More negative means worse scaling.\n")
    srows = []
    for s in CORRECT:
        pts = [(int(r["clients"]), float(r["orders_per_s"])) for r in rows if r["strategy"] == s]
        lr = stats.linregress(np.log10([c for c, _ in pts]), np.log10([v for _, v in pts]))
        tcrit = stats.t.ppf(0.975, len(pts) - 2)
        record("throughput", "log-log OLS", f"throughput vs clients, {s}", lr.slope, lr.pvalue, "R^2", lr.rvalue ** 2,
               note=f"95% CI [{lr.slope - tcrit * lr.stderr:.3f}, {lr.slope + tcrit * lr.stderr:.3f}]")
        srows.append([LABEL[s], f"{lr.slope:.3f}", f"[{lr.slope - tcrit * lr.stderr:.3f}, {lr.slope + tcrit * lr.stderr:.3f}]",
                      f"{lr.rvalue ** 2:.2f}"])
    table(["Strategy", "Slope", "95% CI", "R²"], sorted(srows, key=lambda r: -float(r[1])))


# ---------------------------------------------------------------- deadlocks
def test_deadlocks():
    rows = load("deadlock_experiment.csv")
    MD.append("## Deadlocks (lock ordering experiment)\n")
    strat = ["cart_unordered", "cart_ordered"]
    dl, keys = blocks(rows, "clients", "deadlocks", strat)
    tp, _ = blocks(rows, "clients", "orders_per_s", strat)
    n = len(keys)

    a = int(np.sum(dl["cart_unordered"] > 0))
    b = int(np.sum(dl["cart_ordered"] > 0))
    _, p_f = stats.fisher_exact([[a, n - a], [b, n - b]])
    w_dl = stats.wilcoxon(dl["cart_unordered"], dl["cart_ordered"])
    w_tp = stats.wilcoxon(tp["cart_ordered"], tp["cart_unordered"])
    gm = math.exp(np.mean(np.log(tp["cart_ordered"] / tp["cart_unordered"])))
    rho, p_rho = stats.spearmanr([k[0] for k in keys], dl["cart_unordered"])
    record("deadlock", "Fisher exact", "runs with >=1 deadlock: random vs sorted order", float("nan"), p_f,
           "difference in proportions", (a - b) / n)
    record("deadlock", "Wilcoxon signed-rank", "deadlocks: random vs sorted", w_dl.statistic, w_dl.pvalue,
           "rank-biserial r", rank_biserial(dl["cart_unordered"], dl["cart_ordered"]))
    record("deadlock", "Wilcoxon signed-rank", "orders/s: sorted vs random", w_tp.statistic, w_tp.pvalue,
           "rank-biserial r", rank_biserial(tp["cart_ordered"], tp["cart_unordered"]),
           note=f"geo-mean ratio {gm:.1f}")
    record("deadlock", "Spearman correlation", "deadlocks vs clients (random order)", rho, p_rho, "rho", rho)
    table(["Test", "Result", "p", "Effect size"], [
        ["Fisher exact: runs with ≥ 1 deadlock, random vs sorted lock order", f"{a}/{n} vs {b}/{n}", fmt_p(p_f),
         f"risk difference = {(a - b) / n:.2f}"],
        ["Wilcoxon signed-rank: deadlocks per run (paired by clients × trial)",
         f"W = {w_dl.statistic:.0f}", fmt_p(w_dl.pvalue),
         f"r = {rank_biserial(dl['cart_unordered'], dl['cart_ordered']):+.2f}"],
        ["Wilcoxon signed-rank: orders/s, sorted vs random", f"geo-mean ratio {gm:.1f}×", fmt_p(w_tp.pvalue),
         f"r = {rank_biserial(tp['cart_ordered'], tp['cart_unordered']):+.2f}"],
        ["Spearman: deadlocks vs clients (random order)", f"ρ = {rho:.2f}", fmt_p(p_rho), f"ρ = {rho:.2f}"],
    ])
    MD.append(f"With n = {n} pairs the smallest possible two-sided Wilcoxon p-value is "
              f"{2 / 2 ** n:.1e}, so these p-values are at the floor of what this design can show.\n")


# ---------------------------------------------------------------- indexes
def test_indexes():
    rows = [r for r in load("index_experiment.csv") if r["query"].startswith("Q")]
    MD.append("## Indexing (5 read queries)\n")
    configs = ["none", "btree", "hash"]
    t = {(r["config"], r["query"]): float(r["median_ms"]) for r in rows}
    queries = sorted({r["query"] for r in rows})
    data = {c: np.array([t[(c, q)] for q in queries]) for c in configs}
    chi2, p = stats.friedmanchisquare(*[data[c] for c in configs])
    W = chi2 / (len(queries) * (len(configs) - 1))
    record("index", "Friedman", "median query time: none vs btree vs hash (5 queries as blocks)", chi2, p,
           "Kendall's W", W)
    prow = [["Friedman: none vs B+-tree vs hash (queries as blocks)", f"χ²(2) = {chi2:.1f}", fmt_p(p), f"W = {W:.2f}"]]
    for x, yv in [("none", "btree"), ("none", "hash"), ("hash", "btree")]:
        res = stats.wilcoxon(data[x], data[yv])
        gm = math.exp(np.mean(np.log(data[x] / data[yv])))
        record("index", "Wilcoxon signed-rank (exact)", f"{x} vs {yv}", res.statistic, res.pvalue,
               "geo-mean speed ratio", gm)
        prow.append([f"Wilcoxon: {LABEL[x]} vs {LABEL[yv]}", f"{gm:.0f}× slower" if gm >= 10 else f"{gm:.1f}× slower",
                     fmt_p(res.pvalue), f"{int(np.sum(data[x] > data[yv]))}/5 queries slower"])
    table(["Test", "Result", "p", "Effect"], prow)
    MD.append("With only 5 queries, the smallest possible two-sided Wilcoxon p-value is 0.0625, so no pairwise "
              "index comparison can reach p < 0.05 even when every query moves in the same direction. "
              "The Friedman omnibus test can, and does.\n")


# ---------------------------------------------------------------- crash recovery
def test_crash():
    MD.append("## H4. Crash recovery\n")
    try:
        ac = json.load(open(RESULTS / "crash_autocommit.json"))
        tx = json.load(open(RESULTS / "crash_txn.json"))
    except FileNotFoundError:
        MD.append("Crash results not found, skipped.\n")
        return
    bad_a = ac["incomplete_orders"] + ac["ghost_decrements"]
    bad_t = tx["incomplete_orders"] + tx["ghost_decrements"]
    n_a, n_t = ac["stock_decrements"], tx["stock_decrements"]
    _, p = stats.fisher_exact([[bad_a, n_a - bad_a], [bad_t, n_t - bad_t]])
    upper = stats.beta.ppf(0.975, bad_t + 1, n_t - bad_t) if bad_t < n_t else 1.0
    record("crash", "Fisher exact", "inconsistent purchases after crash: autocommit vs one transaction",
           float("nan"), p, "difference in proportions", bad_a / n_a - bad_t / n_t)
    table(["Test", "Result", "p", "Effect"], [
        ["Fisher exact: purchases left inconsistent after SIGKILL, autocommit vs single transaction",
         f"{bad_a}/{n_a} vs {bad_t}/{n_t}", fmt_p(p),
         f"txn-mode rate ≤ {upper:.4f} (95% Clopper-Pearson)"],
    ])
    MD.append("This is one crash per mode, so the unit of analysis is a purchase inside a single run, not a run. "
              "It shows the difference is not a fluke of a handful of purchases, but it does not replace repeating "
              "the crash many times.\n")


def main():
    MD.append("# Statistical tests\n")
    MD.append("Generated by `python -m dropzone.stats_tests` from the CSVs in `results/`. "
              f"Significance level α = {ALPHA}. Pairwise families are Holm-corrected.\n")
    test_oversell()
    test_drop_latency()
    test_throughput()
    test_deadlocks()
    test_indexes()
    test_crash()
    (RESULTS / "stats_tests.md").write_text("\n".join(MD))
    with open(RESULTS / "stats_tests.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ROWS[0].keys()))
        w.writeheader()
        w.writerows(ROWS)
    print(f"wrote results/stats_tests.md and results/stats_tests.csv ({len(ROWS)} tests)")


if __name__ == "__main__":
    main()
