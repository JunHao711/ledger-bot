"""/remindwa and /addweeklywa with a recipient (a saved name, a group or a number), the natural-language path, the preview
(who gets it, the first-time warning), and the admin-only rule. WhatsApp itself is a patch; the database is the local test one.
Numbers are made up."""
import unittest
from datetime import date, time
from unittest.mock import AsyncMock, MagicMock, patch

import config
from bot import expenses, reminders
from bot.common import pending_reminders
from core import contacts, users, whatsapp
from core.database import db_cursor, init_db
from core.reminders import service
from tests.test_handlers import fake, press, preview_buttons, reply

ADMIN = config.ADMIN_TELEGRAM_ID
OTHER = -91                                  # an approved ordinary user
MOM, ME, STRANGER = "60123456789", "60111111111", "60177777777"
GROUP = "120363012345678901@g.us"


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (ADMIN, OTHER))


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        pending_reminders.clear()
        for uid in (ADMIN, OTHER):
            users.add_pending_user(uid, f"u{uid}", f"User {uid}")
            users.approve_user(uid)
        self.addCleanup(wipe)
        contacts.add(ADMIN, "Mom", MOM)
        contacts.add(ADMIN, "家人群", GROUP, "group")
        self.exists = patch.object(reminders.whatsapp, "check_number", return_value=True)
        self.check = self.exists.start()
        self.addCleanup(self.exists.stop)

    def mine(self):
        return [r for r in service.list_for(ADMIN) if r["kind"] != "lunar"]

    async def command(self, handler, *args, user=ADMIN):
        update, context = fake(user, *args)
        await handler(update, context)
        return update

    async def save(self, update, index=0, user=ADMIN):
        press_update, _ = press(user, preview_buttons(update)[index])
        await reminders.handle_reminder_callback(press_update, MagicMock())

    def has_preview(self, update):
        return "reply_markup" in update.message.reply_text.call_args.kwargs


class OneOff(Base):
    async def test_a_contact_gets_the_reminder_and_the_preview_says_who(self):
        update = await self.command(reminders.remind_wa, "Mom", "2099-12-31", "09:30", "happy", "birthday")
        text = reply(update)
        self.assertIn("📌 happy birthday", text)                                 # the recipient is not part of the message
        self.assertIn("Sent on WhatsApp to / 通过 WhatsApp 发给: Mom (+60123456789)", text)
        self.assertEqual(self.mine(), [])                                        # nothing is saved before Save
        await self.save(update)
        [rule] = self.mine()
        self.assertEqual((rule["channel"], rule["recipient"], rule["recipient_label"], rule["message"]),
                         ("whatsapp", MOM, "Mom (+60123456789)", "happy birthday"))

    async def test_the_first_reminder_to_a_person_carries_a_warning_the_second_does_not(self):
        update = await self.command(reminders.remind_wa, "Mom", "2099-12-31", "09:30", "one")
        self.assertIn("First reminder to this number", reply(update))
        await self.save(update)
        update = await self.command(reminders.remind_wa, "mom", "2099-12-31", "10:30", "two")
        self.assertNotIn("First reminder to this number", reply(update))

    async def test_a_group_gets_it_and_needs_no_first_time_warning(self):
        update = await self.command(reminders.remind_wa, "家人群", "2099-12-31", "09:30", "dinner")
        self.assertIn("家人群 (group)", reply(update))
        self.assertNotIn("First reminder to this number", reply(update))
        await self.save(update)
        self.assertEqual(self.mine()[0]["recipient"], GROUP)

    async def test_a_number_in_the_command_is_checked_with_whatsapp_and_not_saved_as_a_contact(self):
        update = await self.command(reminders.remind_wa, "+60177777777", "2099-12-31", "09:30", "x")
        self.check.assert_called_once_with(STRANGER)
        self.assertIn("+60177777777", reply(update))
        self.assertNotIn("Mom", reply(update))
        await self.save(update)
        self.assertEqual(self.mine()[0]["recipient"], STRANGER)
        self.assertEqual([c["name"] for c in contacts.list_for(ADMIN)], ["Mom", "家人群"])

    async def test_a_number_that_is_not_on_whatsapp_or_cannot_be_checked_makes_no_preview(self):
        self.check.return_value = False
        update = await self.command(reminders.remind_wa, "0177777777", "2099-12-31", "09:30", "x")
        self.assertIn("is not on WhatsApp", reply(update))
        self.assertFalse(self.has_preview(update))
        self.check.side_effect = whatsapp.WhatsAppError("cannot reach the WhatsApp gateway")
        update = await self.command(reminders.remind_wa, "0177777777", "2099-12-31", "09:30", "x")
        self.assertIn("cannot reach", reply(update))
        self.assertFalse(self.has_preview(update))
        self.assertEqual(self.mine(), [])

    async def test_saved_contacts_are_not_checked_again_with_whatsapp(self):
        await self.command(reminders.remind_wa, "Mom", "2099-12-31", "09:30", "x")
        self.check.assert_not_called()

    async def test_no_name_means_the_contact_called_me_and_without_one_it_says_what_to_do(self):
        update = await self.command(reminders.remind_wa, "2099-12-31", "09:30", "pay", "rent")
        self.assertIn("/addcontact me", reply(update))
        self.assertFalse(self.has_preview(update))
        contacts.add(ADMIN, "me", ME)
        update = await self.command(reminders.remind_wa, "2099-12-31", "09:30", "pay", "rent")
        self.assertIn("📌 pay rent", reply(update))
        self.assertIn("me (+60111111111)", reply(update))

    async def test_an_unknown_name_never_guesses_and_a_bad_command_shows_the_usage(self):
        update = await self.command(reminders.remind_wa, "Dad", "2099-12-31", "09:30", "x")
        self.assertIn("no contact called Dad", reply(update))
        self.assertFalse(self.has_preview(update))
        for args in (("Mom", "2099-12-31"), ("Mom",), ()):
            update = await self.command(reminders.remind_wa, *args)
            self.assertIn("Usage: /remindwa [who]", reply(update), args)
        self.assertEqual(self.mine(), [])

    async def test_pressing_save_later_still_uses_the_number_shown_in_the_preview(self):
        update = await self.command(reminders.remind_wa, "Mom", "2099-12-31", "09:30", "x")
        contacts.remove(ADMIN, "Mom")
        contacts.add(ADMIN, "Mom", "60199999999")                                 # the name now points somewhere else
        await self.save(update)
        self.assertEqual(self.mine()[0]["recipient"], MOM)

    async def test_the_list_shows_who_gets_each_whatsapp_reminder(self):
        for args in (("Mom", "2099-12-31", "09:30", "a"), ("家人群", "2099-12-30", "09:30", "b")):
            await self.save(await self.command(reminders.remind_wa, *args))
        update = await self.command(reminders.remind, "2099-12-29", "09:30", "c")
        await self.save(update)
        text = reply(await self.command(reminders.show_reminders))
        self.assertIn("📅 2099-12-31 09:30 📱 Mom (+60123456789) — a", text)
        self.assertIn("📅 2099-12-30 09:30 📱 家人群 (group) — b", text)
        self.assertIn("📅 2099-12-29 09:30 — c", text)                            # Telegram: no mark


class Weekly(Base):
    async def test_a_weekly_reminder_to_a_contact_or_to_me(self):
        update = await self.command(reminders.add_weekly_wa, "Mom", "09:30", "mon", "take", "medicine")
        self.assertIn("Mom (+60123456789)", reply(update))
        await self.save(update)
        contacts.add(ADMIN, "me", ME)
        update = await self.command(reminders.add_weekly_wa, "09:30", "mon-fri", "stretch")
        self.assertIn("me (+60111111111)", reply(update))
        await self.save(update)
        self.assertEqual({(r["message"], r["recipient"]) for r in self.mine()}, {("take medicine", MOM), ("stretch", ME)})

    async def test_the_same_text_may_go_to_two_people_but_not_twice_to_the_same_one(self):
        contacts.add(ADMIN, "Dad", "60188888888")
        for who in ("Mom", "Dad"):
            await self.save(await self.command(reminders.add_weekly_wa, who, "09:30", "mon", "gym"))
        update = await self.command(reminders.add_weekly_wa, "Mom", "10:30", "tue", "GYM")
        self.assertIn("already exists", reply(update))
        self.assertFalse(self.has_preview(update))
        self.assertEqual(len(self.mine()), 2)

    async def test_problems_are_explained(self):
        update = await self.command(reminders.add_weekly_wa, "Dad", "09:30", "mon", "x")
        self.assertIn("no contact called Dad", reply(update))
        update = await self.command(reminders.add_weekly_wa, "Mom", "09:30", "notaday", "x")
        self.assertIn("Couldn't understand days", reply(update))
        update = await self.command(reminders.add_weekly_wa, "Mom", "09:30")
        self.assertIn("Usage: /addweeklywa [who]", reply(update))
        self.assertEqual(self.mine(), [])


class AdminOnly(Base):
    async def test_an_ordinary_user_cannot_use_the_dedicated_number(self):
        for handler, args in ((reminders.remind_wa, ("2099-12-31", "09:30", "x")),
                              (reminders.remind_wa, ("+60177777777", "2099-12-31", "09:30", "x")),
                              (reminders.add_weekly_wa, ("09:30", "mon", "x")),
                              (reminders.add_weekly_wa, ("Mom", "09:30", "mon", "x"))):
            update = await self.command(handler, *args, user=OTHER)
            self.assertIn("only available to the admin", reply(update), args)
            self.assertFalse(self.has_preview(update))
        self.check.assert_not_called()                                           # not even a number lookup for them
        self.assertEqual([r for r in service.list_for(OTHER) if r["channel"] == "whatsapp"], [])

    async def test_and_neither_can_the_ai_path(self):
        parsed = {"intent": "reminder", "reminder_description": "x", "reminder_date": "2099-12-31",
                  "reminder_time": "14:00", "reminder_channel": "whatsapp", "reminder_recipient": "Mom"}
        update, context = fake(OTHER)
        update.message.text = "remind Mom"
        with patch.object(expenses, "parse_expense", return_value=(parsed, None)):
            await expenses.handle_message(update, context)
        self.assertIn("only available to the admin", reply(update))

    async def test_telegram_reminders_are_still_for_everybody(self):
        update = await self.command(reminders.remind, "2099-12-31", "09:30", "x", user=OTHER)
        self.assertTrue(self.has_preview(update))


class NaturalLanguage(Base):
    async def say(self, **fields):
        parsed = {"intent": "reminder", "reminder_description": "see the doctor", "reminder_date": "2099-12-31",
                  "reminder_time": "14:00", **fields}
        update, context = fake(ADMIN)
        update.message.text = "remind"
        with patch.object(expenses, "parse_expense", return_value=(parsed, None)):
            await expenses.handle_message(update, context)
        return update

    async def test_naming_someone_makes_a_whatsapp_reminder_to_them_even_if_the_channel_is_missing(self):
        for fields in ({"reminder_recipient": "Mom"}, {"reminder_recipient": "mom", "reminder_channel": "whatsapp"}):
            update = await self.say(**fields)
            self.assertIn("Mom (+60123456789)", reply(update))
            self.assertIn("📌 see the doctor", reply(update))
        update = await self.say(reminder_recipient="家人群", intent="recurring_reminder", reminder_weekdays=[0],
                                reminder_time="08:00")
        self.assertIn("家人群 (group)", reply(update))

    async def test_a_name_that_is_not_saved_and_a_number_the_ai_read_out_are_both_refused(self):
        for who in ("Dad", "0177777777", "+60 17-777 7777"):
            update = await self.say(reminder_recipient=who)
            self.assertIn("There is no contact called", reply(update), who)
            self.assertFalse(self.has_preview(update), who)
        self.check.assert_not_called()

    async def test_remind_me_on_whatsapp_goes_to_the_contact_me_and_otherwise_asks_for_it(self):
        update = await self.say(reminder_channel="whatsapp")
        self.assertIn("/addcontact me", reply(update))
        self.assertFalse(self.has_preview(update))
        contacts.add(ADMIN, "me", ME)
        update = await self.say(reminder_channel="whatsapp")
        self.assertIn("me (+60111111111)", reply(update))

    async def test_no_name_and_no_channel_stays_on_telegram(self):
        for fields in ({}, {"reminder_channel": "telegram"}, {"reminder_channel": None, "reminder_recipient": None},
                       {"reminder_recipient": "  "}):
            update = await self.say(**fields)
            self.assertNotIn("WhatsApp", reply(update), fields)
            self.assertTrue(self.has_preview(update))


class InUse(Base):
    def test_whatsapp_is_in_use_while_a_contact_or_a_live_whatsapp_reminder_exists(self):
        self.assertTrue(service.whatsapp_in_use())                               # Base saved two contacts
        contacts.remove(ADMIN, "Mom")
        contacts.remove(ADMIN, "家人群")
        with db_cursor() as cur:
            cur.execute("SELECT (SELECT count(*) FROM contacts) + (SELECT count(*) FROM reminder_rules "
                        "WHERE channel = 'whatsapp' AND enabled AND finished_at IS NULL)")
            others = cur.fetchone()[0]
        if others:
            self.skipTest("the local test database holds WhatsApp data of other tests")
        self.assertFalse(service.whatsapp_in_use())
        service.add_once(ADMIN, "x", date(2099, 1, 1), time(9, 0), channel="whatsapp", recipient=MOM)
        self.assertTrue(service.whatsapp_in_use())
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE reminder_rules SET enabled = false WHERE telegram_id = %s", (ADMIN,))
        self.assertFalse(service.whatsapp_in_use())                              # switched off: nothing depends on it
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE reminder_rules SET enabled = true, finished_at = now() WHERE telegram_id = %s", (ADMIN,))
        self.assertFalse(service.whatsapp_in_use())                              # a finished one-off: nothing depends on it
        service.add_weekly(ADMIN, "y", [0], time(9, 0), channel="telegram")
        self.assertFalse(service.whatsapp_in_use())                              # Telegram reminders do not count
        contacts.add(ADMIN, "Mom", MOM)
        self.assertTrue(service.whatsapp_in_use())


class FirstTime(Base):
    def test_has_used_counts_any_reminder_even_a_finished_one(self):
        self.assertFalse(service.has_used(ADMIN, MOM))
        service.add_once(ADMIN, "x", date(2099, 1, 1), time(9, 0), channel="whatsapp", recipient=MOM)
        self.assertTrue(service.has_used(ADMIN, MOM))
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE reminder_rules SET finished_at = now() WHERE telegram_id = %s", (ADMIN,))
        self.assertTrue(service.has_used(ADMIN, MOM))
        self.assertFalse(service.has_used(ADMIN, STRANGER))
        self.assertFalse(service.has_used(OTHER, MOM))


if __name__ == "__main__":
    unittest.main()
