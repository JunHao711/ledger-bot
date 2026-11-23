from core.database import db_cursor
from core.reminders.service import ensure_default_lunar


def load_users() -> dict:
    return get_all_users()


def is_approved(telegram_id: int) -> bool:
    with db_cursor() as cur:
        cur.execute("SELECT approved FROM users WHERE telegram_id = %s", (telegram_id,))
        row = cur.fetchone()
        return bool(row and row[0])


def is_pending(telegram_id: int) -> bool:
    with db_cursor() as cur:
        cur.execute("SELECT approved FROM users WHERE telegram_id = %s", (telegram_id,))
        row = cur.fetchone()
        return bool(row) and not row[0]


def add_pending_user(telegram_id: int, username: str, full_name: str):
    with db_cursor(commit=True) as cur:
        cur.execute(
            """INSERT INTO users (telegram_id, username, full_name, approved, sheet_id)
               VALUES (%s, %s, %s, FALSE, NULL)
               ON CONFLICT (telegram_id) DO NOTHING""",
            (telegram_id, username, full_name)
        )


def approve_user(telegram_id: int, sheet_id: str):
    # ponytail: UPDATE-only (no upsert) — matches the original JSON behaviour,
    # which silently no-ops if the user row doesn't already exist.
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET approved = TRUE, sheet_id = %s WHERE telegram_id = %s",
            (sheet_id, telegram_id)
        )
        found = cur.rowcount > 0
    if found:
        ensure_default_lunar(telegram_id)  # the lunar-date reminder every approved user has (3 and 1 day before)


def reject_user(telegram_id: int):
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id = %s", (telegram_id,))


def get_user(telegram_id: int) -> dict:
    with db_cursor() as cur:
        cur.execute(
            "SELECT username, full_name, approved, sheet_id FROM users WHERE telegram_id = %s",
            (telegram_id,)
        )
        row = cur.fetchone()
        if not row:
            return None
        username, full_name, approved, sheet_id = row
        return {"username": username, "full_name": full_name, "approved": approved, "sheet_id": sheet_id}


def get_all_users() -> dict:
    with db_cursor() as cur:
        cur.execute("SELECT telegram_id, username, full_name, approved, sheet_id FROM users")
        rows = cur.fetchall()
        return {
            str(tid): {"username": username, "full_name": full_name, "approved": approved, "sheet_id": sheet_id}
            for tid, username, full_name, approved, sheet_id in rows
        }


def set_user_sheet(telegram_id: int, sheet_id: str):
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET sheet_id = %s WHERE telegram_id = %s",
            (sheet_id, telegram_id)
        )
