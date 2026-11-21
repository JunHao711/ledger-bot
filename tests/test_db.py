"""Database tests against the LOCAL test Postgres (docker-compose.test.yml).
config.py refuses to start in test mode unless DATABASE_URL is a local database.
"""
import subprocess
import sys
import unittest

# --- imports (the only lines that change when files move) ---
from core.database import init_db, db_cursor
from core import users
from core import recurring
# -------------------------------------------------------------

TEST_USER = -2  # fake user id used only by these tests


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id = %s", (TEST_USER,))  # cascades to the other tables


class Users(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()

    def tearDown(self):
        wipe()

    def test_approval_flow(self):
        self.assertFalse(users.is_approved(TEST_USER))
        self.assertFalse(users.is_pending(TEST_USER))
        users.add_pending_user(TEST_USER, "tester", "Test User")
        self.assertTrue(users.is_pending(TEST_USER))
        self.assertFalse(users.is_approved(TEST_USER))
        users.approve_user(TEST_USER, "sheet-123")
        self.assertTrue(users.is_approved(TEST_USER))
        self.assertEqual(users.get_user(TEST_USER)["sheet_id"], "sheet-123")
        self.assertIn(str(TEST_USER), users.get_all_users())
        users.reject_user(TEST_USER)
        self.assertIsNone(users.get_user(TEST_USER))


class Recurring(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        users.add_pending_user(TEST_USER, "tester", "Test User")

    def tearDown(self):
        wipe()

    def test_items(self):
        self.assertTrue(recurring.add_item(TEST_USER, "Gym", 108, 1))
        self.assertFalse(recurring.add_item(TEST_USER, "gym", 50, 2))  # same name, different case
        self.assertEqual(recurring.get_user_items(TEST_USER), [{"name": "Gym", "amount": 108.0, "day": 1}])
        self.assertTrue(recurring.remove_item(TEST_USER, "GYM"))
        self.assertFalse(recurring.remove_item(TEST_USER, "gym"))

    def test_log_time(self):
        self.assertEqual(recurring.get_log_time(TEST_USER), "00:00")
        recurring.set_log_time(TEST_USER, "01:30")
        self.assertEqual(recurring.get_log_time(TEST_USER), "01:30")


class ModuleSelfTests(unittest.TestCase):
    """reminders and weekly reminders keep their own built-in self-test (python <file>); run them as a subprocess."""

    def run_selftest(self, *cmd):
        done = subprocess.run([sys.executable, *cmd], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(done.stdout.strip().endswith("ok"), done.stdout)

    def test_reminders(self):
        self.run_selftest("-m", "core.reminders.once")

    def test_weekly_reminders(self):
        self.run_selftest("-m", "core.reminders.weekly")


if __name__ == "__main__":
    unittest.main()
