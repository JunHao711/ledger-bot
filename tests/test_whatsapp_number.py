"""Migration 005 (users.whatsapp_number) and the prompt that now carries a reminder channel."""
import unittest

import psycopg2

from core.database import run_migrations
from core.llm import get_prompt
from tests.test_migrations import MigrationTestCase, one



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


class Prompt(unittest.TestCase):
    def test_the_prompt_still_formats_and_knows_about_the_channel(self):
        text = get_prompt()                                                # a stray { } would raise here and break EVERY message
        self.assertIn('"reminder_channel"', text)
        self.assertIn('"reminder_recipient"', text)
        self.assertIn("提醒Mom", text)
        self.assertIn("whatsapp", text)
        self.assertNotIn("{today}", text)
