"""Sending on WhatsApp: number handling, the WAHA client (fake server), the throttle, and the reminder tick. No real WhatsApp, no real Telegram. Numbers here are made up."""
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

    def test_a_group_is_sent_to_by_its_own_id_not_as_a_phone_number(self):
        group = "120363012345678901@g.us"
        whatsapp.send_text(group, "dinner at 7")
        self.assertEqual({body["chatId"] for _, body in self.posts()}, {group})               # never 1203...@g.us@c.us
        self.assertEqual(self.posts()[-1], ("/api/sendText", {"session": "default", "chatId": group, "text": "dinner at 7"}))
        self.assertEqual(whatsapp.chat_id_for(NUMBER), f"{NUMBER}@c.us")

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
        with self.assertRaisesRegex(whatsapp.WhatsAppError, "no recipient"):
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


class WhatsAppReminders(DbCase):
    async def test_usage_text_names_the_right_command(self):
        update, context = fake(U, "2099-12-31")
        await reminders.remind_wa(update, context)
        self.assertIn("/remindwa", reply(update))
        update, context = fake(U, "09:30")
        await reminders.add_weekly_wa(update, context)
        self.assertIn("/addweeklywa", reply(update))

    async def test_the_tick_delivers_whatsapp_reminders_through_the_whatsapp_sender(self):
        from datetime import date, time, datetime
        from core.reminders.schedule import MYT
        with patch.object(service, "whatsapp_allowed", return_value=True):
            service.add_once(U, "wa now", date(2026, 11, 22), time(14, 0), channel="whatsapp",
                             now=datetime(2026, 11, 22, 13, tzinfo=MYT), recipient=NUMBER)
        _, context = fake(U)
        with patch.object(reminders.whatsapp, "send_throttled", new=AsyncMock()) as send:
            await reminders.reminder_tick(context, now=datetime(2026, 11, 22, 14, 0, 30, tzinfo=MYT))
        send.assert_awaited_once()
        self.assertEqual(send.await_args.args[0], NUMBER)
        self.assertIn("wa now", send.await_args.args[1])
        self.assertEqual([c for c in context.bot.send_message.call_args_list if "wa now" in str(c)], [])   # not on Telegram

    async def test_the_admin_is_told_once_an_hour_when_the_safety_cap_holds_messages_back(self):
        from datetime import datetime, timedelta
        from core.reminders import engine
        from core.reminders.schedule import MYT
        held = engine.TickResult(deferred=3)
        t0 = datetime(2026, 11, 22, 14, 0, tzinfo=MYT)
        _, context = fake(U)
        with patch.object(reminders.engine, "run_tick", AsyncMock(return_value=held)), \
             patch.dict(reminders._cap_alert, {"at": None}):
            await reminders.reminder_tick(context, now=t0)
            await reminders.reminder_tick(context, now=t0 + timedelta(minutes=1))       # the next minute: no new message
            await reminders.reminder_tick(context, now=t0 + timedelta(minutes=30))
            self.assertEqual(context.bot.send_message.await_count, 1)
            text = context.bot.send_message.call_args.kwargs["text"]
            self.assertIn("safety limit", text)
            self.assertIn("3 reminder(s)", text)
            self.assertEqual(context.bot.send_message.call_args.kwargs["chat_id"], ADMIN)
            await reminders.reminder_tick(context, now=t0 + timedelta(minutes=61))      # an hour later: again
            self.assertEqual(context.bot.send_message.await_count, 2)
            context.bot.send_message.reset_mock()
            with patch.object(reminders.engine, "run_tick", AsyncMock(return_value=engine.TickResult())):
                await reminders.reminder_tick(context, now=t0 + timedelta(hours=3))     # nothing held back: silence
            context.bot.send_message.assert_not_called()
