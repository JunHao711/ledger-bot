"""Command handlers end to end against the local test database. Telegram objects are fakes.
Covers the two access-check decorators and the reminder / recurring commands that only need the database.
"""
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

from bot import admin, guide, recurring, reminders
from bot.common import admin_only
from config import ADMIN_TELEGRAM_ID
from core import users
from core.database import db_cursor, init_db
from core.llm import myt_now
from core.reminders.once import list_reminders
from core.reminders.weekly import list_weekly_reminders

OK_USER = -4      # approved fake user
NOT_OK_USER = -5  # known but not approved
NOT_APPROVED_TEXT = "⛔ You are not approved to use this bot."


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (OK_USER, NOT_OK_USER))


def fake(user_id, *args):
    update = MagicMock()
    update.effective_user.id = user_id
    update.message.reply_text = AsyncMock()
    context = MagicMock()
    context.args = list(args)
    context.bot.send_message = AsyncMock()
    context.job_queue.get_jobs_by_name.return_value = []
    return update, context


def reply(update):
    return update.message.reply_text.call_args.args[0]


class Handlers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        users.add_pending_user(OK_USER, "ok", "Ok User")
        users.approve_user(OK_USER, "sheet-x")
        users.add_pending_user(NOT_OK_USER, "no", "No User")

    def tearDown(self):
        wipe()

    # ── the two doors ──
    async def test_not_approved_is_stopped_before_the_handler_runs(self):
        for handler in (reminders.remind, reminders.add_weekly, recurring.add_recurring, guide.guide):
            update, context = fake(NOT_OK_USER, "2099-12-31", "something")
            await handler(update, context)
            self.assertEqual(reply(update), NOT_APPROVED_TEXT, handler.__name__)
        self.assertEqual(list_reminders(NOT_OK_USER), [])

    async def test_admin_only_ignores_everyone_else_silently(self):
        update, context = fake(OK_USER)
        await admin.list_users(update, context)
        update.message.reply_text.assert_not_called()
        update, context = fake(ADMIN_TELEGRAM_ID)
        await admin.list_users(update, context)
        self.assertIn("User List", reply(update))

    async def test_decorators_keep_the_function_name(self):
        self.assertEqual(reminders.remind.__name__, "remind")
        self.assertEqual(admin_only(lambda: None).__name__, "<lambda>")

    # ── one-off reminders ──
    async def test_one_off_reminder_lifecycle(self):
        update, context = fake(OK_USER, "2099-12-31", "pay", "water", "bill")
        await reminders.remind(update, context)
        self.assertIn("Reminder set: *pay water bill*", reply(update))
        self.assertEqual([r["description"] for r in list_reminders(OK_USER)], ["pay water bill"])

        update, context = fake(OK_USER)
        await reminders.show_reminders(update, context)
        self.assertIn("pay water bill", reply(update))

        update, context = fake(OK_USER, "1")
        await reminders.del_reminder(update, context)
        self.assertEqual(list_reminders(OK_USER), [])

    async def test_one_off_reminder_rejects_past_and_bad_dates(self):
        for date_text, expected in (("2000-01-01", "not in the future"), ("nonsense", "Invalid date")):
            update, context = fake(OK_USER, date_text, "x")
            await reminders.remind(update, context)
            self.assertIn(expected, reply(update))
        self.assertEqual(list_reminders(OK_USER), [])

    async def test_daily_job_sends_the_3_day_reminder(self):
        due = (myt_now().date() + timedelta(days=3)).isoformat()
        update, context = fake(OK_USER, due, "renew passport")
        await reminders.remind(update, context)
        _, job_context = fake(OK_USER)
        await reminders.run_daily_reminders(job_context)
        sent = [(c.kwargs["chat_id"], c.kwargs["text"]) for c in job_context.bot.send_message.call_args_list]
        self.assertTrue(any(chat == OK_USER and "renew passport" in text and "in 3 days" in text for chat, text in sent), sent)

    # ── weekly reminders ──
    async def test_weekly_reminder_lifecycle_and_schedule(self):
        update, context = fake(OK_USER, "09:30", "mon-fri", "parking", "fee")
        await reminders.add_weekly(update, context)
        self.assertIn("Weekly reminder set!", reply(update))
        [stored] = list_weekly_reminders(OK_USER)
        self.assertEqual((stored["message"], stored["weekdays"], stored["hour_utc"], stored["minute_utc"]),
                         ("parking fee", [0, 1, 2, 3, 4], 1, 30))  # 09:30 MYT = 01:30 UTC
        job = context.job_queue.run_daily.call_args
        self.assertEqual(job.kwargs["days"], (1, 2, 3, 4, 5))  # our 0=Mon..6=Sun -> PTB 0=Sun..6=Sat
        self.assertEqual(job.kwargs["data"], {"telegram_id": OK_USER, "message": "parking fee"})

        update, context = fake(OK_USER, "10:00", "daily", "PARKING FEE")  # same text, different case
        await reminders.add_weekly(update, context)
        self.assertIn("already exists", reply(update))

        update, context = fake(OK_USER)
        await reminders.list_weekly(update, context)
        self.assertIn("1. parking fee — Mon, Tue, Wed, Thu, Fri 09:30 MYT", reply(update))

        update, context = fake(OK_USER, "1")
        await reminders.del_weekly(update, context)
        self.assertEqual(list_weekly_reminders(OK_USER), [])

    async def test_weekly_reminder_bad_input(self):
        for args, expected in ((("25:00", "mon", "x"), "Invalid time"), (("09:00", "blah", "x"), "Couldn't understand days")):
            update, context = fake(OK_USER, *args)
            await reminders.add_weekly(update, context)
            self.assertIn(expected, reply(update))

    # ── recurring expenses ──
    async def test_recurring_lifecycle(self):
        update, context = fake(OK_USER, "gym", "108", "1")
        await recurring.add_recurring(update, context)
        self.assertIn("Added: Gym RM108.00 on day 1", reply(update))
        update, context = fake(OK_USER)
        await recurring.list_recurring(update, context)
        self.assertIn("Gym — RM108.00 (day 1)", reply(update))
        update, context = fake(OK_USER, "gym", "5", "40")  # day out of range
        await recurring.add_recurring(update, context)
        self.assertIn("between 1 and 28", reply(update))
        update, context = fake(OK_USER, "GYM")
        await recurring.del_recurring(update, context)
        self.assertIn("Removed", reply(update))


if __name__ == "__main__":
    unittest.main()
