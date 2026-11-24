"""Migration 006 (contacts + reminder recipients) and core/contacts.py. Local test database only."""
import unittest

import psycopg2

from core import contacts, users
from core.database import db_cursor, init_db, run_migrations
from tests.test_migrations import MigrationTestCase, one

U, V = -61, -62                      # fake users used only by these tests
GROUP = "120363012345678901@g.us"


class Migration006(MigrationTestCase):
    def setUp(self):
        super().setUp()
        run_migrations(self.conn)
        self.cur = self.conn.cursor()
        self.cur.execute("INSERT INTO users (telegram_id, username, full_name, approved) VALUES (1, 'a', 'A', true)")
        self.conn.commit()

    def refused(self, sql, *args):
        with self.assertRaises(psycopg2.Error, msg=args):
            self.cur.execute(sql, args)
        self.conn.rollback()

    def contact(self, name, kind, target):
        self.cur.execute("INSERT INTO contacts (telegram_id, name, kind, target) VALUES (1, %s, %s, %s)", (name, kind, target))
        self.conn.commit()

    def test_people_and_groups_are_accepted(self):
        self.contact("Mom", "person", "60123456789")
        self.contact("家人群", "group", GROUP)
        self.contact("Old", "group", "60123456789-1600000000@g.us")
        self.assertEqual(one(self.conn, "SELECT count(*) FROM contacts"), 3)

    def test_the_database_refuses_bad_names(self):
        sql = "INSERT INTO contacts (telegram_id, name, kind, target) VALUES (1, %s, 'person', '60123456789')"
        for bad in ("", "two words", "tab\tname", "x" * 31, "0123456789", "+60-12", "(60)"):
            self.refused(sql, bad)
        self.assertEqual(one(self.conn, "SELECT count(*) FROM contacts"), 0)

    def test_the_database_refuses_a_target_that_does_not_match_its_kind(self):
        sql = "INSERT INTO contacts (telegram_id, name, kind, target) VALUES (1, 'X', %s, %s)"
        for kind, target in (("person", GROUP), ("group", "60123456789"), ("person", "123"), ("person", "+60123456789"),
                             ("person", "60123456789@c.us"), ("group", "abc@g.us"), ("team", "60123456789")):
            self.refused(sql, kind, target)

    def test_a_name_is_unique_per_user_ignoring_case_but_not_across_users(self):
        self.contact("Mom", "person", "60123456789")
        self.refused("INSERT INTO contacts (telegram_id, name, kind, target) VALUES (1, 'mom', 'person', '60199999999')")
        self.cur.execute("INSERT INTO users (telegram_id, username, full_name, approved) VALUES (2, 'b', 'B', true)")
        self.cur.execute("INSERT INTO contacts (telegram_id, name, kind, target) VALUES (2, 'Mom', 'person', '60199999999')")
        self.conn.commit()

    def test_contacts_go_away_with_their_user(self):
        self.contact("Mom", "person", "60123456789")
        self.cur.execute("DELETE FROM users WHERE telegram_id = 1")
        self.conn.commit()
        self.assertEqual(one(self.conn, "SELECT count(*) FROM contacts"), 0)

    def test_a_new_whatsapp_rule_must_have_a_recipient(self):
        base = ("INSERT INTO reminder_rules (telegram_id, kind, message, channel, recipient, time_of_day, once_date) "
                "VALUES (1, 'once', 'x', %s, %s, '09:00', '2030-01-01')")
        self.refused(base, "whatsapp", None)
        self.refused(base, "whatsapp", "abc")
        self.refused(base, "telegram", "+60123456789")                  # a recipient that is not digits / group id
        for channel, recipient in (("whatsapp", "60123456789"), ("whatsapp", GROUP), ("telegram", None)):
            self.cur.execute(base, (channel, recipient))
        self.conn.commit()


class BackfillFromTheOldNumber(MigrationTestCase):
    """Reminders made BEFORE 006 had no recipient: they keep going to the user's own number."""

    def test_old_rules_get_the_users_number_and_a_rule_without_one_does_not_break_the_migration(self):
        self.write("001_start.sql", "CREATE TABLE users (telegram_id BIGINT PRIMARY KEY, whatsapp_number TEXT);"
                   "CREATE TABLE reminder_rules (id SERIAL PRIMARY KEY, telegram_id BIGINT, channel TEXT);"
                   "INSERT INTO users VALUES (1, '60123456789'), (2, NULL);"
                   "INSERT INTO reminder_rules (telegram_id, channel) VALUES (1, 'whatsapp'), (1, 'telegram'), (2, 'whatsapp');")
        from core.database import MIGRATIONS_DIR                       # the REAL 006 file on top of a hand-made "before" state
        real = (MIGRATIONS_DIR / "006_contacts_recipients.sql").read_text(encoding="utf-8")
        self.write("002_real.sql", real)
        self.assertEqual(run_migrations(self.conn, self.dir), ["001_start", "002_real"])
        cur = self.conn.cursor()
        cur.execute("SELECT telegram_id, channel, recipient, recipient_label FROM reminder_rules ORDER BY id")
        self.assertEqual(cur.fetchall(), [(1, "whatsapp", "60123456789", "+60123456789"), (1, "telegram", None, None),
                                          (2, "whatsapp", None, None)])


class ContactFunctions(unittest.TestCase):
    def setUp(self):
        init_db()
        self.wipe()
        for uid in (U, V):
            users.add_pending_user(uid, f"c{-uid}", "C")
        self.addCleanup(self.wipe)

    @staticmethod
    def wipe():
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (U, V))

    def test_add_find_list_and_remove(self):
        contacts.add(U, "Mom", "60123456789")
        contacts.add(U, "Alpha", GROUP, kind="group")
        contacts.add(U, "Boss", "60198765432")
        contacts.add(V, "Mom", "60177777777")
        self.assertEqual([c["name"] for c in contacts.list_for(U)], ["Boss", "Mom", "Alpha"])   # people first, then groups
        self.assertEqual(contacts.find(U, "mom")["target"], "60123456789")                  # any capital letters
        self.assertEqual(contacts.find(V, "Mom")["target"], "60177777777")                  # each user sees only their own Mom
        self.assertTrue(contacts.remove(U, "MOM"))
        self.assertEqual(contacts.find(V, "Mom")["target"], "60177777777")                  # the other user's Mom is untouched
        self.assertFalse(contacts.remove(U, "Mom"))
        self.assertIsNone(contacts.find(U, "Mom"))

    def test_bad_input_gives_a_message_for_the_user_not_a_database_error(self):
        contacts.add(U, "Mom", "60123456789")
        for name in ("", "two words", "0123456789", "x" * 31):
            with self.assertRaisesRegex(ValueError, "one word", msg=name):
                contacts.add(U, name, "60123456789")
        with self.assertRaisesRegex(ValueError, "already have"):
            contacts.add(U, "mom", "60199999999")
        with self.assertRaisesRegex(ValueError, "valid"):
            contacts.add(U, "Bad", "123")
        with self.assertRaisesRegex(ValueError, "valid"):
            contacts.add(U, "Bad", "60123456789", kind="group")
        self.assertEqual(len(contacts.list_for(U)), 1)

    def test_resolve_takes_a_saved_name_or_a_number(self):
        contacts.add(U, "Mom", "60123456789")
        contacts.add(U, "家人群", GROUP, kind="group")
        self.assertEqual(contacts.resolve(U, "mom"), contacts.Recipient("60123456789", "Mom (+60123456789)", "Mom"))
        self.assertEqual(contacts.resolve(U, "家人群"), contacts.Recipient(GROUP, "家人群 (group)", "家人群"))
        for typed in ("+60 12-345 6789", "012-345 6789", "60123456789"):
            self.assertEqual(contacts.resolve(U, typed), contacts.Recipient("60123456789", "+60123456789", None), typed)

    def test_resolve_never_guesses(self):
        contacts.add(U, "Mom", "60123456789")
        for typed in ("Dad", "", "  ", "Mom2", "12"):
            with self.assertRaisesRegex(ValueError, "no contact called"):
                contacts.resolve(U, typed)
        with self.assertRaises(ValueError):                                                # someone else's contact is not mine
            contacts.resolve(V, "Mom")


if __name__ == "__main__":
    unittest.main()
