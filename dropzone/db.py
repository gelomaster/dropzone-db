"""Connection helpers shared by every script."""
import os
from pathlib import Path

import psycopg2
import psycopg2.extensions

ROOT = Path(__file__).resolve().parents[1]
SQL_DIR = ROOT / "sql"
RESULTS_DIR = ROOT / "results"

DSN = os.environ.get(
    "DATABASE_URL", "postgresql://dropzone:dropzone@localhost:5432/dropzone"
)

ISOLATION = {
    "read_committed": psycopg2.extensions.ISOLATION_LEVEL_READ_COMMITTED,
    "repeatable_read": psycopg2.extensions.ISOLATION_LEVEL_REPEATABLE_READ,
    "serializable": psycopg2.extensions.ISOLATION_LEVEL_SERIALIZABLE,
}


def connect(autocommit=False, application_name="dropzone"):
    conn = psycopg2.connect(DSN, application_name=application_name)
    conn.autocommit = autocommit
    with conn.cursor() as cur:
        cur.execute("SET search_path TO dropzone, public")
    if not autocommit:
        conn.commit()
    return conn


def run_sql_file(conn, path):
    prev = conn.autocommit
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(Path(path).read_text())
    conn.autocommit = prev
