"""Reminders: one-off (/remind), weekly (/addweekly), and the daily job that also sends the lunar-date reminders."""
import logging
import re
from datetime import date as ddate, time as dtime, timedelta

from telegram import Update
from telegram.ext import ContextTypes

from bot.common import approved_only
from core.llm import myt_now
from core.reminders.lunar import check_lunar_reminders
from core.reminders.once import add_reminder, list_reminders, delete_reminder, check_and_fire_reminders
from core.reminders.weekly import add_weekly_reminder, list_weekly_reminders, delete_weekly_reminder
from core.users import get_all_users

logger = logging.getLogger(__name__)


def _pretty(d: ddate) -> str:
    return f"{d.strftime('%B')} {d.day}"


def set_reminder(telegram_id: int, description, date_str) -> str:
    """Shared by the LLM 'reminder' intent and /remind. Returns the reply text."""
    if not description or not date_str:
        return "⚠️ Please tell me *what* and *when*.\n请告诉我提醒内容和日期。\n例 / e.g. `/remind 2026-06-30 pay water bill`"
    try:
        target = ddate.fromisoformat(date_str)
    except ValueError:
        return "⚠️ Invalid date. Use YYYY-MM-DD.\n日期格式错误，请用 YYYY-MM-DD。"
    today = myt_now().date()
    if target <= today:
        return "⚠️ That date is not in the future.\n该日期不是未来日期。"

    add_reminder(telegram_id, description, date_str)
    heads = [_pretty(target - timedelta(days=n)) for n in (3, 1) if target - timedelta(days=n) > today]
    when = " and ".join(heads) if heads else "as soon as it is due"
    return (
        f"✅ Reminder set: *{description}* on {_pretty(target)}\n"
        f"I'll remind you on {when}.\n\n"
        f"✅ 提醒已设置：*{description}*（{target.month}月{target.day}日）\n"
        f"我会提前提醒你。"
    )


@approved_only
async def remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /remind <YYYY-MM-DD> <description>\nExample: /remind 2026-06-30 pay water bill")
        return
    await update.message.reply_text(
        set_reminder(telegram_id, " ".join(context.args[1:]), context.args[0]),
        parse_mode="Markdown"
    )


@approved_only
async def show_reminders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    today = myt_now().date()
    # ponytail: filter expired here rather than purging — purging also flips the
    # notified flags, which would silently swallow reminders due today.
    items = [r for r in list_reminders(telegram_id) if ddate.fromisoformat(r["date"]) >= today]
    if not items:
        await update.message.reply_text("No reminders set. Use /remind to add one.\n还没有设置提醒。用 /remind 添加。")
        return
    lines = ["📋 Your Reminders / 你的提醒:\n"]
    for i, r in enumerate(items, 1):
        target = ddate.fromisoformat(r["date"])
        days = (target - today).days
        left = "today" if days == 0 else ("tomorrow" if days == 1 else f"in {days} days")
        lines.append(f"{i}. {r['description']} — {_pretty(target)} ({left})")
        heads = [_pretty(target - timedelta(days=n)) for n in (3, 1) if target - timedelta(days=n) > today]
        if heads:
            lines.append(f"   ⏰ Reminders: {', '.join(heads)}")
    await update.message.reply_text("\n".join(lines))


@approved_only
async def del_reminder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not context.args:
        await update.message.reply_text("Usage: /delreminder <number>\nSee numbers with /listreminders")
        return
    if not delete_reminder(telegram_id, context.args[0]):
        await update.message.reply_text("⚠️ No reminder with that number.\n找不到该编号的提醒。")
        return
    await update.message.reply_text("✅ Reminder deleted. / 提醒已删除。")


WEEKDAY_NAMES_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


WEEKDAY_NAMES_ZH = ["一", "二", "三", "四", "五", "六", "日"]


def schedule_weekly_reminder_job(job_queue, telegram_id: int, reminder: dict):
    """(Re)schedule one recurring weekly-reminder job.

    We store weekdays using Python's convention (0=Mon..6=Sun), matching
    datetime.weekday() used everywhere else in this codebase (e.g.
    sheets.py's weekday_avg). PTB's job_queue.run_daily() switched to a
    different convention in v20 (0=Sun..6=Sat) — convert only at this call
    site, never store or display the PTB-flavoured numbering.
    """
    job_name = f"weekly_{telegram_id}_{reminder['id']}"
    for job in job_queue.get_jobs_by_name(job_name):
        job.schedule_removal()
    ptb_days = tuple((d + 1) % 7 for d in reminder["weekdays"])
    job_queue.run_daily(
        run_weekly_reminder,
        time=dtime(hour=reminder["hour_utc"], minute=reminder["minute_utc"]),
        days=ptb_days,
        data={"telegram_id": telegram_id, "message": reminder["message"]},
        name=job_name
    )


async def run_weekly_reminder(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    try:
        await context.bot.send_message(chat_id=data["telegram_id"], text=f"⏰ {data['message']}")
    except Exception as e:
        logger.error(f"Weekly reminder send failed for {data['telegram_id']}: {e}", exc_info=True)


def set_weekly_reminder(telegram_id: int, description, weekdays, time_str, job_queue) -> str:
    """Shared by the LLM 'recurring_reminder' intent. Returns the reply text."""
    if not description or not weekdays or not time_str:
        return (
            "⚠️ Please tell me *what*, *which days*, and *what time*.\n"
            "请告诉我提醒内容、星期几和时间。\n"
            "例 / e.g. `星期一到五早上9点半提醒我交Parking fee`"
        )
    try:
        myt_h, myt_m = map(int, time_str.split(":"))
        assert 0 <= myt_h <= 23 and 0 <= myt_m <= 59
        weekdays = sorted(set(int(d) for d in weekdays))
        assert weekdays and all(0 <= d <= 6 for d in weekdays)
    except (ValueError, AssertionError, TypeError):
        return "⚠️ Invalid time or weekdays.\n时间或星期几格式错误。"

    utc_h = (myt_h - 8) % 24
    rid = add_weekly_reminder(telegram_id, description, weekdays, utc_h, myt_m)
    reminder = {"id": rid, "message": description, "weekdays": weekdays, "hour_utc": utc_h, "minute_utc": myt_m}
    schedule_weekly_reminder_job(job_queue, telegram_id, reminder)

    days_en = ", ".join(WEEKDAY_NAMES_EN[d] for d in weekdays)
    days_zh = "、".join(WEEKDAY_NAMES_ZH[d] for d in weekdays)
    period = "AM" if myt_h < 12 else "PM"
    display_hour = myt_h % 12 or 12
    return (
        f"✅ Weekly reminder set: *{description}*\n"
        f"Every {days_en} at {display_hour}:{myt_m:02d} {period} MYT\n\n"
        f"✅ 每周提醒已设置：*{description}*\n"
        f"每星期{days_zh} {myt_h:02d}:{myt_m:02d}（大马时间）"
    )


WEEKDAY_FULL_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


WEEKDAY_FULL_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


_EN_DAY_MAP = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "weds": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}


_ZH_DAY_MAP = {
    "周一": 0, "星期一": 0, "周二": 1, "星期二": 1, "周三": 2, "星期三": 2,
    "周四": 3, "星期四": 3, "周五": 4, "星期五": 4, "周六": 5, "星期六": 5,
    "周日": 6, "周天": 6, "星期日": 6, "星期天": 6,
}


_ZH_DIGIT_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


_DAY_KEYWORDS = {
    "daily": list(range(7)), "everyday": list(range(7)),
    "每天": list(range(7)), "天天": list(range(7)),
    "weekdays": [0, 1, 2, 3, 4], "工作日": [0, 1, 2, 3, 4], "平日": [0, 1, 2, 3, 4],
    "weekends": [5, 6], "周末": [5, 6],
}


def parse_weekdays(text: str) -> list[int]:
    """Parse a days token ("mon-fri", "mon,wed,fri", "weekdays", "一二三四五", "工作日", ...)
    into a sorted list of ints using our 0=Mon..6=Sun convention. Returns [] if unrecognized."""
    text = text.strip()
    low = text.lower()

    if low in _DAY_KEYWORDS:
        return _DAY_KEYWORDS[low]

    # range, e.g. "mon-fri"
    if "-" in low and "," not in low:
        a, _, b = low.partition("-")
        a, b = _EN_DAY_MAP.get(a.strip()), _EN_DAY_MAP.get(b.strip())
        if a is not None and b is not None:
            days, d = [], a
            for _ in range(7):
                days.append(d)
                if d == b:
                    break
                d = (d + 1) % 7
            return days

    # comma list, e.g. "mon,wed,fri" or "周一,周三"
    if "," in text:
        out = [_EN_DAY_MAP.get(tok.strip().lower(), _ZH_DAY_MAP.get(tok.strip()))
               for tok in text.split(",")]
        out = [d for d in out if d is not None]
        if out:
            return sorted(set(out))

    if low in _EN_DAY_MAP:
        return [_EN_DAY_MAP[low]]

    if text in _ZH_DAY_MAP:
        return [_ZH_DAY_MAP[text]]

    # compact Chinese digits, e.g. "一二三四五"
    if text and all(ch in _ZH_DIGIT_MAP for ch in text):
        return sorted(set(_ZH_DIGIT_MAP[ch] for ch in text))

    return []


@approved_only
async def add_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id

    usage = (
        "Usage: /addweekly <HH:MM> <days> <description>\n"
        "Example: /addweekly 09:30 mon-fri parking fee\n"
        "Days: mon/tue/.../sun, mon-fri, mon,wed,fri, weekdays, weekends, daily, "
        "周一, 一二三四五, 工作日, 每天"
    )
    if len(context.args) < 3:
        await update.message.reply_text(usage)
        return

    time_str, days_str = context.args[0], context.args[1]
    description = " ".join(context.args[2:]).strip()

    if not re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", time_str):
        await update.message.reply_text("⚠️ Invalid time. Use HH:MM format, e.g. 09:30\n时间格式错误，请用 HH:MM，例如 09:30")
        return
    myt_h, myt_m = map(int, time_str.split(":"))

    weekdays = parse_weekdays(days_str)
    if not weekdays:
        await update.message.reply_text(f"⚠️ Couldn't understand days: '{days_str}'\n无法识别星期：'{days_str}'\n\n{usage}")
        return

    if not description:
        await update.message.reply_text(usage)
        return

    existing = list_weekly_reminders(telegram_id)
    if any(r["message"].strip().lower() == description.lower() for r in existing):
        await update.message.reply_text(
            f"⚠️ A weekly reminder for '{description}' already exists. Use /delweekly first.\n"
            f"已经存在同名的每周提醒 '{description}'，请先用 /delweekly 删除。"
        )
        return

    utc_h = (myt_h - 8) % 24
    rid = add_weekly_reminder(telegram_id, description, weekdays, utc_h, myt_m)
    reminder = {"id": rid, "message": description, "weekdays": weekdays, "hour_utc": utc_h, "minute_utc": myt_m}
    schedule_weekly_reminder_job(context.job_queue, telegram_id, reminder)

    days_en = ", ".join(WEEKDAY_FULL_EN[d] for d in weekdays)
    days_zh = "、".join(WEEKDAY_FULL_ZH[d] for d in weekdays)
    await update.message.reply_text(
        f"✅ Weekly reminder set!\n"
        f"📝 {description}\n"
        f"⏰ {myt_h:02d}:{myt_m:02d} MYT\n"
        f"📅 {days_en}\n\n"
        f"✅ 每周提醒已设置！\n"
        f"📝 {description}\n"
        f"⏰ {myt_h:02d}:{myt_m:02d} MYT\n"
        f"📅 {days_zh}"
    )


@approved_only
async def list_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    items = list_weekly_reminders(telegram_id)
    if not items:
        await update.message.reply_text("No weekly reminders set.\n还没有设置每周提醒。")
        return
    lines = ["📋 Your Weekly Reminders / 你的每周提醒:\n"]
    for i, r in enumerate(items, 1):
        myt_h = (r["hour_utc"] + 8) % 24
        days = ", ".join(WEEKDAY_NAMES_EN[d] for d in r["weekdays"])
        lines.append(f"{i}. {r['message']} — {days} {myt_h:02d}:{r['minute_utc']:02d} MYT")
    await update.message.reply_text("\n".join(lines))


@approved_only
async def del_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /delweekly <number>\nSee numbers with /listweekly")
        return
    removed = delete_weekly_reminder(telegram_id, int(context.args[0]))
    if not removed:
        await update.message.reply_text("⚠️ No weekly reminder with that number.\n找不到该编号的每周提醒。")
        return
    for job in context.job_queue.get_jobs_by_name(f"weekly_{telegram_id}_{removed['id']}"):
        job.schedule_removal()
    await update.message.reply_text("✅ Weekly reminder deleted. / 每周提醒已删除。")


async def run_daily_reminders(context: ContextTypes.DEFAULT_TYPE):
    """One global job: lunar reminders for everyone + each user's own reminders."""
    today = myt_now().date()
    approved = [int(uid) for uid, info in get_all_users().items() if info.get("approved")]
    outbox = check_lunar_reminders(today, approved) + check_and_fire_reminders(today)
    for telegram_id, text in outbox:
        try:
            await context.bot.send_message(chat_id=telegram_id, text=text)
        except Exception as e:
            logger.error(f"Reminder send failed for {telegram_id}: {e}", exc_info=True)
