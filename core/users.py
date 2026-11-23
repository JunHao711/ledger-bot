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
            """INSERT INTO users (telegram_id, username, full_name, approved)
               VALUES (%s, %s, %s, FALSE)
               ON CONFLICT (telegram_id) DO NOTHING""",
            (telegram_id, username, full_name)
        )


def approve_user(telegram_id: int):
    # ponytail: UPDATE-only (no upsert) — matches the original JSON behaviour,
    # which silently no-ops if the user row doesn't already exist.
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET approved = TRUE WHERE telegram_id = %s",
            (telegram_id,)
        )
        found = cur.rowcount > 0
    if found:
        ensure_default_lunar(telegram_id)  # the lunar-date reminder every approved user has (3 and 1 day before)


class UserHasExpenses(Exception):
    """The user still has expenses. The database refuses to delete such a user on purpose (see migration 004)."""


def expense_summary(telegram_id: int) -> tuple:
    """(number of days with an expense row, total amount) -- shown to the admin before deleting a user."""
    with db_cursor() as cur:
        cur.execute("SELECT count(*), COALESCE(sum(breakfast + lunch + dinner + other), 0) "
                    "FROM expenses WHERE telegram_id = %s", (telegram_id,))
        days, total = cur.fetchone()
        return days, total


def reject_user(telegram_id: int, delete_expenses: bool = False):
    """Delete a user. A user who has expenses is only deleted when the caller explicitly says so; the expenses and
    the user go in ONE transaction (all or nothing)."""
    with db_cursor(commit=True) as cur:
        if delete_expenses:
            cur.execute("DELETE FROM expenses WHERE telegram_id = %s", (telegram_id,))
        else:
            cur.execute("SELECT count(*) FROM expenses WHERE telegram_id = %s", (telegram_id,))
            if cur.fetchone()[0]:
                raise UserHasExpenses(telegram_id)
        cur.execute("DELETE FROM users WHERE telegram_id = %s", (telegram_id,))


def get_user(telegram_id: int) -> dict:
    with db_cursor() as cur:
        cur.execute(
            "SELECT username, full_name, approved FROM users WHERE telegram_id = %s",
            (telegram_id,)
        )
        row = cur.fetchone()
        if not row:
            return None
        username, full_name, approved = row
        return {"username": username, "full_name": full_name, "approved": approved}


def get_all_users() -> dict:
    with db_cursor() as cur:
        cur.execute("SELECT telegram_id, username, full_name, approved FROM users")
        rows = cur.fetchall()
        return {
            str(tid): {"username": username, "full_name": full_name, "approved": approved}
            for tid, username, full_name, approved in rows
        }


def set_whatsapp_number(telegram_id: int, number):
    """Digits only (see core.whatsapp.normalize_number); None clears it. The database refuses anything else."""
    with db_cursor(commit=True) as cur:
        cur.execute("UPDATE users SET whatsapp_number = %s WHERE telegram_id = %s", (number, telegram_id))


def get_whatsapp_number(telegram_id: int):
    with db_cursor() as cur:
        cur.execute("SELECT whatsapp_number FROM users WHERE telegram_id = %s", (telegram_id,))
        row = cur.fetchone()
        return row[0] if row else None


def any_whatsapp_number() -> bool:
    """Is anybody using WhatsApp reminders? (Decides whether a dropped connection is worth a warning.)"""
    with db_cursor() as cur:
        cur.execute("SELECT EXISTS (SELECT 1 FROM users WHERE whatsapp_number IS NOT NULL)")
        return cur.fetchone()[0]
