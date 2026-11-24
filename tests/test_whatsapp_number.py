"""Migration 005 (users.whatsapp_number) and the prompt that now carries a reminder channel."""
import unittest

import psycopg2

from core import users
from core.database import db_cursor, init_db, run_migrations
from core.llm import get_prompt
from tests.test_migrations import MigrationTestCase, one

U = -72


class WhatsAppNumberColumn(MigrationTestCase):
    def setUp(self):
        super().setUp()
        run_migrations(self.conn)
        self.cur = self.conn.cursor()
        self.cur.execute("INSERT INTO users (telegram_id, username, full_name, approved) VALUES (1, 'a', 'A', true)")
        self.conn.commit()

    def number(self):
        return one(self.conn, "SELECT whatsapp_number FROM users WHERE telegram_id = 1")

    def test_a_new_user_has_no_number_and_a_valid_one_is_stored_as_digits(self):
        self.assertIsNone(self.number())
        for ok in ("60123456789", "6591234567", "12345678", "123456789012345"):
            self.cur.execute("UPDATE users SET whatsapp_number = %s WHERE telegram_id = 1", (ok,))
            self.conn.commit()
            self.assertEqual(self.number(), ok)

    def test_anything_that_is_not_8_to_15_digits_is_refused_by_the_database(self):
        for bad in ("+60123456789", "60 123 456 789", "abc", "1234567", "1234567890123456", ""):
            with self.assertRaises(psycopg2.Error, msg=repr(bad)):
                self.cur.execute("UPDATE users SET whatsapp_number = %s WHERE telegram_id = 1", (bad,))
            self.conn.rollback()
        self.assertIsNone(self.number())

    def test_existing_data_is_untouched_by_the_new_column(self):
        self.assertEqual(one(self.conn, "SELECT full_name FROM users WHERE telegram_id = 1"), "A")


class UserFunctions(unittest.TestCase):
    def setUp(self):
        init_db()
        self.wipe()
        users.add_pending_user(U, "w", "W")
        self.addCleanup(self.wipe)

    @staticmethod
    def wipe():
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM users WHERE telegram_id = %s", (U,))

    def test_set_get_and_clear(self):
        self.assertIsNone(users.get_whatsapp_number(U))
        users.set_whatsapp_number(U, "60123456789")
        self.assertEqual(users.get_whatsapp_number(U), "60123456789")
        users.set_whatsapp_number(U, None)
        self.assertIsNone(users.get_whatsapp_number(U))
        self.assertIsNone(users.get_whatsapp_number(-999))                 # unknown user: no number, no error

    def test_anybody_using_whatsapp(self):
        users.set_whatsapp_number(U, "60123456789")
        self.assertTrue(users.any_whatsapp_number())
        users.set_whatsapp_number(U, None)
        with db_cursor() as cur:
            cur.execute("SELECT count(*) FROM users WHERE whatsapp_number IS NOT NULL")
            others = cur.fetchone()[0]
        self.assertEqual(users.any_whatsapp_number(), others > 0)       # only other users can keep it True


class Prompt(unittest.TestCase):
    def test_the_prompt_still_formats_and_knows_about_the_channel(self):
        text = get_prompt()                                                # a stray { } would raise here and break EVERY message
        self.assertIn('"reminder_channel"', text)
        self.assertIn('"reminder_recipient"', text)
        self.assertIn("提醒Mom", text)
        self.assertIn("whatsapp", text)
        self.assertNotIn("{today}", text)
