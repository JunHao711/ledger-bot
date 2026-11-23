"""Migration 004: the expenses table accepts what the bot needs and refuses what would corrupt the money history."""
from decimal import Decimal

import psycopg2

from tests.test_migrations import MigrationTestCase, one
from core.database import run_migrations


class ExpensesTable(MigrationTestCase):
    def setUp(self):
        super().setUp()
        run_migrations(self.conn)
        self.cur = self.conn.cursor()
        self.cur.execute("INSERT INTO users (telegram_id, username, full_name, approved) VALUES (1,'a','A',true)")
        self.conn.commit()

    def refused(self, sql, params=()):
        with self.assertRaises(psycopg2.Error):
            self.cur.execute(sql, params)
        self.conn.rollback()

    def test_a_day_defaults_to_zero_amounts_and_empty_remarks(self):
        self.cur.execute("INSERT INTO expenses (telegram_id, day) VALUES (1, '2026-12-01')")
        self.cur.execute("SELECT breakfast, lunch, dinner, other, remarks FROM expenses")
        self.assertEqual(self.cur.fetchone(), (Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), ""))

    def test_amounts_are_exact_to_the_cent(self):
        self.cur.execute("INSERT INTO expenses (telegram_id, day, other) VALUES (1, '2025-01-31', 373.34)")
        self.assertEqual(one(self.conn, "SELECT other = 373.34 FROM expenses"), True)   # no 373.34000000000003

    def test_one_row_per_user_per_day(self):
        self.cur.execute("INSERT INTO expenses (telegram_id, day) VALUES (1, '2026-12-01')")
        self.refused("INSERT INTO expenses (telegram_id, day) VALUES (1, '2026-12-01')")

    def test_negative_amounts_and_unknown_users_are_refused(self):
        for field in ("breakfast", "lunch", "dinner", "other"):
            self.refused(f"INSERT INTO expenses (telegram_id, day, {field}) VALUES (1, '2026-12-01', -1)")
        self.refused("INSERT INTO expenses (telegram_id, day) VALUES (999, '2026-12-01')")

    def test_a_user_with_expenses_cannot_be_deleted(self):
        self.cur.execute("INSERT INTO expenses (telegram_id, day, lunch) VALUES (1, '2026-12-01', 8)")
        self.conn.commit()
        self.refused("DELETE FROM users WHERE telegram_id = 1")                          # the money history survives
        self.assertEqual(one(self.conn, "SELECT count(*) FROM expenses"), 1)
        self.cur.execute("DELETE FROM expenses WHERE telegram_id = 1")                   # explicit removal first is allowed
        self.cur.execute("DELETE FROM users WHERE telegram_id = 1")
        self.conn.commit()
