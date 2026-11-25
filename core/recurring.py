from core.database import db_cursor

DEFAULT_LOG_TIME = "00:00"  # UTC (8am MYT)


def get_user_items(telegram_id: int) -> list:
    with db_cursor() as cur:
        cur.execute(
            "SELECT name, amount, day FROM recurring_items WHERE telegram_id = %s ORDER BY id",
            (telegram_id,)
        )
        return [{"name": name, "amount": float(amount), "day": day} for name, amount, day in cur.fetchall()]


def add_item(telegram_id: int, name: str, amount: float, day: int) -> bool:
    with db_cursor(commit=True) as cur:
        # ponytail: case-insensitive dedup check, matching the original JSON logic
        cur.execute(
            "SELECT 1 FROM recurring_items WHERE telegram_id = %s AND LOWER(name) = LOWER(%s)",
            (telegram_id, name)
        )
        if cur.fetchone():
            return False
        cur.execute(
            "INSERT INTO recurring_items (telegram_id, name, amount, day) VALUES (%s, %s, %s, %s)",
            (telegram_id, name, amount, day)
        )
        return True


def remove_item(telegram_id: int, name: str) -> bool:
    with db_cursor(commit=True) as cur:
        cur.execute(
            "DELETE FROM recurring_items WHERE telegram_id = %s AND LOWER(name) = LOWER(%s)",
            (telegram_id, name)
        )
        return cur.rowcount > 0


def get_log_time(telegram_id: int) -> str:
    with db_cursor() as cur:
        cur.execute("SELECT log_time FROM recurring_log_time WHERE telegram_id = %s", (telegram_id,))
        row = cur.fetchone()
        return row[0] if row else DEFAULT_LOG_TIME


def get_log_time_myt(telegram_id: int) -> str:
    """The time monthly bills are logged, as HH:MM Malaysia time (stored as UTC)."""
    hour, minute = map(int, get_log_time(telegram_id).split(":"))
    return f"{(hour + 8) % 24:02d}:{minute:02d}"


def set_log_time_myt(telegram_id: int, hhmm: str) -> str:
    """Set the time (HH:MM, Malaysia time). Raises ValueError for anything else. The bot's job must be rescheduled too."""
    try:
        hour, minute = map(int, (hhmm or "").strip().split(":"))
        assert 0 <= hour <= 23 and 0 <= minute <= 59
    except (ValueError, AssertionError):
        raise ValueError("Invalid time. Use HH:MM, e.g. 09:00\n时间格式错误，请用 HH:MM，例如 09:00") from None
    set_log_time(telegram_id, f"{(hour - 8) % 24:02d}:{minute:02d}")
    return f"{hour:02d}:{minute:02d}"


def set_log_time(telegram_id: int, utc_time_str: str):
    with db_cursor(commit=True) as cur:
        cur.execute(
            """INSERT INTO recurring_log_time (telegram_id, log_time) VALUES (%s, %s)
               ON CONFLICT (telegram_id) DO UPDATE SET log_time = EXCLUDED.log_time""",
            (telegram_id, utc_time_str)
        )
