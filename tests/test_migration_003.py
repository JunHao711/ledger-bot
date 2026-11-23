"""Migrations 002 + 003 on a throw-away database that already contains OLD-style data (what production has):
the old reminder tables must be copied into reminder_rules correctly and left untouched."""
from datetime import date, timedelta

from tests.test_migrations import MigrationTestCase, one
from core.database import MIGRATIONS_DIR, run_migrations


class CopyOldReminders(MigrationTestCase):
    def setUp(self):
        super().setUp()
        cur = self.conn.cursor()
        cur.execute((MIGRATIONS_DIR / "001_baseline.sql").read_text(encoding="utf-8"))
        today = date.today()
        far = today + timedelta(days=60)
        near = today + timedelta(days=2)
        past = today - timedelta(days=3)
        cur.execute("INSERT INTO users VALUES (1,'a','A',true,'s'), (2,'b','B',true,NULL), (3,'c','C',false,NULL)")
        cur.execute("INSERT INTO reminders (id, telegram_id, description, date, notified_3days, notified_1day) VALUES "
                    "('r1', 1, 'far', %s, false, false), ('not-a-uuid', 1, 'near', %s, true, false), "
                    "('r3', 2, 'sent both', %s, true, true), ('r4', 1, 'expired', %s, true, true)",
                    (far, near, near, past))
        # 23:30 UTC = 07:30 Malaysia: the case the old engine got wrong by a day
        cur.execute("INSERT INTO weekly_reminders (id, telegram_id, message, weekdays, hour_utc, minute_utc) VALUES "
                    "('w1', 1, 'parking', '{0,4}', 23, 30), ('w2', 2, 'stretch', '{0,1,2,3,4}', 1, 0)")
        self.conn.commit()
        self.applied = run_migrations(self.conn)

    def rules(self, where=""):
        cur = self.conn.cursor()
        cur.execute("SELECT telegram_id, kind, message, time_of_day, once_date, weekdays, lunar_days, lead_days, "
                    "last_fired_at, next_fire_at, channel, enabled FROM reminder_rules " + where + " ORDER BY created_at")
        return cur.fetchall()

    def test_applied_in_order(self):
        self.assertEqual(self.applied[:3], ["001_baseline", "002_reminder_rules", "003_copy_old_reminders"])

    def test_one_off_reminders_keep_their_old_behaviour(self):
        today = date.today()
        rows = self.rules("WHERE kind = 'once'")
        self.assertEqual([r[2] for r in rows], ["near", "sent both", "far"])      # expired one is not copied, order = by date
        near, both, far = rows
        for r in rows:
            self.assertEqual((r[3].hour, r[3].minute), (9, 0))                    # old engine reminded at 09:00
            self.assertEqual(r[7], [1, 3])                                        # 3 days and 1 day before
            self.assertEqual(r[10], "telegram")
            self.assertIsNone(r[9])                                               # next_fire_at is filled in by the engine
        self.assertIsNone(far[8])                                                 # nothing sent yet
        self.assertEqual(near[8].astimezone().date() >= today - timedelta(days=2), True)  # the 3-day one was already sent
        self.assertGreater(both[8], near[8])                                      # 1-day already sent -> later last_fired_at

    def test_weekly_reminders_get_malaysia_time(self):
        rows = self.rules("WHERE kind = 'weekly'")
        self.assertEqual([(r[2], r[3].hour, r[3].minute, r[5], r[7]) for r in rows],
                         [("parking", 7, 30, [0, 4], [0]), ("stretch", 9, 0, [0, 1, 2, 3, 4], [0])])

    def test_lunar_rule_for_every_approved_user_only(self):
        rows = self.rules("WHERE kind = 'lunar'")
        self.assertEqual([r[0] for r in rows], [1, 2])                            # user 3 is not approved
        for r in rows:
            self.assertEqual((r[6], r[7], r[3].hour), ([1, 15], [1, 3], 9))

    def test_old_tables_and_new_deliveries(self):
        self.assertEqual(one(self.conn, "select count(*) from reminders"), 4)
        self.assertEqual(one(self.conn, "select count(*) from weekly_reminders"), 2)
        self.assertEqual(one(self.conn, "select count(*) from deliveries"), 0)

    def test_table_rules_reject_nonsense(self):
        import psycopg2
        cur = self.conn.cursor()
        for bad in ("(1,'weekly','x','09:00',NULL,'{7}')", "(1,'weekly','x','09:00',NULL,'{}')",
                    "(1,'once','x','09:00',NULL,NULL)", "(1,'bogus','x','09:00',NULL,NULL)"):
            with self.assertRaises(psycopg2.errors.CheckViolation, msg=bad):
                cur.execute("INSERT INTO reminder_rules (telegram_id, kind, message, time_of_day, once_date, weekdays) "
                            "VALUES " + bad)
            self.conn.rollback()
        with self.assertRaises(psycopg2.errors.CheckViolation):
            cur.execute("INSERT INTO reminder_rules (telegram_id, kind, message, time_of_day, lunar_days) "
                        "VALUES (1,'lunar','x','09:00','{31}')")
        self.conn.rollback()
        with self.assertRaises(psycopg2.errors.CheckViolation):
            cur.execute("INSERT INTO reminder_rules (telegram_id, kind, message, time_of_day, once_date, lead_days) "
                        "VALUES (1,'once','x','09:00', '2099-01-01', '{-1}')")
        self.conn.rollback()


if __name__ == "__main__":
    import unittest
    unittest.main()
