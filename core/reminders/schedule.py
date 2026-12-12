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
    also: tuple = ()     # monthly and lunar: further days this same message is about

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


def _soonest(events, leads, t: time, after: datetime):
    """The earliest "lead days before an event" after `after`. Two events can share that moment ("14 days before the
    15th" is the 1st itself): one message then names both."""
    later = [(at, event) for event in events for at in (_at(event - timedelta(days=lead), t) for lead in leads) if at > after]
    if not later:
        return None
    at = min(moment for moment, _ in later)
    first, *rest = sorted(event for moment, event in later if moment == at)
    return Fire(at, first, tuple(rest))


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
        # 180 days: lunar day 30 is missing from some months, and a lead can reach back another month
        days = (start + timedelta(days=i) for i in range(180))
        return _soonest([d for d in days if lunar_day(d) in rule["lunar_days"]], leads, t, after)

    if kind == "monthly":
        events = []
        for ahead in range(4):  # lead days are at most 31, so the next message is about a day at most 3 months from now
            year, month = divmod(start.year * 12 + start.month - 1 + ahead, 12)
            events.append(month_date(year, month + 1, rule["month_day"]))
        return _soonest(events, leads, t, after)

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
    icon = "🌕" if lunar_day(fire.event_date) == 15 else "🏮"
    sent_on = fire.at.astimezone(MYT).date()
    lines = [f"农历{lunar_name(lunar_day(day))} {_when((day - sent_on).days)} ({day.isoformat()})"
             for day in (fire.event_date, *fire.also)]
    lines[0] = _opening(rule, f"{icon} 提醒 / Reminder:", lines[0])
    return "\n".join(lines + ([rule["message"]] if rule["message"] else []))
