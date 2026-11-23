"""Sending on WhatsApp: number handling, the WAHA client (fake server), /setwhatsapp, /remindwa and /addweeklywa, the
natural-language path, and the reminder tick. No real WhatsApp, no real Telegram. Numbers here are made up."""
import asyncio
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import AsyncMock, MagicMock, patch

import config
from bot import expenses, reminders
from bot import whatsapp as bot_wa
from bot.common import pending_reminders
from core import users, whatsapp
from core.database import db_cursor, init_db
from core.reminders import service
from tests.test_handlers import fake, press, preview_buttons, reply
from tests.test_whatsapp_link import KEY, FakeWaha, Handler, state

NUMBER = "60123456789"        # made up
SENDER = "60198765432"        # made up: the dedicated number


class Numbers(unittest.TestCase):
    def test_the_usual_ways_of_writing_a_number(self):
        for text in ("+60 12-345 6789", "012-345 6789", "0123456789", "60123456789", "(012) 345-6789", "0060123456789",
                     "+60123456789"):
            self.assertEqual(whatsapp.normalize_number(text), NUMBER, text)
        self.assertEqual(whatsapp.normalize_number("+65 9123 4567"), "6591234567")      # other countries need the +

    def test_nonsense_is_refused_with_a_helpful_message(self):
        for text in ("", "abc", "12345", "+60 12 abc", "1234567890123456", None):
            with self.assertRaisesRegex(ValueError, "country code"):
                whatsapp.normalize_number(text)


class WahaSending(unittest.TestCase):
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
        FakeWaha.registered = {NUMBER}
        self.sleeps = []
        for patcher in (patch.object(config, "WAHA_URL", self.url), patch.object(config, "WAHA_API_KEY", KEY),
                        patch.object(whatsapp.time, "sleep", side_effect=self.sleeps.append)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def posts(self):
        return [(path, body) for method, path, body, _ in FakeWaha.requests if method == "POST"]

    def test_a_message_is_typed_for_a_moment_and_then_sent_to_the_right_chat(self):
        whatsapp.send_text(NUMBER, "pay rent")
        chat = f"{NUMBER}@c.us"
        self.assertEqual(self.posts(), [
            ("/api/startTyping", {"session": "default", "chatId": chat}),
            ("/api/stopTyping", {"session": "default", "chatId": chat}),
            ("/api/sendText", {"session": "default", "chatId": chat, "text": "pay rent"})])
        self.assertTrue(1.0 <= self.sleeps[0] <= 5.0)                  # never instant, never a long wait

    def test_the_typing_indicator_is_optional(self):
        FakeWaha.typing_broken = True
        whatsapp.send_text(NUMBER, "pay rent")
        self.assertEqual(self.posts()[-1][0], "/api/sendText")

    def test_not_linked_and_refused_are_clear_errors(self):
        FakeWaha.state = "SCAN_QR_CODE"
        with self.assertRaisesRegex(whatsapp.WhatsAppError, "linkwhatsapp"):
            whatsapp.send_text(NUMBER, "x")
        FakeWaha.state, FakeWaha.refuse = "WORKING", True
        with self.assertRaisesRegex(whatsapp.WhatsAppError, "HTTP 400"):
            whatsapp.send_text(NUMBER, "x")

    def test_checking_whether_a_number_is_on_whatsapp(self):
        self.assertTrue(whatsapp.check_number(NUMBER))
        self.assertFalse(whatsapp.check_number("60111111111"))
        FakeWaha.state = "STOPPED"
        with self.assertRaisesRegex(whatsapp.WhatsAppError, "linkwhatsapp"):
            whatsapp.check_number(NUMBER)


class Throttle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for patcher in (patch.object(whatsapp, "_last_send", 0.0), patch.object(whatsapp, "MIN_GAP", 5.0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_sends_are_spaced_out_and_an_empty_number_never_goes_anywhere(self):
        clock = iter([100.0, 100.0, 101.0, 101.0, 200.0, 200.0])         # (check, then record) for each send
        fake_time = MagicMock()
        fake_time.monotonic.side_effect = lambda: next(clock)
        fake_asyncio = MagicMock(sleep=AsyncMock(), to_thread=asyncio.to_thread)   # only OUR module sees these fakes
        with patch.object(whatsapp, "time", fake_time), patch.object(whatsapp, "asyncio", fake_asyncio),              patch.object(whatsapp, "send_text") as send:
            await whatsapp.send_throttled(NUMBER, "one")       # first ever: no wait
            await whatsapp.send_throttled(NUMBER, "two")       # 1 s later: must wait ~4 s
            await whatsapp.send_throttled(NUMBER, "three")     # long after: no wait
        self.assertEqual([c.args for c in send.call_args_list], [(NUMBER, "one"), (NUMBER, "two"), (NUMBER, "three")])
        self.assertEqual([round(c.args[0], 1) for c in fake_asyncio.sleep.call_args_list], [4.0])
        with self.assertRaisesRegex(whatsapp.WhatsAppError, "no WhatsApp number"):
            await whatsapp.send_throttled("", "x")


ADMIN = config.ADMIN_TELEGRAM_ID
U = -71                      # an approved ordinary user for the reminder commands


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (ADMIN, U))


class DbCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        pending_reminders.clear()
        for uid in (ADMIN, U):
            users.add_pending_user(uid, f"u{uid}", f"User {uid}")
            users.approve_user(uid)
        self.addCleanup(wipe)


class SetWhatsApp(DbCase):
    def setUp(self):
        super().setUp()
        for patcher in (patch.object(bot_wa.whatsapp, "configured", return_value=True),
                        patch.object(bot_wa.whatsapp, "status", return_value=state("WORKING", SENDER)),
                        patch.object(bot_wa.whatsapp, "check_number", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.send = patch.object(bot_wa.whatsapp, "send_throttled", new=AsyncMock()).start()
        self.addCleanup(patch.stopall)

    async def command(self, *args, user=ADMIN):
        update, context = fake(user, *args)
        await bot_wa.set_whatsapp(update, context)
        return update

    async def press(self, update, index, user=ADMIN):
        press_update, query = press(user, preview_buttons(update)[index])
        await bot_wa.handle_whatsapp_callback(press_update, MagicMock())
        return query

    async def test_the_preview_explains_what_to_do_and_saves_nothing_yet(self):
        update = await self.command("+60", "12-345", "6789")
        text = reply(update)
        self.assertIn(f"+{NUMBER}", text)
        self.assertIn(f"+{SENDER}", text)
        self.assertIn("contacts", text)
        self.assertIn("hi", text)
        self.assertIsNone(users.get_whatsapp_number(ADMIN))
        self.send.assert_not_called()

    async def test_save_sends_a_test_message_and_only_then_remembers_the_number(self):
        update = await self.command(NUMBER)
        query = await self.press(update, 0)
        self.send.assert_awaited_once_with(NUMBER, bot_wa.TEST_TEXT)
        self.assertEqual(users.get_whatsapp_number(ADMIN), NUMBER)
        self.assertIn("Saved", query.edit_message_text.call_args.args[0])

    async def test_if_the_test_message_fails_the_number_is_not_saved(self):
        self.send.side_effect = whatsapp.WhatsAppError("WhatsApp is not connected")
        update = await self.command(NUMBER)
        query = await self.press(update, 0)
        self.assertIsNone(users.get_whatsapp_number(ADMIN))
        self.assertIn("NOT saved", query.edit_message_text.call_args.args[0])

    async def test_cancel_a_stranger_and_an_old_button(self):
        update = await self.command(NUMBER)
        query = await self.press(update, 0, user=U)                              # somebody else presses Save
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))
        self.assertIsNone(users.get_whatsapp_number(ADMIN))
        self.send.assert_not_called()
        query = await self.press(update, 1)                                      # the admin cancels
        self.assertIn("Cancelled", query.edit_message_text.call_args.args[0])
        query = await self.press(update, 0)                                      # the same button again
        self.assertIn("expired", query.edit_message_text.call_args.args[0])
        self.assertIsNone(users.get_whatsapp_number(ADMIN))

    async def test_bad_input_is_explained(self):
        self.assertIn("Usage", reply(await self.command()))
        self.assertIn("country code", reply(await self.command("abc")))
        with patch.object(bot_wa.whatsapp, "check_number", return_value=False):
            self.assertIn("is not on WhatsApp", reply(await self.command(NUMBER)))
        with patch.object(bot_wa.whatsapp, "status", return_value=state("STOPPED")):
            self.assertIn("/linkwhatsapp", reply(await self.command(NUMBER)))
        with patch.object(bot_wa.whatsapp, "status", side_effect=whatsapp.WhatsAppError("cannot reach the WhatsApp gateway")):
            self.assertIn("cannot reach", reply(await self.command(NUMBER)))
        with patch.object(bot_wa.whatsapp, "configured", return_value=False):
            self.assertEqual(reply(await self.command(NUMBER)), bot_wa.NOT_CONFIGURED)

    async def test_only_the_admin_can_set_the_number_the_bot_will_message(self):
        update, context = fake(U, NUMBER)
        await bot_wa.set_whatsapp(update, context)
        update.message.reply_text.assert_not_called()
        self.assertIsNone(users.get_whatsapp_number(U))


class WhatsAppReminders(DbCase):
    def mine(self):
        return [r for r in service.list_for(U) if r["kind"] != "lunar"]

    async def save(self, update):
        press_update, _ = press(U, preview_buttons(update)[0])
        await reminders.handle_reminder_callback(press_update, MagicMock())

    async def test_without_a_number_it_says_what_to_do_first(self):
        for handler, args in ((reminders.remind_wa, ("2099-12-31", "09:30", "x")), (reminders.add_weekly_wa, ("09:30", "mon", "x"))):
            update, context = fake(U, *args)
            await handler(update, context)
            self.assertIn("/setwhatsapp", reply(update))
            self.assertNotIn("reply_markup", update.message.reply_text.call_args.kwargs)
        self.assertEqual(self.mine(), [])

    async def test_remindwa_and_addweeklywa_make_whatsapp_reminders(self):
        users.set_whatsapp_number(U, NUMBER)
        update, context = fake(U, "2099-12-31", "09:30", "pay", "rent")
        await reminders.remind_wa(update, context)
        self.assertIn("Sent on WhatsApp", reply(update))
        await self.save(update)
        update, context = fake(U, "09:30", "mon-fri", "stretch")
        await reminders.add_weekly_wa(update, context)
        self.assertIn("Sent on WhatsApp", reply(update))
        await self.save(update)
        self.assertEqual({(r["message"], r["channel"]) for r in self.mine()}, {("pay rent", "whatsapp"), ("stretch", "whatsapp")})

    async def test_the_plain_commands_still_make_telegram_reminders_and_the_list_shows_the_difference(self):
        users.set_whatsapp_number(U, NUMBER)
        for handler, args in ((reminders.remind, ("2099-12-31", "09:30", "on", "telegram")),
                              (reminders.remind_wa, ("2099-12-30", "09:30", "on", "whatsapp"))):
            update, context = fake(U, *args)
            await handler(update, context)
            await self.save(update)
        update, context = fake(U)
        await reminders.show_reminders(update, context)
        text = reply(update)
        self.assertIn("📅 2099-12-31 09:30 — on telegram", text)               # no mark = Telegram
        self.assertIn("📅 2099-12-30 09:30 📱 — on whatsapp", text)            # 📱 = WhatsApp
        self.assertEqual({r["channel"] for r in self.mine()}, {"telegram", "whatsapp"})

    async def test_the_same_weekly_text_can_exist_once_per_channel(self):
        users.set_whatsapp_number(U, NUMBER)
        for handler in (reminders.add_weekly, reminders.add_weekly_wa, reminders.add_weekly_wa):
            update, context = fake(U, "09:30", "mon", "gym")
            await handler(update, context)
            if "already exists" in reply(update):
                self.assertIs(handler, reminders.add_weekly_wa)                 # the second WhatsApp one is the duplicate
                break
            await self.save(update)
        self.assertEqual(sorted(r["channel"] for r in self.mine()), ["telegram", "whatsapp"])

    async def test_usage_text_names_the_right_command(self):
        update, context = fake(U, "2099-12-31")
        await reminders.remind_wa(update, context)
        self.assertIn("/remindwa", reply(update))
        update, context = fake(U, "09:30")
        await reminders.add_weekly_wa(update, context)
        self.assertIn("/addweeklywa", reply(update))

    async def test_the_natural_language_path_only_uses_whatsapp_when_the_ai_says_so(self):
        users.set_whatsapp_number(U, NUMBER)
        for channel, expect_wa in (("whatsapp", True), ("WhatsApp", True), (None, False), ("telegram", False), ("sms", False)):
            parsed = {"intent": "reminder", "reminder_description": "call mom", "reminder_date": "2099-12-31",
                      "reminder_time": "14:00", "reminder_channel": channel}
            update, context = fake(U)
            update.message.text = "remind me"
            with patch.object(expenses, "parse_expense", return_value=(parsed, None)):
                await expenses.handle_message(update, context)
            self.assertEqual("Sent on WhatsApp" in update.message.reply_text.call_args_list[-1].args[0], expect_wa, channel)
        weekly = {"intent": "recurring_reminder", "reminder_description": "report", "reminder_weekdays": [0],
                  "reminder_time": "08:00", "reminder_channel": "whatsapp"}
        update, context = fake(U)
        update.message.text = "remind me"
        with patch.object(expenses, "parse_expense", return_value=(weekly, None)):
            await expenses.handle_message(update, context)
        self.assertIn("Sent on WhatsApp", update.message.reply_text.call_args_list[-1].args[0])

    async def test_the_tick_delivers_whatsapp_reminders_through_the_whatsapp_sender(self):
        from datetime import date, time, datetime
        from core.reminders.schedule import MYT
        users.set_whatsapp_number(U, NUMBER)
        service.add_once(U, "wa now", date(2026, 11, 22), time(14, 0), channel="whatsapp",
                         now=datetime(2026, 11, 22, 13, tzinfo=MYT))
        _, context = fake(U)
        with patch.object(reminders.whatsapp, "send_throttled", new=AsyncMock()) as send:
            await reminders.reminder_tick(context, now=datetime(2026, 11, 22, 14, 0, 30, tzinfo=MYT))
        send.assert_awaited_once()
        self.assertEqual(send.await_args.args[0], NUMBER)
        self.assertIn("wa now", send.await_args.args[1])
        self.assertEqual([c for c in context.bot.send_message.call_args_list if "wa now" in str(c)], [])   # not on Telegram
