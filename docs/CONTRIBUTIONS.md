# Contribution Statement

_Team: Angelo Abellan, Noah Park_

| Area | Angelo | Noah |
|---|---|---|
| ER diagram, relational schema, normalization | Schema design and normalization (3NF) | ER diagram figure (`scripts/make_er_diagram.py`) |
| SQL implementation (tables, constraints, views, procedures) | Tables, constraints, views, `place_order` / `restock` procedures, indexes, demo queries | |
| Synthetic data generator | `data/generate_data.py` | |
| Concurrency strategies and load tester | Five strategies, DB connection layer, load tester; ran the drop and throughput experiments | Bot-war live demo (`dropzone/botwar.py`) |
| Isolation-anomaly and deadlock experiments | | `dropzone/anomalies.py`; deadlock and anomaly results |
| Crash-recovery experiment | | `dropzone/crash_test.py` (SIGKILL + WAL recovery) |
| Indexing / EXPLAIN ANALYZE experiment | | `dropzone/index_bench.py` and query plans |
| Charts and performance analysis | | `dropzone/charts.py` and all charts |
| Technical report | README, main report, study guide | Report build (`scripts/build_report.sh`), ER figure |
| Streamlit dashboard | | `dropzone/dashboard.py`, `requirements-dashboard.txt`, and `docs/dashboard.md`; implemented live-drop monitoring, results charts, filters, CSV downloads, and tested the dashboard with Docker PostgreSQL |
| Presentation and live demo | Shared | Shared |

**Angelo Abellan:** I designed and built the core database and the main concurrency experiment. This covers the normalized PostgreSQL schema with its keys and constraints, the views, the place_order and restock stored procedures, and the indexes and demo queries. I also wrote the synthetic data generator and the database connection layer, and implemented the five concurrency control strategies (no transaction, isolation levels, SELECT … FOR UPDATE, optimistic locking with a version column, and an atomic conditional update). I built the load tester that simulates hundreds to thousands of buyers hitting a drop at once, ran the drop and throughput experiments, and wrote the README, the main report and the study guide. I used AI assistance for code generation and drafting, as allowed in this course, and reviewed and tested all of it myself.

**[Noah Park]:** _I implemented a Streamlit dashboard for the DropZone project that provides both a live-drop monitoring view and a results explorer. The dashboard connects to PostgreSQL to display inventory levels, orders written, pairs ordered, oversold pairs, and recent orders during bot demonstrations. I also added interactive charts, filters, and CSV download functionality for the experiment results. Additionally, I updated botwar.py with the --keep-results option, added the dashboard dependencies and documentation, and tested the dashboard with Docker, PostgreSQL, the naive strategy, and the atomic strategy._

We also used an AI assistant (Claude) to help scaffold code and draft documentation, which our instructor permits. We reviewed, ran and verified all of the code and every result ourselves.
