"""The website's remaining pages: WhatsApp linking (QR in the page), the admin overview, monthly bills, log out everywhere.
WhatsApp is a patch; the database is the local test one."""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from core import recurring, web_auth, whatsapp
from core.database import db_cursor
from tests.web_helpers import ADMIN, OTHER, USER, WebCase

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-qr"


def state(name, number=None):
    return {"state": name, "number": number, "name": "Lim" if number else None}


class WhatsAppPage(WebCase):
    def setUp(self):
        super().setUp()
        self.patches = {}
        for name, value in (("configured", True), ("status", state("WORKING", "60100000001")), ("qr_png", PNG),
                            ("ensure_started", state("STARTING"))):
            patcher = patch.object(whatsapp, name, return_value=value)
            self.addCleanup(patcher.stop)
            self.patches[name] = patcher.start()

    def test_only_the_admin_may_see_or_use_any_of_it(self):
        for method, path in (("get", "/whatsapp"), ("get", "/whatsapp/panel"), ("get", "/whatsapp/qr.png"), ("post", "/whatsapp/connect")):
            response = self.user.get(path) if method == "get" else self.user.post(path)
            self.assertEqual(response.status_code, 403, path)
        self.patches["ensure_started"].assert_not_called()
        self.patches["qr_png"].assert_not_called()
        anonymous = TestClient(self.app, base_url="https://testserver", follow_redirects=False)
        self.assertEqual(anonymous.get("/whatsapp/qr.png").status_code, 303)             # the QR needs a login too

    def test_connected_shows_the_number_and_stops_polling(self):
        html = self.admin.get("/whatsapp").text
        self.assertIn("Connected", html)
        self.assertIn("+60100000001", html)
        self.assertNotIn("hx-get", html)
        self.assertNotIn("/whatsapp/qr.png", html)

    def test_waiting_for_a_scan_shows_the_qr_and_keeps_polling(self):
        self.patches["status"].return_value = state("SCAN_QR_CODE")
        html = self.admin.get("/whatsapp").text
        self.assertIn('src="/whatsapp/qr.png?t=', html)
        self.assertIn('hx-get="/whatsapp/panel"', html)
        self.assertIn("hx-trigger=\"every 4s\"", html)
        self.assertIn("Linked devices", html)
        panel = self.admin.get("/whatsapp/panel", headers={"HX-Request": "true"}).text          # what the poll fetches
        self.assertIn("/whatsapp/qr.png", panel)
        self.assertNotIn("<html", panel)                                                        # a fragment, not a page

    def test_the_qr_image_is_a_png_that_is_never_cached(self):
        response = self.admin.get("/whatsapp/qr.png")
        self.assertEqual((response.status_code, response.headers["content-type"], response.content), (200, "image/png", PNG))
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.patches["qr_png"].side_effect = whatsapp.WhatsAppError("no QR code available right now")
        self.assertEqual(self.admin.get("/whatsapp/qr.png").status_code, 404)

    def test_stopped_failed_or_missing_sessions_offer_a_connect_button_that_starts_them(self):
        for name in ("STOPPED", "FAILED", "NOT_CREATED"):
            self.patches["status"].return_value = state(name)
            self.assertIn('hx-post="/whatsapp/connect"', self.admin.get("/whatsapp").text, name)
        self.patches["ensure_started"].reset_mock()
        self.patches["status"].return_value = state("SCAN_QR_CODE")
        response = self.admin.htmx_post("/whatsapp/connect")
        self.assertEqual(response.status_code, 200)
        self.patches["ensure_started"].assert_called_once()
        self.assertIn("/whatsapp/qr.png", response.text)
        self.assertEqual(self.admin.client.post("/whatsapp/connect").status_code, 403)         # no secret, no start

    def test_trouble_is_explained_and_the_page_retries(self):
        self.patches["status"].side_effect = whatsapp.WhatsAppError("cannot reach the WhatsApp gateway")
        html = self.admin.get("/whatsapp").text
        self.assertIn("Unreachable", html)
        self.assertIn("cannot reach the WhatsApp gateway", html)
        self.assertIn("hx-get", html)
        self.patches["status"].side_effect = None
        self.patches["configured"].return_value = False
        html = self.admin.get("/whatsapp").text
        self.assertIn("not set up", html.lower())
        self.assertNotIn("hx-get", html)
        self.patches["configured"].return_value = True
        self.patches["status"].return_value = state("STARTING")
        self.assertIn("Starting", self.admin.get("/whatsapp").text)
        self.patches["ensure_started"].side_effect = whatsapp.WhatsAppError("boom")
        self.patches["status"].return_value = state("STOPPED")
        self.assertEqual(self.admin.htmx_post("/whatsapp/connect").status_code, 200)           # never an error page


class Admin(WebCase):
    def test_only_the_admin_and_it_lists_people_and_pending_requests(self):
        self.assertEqual(self.user.get("/admin").status_code, 403)
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE users SET approved = false WHERE telegram_id = %s", (OTHER,))
        html = self.admin.get("/admin").text
        self.assertIn("Person 201", html)
        self.assertIn("Approved", html)
        self.assertIn("已批准", html)
        self.assertIn("waiting for approval", html)
        self.assertIn("/approve", html)
        self.assertLess(html.index("Person 202"), html.index("Person 201"))                   # waiting people first

    def test_the_sending_counts(self):
        from datetime import date, datetime, time
        import asyncio
        from core.reminders import engine, service
        from core.reminders.schedule import MYT

        async def ok(recipient, text):
            return None
        service.add_once(USER, "x", date(2026, 11, 22), time(14, 0), now=datetime(2026, 11, 22, 13, tzinfo=MYT))
        engine.schedule_due(datetime(2026, 11, 22, 14, 0, 30, tzinfo=MYT))
        before = service.delivery_stats(7)
        self.assertEqual(set(before), {"sent", "pending", "failed", "skipped"})
        html = self.admin.get("/admin").text
        self.assertIn("已发送", html)
        self.assertIn("失败", html)


class MonthlyBills(WebCase):
    def test_add_list_remove_and_the_bot_sees_the_same_list(self):
        response = self.user.post("/recurring", {"name": "Gym", "amount": "1,108.5", "day": "1"})
        self.assertEqual(response.headers["location"], "/recurring?msg=added")
        self.assertEqual(recurring.get_user_items(USER), [{"name": "Gym", "amount": 1108.5, "day": 1}])
        html = self.user.get("/recurring").text
        self.assertIn("RM 1,108.50", html)
        self.assertIn("08:00", html)                                                        # default 00:00 UTC = 08:00 Malaysia
        self.assertEqual(self.user.client.post("/recurring/delete", data={"name": "Gym"}).status_code, 403)
        self.assertEqual(self.user.post("/recurring/delete", {"name": "gym"}).headers["location"], "/recurring?msg=deleted")
        self.assertEqual(recurring.get_user_items(USER), [])
        self.assertEqual(self.user.post("/recurring/delete", {"name": "gym"}).status_code, 404)

    def test_every_mistake_is_explained_and_keeps_the_typing(self):
        for fields, words in (({"name": "", "amount": "5", "day": "1"}, "one word"), ({"name": "two words", "amount": "5", "day": "1"}, "one word"),
                              ({"name": "gym", "amount": "abc", "day": "1"}, "must be a number"),
                              ({"name": "gym", "amount": "0", "day": "1"}, "more than 0"), ({"name": "gym", "amount": "-5", "day": "1"}, "more than 0"),
                              ({"name": "gym", "amount": "nan", "day": "1"}, "more than 0"),
                              ({"name": "gym", "amount": "5", "day": "29"}, "1 to 28"), ({"name": "gym", "amount": "5", "day": "0"}, "1 to 28"),
                              ({"name": "gym", "amount": "5", "day": "x"}, "1 to 28")):
            response = self.user.post("/recurring", fields)
            self.assertEqual(response.status_code, 400, fields)
            self.assertIn(words, response.text, fields)
        self.assertEqual(recurring.get_user_items(USER), [])
        self.user.post("/recurring", {"name": "gym", "amount": "5", "day": "1"})
        self.assertIn("already exists", self.user.post("/recurring", {"name": "GYM", "amount": "9", "day": "2"}).text)

    def test_people_only_see_and_remove_their_own_bills(self):
        recurring_add = recurring.add_item
        recurring_add(OTHER, "secret", 50, 3)
        self.assertNotIn("secret", self.user.get("/recurring").text)
        self.assertEqual(self.user.post("/recurring/delete", {"name": "secret"}).status_code, 404)
        self.assertEqual(len(recurring.get_user_items(OTHER)), 1)

    def test_a_saved_log_time_is_shown_in_malaysia_time(self):
        recurring.set_log_time(USER, "23:30")
        self.assertIn("07:30", self.user.get("/recurring").text)                            # 23:30 UTC = 07:30 the next morning


class LogoutEverywhere(WebCase):
    def test_every_browser_of_the_person_is_logged_out_but_not_other_people(self):
        second = type(self.user)(USER, self.app)                                            # a second browser, same person
        self.assertEqual(self.user.get("/").status_code, 200)
        self.assertEqual(second.get("/").status_code, 200)
        self.assertEqual(self.user.client.post("/logout-all").status_code, 403)             # needs the secret
        self.assertEqual(self.user.post("/logout-all").headers["location"], "/login")
        self.assertEqual(self.user.get("/").status_code, 303)
        self.assertEqual(second.get("/").status_code, 303)
        self.assertEqual(self.admin.get("/").status_code, 200)

    def test_the_more_page_offers_both(self):
        html = self.user.get("/more").text
        self.assertIn('action="/logout"', html)
        self.assertIn('action="/logout-all"', html)


if __name__ == "__main__":
    unittest.main()
