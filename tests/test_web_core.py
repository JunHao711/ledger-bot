"""The core pieces the website needed: a reminder's own opening words (migration 008), the delivery history, and the two
"add a contact" functions that the bot and the website now share. Local test database; WhatsApp is a patch."""
import unittest
from datetime import date, datetime, time
from unittest.mock import patch

import psycopg2

from core import contacts, users, whatsapp
from core.database import db_cursor, init_db, run_migrations
from core.reminders import engine, service
from core.reminders.schedule import MYT, Fire, render
from tests.test_migrations import MigrationTestCase

U = -301
GROUP = "120363012345678901@g.us"


def T(h, m=0, s=0):
    return datetime(2026, 11, 22, h, m, s, tzinfo=MYT)


class Migration008(MigrationTestCase):
    def test_the_prefix_column_accepts_one_short_line_and_nothing_else(self):
        run_migrations(self.conn)
        cur = self.conn.cursor()
        cur.execute("INSERT INTO users (telegram_id, username, full_name, approved) VALUES (1, 'a', 'A', true)")
        base = ("INSERT INTO reminder_rules (telegram_id, kind, message, time_of_day, once_date, prefix) "
                "VALUES (1, 'once', 'x', '09:00', '2030-01-01', %s)")
        for ok in (None, "", "🎂", "x" * 40):
            cur.execute(base, (ok,))
        self.conn.commit()
        for bad in ("x" * 41, "two\nlines", "a\rb"):
            with self.assertRaises(psycopg2.Error, msg=repr(bad)):
                cur.execute(base, (bad,))
            self.conn.rollback()


class Rendering(unittest.TestCase):
    ONCE = {"kind": "once", "message": "pay rent", "time_of_day": time(9, 0)}
    FIRE = Fire(T(9), date(2026, 11, 22))

    def test_the_default_opening_words_are_what_the_bot_always_sent(self):
        self.assertTrue(render(self.ONCE, self.FIRE).startswith("⏰ 提醒 / Reminder: pay rent\n📅 2026-11-22 09:00"))
        self.assertEqual(render({"kind": "weekly", "message": "gym"}, self.FIRE), "⏰ gym")
        self.assertTrue(render({**self.ONCE, "prefix": None}, self.FIRE).startswith("⏰ 提醒 / Reminder: pay rent"))

    def test_own_opening_words_replace_the_default_and_empty_means_none(self):
        self.assertTrue(render({**self.ONCE, "prefix": "🎂 Birthday:"}, self.FIRE).startswith("🎂 Birthday: pay rent\n📅"))
        self.assertTrue(render({**self.ONCE, "prefix": ""}, self.FIRE).startswith("pay rent\n📅"))
        self.assertEqual(render({"kind": "weekly", "message": "gym", "prefix": "💪"}, self.FIRE), "💪 gym")
        self.assertEqual(render({"kind": "weekly", "message": "gym", "prefix": ""}, self.FIRE), "gym")


class Prefix(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        self.wipe()
        users.add_pending_user(U, "t", "T")
        self.addCleanup(self.wipe)
        allow = patch.object(service, "whatsapp_allowed", return_value=True)
        allow.start()
        self.addCleanup(allow.stop)

    @staticmethod
    def wipe():
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM users WHERE telegram_id = %s", (U,))

    def test_it_is_stored_trimmed_and_checked(self):
        service.add_once(U, "a", date(2099, 1, 1), time(9, 0), prefix="  🎂  ")
        service.add_once(U, "b", date(2099, 1, 1), time(9, 0), prefix="")
        service.add_once(U, "c", date(2099, 1, 1), time(9, 0))                       # what Telegram does
        self.assertEqual([r["prefix"] for r in service.list_for(U)], ["🎂", "", None])
        for bad in ("x" * 41, "a\nb"):
            with self.assertRaisesRegex(ValueError, "opening words"):
                service.add_once(U, "d", date(2099, 1, 1), time(9, 0), prefix=bad)
        self.assertEqual(len(service.list_for(U)), 3)

    async def test_the_message_that_is_sent_carries_the_opening_words_and_history_lists_it(self):
        service.add_once(U, "cake", date(2026, 11, 22), time(14, 0), prefix="🎂", now=T(13))
        service.add_once(U, "plain", date(2026, 11, 22), time(14, 0), prefix="", now=T(13))
        service.add_once(U, "usual", date(2026, 11, 22), time(14, 0), now=T(13))
        service.add_weekly(U, "gym", [6], time(14, 0), prefix="💪", now=T(13))
        sent = []

        async def sender(recipient, text):
            sent.append(text)
        await engine.run_tick(T(14, 0, 30), {"telegram": sender})
        firsts = sorted(t.split("\n")[0] for t in sent)
        self.assertEqual(firsts, sorted(["🎂 cake", "plain", "⏰ 提醒 / Reminder: usual", "💪 gym"]))
        history = service.recent_deliveries(U)
        self.assertEqual(len(history), 4)
        self.assertEqual({h["status"] for h in history}, {"sent"})
        self.assertTrue(all(h["sent_at"] for h in history))
        self.assertEqual(len(service.recent_deliveries(U, limit=2)), 2)
        self.assertEqual(service.recent_deliveries(-999), [])                        # nobody else's history

    def test_history_shows_the_label_and_the_failure(self):
        service.add_once(U, "wa", date(2026, 11, 22), time(14, 0), channel="whatsapp", recipient="60123456789",
                         recipient_label="Mom (+60123456789)", now=T(13))
        engine.schedule_due(T(14, 0, 30))
        [claimed] = engine.claim_deliveries(T(14, 0, 30))
        engine.mark_failed(claimed["id"], "boom", T(14, 0, 30))
        [item] = service.recent_deliveries(U)
        self.assertEqual((item["recipient_label"], item["status"], item["attempts"], item["last_error"]),
                         ("Mom (+60123456789)", "pending", 1, "boom"))


class AddContact(unittest.TestCase):
    def setUp(self):
        init_db()
        Prefix.wipe()
        users.add_pending_user(U, "t", "T")
        self.addCleanup(Prefix.wipe)
        self.calls = []
        for name, value in (("configured", True), ("status", {"state": "WORKING", "number": "60198765432", "name": None}),
                            ("check_number", True), ("list_groups", [{"id": GROUP, "name": "Family", "members": 5}])):
            patcher = patch.object(whatsapp, name, return_value=value)
            self.addCleanup(patcher.stop)
            setattr(self, name, patcher.start())

    def test_a_person_is_checked_and_saved_and_nothing_is_sent(self):
        with patch.object(whatsapp, "send_text") as send:
            self.assertEqual(contacts.add_person(U, "Mom", "+60 12-345 6789"), "60123456789")
        send.assert_not_called()
        self.check_number.assert_called_once_with("60123456789")
        self.assertEqual(contacts.find(U, "mom")["target"], "60123456789")

    def test_every_refusal_says_why_and_saves_nothing(self):
        for args, patched, words in (
                (("two words", "0123456789"), None, "one word"), (("Mom", "abc"), None, "country code"),
                (("Mom", "0123456789"), ("check_number", False), "is not on WhatsApp"),
                (("Mom", "0123456789"), ("status", {"state": "STOPPED", "number": None, "name": None}), "/linkwhatsapp"),
                (("Mom", "0123456789"), ("configured", False), "not set up")):
            if patched:
                getattr(whatsapp, patched[0]).return_value = patched[1]
            with self.assertRaisesRegex(ValueError, words):
                contacts.add_person(U, *args)
            self.status.return_value = {"state": "WORKING", "number": "60198765432", "name": None}
            self.check_number.return_value = True
            self.configured.return_value = True
        self.status.side_effect = whatsapp.WhatsAppError("cannot reach the WhatsApp gateway")
        with self.assertRaisesRegex(ValueError, "cannot reach"):
            contacts.add_person(U, "Mom", "0123456789")
        self.assertEqual(contacts.list_for(U), [])

    def test_a_bad_name_never_reaches_whatsapp_and_a_duplicate_is_refused(self):
        with self.assertRaisesRegex(ValueError, "one word"):
            contacts.add_person(U, "0123456789", "Mom")
        self.status.assert_not_called()
        contacts.add_person(U, "Mom", "0123456789")
        with self.assertRaisesRegex(ValueError, "already have"):
            contacts.add_person(U, "MOM", "0123456780")

    def test_a_group_must_be_one_the_number_is_really_in(self):
        self.assertEqual(contacts.add_group_checked(U, GROUP, "家人群")["name"], "Family")
        self.assertEqual(contacts.find(U, "家人群")["target"], GROUP)
        with self.assertRaisesRegex(ValueError, "not in that group"):
            contacts.add_group_checked(U, "120363999999999999@g.us", "Invented")      # an id nobody listed
        with self.assertRaisesRegex(ValueError, "one word"):
            contacts.add_group_checked(U, GROUP, "two words")
        self.list_groups.side_effect = whatsapp.WhatsAppError("not connected")
        with self.assertRaisesRegex(ValueError, "not connected"):
            contacts.add_group_checked(U, GROUP, "Other")
        self.assertEqual([c["name"] for c in contacts.list_for(U)], ["家人群"])


if __name__ == "__main__":
    unittest.main()
