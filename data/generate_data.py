#!/usr/bin/env python3
"""
Synthetic data generator for DropZone.

Creates (by default) 50,000 users, 40 brands, 1,200 products, 23 sizes,
2,000 historical drops (~20k inventory rows), 120,000 orders with line
items and payments, and ~250k audit-log rows. Data is deterministic
(fixed seed) so every team member and grader gets identical results.

All bulk loading uses PostgreSQL COPY, so a full load takes ~20-40 s.

Usage:
    python data/generate_data.py                # default sizes
    python data/generate_data.py --users 10000 --orders 20000   # smaller
    python data/generate_data.py --sample-dir data/sample       # also export CSV samples
"""
import argparse
import io
import os
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dropzone.db import connect, run_sql_file, SQL_DIR  # noqa: E402

BRANDS = [
    ("Nike", "US"), ("Jordan", "US"), ("Adidas", "DE"), ("New Balance", "US"),
    ("Asics", "JP"), ("Puma", "DE"), ("Reebok", "US"), ("Converse", "US"),
    ("Vans", "US"), ("Salomon", "FR"), ("On", "CH"), ("Hoka", "FR"),
    ("Saucony", "US"), ("Mizuno", "JP"), ("Onitsuka Tiger", "JP"),
    ("Diadora", "IT"), ("Le Coq Sportif", "FR"), ("Karhu", "FI"),
    ("Brooks", "US"), ("Fila", "IT"), ("Kangaroos", "DE"), ("Ellesse", "IT"),
    ("Lacoste", "FR"), ("Veja", "FR"), ("Autry", "US"), ("Clarks", "GB"),
    ("Merrell", "US"), ("Timberland", "US"), ("Under Armour", "US"),
    ("Li-Ning", "CN"), ("Anta", "CN"), ("361 Degrees", "CN"), ("Spalding", "US"),
    ("Hummel", "DK"), ("Umbro", "GB"), ("Kappa", "IT"), ("Lotto", "IT"),
    ("Etonic", "US"), ("Pony", "US"), ("British Knights", "US"),
]
MODELS = ["Runner", "Court", "High", "Low", "Mid", "Trail", "Racer", "Classic",
          "Retro", "Boost", "Flight", "Glide", "Zoom", "Max", "Pro", "OG",
          "Elite", "Street", "Hoop", "Dunk"]
COLORS = ["Black", "White", "University Red", "Royal Blue", "Volt", "Sail",
          "Bred", "Panda", "Chicago", "Mocha", "Pine Green", "Triple White",
          "Shadow", "Infrared", "Cement", "Sand", "Olive", "Midnight Navy",
          "Wolf Grey", "Orange Blaze", "Pink Foam", "Lilac", "Neon"]
SIZES = [x / 2 for x in range(8, 31)]  # US 4.0 .. 15.0  (23 sizes)


def copy_rows(cur, table, columns, rows):
    buf = io.StringIO()
    for r in rows:
        buf.write("\t".join("\\N" if v is None else str(v) for v in r))
        buf.write("\n")
    buf.seek(0)
    cur.copy_expert(f"COPY {table} ({', '.join(columns)}) FROM STDIN", buf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=50_000)
    ap.add_argument("--products", type=int, default=1_200)
    ap.add_argument("--drops", type=int, default=2_000)
    ap.add_argument("--orders", type=int, default=120_000)
    ap.add_argument("--seed", type=int, default=157)
    ap.add_argument("--no-reset", action="store_true",
                    help="do not re-create the schema first")
    ap.add_argument("--sample-dir", help="export first 200 rows of each table as CSV here")
    args = ap.parse_args()

    rnd = random.Random(args.seed)
    t0 = time.time()
    conn = connect()
    conn.autocommit = False
    cur = conn.cursor()

    if not args.no_reset:
        for f in ("01_schema.sql", "02_views.sql", "03_procedures.sql"):
            run_sql_file(conn, SQL_DIR / f)
        print("schema created")
    cur.execute("SET search_path TO dropzone, public")

    base = datetime(2024, 1, 1, tzinfo=timezone.utc)

    # ---- brands, sizes
    copy_rows(cur, "brands", ["name", "country"], BRANDS)
    copy_rows(cur, "sizes", ["us_size"], [(s,) for s in SIZES])

    # ---- products
    products = []
    for pid in range(1, args.products + 1):
        brand = rnd.randint(1, len(BRANDS))
        name = f"{BRANDS[brand-1][0]} {rnd.choice(MODELS)} {rnd.randint(1, 99)}"
        color = rnd.choice(COLORS)
        price = rnd.choice([90, 110, 120, 140, 160, 170, 180, 200, 220, 250])
        rel = (base + timedelta(days=rnd.randint(0, 900))).date()
        products.append((brand, f"DZ-{pid:06d}", name, color, f"{price:.2f}", rel))
    copy_rows(cur, "products",
              ["brand_id", "sku", "name", "colorway", "retail_price", "release_date"], products)
    print(f"products: {len(products):,}")

    # ---- users
    users = []
    for uid in range(1, args.users + 1):
        created = base + timedelta(seconds=rnd.randint(0, 900 * 86400))
        users.append((f"user{uid:06d}", f"user{uid:06d}@example.com",
                      created.isoformat(), "t" if rnd.random() < 0.7 else "f"))
    copy_rows(cur, "users", ["username", "email", "created_at", "is_verified"], users)
    print(f"users: {len(users):,}")

    # ---- drops + inventory skeleton
    drops = []         # (product_id, price, starts, ends, max_per_user, status)
    drop_sizes = {}    # drop_id -> list of size_id
    drop_meta = {}
    for did in range(1, args.drops + 1):
        pid = rnd.randint(1, args.products)
        price = float(products[pid - 1][4]) * rnd.choice([1.0, 1.0, 1.1, 1.25])
        starts = base + timedelta(days=rnd.randint(0, 900), hours=rnd.choice([7, 10, 12]))
        ends = starts + timedelta(hours=rnd.choice([1, 2, 24, 48]))
        mpu = rnd.choice([1, 1, 1, 2])
        drops.append((pid, f"{price:.2f}", starts.isoformat(), ends.isoformat(), mpu, "closed"))
        k = rnd.randint(6, 14)
        start_idx = rnd.randint(0, len(SIZES) - k)
        drop_sizes[did] = list(range(start_idx + 1, start_idx + k + 1))
        drop_meta[did] = (starts, mpu, f"{price:.2f}")
    copy_rows(cur, "drops",
              ["product_id", "drop_price", "starts_at", "ends_at", "max_per_user", "status"], drops)
    print(f"drops: {len(drops):,}")

    # ---- orders (one line item each), payments, audit
    sold = {}               # (drop, size) -> paid units
    bought = {}             # (user, drop) -> units
    orders, items, pays, audits = [], [], [], []
    oid = 0
    # popular drops get most of the traffic (Zipf-like)
    weights = [1.0 / (i + 1) ** 0.6 for i in range(args.drops)]
    drop_ids = list(range(1, args.drops + 1))
    rnd.shuffle(drop_ids)
    picks = rnd.choices(drop_ids, weights=weights, k=int(args.orders * 1.15))
    for did in picks:
        if oid >= args.orders:
            break
        uid = rnd.randint(1, args.users)
        starts, mpu, price = drop_meta[did]
        if bought.get((uid, did), 0) >= mpu:
            continue
        sid = rnd.choice(drop_sizes[did])
        oid += 1
        r = rnd.random()
        status = "paid" if r < 0.92 else ("refunded" if r < 0.97 else "cancelled")
        ts = starts + timedelta(seconds=rnd.expovariate(1 / 120))
        orders.append((uid, did, status, ts.isoformat()))
        items.append((oid, did, sid, 1, price))
        pstat = {"paid": "captured", "refunded": "refunded", "cancelled": "failed"}[status]
        pays.append((oid, price, pstat, uuid.UUID(int=rnd.getrandbits(128)), ts.isoformat()))
        audits.append(("order_placed", "order", oid, '{"source": "seed"}', ts.isoformat()))
        if status == "refunded":
            audits.append(("order_refunded", "order", oid, "\\N", (ts + timedelta(days=3)).isoformat()))
        if status == "paid":
            sold[(did, sid)] = sold.get((did, sid), 0) + 1
            bought[(uid, did)] = bought.get((uid, did), 0) + 1
    # extra audit noise: logins / restocks
    for _ in range(args.orders // 2):
        ts = base + timedelta(seconds=rnd.randint(0, 900 * 86400))
        audits.append(("user_login", "user", rnd.randint(1, args.users), "\\N", ts.isoformat()))

    inv = []
    for did, sizes in drop_sizes.items():
        for sid in sizes:
            s = sold.get((did, sid), 0)
            left = 0 if rnd.random() < 0.8 else rnd.randint(1, 5)
            inv.append((did, sid, s + left, left, 0))
    copy_rows(cur, "inventory", ["drop_id", "size_id", "initial_stock", "stock", "version"], inv)
    print(f"inventory rows: {len(inv):,}")

    copy_rows(cur, "orders", ["user_id", "drop_id", "status", "created_at"], orders)
    copy_rows(cur, "order_items", ["order_id", "drop_id", "size_id", "quantity", "unit_price"], items)
    copy_rows(cur, "payments", ["order_id", "amount", "status", "idempotency_key", "created_at"], pays)
    # audit rows: details column uses \N for NULL already
    buf = io.StringIO()
    for a in audits:
        buf.write("\t".join(str(v) for v in a) + "\n")
    buf.seek(0)
    cur.copy_expert("COPY audit_log (event_type, entity, entity_id, details, created_at) FROM STDIN", buf)
    print(f"orders: {len(orders):,}  order_items: {len(items):,}  "
          f"payments: {len(pays):,}  audit_log: {len(audits):,}")
    conn.commit()

    # indexes after bulk load (faster), then statistics
    run_sql_file(conn, SQL_DIR / "04_indexes.sql")
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SET search_path TO dropzone, public")
    cur.execute("VACUUM ANALYZE")
    cur.execute("SELECT SUM(oversold), SUM(lost_updates) FROM v_inventory_integrity")
    print("integrity check (oversold, lost_updates):", cur.fetchone())

    if args.sample_dir:
        out = Path(args.sample_dir)
        out.mkdir(parents=True, exist_ok=True)
        for t in ["brands", "products", "sizes", "users", "drops", "inventory",
                  "orders", "order_items", "payments", "audit_log"]:
            with open(out / f"{t}.csv", "w") as f:
                cur.copy_expert(f"COPY (SELECT * FROM {t} ORDER BY 1 LIMIT 200) TO STDOUT WITH CSV HEADER", f)
        print(f"sample CSVs written to {out}")
    print(f"done in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
