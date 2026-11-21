import psycopg2
from contextlib import contextmanager
from config import DATABASE_URL

if DATABASE_URL and DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)


def get_conn():
    # ponytail: no sslmode for local/Docker Postgres, require it for Heroku's
    # managed Postgres (anything not on localhost).
    sslmode = "disable" if DATABASE_URL and ("localhost" in DATABASE_URL or "127.0.0.1" in DATABASE_URL) else "require"
    return psycopg2.connect(DATABASE_URL, sslmode=sslmode)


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
