"""When does a reminder fire, and what does its message say? Pure functions: no database, no Telegram.

All times are Malaysia time (UTC+8; Malaysia has no daylight saving, so a fixed offset is exact and needs no
timezone database). A "rule" is a dict with the columns of the reminder_rules table.
"""
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from lunardate import LunarDate

MYT = timezone(timedelta(hours=8))

_LUNAR_NAMES = [
    "初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
    "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
    "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十",
]


@dataclass(frozen=True)
class Fire:
    at: datetime         # the moment to send (timezone-aware)
    event_date: date     # the day the reminder is about: the due date, the lunar day, or the day itself (weekly)
    also: tuple = ()     # monthly only: further days this same message is about

    @property
    def days_left(self) -> int:
        return (self.event_date - self.at.astimezone(MYT).date()).days


def lunar_day(d: date) -> int:
    return LunarDate.from_solar_date(d.year, d.month, d.day).day


def lunar_name(n: int) -> str:
    """1 -> 初一, 15 -> 十五"""
    return _LUNAR_NAMES[n - 1]


def month_date(year: int, month: int, day: int) -> date:
    """Day `day` of that month, or the month's last day when it has no such day (31 in February -> 28 or 29)."""
    return date(year, month, min(day, monthrange(year, month)[1]))


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t.replace(tzinfo=None), tzinfo=MYT)


def next_fire(rule: dict, after: datetime):
    """The earliest fire time strictly after `after`, or None when the reminder has no more fire times.
    Fire times that are already in the past are skipped, so a reminder created late never fires "backwards"."""
    t = rule["time_of_day"]
    leads = sorted(set(rule.get("lead_days") or [0]))
    kind = rule["kind"]

    if kind == "once":
        best = None
        for lead in leads:
            at = _at(rule["once_date"] - timedelta(days=lead), t)
            if at > after and (best is None or at < best.at):
                best = Fire(at, rule["once_date"])
        return best

    start = after.astimezone(MYT).date()
    if kind == "weekly":
        for i in range(8):
            day = start + timedelta(days=i)
            if day.weekday() in rule["weekdays"]:
                at = _at(day, t)
                if at > after:
                    return Fire(at, day)
        return None

    if kind == "lunar":
        best = None
        for i in range(90):  # a lunar day comes round at least every ~60 days
            event = start + timedelta(days=i)
            if lunar_day(event) in rule["lunar_days"]:
                for lead in leads:
                    at = _at(event - timedelta(days=lead), t)
                    if at > after and (best is None or at < best.at):
                        best = Fire(at, event)
        return best

    if kind == "monthly":
        later = []
        for ahead in range(4):  # lead days are at most 31, so the next message is about a day at most 3 months from now
            year, month = divmod(start.year * 12 + start.month - 1 + ahead, 12)
            event = month_date(year, month + 1, rule["month_day"])
            later += [(at, event) for at in (_at(event - timedelta(days=lead), t) for lead in leads) if at > after]
        at = min(moment for moment, _ in later)
        # "30 days before next month's day" can be the very same moment as "this month's day": one message names both
        events = sorted(event for moment, event in later if moment == at)
        return Fire(at, events[0], tuple(events[1:]))

    raise ValueError(f"unknown reminder kind: {kind}")


def _when(days_left: int) -> str:
    if days_left == 0:
        return "today / 就是今天"
    if days_left == 1:
        return "tomorrow / 就是明天"
    return f"in {days_left} days / 还有{days_left}天"


def _opening(rule: dict, default: str, message: str) -> str:
    """The first line: the opening words (the rule's own `prefix`, or the default for its kind) and the message.
    An empty prefix means the message alone."""
    prefix = rule.get("prefix")
    prefix = default if prefix is None else prefix
    return f"{prefix} {message}" if prefix else message


def render(rule: dict, fire: Fire) -> str:
    """The text that is sent."""
    kind = rule["kind"]
    if kind == "weekly":
        return _opening(rule, "⏰", rule["message"])
    if kind in ("once", "monthly"):
        hhmm = rule["time_of_day"].strftime("%H:%M")
        sent_on = fire.at.astimezone(MYT).date()
        dates = [f"📅 {day.isoformat()} {hhmm} — {_when((day - sent_on).days)}" for day in (fire.event_date, *fire.also)]
        return "\n".join([_opening(rule, "⏰ 提醒 / Reminder:", rule["message"]), *dates])
    n = lunar_day(fire.event_date)
    icon = "🌕" if n == 15 else "🏮"
    text = f"{icon} 提醒 / Reminder: 农历{lunar_name(n)} {_when(fire.days_left)} ({fire.event_date.isoformat()})"
    return text + (f"\n{rule['message']}" if rule["message"] else "")
