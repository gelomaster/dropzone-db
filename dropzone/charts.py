#!/usr/bin/env python3
"""Turn results/*.csv into the PNG charts in results/charts/.  Run: python -m dropzone.charts"""
import csv
import statistics
from collections import defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from .db import RESULTS_DIR
from .strategies import LABELS as _L
LABELS = dict(_L, cart_unordered="random lock order", cart_ordered="sorted lock order")

OUT = RESULTS_DIR / "charts"
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
ORDER = ["naive", "read_committed", "repeatable_read", "serializable",
         "pessimistic", "optimistic", "atomic", "procedure"]
COLOR = {s: PALETTE[i] for i, s in enumerate(ORDER)}
COLOR.update({"cart_unordered": PALETTE[0], "cart_ordered": PALETTE[1],
              "none": PALETTE[0], "btree": PALETTE[1], "hash": PALETTE[2]})
TEXT, MUTED, GRID = "#191919", "#666666", "#e6e6e6"

plt.rcParams.update({
    "font.size": 11, "axes.edgecolor": MUTED, "axes.labelcolor": TEXT, "xtick.color": MUTED,
    "ytick.color": MUTED, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
    "legend.frameon": False, "figure.dpi": 150, "savefig.bbox": "tight", "savefig.facecolor": "white",
})


def load(name):
    p = RESULTS_DIR / name
    if not p.exists():
        return []
    with open(p) as f:
        return list(csv.DictReader(f))


def med(rows, key):
    return statistics.median(float(r[key]) for r in rows)


def group(rows, xkey):
    g = defaultdict(list)
    for r in rows:
        g[(r["strategy"], int(r[xkey]))].append(r)
    return g


def line_chart(rows, xkey, ykey, strategies, title, ylabel, fname, logy=False, xlabel=None):
    g = group(rows, xkey)
    fig, ax = plt.subplots(figsize=(8, 4.6))
    for s in strategies:
        xs = sorted(x for (st, x) in g if st == s)
        if not xs:
            continue
        ys = [med(g[(s, x)], ykey) for x in xs]
        ax.plot(xs, ys, color=COLOR[s], lw=2, marker="o", ms=6, label=LABELS.get(s, s),
                markeredgecolor="white", markeredgewidth=1.5)
    if logy:
        ax.set_yscale("log")
    ax.set_xlabel(xlabel or xkey.replace("_", " "))
    ax.set_ylabel(ylabel)
    ax.set_title(title, loc="left", color=TEXT, fontweight="bold")
    ax.legend(loc="upper left", bbox_to_anchor=(1.0, 1.0))
    fig.savefig(OUT / fname)
    plt.close(fig)
    print("wrote", fname)


def bar_chart(labels, values, colors, title, ylabel, fname, fmt="{:.0f}", logy=False):
    fig, ax = plt.subplots(figsize=(8, 4.4))
    bars = ax.bar(labels, values, color=colors, width=0.62)
    for b, v in zip(bars, values):
        ax.text(b.get_x() + b.get_width() / 2, b.get_height(), fmt.format(v), ha="center", va="bottom",
                fontsize=10, color=TEXT)
    if logy:
        ax.set_yscale("log")
    ax.set_ylabel(ylabel)
    ax.set_title(title, loc="left", color=TEXT, fontweight="bold")
    ax.grid(axis="x", visible=False)
    plt.setp(ax.get_xticklabels(), rotation=25, ha="right")
    fig.savefig(OUT / fname)
    plt.close(fig)
    print("wrote", fname)


def drop_charts():
    rows = load("drop_experiment.csv")
    if not rows:
        return
    for r in rows:
        r["aborts"] = int(r["serialization_failures"]) + int(r["deadlocks"]) + int(r["conflicts"])
    # naive and Read Committed oversell identically and the six correct strategies all sit at 0,
    # so draw them as three visibly distinct lines instead of eight overlapping ones
    g = group(rows, "buyers")
    xs = sorted({int(r["buyers"]) for r in rows})
    fig, ax = plt.subplots(figsize=(8, 4.6))
    ax.plot(xs, [x - int(rows[0]["stock"]) for x in xs], color=GRID, lw=6, label="buyers - 50 (every extra buyer)")
    ax.plot(xs, [med(g[("naive", x)], "oversold") for x in xs], color=COLOR["naive"], lw=2, marker="o", ms=7,
            markeredgecolor="white", markeredgewidth=1.5, label=LABELS["naive"])
    ax.plot(xs, [med(g[("read_committed", x)], "oversold") for x in xs], color=COLOR["read_committed"], lw=2,
            ls="--", marker="s", ms=6, markeredgecolor="white", markeredgewidth=1.5, label=LABELS["read_committed"])
    correct = [s for s in ORDER if s not in ("naive", "read_committed")]
    ax.plot(xs, [max(med(g[(s, x)], "oversold") for s in correct) for x in xs], color=MUTED, lw=2,
            marker="o", ms=6, markeredgecolor="white", markeredgewidth=1.5,
            label="RR, Serializable, FOR UPDATE,\noptimistic, atomic, procedure")
    ax.text(xs[-1], 60, "0 oversold", ha="right", va="bottom", color=TEXT, fontsize=10)
    ax.set_xlabel("simultaneous buyers"); ax.set_ylabel("pairs oversold (median of 3 trials)")
    ax.set_title("Oversold pairs in a 50-pair drop", loc="left", color=TEXT, fontweight="bold")
    ax.legend(loc="upper left", bbox_to_anchor=(1.0, 1.0))
    fig.savefig(OUT / "drop_oversold.png"); plt.close(fig); print("wrote drop_oversold.png")
    line_chart(rows, "buyers", "aborts", ["repeatable_read", "serializable", "optimistic"],
               "Aborted attempts (serialization failures / version conflicts)", "aborts per drop",
               "drop_aborts.png", xlabel="simultaneous buyers")
    line_chart(rows, "buyers", "p95_ms", ORDER, "p95 buyer latency", "p95 latency (ms, log scale)",
               "drop_p95_latency.png", logy=True, xlabel="simultaneous buyers")
    line_chart(rows, "buyers", "sellout_s", [s for s in ORDER if s not in ("naive", "read_committed")],
               "Time to sell 50 pairs (correct strategies only)", "seconds until last pair sold",
               "drop_sellout_time.png", xlabel="simultaneous buyers")
    n = max(int(r["buyers"]) for r in rows)
    sub = [r for r in rows if int(r["buyers"]) == n]
    vals = [med([r for r in sub if r["strategy"] == s], "oversold") for s in ORDER]
    bar_chart([LABELS[s] for s in ORDER], vals, [COLOR[s] for s in ORDER],
              f"Oversold pairs, {n} buyers vs 50 pairs", "pairs oversold", "drop_oversold_bar.png")


def throughput_charts():
    rows = load("throughput_experiment.csv")
    if not rows:
        return
    line_chart(rows, "clients", "orders_per_s", ORDER, "Sustained throughput on one hot inventory row",
               "committed orders / second", "throughput_vs_clients.png", xlabel="concurrent clients")
    line_chart(rows, "clients", "p95_ms", ORDER, "p95 latency of committed orders",
               "p95 latency (ms, log scale)", "throughput_p95.png", logy=True, xlabel="concurrent clients")
    line_chart(rows, "clients", "aborts_per_order",
               ["repeatable_read", "serializable", "optimistic"],
               "Wasted work: aborts per committed order", "aborts / committed order",
               "throughput_aborts.png", xlabel="concurrent clients")


def deadlock_charts():
    rows = load("deadlock_experiment.csv")
    if not rows:
        return
    line_chart(rows, "clients", "deadlocks", ["cart_unordered", "cart_ordered"],
               "Deadlocks in 2-item carts (random vs. sorted lock order)", "deadlocks per run",
               "deadlocks.png", xlabel="concurrent clients")
    line_chart(rows, "clients", "orders_per_s", ["cart_unordered", "cart_ordered"],
               "Cart throughput: random vs. sorted lock order", "committed orders / second",
               "deadlock_throughput.png", xlabel="concurrent clients")


def index_charts():
    rows = load("index_experiment.csv")
    if not rows:
        return
    q = [r for r in rows if r["query"].startswith("Q")]
    queries = list(dict.fromkeys(r["query"] for r in q))
    configs = ["none", "btree", "hash"]
    fig, ax = plt.subplots(figsize=(9, 4.6))
    w = 0.26
    for i, cfg in enumerate(configs):
        vals = [float(next(r["median_ms"] for r in q if r["query"] == qq and r["config"] == cfg)) for qq in queries]
        xs = [k + (i - 1) * w for k in range(len(queries))]
        ax.bar(xs, vals, width=w - 0.02, color=COLOR[cfg], label={"none": "no secondary index",
               "btree": "B+-tree", "hash": "hash"}[cfg])
    ax.set_yscale("log")
    ax.set_xticks(range(len(queries)))
    ax.set_xticklabels([qq.split("_", 1)[1].replace("_", " ") for qq in queries])
    ax.set_ylabel("median execution time (ms, log)")
    ax.set_title("EXPLAIN ANALYZE execution time by index type", loc="left", color=TEXT, fontweight="bold")
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper left", bbox_to_anchor=(1.0, 1.0))
    fig.savefig(OUT / "index_query_times.png")
    plt.close(fig)
    print("wrote index_query_times.png")
    wr = [r for r in rows if r["query"] == "W1_place_order_tps"]
    if wr:
        bar_chart(["no secondary index", "B+-tree", "hash"],
                  [float(next(r["median_ms"] for r in wr if r["config"] == c)) for c in configs],
                  [COLOR[c] for c in configs], "place_order() throughput, 32 clients",
                  "committed orders / second", "index_write_tps.png")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    drop_charts()
    throughput_charts()
    deadlock_charts()
    index_charts()


if __name__ == "__main__":
    main()
