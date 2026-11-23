import os
from pathlib import Path

import psycopg2
from contextlib import contextmanager
from config import DATABASE_URL

if DATABASE_URL and DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)


def sslmode_for(url, override=None):
    """SSL setting for a connection. DB_SSLMODE (e.g. "disable") wins; otherwise plain for localhost and
    SSL required for anything else (Heroku's managed Postgres)."""
    if override:
        return override
    return "disable" if url and ("localhost" in url or "127.0.0.1" in url) else "require"


def get_conn():
    # ponytail: Postgres in a Docker container on the same machine (host "db") sets DB_SSLMODE=disable.
    return psycopg2.connect(DATABASE_URL, sslmode=sslmode_for(DATABASE_URL, os.getenv("DB_SSLMODE")))


@contextmanager
def db_cursor(commit=False):
    """Open a connection+cursor for one call, close it when done."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        yield cur
        if commit:
            conn.commit()
    finally:
        conn.close()


MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def run_migrations(conn, directory=MIGRATIONS_DIR):
    """Apply every migrations/NNN_name.sql that is not recorded in schema_migrations yet, in file-name order.
    Each file runs in its own transaction: if it fails, nothing from that file is kept and the error is raised.
    Returns the list of versions applied now. Safe to call on every start (already applied files are skipped)."""
    cur = conn.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
    conn.commit()
    applied = []
    for path in sorted(Path(directory).glob("*.sql")):
        version = path.stem
        try:
            cur.execute("SELECT pg_advisory_xact_lock(727274)")  # two processes must not migrate at the same time
            cur.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (version,))
            if cur.fetchone():
                conn.commit()
                continue
            cur.execute(path.read_text(encoding="utf-8"))
            cur.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
            conn.commit()
            applied.append(version)
        except Exception:
            conn.rollback()
            raise
    return applied


def init_db():
    """Bring the database up to date (called at startup). The tables are defined in migrations/*.sql."""
    conn = get_conn()
    try:
        run_migrations(conn)
    finally:
        conn.close()
