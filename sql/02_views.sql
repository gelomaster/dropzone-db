-- =====================================================================
-- 02_views.sql  --  reporting and integrity views
-- =====================================================================
SET search_path TO dropzone, public;

-- Live status of every drop: units released / sold / remaining.
CREATE OR REPLACE VIEW v_live_drop_status AS
SELECT d.drop_id,
       b.name                               AS brand,
       p.name                               AS product,
       p.colorway,
       d.drop_price,
       d.status,
       d.starts_at,
       SUM(i.initial_stock)                 AS units_released,
       SUM(i.initial_stock - i.stock)       AS units_sold,
       SUM(i.stock)                         AS units_left,
       ROUND(100.0 * SUM(i.initial_stock - i.stock)
             / NULLIF(SUM(i.initial_stock), 0), 1) AS sell_through_pct
FROM drops d
JOIN products p  ON p.product_id = d.product_id
JOIN brands   b  ON b.brand_id   = p.brand_id
JOIN inventory i ON i.drop_id    = d.drop_id
GROUP BY d.drop_id, b.name, p.name, p.colorway, d.drop_price, d.status, d.starts_at;

-- Revenue by brand / product from paid orders.
CREATE OR REPLACE VIEW v_sales_summary AS
SELECT b.name                          AS brand,
       p.product_id,
       p.name                          AS product,
       COUNT(DISTINCT o.order_id)      AS orders,
       SUM(oi.quantity)                AS units,
       SUM(oi.quantity * oi.unit_price) AS revenue
FROM orders o
JOIN order_items oi ON oi.order_id = o.order_id
JOIN drops d        ON d.drop_id   = o.drop_id
JOIN products p     ON p.product_id = d.product_id
JOIN brands b       ON b.brand_id  = p.brand_id
WHERE o.status = 'paid'
GROUP BY b.name, p.product_id, p.name;

-- Integrity check used by the load tester.
-- For every (drop, size):  units actually ordered  vs.  units the stock counter says were sold.
--   oversold     > 0  => more pairs promised to buyers than existed
--   lost_updates > 0  => stock counter decrements were overwritten (classic lost update)
CREATE OR REPLACE VIEW v_inventory_integrity AS
SELECT i.drop_id,
       i.size_id,
       i.initial_stock,
       i.stock,
       COALESCE(s.units_ordered, 0)                                   AS units_ordered,
       GREATEST(COALESCE(s.units_ordered, 0) - i.initial_stock, 0)    AS oversold,
       COALESCE(s.units_ordered, 0) - (i.initial_stock - i.stock)     AS lost_updates
FROM inventory i
LEFT JOIN (
    SELECT oi.drop_id, oi.size_id, SUM(oi.quantity) AS units_ordered
    FROM order_items oi
    JOIN orders o ON o.order_id = oi.order_id
    WHERE o.status IN ('pending','paid')
    GROUP BY oi.drop_id, oi.size_id
) s ON s.drop_id = i.drop_id AND s.size_id = i.size_id;

-- Orders that are "half written": no line item or no payment.
CREATE OR REPLACE VIEW v_incomplete_orders AS
SELECT o.order_id, o.user_id, o.drop_id, o.status,
       (SELECT COUNT(*) FROM order_items oi WHERE oi.order_id = o.order_id) AS items,
       (SELECT COUNT(*) FROM payments pm    WHERE pm.order_id = o.order_id) AS payments
FROM orders o
WHERE NOT EXISTS (SELECT 1 FROM order_items oi WHERE oi.order_id = o.order_id)
   OR NOT EXISTS (SELECT 1 FROM payments pm    WHERE pm.order_id = o.order_id);
