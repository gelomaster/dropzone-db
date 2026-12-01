#!/usr/bin/env python3
"""
DropZone load tester.

Experiments
-----------
drop        N simultaneous buyers (each a distinct user) hit a drop with S units
            of one size, all released at the same instant by a barrier.
            Measures oversold units, lost updates, aborts, time-to-sell-out
            and per-buyer latency.

throughput  C clients buy continuously for T seconds from a hot row with
            effectively unlimited stock. Measures committed orders/sec and
            p50/p95/p99 latency as concurrency grows.

deadlock    C clients buy 2-size carts for T seconds, locking the two
            inventory rows in random vs. canonical order.

Examples
--------
    python -m dropzone.loadtest drop --strategies naive atomic --buyers 500 --stock 50
    python -m dropzone.loadtest drop --all --buyers 100 250 500 1000 2000 --trials 3
    python -m dropzone.loadtest throughput --all --clients 8 16 32 64 128 --seconds 5
    python -m dropzone.loadtest deadlock --clients 8 32 64 --seconds 5
"""
import argparse
import csv
import random
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from . import strategies as S
from .db import RESULTS_DIR, connect

BENCH_SKU = "DZ-BENCH"
CART_SKU = "DZ-BENCH-CART"


# ---------------------------------------------------------------------------
# setup helpers
# ---------------------------------------------------------------------------
def ensure_bench_drop(sku, n_sizes):
    """Create (once) a product + live drop used only for experiments."""
    conn = connect(autocommit=True)
    cur = conn.cursor()
    cur.execute("SELECT d.drop_id FROM drops d JOIN products p USING (product_id) WHERE p.sku=%s", (sku,))
    row = cur.fetchone()
    if row is None:
        cur.execute(
            "INSERT INTO products (brand_id, sku, name, colorway, retail_price, release_date) "
            "VALUES (1, %s, 'DropZone Benchmark Runner', 'Lab White', 180, CURRENT_DATE) RETURNING product_id",
            (sku,),
        )
        pid = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO drops (product_id, drop_price, starts_at, ends_at, max_per_user, status) "
            "VALUES (%s, 180, now(), now() + interval '1 year', 32000, 'live') RETURNING drop_id",
            (pid,),
        )
        drop_id = cur.fetchone()[0]
        # sizes 10.0, 10.5, 11.0, ...  (size_id 13 = US 10.0)
        for sid in range(13, 13 + n_sizes):
            cur.execute("INSERT INTO inventory (drop_id, size_id, initial_stock, stock) VALUES (%s,%s,0,0)",
                        (drop_id, sid))
    else:
        drop_id = row[0]
    cur.execute("SELECT size_id FROM inventory WHERE drop_id=%s ORDER BY size_id", (drop_id,))
    sizes = [r[0] for r in cur.fetchall()]
    conn.close()
    return drop_id, sizes


_MAX_USER = None


def max_user():
    """Highest user_id in the database (works with any generator size)."""
    global _MAX_USER
    if _MAX_USER is None:
        conn = connect(autocommit=True)
        cur = conn.cursor()
        cur.execute("SELECT MAX(user_id) FROM users")
        _MAX_USER = cur.fetchone()[0]
        conn.close()
    return _MAX_USER


def reset(drop_id, stock):
    conn = connect(autocommit=True)
    cur = conn.cursor()
    cur.execute("CALL reset_drop(%s, %s)", (drop_id, stock))
    # clear dead row versions left by the previous run so every run starts
    # from the same physical state (a long HOT chain on the hot row slows reads)
    cur.execute("VACUUM inventory, orders, order_items, payments")
    conn.close()


def integrity(drop_id):
    conn = connect(autocommit=True)
    cur = conn.cursor()
    cur.execute(
        "SELECT SUM(initial_stock), SUM(stock), SUM(units_ordered), SUM(oversold), SUM(lost_updates) "
        "FROM v_inventory_integrity WHERE drop_id=%s", (drop_id,))
    init, stock, ordered, oversold, lost = cur.fetchone()
    cur.execute("SELECT COUNT(*) FROM v_incomplete_orders WHERE drop_id=%s", (drop_id,))
    incomplete = cur.fetchone()[0]
    conn.close()
    return dict(initial=int(init), stock_left=int(stock), units_ordered=int(ordered),
                oversold=int(oversold), lost_updates=int(lost), incomplete_orders=int(incomplete))


def open_connections(n):
    sem = threading.Semaphore(64)

    def one(_):
        with sem:
            for attempt in range(5):
                try:
                    return connect(application_name="dropzone-buyer")
                except Exception:
                    time.sleep(0.2 * (attempt + 1))
            return connect(application_name="dropzone-buyer")

    with ThreadPoolExecutor(max_workers=64) as ex:
        return list(ex.map(one, range(n)))


def pct(values, p):
    if not values:
        return 0.0
    values = sorted(values)
    k = (len(values) - 1) * p / 100.0
    f, c = int(k), min(int(k) + 1, len(values) - 1)
    return values[f] + (values[c] - values[f]) * (k - f)


def append_csv(path, rows):
    if not rows:
        return
    new = not path.exists()
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        if new:
            w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------------------
# Experiment 1: the drop
# ---------------------------------------------------------------------------
def run_drop(strategy, buyers, stock, conns, drop_id, size_id, verbose=True):
    fn = S.STRATEGIES[strategy]
    reset(drop_id, stock)
    barrier = threading.Barrier(buyers + 1)
    results = [None] * buyers
    lat = [0.0] * buyers
    finish = [0.0] * buyers
    stats_all = [dict() for _ in range(buyers)]
    user_ids = random.sample(range(1, max_user() + 1), min(buyers, max_user()))
    user_ids += [random.randint(1, max_user()) for _ in range(buyers - len(user_ids))]

    def buyer(i):
        conn = conns[i]
        barrier.wait()
        t = time.perf_counter()
        try:
            results[i] = fn(conn, user_ids[i], drop_id, size_id, stats_all[i])
        except Exception as e:  # noqa: BLE001
            results[i] = "error"
            stats_all[i]["error"] = repr(e)[:200]
            try:
                conn.rollback()
            except Exception:
                pass
        finish[i] = time.perf_counter()
        lat[i] = (finish[i] - t) * 1000

    threads = [threading.Thread(target=buyer, args=(i,), daemon=True) for i in range(buyers)]
    for t in threads:
        t.start()
    barrier.wait()
    t0 = time.perf_counter()
    for t in threads:
        t.join()
    wall = time.perf_counter() - t0

    ok_times = sorted(finish[i] - t0 for i in range(buyers) if results[i] == "ok")
    agg = {}
    for st in stats_all:
        for k, v in st.items():
            if isinstance(v, int):
                agg[k] = agg.get(k, 0) + v
    errors = [st["error"] for st in stats_all if "error" in st]
    chk = integrity(drop_id)
    ok = results.count("ok")
    row = dict(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        strategy=strategy, buyers=buyers, stock=stock,
        ok=ok, sold_out=results.count("sold_out"), gave_up=results.count("gave_up"),
        errors=results.count("error"),
        units_ordered=chk["units_ordered"], stock_left=chk["stock_left"],
        oversold=chk["oversold"], lost_updates=chk["lost_updates"],
        incomplete_orders=chk["incomplete_orders"],
        unsold_but_turned_away=chk["stock_left"] if results.count("gave_up") else 0,
        serialization_failures=agg.get("serialization_failures", 0),
        deadlocks=agg.get("deadlocks", 0), conflicts=agg.get("conflicts", 0),
        retries=agg.get("retries", 0),
        wall_s=round(wall, 4),
        sellout_s=round(ok_times[-1], 4) if ok_times else 0,
        orders_per_s=round(ok / ok_times[-1], 1) if ok_times else 0,
        p50_ms=round(pct(lat, 50), 2), p95_ms=round(pct(lat, 95), 2), p99_ms=round(pct(lat, 99), 2),
    )
    if verbose:
        print(f"  {strategy:16s} buyers={buyers:5d}  sold={ok:4d}/{stock}  oversold={row['oversold']:4d}  "
              f"lost_upd={row['lost_updates']:4d}  aborts={row['serialization_failures']+row['deadlocks']+row['conflicts']:5d}  "
              f"gave_up={row['gave_up']:4d}  p95={row['p95_ms']:8.1f}ms  wall={wall:6.2f}s"
              + (f"  ERR {errors[0]}" if errors else ""))
    return row


def cmd_drop(args):
    drop_id, sizes = ensure_bench_drop(BENCH_SKU, 1)
    out = RESULTS_DIR / (args.out or "drop_experiment.csv")
    S.THINK_MS = args.think_ms
    for n in args.buyers:
        print(f"\n== {n} buyers, {args.stock} units ==")
        conns = open_connections(n)
        try:
            rows = []
            for trial in range(args.trials):
                for strat in args.strategies:
                    r = run_drop(strat, n, args.stock, conns, drop_id, sizes[0])
                    r["trial"] = trial + 1
                    r["think_ms"] = args.think_ms
                    rows.append(r)
            append_csv(out, rows)
        finally:
            for c in conns:
                c.close()
    reset(drop_id, 0)
    print(f"\nresults appended to {out}")


# ---------------------------------------------------------------------------
# Experiment 2/3: sustained throughput (single hot row, or 2-item carts)
# ---------------------------------------------------------------------------
def run_sustained(name, fn, clients, seconds, drop_id, size_arg, stock, conns):
    reset(drop_id, stock)
    stop = threading.Event()
    barrier = threading.Barrier(clients + 1)
    per = [dict(ok=0, other=0, lat=[], stats={}) for _ in range(clients)]
    n_users = max_user()

    def worker(i):
        rnd = random.Random(i)
        conn = conns[i]
        barrier.wait()
        while not stop.is_set():
            uid = rnd.randint(1, n_users)
            arg = size_arg(rnd)
            t = time.perf_counter()
            try:
                res = fn(conn, uid, drop_id, arg, per[i]["stats"])
            except Exception as e:  # noqa: BLE001
                res = "error"
                per[i]["stats"]["error"] = repr(e)[:200]
                try:
                    conn.rollback()
                except Exception:
                    pass
            dt = (time.perf_counter() - t) * 1000
            if res == "ok":
                per[i]["ok"] += 1
                per[i]["lat"].append(dt)
            else:
                per[i]["other"] += 1

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(clients)]
    for t in threads:
        t.start()
    barrier.wait()
    t0 = time.perf_counter()
    time.sleep(seconds)
    stop.set()
    for t in threads:
        t.join()
    wall = time.perf_counter() - t0
    ok = sum(p["ok"] for p in per)
    lat = [x for p in per for x in p["lat"]]
    agg = {}
    for p in per:
        for k, v in p["stats"].items():
            if isinstance(v, int):
                agg[k] = agg.get(k, 0) + v
    errs = [p["stats"]["error"] for p in per if "error" in p["stats"]]
    chk = integrity(drop_id)
    aborts = agg.get("serialization_failures", 0) + agg.get("deadlocks", 0) + agg.get("conflicts", 0)
    row = dict(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        strategy=name, clients=clients, seconds=round(wall, 2),
        orders=ok, orders_per_s=round(ok / wall, 1),
        failed=sum(p["other"] for p in per),
        aborts=aborts, aborts_per_order=round(aborts / ok, 3) if ok else 0,
        deadlocks=agg.get("deadlocks", 0),
        serialization_failures=agg.get("serialization_failures", 0),
        conflicts=agg.get("conflicts", 0),
        lost_updates=chk["lost_updates"],
        p50_ms=round(pct(lat, 50), 2), p95_ms=round(pct(lat, 95), 2), p99_ms=round(pct(lat, 99), 2),
    )
    print(f"  {name:16s} clients={clients:4d}  {row['orders_per_s']:8.1f} orders/s  "
          f"p50={row['p50_ms']:7.2f}  p95={row['p95_ms']:8.2f}ms  aborts={aborts:6d}  "
          f"deadlocks={row['deadlocks']:4d}  lost_upd={row['lost_updates']}"
          + (f"  ERR {errs[0]}" if errs else ""))
    return row


def cmd_throughput(args):
    drop_id, sizes = ensure_bench_drop(BENCH_SKU, 1)
    out = RESULTS_DIR / (args.out or "throughput_experiment.csv")
    S.THINK_MS = args.think_ms
    for c in args.clients:
        print(f"\n== {c} clients, {args.seconds}s ==")
        conns = open_connections(c)
        rows = []
        try:
            for trial in range(args.trials):
                for strat in args.strategies:
                    r = run_sustained(strat, S.STRATEGIES[strat], c, args.seconds, drop_id,
                                      lambda rnd: sizes[0], 10_000_000, conns)
                    r["trial"] = trial + 1
                    rows.append(r)
        finally:
            for cn in conns:
                cn.close()
        append_csv(out, rows)
    reset(drop_id, 0)
    print(f"\nresults appended to {out}")


def cmd_deadlock(args):
    drop_id, sizes = ensure_bench_drop(CART_SKU, args.sizes)
    out = RESULTS_DIR / (args.out or "deadlock_experiment.csv")
    S.THINK_MS = args.think_ms
    conn = connect(autocommit=True)
    conn.cursor().execute(f"ALTER DATABASE {conn.info.dbname} SET deadlock_timeout = '{args.deadlock_timeout}'")
    conn.close()
    try:
        for c in args.clients:
            print(f"\n== {c} clients, 2-item carts over {len(sizes)} sizes, {args.seconds}s ==")
            conns = open_connections(c)
            rows = []
            try:
                for trial in range(args.trials):
                    for ordered in (False, True):
                        name = "cart_ordered" if ordered else "cart_unordered"
                        r = run_sustained(name, S.cart(ordered), c, args.seconds, drop_id,
                                          lambda rnd: rnd.sample(sizes, 2), 1_000_000, conns)
                        r["trial"] = trial + 1
                        rows.append(r)
            finally:
                for cn in conns:
                    cn.close()
            append_csv(out, rows)
    finally:
        conn = connect(autocommit=True)
        conn.cursor().execute(f"ALTER DATABASE {conn.info.dbname} RESET deadlock_timeout")
        conn.close()
    reset(drop_id, 0)
    print(f"\nresults appended to {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    names = list(S.STRATEGIES)

    def common(p, default_strats):
        p.add_argument("--strategies", nargs="+", choices=names, default=default_strats)
        p.add_argument("--all", action="store_true", help="run every strategy")
        p.add_argument("--trials", type=int, default=1)
        p.add_argument("--think-ms", type=float, default=0.0,
                       help="artificial app delay between reading and writing stock")
        p.add_argument("--out", help="CSV file name inside results/")

    p = sub.add_parser("drop")
    common(p, ["naive", "atomic"])
    p.add_argument("--buyers", type=int, nargs="+", default=[500])
    p.add_argument("--stock", type=int, default=50)
    p.set_defaults(func=cmd_drop)

    p = sub.add_parser("throughput")
    common(p, ["atomic"])
    p.add_argument("--clients", type=int, nargs="+", default=[8, 32, 128])
    p.add_argument("--seconds", type=float, default=5)
    p.set_defaults(func=cmd_throughput)

    p = sub.add_parser("deadlock")
    common(p, [])
    p.add_argument("--clients", type=int, nargs="+", default=[8, 32, 64])
    p.add_argument("--seconds", type=float, default=5)
    p.add_argument("--sizes", type=int, default=4)
    p.add_argument("--deadlock-timeout", default="50ms",
                   help="PostgreSQL deadlock_timeout during the test (default 1s in PostgreSQL)")
    p.set_defaults(func=cmd_deadlock)

    args = ap.parse_args()
    if getattr(args, "all", False):
        args.strategies = names
    RESULTS_DIR.mkdir(exist_ok=True)
    args.func(args)


if __name__ == "__main__":
    main()
