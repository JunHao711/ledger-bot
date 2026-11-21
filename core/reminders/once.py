import uuid
from datetime import date
from core.database import db_cursor


def add_reminder(telegram_id: int, description: str, date_str: str) -> str:
    date.fromisoformat(date_str)  # validate, raises ValueError on junk
    rid = str(uuid.uuid4())
    with db_cursor(commit=True) as cur:
        cur.execute(
            """INSERT INTO reminders (id, telegram_id, description, date, notified_3days, notified_1day)
               VALUES (%s, %s, %s, %s, FALSE, FALSE)""",
            (rid, telegram_id, description, date_str)
        )
    return rid


def list_reminders(telegram_id: int) -> list:
    with db_cursor() as cur:
        cur.execute(
            """SELECT id, description, date, notified_3days, notified_1day
               FROM reminders WHERE telegram_id = %s ORDER BY date""",
            (telegram_id,)
        )
        return [
            {"id": rid, "description": desc, "date": d.isoformat(), "notified_3days": n3, "notified_1day": n1}
            for rid, desc, d, n3, n1 in cur.fetchall()
        ]


def delete_reminder(telegram_id: int, reminder_id_or_index) -> bool:
    ordered = list_reminders(telegram_id)  # already sorted by date, matches /listreminders
    target = None
    if isinstance(reminder_id_or_index, int) or str(reminder_id_or_index).isdigit():
        i = int(reminder_id_or_index) - 1  # /delreminder is 1-based, matches /listreminders
        if 0 <= i < len(ordered):
            target = ordered[i]
    else:
        target = next((r for r in ordered if r["id"] == reminder_id_or_index), None)
    if not target:
        return False
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM reminders WHERE id = %s", (target["id"],))
    return True


def check_and_fire_reminders(today_date: date) -> list[tuple[int, str]]:
    """Due reminders for today; marks them notified and drops expired ones."""
    out = []
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT id, telegram_id, description, date, notified_3days, notified_1day FROM reminders")
        rows = cur.fetchall()
        for rid, telegram_id, description, d, n3, n1 in rows:
            days = (d - today_date).days
            if days < 0:
                cur.execute("DELETE FROM reminders WHERE id = %s", (rid,))
                continue
            for n, flag_col, flag_val in ((3, "notified_3days", n3), (1, "notified_1day", n1)):
                if days == n and not flag_val:
                    cur.execute(f"UPDATE reminders SET {flag_col} = TRUE WHERE id = %s", (rid,))
                    when = "in 3 days" if n == 3 else "tomorrow"
                    when_cn = "还有3天" if n == 3 else "就是明天"
                    out.append((telegram_id, (
                        f"⏰ 提醒 / Reminder: {description}\n"
                        f"📅 {d.isoformat()} — {when} / {when_cn}"
                    )))
    return out


if __name__ == "__main__":
    # Requires DATABASE_URL pointed at a scratch/local DB — see README notes.
    from core.database import init_db, get_conn
    init_db()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM reminders WHERE telegram_id = -1")
    cur.execute(
        """INSERT INTO users (telegram_id, username, full_name, approved, sheet_id)
           VALUES (-1, 'test', 'test', TRUE, NULL) ON CONFLICT (telegram_id) DO NOTHING"""
    )
    conn.commit()
    conn.close()

    add_reminder(-1, "pay water bill", "2026-07-21")
    add_reminder(-1, "old thing", "2026-07-01")
    today = date(2026, 7, 18)
    fired = check_and_fire_reminders(today)
    assert len(fired) == 1 and "water" in fired[0][1], fired
    assert check_and_fire_reminders(today) == []          # not re-fired
    assert len(list_reminders(-1)) == 1                    # expired one purged
    fired = check_and_fire_reminders(date(2026, 7, 20))
    assert len(fired) == 1 and "tomorrow" in fired[0][1]
    assert delete_reminder(-1, 1) and list_reminders(-1) == []
    print("ok")
