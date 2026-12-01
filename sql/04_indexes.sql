-- =====================================================================
-- 04_indexes.sql  --  secondary indexes
-- PostgreSQL creates B+-tree indexes automatically only for PRIMARY KEY
-- and UNIQUE constraints, NOT for foreign keys. These cover the hot
-- lookup paths. The indexing experiment (dropzone/index_bench.py) drops
-- and re-creates them to measure their effect with EXPLAIN ANALYZE.
-- =====================================================================
SET search_path TO dropzone, public;

-- "My orders" page and the per-user purchase-limit check in place_order
CREATE INDEX IF NOT EXISTS idx_orders_user_drop   ON orders (user_id, drop_id);
-- drop-level reporting (sales per drop, integrity view)
CREATE INDEX IF NOT EXISTS idx_orders_drop        ON orders (drop_id);
-- FK lookup from line items to inventory
CREATE INDEX IF NOT EXISTS idx_order_items_inv    ON order_items (drop_id, size_id);
-- audit trail lookups by entity
CREATE INDEX IF NOT EXISTS idx_audit_entity       ON audit_log (entity, entity_id);
-- catalogue browsing by brand
CREATE INDEX IF NOT EXISTS idx_products_brand     ON products (brand_id);
-- drops by product
CREATE INDEX IF NOT EXISTS idx_drops_product      ON drops (product_id);
