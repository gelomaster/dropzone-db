-- =====================================================================
-- 05_demo_queries.sql  --  things to run by hand in psql during the demo
--   docker exec -it dropzone-db psql -U dropzone
-- =====================================================================
SET search_path TO dropzone, public;

-- ---------- row counts ----------
SELECT 'users' t, COUNT(*) FROM users UNION ALL
SELECT 'products', COUNT(*) FROM products UNION ALL
SELECT 'drops', COUNT(*) FROM drops UNION ALL
SELECT 'inventory', COUNT(*) FROM inventory UNION ALL
SELECT 'orders', COUNT(*) FROM orders UNION ALL
SELECT 'order_items', COUNT(*) FROM order_items UNION ALL
SELECT 'payments', COUNT(*) FROM payments UNION ALL
SELECT 'audit_log', COUNT(*) FROM audit_log;

-- ---------- views ----------
SELECT * FROM v_live_drop_status ORDER BY units_sold DESC LIMIT 10;
SELECT * FROM v_sales_summary ORDER BY revenue DESC LIMIT 10;
SELECT SUM(oversold) AS oversold, SUM(lost_updates) AS lost_updates FROM v_inventory_integrity;

-- ---------- stored procedures ----------
-- pick a drop with stock left
SELECT drop_id, size_id, stock FROM inventory WHERE stock > 0 LIMIT 1;
-- buy one pair (replace ids):  result = ok | sold_out | limit_reached | duplicate
SELECT * FROM place_order(123, 45, 13::smallint);
-- calling again with the same idempotency key never charges twice
SELECT * FROM place_order(123, 45, 13::smallint, 1::smallint, '11111111-1111-1111-1111-111111111111');
SELECT * FROM place_order(123, 45, 13::smallint, 1::smallint, '11111111-1111-1111-1111-111111111111');
CALL restock(45, 13::smallint, 10);

-- ---------- constraints doing their job ----------
-- stock can never go negative:
UPDATE inventory SET stock = -1 WHERE drop_id = 1 AND size_id = (SELECT MIN(size_id) FROM inventory WHERE drop_id = 1);
-- ERROR:  new row for relation "inventory" violates check constraint "inventory_stock_check"

-- =====================================================================
-- TWO-SESSION DEMOS: open two psql windows (A and B), run line by line
-- =====================================================================

-- ---- Lost update under READ COMMITTED ----
-- A: BEGIN; SELECT stock FROM inventory WHERE drop_id=45 AND size_id=13;      -- say 10
-- B: BEGIN; SELECT stock FROM inventory WHERE drop_id=45 AND size_id=13;      -- also 10
-- A: UPDATE inventory SET stock = 9 WHERE drop_id=45 AND size_id=13; COMMIT;
-- B: UPDATE inventory SET stock = 9 WHERE drop_id=45 AND size_id=13; COMMIT;  -- two sales, stock only -1

-- ---- Same thing under REPEATABLE READ ----
-- A: BEGIN ISOLATION LEVEL REPEATABLE READ; SELECT stock ...;
-- B: BEGIN ISOLATION LEVEL REPEATABLE READ; SELECT stock ...;
-- A: UPDATE ... SET stock = 9 ...; COMMIT;
-- B: UPDATE ... SET stock = 9 ...;
--    ERROR: could not serialize access due to concurrent update

-- ---- The fix: atomic conditional update (any isolation level) ----
-- A: BEGIN; UPDATE inventory SET stock = stock - 1 WHERE drop_id=45 AND size_id=13 AND stock > 0 RETURNING stock;
-- B: BEGIN; UPDATE inventory SET stock = stock - 1 WHERE drop_id=45 AND size_id=13 AND stock > 0 RETURNING stock;  -- blocks
-- A: COMMIT;          -- B wakes up, re-checks stock > 0 on the NEW row version, decrements correctly
-- B: COMMIT;

-- ---- Deadlock ----
-- A: BEGIN; UPDATE inventory SET stock = stock - 1 WHERE drop_id=45 AND size_id=13;
-- B: BEGIN; UPDATE inventory SET stock = stock - 1 WHERE drop_id=45 AND size_id=14;
-- A: UPDATE inventory SET stock = stock - 1 WHERE drop_id=45 AND size_id=14;   -- waits for B
-- B: UPDATE inventory SET stock = stock - 1 WHERE drop_id=45 AND size_id=13;   -- ERROR: deadlock detected

-- ---- Watching locks while that happens (third window) ----
SELECT pid, locktype, relation::regclass, mode, granted
FROM pg_locks WHERE relation = 'dropzone.inventory'::regclass;
SELECT pid, wait_event_type, wait_event, state, left(query, 60) FROM pg_stat_activity
WHERE datname = current_database() AND pid <> pg_backend_pid();

-- ---------- EXPLAIN ANALYZE ----------
EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM orders WHERE user_id = 1001;
DROP INDEX IF EXISTS idx_orders_user_drop;
EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM orders WHERE user_id = 1001;   -- now a Seq Scan
CREATE INDEX idx_orders_user_drop ON orders (user_id, drop_id);
