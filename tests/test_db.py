"""Database tests against the LOCAL test Postgres (docker-compose.test.yml).
config.py refuses to start in test mode unless DATABASE_URL is a local database.
"""
import unittest

# --- imports (the only lines that change when files move) ---
from core.database import init_db, db_cursor
from core import users
from core import recurring
from core.reminders import service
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
        users.approve_user(TEST_USER)
        self.assertTrue(users.is_approved(TEST_USER))
        self.assertEqual(users.get_user(TEST_USER), {"username": "tester", "full_name": "Test User", "approved": True})
        self.assertIn(str(TEST_USER), users.get_all_users())
        users.reject_user(TEST_USER)
        self.assertIsNone(users.get_user(TEST_USER))

    def test_an_approved_user_gets_the_lunar_reminder_exactly_once(self):
        users.add_pending_user(TEST_USER, "tester", "Test User")
        self.assertEqual(service.list_for(TEST_USER), [])                     # pending users have none
        users.approve_user(TEST_USER)
        users.approve_user(TEST_USER)                               # approving again must not add another
        [rule] = service.list_for(TEST_USER)
        self.assertEqual((rule["kind"], rule["lunar_days"], rule["lead_days"]), ("lunar", [1, 15], [1, 3]))
        users.reject_user(TEST_USER)
        self.assertEqual(service.list_for(TEST_USER), [])                      # removed together with the user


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


if __name__ == "__main__":
    unittest.main()
