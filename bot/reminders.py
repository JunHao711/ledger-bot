"""Reminders in Telegram: /remind, /addweekly, /addmonthly, /listreminders, /delreminder (+ /listweekly, /delweekly), the
Save / Cancel confirmation, and the one-minute tick that sends what is due.

This file only talks to the user. The rules (what is valid, when a reminder fires, retrying) live in core/reminders,
which the website will use too.
"""
import asyncio
import logging
import re
import time as time_module
import uuid
from datetime import date, datetime, time, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from bot.common import approved_only, pending_reminders
from config import ADMIN_TELEGRAM_ID
from core import contacts, whatsapp
from core.reminders import engine, service
from core.reminders.schedule import MYT, lunar_name, next_fire

logger = logging.getLogger(__name__)

DEFAULT_TIME = time(9, 0)   # used when a reminder is created without a time
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
TIME_GLUED_RE = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d\S")   # "14:01测试" = no space after the time
PENDING_TTL = 3600          # a preview stays valid for one hour

WEEKDAY_NAMES_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAY_NAMES_ZH = ["一", "二", "三", "四", "五", "六", "日"]
WEEKDAY_FULL_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WEEKDAY_FULL_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

ONCE_USAGE = ("Usage: /remind <YYYY-MM-DD> [HH:MM] <description>\n"
              "Example: /remind 2026-12-01 09:30 pay rent\n"
              "(without a time it is 09:00)\n"
              "用法：/remind <日期> [时间] <内容>，没写时间就是 09:00")
WEEKLY_USAGE = ("Usage: /addweekly <HH:MM> <days> <description>\n"
                "Example: /addweekly 09:30 mon-fri parking fee\n"
                "Days: mon/tue/.../sun, mon-fri, mon,wed,fri, weekdays, weekends, daily, "
                "周一, 一二三四五, 工作日, 每天")
ONCE_USAGE_WA = ("Usage: /remindwa [who] <YYYY-MM-DD> [HH:MM] <description>\n"
                 "who = a saved contact or group name (/contacts), or a number WITHOUT spaces, e.g. +60123456789.\n"
                 "No name = yourself (save your number once: /addcontact me <your number>).\n"
                 "Example: /remindwa Mom 2026-12-01 09:30 happy birthday\n"
                 "用法：/remindwa [发给谁] <日期> [时间] <内容>；发给谁 = 联系人/群名，或不含空格的号码；不写 = 发给自己")
WEEKLY_USAGE_WA = ("Usage: /addweeklywa [who] <HH:MM> <days> <description>\n"
                   "who = a saved contact or group name, or a number WITHOUT spaces. No name = yourself (/addcontact me ...).\n"
                   "Example: /addweeklywa Mom 09:30 mon take medicine\n"
                   "用法：/addweeklywa [发给谁] <时间> <星期> <内容>；不写发给谁 = 发给自己")
_MONTHLY_ARGS = ("<day> [HH:MM] [before=days] <description>\n"
                 "day = 1-31 (a month without that day uses its last day)\n"
                 "before = how many days earlier, 0 = the day itself, no spaces; without it: only on the day\n")
MONTHLY_USAGE = (f"Usage: /addmonthly {_MONTHLY_ARGS}"
                 "Example: /addmonthly 5 09:00 before=7,3,1,0 pay rent\n"
                 "用法：/addmonthly <几号> [时间] [before=提前天数] <内容>；0 = 当天；不写 before 就只在当天提醒")
MONTHLY_USAGE_WA = (f"Usage: /addmonthlywa [who] {_MONTHLY_ARGS}"
                    "who = a saved contact or group name, or a number WITHOUT spaces. No name = yourself.\n"
                    "Example: /addmonthlywa Mom 15 09:00 before=3,0 pay insurance\n"
                    "用法：/addmonthlywa [发给谁] <几号> [时间] [before=提前天数] <内容>")
DAY_RE = re.compile(r"^(\d{1,2})(?:号|日|st|nd|rd|th)?$", re.IGNORECASE)
BEFORE_RE = re.compile(r"^(?:before|提前)[=:：](.*)$", re.IGNORECASE)
BAD_MONTH_DAY = "⚠️ The day of the month must be 1 to 31.\n几号请填 1 到 31。"
BAD_MONTHLY_LEADS = (f"⚠️ Days before must be whole numbers from 0 to {service.MAX_MONTHLY_LEAD}, e.g. before=14,3,0\n"
                     f"提前天数请填 0 到 {service.MAX_MONTHLY_LEAD} 的整数，例如 before=14,3,0")
BAD_DATE = "⚠️ Invalid date. Use YYYY-MM-DD.\n日期格式错误，请用 YYYY-MM-DD。"
BAD_TIME = "⚠️ Invalid time. Use HH:MM, e.g. 09:30\n时间格式错误，请用 HH:MM，例如 09:30"
BAD_LEADS = "⚠️ Invalid advance days. Use whole numbers like 3 and 1.\n提前天数格式错误，请用整数，例如 3 和 1。"
NEEDS_SPACE = ("⚠️ Put a space between the time and the text.\nExample: /remind 2026-12-01 09:30 pay rent\n"
               "时间和内容之间要有空格。例：/remind 2026-12-01 09:30 交房租")
NO_ME = contacts.NO_ME_TEXT
FIRST_TIME = ("⚠️ First reminder to this number. Ask them to save the dedicated WhatsApp number and say hi to it first, "
              "or WhatsApp may treat the message as spam.\n"
              "⚠️ 这是第一次发给这个号码。请对方先存下专用号码并给它发一句 hi，否则可能被当成垃圾信息。")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_PASSED ="⚠️ That time has already passed, so the reminder would never fire.\n该时间已经过了，提醒不会响。"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(text) -> time | None:
    m = TIME_RE.match(str(text or "").strip())
    return time(int(m.group(1)), int(m.group(2))) if m else None


# ── how things are shown ─────────────────────────────────────────────────────

def _first_text(fire) -> str:
    return fire.at.astimezone(MYT).strftime("%Y-%m-%d %H:%M (%a)")


def _lead_label(leads, kind: str = "once") -> str:
    if list(leads) == [0]:
        return "on the day only / 只在当天" if kind == "monthly" else "only at that time / 只在那个时间提醒一次"
    days = sorted(leads, reverse=True)
    en = ", ".join("the same day" if d == 0 else f"{d} day{'s' if d != 1 else ''} before" for d in days)
    zh = "、".join("当天" if d == 0 else f"提前{d}天" for d in days)
    return f"{en} / {zh}"


def _days_en(weekdays) -> str:
    return ", ".join(WEEKDAY_FULL_EN[d] for d in weekdays)


def _days_zh(weekdays) -> str:
    return "、".join(WEEKDAY_FULL_ZH[d] for d in weekdays)


def _describe(rule: dict) -> str:
    """One short line for the reminder list."""
    hhmm = rule["time_of_day"].strftime("%H:%M")
    # 📱 = sent on WhatsApp (to whom), no mark = Telegram
    mark = f" 📱 {rule['recipient_label']}" if rule.get("channel") == "whatsapp" and rule.get("recipient_label") else \
        " 📱" if rule.get("channel") == "whatsapp" else ""
    leads = list(rule["lead_days"])
    extra = "" if leads == [0] else f" ({_lead_label(leads)})"
    if rule["kind"] == "once":
        return f"📅 {rule['once_date'].isoformat()} {hhmm}{mark}{extra}"
    if rule["kind"] == "monthly":
        return f"🗓️ 每月{rule['month_day']}号 / monthly day {rule['month_day']} {hhmm}{mark}{extra}"
    if rule["kind"] == "weekly":
        return f"🔁 {', '.join(WEEKDAY_NAMES_EN[d] for d in rule['weekdays'])} {hhmm}{mark}"
    return f"🌕 农历{'、'.join(lunar_name(n) for n in rule['lunar_days'])} {hhmm}{extra}"


def _preview_text(p: dict, question: bool = True) -> str:
    lines = ["📝 Reminder preview / 提醒预览" if question else "✅ Reminder saved / 提醒已保存", "", f"📌 {p['message']}"]
    if p.get("channel") == "whatsapp":
        lines.append(f"📱 Sent on WhatsApp to / 通过 WhatsApp 发给: {p['recipient_label']}")
        if question and p.get("first_time"):
            lines.append(FIRST_TIME)
    hhmm = p["time_of_day"].strftime("%H:%M")
    if p["kind"] == "once":
        lines += [f"📅 {p['once_date'].isoformat()} {hhmm} ({p['once_date'].strftime('%A')})",
                  f"🔔 {_lead_label(p['lead_days'])}"]
    elif p["kind"] == "monthly":
        day = p["month_day"]
        lines += [f"🗓️ Every month on day {day} at {hhmm} MYT", f"   每月 {day} 号 {hhmm}（大马时间）"]
        if day > 28:
            lines.append("ℹ️ A month without this day uses its last day. / 没有这一天的月份改在最后一天。")
        lines.append(f"🔔 {_lead_label(p['lead_days'], 'monthly')}")
    else:
        lines += [f"🔁 Every {_days_en(p['weekdays'])} at {hhmm} MYT",
                  f"   每星期{_days_zh(p['weekdays'])} {hhmm}（大马时间）"]
    lines.append(f"⏭ First reminder / 第一次提醒: {_first_text(p['first'])}")
    if question:
        lines += ["", "Save this reminder? / 要保存这个提醒吗？"]
    return "\n".join(lines)


# ── building a preview (validation, nothing is saved yet) ───────────────────

def _to(telegram_id, channel, recipient) -> dict:
    """The recipient part of a preview: WhatsApp reminders carry the exact number / group the user is shown."""
    if channel != "whatsapp":
        return {"recipient": None, "recipient_label": None, "first_time": False}
    return {"recipient": recipient.target, "recipient_label": recipient.label,
            "first_time": not recipient.target.endswith("@g.us") and not service.has_used(telegram_id, recipient.target)}


def _once_pending(telegram_id, description, date_str, time_str, lead_days, channel="telegram", recipient=None):
    """Returns (pending, None) or (None, error_text)."""
    if channel == "whatsapp" and recipient is None:
        return None, NO_ME
    if not description or not str(description).strip() or not date_str:
        return None, ONCE_USAGE
    try:
        day = date.fromisoformat(str(date_str))
    except ValueError:
        return None, BAD_DATE
    t = DEFAULT_TIME if not time_str else _parse_time(time_str)
    if t is None:
        return None, BAD_TIME
    try:
        leads = sorted({int(d) for d in (lead_days or [0])})
        if leads[0] < 0:
            raise ValueError
    except (ValueError, TypeError):
        return None, BAD_LEADS
    rule = {"kind": "once", "once_date": day, "time_of_day": t, "lead_days": leads}
    first = next_fire(rule, _now())
    if first is None:
        return None, TIME_PASSED
    return {"kind": "once", "telegram_id": telegram_id, "message": str(description).strip(), "once_date": day,
            "time_of_day": t, "lead_days": leads, "first": first, "channel": channel,
            **_to(telegram_id, channel, recipient)}, None


def _weekly_pending(telegram_id, description, weekdays, time_str, channel="telegram", recipient=None):
    if channel == "whatsapp" and recipient is None:
        return None, NO_ME
    if not description or not str(description).strip() or not weekdays or not time_str:
        return None, ("⚠️ Please tell me what, which days, and what time.\n"
                      "请告诉我提醒内容、星期几和时间。\n"
                      "例 / e.g. 星期一到五早上9点半提醒我交Parking fee")
    t = _parse_time(time_str)
    try:
        days = sorted({int(d) for d in weekdays})
        if t is None or not days or days[0] < 0 or days[-1] > 6:
            raise ValueError
    except (ValueError, TypeError):
        return None, "⚠️ Invalid time or weekdays.\n时间或星期几格式错误。"
    message = str(description).strip()
    to = _to(telegram_id, channel, recipient)
    if service.weekly_exists(telegram_id, message, channel, to["recipient"]):
        return None, (f"⚠️ A weekly reminder for '{message}' already exists. Delete it first with /delreminder.\n"
                      f"已经存在同名的每周提醒 '{message}'，请先用 /delreminder 删除。")
    rule = {"kind": "weekly", "weekdays": days, "time_of_day": t, "lead_days": [0]}
    return {"kind": "weekly", "telegram_id": telegram_id, "message": message, "weekdays": days, "time_of_day": t,
            "lead_days": [0], "first": next_fire(rule, _now()), "channel": channel, **to}, None


def _monthly_pending(telegram_id, description, month_day, time_str, lead_days, channel="telegram", recipient=None):
    """Returns (pending, None) or (None, error_text)."""
    if channel == "whatsapp" and recipient is None:
        return None, NO_ME
    if not description or not str(description).strip() or month_day is None:
        return None, MONTHLY_USAGE
    try:
        day = int(month_day)
        if not 1 <= day <= 31:
            raise ValueError
    except (ValueError, TypeError):
        return None, BAD_MONTH_DAY
    t = DEFAULT_TIME if not time_str else _parse_time(time_str)
    if t is None:
        return None, BAD_TIME
    try:
        leads = sorted({int(d) for d in (lead_days or [0])})
        if leads[0] < 0 or leads[-1] > service.MAX_MONTHLY_LEAD:
            raise ValueError
    except (ValueError, TypeError):
        return None, BAD_MONTHLY_LEADS
    message = str(description).strip()
    to = _to(telegram_id, channel, recipient)
    if service.monthly_exists(telegram_id, message, day, channel, to["recipient"]):
        return None, (f"⚠️ A monthly reminder for '{message}' on day {day} already exists. Delete it first with /delreminder.\n"
                      f"{day} 号已经有同名的每月提醒 '{message}'，请先用 /delreminder 删除。")
    rule = {"kind": "monthly", "month_day": day, "time_of_day": t, "lead_days": leads}
    return {"kind": "monthly", "telegram_id": telegram_id, "message": message, "month_day": day, "time_of_day": t,
            "lead_days": leads, "first": next_fire(rule, _now()), "channel": channel, **to}, None


def remember_pending(pending: dict) -> str:
    """Keep a preview / confirmation until the user presses a button (also used by /reject in bot/admin.py). Returns the token put on the buttons."""
    now = time_module.time()
    for token in [k for k, v in pending_reminders.items() if now - v["created"] > PENDING_TTL]:
        pending_reminders.pop(token, None)
    token = uuid.uuid4().hex[:8]
    pending_reminders[token] = {**pending, "created": now}
    return token


def confirm_buttons(first_label: str, first_data: str, token: str, second_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(first_label, callback_data=f"{first_data}:{token}"),
                                  InlineKeyboardButton("❌ Cancel", callback_data=f"{second_data}:{token}")]])


async def _send_preview(message, pending: dict):
    """Show the preview with Save / Cancel. Nothing is saved until the user presses Save."""
    token = remember_pending(pending)
    await message.reply_text(_preview_text(pending), reply_markup=confirm_buttons("✅ Save", "rem_save", token, "rem_cancel"))


async def recipient_for(telegram_id, who, allow_number=True):
    """Who a WhatsApp reminder goes to: (Recipient, None) or (None, error text for the user). The rules live in
    core.contacts.recipient_for (the website uses the same function)."""
    try:
        return await asyncio.to_thread(contacts.recipient_for, telegram_id, who, allow_number), None
    except ValueError as e:
        return None, str(e)


async def propose_once(message, telegram_id, description, date_str, time_str=None, lead_days=None, channel="telegram",
                       recipient=None):
    """Used by the natural-language path ("提醒我7月1号交房租") and by /remind and /remindwa."""
    pending, error = _once_pending(telegram_id, description, date_str, time_str, lead_days, channel, recipient)
    if error:
        await message.reply_text(error)
    else:
        await _send_preview(message, pending)


async def propose_weekly(message, telegram_id, description, weekdays, time_str, channel="telegram", recipient=None):
    """Used by the natural-language path ("星期一到五早上9点半提醒我交Parking fee") and by /addweekly and /addweeklywa."""
    pending, error = _weekly_pending(telegram_id, description, weekdays, time_str, channel, recipient)
    if error:
        await message.reply_text(error)
    else:
        await _send_preview(message, pending)


async def propose_monthly(message, telegram_id, description, month_day, time_str=None, lead_days=None,
                          channel="telegram", recipient=None):
    """Used by the natural-language path ("每个月5号提醒我交房租") and by /addmonthly and /addmonthlywa."""
    pending, error = _monthly_pending(telegram_id, description, month_day, time_str, lead_days, channel, recipient)
    if error:
        await message.reply_text(error)
    else:
        await _send_preview(message, pending)


async def handle_reminder_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The Save / Cancel buttons of a reminder preview."""
    query = update.callback_query
    action, _, token = query.data.partition(":")
    pending = pending_reminders.get(token)
    if pending is None:
        await query.answer()
        await query.edit_message_text("⚠️ This preview has expired. Please send it again.\n预览已过期，请重新发送。")
        return
    if pending["telegram_id"] != query.from_user.id:
        await query.answer("This is not your reminder.", show_alert=True)
        return
    await query.answer()
    pending_reminders.pop(token, None)
    if pending["kind"] == "delete":                     # the Delete / Cancel buttons of a delete confirmation
        if action == "rem_nodel":
            await query.edit_message_text("❌ Cancelled. Nothing was deleted.\n已取消，没有删除。")
        elif service.delete(pending["telegram_id"], pending["rule_id"]) is None:   # by id, not by the list number
            await query.edit_message_text("⚠️ That reminder no longer exists.\n这个提醒已经不存在了。")
        else:
            await query.edit_message_text(f"✅ Deleted / 已删除:\n{pending['summary']}")
        return
    if action == "rem_cancel":
        await query.edit_message_text("❌ Cancelled. Nothing was saved.\n已取消，没有保存。")
        return
    try:
        if pending["kind"] == "once":
            service.add_once(pending["telegram_id"], pending["message"], pending["once_date"],
                             pending["time_of_day"], pending["lead_days"], channel=pending.get("channel", "telegram"),
                             recipient=pending.get("recipient"), recipient_label=pending.get("recipient_label"))
        elif pending["kind"] == "monthly":
            service.add_monthly(pending["telegram_id"], pending["message"], pending["month_day"],
                                pending["time_of_day"], pending["lead_days"], channel=pending.get("channel", "telegram"),
                                recipient=pending.get("recipient"), recipient_label=pending.get("recipient_label"))
        else:
            service.add_weekly(pending["telegram_id"], pending["message"], pending["weekdays"],
                               pending["time_of_day"], channel=pending.get("channel", "telegram"),
                               recipient=pending.get("recipient"), recipient_label=pending.get("recipient_label"))
    except ValueError as e:  # e.g. the time passed while the preview was open
        await query.edit_message_text(f"⚠️ Could not save: {e}\n无法保存。")
        return
    await query.edit_message_text(_preview_text(pending, question=False))


# ── commands ─────────────────────────────────────────────────────────────────

async def _remind(update: Update, context: ContextTypes.DEFAULT_TYPE, channel: str):
    telegram_id = update.effective_user.id
    args = list(context.args)
    who = None
    if channel == "whatsapp" and args and not ISO_DATE_RE.match(args[0]):
        who, args = args[0], args[1:]                 # /remindwa Mom 2026-12-01 09:30 ...  (no name = the contact "me")
    if len(args) < 2:
        await update.message.reply_text(ONCE_USAGE if channel == "telegram" else ONCE_USAGE_WA)
        return
    if TIME_GLUED_RE.match(args[1]):               # "14:01测试一次性": tell the user what is wrong
        await update.message.reply_text(NEEDS_SPACE)
        return
    time_str, words = None, args[1:]
    if TIME_RE.match(args[1]):                    # /remind 2026-12-01 09:30 pay rent
        time_str, words = args[1], args[2:]
    recipient = None
    if channel == "whatsapp":
        recipient, error = await recipient_for(telegram_id, who)
        if error:
            await update.message.reply_text(error)
            return
    await propose_once(update.message, telegram_id, " ".join(words), args[0], time_str, channel=channel, recipient=recipient)


@approved_only
async def remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _remind(update, context, "telegram")


@approved_only
async def remind_wa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Same as /remind, but the reminder arrives on WhatsApp."""
    await _remind(update, context, "whatsapp")


async def _add_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE, channel: str):
    telegram_id = update.effective_user.id
    args = list(context.args)
    who = None
    if channel == "whatsapp" and args and not TIME_RE.match(args[0]):
        who, args = args[0], args[1:]                 # /addweeklywa Mom 09:30 mon ...  (no name = the contact "me")
    if len(args) < 3:
        await update.message.reply_text(WEEKLY_USAGE if channel == "telegram" else WEEKLY_USAGE_WA)
        return
    time_str, days_str = args[0], args[1]
    if _parse_time(time_str) is None:
        await update.message.reply_text(BAD_TIME)
        return
    weekdays = parse_weekdays(days_str)
    if not weekdays:
        await update.message.reply_text(f"⚠️ Couldn't understand days: '{days_str}'\n无法识别星期：'{days_str}'\n\n{WEEKLY_USAGE}")
        return
    recipient = None
    if channel == "whatsapp":
        recipient, error = await recipient_for(telegram_id, who)
        if error:
            await update.message.reply_text(error)
            return
    await propose_weekly(update.message, telegram_id, " ".join(args[2:]), weekdays, time_str, channel=channel, recipient=recipient)


@approved_only
async def add_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _add_weekly(update, context, "telegram")


@approved_only
async def add_weekly_wa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Same as /addweekly, but the reminder arrives on WhatsApp."""
    await _add_weekly(update, context, "whatsapp")


async def _add_monthly(update: Update, context: ContextTypes.DEFAULT_TYPE, channel: str):
    telegram_id = update.effective_user.id
    usage = MONTHLY_USAGE if channel == "telegram" else MONTHLY_USAGE_WA
    args = list(context.args)
    who = None
    if channel == "whatsapp" and args and not DAY_RE.match(args[0]):
        who, args = args[0], args[1:]                 # /addmonthlywa Mom 15 ...  (no name = the contact "me")
    day = DAY_RE.match(args[0]) if args else None
    if not day or len(args) < 2:
        await update.message.reply_text(usage)
        return
    words, time_str, leads = args[1:], None, None
    if TIME_GLUED_RE.match(words[0]):
        await update.message.reply_text(NEEDS_SPACE)
        return
    while words:                                      # the time and before=... are both optional, in either order
        before = BEFORE_RE.match(words[0])
        if time_str is None and TIME_RE.match(words[0]):
            time_str = words[0]
        elif leads is None and before:
            try:
                if before.group(1).endswith((",", "，", "、")):          # "before=7, 3" was split by the space
                    raise ValueError
                leads = service.parse_leads(before.group(1), service.MAX_MONTHLY_LEAD)
                if not leads:
                    raise ValueError
            except ValueError:
                await update.message.reply_text(BAD_MONTHLY_LEADS)
                return
        else:
            break
        words = words[1:]
    if not words:
        await update.message.reply_text(usage)
        return
    recipient = None
    if channel == "whatsapp":
        recipient, error = await recipient_for(telegram_id, who)
        if error:
            await update.message.reply_text(error)
            return
    await propose_monthly(update.message, telegram_id, " ".join(words), int(day.group(1)), time_str, leads,
                          channel=channel, recipient=recipient)


@approved_only
async def add_monthly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _add_monthly(update, context, "telegram")


@approved_only
async def add_monthly_wa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Same as /addmonthly, but the reminder arrives on WhatsApp."""
    await _add_monthly(update, context, "whatsapp")


def _numbered(telegram_id: int, kind: str = None) -> list:
    """(number, rule) for the user's reminders. The number is the same in every list and for every delete command."""
    return [(i, r) for i, r in enumerate(service.list_for(telegram_id), 1) if kind is None or r["kind"] == kind]


def _list_lines(items) -> list:
    lines = []
    for i, r in items:
        lines.append(f"{i}. {_describe(r)} — {r['message']}")
        if r["next_fire_at"]:
            lines.append(f"   ⏭ {r['next_fire_at'].astimezone(MYT).strftime('%Y-%m-%d %H:%M')}")
    return lines


@approved_only
async def show_reminders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    items = _numbered(update.effective_user.id)
    if not items:
        await update.message.reply_text("No reminders set. Use /remind to add one.\n还没有设置提醒。用 /remind 添加。")
        return
    await update.message.reply_text("\n".join(["📋 Your Reminders / 你的提醒:\n"] + _list_lines(items)))


@approved_only
async def list_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    items = _numbered(update.effective_user.id, "weekly")
    if not items:
        await update.message.reply_text("No weekly reminders set.\n还没有设置每周提醒。")
        return
    await update.message.reply_text("\n".join(["📋 Your Weekly Reminders / 你的每周提醒:\n"] + _list_lines(items)))


async def _confirm_delete(message, telegram_id: int, number: int, kind: str = None):
    """Show WHICH reminder would be deleted and wait for Delete / Cancel. The reminder is remembered by its id, so
    even if the list numbers change before the button is pressed, the one on the screen is the one that goes."""
    match = [r for i, r in _numbered(telegram_id) if i == number and (kind is None or r["kind"] == kind)]
    if not match:
        await message.reply_text("⚠️ No reminder with that number.\n找不到该编号的提醒。" if kind is None
                                 else "⚠️ No weekly reminder with that number.\n找不到该编号的每周提醒。")
        return
    rule = match[0]
    summary = f"{_describe(rule)} — {rule['message']}"
    token = remember_pending({"kind": "delete", "telegram_id": telegram_id, "rule_id": str(rule["id"]), "summary": summary})
    await message.reply_text(f"🗑️ Delete this reminder? / 要删除这个提醒吗？\n\n{summary}",
                             reply_markup=confirm_buttons("🗑️ Delete", "rem_del", token, "rem_nodel"))


@approved_only
async def del_reminder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /delreminder <number>\nSee numbers with /listreminders")
        return
    await _confirm_delete(update.message, update.effective_user.id, int(context.args[0]))


@approved_only
async def del_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Same numbers as /listreminders; refuses to delete anything that is not a weekly reminder."""
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /delweekly <number>\nSee numbers with /listweekly")
        return
    await _confirm_delete(update.message, update.effective_user.id, int(context.args[0]), "weekly")


# ── the one-minute tick ──────────────────────────────────────────────────────

_cap_alert = {"at": None}      # when the admin was last told that the hourly WhatsApp cap held messages back


async def reminder_tick(context: ContextTypes.DEFAULT_TYPE, now: datetime = None):
    """Run by the job queue every 60 seconds: send whatever is due, retry what failed, and tell the admin about
    deliveries that were given up on. `now` can be passed in by tests."""
    async def send_telegram(recipient, text):
        await context.bot.send_message(chat_id=int(recipient), text=text)

    try:
        result = await engine.run_tick(now or _now(), {"telegram": send_telegram, "whatsapp": whatsapp.send_throttled})
    except Exception:
        logger.error("Reminder tick failed", exc_info=True)
        return
    now = now or _now()
    if result.deferred and (_cap_alert["at"] is None or now - _cap_alert["at"] >= timedelta(hours=1)):
        _cap_alert["at"] = now
        try:
            cap = engine.HOURLY_CAP["whatsapp"]
            await context.bot.send_message(
                chat_id=ADMIN_TELEGRAM_ID,
                text=(f"⚠️ WhatsApp safety limit: {cap} messages in the last hour, so {result.deferred} reminder(s) are waiting "
                      f"and will go out as the hour passes. If you did not expect this many, something may be wrong.\n"
                      f"WhatsApp 安全上限：过去一小时已发 {cap} 条，还有 {result.deferred} 条在排队，会陆续发出。"
                      f"如果这不是你预期的数量，可能有问题。"))
        except Exception:
            logger.error("Could not tell the admin about the WhatsApp cap", exc_info=True)
    for failed in result.failed:
        try:
            await context.bot.send_message(
                chat_id=ADMIN_TELEGRAM_ID,
                text=(f"⚠️ A reminder could not be delivered after {engine.MAX_ATTEMPTS} tries.\n"
                      f"To: {failed['recipient']} ({failed['channel']})\n{failed['message']}\n"
                      f"Error: {failed['error']}"))
        except Exception:
            logger.error("Could not tell the admin about a failed reminder", exc_info=True)


# ── parsing the days of /addweekly ───────────────────────────────────────────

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
