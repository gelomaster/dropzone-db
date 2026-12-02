"""Streamlit monitor for the bot demo and the saved DropZone experiments."""

from contextlib import closing
from datetime import datetime, timezone

import altair as alt
import pandas as pd
import psycopg2
from psycopg2.extras import RealDictCursor
import streamlit as st

from dropzone.db import DSN, RESULTS_DIR
from dropzone.loadtest import BENCH_SKU
from dropzone.strategies import LABELS


EXPERIMENTS = {
    "Drop correctness": ("drop_experiment.csv", "buyers", "strategy", "oversold"),
    "Sustained throughput": ("throughput_experiment.csv", "clients", "strategy", "orders_per_s"),
    "Deadlock comparison": ("deadlock_experiment.csv", "clients", "strategy", "deadlocks"),
    "Index query timings": ("index_experiment.csv", "query", "config", "median_ms"),
    "Index storage": ("index_sizes.csv", "config", "config", "bytes"),
}
SERIES_NAMES = {
    **LABELS,
    "cart_unordered": "Unordered locks",
    "cart_ordered": "Ordered locks",
    "none": "No secondary indexes",
    "btree": "B-tree indexes",
    "hash": "Hash indexes",
}
COLUMN_NAMES = {
    "buyers": "Simultaneous buyers",
    "clients": "Concurrent clients",
    "stock": "Starting pairs",
    "think_ms": "Simulated work (ms)",
    "strategy": "Strategy",
    "config": "Index configuration",
    "query": "Query",
    "oversold": "Pairs oversold",
    "orders_per_s": "Orders per second",
    "deadlocks": "Deadlocks",
    "lost_updates": "Lost updates",
    "stock_left": "Pairs left",
    "p50_ms": "p50 latency (ms)",
    "p95_ms": "p95 latency (ms)",
    "p99_ms": "p99 latency (ms)",
    "median_ms": "Median query time (ms)",
    "bytes": "Index storage (bytes)",
    "sellout_s": "Time to sell out (s)",
    "wall_s": "Trial time (s)",
    "seconds": "Run time (s)",
}

HERO = """
<style>
.dz-hero {
    background: linear-gradient(118deg, #14231d 15%, #213c2e 72%, #315341);
    border: 1px solid #39654b; border-radius: 18px;
    padding: clamp(22px, 4vw, 42px); color: #f4fbf6;
}
.dz-hero .dz-label {
    font: 650 .74rem ui-monospace, monospace;
    letter-spacing: .17em; color: #b9ef9c; text-transform: uppercase;
}
.dz-hero h1 {
    color: #f4fbf6; font-size: clamp(2.2rem, 6vw, 3.7rem);
    line-height: 1.1; margin: 0; padding: .28rem 0 .5rem; letter-spacing: -.055em;
}
.dz-hero p { color: #d7e8dd; margin: 0; max-width: 38rem; }
</style>
<header class="dz-hero">
  <div class="dz-label">CS157B · PostgreSQL concurrency lab</div>
  <h1>DropZone</h1>
  <p>Watch bots rush a limited sneaker drop and compare what happens under different concurrency strategies.</p>
</header>
"""


def column_name(name):
    return COLUMN_NAMES.get(name, name.replace("_", " ").capitalize())


def series_name(name):
    return SERIES_NAMES.get(name, name)


def read_live_drop():
    """Read all counters and the activity feed from one PostgreSQL snapshot."""
    with closing(psycopg2.connect(
        DSN, connect_timeout=2, options="-c statement_timeout=2500",
        application_name="dropzone-dashboard", cursor_factory=RealDictCursor,
    )) as conn:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
        with conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT v.drop_id, v.product, v.colorway, v.units_released, v.units_left
                FROM dropzone.v_live_drop_status v
                JOIN dropzone.drops d USING (drop_id)
                JOIN dropzone.products p USING (product_id)
                WHERE p.sku = %s
                ORDER BY v.drop_id DESC
                LIMIT 1
                """,
                (BENCH_SKU,),
            )
            drop = cur.fetchone()
            if drop is None:
                return None, []

            cur.execute(
                """
                SELECT COALESCE(SUM(units_ordered), 0) AS units_ordered,
                       COALESCE(SUM(oversold), 0) AS oversold,
                       COALESCE(SUM(lost_updates), 0) AS lost_updates
                FROM dropzone.v_inventory_integrity
                WHERE drop_id = %s
                """,
                (drop["drop_id"],),
            )
            drop.update(cur.fetchone())
            cur.execute(
                """
                SELECT COUNT(*) AS orders
                FROM dropzone.orders
                WHERE drop_id = %s
                """,
                (drop["drop_id"],),
            )
            drop.update(cur.fetchone())
            cur.execute(
                """
                SELECT order_id, status, created_at AT TIME ZONE 'UTC' AS created_utc
                FROM dropzone.orders
                WHERE drop_id = %s
                ORDER BY created_at DESC, order_id DESC
                LIMIT 12
                """,
                (drop["drop_id"],),
            )
            return drop, cur.fetchall()


def render_snapshot():
    try:
        drop, orders = read_live_drop()
    except (psycopg2.errors.UndefinedTable, psycopg2.errors.InvalidSchemaName):
        st.info("PostgreSQL is reachable. Initialize DropZone with the data generator first.")
        return
    except psycopg2.OperationalError:
        st.warning("Cannot reach PostgreSQL. Start Docker Compose or check DATABASE_URL. You can still use the Results explorer.")
        return
    except psycopg2.Error:
        st.warning("The live query failed. Check PostgreSQL permissions and the DropZone schema.")
        return

    if drop is None or (drop["units_released"] == 0 and drop["orders"] == 0):
        st.info("Waiting for a bot round. Start the demo in a second terminal while this page is open.")
        return

    left = int(drop["units_left"])
    released = int(drop["units_released"])
    ordered = int(drop["units_ordered"])
    oversold = int(drop["oversold"])
    lost = int(drop["lost_updates"])

    st.subheader(f"{drop['product']} · {drop['colorway']}")
    cards = st.columns(4)
    cards[0].metric("Pairs left", f"{left:,}", border=True)
    cards[1].metric("Orders written", f"{drop['orders']:,}", border=True)
    cards[2].metric("Pairs ordered", f"{ordered:,}", border=True)
    cards[3].metric("Pairs oversold", f"{oversold:,}", border=True)
    st.progress(left / released if released else 0.0, text=f"{left:,} of {released:,} released pairs left on the inventory counter")

    if oversold:
        st.error(f"Oversold by {oversold:,} pairs. Customers ordered {ordered:,} pairs from a release of {released:,}.")
    if lost:
        st.warning(f"Inventory mismatch of {lost:+,} pairs. Pairs ordered minus decrements recorded by the stock counter.")

    st.subheader("Recent orders")
    st.caption(f"Drop #{drop['drop_id']} · Snapshot at {datetime.now(timezone.utc):%H:%M:%S} UTC")
    if orders:
        recent = pd.DataFrame(orders).rename(columns={
            "order_id": "Order ID", "status": "Status", "created_utc": "Created (UTC)",
        })
        st.dataframe(recent, hide_index=True, width="stretch")
    else:
        st.caption("No orders yet for this round.")


def live_view():
    controls, refresh = st.columns([4, 1], vertical_alignment="center")
    with controls:
        auto = st.toggle("Auto-refresh", value=True)
    with refresh:
        st.button("Refresh now", width="stretch")

    with st.expander("Run the bot demo"):
        st.code("python -m dropzone.botwar --versus --bots 100 --stock 50 --think-ms 25 --keep-results", language="bash")
        st.caption("Run this from the repo root in another terminal. Round 1 uses the naive strategy. Press Enter in that terminal to start round 2 with the atomic strategy.")

    st.fragment(run_every=0.75 if auto else None)(render_snapshot)()


def render_chart(frame, x, group, metric, storage):
    fields = list(dict.fromkeys([x, group]))
    grouped = frame.groupby(fields, as_index=False, observed=True)[metric]
    summary = grouped.sum(min_count=1) if storage else grouped.median()
    summary = summary.dropna(subset=[metric])
    if summary.empty:
        st.info("There are no measured values for this metric in the selected rows.")
        return

    summary[group] = summary[group].map(series_name)
    numeric_x = pd.api.types.is_numeric_dtype(summary[x])
    x_type = "quantitative" if numeric_x else "nominal"
    x_values = sorted(summary[x].unique().tolist())
    axis = alt.Axis(labelAngle=0)
    if numeric_x:
        axis = alt.Axis(values=x_values) if len(x_values) <= 8 else alt.Axis(tickCount=6)
    y_title = column_name(metric)
    chart = alt.Chart(summary).encode(
        x=alt.X(x, type=x_type, title=column_name(x), axis=axis),
        y=alt.Y(metric, type="quantitative", title=y_title),
        color=alt.Color(group, type="nominal", title=column_name(group), legend=None if storage else alt.Legend(orient="bottom")),
        tooltip=[
            *[alt.Tooltip(field, title=column_name(field)) for field in fields],
            alt.Tooltip(metric, title=y_title, format=",.3~f"),
        ],
    ).properties(height=330)
    if numeric_x:
        chart = chart.mark_line(point=alt.OverlayMarkDef(filled=True, size=55))
    else:
        chart = chart.mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3)
        if x != group:
            chart = chart.encode(xOffset=alt.XOffset(group, type="nominal"))
    st.altair_chart(chart)
    if storage:
        st.caption("Bars sum the recorded size of the selected indexes for each configuration.")
    elif "trial" in frame.columns:
        st.caption("Each point is the median across matching recorded trials. The table below shows individual trials.")


def results_view():
    experiment = st.selectbox("Experiment", EXPERIMENTS)
    filename, x, group, default_metric = EXPERIMENTS[experiment]
    try:
        frame = pd.read_csv(RESULTS_DIR / filename)
    except FileNotFoundError:
        st.info(f"No results file found at results/{filename}. Copy it from the project archive or run the corresponding experiment.")
        return
    except (OSError, UnicodeError, pd.errors.ParserError, pd.errors.EmptyDataError):
        st.warning(f"Could not read results/{filename}. Check that it is a valid CSV.")
        return
    if frame.empty or not {x, group, default_metric}.issubset(frame.columns):
        st.warning(f"results/{filename} has no rows or is missing required columns.")
        return

    storage = experiment == "Index storage"
    metrics = [
        name for name in frame.select_dtypes("number").columns
        if name not in {x, "stock", "think_ms", "trial"}
    ]
    if default_metric not in metrics:
        st.warning(f"The {column_name(default_metric)} column in results/{filename} is not numeric.")
        return

    with st.container(border=True):
        a, b = st.columns([1, 2])
        with a:
            metric = st.selectbox(
                "Metric", metrics, index=metrics.index(default_metric),
                format_func=column_name, key=f"{filename}-metric",
            )
        with b:
            series = sorted(frame[group].dropna().unique())
            default_series = [name for name in ("naive", "atomic") if name in series]
            if experiment != "Drop correctness" or not default_series:
                default_series = series
            selected = st.multiselect(
                column_name(group), series, default=default_series,
                format_func=series_name, key=f"{filename}-series",
            )
        frame = frame[frame[group].isin(selected)]

        if experiment == "Index query timings":
            queries = sorted(frame[x].dropna().unique())
            query = st.selectbox("Query", ["All queries", *queries], key="index-query-filter")
            if query != "All queries":
                frame = frame[frame[x] == query]
        elif storage:
            indexes = sorted(frame["index"].dropna().unique()) if "index" in frame else []
            if indexes:
                index = st.selectbox("Index", ["All indexes", *indexes], key="index-storage-filter")
                if index != "All indexes":
                    frame = frame[frame["index"] == index]
        else:
            for field in ("stock", "think_ms"):
                if field in frame:
                    choices = sorted(frame[field].dropna().unique())
                    if len(choices) > 1:
                        value = st.selectbox(column_name(field), choices, key=f"{filename}-{field}")
                        frame = frame[frame[field] == value]

    if frame.empty:
        st.info("No trials match these filters.")
        return

    render_chart(frame, x, group, metric, storage)

    st.subheader("Recorded results")
    st.caption(f"{len(frame):,} rows · results/{filename}")
    st.dataframe(frame, hide_index=True, width="stretch")
    st.download_button(
        "Download filtered CSV", frame.to_csv(index=False).encode("utf-8"),
        filename, "text/csv",
    )


def main():
    st.set_page_config(page_title="DropZone", layout="wide")
    st.html(HERO)
    page = st.radio("Dashboard page", ["Live drop", "Results explorer"], horizontal=True, label_visibility="collapsed")
    if page == "Live drop":
        live_view()
    else:
        results_view()


if __name__ == "__main__":
    main()
