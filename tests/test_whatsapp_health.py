"""The WhatsApp connection check: quiet while healthy, heals a stopped session, tells the admin on Telegram when it stays
down or is logged out, says so when it is back, and shows up in /status. Fakes only."""
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import config
from bot import admin
from bot import whatsapp as bot_wa
from core import whatsapp
from tests.test_handlers import fake, reply

NUMBER = "60198765432"        # made up


def st(name, number=None):
    return {"state": name, "number": number, "name": None}


class Health(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        bot_wa._health.update(bad=0, alerted=False)
        self.context = MagicMock()
        self.context.bot.send_message = AsyncMock()
        self.ensure = MagicMock(return_value=st("STARTING"))
        for patcher in (patch.object(bot_wa.whatsapp, "configured", return_value=True),
                        patch.object(bot_wa.users, "any_whatsapp_number", return_value=True),
                        patch.object(bot_wa.whatsapp, "ensure_started", self.ensure)):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def check(self, *answers):
        """Run the check once per answer; an answer is a status dict or an exception. Returns the admin messages."""
        with patch.object(bot_wa.whatsapp, "status", side_effect=list(answers)):
            for _ in answers:
                await bot_wa.whatsapp_health(self.context)
        return [c.kwargs["text"] for c in self.context.bot.send_message.call_args_list]

    async def test_it_is_silent_while_everything_is_fine_or_nobody_uses_whatsapp(self):
        self.assertEqual(await self.check(*[st("WORKING", NUMBER)] * 5), [])
        with patch.object(bot_wa.users, "any_whatsapp_number", return_value=False), \
             patch.object(bot_wa.whatsapp, "status") as status:
            await bot_wa.whatsapp_health(self.context)
        status.assert_not_called()
        with patch.object(bot_wa.whatsapp, "configured", return_value=False), patch.object(bot_wa.whatsapp, "status") as status:
            await bot_wa.whatsapp_health(self.context)
        status.assert_not_called()

    async def test_logged_out_is_reported_at_once_and_only_once_then_the_recovery_is_reported(self):
        for logged_out in ("SCAN_QR_CODE", "NOT_CREATED"):
            bot_wa._health.update(bad=0, alerted=False)
            self.context.bot.send_message.reset_mock()
            messages = await self.check(st(logged_out), st(logged_out), st(logged_out), st("WORKING", NUMBER), st("WORKING", NUMBER))
            self.assertEqual(len(messages), 2, logged_out)
            self.assertIn("/linkwhatsapp", messages[0])
            self.assertIn("connected again", messages[1])
        self.assertEqual(self.context.bot.send_message.call_args.kwargs["chat_id"], config.ADMIN_TELEGRAM_ID)

    async def test_a_gateway_that_cannot_be_reached_is_reported_after_three_checks(self):
        down = whatsapp.WhatsAppError("cannot reach the WhatsApp gateway")
        self.assertEqual(await self.check(down, down), [])                       # a blip is not worth a message
        messages = await self.check(down, down, st("WORKING", NUMBER))
        self.assertEqual(len(messages), 2)
        self.assertIn("WAHA container", messages[0])
        self.assertIn("connected again", messages[1])

    async def test_a_short_problem_that_fixes_itself_never_alerts(self):
        down = whatsapp.WhatsAppError("cannot reach")
        self.assertEqual(await self.check(down, down, st("WORKING", NUMBER), down, down, st("WORKING", NUMBER)), [])

    async def test_a_stopped_or_failed_session_is_started_again_quietly(self):
        for broken in ("STOPPED", "FAILED"):
            bot_wa._health.update(bad=0, alerted=False)
            self.ensure.reset_mock()
            self.ensure.return_value = st("WORKING", NUMBER)                      # the restart worked
            self.assertEqual(await self.check(st(broken)), [], broken)
            self.ensure.assert_called_once()
            self.assertEqual(bot_wa._health, {"bad": 0, "alerted": False})
        self.ensure.reset_mock()
        self.ensure.return_value = st("STARTING")                                 # it never comes up
        messages = await self.check(st("FAILED"), st("FAILED"), st("FAILED"))
        self.assertEqual(len(messages), 1)
        self.assertIn("STARTING", messages[0])

    async def test_a_failing_telegram_does_not_break_the_check(self):
        self.context.bot.send_message.side_effect = RuntimeError("telegram is down")
        await self.check(st("SCAN_QR_CODE"))                                      # no exception escapes the job
        self.assertTrue(bot_wa._health["alerted"])


class StatusLine(unittest.IsolatedAsyncioTestCase):
    async def test_every_situation_has_a_readable_line(self):
        with patch.object(bot_wa.whatsapp, "configured", return_value=False):
            self.assertEqual(await bot_wa.status_line(), "📱 WhatsApp: not set up")
        with patch.object(bot_wa.whatsapp, "configured", return_value=True):
            with patch.object(bot_wa.whatsapp, "status", return_value=st("WORKING", NUMBER)):
                self.assertEqual(await bot_wa.status_line(), f"📱 WhatsApp: linked as +{NUMBER}")
            with patch.object(bot_wa.whatsapp, "status", return_value=st("SCAN_QR_CODE")):
                self.assertEqual(await bot_wa.status_line(), "📱 WhatsApp: ⚠️ `SCAN_QR_CODE`")   # backticks: Markdown-safe
            with patch.object(bot_wa.whatsapp, "status", side_effect=whatsapp.WhatsAppError("x")):
                self.assertIn("unreachable", await bot_wa.status_line())

    async def test_the_admin_status_command_shows_it(self):
        update, context = fake(config.ADMIN_TELEGRAM_ID)
        with patch.object(admin, "status_line", AsyncMock(return_value="📱 WhatsApp: linked as +1")):
            await admin.status(update, context)
        self.assertIn("📱 WhatsApp: linked as +1", reply(update))
