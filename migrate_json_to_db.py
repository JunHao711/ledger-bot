"""One-time migration: local JSON files -> PostgreSQL.

Run once, locally against a local DB or on Heroku after the first deploy:
    python migrate_json_to_db.py

Safe to run multiple times — every insert is ON CONFLICT DO NOTHING.
Order matters: users first, since recurring/reminders/weekly_reminders
all have a foreign key on users.telegram_id.
"""
import json
import os
from core.database import init_db, get_conn


def _load(path):
    if not os.path.exists(path):
        print(f"{path} not found, skipping")
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def migrate_users(conn):
    data = _load("users.json")
    if data is None:
        return
    cur = conn.cursor()
    for tid, info in data.items():
        try:
            cur.execute(
                """INSERT INTO users (telegram_id, username, full_name, approved, sheet_id)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (telegram_id) DO NOTHING""",
                (int(tid), info.get("username"), info.get("full_name"),
                 bool(info.get("approved", False)), info.get("sheet_id"))
            )
            conn.commit()
            print(f"users: {tid} OK")
        except Exception as e:
            conn.rollback()
            print(f"users: {tid} FAILED — {e}")


def migrate_recurring(conn):
    data = _load("recurring.json")
    if data is None:
        return
    cur = conn.cursor()
    for tid, entry in data.items():
        for item in entry.get("items", []):
            try:
                cur.execute(
                    """INSERT INTO recurring_items (telegram_id, name, amount, day)
                       VALUES (%s, %s, %s, %s)
                       ON CONFLICT (telegram_id, name) DO NOTHING""",
                    (int(tid), item["name"], item["amount"], item["day"])
                )
                conn.commit()
                print(f"recurring_items: {tid}/{item['name']} OK")
            except Exception as e:
                conn.rollback()
                print(f"recurring_items: {tid}/{item.get('name')} FAILED — {e}")

        log_time = entry.get("log_time")
        if log_time:
            try:
                cur.execute(
                    """INSERT INTO recurring_log_time (telegram_id, log_time)
                       VALUES (%s, %s)
                       ON CONFLICT (telegram_id) DO NOTHING""",
                    (int(tid), log_time)
                )
                conn.commit()
                print(f"recurring_log_time: {tid} OK")
            except Exception as e:
                conn.rollback()
                print(f"recurring_log_time: {tid} FAILED — {e}")


def migrate_reminders(conn):
    data = _load("reminders.json")
    if data is None:
        return
    cur = conn.cursor()
    for tid, items in data.items():
        for r in items:
            try:
                cur.execute(
                    """INSERT INTO reminders (id, telegram_id, description, date, notified_3days, notified_1day)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (r["id"], int(tid), r["description"], r["date"],
                     bool(r.get("notified_3days", False)), bool(r.get("notified_1day", False)))
                )
                conn.commit()
                print(f"reminders: {tid}/{r['id']} OK")
            except Exception as e:
                conn.rollback()
                print(f"reminders: {tid}/{r.get('id')} FAILED — {e}")


def migrate_weekly_reminders(conn):
    data = _load("weekly_reminders.json")
    if data is None:
        return
    cur = conn.cursor()
    for tid, items in data.items():
        for r in items:
            try:
                cur.execute(
                    """INSERT INTO weekly_reminders (id, telegram_id, message, weekdays, hour_utc, minute_utc)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (id) DO NOTHING""",
                    (r["id"], int(tid), r["message"], r["weekdays"], r["hour_utc"], r["minute_utc"])
                )
                conn.commit()
                print(f"weekly_reminders: {tid}/{r['id']} OK")
            except Exception as e:
                conn.rollback()
                print(f"weekly_reminders: {tid}/{r.get('id')} FAILED — {e}")


if __name__ == "__main__":
    init_db()
    conn = get_conn()
    try:
        migrate_users(conn)
        migrate_recurring(conn)
        migrate_reminders(conn)
        migrate_weekly_reminders(conn)
    finally:
        conn.close()
    print("Migration complete.")
