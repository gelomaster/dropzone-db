#!/usr/bin/env python3
"""
Indexing / query-optimisation experiment.

For each index configuration
    none   - only PK/UNIQUE indexes (PostgreSQL does NOT index foreign keys)
    btree  - the B+-tree indexes in sql/04_indexes.sql (+ one on orders.created_at)
    hash   - hash indexes for the equality look-ups
we run five representative queries with EXPLAIN (ANALYZE, BUFFERS) for 25
random parameter values, record the median execution time and the plan
shape, and save one full plan per query to results/plans/.

We also measure the *write* side: committed place_order() calls per second
with 32 concurrent clients, because the per-user limit check inside
place_order() needs an index on orders(user_id, drop_id).

Run:  python -m dropzone.index_bench
"""
import random
import re
import statistics
import csv

from .db import RESULTS_DIR, SQL_DIR, connect, run_sql_file

SECONDARY = ["idx_orders_user_drop", "idx_orders_drop", "idx_order_items_inv", "idx_audit_entity",
             "idx_products_brand", "idx_drops_product", "idx_orders_created",
             "hx_orders_user", "hx_audit_entity_id", "hx_order_items_drop"]

CONFIGS = {
    "none": [],
    "btree": ["@04_indexes.sql",
              "CREATE INDEX idx_orders_created ON orders (created_at)"],
    "hash": ["CREATE INDEX hx_orders_user ON orders USING hash (user_id)",
             "CREATE INDEX hx_audit_entity_id ON audit_log USING hash (entity_id)",
             "CREATE INDEX hx_order_items_drop ON order_items USING hash (drop_id)"],
}

QUERIES = {
    "Q1_user_history": (
        "Order history for one user (My Orders page)",
        """SELECT o.order_id, o.created_at, o.status, oi.size_id, oi.unit_price
             FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
            WHERE o.user_id = %(user)s ORDER BY o.created_at DESC""",
    ),
    "Q2_limit_check": (
        "Per-user purchase-limit check run inside place_order()",
        """SELECT COUNT(*) FROM orders
            WHERE user_id = %(user)s AND drop_id = %(drop)s AND status IN ('pending','paid')""",
    ),
    "Q3_drop_size_breakdown": (
        "Units sold per size for one drop",
        """SELECT size_id, SUM(quantity) FROM order_items
            WHERE drop_id = %(drop)s GROUP BY size_id ORDER BY size_id""",
    ),
    "Q4_audit_trail": (
        "Audit trail for one order",
        """SELECT * FROM audit_log WHERE entity = 'order' AND entity_id = %(order)s""",
    ),
    "Q5_time_range": (
        "Orders placed in a 6-hour window (range scan)",
        """SELECT COUNT(*), SUM(oi.unit_price) FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
            WHERE o.created_at >= %(t0)s::timestamptz AND o.created_at < %(t0)s::timestamptz + interval '6 hours'""",
    ),
}


def apply_config(conn, name):
    cur = conn.cursor()
    for idx in SECONDARY:
        cur.execute(f"DROP INDEX IF EXISTS {idx}")
    for stmt in CONFIGS[name]:
        if stmt.startswith("@"):
            run_sql_file(conn, SQL_DIR / stmt[1:])
            cur.execute("SET search_path TO dropzone, public")
        else:
            cur.execute(stmt)
    cur.execute("ANALYZE")


def index_sizes(conn):
    cur = conn.cursor()
    cur.execute("""SELECT indexrelname, pg_relation_size(indexrelid)
                     FROM pg_stat_user_indexes WHERE schemaname='dropzone' ORDER BY 1""")
    return cur.fetchall()


def explain(cur, sql, params):
    cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)
    lines = [r[0] for r in cur.fetchall()]
    t = float(re.search(r"Execution Time: ([\d.]+) ms", "\n".join(lines)).group(1))
    return t, lines


def plan_shape(lines):
    nodes = []
    for l in lines:
        m = re.match(r"\s*(?:->\s*)?((?:Parallel )?(?:Seq Scan|Index Only Scan|Index Scan|Bitmap Heap Scan|"
                     r"Bitmap Index Scan|Hash Join|Nested Loop|Merge Join))(?: using (\w+))? on (\w+)?", l)
        if m:
            nodes.append(f"{m.group(1)}{' ('+m.group(2)+')' if m.group(2) else ''}"
                         f"{' on '+m.group(3) if m.group(3) else ''}")
        elif re.match(r"\s*(?:->\s*)?(Hash Join|Nested Loop|Merge Join)", l):
            nodes.append(re.match(r"\s*(?:->\s*)?(Hash Join|Nested Loop|Merge Join)", l).group(1))
    return " / ".join(dict.fromkeys(nodes))


def write_throughput(seconds=5, clients=32):
    from . import strategies as S
    from .loadtest import BENCH_SKU, ensure_bench_drop, open_connections, run_sustained
    drop_id, sizes = ensure_bench_drop(BENCH_SKU, 1)
    conns = open_connections(clients)
    try:
        r = run_sustained("procedure", S.procedure, clients, seconds, drop_id, lambda rnd: sizes[0],
                          10_000_000, conns)
    finally:
        for c in conns:
            c.close()
    return r["orders_per_s"], r["p95_ms"]


def main():
    rnd = random.Random(7)
    conn = connect(autocommit=True)
    cur = conn.cursor()
    cur.execute("SELECT max(user_id) FROM users"); max_user = cur.fetchone()[0]
    cur.execute("SELECT max(order_id) FROM orders"); max_order = cur.fetchone()[0]
    # popular drops so Q3 returns realistic row counts
    cur.execute("SELECT drop_id FROM orders GROUP BY drop_id ORDER BY count(*) DESC LIMIT 200")
    drops = [r[0] for r in cur.fetchall()]
    params = [dict(user=rnd.randint(1, max_user), drop=rnd.choice(drops),
                   order=rnd.randint(1, max_order),
                   t0=f"2024-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d} 10:00+00")
              for _ in range(25)]
    (RESULTS_DIR / "plans").mkdir(parents=True, exist_ok=True)

    rows, sizes = [], {}
    for cfg in CONFIGS:
        apply_config(conn, cfg)
        sizes[cfg] = index_sizes(conn)
        print(f"\n== index config: {cfg} ==")
        for qname, (desc, sql) in QUERIES.items():
            for p in params[:3]:           # warm cache
                explain(cur, sql, p)
            times = []
            for p in params:
                t, lines = explain(cur, sql, p)
                times.append(t)
            t, lines = explain(cur, sql, params[0])
            (RESULTS_DIR / "plans" / f"{qname}__{cfg}.txt").write_text(
                f"-- {desc}\n-- index config: {cfg}\n-- params: {params[0]}\n\n" + "\n".join(lines) + "\n")
            shape = plan_shape(lines)
            med = statistics.median(times)
            print(f"  {qname:24s} median {med:9.3f} ms   {shape}")
            rows.append(dict(config=cfg, query=qname, description=desc,
                             median_ms=round(med, 3), p95_ms=round(sorted(times)[int(0.95 * len(times)) - 1], 3),
                             plan=shape))
        tps, p95 = write_throughput()
        print(f"  place_order() throughput, 32 clients: {tps} orders/s  (p95 {p95} ms)")
        rows.append(dict(config=cfg, query="W1_place_order_tps", description="place_order() orders/s, 32 clients",
                         median_ms=tps, p95_ms=p95, plan=""))

    apply_config(conn, "btree")     # leave the database in its normal state
    with open(RESULTS_DIR / "index_experiment.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)
    with open(RESULTS_DIR / "index_sizes.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["config", "index", "bytes"])
        for cfg, lst in sizes.items():
            for name, b in lst:
                w.writerow([cfg, name, b])
    print(f"\nsaved {RESULTS_DIR / 'index_experiment.csv'} and plans in {RESULTS_DIR / 'plans'}")


if __name__ == "__main__":
    main()
