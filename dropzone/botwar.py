#!/usr/bin/env python3
"""
"Bot war" live demo for the presentation.

Releases a 50-pair drop to N bots at the same instant and draws a live
dashboard (stock counter vs. orders written) while they fight. Run it once
with the naive strategy (watch it oversell) and once with a correct one.

    python -m dropzone.botwar --strategy naive --bots 500
    python -m dropzone.botwar --strategy atomic --bots 500
    python -m dropzone.botwar --versus            # naive, then atomic, back to back
"""
import argparse
import random
import sys
import threading
import time

from . import strategies as S
from .db import connect
from .loadtest import BENCH_SKU, ensure_bench_drop, integrity, max_user, open_connections, reset

RED, GREEN, YEL, DIM, BOLD, RST = "\033[31m", "\033[32m", "\033[33m", "\033[2m", "\033[1m", "\033[0m"


def bar(n, total, width=50, color=GREEN):
    n = max(0, n)
    full = min(n, total) * width // max(total, 1)
    over = max(0, n - total) * width // max(total, 1)
    return f"{color}{'█' * full}{RST}{DIM}{'░' * (width - full)}{RST}" + (f"{RED}{'█' * min(over, 60)}{RST}" if over else "")


def battle(strategy, bots, stock, think_ms):
    drop_id, sizes = ensure_bench_drop(BENCH_SKU, 1)
    reset(drop_id, stock)
    S.THINK_MS = think_ms
    fn = S.STRATEGIES[strategy]
    print(f"\n{BOLD}DROP: DropZone Benchmark Runner 'Lab White' — {stock} pairs — {bots} bots — "
          f"strategy: {S.LABELS[strategy]}{RST}")
    print(f"{DIM}connecting bots...{RST}")
    conns = open_connections(bots)
    barrier = threading.Barrier(bots + 1)
    users = random.sample(range(1, max_user() + 1), bots)
    results = []

    def bot(i):
        barrier.wait()
        try:
            results.append(fn(conns[i], users[i], drop_id, sizes[0], {}))
        except Exception:
            results.append("error")

    threads = [threading.Thread(target=bot, args=(i,), daemon=True) for i in range(bots)]
    for t in threads:
        t.start()
    mon = connect(autocommit=True)
    cur = mon.cursor()
    for k in (3, 2, 1):
        print(f"\r  drop opens in {k}...", end="", flush=True)
        time.sleep(0.6)
    print("\r  🔥 DROP IS LIVE 🔥          ")
    barrier.wait()
    t0 = time.perf_counter()
    print("\n\n")
    while True:
        cur.execute("SELECT stock FROM inventory WHERE drop_id=%s", (drop_id,))
        left = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM orders WHERE drop_id=%s", (drop_id,))
        sold = cur.fetchone()[0]
        col = RED if sold > stock else GREEN
        sys.stdout.write("\033[3A")
        sys.stdout.write(f"\r  stock counter  {left:5d} left  {bar(stock - left, stock, color=YEL)}\033[K\n")
        sys.stdout.write(f"\r  orders written {sold:5d}       {bar(sold, stock, color=col)}\033[K\n")
        sys.stdout.write(f"\r  t = {time.perf_counter() - t0:5.2f}s   bots finished {len(results)}/{bots}\033[K\n")
        sys.stdout.flush()
        if len(results) >= bots:
            break
        time.sleep(0.05)
    for t in threads:
        t.join()
    chk = integrity(drop_id)
    mon.close()
    for c in conns:
        c.close()
    print()
    if chk["oversold"]:
        print(f"  {RED}{BOLD}OVERSOLD by {chk['oversold']} pairs!{RST}  {chk['units_ordered']} orders for {stock} pairs; "
              f"stock counter still says {chk['stock_left']} left ({chk['lost_updates']} lost updates).")
    else:
        print(f"  {GREEN}{BOLD}Sold exactly {chk['units_ordered']} / {stock}.{RST}  0 oversold, 0 lost updates, "
              f"{results.count('sold_out')} bots told 'sold out'.")
    return chk


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategy", choices=list(S.STRATEGIES), default="naive")
    ap.add_argument("--bots", type=int, default=500)
    ap.add_argument("--stock", type=int, default=50)
    ap.add_argument("--think-ms", type=float, default=2.0,
                    help="app work between reading and writing stock (makes the race visible on screen)")
    ap.add_argument("--versus", action="store_true", help="run naive then atomic")
    ap.add_argument("--keep-results", action="store_true",
                    help="leave the last round's orders and inventory visible in the dashboard")
    a = ap.parse_args()
    if a.versus:
        battle("naive", a.bots, a.stock, a.think_ms)
        input("\n  press Enter for round 2 (atomic conditional UPDATE) ...")
        battle("atomic", a.bots, a.stock, a.think_ms)
    else:
        battle(a.strategy, a.bots, a.stock, a.think_ms)
    if not a.keep_results:
        drop_id, _ = ensure_bench_drop(BENCH_SKU, 1)
        reset(drop_id, 0)


if __name__ == "__main__":
    main()
