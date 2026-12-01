"""
The concurrency-control strategies under test.

Every strategy implements the same business operation:
    "buy one pair of size S in drop D for user U"
which means: check stock, decrement stock, create order + line item +
payment + audit entry. They differ ONLY in how they protect the stock
counter from concurrent buyers.

Each strategy is a function  buy(conn, user_id, drop_id, size_id, stats) -> str
returning 'ok' | 'sold_out' | 'gave_up' | 'limit' and updating stats
(a dict of counters: retries, serialization_failures, deadlocks, conflicts).
"""
import random
import time
import uuid

import psycopg2
from psycopg2 import errors

from .db import ISOLATION

MAX_RETRIES = 30
THINK_MS = 0.0  # optional delay between read and write (simulates app work)


def _think():
    if THINK_MS:
        time.sleep(THINK_MS / 1000.0)


def _backoff(attempt):
    # jittered exponential backoff, capped at 20 ms
    time.sleep(random.uniform(0, min(0.020, 0.0005 * (2 ** attempt))))


def _write_order(cur, user_id, drop_id, size_ids, price=180.00):
    """Insert order, line item(s), payment and audit row (4+ round trips)."""
    cur.execute(
        "INSERT INTO orders (user_id, drop_id, status) VALUES (%s, %s, 'paid') RETURNING order_id",
        (user_id, drop_id),
    )
    order_id = cur.fetchone()[0]
    for sid in size_ids:
        cur.execute(
            "INSERT INTO order_items (order_id, drop_id, size_id, quantity, unit_price) "
            "VALUES (%s, %s, %s, 1, %s)",
            (order_id, drop_id, sid, price),
        )
    cur.execute(
        "INSERT INTO payments (order_id, amount, status, idempotency_key) "
        "VALUES (%s, %s, 'captured', %s)",
        (order_id, price * len(size_ids), str(uuid.uuid4())),
    )
    cur.execute(
        "INSERT INTO audit_log (event_type, entity, entity_id) VALUES ('order_placed', 'order', %s)",
        (order_id,),
    )
    return order_id


def _bump(stats, key, n=1):
    stats[key] = stats.get(key, 0) + n


# ---------------------------------------------------------------------------
# 1. NAIVE: autocommit, read-then-write, no transaction at all
# ---------------------------------------------------------------------------
def naive(conn, user_id, drop_id, size_id, stats):
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s", (drop_id, size_id))
    stock = cur.fetchone()[0]
    if stock <= 0:
        return "sold_out"
    _think()
    # write back the value we computed in the application -> lost updates
    cur.execute("UPDATE inventory SET stock=%s WHERE drop_id=%s AND size_id=%s",
                (stock - 1, drop_id, size_id))
    _write_order(cur, user_id, drop_id, [size_id])
    return "ok"


# ---------------------------------------------------------------------------
# 2-4. Same read-modify-write logic, wrapped in a transaction at a given
#      isolation level, retried on serialization failure / deadlock.
# ---------------------------------------------------------------------------
def _rmw_in_txn(level):
    def buy(conn, user_id, drop_id, size_id, stats):
        conn.autocommit = False
        conn.set_session(isolation_level=ISOLATION[level])
        for attempt in range(MAX_RETRIES + 1):
            try:
                cur = conn.cursor()
                cur.execute("SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s",
                            (drop_id, size_id))
                stock = cur.fetchone()[0]
                if stock <= 0:
                    conn.rollback()
                    return "sold_out"
                _think()
                cur.execute("UPDATE inventory SET stock=%s WHERE drop_id=%s AND size_id=%s",
                            (stock - 1, drop_id, size_id))
                _write_order(cur, user_id, drop_id, [size_id])
                conn.commit()
                return "ok"
            except errors.SerializationFailure:
                conn.rollback()
                _bump(stats, "serialization_failures")
            except errors.DeadlockDetected:
                conn.rollback()
                _bump(stats, "deadlocks")
            _bump(stats, "retries")
            _backoff(attempt)
        return "gave_up"
    buy.__name__ = level
    return buy


read_committed = _rmw_in_txn("read_committed")
repeatable_read = _rmw_in_txn("repeatable_read")
serializable = _rmw_in_txn("serializable")


# ---------------------------------------------------------------------------
# 5. PESSIMISTIC: SELECT ... FOR UPDATE (row lock held until commit)
# ---------------------------------------------------------------------------
def pessimistic(conn, user_id, drop_id, size_id, stats):
    conn.autocommit = False
    conn.set_session(isolation_level=ISOLATION["read_committed"])
    cur = conn.cursor()
    try:
        cur.execute("SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s FOR UPDATE",
                    (drop_id, size_id))
        stock = cur.fetchone()[0]
        if stock <= 0:
            conn.rollback()
            return "sold_out"
        _think()
        cur.execute("UPDATE inventory SET stock=stock-1 WHERE drop_id=%s AND size_id=%s",
                    (drop_id, size_id))
        _write_order(cur, user_id, drop_id, [size_id])
        conn.commit()
        return "ok"
    except errors.DeadlockDetected:
        conn.rollback()
        _bump(stats, "deadlocks")
        return "gave_up"


# ---------------------------------------------------------------------------
# 6. OPTIMISTIC: version column, compare-and-swap, retry on conflict
# ---------------------------------------------------------------------------
def optimistic(conn, user_id, drop_id, size_id, stats):
    conn.autocommit = False
    conn.set_session(isolation_level=ISOLATION["read_committed"])
    for attempt in range(MAX_RETRIES + 1):
        cur = conn.cursor()
        cur.execute("SELECT stock, version FROM inventory WHERE drop_id=%s AND size_id=%s",
                    (drop_id, size_id))
        stock, version = cur.fetchone()
        conn.commit()          # no locks held while the "user thinks"
        if stock <= 0:
            return "sold_out"
        _think()
        cur.execute(
            "UPDATE inventory SET stock=stock-1, version=version+1 "
            "WHERE drop_id=%s AND size_id=%s AND version=%s",
            (drop_id, size_id, version),
        )
        if cur.rowcount == 1:
            _write_order(cur, user_id, drop_id, [size_id])
            conn.commit()
            return "ok"
        conn.rollback()        # somebody else changed the row first
        _bump(stats, "conflicts")
        _bump(stats, "retries")
        _backoff(attempt)
    return "gave_up"


# ---------------------------------------------------------------------------
# 7. ATOMIC CONDITIONAL UPDATE: UPDATE ... WHERE stock > 0 RETURNING
# ---------------------------------------------------------------------------
def atomic(conn, user_id, drop_id, size_id, stats):
    conn.autocommit = False
    conn.set_session(isolation_level=ISOLATION["read_committed"])
    cur = conn.cursor()
    cur.execute(
        "UPDATE inventory SET stock=stock-1, version=version+1 "
        "WHERE drop_id=%s AND size_id=%s AND stock > 0 RETURNING stock",
        (drop_id, size_id),
    )
    if cur.fetchone() is None:
        conn.rollback()
        return "sold_out"
    _write_order(cur, user_id, drop_id, [size_id])
    conn.commit()
    return "ok"


# ---------------------------------------------------------------------------
# 8. STORED PROCEDURE: place_order() does #7 server-side in ONE round trip
# ---------------------------------------------------------------------------
def procedure(conn, user_id, drop_id, size_id, stats):
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT result FROM place_order(%s, %s, %s::smallint, 1::smallint, %s::uuid)",
                (user_id, drop_id, size_id, str(uuid.uuid4())))
    res = cur.fetchone()[0]
    return {"ok": "ok", "sold_out": "sold_out", "limit_reached": "limit"}.get(res, res)


STRATEGIES = {
    "naive": naive,
    "read_committed": read_committed,
    "repeatable_read": repeatable_read,
    "serializable": serializable,
    "pessimistic": pessimistic,
    "optimistic": optimistic,
    "atomic": atomic,
    "procedure": procedure,
}

LABELS = {
    "naive": "Naive (no txn)",
    "read_committed": "Read Committed",
    "repeatable_read": "Repeatable Read",
    "serializable": "Serializable",
    "pessimistic": "FOR UPDATE",
    "optimistic": "Optimistic (version)",
    "atomic": "Atomic UPDATE",
    "procedure": "place_order() proc",
}


# ---------------------------------------------------------------------------
# Multi-item carts (deadlock experiment): lock two sizes, either in random
# order (deadlock-prone) or in a global canonical order (deadlock-free).
# ---------------------------------------------------------------------------
def cart(ordered):
    def buy(conn, user_id, drop_id, size_ids, stats):
        conn.autocommit = False
        conn.set_session(isolation_level=ISOLATION["read_committed"])
        sids = sorted(size_ids) if ordered else random.sample(size_ids, len(size_ids))
        for attempt in range(MAX_RETRIES + 1):
            cur = conn.cursor()
            try:
                for sid in sids:
                    cur.execute(
                        "UPDATE inventory SET stock=stock-1 "
                        "WHERE drop_id=%s AND size_id=%s AND stock > 0 RETURNING stock",
                        (drop_id, sid),
                    )
                    if cur.fetchone() is None:
                        conn.rollback()
                        return "sold_out"
                    _think()
                _write_order(cur, user_id, drop_id, sids)
                conn.commit()
                return "ok"
            except errors.DeadlockDetected:
                conn.rollback()
                _bump(stats, "deadlocks")
                _bump(stats, "retries")
        return "gave_up"
    buy.__name__ = "cart_ordered" if ordered else "cart_unordered"
    return buy
