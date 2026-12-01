-- =====================================================================
-- 03_procedures.sql  --  stored functions / procedures
-- =====================================================================
SET search_path TO dropzone, public;

-- ---------------------------------------------------------------------
-- place_order: the production-safe purchase path.
--
-- Runs as ONE transaction (the caller's), so the stock decrement, order,
-- line item, payment and audit row commit together or not at all.
--
-- Concurrency strategy: ATOMIC CONDITIONAL UPDATE
--     UPDATE inventory SET stock = stock - qty WHERE ... AND stock >= qty
-- The row lock taken by UPDATE serialises concurrent buyers on the hot row,
-- and because the WHERE clause is re-evaluated against the newest row
-- version after the lock is granted (EvalPlanQual in READ COMMITTED),
-- a buyer can never decrement below zero and never loses an update.
--
-- Per-user limit: we take a row lock on the user first so two concurrent
-- requests from the SAME account (a bot double-tapping) cannot both pass the
-- "already bought?" check (that would be write skew).
--
-- Returns (result, order_id):
--   ('ok', id) | ('sold_out', NULL) | ('limit_reached', NULL) | ('duplicate', id)
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION place_order(
    p_user_id          INT,
    p_drop_id          INT,
    p_size_id          SMALLINT,
    p_qty              SMALLINT DEFAULT 1,
    p_idempotency_key  UUID     DEFAULT gen_random_uuid()
) RETURNS TABLE (result TEXT, order_id BIGINT)
LANGUAGE plpgsql AS $$
DECLARE
    v_price     NUMERIC(10,2);
    v_limit     SMALLINT;
    v_bought    INT;
    v_order_id  BIGINT;
BEGIN
    -- 0. Idempotency: the client retried a request that already succeeded.
    SELECT pm.order_id INTO v_order_id
    FROM payments pm WHERE pm.idempotency_key = p_idempotency_key;
    IF FOUND THEN
        RETURN QUERY SELECT 'duplicate'::TEXT, v_order_id; RETURN;
    END IF;

    SELECT d.drop_price, d.max_per_user INTO v_price, v_limit
    FROM drops d WHERE d.drop_id = p_drop_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'drop % does not exist', p_drop_id;
    END IF;

    -- 1. Serialise requests from the same user (prevents write skew on the limit).
    PERFORM 1 FROM users u WHERE u.user_id = p_user_id FOR NO KEY UPDATE;

    SELECT COALESCE(SUM(oi.quantity), 0) INTO v_bought
    FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.user_id = p_user_id AND o.drop_id = p_drop_id
      AND o.status IN ('pending','paid');
    IF v_bought + p_qty > v_limit THEN
        RETURN QUERY SELECT 'limit_reached'::TEXT, NULL::BIGINT; RETURN;
    END IF;

    -- 2. Atomic conditional decrement: the heart of the concurrency control.
    UPDATE inventory i
       SET stock = i.stock - p_qty,
           version = i.version + 1
     WHERE i.drop_id = p_drop_id AND i.size_id = p_size_id
       AND i.stock >= p_qty;
    IF NOT FOUND THEN
        RETURN QUERY SELECT 'sold_out'::TEXT, NULL::BIGINT; RETURN;
    END IF;

    -- 3. Order + line item + payment + audit, all in the same transaction.
    INSERT INTO orders (user_id, drop_id, status)
    VALUES (p_user_id, p_drop_id, 'paid')
    RETURNING orders.order_id INTO v_order_id;

    INSERT INTO order_items (order_id, drop_id, size_id, quantity, unit_price)
    VALUES (v_order_id, p_drop_id, p_size_id, p_qty, v_price);

    INSERT INTO payments (order_id, amount, status, idempotency_key)
    VALUES (v_order_id, v_price * p_qty, 'captured', p_idempotency_key);

    INSERT INTO audit_log (event_type, entity, entity_id, details)
    VALUES ('order_placed', 'order', v_order_id,
            jsonb_build_object('user_id', p_user_id, 'drop_id', p_drop_id,
                               'size_id', p_size_id, 'qty', p_qty));

    RETURN QUERY SELECT 'ok'::TEXT, v_order_id;
END;
$$;

-- ---------------------------------------------------------------------
-- restock: add units to a (drop, size). Procedure => may be CALLed.
-- ---------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE restock(p_drop_id INT, p_size_id SMALLINT, p_qty INT)
LANGUAGE plpgsql AS $$
BEGIN
    IF p_qty <= 0 THEN
        RAISE EXCEPTION 'restock quantity must be positive';
    END IF;

    UPDATE inventory
       SET stock = stock + p_qty,
           initial_stock = initial_stock + p_qty,
           version = version + 1
     WHERE drop_id = p_drop_id AND size_id = p_size_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'no inventory row for drop %, size %', p_drop_id, p_size_id;
    END IF;

    UPDATE drops SET status = 'live' WHERE drop_id = p_drop_id AND status = 'sold_out';

    INSERT INTO audit_log (event_type, entity, entity_id, details)
    VALUES ('restock', 'drop', p_drop_id,
            jsonb_build_object('size_id', p_size_id, 'qty', p_qty));
END;
$$;

-- ---------------------------------------------------------------------
-- cancel_order: refund and put the units back on the shelf.
-- ---------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE cancel_order(p_order_id BIGINT)
LANGUAGE plpgsql AS $$
DECLARE
    r RECORD;
BEGIN
    UPDATE orders SET status = 'refunded'
     WHERE order_id = p_order_id AND status IN ('pending','paid');
    IF NOT FOUND THEN
        RAISE EXCEPTION 'order % is not refundable', p_order_id;
    END IF;

    -- lock inventory rows in a fixed (size_id) order to avoid deadlocks
    FOR r IN SELECT drop_id, size_id, quantity FROM order_items
              WHERE order_id = p_order_id ORDER BY size_id LOOP
        UPDATE inventory SET stock = stock + r.quantity, version = version + 1
         WHERE drop_id = r.drop_id AND size_id = r.size_id;
    END LOOP;

    UPDATE payments SET status = 'refunded' WHERE order_id = p_order_id;

    INSERT INTO audit_log (event_type, entity, entity_id, details)
    VALUES ('order_refunded', 'order', p_order_id, NULL);
END;
$$;

-- ---------------------------------------------------------------------
-- reset_drop: helper used by the experiments to re-arm a drop.
-- ---------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE reset_drop(p_drop_id INT, p_stock INT)
LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM audit_log WHERE entity = 'order' AND entity_id IN
        (SELECT order_id FROM orders WHERE drop_id = p_drop_id);
    DELETE FROM orders WHERE drop_id = p_drop_id;          -- cascades to items + payments
    UPDATE inventory SET stock = p_stock, initial_stock = p_stock, version = 0
     WHERE drop_id = p_drop_id;
    UPDATE drops SET status = 'live' WHERE drop_id = p_drop_id;
END;
$$;
