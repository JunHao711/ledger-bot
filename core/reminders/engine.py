"""The reminder engine. One tick = (1) turn every reminder whose time has come into a delivery, (2) send the pending
deliveries, retrying the ones that fail. The bot calls run_tick() once a minute.

Why it is built this way:
  * the database decides what is due (next_fire_at), nothing lives only in memory -> a restart loses nothing;
  * a delivery is written BEFORE it is sent and marked sent only after the send worked -> a failed send is retried,
    not lost, and UNIQUE(rule_id, fire_at) means the same reminder is never queued twice;
  * after downtime the missed fires are sent (catch-up), except those older than TOO_LATE, which are skipped.
"""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from psycopg2.extras import RealDictCursor

from core.database import get_conn
from core.reminders.schedule import next_fire, render

MAX_ATTEMPTS = 5
BACKOFF_MINUTES = (1, 2, 5, 15)   # wait before attempt 2, 3, 4, 5
TOO_LATE = timedelta(hours=24)    # a fire older than this (the bot was down for long) is skipped instead of sent
LEASE = timedelta(minutes=5)      # a claimed delivery is not claimed again for this long (covers a crash mid-send)
MAX_ROUNDS = 50
# A safety net, not a limit anybody should meet: if a bug ever queued a flood of messages, at most this many go out per
# rolling hour on the channel; the rest wait (no attempt is used up) and go out as the hour moves on.
HOURLY_CAP = {"whatsapp": 30}
CAP_WAIT = timedelta(minutes=5)

RULE_COLUMNS = ("id, telegram_id, kind, message, channel, recipient, prefix, time_of_day, once_date, weekdays, lunar_days, "
                "month_day, lead_days, next_fire_at, last_fired_at, created_at")


@dataclass
class TickResult:
    scheduled: int = 0                       # deliveries created this tick
    sent: int = 0
    retrying: int = 0                        # failed this time, will be tried again
    deferred: int = 0                        # held back by the hourly cap (not a failure)
    failed: list = field(default_factory=list)   # gave up for good: dicts with id, channel, recipient, message, error


def _fire_rule(cur, rule: dict, now: datetime) -> int:
    """Queue the delivery for the rule's current fire time and move the rule to its next fire time."""
    fire = next_fire(rule, rule["next_fire_at"] - timedelta(seconds=1))
    if fire is None or fire.at != rule["next_fire_at"]:
        # the rule was changed after it was scheduled: forget the stale time and schedule again from now
        nxt = next_fire(rule, now)
        cur.execute("UPDATE reminder_rules SET next_fire_at = %s, finished_at = %s WHERE id = %s",
                    (nxt.at if nxt else None, now if (nxt is None and rule["kind"] == "once") else None, rule["id"]))
        return 0
    late = now - fire.at
    status, error = ("skipped", "too late (the bot was down)") if late > TOO_LATE else ("pending", None)
    # Telegram: the user's own chat. WhatsApp: the recipient saved WITH the reminder (never looked up again, so editing
    # a contact cannot redirect it). Empty only for a very old rule: the send fails, is retried, then the admin is told.
    recipient = (rule["recipient"] or "") if rule["channel"] == "whatsapp" else str(rule["telegram_id"])
    cur.execute(
        """INSERT INTO deliveries (rule_id, fire_at, channel, recipient, message, status, last_error, next_attempt_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (rule_id, fire_at) DO NOTHING""",
        (rule["id"], fire.at, rule["channel"], recipient, render(rule, fire), status, error, now))
    nxt = next_fire(rule, fire.at)
    cur.execute("UPDATE reminder_rules SET last_fired_at = %s, next_fire_at = %s, finished_at = %s WHERE id = %s",
                (fire.at, nxt.at if nxt else None, now if (nxt is None and rule["kind"] == "once") else None,
                 rule["id"]))
    return 1 if status == "pending" else 0


def schedule_due(now: datetime) -> int:
    """Turn due reminders into pending deliveries. Returns how many deliveries were created."""
    conn = get_conn()
    created = 0
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # Rules nobody has scheduled yet (just migrated, or inserted by another program such as the website or n8n).
        cur.execute(f"SELECT {RULE_COLUMNS} FROM reminder_rules "
                    "WHERE enabled AND finished_at IS NULL AND next_fire_at IS NULL FOR UPDATE SKIP LOCKED")
        for rule in cur.fetchall():
            nxt = next_fire(rule, rule["last_fired_at"] or rule["created_at"])
            if nxt:
                cur.execute("UPDATE reminder_rules SET next_fire_at = %s WHERE id = %s", (nxt.at, rule["id"]))
            elif rule["kind"] == "once":
                cur.execute("UPDATE reminder_rules SET finished_at = %s WHERE id = %s", (now, rule["id"]))
        conn.commit()
        # Rules whose time has come. A weekly rule that was missed for days comes round several times.
        for _ in range(MAX_ROUNDS):
            cur.execute(f"SELECT {RULE_COLUMNS} FROM reminder_rules WHERE enabled AND next_fire_at <= %s "
                        "ORDER BY next_fire_at LIMIT 200 FOR UPDATE SKIP LOCKED", (now,))
            rules = cur.fetchall()
            if not rules:
                break
            for rule in rules:
                created += _fire_rule(cur, rule, now)
            conn.commit()
        return created
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def claim_deliveries(now: datetime, limit: int = 50) -> list:
    """Pending deliveries that are due, each pushed LEASE into the future so nobody else takes it."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """UPDATE deliveries SET next_attempt_at = %s
               WHERE id IN (SELECT id FROM deliveries WHERE status = 'pending' AND next_attempt_at <= %s
                            ORDER BY next_attempt_at LIMIT %s FOR UPDATE SKIP LOCKED)
               RETURNING id, rule_id, channel, recipient, message, attempts""",
            (now + LEASE, now, limit))
        rows = [dict(r) for r in cur.fetchall()]
        conn.commit()
        return rows
    finally:
        conn.close()


def mark_sent(delivery_id: int, now: datetime):
    conn = get_conn()
    try:
        conn.cursor().execute("UPDATE deliveries SET status = 'sent', attempts = attempts + 1, sent_at = %s, "
                              "last_error = NULL WHERE id = %s", (now, delivery_id))
        conn.commit()
    finally:
        conn.close()


def sent_in_last_hour(channel: str, now: datetime) -> int:
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM deliveries WHERE channel = %s AND status = 'sent' AND sent_at > %s",
                    (channel, now - timedelta(hours=1)))
        return cur.fetchone()[0]
    finally:
        conn.close()


def defer(delivery_id: int, until: datetime):
    """Hold a pending delivery back until `until` without counting an attempt."""
    conn = get_conn()
    try:
        conn.cursor().execute("UPDATE deliveries SET next_attempt_at = %s WHERE id = %s", (until, delivery_id))
        conn.commit()
    finally:
        conn.close()


def mark_failed(delivery_id: int, error: str, now: datetime) -> str:
    """Record a failed attempt. Returns 'pending' (will be retried) or 'failed' (gave up)."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT attempts FROM deliveries WHERE id = %s", (delivery_id,))
        attempts = cur.fetchone()[0] + 1
        if attempts >= MAX_ATTEMPTS:
            status, wait = "failed", timedelta(0)
        else:
            status, wait = "pending", timedelta(minutes=BACKOFF_MINUTES[min(attempts, len(BACKOFF_MINUTES)) - 1])
        cur.execute("UPDATE deliveries SET status = %s, attempts = %s, last_error = %s, next_attempt_at = %s "
                    "WHERE id = %s", (status, attempts, error[:500], now + wait, delivery_id))
        conn.commit()
        return status
    finally:
        conn.close()


async def run_tick(now: datetime, senders: dict) -> TickResult:
    """One scheduler tick. `senders` maps a channel name to an async function(recipient, text), e.g.
    {"telegram": send_telegram}. Safe to call every minute; does nothing when nothing is due."""
    result = TickResult()
    result.scheduled = await asyncio.to_thread(schedule_due, now)
    sent_this_hour = {}                                    # channel -> how many went out in the last hour (counted once per tick)
    for d in await asyncio.to_thread(claim_deliveries, now):
        cap = HOURLY_CAP.get(d["channel"])
        if cap is not None:
            if d["channel"] not in sent_this_hour:
                sent_this_hour[d["channel"]] = await asyncio.to_thread(sent_in_last_hour, d["channel"], now)
            if sent_this_hour[d["channel"]] >= cap:
                await asyncio.to_thread(defer, d["id"], now + CAP_WAIT)
                result.deferred += 1
                continue
        try:
            sender = senders.get(d["channel"])
            if sender is None:
                raise RuntimeError(f"no sender for channel '{d['channel']}'")
            await sender(d["recipient"], d["message"])
        except Exception as e:  # any failure: keep the delivery and retry later
            status = await asyncio.to_thread(mark_failed, d["id"], f"{type(e).__name__}: {e}", now)
            if status == "failed":
                result.failed.append({**d, "error": str(e)})
            else:
                result.retrying += 1
        else:
            await asyncio.to_thread(mark_sent, d["id"], now)
            result.sent += 1
            if d["channel"] in sent_this_hour:
                sent_this_hour[d["channel"]] += 1
    return result
