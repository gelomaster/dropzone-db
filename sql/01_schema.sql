-- =====================================================================
-- DropZone: Concurrency Control in a Limited-Release Sneaker Marketplace
-- 01_schema.sql  --  tables, keys, constraints (3NF)
-- PostgreSQL 14+
-- =====================================================================

DROP SCHEMA IF EXISTS dropzone CASCADE;
CREATE SCHEMA dropzone;
SET search_path TO dropzone, public;

-- ---------------------------------------------------------------------
-- Reference data
-- ---------------------------------------------------------------------
CREATE TABLE brands (
    brand_id     SERIAL       PRIMARY KEY,
    name         VARCHAR(80)  NOT NULL UNIQUE,
    country      CHAR(2)      NOT NULL
);

CREATE TABLE products (
    product_id    SERIAL        PRIMARY KEY,
    brand_id      INT           NOT NULL REFERENCES brands(brand_id),
    sku           VARCHAR(32)   NOT NULL UNIQUE,
    name          VARCHAR(120)  NOT NULL,
    colorway      VARCHAR(80)   NOT NULL,
    retail_price  NUMERIC(10,2) NOT NULL CHECK (retail_price > 0),
    release_date  DATE          NOT NULL
);

CREATE TABLE sizes (
    size_id   SMALLSERIAL   PRIMARY KEY,
    us_size   NUMERIC(3,1)  NOT NULL UNIQUE CHECK (us_size BETWEEN 3 AND 18)
);

CREATE TABLE users (
    user_id     SERIAL        PRIMARY KEY,
    username    VARCHAR(40)   NOT NULL UNIQUE,
    email       VARCHAR(120)  NOT NULL UNIQUE CHECK (email LIKE '%_@_%'),
    created_at  TIMESTAMPTZ   NOT NULL DEFAULT now(),
    is_verified BOOLEAN       NOT NULL DEFAULT false
);

-- ---------------------------------------------------------------------
-- Drops and inventory
-- ---------------------------------------------------------------------
CREATE TABLE drops (
    drop_id       SERIAL        PRIMARY KEY,
    product_id    INT           NOT NULL REFERENCES products(product_id),
    drop_price    NUMERIC(10,2) NOT NULL CHECK (drop_price > 0),
    starts_at     TIMESTAMPTZ   NOT NULL,
    ends_at       TIMESTAMPTZ   NOT NULL,
    max_per_user  SMALLINT      NOT NULL DEFAULT 1 CHECK (max_per_user > 0),
    status        VARCHAR(12)   NOT NULL DEFAULT 'scheduled'
                  CHECK (status IN ('scheduled','live','sold_out','closed')),
    CHECK (ends_at > starts_at)
);

-- One row per (drop, size). This is the "hot row" every buyer fights over.
--   stock          current units left
--   initial_stock  units released (used to detect overselling)
--   version        optimistic-locking counter
CREATE TABLE inventory (
    drop_id        INT       NOT NULL REFERENCES drops(drop_id) ON DELETE CASCADE,
    size_id        SMALLINT  NOT NULL REFERENCES sizes(size_id),
    initial_stock  INT       NOT NULL CHECK (initial_stock >= 0),
    stock          INT       NOT NULL CHECK (stock >= 0),
    version        BIGINT    NOT NULL DEFAULT 0,
    PRIMARY KEY (drop_id, size_id),
    CHECK (stock <= initial_stock)
);

-- ---------------------------------------------------------------------
-- Orders, line items, payments
-- ---------------------------------------------------------------------
CREATE TABLE orders (
    order_id    BIGSERIAL     PRIMARY KEY,
    user_id     INT           NOT NULL REFERENCES users(user_id),
    drop_id     INT           NOT NULL REFERENCES drops(drop_id),
    status      VARCHAR(10)   NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','paid','cancelled','refunded')),
    created_at  TIMESTAMPTZ   NOT NULL DEFAULT clock_timestamp(),
    -- lets order_items reference (order_id, drop_id) so an item can
    -- never point at inventory from a different drop than its order
    UNIQUE (order_id, drop_id)
);

CREATE TABLE order_items (
    order_id    BIGINT        NOT NULL,
    drop_id     INT           NOT NULL,
    size_id     SMALLINT      NOT NULL,
    quantity    SMALLINT      NOT NULL CHECK (quantity > 0),
    unit_price  NUMERIC(10,2) NOT NULL CHECK (unit_price >= 0), -- price snapshot at purchase time
    PRIMARY KEY (order_id, size_id),
    FOREIGN KEY (order_id, drop_id) REFERENCES orders(order_id, drop_id) ON DELETE CASCADE,
    FOREIGN KEY (drop_id, size_id)  REFERENCES inventory(drop_id, size_id)
);

CREATE TABLE payments (
    payment_id       BIGSERIAL     PRIMARY KEY,
    order_id         BIGINT        NOT NULL UNIQUE REFERENCES orders(order_id) ON DELETE CASCADE,
    amount           NUMERIC(10,2) NOT NULL CHECK (amount >= 0),
    status           VARCHAR(10)   NOT NULL CHECK (status IN ('authorized','captured','failed','refunded')),
    idempotency_key  UUID          NOT NULL UNIQUE,   -- prevents double charging on client retries
    created_at       TIMESTAMPTZ   NOT NULL DEFAULT clock_timestamp()
);

-- ---------------------------------------------------------------------
-- Audit log (append-only)
-- ---------------------------------------------------------------------
CREATE TABLE audit_log (
    log_id      BIGSERIAL    PRIMARY KEY,
    event_type  VARCHAR(30)  NOT NULL,
    entity      VARCHAR(30)  NOT NULL,
    entity_id   BIGINT       NOT NULL,
    details     JSONB,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT clock_timestamp()
);
