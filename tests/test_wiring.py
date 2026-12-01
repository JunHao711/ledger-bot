"""main.build_app(): is every command registered, and are the right scheduled jobs created?
The expected command list was copied from the ORIGINAL main.py before the refactor (20 commands).
"""
import unittest

from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler

import main
from core import users
from core.database import db_cursor, init_db

TEST_USER = -3

EXPECTED_COMMANDS = [
    "start", "users", "approve", "reject", "guide", "status", "addrecurring", "listrecurring",
    "delrecurring", "setrecurringtime", "model", "undo", "remind", "listreminders", "reminders", "delreminder",
    "addweekly", "listweekly", "delweekly", "linkwhatsapp", "remindwa", "addweeklywa",
    "addmonthly", "addmonthlywa",
    "addcontact", "contacts", "delcontact", "groups", "addgroup", "weblogin", "weblogout",
]


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id = %s", (TEST_USER,))


class Wiring(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        users.add_pending_user(TEST_USER, "tester", "Test User")
        users.approve_user(TEST_USER)
        self.app = main.build_app()

    def tearDown(self):
        wipe()

    def test_all_commands_registered_in_order(self):
        handlers = [h for group in self.app.handlers.values() for h in group]
        commands = [sorted(h.commands)[0] for h in handlers if isinstance(h, CommandHandler)]
        self.assertEqual(commands, EXPECTED_COMMANDS)
        self.assertEqual(sum(isinstance(h, MessageHandler) for h in handlers), 1)
        buttons = [h for h in handlers if isinstance(h, CallbackQueryHandler)]
        self.assertEqual(len(buttons), 4)
        for data in ("rem_save:ab12", "rem_cancel:ab12", "rem_del:ab12", "rem_nodel:ab12"):
            self.assertTrue(buttons[0].pattern.match(data), data)               # the reminder buttons come first...
        self.assertFalse(buttons[0].pattern.match("save_confirm"))              # ...and leave every other button alone
        self.assertTrue(buttons[1].pattern.match("cont_del:ab12") and buttons[1].pattern.match("cont_keep:ab12"))
        self.assertTrue(buttons[2].pattern.match("usr_del:ab12") and buttons[2].pattern.match("usr_keep:ab12"))
        self.assertFalse(buttons[1].pattern.match("wa_save:ab12"))                  # /setwhatsapp and its buttons are gone
        self.assertIsNone(buttons[3].pattern)                                   # then the general button handler

    def test_errors_in_handlers_are_handled_in_one_place(self):
        self.assertEqual(len(self.app.error_handlers), 1)

    def test_scheduled_jobs(self):
        jq = self.app.job_queue
        [tick] = jq.get_jobs_by_name("reminder_tick")                          # ONE job serves every reminder
        self.assertEqual(tick.job.trigger.interval.total_seconds(), 60)
        [tasks] = jq.get_jobs_by_name("bot_tasks")                              # the website's mailbox
        self.assertEqual(tasks.trigger.interval.total_seconds(), 10)
        [health] = jq.get_jobs_by_name("whatsapp_health")                       # one connection check for WhatsApp
        self.assertEqual(health.trigger.interval.total_seconds(), 300)
        self.assertEqual(len(jq.get_jobs_by_name("daily_reminders")), 0)       # the old daily job is gone
        self.assertEqual(len(jq.get_jobs_by_name(f"recurring_{TEST_USER}")), 1)  # monthly subscriptions are unchanged


if __name__ == "__main__":
    unittest.main()
