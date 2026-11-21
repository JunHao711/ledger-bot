"""Monthly subscriptions that are logged as expenses automatically: /addrecurring /listrecurring /delrecurring /setrecurringtime."""
import asyncio
import logging
from datetime import time as dtime

from telegram import Update
from telegram.ext import ContextTypes

from bot.common import approved_only
from core import expense_store as store
from core.llm import myt_now
from core.recurring import get_user_items, add_item, remove_item, get_log_time, set_log_time
from core.users import get_user

logger = logging.getLogger(__name__)


@approved_only
async def add_recurring(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if len(context.args) < 3:
        await update.message.reply_text("Usage: /addrecurring <name> <amount> <day>\nExample: /addrecurring gym 108 1")
        return
    name = context.args[0]
    try:
        amount = float(context.args[1])
        day = int(context.args[2])
    except ValueError:
        await update.message.reply_text("⚠️ Amount must be a number and day must be an integer.")
        return
    if amount <= 0:
        await update.message.reply_text("⚠️ Amount must be positive.")
        return
    if not (1 <= day <= 28):
        await update.message.reply_text("⚠️ Day must be between 1 and 28 (to be safe for short months).")
        return
    if not add_item(telegram_id, name, amount, day):
        await update.message.reply_text(f"⚠️ A recurring item named '{name}' already exists.")
        return
    await update.message.reply_text(
        f"✅ Added: {name.capitalize()} RM{amount:.2f} on day {day} of every month"
    )


@approved_only
async def list_recurring(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    items = get_user_items(telegram_id)
    if not items:
        await update.message.reply_text("No recurring expenses set. Use /addrecurring to add one.")
        return
    lines = ["📋 Your Recurring Expenses:"]
    for i, item in enumerate(items, 1):
        lines.append(f"{i}. {item['name'].capitalize()} — RM{item['amount']:.2f} (day {item['day']})")
    utc_h, utc_m = map(int, get_log_time(telegram_id).split(":"))
    myt_hour = (utc_h + 8) % 24
    period = "AM" if myt_hour < 12 else "PM"
    display_hour = myt_hour % 12 or 12
    lines.append(f"⏰ Auto-logs at {display_hour}:{utc_m:02d} {period} MYT")
    await update.message.reply_text("\n".join(lines))


@approved_only
async def del_recurring(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not context.args:
        await update.message.reply_text("Usage: /delrecurring <name>")
        return
    name = context.args[0]
    if not remove_item(telegram_id, name):
        await update.message.reply_text(f"⚠️ No recurring item named '{name}' found.")
        return
    await update.message.reply_text(f"✅ Removed: {name.capitalize()}")


def schedule_recurring_job(job_queue, telegram_id: int):
    """(Re)schedule the daily recurring-expense check for one user."""
    for job in job_queue.get_jobs_by_name(f"recurring_{telegram_id}"):
        job.schedule_removal()
    utc_h, utc_m = map(int, get_log_time(telegram_id).split(":"))
    job_queue.run_daily(
        run_recurring_check,
        time=dtime(hour=utc_h, minute=utc_m),
        data=telegram_id,
        name=f"recurring_{telegram_id}"
    )


@approved_only
async def set_recurring_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not context.args:
        await update.message.reply_text("Usage: /setrecurringtime <HH:MM>\nExample: /setrecurringtime 09:00")
        return
    try:
        myt_h, myt_m = map(int, context.args[0].split(":"))
        assert 0 <= myt_h <= 23 and 0 <= myt_m <= 59
    except (ValueError, AssertionError):
        await update.message.reply_text("⚠️ Invalid time. Use HH:MM format, e.g. 09:00")
        return
    utc_h = (myt_h - 8) % 24
    set_log_time(telegram_id, f"{utc_h:02d}:{myt_m:02d}")
    schedule_recurring_job(context.job_queue, telegram_id)
    period = "AM" if myt_h < 12 else "PM"
    display_hour = myt_h % 12 or 12
    await update.message.reply_text(f"✅ Auto-log time set to {display_hour}:{myt_m:02d} {period} MYT")


async def run_recurring_check(context: ContextTypes.DEFAULT_TYPE):
    telegram_id = context.job.data
    user_info = get_user(telegram_id)
    if not user_info or not user_info.get("approved") or not user_info.get("sheet_id"):
        return

    today = myt_now()
    today_day = today.day
    target_date = today.strftime("%Y-%m-%d")

    items = [item for item in get_user_items(telegram_id) if item["day"] == today_day]
    if not items:
        return

    remarks = ", ".join(f"{item['name']}({item['amount']})" for item in items)
    total_amount = round(sum(item["amount"] for item in items), 2)
    parsed = {"other": total_amount, "remarks": remarks}

    try:
        await asyncio.to_thread(store.save_day, user_info["sheet_id"], parsed, target_date, {"other": "add"})
    except Exception as e:
        logger.error(f"Recurring auto-log failed for {telegram_id}: {e}", exc_info=True)
        return

    if len(items) == 1:
        item = items[0]
        text = f"✅ Auto-logged: {item['name']} RM{item['amount']:.2f}"
    else:
        lines = ["✅ Auto-logged today:"]
        lines += [f"• {item['name']}: RM{item['amount']:.2f}" for item in items]
        text = "\n".join(lines)

    await context.bot.send_message(chat_id=telegram_id, text=text)
