"""Répartit la base Maison Nova sur quatre moteurs, comme dans une vraie entreprise.

    python dataset_ecommerce/split_sources.py      (après generate.py)

  PostgreSQL « ventes »     customers, orders, order_items, payments   -> postgres/init.sql
  MySQL      « catalogue »  categories, products                       -> mysql/init.sql
  SQLite     « logistique » shipments, returns                         -> sqlite/logistique.db
  MongoDB    « ecommerce »  (inchangé : mongodb/ecommerce.json)

Chaque moteur reçoit ses vrais types (TIMESTAMP / DATETIME, NUMERIC / DECIMAL, BOOLEAN...) :
les différences de dialecte SQL sont donc réellement mises à l'épreuve. Les scripts créent
aussi un utilisateur `datatalk_ro` qui n'a que le droit de lecture (SELECT).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "sqlite" / "ecommerce.db"
BATCH = 1000

POSTGRES_DDL = """
CREATE TABLE customers (
    customer_id          VARCHAR(12) PRIMARY KEY,
    first_name           VARCHAR(50) NOT NULL,
    last_name            VARCHAR(50) NOT NULL,
    email                VARCHAR(120) NOT NULL UNIQUE,
    gender               CHAR(1),
    birth_date           DATE,
    city                 VARCHAR(60) NOT NULL,
    postal_code          VARCHAR(5) NOT NULL,
    region               VARCHAR(60) NOT NULL,
    signup_date          TIMESTAMP NOT NULL,
    acquisition_channel  VARCHAR(30) NOT NULL,
    loyalty_tier         VARCHAR(10) NOT NULL,
    newsletter_optin     BOOLEAN NOT NULL
);
CREATE TABLE orders (
    order_id         VARCHAR(12) PRIMARY KEY,
    customer_id      VARCHAR(12) NOT NULL REFERENCES customers(customer_id),
    order_date       TIMESTAMP NOT NULL,
    status           VARCHAR(20) NOT NULL,
    sales_channel    VARCHAR(20) NOT NULL,
    promo_code       VARCHAR(20),
    subtotal         NUMERIC(10,2) NOT NULL,
    discount_amount  NUMERIC(10,2) NOT NULL,
    shipping_fee     NUMERIC(10,2) NOT NULL,
    total_amount     NUMERIC(10,2) NOT NULL
);
CREATE TABLE order_items (
    order_item_id  INTEGER PRIMARY KEY,
    order_id       VARCHAR(12) NOT NULL REFERENCES orders(order_id),
    product_id     VARCHAR(10) NOT NULL,      -- produit du catalogue (base MySQL)
    quantity       INTEGER NOT NULL,
    unit_price     NUMERIC(10,2) NOT NULL,
    line_total     NUMERIC(10,2) NOT NULL
);
CREATE TABLE payments (
    payment_id      VARCHAR(12) PRIMARY KEY,
    order_id        VARCHAR(12) NOT NULL REFERENCES orders(order_id),
    payment_method  VARCHAR(20) NOT NULL,
    amount          NUMERIC(10,2) NOT NULL,
    status          VARCHAR(12) NOT NULL,
    paid_at         TIMESTAMP NOT NULL
);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_orders_date ON orders(order_date);
CREATE INDEX idx_items_order ON order_items(order_id);
CREATE INDEX idx_items_product ON order_items(product_id);
CREATE INDEX idx_payments_order ON payments(order_id);
"""

MYSQL_DDL = """
CREATE TABLE categories (
    category_id      INT PRIMARY KEY,
    name             VARCHAR(60) NOT NULL,
    parent_category  VARCHAR(60) NOT NULL
) CHARACTER SET utf8mb4;
CREATE TABLE products (
    product_id      VARCHAR(10) PRIMARY KEY,
    sku             VARCHAR(20) NOT NULL UNIQUE,
    name            VARCHAR(120) NOT NULL,
    category_id     INT NOT NULL,
    brand           VARCHAR(40) NOT NULL,
    unit_price      DECIMAL(10,2) NOT NULL,
    cost_price      DECIMAL(10,2) NOT NULL,
    stock_quantity  INT NOT NULL,
    weight_kg       DECIMAL(6,2) NOT NULL,
    launch_date     DATE NOT NULL,
    is_active       TINYINT(1) NOT NULL,
    FOREIGN KEY (category_id) REFERENCES categories(category_id)
) CHARACTER SET utf8mb4;
"""

SQLITE_DDL = """
CREATE TABLE shipments (
    shipment_id      TEXT PRIMARY KEY,
    order_id         TEXT NOT NULL,            -- commande (base PostgreSQL)
    carrier          TEXT NOT NULL,
    warehouse        TEXT NOT NULL,
    shipped_date     TEXT NOT NULL,
    promised_date    TEXT NOT NULL,
    delivered_date   TEXT,
    delivery_status  TEXT NOT NULL,
    delay_days       INTEGER
);
CREATE TABLE returns (
    return_id      TEXT PRIMARY KEY,
    order_id       TEXT NOT NULL,              -- commande (base PostgreSQL)
    product_id     TEXT NOT NULL,              -- produit (base MySQL)
    return_date    TEXT NOT NULL,
    reason         TEXT NOT NULL,
    refund_amount  REAL NOT NULL,
    status         TEXT NOT NULL
);
CREATE INDEX idx_shipments_order ON shipments(order_id);
CREATE INDEX idx_returns_order ON returns(order_id);
CREATE INDEX idx_returns_product ON returns(product_id);
"""

PG_BOOL = {"customers": {"newsletter_optin"}}
MYSQL_TABLES = ["categories", "products"]
PG_TABLES = ["customers", "orders", "order_items", "payments"]
SQLITE_TABLES = ["shipments", "returns"]


def literal(value, boolean: bool = False, mysql: bool = False) -> str:
    if value is None:
        return "NULL"
    if boolean:
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value).replace("\\", "\\\\") if mysql else str(value)   # MySQL : « \ » est un échappement
    return "'" + text.replace("'", "''") + "'"


def inserts(src: sqlite3.Connection, table: str, booleans: set[str] = frozenset(), mysql: bool = False) -> list[str]:
    cursor = src.execute(f"SELECT * FROM {table}")
    columns = [d[0] for d in cursor.description]
    out, batch = [], []
    for row in cursor:
        batch.append("(" + ", ".join(literal(v, c in booleans, mysql) for c, v in zip(columns, row)) + ")")
        if len(batch) == BATCH:
            out.append(f"INSERT INTO {table} ({', '.join(columns)}) VALUES\n" + ",\n".join(batch) + ";")
            batch = []
    if batch:
        out.append(f"INSERT INTO {table} ({', '.join(columns)}) VALUES\n" + ",\n".join(batch) + ";")
    return out


def main() -> None:
    src = sqlite3.connect(SOURCE)

    pg = ["-- Maison Nova : base « ventes » (PostgreSQL). Généré par split_sources.py.", POSTGRES_DDL]
    for table in PG_TABLES:
        pg += inserts(src, table, PG_BOOL.get(table, set()))
    pg.append("""
-- Utilisateur en lecture seule utilisé par DataTalk
CREATE ROLE datatalk_ro LOGIN PASSWORD 'datatalk_ro';
GRANT CONNECT ON DATABASE ventes TO datatalk_ro;
GRANT USAGE ON SCHEMA public TO datatalk_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO datatalk_ro;
ANALYZE;
""")
    (ROOT / "postgres").mkdir(exist_ok=True)
    (ROOT / "postgres" / "init.sql").write_text("\n".join(pg), encoding="utf-8")

    my = ["-- Maison Nova : base « catalogue » (MySQL). Généré par split_sources.py.",
          "SET NAMES utf8mb4;", "USE catalogue;", MYSQL_DDL]
    for table in MYSQL_TABLES:
        my += inserts(src, table, mysql=True)
    my.append("""
-- Utilisateur en lecture seule utilisé par DataTalk
CREATE USER IF NOT EXISTS 'datatalk_ro'@'%' IDENTIFIED BY 'datatalk_ro';
GRANT SELECT ON catalogue.* TO 'datatalk_ro'@'%';
FLUSH PRIVILEGES;
""")
    (ROOT / "mysql").mkdir(exist_ok=True)
    (ROOT / "mysql" / "init.sql").write_text("\n".join(my), encoding="utf-8")

    target = ROOT / "sqlite" / "logistique.db"
    target.unlink(missing_ok=True)
    dst = sqlite3.connect(target)
    dst.executescript(SQLITE_DDL)
    for table in SQLITE_TABLES:
        rows = src.execute(f"SELECT * FROM {table}").fetchall()
        dst.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
    dst.commit()
    dst.execute("VACUUM")
    dst.close()
    src.close()

    for path in (ROOT / "postgres" / "init.sql", ROOT / "mysql" / "init.sql", target):
        print(f"{path.relative_to(ROOT)} : {path.stat().st_size / 1e6:.1f} Mo")


if __name__ == "__main__":
    main()
