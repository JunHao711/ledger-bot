import uuid
from core.database import db_cursor


def load_all() -> dict:
    with db_cursor() as cur:
        cur.execute(
            "SELECT telegram_id, id, message, weekdays, hour_utc, minute_utc FROM weekly_reminders ORDER BY seq"
        )
        out = {}
        for telegram_id, rid, message, weekdays, hour_utc, minute_utc in cur.fetchall():
            out.setdefault(str(telegram_id), []).append({
                "id": rid, "message": message, "weekdays": list(weekdays),
                "hour_utc": hour_utc, "minute_utc": minute_utc
            })
        return out


def add_weekly_reminder(telegram_id: int, message: str, weekdays: list[int], hour_utc: int, minute_utc: int) -> str:
    rid = str(uuid.uuid4())
    with db_cursor(commit=True) as cur:
        cur.execute(
            """INSERT INTO weekly_reminders (id, telegram_id, message, weekdays, hour_utc, minute_utc)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (rid, telegram_id, message, sorted(set(weekdays)), hour_utc, minute_utc)
        )
    return rid


def list_weekly_reminders(telegram_id: int) -> list:
    with db_cursor() as cur:
        cur.execute(
            """SELECT id, message, weekdays, hour_utc, minute_utc
               FROM weekly_reminders WHERE telegram_id = %s ORDER BY seq""",
            (telegram_id,)
        )
        return [
            {"id": rid, "message": message, "weekdays": list(weekdays), "hour_utc": hour_utc, "minute_utc": minute_utc}
            for rid, message, weekdays, hour_utc, minute_utc in cur.fetchall()
        ]


def delete_weekly_reminder(telegram_id: int, index_1based: int) -> dict | None:
    """Delete by 1-based index (matches /delreminder convention). Returns the removed entry, or None."""
    items = list_weekly_reminders(telegram_id)
    i = index_1based - 1
    if not (0 <= i < len(items)):
        return None
    removed = items[i]
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM weekly_reminders WHERE id = %s", (removed["id"],))
    return removed


if __name__ == "__main__":
    # Requires DATABASE_URL pointed at a scratch/local DB — see README notes.
    from core.database import init_db, get_conn
    init_db()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM weekly_reminders WHERE telegram_id = -1")
    cur.execute(
        """INSERT INTO users (telegram_id, username, full_name, approved, sheet_id)
           VALUES (-1, 'test', 'test', TRUE, NULL) ON CONFLICT (telegram_id) DO NOTHING"""
    )
    conn.commit()
    conn.close()

    add_weekly_reminder(-1, "交Parking fee", [0, 1, 2, 3, 4], 1, 30)
    items = list_weekly_reminders(-1)
    assert len(items) == 1 and items[0]["weekdays"] == [0, 1, 2, 3, 4]
    assert list_weekly_reminders(-2) == []
    removed = delete_weekly_reminder(-1, 1)
    assert removed["message"] == "交Parking fee"
    assert list_weekly_reminders(-1) == []
    assert delete_weekly_reminder(-1, 1) is None
    print("ok")
