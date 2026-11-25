"""Linking the dedicated WhatsApp number: the WAHA client against a fake WAHA server, and the /linkwhatsapp flow
(QR shown, refreshed in place while it rotates, deleted afterwards). No real WhatsApp, no real Telegram."""
import asyncio
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from unittest.mock import AsyncMock, MagicMock, patch

import config
from bot import whatsapp as bot_wa
from core import whatsapp

KEY = "test-key"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-"


class FakeWaha:
    """A tiny stand-in for WAHA. `state` is None (no session yet) or a WAHA status string."""
    state = None
    qr_version = 0
    requests = []
    registered = set()          # phone numbers that "exist on WhatsApp"
    typing_broken = False       # startTyping / stopTyping answer 500
    refuse = False              # sendText answers 400
    groups = []                 # what GET /api/default/groups answers (a list, or a dict keyed by group id)

    @classmethod
    def reset(cls, state=None):
        cls.state, cls.qr_version, cls.requests = state, 0, []
        cls.registered, cls.typing_broken, cls.refuse, cls.groups = set(), False, False, []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body=b"", ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        FakeWaha.requests.append((method, self.path, body, self.headers.get("X-Api-Key")))
        if self.headers.get("X-Api-Key") != KEY:
            return self._send(401, b'{"message":"Unauthorized"}')
        if method == "GET" and self.path == "/api/sessions/default":
            if FakeWaha.state is None:
                return self._send(404, b"{}")
            me = {"id": "60123456789@c.us", "pushName": "Dedicated"} if FakeWaha.state == "WORKING" else None
            return self._send(200, json.dumps({"name": "default", "status": FakeWaha.state, "me": me}).encode())
        if method == "POST" and self.path == "/api/sessions/default/start" and FakeWaha.state == "FAILED":
            return self._send(201, b"{}")        # like the real WAHA: answers 201 but a FAILED session stays FAILED
        if method == "POST" and self.path in ("/api/sessions", "/api/sessions/default/start", "/api/sessions/default/restart"):
            FakeWaha.state = "STARTING"
            return self._send(201, b"{}")
        if method == "GET" and self.path == "/api/default/auth/qr":
            if FakeWaha.state != "SCAN_QR_CODE":
                return self._send(422, b"{}")
            return self._send(200, PNG + str(FakeWaha.qr_version).encode(), "image/png")
        if method == "GET" and self.path.startswith("/api/contacts/check-exists"):
            if FakeWaha.state != "WORKING":
                return self._send(422, b"{}")
            phone = parse_qs(urlparse(self.path).query)["phone"][0]
            return self._send(200, json.dumps({"numberExists": phone in FakeWaha.registered}).encode())
        if method == "POST" and self.path == "/api/sessions/default/logout":
            FakeWaha.state = "SCAN_QR_CODE"                  # like WAHA: logged out, then started again, so it shows a QR code
            FakeWaha.qr_version += 1
            return self._send(201, b"{}")
        if method == "GET" and self.path == "/api/default/groups":
            if FakeWaha.state != "WORKING":
                return self._send(422, b"{}")
            return self._send(200, json.dumps(FakeWaha.groups).encode())
        if method == "POST" and self.path in ("/api/startTyping", "/api/stopTyping"):
            return self._send(500 if FakeWaha.typing_broken else 201, b"{}")
        if method == "POST" and self.path == "/api/sendText":
            if FakeWaha.state != "WORKING":
                return self._send(422, b"{}")
            return self._send(400 if FakeWaha.refuse else 201, b'{"message":"bad"}' if FakeWaha.refuse else b"{}")
        self._send(404, b"{}")

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


class WahaClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeWaha.reset()
        for patcher in (patch.object(config, "WAHA_URL", self.url), patch.object(config, "WAHA_API_KEY", KEY)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_no_session_yet(self):
        self.assertEqual(whatsapp.status(), {"state": "NOT_CREATED", "number": None, "name": None})

    def test_a_linked_session_reports_the_number_and_name(self):
        FakeWaha.state = "WORKING"
        self.assertEqual(whatsapp.status(), {"state": "WORKING", "number": "60123456789", "name": "Dedicated"})

    def test_ensure_started_creates_a_missing_session_and_sends_the_key(self):
        self.assertEqual(whatsapp.ensure_started()["state"], "STARTING")
        creates = [r for r in FakeWaha.requests if r[0] == "POST"]
        self.assertEqual(creates, [("POST", "/api/sessions", {"name": "default", "start": True}, KEY)])

    def test_ensure_started_starts_a_stopped_session_restarts_a_failed_one_and_leaves_running_ones_alone(self):
        for state, endpoint in (("STOPPED", "/api/sessions/default/start"), ("FAILED", "/api/sessions/default/restart")):
            FakeWaha.reset(state)
            self.assertEqual(whatsapp.ensure_started()["state"], "STARTING", state)   # FAILED + /start would stay FAILED
            self.assertEqual([r[1] for r in FakeWaha.requests if r[0] == "POST"], [endpoint])
        for state in ("SCAN_QR_CODE", "WORKING", "STARTING"):
            FakeWaha.reset(state)
            self.assertEqual(whatsapp.ensure_started()["state"], state)
            self.assertEqual([r for r in FakeWaha.requests if r[0] == "POST"], [])

    def test_the_qr_code_is_a_png_only_while_waiting_for_a_scan(self):
        FakeWaha.state = "SCAN_QR_CODE"
        self.assertTrue(whatsapp.qr_png().startswith(b"\x89PNG"))
        FakeWaha.state = "WORKING"
        with self.assertRaises(whatsapp.WhatsAppError):
            whatsapp.qr_png()

    def test_a_wrong_key_unreachable_gateway_and_missing_settings_are_clear_errors(self):
        with patch.object(config, "WAHA_API_KEY", "wrong"), self.assertRaisesRegex(whatsapp.WhatsAppError, "API key"):
            whatsapp.status()
        with patch.object(config, "WAHA_URL", "http://127.0.0.1:1"), self.assertRaisesRegex(whatsapp.WhatsAppError, "cannot reach"):
            whatsapp.status()
        with patch.object(config, "WAHA_URL", None):
            self.assertFalse(whatsapp.configured())
            with self.assertRaises(whatsapp.NotConfigured):
                whatsapp.status()


def message():
    qr_message = MagicMock()
    qr_message.edit_media = AsyncMock()
    qr_message.delete = AsyncMock()
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    msg.reply_photo = AsyncMock(return_value=qr_message)
    return msg, qr_message


def admin_update(msg, user_id=None):
    update = MagicMock()
    update.effective_user.id = config.ADMIN_TELEGRAM_ID if user_id is None else user_id
    update.message = msg
    return update


def state(name, number=None):
    return {"state": name, "number": number, "name": None}


class LinkFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        bot_wa._linking = False
        bot_wa._tasks.clear()
        for patcher in (patch.object(bot_wa, "POLL", 0.01), patch.object(bot_wa, "LINK_WINDOW", 0.6),
                        patch.object(bot_wa, "START_WAIT", 0.2), patch.object(bot_wa.whatsapp, "configured", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def run_command(self, msg, ensure=None, statuses=(), qrs=(PNG,), user_id=None):
        """Run /linkwhatsapp and wait for the background task. statuses / qrs are what WAHA 'answers' in turn
        (the last answer repeats forever)."""
        def forever(items):
            items = list(items)
            return lambda *a: items.pop(0) if len(items) > 1 else items[0]
        with patch.object(bot_wa.whatsapp, "ensure_started", return_value=ensure or state("SCAN_QR_CODE")), \
             patch.object(bot_wa.whatsapp, "status", side_effect=forever(statuses or [state("SCAN_QR_CODE")])), \
             patch.object(bot_wa.whatsapp, "qr_png", side_effect=forever(qrs)):
            await bot_wa.link_whatsapp(admin_update(msg, user_id), MagicMock())
            started = bool(bot_wa._tasks)
            await asyncio.gather(*list(bot_wa._tasks))
        return started

    async def test_a_successful_link_shows_a_fresh_qr_then_deletes_it(self):
        msg, qr = message()
        started = await self.run_command(msg, statuses=[state("SCAN_QR_CODE")] * 4 + [state("WORKING", "60123456789")],
                                         qrs=[PNG + b"1", PNG + b"1", PNG + b"2", PNG + b"2"])
        self.assertTrue(started)
        msg.reply_photo.assert_called_once()
        self.assertIn("DEDICATED", msg.reply_photo.call_args.kwargs["caption"])
        self.assertEqual(qr.edit_media.call_count, 1)                           # only when the QR really changed
        qr.delete.assert_called_once()                                           # never left in the chat
        self.assertIn("linked as +60123456789", msg.reply_text.call_args.args[0])
        self.assertFalse(bot_wa._linking)

    async def test_nobody_scans_in_time(self):
        msg, qr = message()
        await self.run_command(msg)                                              # stays SCAN_QR_CODE forever
        self.assertIn("Nobody scanned", msg.reply_text.call_args.args[0])
        qr.delete.assert_called_once()
        self.assertFalse(bot_wa._linking)

    async def test_a_session_that_never_produces_a_qr_gives_up_with_its_state(self):
        msg, qr = message()
        await self.run_command(msg, ensure=state("STARTING"), statuses=[state("STARTING")])
        msg.reply_photo.assert_not_called()
        self.assertIn("did not produce a QR code (state: STARTING)", msg.reply_text.call_args.args[0])
        self.assertFalse(bot_wa._linking)

    async def test_gateway_trouble_while_waiting_is_reported_and_cleaned_up(self):
        msg, qr = message()
        with patch.object(bot_wa.whatsapp, "ensure_started", return_value=state("SCAN_QR_CODE")), \
             patch.object(bot_wa.whatsapp, "status", side_effect=[state("SCAN_QR_CODE"), whatsapp.WhatsAppError("cannot reach the WhatsApp gateway")]), \
             patch.object(bot_wa.whatsapp, "qr_png", return_value=PNG):
            await bot_wa.link_whatsapp(admin_update(msg), MagicMock())
            await asyncio.gather(*list(bot_wa._tasks))
        self.assertIn("cannot reach", msg.reply_text.call_args.args[0])
        qr.delete.assert_called_once()
        self.assertFalse(bot_wa._linking)

    async def test_already_linked_does_not_start_anything(self):
        msg, _ = message()
        started = await self.run_command(msg, ensure=state("WORKING", "60123456789"))
        self.assertFalse(started)
        self.assertIn("already linked as +60123456789", msg.reply_text.call_args.args[0])
        msg.reply_photo.assert_not_called()

    async def test_the_gateway_being_down_at_the_start_is_reported_and_not_stuck(self):
        msg, _ = message()
        with patch.object(bot_wa.whatsapp, "ensure_started", side_effect=whatsapp.WhatsAppError("cannot reach the WhatsApp gateway")):
            await bot_wa.link_whatsapp(admin_update(msg), MagicMock())
        self.assertIn("cannot reach", msg.reply_text.call_args.args[0])
        self.assertFalse(bot_wa._linking)
        self.assertEqual(bot_wa._tasks, set())

    async def test_not_configured(self):
        msg, _ = message()
        with patch.object(bot_wa.whatsapp, "configured", return_value=False):
            await bot_wa.link_whatsapp(admin_update(msg), MagicMock())
        self.assertEqual(msg.reply_text.call_args.args[0], bot_wa.NOT_CONFIGURED)

    async def test_only_the_admin_can_ask_for_a_qr_code(self):
        msg, _ = message()
        started = await self.run_command(msg, user_id=config.ADMIN_TELEGRAM_ID + 1)
        self.assertFalse(started)
        msg.reply_text.assert_not_called()
        msg.reply_photo.assert_not_called()

    async def test_a_second_request_while_one_is_running_is_refused_and_the_bot_stays_responsive(self):
        msg, _ = message()
        with patch.object(bot_wa.whatsapp, "ensure_started", return_value=state("SCAN_QR_CODE")), \
             patch.object(bot_wa.whatsapp, "status", return_value=state("SCAN_QR_CODE")), \
             patch.object(bot_wa.whatsapp, "qr_png", return_value=PNG):
            await bot_wa.link_whatsapp(admin_update(msg), MagicMock())           # returns at once: work is in the background
            self.assertTrue(bot_wa._linking)
            second, _ = message()
            await bot_wa.link_whatsapp(admin_update(second), MagicMock())
            self.assertEqual(second.reply_text.call_args.args[0], bot_wa.IN_PROGRESS)
            await asyncio.gather(*list(bot_wa._tasks))
