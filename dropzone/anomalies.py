#!/usr/bin/env python3
"""
Deterministic two-session demonstrations of isolation anomalies, using the
DropZone schema. Each scenario interleaves two transactions (T1, T2) step by
step and is run under READ COMMITTED, REPEATABLE READ and SERIALIZABLE.

Scenarios
  dirty_read           T2 reads T1's uncommitted stock change?
  non_repeatable_read  T1 reads stock twice while T2 commits a sale in between
  phantom_read         T1 counts orders twice while T2 inserts an order
  lost_update          both read stock=50, both write 49  (two pairs sold, one decrement)
  write_skew           same user, two sessions, each checks "bought < limit" then buys
  deadlock             T1 locks size A then B, T2 locks B then A

Run:  python -m dropzone.anomalies            (prints a table, saves results/anomalies.md)
"""
import threading
import time

from psycopg2 import errors

from .db import ISOLATION, RESULTS_DIR, connect
from .loadtest import ensure_bench_drop, reset

CART_SKU = "DZ-BENCH-CART"
LEVELS = ["read_committed", "repeatable_read", "serializable"]


def session(level):
    c = connect()
    c.set_session(isolation_level=ISOLATION[level], autocommit=False)
    return c


def q(conn, sql, args=()):
    cur = conn.cursor()
    cur.execute(sql, args)
    try:
        return cur.fetchone()
    except Exception:
        return None


def setup():
    drop_id, sizes = ensure_bench_drop(CART_SKU, 4)
    reset(drop_id, 50)
    c = connect(autocommit=True)
    c.cursor().execute("UPDATE drops SET max_per_user=1 WHERE drop_id=%s", (drop_id,))
    c.close()
    return drop_id, sizes


def finish(*conns):
    for c in conns:
        try:
            c.rollback()
        except Exception:
            pass
        c.close()


def restore(drop_id):
    c = connect(autocommit=True)
    c.cursor().execute("UPDATE drops SET max_per_user=32000 WHERE drop_id=%s", (drop_id,))
    c.close()
    reset(drop_id, 0)


# ---------------------------------------------------------------------------
def dirty_read(level, drop_id, sizes):
    s = sizes[0]
    t1, t2 = session(level), session(level)
    q(t1, "UPDATE inventory SET stock = 0 WHERE drop_id=%s AND size_id=%s", (drop_id, s))
    seen = q(t2, "SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s", (drop_id, s))[0]
    t1.rollback()
    finish(t1, t2)
    return ("ANOMALY" if seen == 0 else "prevented",
            f"T1 set stock=0 (uncommitted); T2 read {seen}")


def non_repeatable_read(level, drop_id, sizes):
    s = sizes[0]
    t1, t2 = session(level), session(level)
    a = q(t1, "SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s", (drop_id, s))[0]
    q(t2, "UPDATE inventory SET stock = stock - 1 WHERE drop_id=%s AND size_id=%s", (drop_id, s))
    t2.commit()
    b = q(t1, "SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s", (drop_id, s))[0]
    finish(t1, t2)
    return ("ANOMALY" if a != b else "prevented", f"T1 read {a}, T2 sold one & committed, T1 re-read {b}")


def phantom_read(level, drop_id, sizes):
    t1, t2 = session(level), session(level)
    a = q(t1, "SELECT COUNT(*) FROM orders WHERE drop_id=%s", (drop_id,))[0]
    q(t2, "INSERT INTO orders (user_id, drop_id, status) VALUES (1, %s, 'paid')", (drop_id,))
    t2.commit()
    b = q(t1, "SELECT COUNT(*) FROM orders WHERE drop_id=%s", (drop_id,))[0]
    finish(t1, t2)
    return ("ANOMALY" if a != b else "prevented", f"T1 counted {a} orders, T2 inserted one, T1 re-counted {b}")


def lost_update(level, drop_id, sizes):
    s = sizes[0]
    t1, t2 = session(level), session(level)
    a = q(t1, "SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s", (drop_id, s))[0]
    b = q(t2, "SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s", (drop_id, s))[0]
    q(t1, "UPDATE inventory SET stock=%s WHERE drop_id=%s AND size_id=%s", (a - 1, drop_id, s))
    t1.commit()
    outcome = None
    try:
        q(t2, "UPDATE inventory SET stock=%s WHERE drop_id=%s AND size_id=%s", (b - 1, drop_id, s))
        t2.commit()
    except errors.SerializationFailure as e:
        outcome = "T2 aborted: " + str(e).splitlines()[0]
    final = q(connect(autocommit=True), "SELECT stock FROM inventory WHERE drop_id=%s AND size_id=%s",
              (drop_id, s))[0]
    finish(t1, t2)
    if outcome:
        return "prevented", f"both read {a}; T1 wrote {a-1}; {outcome}"
    return ("ANOMALY" if final == a - 1 else "prevented",
            f"both read {a}, both sold a pair, final stock {final} (should be {a-2})")


def write_skew(level, drop_id, sizes):
    """Per-user limit = 1. Two sessions of the SAME user each check, then buy."""
    user = 4242
    t1, t2 = session(level), session(level)
    chk = ("SELECT COUNT(*) FROM orders WHERE user_id=%s AND drop_id=%s AND status IN ('pending','paid')")
    n1 = q(t1, chk, (user, drop_id))[0]
    n2 = q(t2, chk, (user, drop_id))[0]
    msg = None
    try:
        if n1 < 1:
            q(t1, "INSERT INTO orders (user_id, drop_id, status) VALUES (%s,%s,'paid')", (user, drop_id))
        if n2 < 1:
            q(t2, "INSERT INTO orders (user_id, drop_id, status) VALUES (%s,%s,'paid')", (user, drop_id))
        t1.commit()
        t2.commit()
    except errors.SerializationFailure as e:
        msg = "T2 aborted: " + str(e).splitlines()[0]
    finish(t1, t2)
    c = connect(autocommit=True)
    total = q(c, chk, (user, drop_id))[0]
    c.cursor().execute("DELETE FROM orders WHERE user_id=%s AND drop_id=%s", (user, drop_id))
    c.close()
    if msg:
        return "prevented", f"both saw 0 prior orders; {msg}; user holds {total} pair(s)"
    return ("ANOMALY" if total > 1 else "prevented",
            f"both saw 0 prior orders, both bought -> user holds {total} pairs (limit 1)")


def deadlock(level, drop_id, sizes):
    a, b = sizes[0], sizes[1]
    t1, t2 = session(level), session(level)
    upd = "UPDATE inventory SET stock=stock-1 WHERE drop_id=%s AND size_id=%s"
    q(t1, upd, (drop_id, a))
    q(t2, upd, (drop_id, b))
    errs = {}

    def run(conn, sid, name):
        try:
            q(conn, upd, (drop_id, sid))
            conn.commit()
        except (errors.DeadlockDetected, errors.SerializationFailure) as e:
            errs[name] = type(e).__name__
            conn.rollback()

    th1 = threading.Thread(target=run, args=(t1, b, "T1"))
    th2 = threading.Thread(target=run, args=(t2, a, "T2"))
    th1.start(); time.sleep(0.05); th2.start()
    th1.join(); th2.join()
    finish(t1, t2)
    if errs:
        who, what = next(iter(errs.items()))
        return "DEADLOCK", f"T1 locks A->B, T2 locks B->A; PostgreSQL aborted {who} ({what})"
    return "no deadlock", "both committed"


SCENARIOS = [dirty_read, non_repeatable_read, phantom_read, lost_update, write_skew, deadlock]


def main():
    drop_id, sizes = setup()
    lines = ["| Scenario | Isolation level | Result | What happened |", "|---|---|---|---|"]
    try:
        for sc in SCENARIOS:
            for lvl in LEVELS:
                reset(drop_id, 50)
                res, detail = sc(lvl, drop_id, sizes)
                print(f"{sc.__name__:20s} {lvl:16s} {res:10s} {detail}")
                lines.append(f"| {sc.__name__.replace('_', ' ')} | {lvl.replace('_', ' ').title()} | "
                             f"**{res}** | {detail} |")
    finally:
        restore(drop_id)
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / "anomalies.md").write_text("\n".join(lines) + "\n")
    print(f"\nsaved {RESULTS_DIR / 'anomalies.md'}")


if __name__ == "__main__":
    main()
