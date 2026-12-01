"""Entry point: python main.py

Where things live:
  bot/   everything that talks to Telegram (commands, buttons, scheduled jobs)
  core/  data and logic that knows nothing about Telegram (database, users, expenses, reminders, LLM)
"""
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, CallbackQueryHandler, filters

from bot.admin import start, list_users, approve, reject, handle_reject_callback, model_command, status
from bot.expenses import handle_message, handle_callback, undo
from bot.guide import guide
from bot.web import web_login, web_logout
from bot.tasks import run_bot_tasks, EVERY as TASK_EVERY
from bot.contacts import add_contact, list_contacts, del_contact, handle_contact_callback, groups, add_group
from bot.whatsapp import link_whatsapp, whatsapp_health, HEALTH_EVERY
from bot.recurring import (
    add_recurring, list_recurring, del_recurring, set_recurring_time, schedule_recurring_job
)
from bot.reminders import (
    remind, remind_wa, show_reminders, del_reminder, add_weekly, add_weekly_wa, list_weekly, del_weekly,
    add_monthly, add_monthly_wa, handle_reminder_callback, reminder_tick
)
from bot.common import on_error
from config import TELEGRAM_BOT_TOKEN
from core.database import init_db
from core.users import get_all_users

COMMANDS = [
    ("start", start),
    ("users", list_users),
    ("approve", approve),
    ("reject", reject),
    ("guide", guide),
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
    ("linkwhatsapp", link_whatsapp),
    ("remindwa", remind_wa),
    ("addweeklywa", add_weekly_wa),
    ("addmonthly", add_monthly),
    ("addmonthlywa", add_monthly_wa),
    ("addcontact", add_contact),
    ("contacts", list_contacts),
    ("delcontact", del_contact),
    ("groups", groups),
    ("addgroup", add_group),
    ("weblogin", web_login),
    ("weblogout", web_logout),
]


def build_app():
    """Create the Telegram app, register every handler and schedule every job. Needs the database tables to exist."""
    # generous timeouts: on a slow connection the default 5 seconds gives up too early and the user gets no reply
    app = (ApplicationBuilder().token(TELEGRAM_BOT_TOKEN)
           .connect_timeout(20).read_timeout(20).write_timeout(20).pool_timeout(20)
           .get_updates_connect_timeout(20).get_updates_pool_timeout(20)
           .build())
    app.add_error_handler(on_error)

    # call if contain defined commands
    for name, handler in COMMANDS:
        app.add_handler(CommandHandler(name, handler)) 

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)) # call if normal text
    # buttons: the reminder Save/Cancel buttons first (callback data starts with rem_), then every other button
    app.add_handler(CallbackQueryHandler(handle_reminder_callback, pattern=r"^rem_(save|cancel|del|nodel):"))
    app.add_handler(CallbackQueryHandler(handle_contact_callback, pattern=r"^cont_(del|keep):"))   # /delcontact confirmation
    app.add_handler(CallbackQueryHandler(handle_reject_callback, pattern=r"^usr_(del|keep):"))   # /reject confirmation
    app.add_handler(CallbackQueryHandler(handle_callback)) # call if press button

    for uid, info in get_all_users().items():
        if info.get("approved"):
            schedule_recurring_job(app.job_queue, int(uid))

    # ALL reminders (one-off, weekly, lunar): one job that checks the database every minute and sends what is due.
    # Nothing is kept in memory, so a restart loses nothing (see core/reminders/engine.py).
    app.job_queue.run_repeating(reminder_tick, interval=60, first=5, name="reminder_tick")
    # WhatsApp connection: heal what can be healed, warn the admin on Telegram when it stays down (see bot/whatsapp.py).
    # What the website asked the bot to do (approve / remove a person, reschedule bills) + the heartbeat it shows (bot/tasks.py).
    app.job_queue.run_repeating(run_bot_tasks, interval=TASK_EVERY, first=5, name="bot_tasks")
    app.job_queue.run_repeating(whatsapp_health, interval=HEALTH_EVERY, first=60, name="whatsapp_health")
    return app


def main():
    init_db()
    app = build_app()
    print("🤖 Bot is running...")
    app.run_polling(bootstrap_retries=-1)   # if Telegram is unreachable at start, keep trying instead of exiting


if __name__ == "__main__":
    main()
