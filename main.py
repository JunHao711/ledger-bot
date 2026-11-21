"""Entry point: python main.py

Where things live:
  bot/   everything that talks to Telegram (commands, buttons, scheduled jobs)
  core/  data and logic that knows nothing about Telegram (database, users, reminders, Google Sheets, LLM)
"""
from datetime import time as dtime

from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, CallbackQueryHandler, filters

from bot.admin import start, list_users, approve, reject, set_sheet, model_command, status
from bot.expenses import handle_message, handle_callback, undo
from bot.guide import guide
from bot.recurring import (
    add_recurring, list_recurring, del_recurring, set_recurring_time, schedule_recurring_job
)
from bot.reminders import (
    remind, show_reminders, del_reminder, add_weekly, list_weekly, del_weekly,
    run_daily_reminders, schedule_weekly_reminder_job
)
from config import TELEGRAM_BOT_TOKEN
from core.database import init_db
from core.reminders.weekly import load_all as load_all_weekly_reminders
from core.users import get_all_users

COMMANDS = [
    ("start", start),
    ("users", list_users),
    ("approve", approve),
    ("reject", reject),
    ("guide", guide),
    ("setsheet", set_sheet),
    ("status", status),
    ("addrecurring", add_recurring),
    ("listrecurring", list_recurring),
    ("delrecurring", del_recurring),
    ("setrecurringtime", set_recurring_time),
    ("model", model_command),
    ("undo", undo),
    ("remind", remind),
    ("listreminders", show_reminders),
    ("reminders", show_reminders),
    ("delreminder", del_reminder),
    ("addweekly", add_weekly),
    ("listweekly", list_weekly),
    ("delweekly", del_weekly),
]


def build_app():
    """Create the Telegram app, register every handler and schedule every job. Needs the database tables to exist."""
    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    # call if contain defined commands
    for name, handler in COMMANDS:
        app.add_handler(CommandHandler(name, handler)) 

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)) # call if normal text
    app.add_handler(CallbackQueryHandler(handle_callback)) # call if press button

    for uid, info in get_all_users().items():
        if info.get("approved"):
            schedule_recurring_job(app.job_queue, int(uid))

    for uid, items in load_all_weekly_reminders().items():
        for reminder in items:
            schedule_weekly_reminder_job(app.job_queue, int(uid), reminder)

    # Lunar + custom reminders: one global job at 01:00 UTC = 9am MYT.
    # ponytail: global rather than folded into the per-user recurring job — that one
    # is only scheduled for users with a linked sheet, and reminders don't need one.
    app.job_queue.run_daily(run_daily_reminders, time=dtime(hour=1), name="daily_reminders")
    return app


def main():
    init_db()
    app = build_app()
    print("🤖 Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
