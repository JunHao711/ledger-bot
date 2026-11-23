"""core.reminders.service: create / list / delete reminders against the LOCAL test database (fake clock)."""
import unittest
from datetime import date, datetime, time, timedelta

from core import users
from core.database import db_cursor, init_db
from core.reminders import service
from core.reminders.schedule import MYT

A, B = -6, -7  # fake users used only by these tests
NOW = datetime(2026, 11, 22, 12, 0, tzinfo=MYT)


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (A, B))  # cascades to the rules


class ServiceTests(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        for uid in (A, B):
            users.add_pending_user(uid, "t", "T")      # not approved on purpose: approval adds a lunar reminder

    def tearDown(self):
        wipe()

    def test_add_once_defaults(self):
        rid = service.add_once(A, "  pay rent ", date(2026, 12, 1), time(9, 30), now=NOW)
        [r] = service.list_for(A)
        self.assertEqual(str(r["id"]), rid)
        self.assertEqual((r["kind"], r["message"], r["channel"], r["lead_days"], r["enabled"]),
                         ("once", "pay rent", "telegram", [0], True))
        self.assertEqual(r["next_fire_at"], datetime(2026, 12, 1, 9, 30, tzinfo=MYT))
        self.assertIsNone(r["last_fired_at"])

    def test_first_fire_skips_past_lead_times(self):
        service.add_once(A, "x", date(2026, 11, 24), time(9, 0), lead_days=(3, 1, 0), now=NOW)
        self.assertEqual(service.list_for(A)[0]["next_fire_at"], datetime(2026, 11, 23, 9, 0, tzinfo=MYT))

    def test_validation(self):
        bad = [
            lambda: service.add_once(A, "x", date(2026, 11, 22), time(9, 0), now=NOW),            # 09:00 today already passed
            lambda: service.add_once(A, "   ", date(2026, 12, 1), time(9, 0), now=NOW),           # empty message
            lambda: service.add_once(A, "x", date(2026, 12, 1), time(9, 0), lead_days=(-1,), now=NOW),
            lambda: service.add_once(A, "x", date(2026, 12, 1), time(9, 0), lead_days=(), now=NOW),
            lambda: service.add_once(A, "x", date(2026, 12, 1), time(9, 0), channel="sms", now=NOW),
            lambda: service.add_weekly(A, "x", [7], time(9, 0), now=NOW),
            lambda: service.add_weekly(A, "x", [], time(9, 0), now=NOW),
            lambda: service.add_lunar(A, "x", [0], time(9, 0), now=NOW),
            lambda: service.add_lunar(A, "x", [31], time(9, 0), now=NOW),
        ]
        for i, call in enumerate(bad):
            with self.assertRaises(ValueError, msg=f"case {i}"):
                call()
        self.assertEqual(service.list_for(A), [])

    def test_weekly_and_lunar(self):
        service.add_weekly(A, "parking", [4, 0, 0], time(7, 0), now=NOW)
        service.add_lunar(A, "", [15, 1], time(9, 0), lead_days=(1, 3), now=NOW + timedelta(seconds=1))  # the list is ordered by creation time
        weekly, lunar = service.list_for(A)
        self.assertEqual((weekly["weekdays"], weekly["lead_days"]), ([0, 4], [0]))
        self.assertEqual(weekly["next_fire_at"], datetime(2026, 11, 23, 7, 0, tzinfo=MYT))
        self.assertEqual((lunar["lunar_days"], lunar["lead_days"], lunar["message"]),
                         ([1, 15], [1, 3], service.DEFAULT_LUNAR_MESSAGE))

    def test_list_order_and_delete_by_number_and_id(self):
        ids = [service.add_once(A, m, date(2026, 12, 1), time(9, 0), now=NOW + timedelta(seconds=i))
               for i, m in enumerate(["first", "second", "third"])]
        self.assertEqual([r["message"] for r in service.list_for(A)], ["first", "second", "third"])
        self.assertEqual(service.delete(A, 2)["message"], "second")
        self.assertEqual(service.delete(A, ids[2])["message"], "third")
        self.assertIsNone(service.delete(A, 5))
        self.assertIsNone(service.delete(A, "not-an-id"))
        self.assertEqual([r["message"] for r in service.list_for(A)], ["first"])

    def test_users_cannot_touch_each_others_reminders(self):
        rid = service.add_once(A, "mine", date(2026, 12, 1), time(9, 0), now=NOW)
        self.assertEqual(service.list_for(B), [])
        self.assertIsNone(service.delete(B, rid))
        self.assertIsNone(service.delete(B, 1))
        self.assertEqual(len(service.list_for(A)), 1)

    def test_finished_reminders_are_not_listed(self):
        service.add_once(A, "done", date(2026, 12, 1), time(9, 0), now=NOW)
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE reminder_rules SET finished_at = now() WHERE telegram_id = %s", (A,))
        self.assertEqual(service.list_for(A), [])

    def test_default_lunar_reminder_is_created_once(self):
        now = datetime(2026, 2, 10, 12, 0, tzinfo=MYT)       # 2026-02-17 is lunar day 1 (see test_schedule)
        rid = service.ensure_default_lunar(A, now=now)
        self.assertIsNotNone(rid)
        self.assertIsNone(service.ensure_default_lunar(A, now=now))
        [r] = service.list_for(A)
        self.assertEqual((r["kind"], r["lunar_days"], r["lead_days"], r["time_of_day"]),
                         ("lunar", [1, 15], [1, 3], time(9, 0)))
        self.assertEqual(r["next_fire_at"], datetime(2026, 2, 14, 9, 0, tzinfo=MYT))    # 3 days before 初一 (2026-02-17)


if __name__ == "__main__":
    unittest.main()
