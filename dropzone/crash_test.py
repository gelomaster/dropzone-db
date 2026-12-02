#!/usr/bin/env python3
"""
Crash-recovery test: kill PostgreSQL with SIGKILL in the middle of a drop,
restart it, and verify what WAL recovery left behind.

Two modes, identical SQL, different transaction boundaries:

  txn         every purchase is ONE transaction (place_order() function)
  autocommit  the same statements, but each one commits on its own
              (decrement stock / insert order / insert item / insert payment)

Checks after restart:
  1. Durability  - every order the client saw COMMIT for is still there
  2. Atomicity   - no order without its line item or payment
  3. Consistency - units ordered == initial_stock - stock (no "ghost" decrements)

Usage (docker compose, the default):
    python -m dropzone.crash_test --mode txn
    python -m dropzone.crash_test --mode autocommit

Usage (local PostgreSQL install):
    python -m dropzone.crash_test --mode txn \
        --kill-cmd  "kill -9 $(head -1 /path/to/data/postmaster.pid)" \
        --start-cmd "pg_ctl -D /path/to/data -l /path/to/log start" \
        --log-cmd   "tail -n 30 /path/to/log"
"""
import argparse
import json
import subprocess
import threading
import time
import uuid
from datetime import datetime

from .db import RESULTS_DIR, connect
from .loadtest import BENCH_SKU, ensure_bench_drop, max_user, reset


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def buyer_loop(mode, drop_id, size_id, user_ids, acked, attempted, think_ms, stop):
    try:
        conn = connect(autocommit=True, application_name="crash-buyer")
    except Exception:
        return
    cur = conn.cursor()
    for uid in user_ids:
        if stop.is_set():
            break
        key = str(uuid.uuid4())
        attempted.append(key)
        try:
            if mode == "txn":
                cur.execute("SELECT result, order_id FROM place_order(%s,%s,%s::smallint,1::smallint,%s::uuid)",
                            (uid, drop_id, size_id, key))
                res, oid = cur.fetchone()
                if res == "ok":
                    acked.append(oid)      # COMMIT acknowledged by the server
                elif res == "sold_out":
                    break
            else:
                cur.execute("UPDATE inventory SET stock=stock-1 WHERE drop_id=%s AND size_id=%s AND stock>0 "
                            "RETURNING stock", (drop_id, size_id))
                if cur.fetchone() is None:
                    break
                time.sleep(think_ms / 1000)
                cur.execute("INSERT INTO orders (user_id, drop_id, status) VALUES (%s,%s,'paid') RETURNING order_id",
                            (uid, drop_id))
                oid = cur.fetchone()[0]
                time.sleep(think_ms / 1000)
                cur.execute("INSERT INTO order_items (order_id, drop_id, size_id, quantity, unit_price) "
                            "VALUES (%s,%s,%s,1,180)", (oid, drop_id, size_id))
                time.sleep(think_ms / 1000)
                cur.execute("INSERT INTO payments (order_id, amount, status, idempotency_key) "
                            "VALUES (%s,180,'captured',%s)", (oid, key))
                acked.append(oid)
        except Exception:
            break   # server died
    try:
        conn.close()
    except Exception:
        pass


def wait_ready(timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            c = connect(autocommit=True)
            c.close()
            return time.time() - t0
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("database did not come back")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["txn", "autocommit"], default="txn")
    ap.add_argument("--buyers", type=int, default=64, help="concurrent client connections")
    ap.add_argument("--stock", type=int, default=100_000)
    ap.add_argument("--kill-after", type=float, default=2.0, help="seconds into the drop")
    ap.add_argument("--think-ms", type=float, default=1.0,
                    help="delay between statements in autocommit mode (widens the crash window)")
    ap.add_argument("--kill-cmd", default="docker compose kill -s SIGKILL db")
    ap.add_argument("--start-cmd", default="docker compose start db")
    ap.add_argument("--log-cmd", default="docker compose logs --tail 25 db")
    args = ap.parse_args()

    drop_id, sizes = ensure_bench_drop(BENCH_SKU, 1)
    reset(drop_id, args.stock)

    c = connect(autocommit=True)
    cur = c.cursor()
    cur.execute("SHOW fsync"); fsync = cur.fetchone()[0]
    cur.execute("SHOW synchronous_commit"); sync = cur.fetchone()[0]
    cur.execute("SELECT pg_current_wal_lsn()"); lsn_before = cur.fetchone()[0]
    c.close()

    acked, attempted = [], []
    stop = threading.Event()
    per = max_user() // args.buyers
    threads = [threading.Thread(target=buyer_loop,
                                args=(args.mode, drop_id, sizes[0],
                                      range(1 + i * per, 1 + (i + 1) * per),
                                      acked, attempted, args.think_ms, stop), daemon=True)
               for i in range(args.buyers)]
    print(f"[{args.mode}] {args.buyers} buyers hammering drop {drop_id}; "
          f"fsync={fsync} synchronous_commit={sync}; WAL LSN before = {lsn_before}")
    for t in threads:
        t.start()
    time.sleep(args.kill_after)
    acked_at_kill = len(acked)
    print(f"!! SIGKILL to PostgreSQL after {args.kill_after}s ({acked_at_kill} orders acknowledged so far)")
    r = sh(args.kill_cmd)
    if r.returncode != 0:
        print("kill command failed:", r.stderr)
    stop.set()
    for t in threads:
        t.join(timeout=10)
    time.sleep(1)

    print("restarting PostgreSQL ...")
    t_restart = time.time()
    for attempt in range(10):          # old processes may take a moment to exit
        sh(args.start_cmd)
        try:
            wait_ready(timeout=10)
            break
        except RuntimeError:
            continue
    rec_s = time.time() - t_restart
    print(f"database accepting connections {rec_s:.1f}s after the restart command (includes retries)")
    log = sh(args.log_cmd).stdout if args.log_cmd else ""
    lines = log.splitlines()
    starts = [i for i, l in enumerate(lines) if "not properly shut down" in l]
    lines = lines[starts[-1]:] if starts else lines      # only the most recent recovery
    recovery_lines = [l for l in lines
                      if any(k in l for k in ("redo", "recovery", "not properly shut down", "ready to accept"))]
    for l in recovery_lines:
        print("   LOG:", l.strip()[-160:])

    c = connect(autocommit=True)
    cur = c.cursor()
    acked_set = set(acked)
    cur.execute("SELECT order_id FROM orders WHERE drop_id=%s", (drop_id,))
    present = {r[0] for r in cur.fetchall()}
    missing = acked_set - present
    cur.execute("SELECT COUNT(*) FROM v_incomplete_orders WHERE drop_id=%s", (drop_id,))
    incomplete = cur.fetchone()[0]
    cur.execute("SELECT initial_stock, stock, units_ordered, lost_updates FROM v_inventory_integrity WHERE drop_id=%s",
                (drop_id,))
    init, stock, ordered, ghost = cur.fetchone()
    cur.execute("SELECT pg_current_wal_lsn()"); lsn_after = cur.fetchone()[0]
    c.close()

    decremented = init - stock
    report = dict(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        mode=args.mode, buyers=args.buyers, kill_after_s=args.kill_after,
        fsync=fsync, synchronous_commit=sync,
        acknowledged_orders=len(acked_set), orders_after_recovery=len(present),
        acknowledged_but_missing=len(missing),
        committed_but_unacknowledged=len(present - acked_set),
        incomplete_orders=incomplete,
        stock_decrements=int(decremented), units_ordered=int(ordered),
        ghost_decrements=int(decremented - ordered),
        recovery_seconds=round(rec_s, 2),
        wal_lsn_before=lsn_before, wal_lsn_after=lsn_after,
        recovery_log=recovery_lines,
    )
    print()
    print(f"  durability : {len(acked_set)} acknowledged, {len(missing)} missing after recovery"
          f"   -> {'PASS' if not missing else 'FAIL'}")
    print(f"  atomicity  : {incomplete} half-written orders (no item or no payment)"
          f"   -> {'PASS' if incomplete == 0 else 'FAIL'}")
    print(f"  consistency: stock decremented {decremented}, units ordered {ordered}, "
          f"ghost decrements {decremented - ordered}   -> {'PASS' if decremented == ordered else 'FAIL'}")
    print(f"  ({len(present - acked_set)} orders committed but the client never got the ack - "
          f"in-flight when the server died; harmless, idempotency key lets the client check)")
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"crash_{args.mode}.json"
    path.write_text(json.dumps(report, indent=2, default=str))
    print(f"\nsaved {path}")


if __name__ == "__main__":
    main()
