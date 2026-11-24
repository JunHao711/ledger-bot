"""/addcontact, /contacts, /delcontact, /groups, /addgroup (bot/contacts.py) and the WAHA group list (core/whatsapp.py).
WAHA is a fake HTTP server or a patch; Telegram is made of fakes; the database is the local test one. Numbers are made up."""
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import config
from bot import contacts as bc
from bot.common import pending_reminders
from core import contacts, users, whatsapp
from core.database import db_cursor, init_db
from core.reminders import service
from datetime import date, time
from tests.test_handlers import fake, press, preview_buttons, reply
from tests.test_whatsapp_link import KEY, FakeWaha, Handler, state

ADMIN = config.ADMIN_TELEGRAM_ID
OTHER = -81                  # an ordinary approved user: none of these commands are theirs
NUMBER = "60123456789"
GROUP_A, GROUP_B = "120363000000000001@g.us", "120363000000000002@g.us"


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (ADMIN, OTHER))


class GroupList(unittest.TestCase):
    """core.whatsapp.list_groups against the fake WAHA server."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeWaha.reset("WORKING")
        for patcher in (patch.object(config, "WAHA_URL", self.url), patch.object(config, "WAHA_API_KEY", KEY)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_groups_are_listed_by_name_with_their_size(self):
        FakeWaha.groups = [{"id": GROUP_B, "subject": "Zoo", "participants": [{}, {}, {}]},
                           {"id": GROUP_A, "subject": "apples", "participants": [{}]}]
        self.assertEqual(whatsapp.list_groups(), [{"id": GROUP_A, "name": "apples", "members": 1},
                                                  {"id": GROUP_B, "name": "Zoo", "members": 3}])

    def test_other_shapes_of_the_answer_are_understood_and_non_groups_are_skipped(self):
        FakeWaha.groups = {GROUP_A: {"id": {"_serialized": GROUP_A}, "name": "Keyed"},
                           "x": {"id": "60123456789@c.us", "subject": "a person, not a group"},
                           "y": {"subject": "no id"}}
        self.assertEqual(whatsapp.list_groups(), [{"id": GROUP_A, "name": "Keyed", "members": 0}])

    def test_no_groups_and_not_connected(self):
        FakeWaha.groups = []
        self.assertEqual(whatsapp.list_groups(), [])
        FakeWaha.state = "SCAN_QR_CODE"
        with self.assertRaisesRegex(whatsapp.WhatsAppError, "linkwhatsapp"):
            whatsapp.list_groups()


class DbCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        pending_reminders.clear()
        for uid in (ADMIN, OTHER):
            users.add_pending_user(uid, f"u{uid}", f"User {uid}")
            users.approve_user(uid)
        self.addCleanup(wipe)
        for patcher in (patch.object(bc.whatsapp, "configured", return_value=True),
                        patch.object(bc.whatsapp, "status", return_value=state("WORKING", "60198765432")),
                        patch.object(bc.whatsapp, "check_number", return_value=True),
                        patch.object(bc.whatsapp, "send_text"), patch.object(bc.whatsapp, "send_throttled")):
            self.mocks = getattr(self, "mocks", []) + [patcher.start()]
            self.addCleanup(patcher.stop)

    async def run_command(self, handler, *args, user=ADMIN, context=None):
        update, ctx = fake(user, *args)
        ctx.user_data = context if context is not None else {}
        await handler(update, ctx)
        return update, ctx

    def assert_nothing_was_sent_to_anybody(self):
        for send in self.mocks[-2:]:
            send.assert_not_called()


class AddContact(DbCase):
    async def test_a_contact_is_saved_and_nothing_is_sent(self):
        update, _ = await self.run_command(bc.add_contact, "Mom", "+60", "12-345", "6789")      # the number may contain spaces
        self.assertIn("Saved Mom (+60123456789)", reply(update))
        self.assertEqual(contacts.find(ADMIN, "mom"), {"name": "Mom", "kind": "person", "target": NUMBER})
        self.assert_nothing_was_sent_to_anybody()

    async def test_a_number_that_is_not_on_whatsapp_or_a_session_that_is_down_saves_nothing(self):
        with patch.object(bc.whatsapp, "check_number", return_value=False):
            update, _ = await self.run_command(bc.add_contact, "Mom", NUMBER)
        self.assertIn("is not on WhatsApp", reply(update))
        with patch.object(bc.whatsapp, "status", return_value=state("STOPPED")):
            update, _ = await self.run_command(bc.add_contact, "Mom", NUMBER)
        self.assertIn("/linkwhatsapp", reply(update))
        with patch.object(bc.whatsapp, "status", side_effect=whatsapp.WhatsAppError("cannot reach the WhatsApp gateway")):
            update, _ = await self.run_command(bc.add_contact, "Mom", NUMBER)
        self.assertIn("cannot reach", reply(update))
        with patch.object(bc.whatsapp, "configured", return_value=False):
            update, _ = await self.run_command(bc.add_contact, "Mom", NUMBER)
        self.assertEqual(reply(update), bc.NOT_CONFIGURED)
        self.assertEqual(contacts.list_for(ADMIN), [])

    async def test_bad_input_is_explained_and_wahas_is_not_even_asked(self):
        for args, expect in (((), "Usage"), (("Mom",), "Usage"), (("Mom", "abc"), "country code"),
                             (("0123456789", "Mom"), "one word"), (("x" * 31, NUMBER), "one word")):
            with patch.object(bc.whatsapp, "status") as asked:
                update, _ = await self.run_command(bc.add_contact, *args)
            self.assertIn(expect, reply(update), args)
            asked.assert_not_called()
        await self.run_command(bc.add_contact, "Mom", NUMBER)
        update, _ = await self.run_command(bc.add_contact, "mom", "60199999999")
        self.assertIn("already have", reply(update))
        self.assertEqual(contacts.find(ADMIN, "Mom")["target"], NUMBER)                       # the first one is untouched

    async def test_nobody_but_the_admin(self):
        update, _ = await self.run_command(bc.add_contact, "Mom", NUMBER, user=OTHER)
        update.message.reply_text.assert_not_called()
        self.assertEqual(contacts.list_for(OTHER), [])


class ListContacts(DbCase):
    async def test_empty_then_people_and_groups(self):
        update, _ = await self.run_command(bc.list_contacts)
        self.assertIn("No WhatsApp contacts yet", reply(update))
        contacts.add(ADMIN, "Mom", NUMBER)
        contacts.add(ADMIN, "家人群", GROUP_A, "group")
        update, _ = await self.run_command(bc.list_contacts)
        text = reply(update)
        self.assertIn("• Mom — +60123456789", text)
        self.assertIn("• 家人群", text)
        self.assertNotIn(GROUP_A, text)                                                       # an id means nothing to a person
        self.assertLess(text.index("Mom"), text.index("家人群"))

    async def test_nobody_but_the_admin(self):
        update, _ = await self.run_command(bc.list_contacts, user=OTHER)
        update.message.reply_text.assert_not_called()


class DeleteContact(DbCase):
    async def ask(self, *args, user=ADMIN):
        update, _ = await self.run_command(bc.del_contact, *args, user=user)
        return update

    async def press(self, update, index, user=ADMIN):
        press_update, query = press(user, preview_buttons(update)[index])
        await bc.handle_contact_callback(press_update, None)
        return query

    async def test_it_asks_first_and_deletes_only_on_delete(self):
        contacts.add(ADMIN, "Mom", NUMBER)
        update = await self.ask("mom")
        self.assertIn("Delete contact Mom (+60123456789)", reply(update))
        self.assertIsNotNone(contacts.find(ADMIN, "Mom"))                                     # nothing deleted yet
        query = await self.press(update, 0)
        self.assertIn("Deleted Mom", query.edit_message_text.call_args.args[0])
        self.assertIsNone(contacts.find(ADMIN, "Mom"))

    async def test_cancel_keeps_it_and_the_button_works_once(self):
        contacts.add(ADMIN, "Mom", NUMBER)
        update = await self.ask("Mom")
        query = await self.press(update, 1)
        self.assertIn("kept", query.edit_message_text.call_args.args[0])
        self.assertIsNotNone(contacts.find(ADMIN, "Mom"))
        query = await self.press(update, 0)                                                   # an old button
        self.assertIn("expired", query.edit_message_text.call_args.args[0])
        self.assertIsNotNone(contacts.find(ADMIN, "Mom"))

    async def test_somebody_elses_press_does_nothing(self):
        contacts.add(ADMIN, "Mom", NUMBER)
        update = await self.ask("Mom")
        query = await self.press(update, 0, user=OTHER)
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))
        self.assertIsNotNone(contacts.find(ADMIN, "Mom"))

    async def test_it_says_how_many_saved_reminders_still_use_the_number_and_they_keep_working(self):
        contacts.add(ADMIN, "Mom", NUMBER)
        service.add_once(ADMIN, "birthday", date(2099, 12, 1), time(9, 0), channel="whatsapp", recipient=NUMBER)
        service.add_once(ADMIN, "other", date(2099, 12, 1), time(9, 0), channel="whatsapp", recipient="60199999999")
        update = await self.ask("Mom")
        self.assertIn("1 saved reminder(s)", reply(update))
        await self.press(update, 0)
        self.assertEqual(sorted(r["recipient"] for r in service.list_for(ADMIN) if r["channel"] == "whatsapp"),
                         ["60123456789", "60199999999"])                                      # the reminder kept its copy

    async def test_unknown_name_usage_and_other_users(self):
        self.assertIn("Usage", reply(await self.ask()))
        self.assertIn("No contact called Dad", reply(await self.ask("Dad")))
        contacts.add(ADMIN, "Mom", NUMBER)
        update = await self.ask("Mom", user=OTHER)
        update.message.reply_text.assert_not_called()


class Groups(DbCase):
    FOUND = [{"id": GROUP_A, "name": "Family", "members": 5}, {"id": GROUP_B, "name": "Work", "members": 12}]

    async def test_the_list_is_numbered_marks_saved_groups_and_remembers_the_numbering(self):
        contacts.add(ADMIN, "fam", GROUP_A, "group")
        with patch.object(bc.whatsapp, "list_groups", return_value=self.FOUND):
            update, ctx = await self.run_command(bc.groups)
        text = reply(update)
        self.assertIn("1. Family (5)  ✅ saved as fam", text)
        self.assertIn("2. Work (12)\n", text + "\n")
        self.assertNotIn("Work (12)  ✅", text)
        self.assertEqual(ctx.user_data["groups"], self.FOUND)

    async def test_no_groups_and_whatsapp_trouble(self):
        with patch.object(bc.whatsapp, "list_groups", return_value=[]):
            update, _ = await self.run_command(bc.groups)
        self.assertIn("not in any group", reply(update))
        with patch.object(bc.whatsapp, "list_groups", side_effect=whatsapp.WhatsAppError("not connected")):
            update, _ = await self.run_command(bc.groups)
        self.assertIn("not connected", reply(update))
        with patch.object(bc.whatsapp, "configured", return_value=False):
            update, _ = await self.run_command(bc.groups)
        self.assertEqual(reply(update), bc.NOT_CONFIGURED)

    async def test_a_long_list_is_cut_and_says_so(self):
        many = [{"id": f"1203630000000{n:05d}@g.us", "name": f"G{n:02d}", "members": 2} for n in range(55)]
        with patch.object(bc.whatsapp, "list_groups", return_value=many):
            update, _ = await self.run_command(bc.groups)
        self.assertIn("and 15 more", reply(update))
        self.assertLess(len(reply(update)), 4096)                                            # Telegram's message limit

    async def test_addgroup_saves_the_group_by_its_number_in_the_last_list(self):
        update, _ = await self.run_command(bc.add_group, "2", "Office", context={"groups": self.FOUND})
        self.assertIn("Saved group Work as Office", reply(update))
        self.assertEqual(contacts.find(ADMIN, "office"), {"name": "Office", "kind": "group", "target": GROUP_B})
        self.assert_nothing_was_sent_to_anybody()

    async def test_addgroup_problems_are_explained_and_nothing_is_saved(self):
        ctx = {"groups": self.FOUND}
        for args, context, expect in ((("2",), ctx, "Usage"), (("x", "Name"), ctx, "Usage"), (("1", "Name"), {}, "/groups first"),
                                      (("3", "Name"), ctx, "no group number 3"), (("0", "Name"), ctx, "no group number 0")):
            update, _ = await self.run_command(bc.add_group, *args, context=context)
            self.assertIn(expect, reply(update), args)
        await self.run_command(bc.add_contact, "Boss", NUMBER)
        update, _ = await self.run_command(bc.add_group, "1", "boss", context=ctx)
        self.assertIn("already have", reply(update))
        self.assertEqual([c["name"] for c in contacts.list_for(ADMIN)], ["Boss"])

    async def test_nobody_but_the_admin(self):
        for handler, args in ((bc.groups, ()), (bc.add_group, ("1", "X"))):
            update, _ = await self.run_command(handler, *args, user=OTHER, context={"groups": self.FOUND})
            update.message.reply_text.assert_not_called()


if __name__ == "__main__":
    unittest.main()
