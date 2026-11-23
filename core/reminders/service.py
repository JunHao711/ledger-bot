"""Create, list and delete reminders. This is THE set of functions both front-ends call (the Telegram bot now, the
website later), so the rules (validation, when the first fire time is) live in one place.

All times are Malaysia time. `now` can be passed in so tests can use a fake clock.
"""
from datetime import date, datetime, time, timezone

from psycopg2.extras import RealDictCursor

from core.database import get_conn
from core.reminders.schedule import next_fire

COLUMNS = ("id, telegram_id, kind, message, channel, time_of_day, once_date, weekdays, lunar_days, lead_days, "
           "enabled, next_fire_at, last_fired_at, finished_at, created_at")

DEFAULT_LUNAR_MESSAGE = "记得准备相关开销 🙏"


def _leads(lead_days) -> list:
    leads = sorted({int(d) for d in lead_days})
    if not leads or leads[0] < 0:
        raise ValueError("lead_days must be one or more numbers >= 0 (0 = the day itself)")
    return leads


def _whatsapp_number(telegram_id: int):
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT whatsapp_number FROM users WHERE telegram_id = %s", (telegram_id,))
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _insert(rule: dict, now: datetime) -> str:
    if not rule["message"] or not str(rule["message"]).strip():
        raise ValueError("a reminder needs a message")
    if rule["channel"] not in ("telegram", "whatsapp"):
        raise ValueError("channel must be telegram or whatsapp")
    if rule["channel"] == "whatsapp" and not _whatsapp_number(rule["telegram_id"]):
        raise ValueError("set your WhatsApp number first with /setwhatsapp")
    first = next_fire(rule, now)
    if first is None:
        raise ValueError("that time has already passed: the reminder would never fire")
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO reminder_rules (telegram_id, kind, message, channel, time_of_day, once_date, weekdays,
                                           lunar_days, lead_days, next_fire_at, created_at)
               VALUES (%(telegram_id)s, %(kind)s, %(message)s, %(channel)s, %(time_of_day)s, %(once_date)s,
                       %(weekdays)s, %(lunar_days)s, %(lead_days)s, %(next_fire_at)s, %(created_at)s)
               RETURNING id""",
            {**rule, "next_fire_at": first.at, "created_at": now},
        )
        rule_id = cur.fetchone()[0]
        conn.commit()
        return str(rule_id)
    finally:
        conn.close()


def add_once(telegram_id: int, message: str, once_date: date, time_of_day: time, lead_days=(0,),
             channel: str = "telegram", now: datetime = None) -> str:
    """A reminder about one date. lead_days = days before to remind as well (0 = the day itself)."""
    return _insert({"telegram_id": telegram_id, "kind": "once", "message": message.strip(), "channel": channel,
                    "time_of_day": time_of_day, "once_date": once_date, "weekdays": None, "lunar_days": None,
                    "lead_days": _leads(lead_days)}, now or datetime.now(timezone.utc))


def add_weekly(telegram_id: int, message: str, weekdays, time_of_day: time, channel: str = "telegram",
               now: datetime = None) -> str:
    """Every week on these weekdays (0=Mon .. 6=Sun) at this time."""
    days = sorted({int(d) for d in weekdays})
    if not days or days[0] < 0 or days[-1] > 6:
        raise ValueError("weekdays must be numbers 0 (Mon) to 6 (Sun)")
    return _insert({"telegram_id": telegram_id, "kind": "weekly", "message": message.strip(), "channel": channel,
                    "time_of_day": time_of_day, "once_date": None, "weekdays": days, "lunar_days": None,
                    "lead_days": [0]}, now or datetime.now(timezone.utc))


def add_lunar(telegram_id: int, message: str, lunar_days, time_of_day: time, lead_days=(0,),
              channel: str = "telegram", now: datetime = None) -> str:
    """On these lunar days (e.g. 1 and 15) at this time; lead_days = days before to remind as well."""
    days = sorted({int(d) for d in lunar_days})
    if not days or days[0] < 1 or days[-1] > 30:
        raise ValueError("lunar_days must be numbers 1 to 30")
    return _insert({"telegram_id": telegram_id, "kind": "lunar", "message": message.strip() or DEFAULT_LUNAR_MESSAGE,
                    "channel": channel, "time_of_day": time_of_day, "once_date": None, "weekdays": None,
                    "lunar_days": days, "lead_days": _leads(lead_days)}, now or datetime.now(timezone.utc))


def ensure_default_lunar(telegram_id: int, now: datetime = None):
    """Every approved user gets the 初一/十五 reminder (3 and 1 day before, 09:00) unless they already have one.
    Returns the new rule id, or None when the user already has a lunar reminder."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM reminder_rules WHERE telegram_id = %s AND kind = 'lunar'", (telegram_id,))
        if cur.fetchone():
            return None
    finally:
        conn.close()
    return add_lunar(telegram_id, DEFAULT_LUNAR_MESSAGE, [1, 15], time(9, 0), lead_days=(3, 1), now=now)  # stored as [1, 3]


def list_for(telegram_id: int) -> list:
    """The user's reminders in a stable order (the numbering used by /delreminder)."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(f"SELECT {COLUMNS} FROM reminder_rules WHERE telegram_id = %s AND finished_at IS NULL "
                    "ORDER BY created_at, id", (telegram_id,))
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def delete(telegram_id: int, ref):
    """Delete by 1-based number in list_for() or by id. Returns the deleted reminder, or None if not found."""
    rules = list_for(telegram_id)
    target = None
    if isinstance(ref, int) or str(ref).isdigit():
        i = int(ref) - 1
        if 0 <= i < len(rules):
            target = rules[i]
    else:
        target = next((r for r in rules if str(r["id"]) == str(ref)), None)
    if target is None:
        return None
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM reminder_rules WHERE id = %s AND telegram_id = %s", (target["id"], telegram_id))
        conn.commit()
    finally:
        conn.close()
    return target
