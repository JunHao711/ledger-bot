"""Create, list and delete reminders. This is THE set of functions both front-ends call (the Telegram bot now, the
website later), so the rules (validation, when the first fire time is) live in one place.

All times are Malaysia time. `now` can be passed in so tests can use a fake clock.
"""
import re
from datetime import date, datetime, time, timezone

from psycopg2.extras import RealDictCursor

import config
from core.database import get_conn
from core.reminders.schedule import next_fire

COLUMNS = ("id, telegram_id, kind, message, channel, recipient, recipient_label, prefix, time_of_day, once_date, weekdays, "
           "lunar_days, month_day, lead_days, enabled, next_fire_at, last_fired_at, finished_at, created_at")
RECIPIENT = re.compile(r"[0-9]{8,15}|[0-9]+(-[0-9]+)?@g\.us")   # a number, or a WhatsApp group id
MAX_MONTHLY_LEAD = 31        # days before a monthly reminder: more than a month ahead would overlap itself
MAX_LUNAR_LEAD = 29          # the same for a lunar month

DEFAULT_LUNAR_MESSAGE = "记得准备相关开销 🙏"


def whatsapp_allowed(telegram_id: int) -> bool:
    """WhatsApp reminders use the dedicated number, so for now only the admin may create them (Telegram bot AND website)."""
    return telegram_id == config.ADMIN_TELEGRAM_ID


def weekly_exists(telegram_id: int, message: str, channel: str, recipient=None) -> bool:
    """Is there already a weekly reminder with this text (any capitals) on this channel to this recipient?"""
    wanted = (message or "").strip().lower()
    return any(r["kind"] == "weekly" and r["channel"] == channel and r["recipient"] == recipient
               and r["message"].strip().lower() == wanted for r in list_for(telegram_id))


def parse_leads(text: str, maximum: int) -> list:
    """The "days before" a person typed ("14, 30" / "7,3,1,0") as numbers from 0 to `maximum`. Empty text = none."""
    parts = [p for p in re.split(r"[,，、\s]+", (text or "").strip()) if p]
    if any(not re.fullmatch(r"[0-9]{1,3}", p) or int(p) > maximum for p in parts):
        raise ValueError(f"Days before: whole numbers from 0 to {maximum}, e.g. 14, 30. "
                         f"提前天数请填 0 到 {maximum} 的整数，例如 14, 30。")
    return sorted({int(p) for p in parts})


def monthly_exists(telegram_id: int, message: str, month_day: int, channel: str, recipient=None) -> bool:
    """Is there already a monthly reminder with this text (any capitals) on this day, channel and recipient?"""
    wanted = (message or "").strip().lower()
    return any(r["kind"] == "monthly" and r["month_day"] == month_day and r["channel"] == channel
               and r["recipient"] == recipient and r["message"].strip().lower() == wanted for r in list_for(telegram_id))


def _leads(lead_days) -> list:
    leads = sorted({int(d) for d in lead_days})
    if not leads or leads[0] < 0:
        raise ValueError("lead_days must be one or more numbers >= 0 (0 = the day itself)")
    return leads


def _insert(rule: dict, now: datetime) -> str:
    if not rule["message"] or not str(rule["message"]).strip():
        raise ValueError("a reminder needs a message")
    if rule["channel"] not in ("telegram", "whatsapp"):
        raise ValueError("channel must be telegram or whatsapp")
    if rule["channel"] == "whatsapp":
        if not whatsapp_allowed(rule["telegram_id"]):
            raise ValueError("WhatsApp reminders are only available to the admin for now")
        if not RECIPIENT.fullmatch(rule.get("recipient") or ""):
            raise ValueError("a WhatsApp reminder needs a recipient: a phone number or a group")
    else:
        rule = {**rule, "recipient": None, "recipient_label": None}      # Telegram reminders go to the user
    prefix = rule.get("prefix")
    if prefix is not None:
        prefix = prefix.strip()
        if len(prefix) > 40 or "\n" in prefix or "\r" in prefix:
            raise ValueError("the opening words must be one line of at most 40 characters")
    rule = {"month_day": None, **rule, "prefix": prefix}
    first = next_fire(rule, now)
    if first is None:
        raise ValueError("that time has already passed: the reminder would never fire")
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO reminder_rules (telegram_id, kind, message, channel, recipient, recipient_label, prefix,
                                           time_of_day, once_date, weekdays, lunar_days, month_day, lead_days, next_fire_at,
                                           created_at)
               VALUES (%(telegram_id)s, %(kind)s, %(message)s, %(channel)s, %(recipient)s, %(recipient_label)s, %(prefix)s,
                       %(time_of_day)s, %(once_date)s, %(weekdays)s, %(lunar_days)s, %(month_day)s, %(lead_days)s,
                       %(next_fire_at)s, %(created_at)s)
               RETURNING id""",
            {**rule, "next_fire_at": first.at, "created_at": now},
        )
        rule_id = cur.fetchone()[0]
        conn.commit()
        return str(rule_id)
    finally:
        conn.close()


def add_once(telegram_id: int, message: str, once_date: date, time_of_day: time, lead_days=(0,),
             channel: str = "telegram", now: datetime = None, recipient: str = None, recipient_label: str = None,
             prefix: str = None) -> str:
    """A reminder about one date. lead_days = days before to remind as well (0 = the day itself).
    A WhatsApp reminder needs `recipient` (digits or a group id); `recipient_label` is how it is shown to the user.
    prefix = its own opening words (None = the default, '' = none); Telegram never sets it."""
    return _insert({"telegram_id": telegram_id, "kind": "once", "message": message.strip(), "channel": channel,
                    "prefix": prefix, "recipient": recipient, "recipient_label": recipient_label, "time_of_day": time_of_day, "once_date": once_date, "weekdays": None, "lunar_days": None,
                    "lead_days": _leads(lead_days)}, now or datetime.now(timezone.utc))


def add_weekly(telegram_id: int, message: str, weekdays, time_of_day: time, channel: str = "telegram",
               now: datetime = None, recipient: str = None, recipient_label: str = None, prefix: str = None) -> str:
    """Every week on these weekdays (0=Mon .. 6=Sun) at this time."""
    days = sorted({int(d) for d in weekdays})
    if not days or days[0] < 0 or days[-1] > 6:
        raise ValueError("weekdays must be numbers 0 (Mon) to 6 (Sun)")
    if weekly_exists(telegram_id, message, channel, recipient if channel == "whatsapp" else None):
        raise ValueError(f"A weekly reminder for '{message.strip()}' already exists.")
    return _insert({"telegram_id": telegram_id, "kind": "weekly", "message": message.strip(), "channel": channel,
                    "prefix": prefix, "recipient": recipient, "recipient_label": recipient_label, "time_of_day": time_of_day, "once_date": None, "weekdays": days, "lunar_days": None,
                    "lead_days": [0]}, now or datetime.now(timezone.utc))


def add_monthly(telegram_id: int, message: str, month_day: int, time_of_day: time, lead_days=(0,),
                channel: str = "telegram", now: datetime = None, recipient: str = None, recipient_label: str = None,
                prefix: str = None) -> str:
    """Every month on this day (1-31; a month without it uses its last day). lead_days = days before to remind as
    well (0 = the day itself)."""
    day = int(month_day)
    if not 1 <= day <= 31:
        raise ValueError("the day of the month must be 1 to 31")
    leads = _leads(lead_days)
    if leads[-1] > MAX_MONTHLY_LEAD:
        raise ValueError(f"a monthly reminder can be at most {MAX_MONTHLY_LEAD} days ahead")
    if monthly_exists(telegram_id, message, day, channel, recipient if channel == "whatsapp" else None):
        raise ValueError(f"A monthly reminder for '{message.strip()}' on day {day} already exists.")
    return _insert({"telegram_id": telegram_id, "kind": "monthly", "message": message.strip(), "channel": channel,
                    "prefix": prefix, "recipient": recipient, "recipient_label": recipient_label, "time_of_day": time_of_day,
                    "once_date": None, "weekdays": None, "lunar_days": None, "month_day": day, "lead_days": leads},
                   now or datetime.now(timezone.utc))


def add_lunar(telegram_id: int, message: str, lunar_days, time_of_day: time, lead_days=(0,),
              channel: str = "telegram", now: datetime = None, recipient: str = None, recipient_label: str = None,
              prefix: str = None) -> str:
    """On these lunar days (e.g. 1 and 15) at this time; lead_days = days before to remind as well."""
    days = sorted({int(d) for d in lunar_days})
    if not days or days[0] < 1 or days[-1] > 30:
        raise ValueError("lunar_days must be numbers 1 to 30")
    leads = _leads(lead_days)
    if leads[-1] > MAX_LUNAR_LEAD:
        raise ValueError(f"a lunar reminder can be at most {MAX_LUNAR_LEAD} days ahead")
    message = message.strip() or DEFAULT_LUNAR_MESSAGE
    wanted = recipient if channel == "whatsapp" else None
    if any(r["kind"] == "lunar" and r["lunar_days"] == days and r["channel"] == channel and r["recipient"] == wanted
           and r["message"].strip().lower() == message.lower() for r in list_for(telegram_id)):
        raise ValueError(f"A lunar reminder for '{message}' on these days already exists.")
    return _insert({"telegram_id": telegram_id, "kind": "lunar", "message": message,
                    "channel": channel, "prefix": prefix, "recipient": recipient, "recipient_label": recipient_label,
                    "time_of_day": time_of_day, "once_date": None, "weekdays": None, "lunar_days": days, "lead_days": leads}, now or datetime.now(timezone.utc))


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


def whatsapp_in_use() -> bool:
    """Does anything depend on WhatsApp: a saved contact, or a WhatsApp reminder that can still fire?"""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT EXISTS (SELECT 1 FROM contacts) OR EXISTS (SELECT 1 FROM reminder_rules "
                    "WHERE channel = 'whatsapp' AND enabled AND finished_at IS NULL)")
        return cur.fetchone()[0]
    finally:
        conn.close()


def whatsapp_reminders_waiting() -> int:
    """How many WhatsApp reminders can still fire (shown before the dedicated number is disconnected)."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM reminder_rules WHERE channel = 'whatsapp' AND enabled AND finished_at IS NULL")
        return cur.fetchone()[0]
    finally:
        conn.close()


def has_used(telegram_id: int, recipient: str) -> bool:
    """Has the user ever made a reminder (even a finished one) for this number / group? Used to warn on the FIRST one."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT EXISTS (SELECT 1 FROM reminder_rules WHERE telegram_id = %s AND recipient = %s)",
                    (telegram_id, recipient))
        return cur.fetchone()[0]
    finally:
        conn.close()


def delivery_stats(days: int = 7) -> dict:
    """How sending went over the last `days` days, for everybody (the admin overview): {"sent": n, "failed": n, ...}."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT status, count(*) FROM deliveries WHERE fire_at > now() - make_interval(days => %s) GROUP BY status",
                    (days,))
        counts = dict(cur.fetchall())
    finally:
        conn.close()
    return {status: counts.get(status, 0) for status in ("sent", "pending", "failed", "skipped")}


def recent_deliveries(telegram_id: int, limit: int = 15) -> list:
    """The latest sends of this user's reminders, newest first: what was sent (or is waiting / failed) and when.
    (A reminder's history disappears with the reminder.)"""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT d.id, d.channel, d.status, d.attempts, d.fire_at, d.sent_at, d.last_error, d.message AS text, "
                    "r.message, r.recipient_label FROM deliveries d JOIN reminder_rules r ON r.id = d.rule_id "
                    "WHERE r.telegram_id = %s ORDER BY d.fire_at DESC, d.id DESC LIMIT %s", (telegram_id, limit))
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_for_recipient(telegram_id: int, recipient: str) -> int:
    """How many of the user's reminders that can still fire will go to this number / group (shown before deleting a
    contact: those reminders keep their own copy of the recipient and are not changed)."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM reminder_rules WHERE telegram_id = %s AND recipient = %s "
                    "AND enabled AND finished_at IS NULL", (telegram_id, recipient))
        return cur.fetchone()[0]
    finally:
        conn.close()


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
