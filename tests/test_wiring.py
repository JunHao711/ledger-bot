"""main.build_app(): is every command registered, and are the right scheduled jobs created?
The expected command list was copied from the ORIGINAL main.py before the refactor (20 commands).
"""
import unittest

from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler

import main
from core import users
from core.database import db_cursor, init_db
from core.reminders.weekly import add_weekly_reminder

TEST_USER = -3

EXPECTED_COMMANDS = [
    "start", "users", "approve", "reject", "guide", "setsheet", "status", "addrecurring", "listrecurring",
    "delrecurring", "setrecurringtime", "model", "undo", "remind", "listreminders", "reminders", "delreminder",
    "addweekly", "listweekly", "delweekly",
]


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id = %s", (TEST_USER,))


class Wiring(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        users.add_pending_user(TEST_USER, "tester", "Test User")
        users.approve_user(TEST_USER, "sheet-x")
        self.weekly_id = add_weekly_reminder(TEST_USER, "parking", [0, 1, 2, 3, 4], 1, 30)
        self.app = main.build_app()

    def tearDown(self):
        wipe()

    def test_all_commands_registered_in_order(self):
        handlers = [h for group in self.app.handlers.values() for h in group]
        commands = [sorted(h.commands)[0] for h in handlers if isinstance(h, CommandHandler)]
        self.assertEqual(commands, EXPECTED_COMMANDS)
        self.assertEqual(sum(isinstance(h, MessageHandler) for h in handlers), 1)
        self.assertEqual(sum(isinstance(h, CallbackQueryHandler) for h in handlers), 1)

    def test_scheduled_jobs(self):
        jq = self.app.job_queue
        self.assertEqual(len(jq.get_jobs_by_name("daily_reminders")), 1)
        self.assertEqual(len(jq.get_jobs_by_name(f"recurring_{TEST_USER}")), 1)
        self.assertEqual(len(jq.get_jobs_by_name(f"weekly_{TEST_USER}_{self.weekly_id}")), 1)


if __name__ == "__main__":
    unittest.main()
