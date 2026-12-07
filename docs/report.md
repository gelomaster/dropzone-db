---
title: "DropZone: Concurrency Control in a Limited-Release Sneaker Marketplace"
subtitle: "CS157B Advanced Database Systems — Final Project Report"
author: "Angelo Abellan, Noah Park"
date: "December 2026"
---

# 1. Project Overview

DropZone is a PostgreSQL-backed marketplace for limited-release sneakers ("drops"), built to study **concurrency control** under extreme contention. We designed a normalized ten-table schema with constraints, views and stored procedures, and loaded it with about 620,000 rows of deterministic synthetic data. We then built a Python load tester that releases a 50-pair drop to between 100 and 2,000 simultaneous buyers.

We compare **eight concurrency-control strategies**. Every strategy implements exactly the same purchase: check stock, decrement it, then write the order, line item, payment and audit row. The strategies differ only in how they protect the shared stock counter. For each one we measure correctness (oversold pairs, lost updates), wasted work (serialization failures, version conflicts, deadlocks), latency (p50/p95/p99), throughput and scalability.

The project covers the following course topics:

| Topic | Where |
|---|---|
| **Concurrency control** (primary track) | 8 strategies, 3 isolation levels, locking, optimistic CC, deadlocks (§5, §7) |
| **Transaction management** | Atomic purchase transaction, isolation-anomaly demonstrations (§5.2, §7.2) |
| **Recovery** | SIGKILL mid-drop, WAL redo, atomicity and durability checks (§5.5, §7.5) |
| **B+-tree / hash indexing and query optimization** | EXPLAIN ANALYZE with no index vs B+-tree vs hash (§5.6, §7.6) |
| **Performance benchmarking** | Throughput and latency scaling, 3 trials per point (§7) |

# 2. Problem Statement

In a sneaker drop, a retailer releases a small, fixed number of pairs (often 50 to 500 per size) at an announced time. Demand exceeds supply by orders of magnitude, and a large share of requests come from automated bots that fire within milliseconds of the release. From the database's point of view, every one of those requests reads and writes **the same row**, the stock counter for one (drop, size).

That makes a drop a worst-case concurrency workload. If the system lets two buyers both observe "1 pair left" and both complete a purchase, it **oversells**. The retailer then has to cancel orders and refund customers, which hurts trust, and with bots in the mix it can oversell by hundreds of pairs. Other failure modes are **double charges** when a client retries a timed-out request, **deadlocks** when carts lock several sizes, and **half-written orders** (stock taken but no payment, or a payment with no order) if the server crashes mid-purchase.

**Research question.** *Which concurrency-control technique keeps a limited drop correct (zero oversold, zero half-written orders) while delivering the highest throughput and lowest tail latency as the number of simultaneous buyers grows from 100 to 2,000?*

**Hypotheses.**

* H1: A read-then-write implementation without proper concurrency control will oversell, and a CHECK constraint on stock will not prevent it.
* H2: Repeatable Read and Serializable isolation will be correct but will suffer heavy abort and retry overhead under contention.
* H3: Pessimistic row locking (`SELECT … FOR UPDATE`) or an atomic conditional update (`UPDATE … WHERE stock > 0`) will be correct with the best throughput.
* H4: Wrapping the purchase in a single transaction guarantees that a crash leaves no partially written orders, while autocommit does not.

# 3. Database Design

## 3.1 Entity-Relationship Model

![DropZone ER diagram](img/er_diagram.png){width=6.2in}

The main entities are **brands**, **products** (a sneaker model and colorway), **sizes**, **users**, **drops** (a timed release of one product at a drop price, with a per-user purchase limit), **inventory** (units of one size in one drop), **orders**, **order_items**, **payments** and an append-only **audit_log**.

The main relationships are as follows:

* A brand makes many products, and a product can be released in many drops.
* A drop offers many sizes, and a size is offered in many drops. This many-to-many relationship is resolved by **inventory**, whose primary key is (drop_id, size_id).
* A user places many orders, and an order belongs to exactly one drop.
* An order has one or more line items, and each line item references one inventory row.
* An order has exactly one payment (1:1, enforced by `UNIQUE(order_id)` on payments).

## 3.2 Relational Schema

(PK underlined in the SQL as `PRIMARY KEY`; full DDL in `sql/01_schema.sql`.)

```
brands      (brand_id PK, name UQ, country)
products    (product_id PK, brand_id FK→brands, sku UQ, name, colorway, retail_price, release_date)
sizes       (size_id PK, us_size UQ)
users       (user_id PK, username UQ, email UQ, created_at, is_verified)
drops       (drop_id PK, product_id FK→products, drop_price, starts_at, ends_at, max_per_user, status)
inventory   (drop_id FK→drops, size_id FK→sizes, initial_stock, stock, version,  PK(drop_id, size_id))
orders      (order_id PK, user_id FK→users, drop_id FK→drops, status, created_at,  UQ(order_id, drop_id))
order_items (order_id, drop_id, size_id, quantity, unit_price,
             PK(order_id, size_id),
             FK(order_id, drop_id)→orders(order_id, drop_id),
             FK(drop_id, size_id)→inventory)
payments    (payment_id PK, order_id FK→orders UQ, amount, status, idempotency_key UQ, created_at)
audit_log   (log_id PK, event_type, entity, entity_id, details JSONB, created_at)
```

## 3.3 Constraints

| Constraint | Purpose |
|---|---|
| `CHECK (stock >= 0)`, `CHECK (stock <= initial_stock)` | Stock can never be negative or exceed what was released |
| `CHECK (retail_price > 0)`, `CHECK (quantity > 0)`, `CHECK (amount >= 0)` | Domain integrity |
| `CHECK (ends_at > starts_at)`, `CHECK (status IN …)` on drops, orders, payments | Valid lifecycle states |
| `UNIQUE (payments.order_id)` | One payment per order |
| `UNIQUE (payments.idempotency_key)` | A retried request can never charge twice |
| Composite FKs on order_items | A line item can only reference inventory belonging to its order's drop |

## 3.4 Normalization

All tables are in **third normal form** (and BCNF). In every table, each non-trivial functional dependency has a superkey as its determinant.

* **products:** `product_id → brand_id, sku, name, colorway, retail_price, release_date` and `sku → product_id`. Both determinants are candidate keys. Brand attributes live in `brands`, so there's no transitive dependency through `brand_id`.
* **inventory:** `(drop_id, size_id) → initial_stock, stock, version`. Size attributes (`us_size`) live in `sizes`.
* **orders:** we do **not** store an order total, because it's derivable from `order_items` and storing it would be redundant data that concurrent updates could make inconsistent.
* **order_items.unit_price** is not a copy of `drops.drop_price`. It records the price *paid at the moment of purchase*, which is a fact about the line item and still holds if the drop price later changes. This is the standard "historical snapshot" justification.
* **order_items.drop_id** looks redundant with `orders.drop_id`, but it's part of two composite foreign keys that make the database itself enforce that an item's inventory row belongs to the same drop as its order. Because `(order_id, drop_id)` is a candidate key of `orders` and the attribute is constrained to equal it, no update anomaly is possible.
* **audit_log** is intentionally polymorphic (`entity`, `entity_id`) with no FK. It's an append-only history that has to survive deletes of the entities it describes.

## 3.5 Views and Stored Procedures

| Object | Description |
|---|---|
| `v_live_drop_status` | Units released / sold / left and sell-through % per drop (the live dashboard) |
| `v_sales_summary` | Revenue by brand and product from paid orders |
| `v_inventory_integrity` | For each (drop, size): **units ordered** vs. **initial − stock**; reports `oversold` and `lost_updates`. This is the oracle for all experiments |
| `v_incomplete_orders` | Orders missing a line item or payment ("half-written"); the oracle for the crash test |
| `place_order(user, drop, size, qty, idem_key)` | Production purchase path (Fig. 1). Idempotency check, per-user lock and limit check, atomic conditional decrement, then order + item + payment + audit in one transaction |
| `restock(drop, size, qty)` | Adds units, re-opens a sold-out drop, audits |
| `cancel_order(order_id)` | Refunds and returns units to stock, locking inventory rows in `size_id` order to avoid deadlocks |
| `reset_drop(drop, stock)` | Test helper that re-arms a drop between experiment runs |

```sql
-- core of place_order(): check and act in ONE statement
UPDATE inventory i
   SET stock = i.stock - p_qty, version = i.version + 1
 WHERE i.drop_id = p_drop_id AND i.size_id = p_size_id
   AND i.stock >= p_qty;
IF NOT FOUND THEN RETURN QUERY SELECT 'sold_out', NULL; RETURN; END IF;
```
*Figure 1: the atomic conditional decrement inside `place_order()`.*

## 3.6 Dataset

`data/generate_data.py` produces deterministic data (seed 157) and bulk-loads it with `COPY` in about 7 seconds.

| Table | Rows |
|---|---|
| brands | 40 |
| products | 1,200 |
| sizes | 23 |
| users | 50,000 |
| drops | 2,000 |
| inventory | 20,136 |
| orders | 120,000 |
| order_items | 120,000 |
| payments | 120,000 |
| audit_log | 186,034 |
| **total** | **≈ 620,000** |

Drop popularity follows a Zipf-like distribution (weight ∝ 1/rank^0.6), so a few drops are very hot, just like real releases. 92% of orders are paid, 5% refunded and 3% cancelled. The generator respects each drop's per-user limit, and `initial_stock − stock` equals paid units for every inventory row, so the integrity view reports zero anomalies on the seed data.

# 4. System Architecture

```
 ┌───────────────────────── Python load tester (dropzone/) ─────────────────────────┐
 │  loadtest.py  ── N threads, one PostgreSQL connection each, released by a barrier │
 │      │            strategies.py: naive | RC | RR | SER | FOR UPDATE | optimistic  │
 │      │                           | atomic UPDATE | place_order()                  │
 │  anomalies.py (2-session scripts)   crash_test.py (SIGKILL + verify)              │
 │  index_bench.py (EXPLAIN ANALYZE)   botwar.py (live demo)   charts.py (matplotlib)│
 └──────────────────────────────┬───────────────────────────────────────────────────┘
                                │ libpq / psycopg2  (up to 2,000 connections)
 ┌──────────────────────────────▼───────────────────────────────────────────────────┐
 │ PostgreSQL 16 (Docker)   max_connections=2200, fsync=on, synchronous_commit=on   │
 │  schema dropzone: 10 tables · 4 views · place_order/restock/cancel_order         │
 │  MVCC heap + B+-tree indexes · row locks · SSI predicate locks · WAL             │
 └──────────────────────────────────────────────────────────────────────────────────┘
```

Each simulated buyer is a Python thread with its **own** database connection, opened before the experiment starts, so connection setup isn't timed. All buyers block on a `threading.Barrier` and are released at the same instant, which reproduces the "drop goes live" spike. psycopg2 releases Python's GIL during network I/O, so the threads really are concurrent at the database. After each run the tester queries `v_inventory_integrity` to measure ground truth, so correctness is judged by the database's own data, not by what the clients believe.

**Environment.** PostgreSQL 16.15 and Python 3.11 ran on the same Linux machine (4 vCPU, 15 GB RAM), with `shared_buffers=512MB`, `max_connections=2200` and all other settings at their defaults. Because the client and server share the CPU, absolute numbers are machine-specific; the *relative* behaviour of the strategies is the result.

# 5. Advanced Database Techniques and Methodology

## 5.1 The Eight Concurrency-Control Strategies

All strategies live in `dropzone/strategies.py`. "Write order" below means four statements: `INSERT orders`, `INSERT order_items`, `INSERT payments` and `INSERT audit_log`.

| # | Strategy | Transaction / isolation | Stock logic | On conflict |
|---|---|---|---|---|
| 1 | **Naive** | none (autocommit per statement) | `SELECT stock`; app computes `s-1`; `UPDATE SET stock = s-1`; write order | — |
| 2 | **Read Committed** | one transaction, READ COMMITTED | same read-modify-write as #1 | — |
| 3 | **Repeatable Read** | one transaction, REPEATABLE READ | same | retry on SQLSTATE 40001 (≤ 30×, jittered backoff) |
| 4 | **Serializable** | one transaction, SERIALIZABLE (SSI) | same | retry on 40001 |
| 5 | **Pessimistic** | READ COMMITTED | `SELECT … FOR UPDATE`; `UPDATE SET stock = stock-1` | waits on the row lock |
| 6 | **Optimistic** | READ COMMITTED | read `(stock, version)` and commit; `UPDATE … SET stock=stock-1, version=version+1 WHERE version = v` | 0 rows → retry (≤ 30×) |
| 7 | **Atomic conditional update** | READ COMMITTED | `UPDATE … SET stock=stock-1 WHERE stock > 0 RETURNING` | waits on the row lock, then re-checks the predicate |
| 8 | **Stored procedure** | single statement (autocommit) | `place_order()`: #7 server-side plus per-user lock, limit check and idempotency | as #7 |

Strategies 1–4 deliberately share the **same application logic**, so the only variable between them is the isolation level. Strategies 5–8 change the logic so that the check and the write are protected together.

**Why Read Committed is enough for #5 and #7.** In PostgreSQL, an `UPDATE` (or `SELECT … FOR UPDATE`) that finds its target row locked by a concurrent transaction waits. When that transaction commits, PostgreSQL re-fetches the *newest* row version and **re-evaluates the WHERE clause** against it (the "EvalPlanQual" recheck) before applying the update. A buyer who was waiting while the last pair sold therefore sees `stock > 0` become false and updates zero rows. The check and the write are a single atomic step, guarded by the row lock under strict two-phase locking.

## 5.2 Isolation-Anomaly Demonstrations

`dropzone/anomalies.py` runs six deterministic two-session interleavings under all three isolation levels, using DropZone tables:

1. **Dirty read:** T1 sets stock to 0 without committing; does T2 see 0?
2. **Non-repeatable read:** T1 reads stock, T2 sells one pair and commits, T1 reads again.
3. **Phantom read:** T1 counts a drop's orders, T2 inserts an order and commits, T1 counts again.
4. **Lost update:** T1 and T2 both read stock = 50; T1 writes 49 and commits; T2 writes 49.
5. **Write skew:** with a per-user limit of 1 pair, two sessions of the *same* user each check "orders so far = 0" and each insert an order. (This is the "bot double-tap.")
6. **Deadlock:** T1 locks size A then B; T2 locks size B then A.

## 5.3 Experiment 1: The Drop (correctness and latency)

* **Independent variables:** strategy (8) and simultaneous buyers N ∈ {100, 250, 500, 1000, 2000}.
* **Controlled:** stock = 50 pairs of one size, each buyer a distinct user buying 1 pair, all buyers released by one barrier, the same hardware, and a fresh `reset_drop()` before every run.
* **Dependent variables:** pairs sold, **oversold** (`units_ordered − initial_stock`), **lost updates** (`units_ordered − (initial − stock)`), aborts (serialization failures plus version conflicts plus deadlocks), buyers who gave up after 30 retries, **time to sell out**, and buyer latency p50/p95/p99.
* **Trials:** 3 per (strategy, N); we report the median.

## 5.4 Experiments 2 and 3: Sustained Throughput and Deadlocks

* **Throughput:** C ∈ {4, 8, 16, 32, 64, 128} clients loop on purchases for 5 seconds against a hot row with effectively unlimited stock (10 M). This isolates the cost of the concurrency control from the "sold out" short-circuit. We measure committed orders/s, aborts per committed order, and p50/p95 latency. There are 3 trials per point.
* **Deadlocks:** C ∈ {4, 8, 16, 32, 64} clients buy **2-item carts** (two random sizes out of 4). Each size's row is locked with an atomic `UPDATE`, either in **random order** or in **sorted (canonical) order**. `deadlock_timeout` is lowered to 50 ms for the test so detection doesn't dominate the 5-second window. We measure deadlocks and throughput.

## 5.5 Experiment 4: Crash Recovery

`dropzone/crash_test.py` starts 64 concurrent buyers on a drop with plenty of stock. After 2 seconds it sends **SIGKILL** to PostgreSQL (`docker compose kill -s SIGKILL`, or `kill -9 <postmaster>` locally), so there's no clean shutdown and no final checkpoint. It then restarts the server and lets WAL redo run. We compare two modes that issue **identical SQL** and differ only in transaction boundaries:

* **autocommit:** decrement, order, item and payment each commit separately. A 1 ms "app delay" between statements widens the window.
* **txn:** the whole purchase is one transaction via `place_order()`.

After recovery we check:

* **(a) Durability:** every order whose COMMIT was acknowledged to the client still exists.
* **(b) Atomicity:** `v_incomplete_orders` is empty.
* **(c) Consistency:** stock decrements equal units ordered, meaning there are no "ghost" decrements.

## 5.6 Experiment 5: Indexing and Query Plans

`dropzone/index_bench.py` runs five representative queries under three index configurations:

* **none:** PostgreSQL creates indexes only for PRIMARY KEY and UNIQUE, *not* for foreign keys.
* **B+-tree:** the indexes in `sql/04_indexes.sql` plus one on `orders.created_at`.
* **hash:** hash indexes on the equality columns.

Each query runs under `EXPLAIN (ANALYZE, BUFFERS)` for 25 random parameter values after a 3-query warm-up, and we report the median execution time and the plan shape. Because the per-user limit check inside `place_order()` depends on an index, we also measure `place_order()` throughput (32 clients, 5 s) under each configuration, which shows the write-side trade-off.

# 6. Implementation Notes

* **Integrity oracle.** Correctness is measured from the database's own data through `v_inventory_integrity`, not from what clients report. `oversold = units_ordered − initial_stock` (when positive) counts pairs promised beyond supply. `lost_updates = units_ordered − (initial_stock − stock)` counts sales the stock counter "forgot."
* **Retry policy.** Strategies that can abort (RR, Serializable, optimistic) retry up to 30 times with jittered exponential backoff capped at 20 ms. A buyer that exhausts its retries "gives up," which in a real shop means an error page.
* **Fair resets.** Before every run `reset_drop()` deletes the previous run's orders and re-arms the stock, and the tester runs `VACUUM` on the hot tables so each run starts without a long chain of dead row versions on the hot row. (We added the VACUUM after noticing that the third 2,000-buyer trial of the drop experiment ran slower across all strategies because of bloat. Medians are robust to this, and the later experiments include the fix.)
* **Reproducibility.** Data generation is seeded, every experiment is one command, and `scripts/run_all.sh` re-runs everything from scratch. Raw CSVs, all query plans and the crash-test JSON reports are committed in `results/`.

# 7. Experimental Results

## 7.1 Correctness: the drop (Experiment 1)

![Oversold pairs vs buyers](../results/charts/drop_oversold.png){width=4.2in}

*Table 1. 50-pair drop, median of 3 trials.*

| Strategy | Sold (N=500) | Oversold (500) | Oversold (1,000) | Oversold (2,000) | Lost updates (2,000) | Aborts (1,000) | Gave up (2,000) |
|---|---|---|---|---|---|---|---|
| Naive (no txn) | 500 | **450** | **950** | **1,950** | 1,997 | 0 | 0 |
| Read Committed | 500 | **450** | **950** | **1,950** | 1,999 | 0 | 0 |
| Repeatable Read | 50 | 0 | 0 | 0 | 0 | 25,825 | **1,960** |
| Serializable | 50 | 0 | 0 | 0 | 0 | 24,177 | **1,959** |
| FOR UPDATE | 50 | 0 | 0 | 0 | 0 | 0 | 0 |
| Optimistic (version) | 50 | 0 | 0 | 0 | 0 | 2,003 | 0 |
| Atomic UPDATE | 50 | 0 | 0 | 0 | 0 | 0 | 0 |
| place_order() | 50 | 0 | 0 | 0 | 0 | 0 | 0 |

**H1 is confirmed, and it's worse than we expected.** Naive and Read Committed don't oversell by a few pairs: **every single buyer** got an order. With 2,000 buyers, 2,000 orders were created for 50 pairs, while the stock counter still read 47–49 "left." Almost every decrement was a lost update: nearly all buyers read the same stock value and wrote back the same "value − 1." The `CHECK (stock >= 0)` constraint never fired, because the application only ever wrote legal values like 49. **Wrapping the code in a Read Committed transaction changed nothing**, because a SELECT at Read Committed takes no lock and the UPDATE writes an absolute value computed from a stale read.

None of the six other strategies ever sold **more than 50** in any of their 90 runs. FOR UPDATE, Optimistic, Atomic UPDATE and place_order() sold exactly 50 in all 60 of their runs. Repeatable Read and Serializable also sold exactly 50 up to 1,000 buyers, but at 2,000 buyers 5 of their 6 runs sold only 39 to 43 pairs, because buyers used up their 30 retries and gave up with stock still left (§7.3).

## 7.2 Isolation anomalies

*Table 2. Output of `dropzone/anomalies.py` (`results/anomalies.md`).*

| Scenario | Read Committed | Repeatable Read | Serializable |
|---|---|---|---|
| Dirty read | prevented | prevented | prevented |
| Non-repeatable read | **anomaly** (50 → 49) | prevented | prevented |
| Phantom read | **anomaly** (0 → 1 orders) | prevented | prevented |
| Lost update | **anomaly** (2 sales, stock −1) | prevented: T2 aborted, "could not serialize access due to concurrent update" | prevented: T2 aborted |
| Write skew (per-user limit 1) | **anomaly** (user holds 2 pairs) | **anomaly** (user holds 2 pairs) | prevented: "could not serialize access due to read/write dependencies among transactions" |
| Deadlock (A→B vs B→A) | deadlock detected, T1 aborted | deadlock detected | deadlock detected |

This matches PostgreSQL's documented behaviour. PostgreSQL never allows dirty reads, even when Read Uncommitted is requested. Its Repeatable Read is snapshot isolation, so it also prevents phantoms, which is stronger than the SQL standard requires. However, **Repeatable Read still permits write skew**: two sessions of one account each verify "0 pairs bought" against their own snapshot and both insert. Only Serializable's SSI detects the read-write dependency cycle. `place_order()` avoids needing Serializable by locking the user row (`FOR NO KEY UPDATE`) before the limit check, which turns the write skew into a direct write-write conflict that ordinary row locking resolves.

## 7.3 The cost of correctness: aborts and latency


![p95 latency vs buyers](../results/charts/drop_p95_latency.png){width=4.2in}

*Table 3. Time to sell 50 pairs and buyer latency (median of 3 trials).*

| Strategy | Sell-out (1,000) | p95 (500) | p95 (1,000) | p95 (2,000) |
|---|---|---|---|---|
| Repeatable Read | 8.9 s | 3.7 s | 8.9 s | 247 s (sold only 40) |
| Serializable | 7.8 s | 3.9 s | 8.0 s | 259 s (sold only 41) |
| Optimistic | 0.87 s | 0.66 s | 1.05 s | 269 s |
| FOR UPDATE | 0.37 s | 0.29 s | 0.53 s | 3.3 s |
| Atomic UPDATE | 0.42 s | 0.31 s | 0.56 s | 3.1 s |
| place_order() | 0.69 s | 0.49 s | 1.09 s | 8.4 s |

**H2 is confirmed.** Repeatable Read and Serializable never oversold, but they did it by aborting. To sell 50 pairs to 1,000 buyers they generated about **25,000 serialization failures**, roughly 500 aborted attempts per pair sold. Their p95 latency was **16× worse** than the atomic update's (8.9 s vs 0.56 s). At 2,000 buyers they collapsed: after 30 retries each, about 1,960 buyers gave up while **9–10 pairs were still unsold**. The shop turned customers away with stock on the shelf, a correctness-adjacent failure the textbook framing ("serializable is correct") hides. Under snapshot isolation, every transaction that read the hot row before the latest commit is doomed. With N concurrent buyers, each of the 50 commits forces up to N − 1 others to retry, so the total wasted work grows roughly linearly with N for a fixed-size drop (a log-log fit gives a slope of 1.05–1.11, Appendix A), and every one of those retries lands on the same hot row.

Optimistic locking sits in between. Its retries are cheap below 1,000 buyers (a version mismatch is detected by a 0-row UPDATE rather than an abort), but at 2,000 buyers the retry storm also dominates. Optimistic concurrency control is designed for **low** contention, and a drop is the opposite.

## 7.4 Throughput and scalability (Experiment 2)

![Sustained throughput](../results/charts/throughput_vs_clients.png){width=4.2in}

*Table 4. Committed orders per second, single hot row, median of 3 × 5 s runs.*

| Strategy | 4 clients | 16 | 32 | 64 | 128 | Aborts / order at 128 |
|---|---|---|---|---|---|---|
| Naive *(incorrect)* | 1,186 | 1,368 | 775 | 579 | 430 | 0 (but ~3,700 lost updates per run) |
| Read Committed *(incorrect)* | 687 | 662 | 546 | 483 | 432 | 0 (but lost updates) |
| Repeatable Read | 710 | 589 | 389 | 134 | **55** | 69.3 |
| Serializable | 702 | 578 | 344 | 127 | **53** | 68.0 |
| FOR UPDATE | 646 | 624 | 543 | 477 | 399 | 0 |
| Optimistic | 601 | 542 | 381 | 276 | 211 | 12.4 |
| Atomic UPDATE | 719 | 625 | 564 | 491 | 458 | 0 |
| **place_order()** | **1,468** | **1,288** | **1,125** | **925** | **654** | 0 |

When contention is sustained, the picture sharpens:

* **Serializable and Repeatable Read lose 92% of their throughput** going from 4 to 128 clients (702 → 53 orders/s), spending about 68 aborted attempts on every committed order.
* **FOR UPDATE and the atomic UPDATE degrade gracefully** (−38% and −36%). Waiting in the row-lock queue is far cheaper than doing work and throwing it away.
* **The stored procedure is the fastest correct strategy at every concurrency level**, about 2× the client-side atomic UPDATE (1,125 vs 564 orders/s at 32 clients). It holds the hot-row lock for **one** network round trip instead of five (UPDATE, three INSERTs, COMMIT). Under strict 2PL the lock is held until commit, so lock hold time, not CPU, is the bottleneck on a hot row. *(In the drop experiment, the procedure was slower than the client-side atomic UPDATE. There, each of the N buyers calls it exactly once on a brand-new connection, so it pays PL/pgSQL's per-session plan compilation plus its extra idempotency and limit checks. With connection reuse, as in any real application server, it wins clearly.)*
* The naive approach is "fast" only because it skips work that correctness requires. At 4–16 clients it posts the highest numbers while silently losing thousands of updates per run.

**H3 is confirmed.** Pessimistic locking and the atomic conditional update are correct with zero aborts and the best client-side throughput. Moving the atomic update into a stored procedure doubles throughput again.

## 7.5 Deadlocks (Experiment 3)

![Deadlocks](../results/charts/deadlocks.png){width=4.2in}

*Table 5. 2-item carts over 4 sizes (median of 3 × 5 s runs).*

| Clients | Random order: deadlocks | Random order: orders/s | Sorted order: deadlocks | Sorted order: orders/s |
|---|---|---|---|---|
| 4 | 106 | 93 | **0** | 740 |
| 8 | 149 | 33 | **0** | 716 |
| 16 | 188 | 12 | **0** | 695 |
| 32 | 295 | 5.6 | **0** | 611 |
| 64 | 1,113 | 1.9 | **0** | 525 |

The single-row drop can't deadlock, because a one-resource wait-for graph has no cycles. As soon as a transaction locks two rows, though, random acquisition order produces deadlocks constantly. Even at 4 clients, about 20 per second occur, and each one costs a `deadlock_timeout` wait (50 ms in this test, 1 s by default) plus a rollback and retry. Throughput drops from 740 to 93 orders/s at 4 clients and to **under 2 orders/s** at 64. **Sorting lock acquisition by `size_id` eliminated every deadlock** and kept throughput 8–275× higher. That's the classic resource-ordering rule from deadlock prevention, and `cancel_order()` uses it too.

## 7.6 Crash recovery (Experiment 4)

*Table 6. SIGKILL after 2 s, 64 concurrent buyers, fsync=on, synchronous_commit=on.*

| Check | autocommit (statement-level) | txn (one transaction per purchase) |
|---|---|---|
| Orders acknowledged to clients before the crash | 1,828 | 1,534 |
| **Acknowledged but missing after recovery** (durability) | **0** | **0** |
| **Half-written orders** (no item or payment; atomicity) | **6** ✗ | **0** ✓ |
| Stock decrements vs units ordered | 1,839 vs 1,834 | 1,534 vs 1,534 |
| **Ghost decrements** (stock taken, no order; consistency) | **5** ✗ | **0** ✓ |
| Committed but never acknowledged | 9 | 0 |
| WAL redo | 0/5A78CC20 → 0/5B03EC60 (≈ 8.6 MB, 0.03 s) | 0/5B03ED00 → 0/5B86C3D8 (≈ 8.2 MB, 0.01 s) |

PostgreSQL's log after restart (txn run):

```
LOG:  database system was not properly shut down; automatic recovery in progress
LOG:  redo starts at 0/5B03ED00
LOG:  redo done at 0/5B86C3D8 system usage: CPU: user: 0.01 s, system: 0.00 s, elapsed: 0.01 s
LOG:  checkpoint starting: end-of-recovery immediate wait
```

**H4 is confirmed.** In both modes PostgreSQL's WAL kept every acknowledged commit: COMMIT doesn't return until the commit record is fsynced, and redo replays everything after the last checkpoint. But durability is a per-transaction guarantee. In autocommit mode each statement is its own transaction, so the crash left 5 pairs removed from stock with no order (lost revenue) and 6 orders without a line item or payment (a customer told "success" with nothing to ship or nothing charged). With the purchase in one transaction, recovery left **zero** inconsistencies. Uncommitted transactions are simply invisible after restart, because MVCC treats a transaction with no commit record as aborted, so PostgreSQL needs no undo pass.

The "committed but never acknowledged" orders (9 in autocommit mode) show why `payments.idempotency_key` exists. When a client sees a dropped connection, it can't know whether its purchase committed. Retrying with the same key either returns the existing order or is rejected by the UNIQUE constraint, so the customer is never charged twice.

## 7.7 Indexing and query plans (Experiment 5)

![Query times by index type](../results/charts/index_query_times.png){width=4.2in}

*Table 7. Median EXPLAIN ANALYZE execution time (25 parameter values).*

| Query | No secondary index | B+-tree | Hash | Speed-up (B+-tree) |
|---|---|---|---|---|
| Q1 order history for a user | 4.07 ms, Seq Scan on orders | 0.034 ms, Bitmap Index Scan | 0.063 ms | 120× |
| Q2 per-user limit check (inside place_order) | 7.66 ms, Seq Scan | **0.009 ms**, Index Scan | 0.030 ms | **850×** |
| Q3 units sold per size for a drop | 4.12 ms, Seq Scan on order_items | 0.174 ms | 0.262 ms | 24× |
| Q4 audit trail for an order | 8.74 ms, Parallel Seq Scan (186k rows) | 0.011 ms, Index Scan | 0.018 ms | 790× |
| Q5 orders in a 6-hour window (range) | 6.71 ms, Seq Scan | 0.270 ms, Bitmap Index Scan | **7.17 ms, Seq Scan** | 25× |
| **place_order() throughput, 32 clients** | **317 orders/s** | **1,074 orders/s** | 1,068 orders/s | **3.4×** |

Without an index, every query reads the whole table. PostgreSQL indexes primary and unique keys automatically but **not foreign keys**, so `orders.user_id` and `audit_log.entity_id` are unindexed until we add them. A B+-tree index turns those scans into O(log n) descents: about 3 levels for 120k rows, touching a handful of pages instead of about 900. Speed-ups range from 24× to 850×.

The most important result is on the **write path**. `place_order()` runs the limit check (Q2) inside the purchase transaction *while holding the user lock*. Without the index, that check scans 120k orders, which stretches each transaction and cut throughput from 1,074 to 317 orders/s. Indexing therefore isn't only a read optimization; on a contended system, it shortens lock hold times.

**B+-tree vs hash.** Hash indexes also eliminated the sequential scans for equality look-ups, but in every case they were slower than the B+-tree (PostgreSQL's planner used them through Bitmap scans), and they **can't serve range predicates**: Q5 fell back to a sequential scan. Hash indexes were also larger on disk (4.2 MB vs 2.8 MB for `orders.user_id`). For this workload the B+-tree is strictly better, which matches PostgreSQL's own advice.

Full plans for every query and configuration are in `results/plans/` (e.g. `Q2_limit_check__none.txt` shows a Seq Scan reading 927 pages and removing 120,000 rows; with the B+-tree the same query reads 3 pages).

# 8. Performance Evaluation Summary

| Strategy | Correct? | Aborts | Throughput under contention | Tail latency | Verdict |
|---|---|---|---|---|---|
| Naive | ✗ oversells every extra buyer | none | high (meaningless) | — | never |
| Read Committed (read-modify-write) | ✗ same | none | medium | medium | never |
| Repeatable Read | ✓ (write skew possible) | extreme | collapses (−92%) | worst | no |
| Serializable | ✓ | extreme | collapses (−92%) | worst | only for complex invariants, low contention |
| Optimistic (version) | ✓ | high | poor | poor at scale | low-contention data only |
| FOR UPDATE | ✓ | none | good | good | when app logic must inspect the row |
| Atomic conditional UPDATE | ✓ | none | good | best (client side) | **default choice** |
| place_order() stored procedure | ✓ (+ limit, idempotency) | none | **best (≈ 2×)** | **best** | **production choice** |

**Threats to validity.** The client and server shared one 4-core machine, so at 2,000 buyers there were about 2,000 PostgreSQL backends competing for 4 cores, and absolute times at that scale are inflated and noisy (trial-to-trial spread up to about 3×). We report medians and draw conclusions only from relative orderings, which held in every trial. Formal significance tests for every hypothesis are in Appendix A, and the ethical issues and limits of this study are discussed in Appendix B. With no network between client and server, lock hold times were shorter than in a real deployment. Real network latency would *widen* the race window and make the naive strategies oversell even more readily, while also helping the stored procedure, which saves round trips.

# 9. Conclusions and Lessons Learned

1. **Put the check inside the write.** The bug wasn't the isolation level. It was splitting "is there stock?" and "take one" into two statements with application logic in between. `UPDATE … WHERE stock > 0` is correct even at Read Committed.
2. **Constraints check states, not histories.** `CHECK (stock >= 0)` can't catch a lost update, because each individual state is valid.
3. **Stronger isolation is a safety net you pay for in aborts.** Serializable is the right tool for complex invariants such as write skew, but on a hot row it wasted around 68 attempts per order and eventually turned buyers away with stock left.
4. **Waiting beats retrying under high contention.** Pessimistic locking queues buyers; optimistic and snapshot approaches make them redo work.
5. **Lock hold time is the currency.** Doing the whole purchase server-side in one round trip doubled throughput, and indexing the limit-check query tripled it.
6. **Always acquire locks in a canonical order.** A one-line `sorted()` removed every deadlock.
7. **Transactions make crashes boring.** WAL guarantees each committed transaction survives, so make the transaction the whole business operation.
8. **Engineering lessons:** measure with a database-side oracle (the integrity view), not client counters; vacuum between benchmark runs; and run multiple trials, because concurrency results are noisy.

# 10. Future Improvements

* **Admission control:** a queue (Redis or Kafka) or a "virtual waiting room" in front of the database, so it sees a steady stream instead of a thundering herd. We'd compare tail latency.
* **Sharded counters:** split the hot row into k sub-rows and decrement a random one, which divides lock contention by k at the cost of a more complex "sold out" check.
* **Connection pooling:** put PgBouncer in transaction mode in front of 2,000 clients. We expect much better 2,000-buyer numbers, since PostgreSQL backends are processes.
* **Advisory locks / `SKIP LOCKED`:** an alternative allocation pattern where each unit is a row and buyers claim one with `FOR UPDATE SKIP LOCKED`.
* **Replication:** serve the live-status view from a read replica and measure replication lag during a drop.
* **Point-in-time recovery:** WAL archiving plus PITR, extending the crash test to media failure.
* **Bot mitigation tables:** rate limits per user, device and IP, enforced inside `place_order()`.

# Appendix A: Statistical Tests

The tables in §7 report medians of 3 trials. To check that the differences are not trial-to-trial noise, we ran formal tests on the raw per-run results with `python -m dropzone.stats_tests`. It reads only the CSV and JSON files in `results/` and writes every test (43 in total) to `results/stats_tests.md` and `results/stats_tests.csv`. Below are the tests that matter for each hypothesis.

**How we chose the tests.** Each (strategy, load) cell has only 3 runs, and latency and abort counts are heavily right-skewed (a p95 can jump from 3 s to 250 s between load levels). Load also has a huge effect of its own, so pooling runs from 100 and 2,000 buyers as if they were replicates would be wrong. We therefore treated each (load level, trial) pair as a **block** and compared strategies *within* blocks:

* **Friedman test** (rank-based repeated-measures ANOVA) as the omnibus test for the drop experiment, with Kendall's W as the effect size.
* **Wilcoxon signed-rank** for paired follow-ups, with the matched-pairs rank-biserial r as the effect size.
* **Two-way ANOVA** (strategy × clients) on log10(throughput) for the sustained-throughput experiment, where the log scale makes the effects multiplicative. We checked residual normality (Shapiro-Wilk) and equal variances (Brown-Forsythe), and backed every pairwise t-test with a Wilcoxon test.
* **Fisher's exact test** for yes/no outcomes (did a run oversell, did it deadlock), with a Clopper-Pearson interval when the observed count is zero.
* For each family of pairwise comparisons we tested only the pairs that answer H1 to H4, not all 15 possible pairs, and adjusted the p-values with **Holm's method**. We use α = 0.05.

*Table A1. Key tests (full output in `results/stats_tests.md`).*

| Hyp. | Test | Result | p | Effect size |
|------|----------------------------------------|---------------------|--------------|--------------|
| H1 | Fisher exact: runs that oversold, read-then-write (naive, RC) vs the other 6 | 30/30 vs 0/90 | < 0.001 | risk difference 1.00 |
| H1 | Clopper-Pearson 95% CI, oversell rate of the 6 correct strategies | 0/90 runs | — | rate ≤ 4.0% |
| H1 | OLS: oversold = a + b·buyers (naive, RC) | b = 1.000, a = −50 | < 0.001 | R² = 1.000 |
| H2 | Friedman: p95 latency across the 6 correct strategies (15 blocks) | χ²(5) = 64.3 | < 0.001 | W = 0.86 |
| H2 | Wilcoxon: Serializable vs Atomic p95 | slower in 15/15 blocks, median 11.2× | < 0.001 (Holm) | r = 1.00 |
| H2 | Wilcoxon: Repeatable Read vs Atomic p95 | slower in 15/15, median 10.8× | < 0.001 (Holm) | r = 1.00 |
| H2 | Wilcoxon: Optimistic vs Atomic p95 | slower in 15/15, median 2.1× | < 0.001 (Holm) | r = 1.00 |
| H3 | Wilcoxon: FOR UPDATE vs Atomic p95 | slower in 8/15, median 1.03× | 0.599 (Holm) | r = 0.17 |
| H3 | Two-way ANOVA, log throughput: strategy | F(5, 72) = 1532 | < 0.001 | partial η² = 0.99 |
| H3 | Two-way ANOVA: strategy × clients interaction | F(25, 72) = 167 | < 0.001 | partial η² = 0.98 |
| H3 | Paired t on log ratio: place_order() / Atomic | 1.91× [1.78, 2.04] | < 0.001 (Holm) | Cohen's d = 4.8 |
| H3 | Paired t: Atomic / FOR UPDATE | 1.07× [1.04, 1.10] | < 0.001 (Holm) | Cohen's d = 1.3 |
| H3 | Paired t: Atomic / Serializable | 2.01× [1.34, 3.02] | 0.007 (Holm) | Cohen's d = 0.85 |
| H3 | Paired t: Serializable / Repeatable Read | 0.97× [0.93, 1.00] | 0.084 (Holm) | Cohen's d = −0.43 |
| — | Fisher exact: runs with a deadlock, random vs sorted lock order | 15/15 vs 0/15 | < 0.001 | risk difference 1.00 |
| — | Wilcoxon: orders/s, sorted vs random lock order | 50× (geometric mean) | < 0.001 | r = 1.00 |
| — | Friedman: query time, no index vs B+-tree vs hash (5 queries) | χ²(2) = 8.4 | 0.015 | W = 0.84 |
| H4 | Fisher exact: purchases left inconsistent after SIGKILL, autocommit vs one transaction | 11/1,839 vs 0/1,534 | 0.001 | txn rate ≤ 0.24% |

**Interpretation.**

*H1 (overselling).* The split between the two read-then-write strategies and the other six is total: every one of their 30 runs oversold and none of the other 90 did. The regression of oversold pairs on buyers has slope exactly 1 and intercept exactly −50, meaning every buyer beyond the 50th got an order. This is not noise, it is a deterministic bug. Since we saw zero oversells in 90 runs of the correct strategies, we can't prove their oversell rate is zero, but the Clopper-Pearson interval bounds it at 4% per run at most; the design argument in §7.1 (the check is inside the UPDATE) is what actually rules it out.

*H2 (cost of strong isolation).* The Friedman test shows the six correct strategies differ strongly in p95 latency (W = 0.86 means the blocks agree closely on the ranking). Serializable and Repeatable Read were slower than the atomic UPDATE in **all 15** blocks, by a median factor of about 11, with the largest effect size possible (r = 1.0). Serializable was also slightly but consistently slower than Repeatable Read in the drop (median 1.06×, p = 0.010), which fits SSI doing extra dependency tracking on top of snapshot isolation. However, the same pair was *not* significantly different in sustained throughput (p = 0.084, CI includes 1.0), so we treat them as practically equivalent on a single hot row. A log-log fit of total retries on buyers gave slopes of 1.05–1.11 (95% CI roughly 0.8–1.3) for both isolation levels, so wasted work grew about linearly with the number of buyers. Total retries are roughly "50 commits × N buyers," so a bigger drop would scale them further.

*H3 (locking and atomic UPDATE).* The two-way ANOVA confirms that strategy matters (partial η² = 0.99) and that **how much it matters depends on concurrency** (significant interaction): the strategies start close together at 4 clients and fan out as clients grow. The stored procedure's throughput advantage is the most precisely measured effect in the project, 1.91× the client-side atomic UPDATE with a 95% CI of [1.78, 2.04], so "about 2×" in §7.4 is supported. Atomic UPDATE beats FOR UPDATE on throughput by a small but reliable 7%, while their drop latencies were statistically indistinguishable (p = 0.60). For practical purposes, the two are tied, which matches §8. The ANOVA residuals were not perfectly normal (Shapiro-Wilk p < 0.001), but variances were equal (Brown-Forsythe p = 0.50) and the design is balanced, which is when the F-test is most robust. Every pairwise conclusion was the same under the rank-based Wilcoxon test.

*Deadlocks, indexing and recovery.* Random lock order deadlocked in 15 of 15 runs and sorted order in 0 of 15; sorting also raised throughput by a geometric-mean factor of 50. For indexing, the Friedman test shows the three configurations differ (p = 0.015), but with only 5 queries the smallest possible two-sided Wilcoxon p-value is 0.0625, so no pairwise index comparison can reach significance even though B+-tree beat no index on 5 of 5 queries (137× on average). We report this honestly as a sample-size limit of that experiment rather than a lack of effect. For crash recovery, 11 of 1,839 autocommit purchases were left half-written versus 0 of 1,534 in transaction mode (p = 0.001), but this is one crash per mode, so it shows the difference isn't a fluke of a few purchases, not that it would hold for every crash timing.

**Caveats.** Three trials per cell is small. Our p-values are near the floor that n = 15 or 18 paired blocks can produce, which means the tests confirm the *direction* of each effect but say little beyond that. The confidence intervals and effect sizes are the more informative numbers. All runs came from one machine, so the tests show the differences are reliable *on this setup*. They do not show the same magnitudes would appear on other hardware (Appendix B).

# Appendix B: Ethics, Bias and Limitations

**Correct is not the same as fair.** Our project treats a drop as "correct" when exactly 50 pairs are sold and nothing is half-written. That says nothing about *who* gets the 50 pairs. With FOR UPDATE, the atomic UPDATE and `place_order()`, waiting buyers queue for the row lock, and PostgreSQL grants it roughly in arrival order. So the winners are whoever reaches the database first, which in a real drop means scripts running on servers close to the retailer, not people tapping a phone on a slow connection. Our load tester releases every buyer at the same instant with a barrier and zero think time, which is exactly how a bot behaves. In other words, the scenario we optimized for is the bot's scenario. Making the database faster and more correct does not make the drop fairer. If anything, a fast correct system lets an automated buyer convert its speed advantage into pairs even more reliably. Under Serializable, Repeatable Read and optimistic locking the winner is closer to random (whoever happens to retry at the right moment), but at 2,000 buyers the two isolation levels also turned about 1,960 buyers away while 7 to 11 pairs were still unsold. That is a real harm to customers, even though no constraint was broken.

**What the database can and can't do about bots.** `place_order()` enforces a per-user limit and blocks the "double-tap" write skew (§7.2), but the limit is per *account*. Someone with 500 accounts still gets 500 pairs, and our synthetic users are all unverified, cheap accounts. Real fairness measures such as raffles instead of first-come-first-served, a virtual waiting room that randomizes queue position, account verification, and per-device or per-payment-card limits (§10) are product and policy decisions that sit in front of the database. Each one has its own trade-off. Verification and device fingerprinting reduce bots but also collect more personal data and can exclude people without a smartphone, a credit card, or a stable address. We think a responsible design would publish its rules (raffle vs first-come) so buyers know what they are competing in.

**Our own tooling is dual-use.** `loadtest.py` and `botwar.py` are, functionally, a bot that fires 2,000 synchronized purchase requests. We only ever ran them against our own local PostgreSQL instance. Pointing them at a real retailer would be abusive (and likely against its terms of service), and nothing in this repository should be used that way.

**Data and privacy.** All data is synthetic, generated with a fixed seed. Usernames are `user000001` and so on, and emails use the reserved `example.com` domain, so there is no real personal information anywhere in the project. A real deployment would store purchase histories, addresses and payment records, which are personal data, and the `audit_log` table we built for correctness would also be a detailed record of each customer's behavior. That would need access controls, a retention limit and, depending on jurisdiction, compliance with privacy law.

**Bias and limits in our measurements.**

* *Synthetic workload.* Every simulated buyer is identical: same code path, same quantity, no think time, no network latency, no abandoned carts. Real traffic mixes humans and bots, and real network delays widen the race window. We expect real latency to make the naive strategies oversell even more and to help the stored procedure (fewer round trips), but we did not measure this.
* *One machine.* Client and server shared 4 vCPUs. At 2,000 buyers there were about 2,000 PostgreSQL backend processes competing for 4 cores, so absolute times at the high end are inflated, and trial-to-trial spread reached about 3×. Our statistical tests (Appendix A) show the *orderings* are reliable on this setup. They cannot tell us that the magnitudes carry over to other hardware, a managed cloud database, or a connection-pooled deployment.
* *One database system.* Everything was measured on PostgreSQL 16. Its Repeatable Read is snapshot isolation, and its Serializable is SSI. In MySQL/InnoDB or SQL Server these levels are implemented differently (for example with gap locks or lock-based serializability), so the large cost of strong isolation we found may look different there.
* *Small samples.* Three trials per configuration, one crash per mode, and five benchmark queries. The indexing comparisons in particular cannot reach significance pair by pair (Appendix A).
* *Our own choices.* We chose the workload parameters (50 pairs, 100–2,000 buyers, 30 retries before a buyer gives up) and they influence the results. A larger retry budget would make Serializable sell out at 2,000 buyers but take even longer. Data generation uses a Zipf-like popularity distribution that we picked to look realistic, not one fitted to real sales data.
* *An earlier artifact.* Before we added `VACUUM` between runs, the third 2,000-buyer trial of the drop experiment was slower for every strategy because of dead row versions on the hot row (§6). We kept that data and use medians and rank-based tests, which limit its influence, but it is a known source of bias in that one load level.

**Generalizability.** The design lessons we are confident about are qualitative and match database theory: put the check inside the write, avoid aborting hot transactions, acquire locks in a canonical order, and make the transaction the whole business operation. The specific numbers (2× for the stored procedure, 11× p95 for Serializable) belong to this workload on this machine and should be treated as illustrations, not general constants.

# Appendix C: Reproduction and Team Contributions

Every number in this report can be regenerated with `docker compose up -d && bash scripts/run_all.sh` (see `README.md`). Hardware: 4 vCPU, 15 GB RAM, Linux, PostgreSQL 16.15, Python 3.13, psycopg2 2.9. Member responsibilities are in `docs/CONTRIBUTIONS.md`.
