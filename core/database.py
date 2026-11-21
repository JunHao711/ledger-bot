import os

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


def init_db():
    with db_cursor(commit=True) as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id BIGINT PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                approved BOOLEAN NOT NULL DEFAULT FALSE,
                sheet_id TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS recurring_items (
                id SERIAL PRIMARY KEY,
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                amount NUMERIC(10,2) NOT NULL,
                day INT NOT NULL,
                UNIQUE (telegram_id, name)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS recurring_log_time (
                telegram_id BIGINT PRIMARY KEY REFERENCES users(telegram_id) ON DELETE CASCADE,
                log_time TEXT NOT NULL DEFAULT '00:00'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY,
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                description TEXT NOT NULL,
                date DATE NOT NULL,
                notified_3days BOOLEAN NOT NULL DEFAULT FALSE,
                notified_1day BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS weekly_reminders (
                id TEXT PRIMARY KEY,
                seq BIGSERIAL,
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                message TEXT NOT NULL,
                weekdays SMALLINT[] NOT NULL,
                hour_utc SMALLINT NOT NULL,
                minute_utc SMALLINT NOT NULL
            )
        """)
