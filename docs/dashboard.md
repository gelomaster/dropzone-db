# DropZone dashboard

The Streamlit dashboard has two views. **Live drop** reads the benchmark drop
from PostgreSQL every 750 ms while auto-refresh is on. **Results explorer**
charts the five experiment CSVs in `results/`, lets you filter the data, and
downloads the filtered rows. The explorer works with PostgreSQL turned off.

## Start Streamlit

From the root of the full DropZone project, using Python 3.11 or newer:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dashboard.txt
python -m streamlit run dropzone/dashboard.py --server.address 127.0.0.1
```

Open <http://127.0.0.1:8501>. In the explorer, select an experiment, a metric,
and the series you want to compare. The drop, throughput, and deadlock charts
show the median across matching trials. The table retains the individual rows.

## Watch a live round

In a second terminal, from the same project root:

```bash
source .venv/bin/activate
docker compose up -d --wait
```

If this is a fresh **local demo database**, seed it once:

```bash
python data/generate_data.py --users 1000 --products 100 --drops 200 --orders 3000
```

The data generator recreates the DropZone schema. Skip this step if your demo
database is already initialized. If you use an alternate PostgreSQL instance,
set the same `DATABASE_URL` in both terminals before starting the app and
the bot demo.

With **Live drop** open and auto-refresh enabled, run:

```bash
python -m dropzone.botwar --versus --bots 100 --stock 50 --think-ms 25 --keep-results
```

The first round uses naive read-modify-write. The 25 ms delay between the
naive stock read and write makes the race easier to reproduce. Check the orders,
pairs oversold, and stock counter before pressing Enter in the terminal to start
the atomic round. Each round resets the benchmark drop, and `--keep-results`
leaves the final round on screen. Use this demo on a local test database.

**Orders written** counts visible order records. **Pairs ordered** comes from
their line items, and **Pairs left** comes from the inventory counter. The
counts can disagree in the naive round because concurrent buyers can overwrite
each other's stock updates. The dashboard samples PostgreSQL, so fast rounds
can finish between refreshes.
