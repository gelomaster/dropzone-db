# DropZone: Concurrency Control in a Limited-Release Sneaker Marketplace

**CS157B Advanced Database Systems Final Project.** Track: **Concurrency Control**. Secondary topics: transaction management, recovery, B+-tree and hash indexing with query plans, and performance benchmarking.

When a limited sneaker "drop" goes live, thousands of buyers and bots try to buy the same 50 pairs in the same second. If the database doesn't control that concurrency, the shop sells pairs it doesn't have, charges people twice, or stalls on deadlocks. DropZone is a PostgreSQL marketplace schema plus a Python load tester. The tester releases a drop to 100 to 2,000 simultaneous buyers and measures how eight concurrency-control strategies behave.

![Oversold pairs](results/charts/drop_oversold.png)

## Headline results

These were measured on PostgreSQL 16 with a 4-core machine, 3 trials per point, median shown. Full numbers are in [`results/`](results/) and the analysis is in [`docs/report.md`](docs/report.md).

| Strategy | Oversold (2,000 buyers, 50 pairs) | Aborts to sell 50 (1,000 buyers) | p95 latency (1,000 buyers) | Throughput, 32 clients (orders/s) |
|---|---|---|---|---|
| Naive (no transaction) | **1,950** | 0 | 2.3 s | 775 *(with ~3,700 lost updates)* |
| Read Committed (read-modify-write) | **1,950** | 0 | 5.0 s | 546 *(lost updates)* |
| Repeatable Read | 0 *(but 1,960 buyers gave up with 10 pairs unsold)* | 25,825 | 8.9 s | 389 |
| Serializable | 0 *(1,959 gave up, 9 unsold)* | 24,177 | 8.0 s | 344 |
| `SELECT … FOR UPDATE` | 0 | 0 | 0.53 s | 543 |
| Optimistic (version column) | 0 | 2,003 | 1.05 s | 381 |
| Atomic `UPDATE … WHERE stock > 0` | 0 | 0 | 0.56 s | 564 |
| `place_order()` stored procedure | 0 | 0 | 1.09 s | **1,125** |

* **Correctness:** naive and Read Committed read-modify-write gave *every* buyer a pair, so 2,000 orders went out for 50 pairs. `CHECK (stock >= 0)` never fired, because every individual value written was legal.
* **Cost of isolation:** Repeatable Read and Serializable are correct, but at 128 clients they waste about 68 aborted attempts per committed order and lose 92% of their throughput.
* **Deadlocks:** 2-item carts that lock rows in random order hit up to 1,113 deadlocks per 5 s run, and throughput falls to under 2 orders/s. Sorting the locks gives 0 deadlocks and 525 orders/s.
* **Crash recovery:** with SIGKILL mid-drop, autocommit left 6 half-written orders and 5 "ghost" stock decrements. One transaction per purchase left 0. No acknowledged order was lost in either mode (WAL).
* **Indexing:** the B+-tree index on `orders(user_id, drop_id)` makes the per-user limit check 850× faster (7.7 ms to 0.009 ms) and `place_order()` throughput 3.4× higher.


## Repository layout

```
sql/
  01_schema.sql          10 tables, PK/FK/UNIQUE/CHECK constraints (3NF)
  02_views.sql           v_live_drop_status, v_sales_summary, v_inventory_integrity, v_incomplete_orders
  03_procedures.sql      place_order(), restock, cancel_order, reset_drop
  04_indexes.sql         secondary B+-tree indexes
  05_demo_queries.sql    queries to run by hand in psql (views, procedures, two-session demos)
data/
  generate_data.py       deterministic synthetic data (50k users, 120k orders, ...)
  sample/                first 200 rows of every table as CSV
dropzone/
  strategies.py          the 8 concurrency-control strategies (the core of the project)
  loadtest.py            drop / throughput / deadlock experiments
  anomalies.py           two-session isolation-anomaly demos (dirty/non-repeatable/phantom/lost update/write skew/deadlock)
  crash_test.py          SIGKILL PostgreSQL mid-drop, verify WAL recovery
  index_bench.py         EXPLAIN ANALYZE: no index vs B+-tree vs hash
  botwar.py              live terminal demo for the presentation
  charts.py              CSV -> PNG charts
  stats_tests.py         statistical tests on the results CSVs (report Appendix A)
  dashboard.py           Streamlit dashboard: live drop monitor + results explorer
results/                 raw CSVs, query plans, charts (what the report cites)
docs/
  report.md / .docx / .pdf   technical report (rebuild: scripts/build_report.sh)
  dashboard.md           how to run the Streamlit dashboard
  CONTRIBUTIONS.md       contribution statement
  img/er_diagram.png     ER diagram
scripts/
  run_all.sh             reproduce every experiment + chart
  make_er_diagram.py
```

## Software requirements

* Docker Desktop (or any PostgreSQL 14+ server you can reach)
* Python 3.9+
* About 2 GB of free RAM for the 2,000-buyer runs

## Setup

```bash
git clone <this repo> && cd dropzone
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

docker compose up -d                                    # PostgreSQL 16 on localhost:5432
python data/generate_data.py --sample-dir data/sample   # schema + 500k rows in ~10 s
```

To use your own PostgreSQL instead of Docker, create a database and a superuser role, set `max_connections` to at least 2200 in `postgresql.conf` (or test with fewer buyers), and point the scripts at it:

```bash
export DATABASE_URL=postgresql://user:password@localhost:5432/dropzone
```

## Running the project

```bash
# 1. Live demo: watch the naive shop oversell, then the fixed one sell exactly 50
python -m dropzone.botwar --versus --bots 500

# 2. Isolation-level anomalies, step by step (prints a table, writes results/anomalies.md)
python -m dropzone.anomalies

# 3. Main experiment: N buyers vs a 50-pair drop, every strategy
python -m dropzone.loadtest drop --all --buyers 100 250 500 1000 2000 --trials 3

# 4. Sustained throughput as concurrency grows
python -m dropzone.loadtest throughput --all --clients 4 8 16 32 64 128 --seconds 5 --trials 3

# 5. Deadlocks: 2-item carts, random vs sorted lock order
python -m dropzone.loadtest deadlock --clients 4 8 16 32 64 --seconds 5 --trials 3

# 6. Indexing / EXPLAIN ANALYZE
python -m dropzone.index_bench

# 7. Crash recovery (kills the Docker container with SIGKILL, restarts it, checks WAL recovery)
python -m dropzone.crash_test --mode autocommit
python -m dropzone.crash_test --mode txn

# 8. Charts
python -m dropzone.charts

# 9. Statistical tests (writes results/stats_tests.md and results/stats_tests.csv)
python -m dropzone.stats_tests

# 10. Optional: interactive dashboard (see docs/dashboard.md)
pip install -r requirements-dashboard.txt
python -m streamlit run dropzone/dashboard.py
```

Or run everything with `bash scripts/run_all.sh`. It takes about 15 minutes.

You can also explore by hand with `docker exec -it dropzone-db psql -U dropzone` and the queries in `sql/05_demo_queries.sql`.

## The eight strategies

Every strategy performs the same business operation: check stock, decrement it, then write the order, line item, payment and audit row. They differ only in how they protect the stock counter.

| # | Strategy | How it works | Correct? |
|---|---|---|---|
| 1 | `naive` | autocommit; `SELECT stock`, then `UPDATE SET stock = <value computed in Python>` | no: lost updates |
| 2 | `read_committed` | same read-modify-write inside a READ COMMITTED transaction | no: lost updates |
| 3 | `repeatable_read` | same, REPEATABLE READ, retried on serialization failure | yes, with many aborts |
| 4 | `serializable` | same, SERIALIZABLE (SSI), retried | yes, with many aborts |
| 5 | `pessimistic` | `SELECT ... FOR UPDATE` row lock, then decrement | yes |
| 6 | `optimistic` | read `version`; `UPDATE ... WHERE version = v`; retry on 0 rows | yes, with retries |
| 7 | `atomic` | `UPDATE ... SET stock = stock - 1 WHERE stock > 0 RETURNING` | yes |
| 8 | `procedure` | `place_order()` does #7 server-side in one round trip, plus per-user limit and idempotency | yes |

## Team member responsibilities

| Member | Responsibilities |
|---|---|
| Angelo Abellan | Schema design and normalization, constraints, views, stored procedures, indexes and demo queries, data generator, DB connection layer, concurrency strategies, load tester, drop and throughput experiments, statistical tests, README, report (incl. stats and ethics appendices) |
| Noah Park | Bot-war live demo, isolation-anomaly and deadlock experiments, crash-recovery test, indexing / EXPLAIN ANALYZE benchmark, charts, ER diagram figure, report build, Streamlit dashboard |

See [`docs/CONTRIBUTIONS.md`](docs/CONTRIBUTIONS.md).

## Future enhancements

* **Queue-based admission:** put buyers in a Redis or Kafka queue so the database sees a steady stream instead of a thundering herd, and compare tail latency.
* **Inventory sharding:** split one hot row into k sub-counters (one per "bucket") to cut lock contention, then reconcile.
* **Connection pooling:** put PgBouncer in transaction mode in front of 2,000 clients and measure how it changes throughput.
* **Bot detection:** add per-IP or per-device rate limiting and CAPTCHA tables.
* **Distributed setup:** add a read replica for the browse traffic and test replication lag on the "live stock" view.
* **Point-in-time recovery:** add WAL archiving and PITR to the crash test.
