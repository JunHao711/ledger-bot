"""The website's frame: login pages, sessions, CSRF, security headers, the home page. Local test database; WAHA is a patch."""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import config

from core import expense_store as store
from core import web_auth
from core.database import db_cursor
from tests.web_helpers import ADMIN, USER, WebCase
from web import routes_home
from web.app import create_app


class Login(WebCase):
    def anon(self):
        return TestClient(self.app, base_url="https://testserver", follow_redirects=False)

    def test_a_visitor_who_is_not_logged_in_is_sent_to_the_login_page(self):
        client = self.anon()
        for path in ("/", "/more", "/expenses", "/reminders"):
            response = client.get(path)
            self.assertEqual((response.status_code, response.headers["location"]), (303, "/login"), path)
        response = client.get("/", headers={"HX-Request": "true"})              # a button inside a page
        self.assertEqual((response.status_code, response.headers["hx-redirect"]), (401, "/login"))
        page = client.get("/login")
        self.assertEqual(page.status_code, 200)
        self.assertIn("/weblogin", page.text)

    def test_the_link_page_needs_a_button_press_so_a_preview_cannot_use_it_up(self):
        client, token = self.anon(), web_auth.create_login_link(ADMIN)
        for _ in range(3):
            page = client.get(f"/login/{token}")                                 # a link preview / scanner only does this
            self.assertEqual(page.status_code, 200)
            self.assertIn('method="post"', page.text)
        self.assertEqual(client.post(f"/login/{token}").status_code, 303)        # the person presses the button
        self.assertEqual(client.get(f"/login/{token}").status_code, 410)         # and now it is used up
        self.assertEqual(self.anon().post(f"/login/{token}").status_code, 410)

    def test_the_session_cookie_is_locked_down(self):
        token = web_auth.create_login_link(ADMIN)
        response = self.anon().post(f"/login/{token}")
        cookie = response.headers["set-cookie"].lower()
        for flag in ("httponly", "secure", "samesite=lax", "path=/"):
            self.assertIn(flag, cookie)
        self.assertEqual(response.headers["location"], "/")

    def test_bad_expired_and_unapproved_links_get_a_clear_page_not_a_session(self):
        for bad in ("nope", "x" * 300):
            response = self.anon().post(f"/login/{bad}")
            self.assertEqual(response.status_code, 410)
            self.assertNotIn("set-cookie", response.headers)
            self.assertIn("/weblogin", response.text)
        token = web_auth.create_login_link(ADMIN)
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE web_login_links SET expires_at = now() - interval '1 second'")
        self.assertEqual(self.anon().get(f"/login/{token}").status_code, 410)

    def test_logout_ends_the_session_and_needs_the_secret(self):
        self.assertEqual(self.admin.client.post("/logout").status_code, 403)     # no csrf: refused, still logged in
        self.assertEqual(self.admin.get("/").status_code, 200)
        old_cookie = self.admin.client.cookies.get("session")
        self.assertEqual(self.admin.post("/logout").status_code, 303)
        self.assertEqual(self.admin.get("/").status_code, 303)                   # the cookie is gone...
        self.admin.client.cookies.set("session", old_cookie)                     # ...and even a copy of it is worthless now
        self.assertEqual(self.admin.get("/").status_code, 303)
        self.assertIsNone(web_auth.get_session(old_cookie))

    def test_changes_without_the_right_secret_are_refused_everywhere(self):
        for bad in (None, "", "wrong"):
            data = {"csrf": bad} if bad is not None else {}
            self.assertEqual(self.admin.client.post("/logout", data=data).status_code, 403, bad)
        response = self.admin.client.post("/logout", data={}, headers={"X-CSRF-Token": "wrong"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.user.client.post("/logout", data={"csrf": self.admin.csrf}).status_code, 403)   # somebody else's secret
        self.assertEqual(self.admin.htmx_post("/logout").status_code, 303)                                    # the header works too

    def test_a_person_who_is_no_longer_approved_is_logged_out_at_once(self):
        self.assertEqual(self.user.get("/").status_code, 200)
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE users SET approved = false WHERE telegram_id = %s", (USER,))
        self.assertEqual(self.user.get("/").status_code, 303)


class Frame(WebCase):
    def test_security_headers_on_every_page_and_no_caching_of_private_pages(self):
        for browser, path in ((self.admin, "/"), (self.admin, "/login"), (self.admin, "/nope"), (self.admin, "/healthz")):
            headers = browser.get(path).headers
            self.assertIn("default-src 'self'", headers["content-security-policy"], path)
            self.assertIn("script-src 'self'", headers["content-security-policy"])
            self.assertIn("frame-ancestors 'none'", headers["content-security-policy"])
            self.assertEqual(headers["x-content-type-options"], "nosniff")
            self.assertEqual(headers["x-frame-options"], "DENY")
            self.assertEqual(headers["referrer-policy"], "no-referrer")
            self.assertEqual(headers["cache-control"], "no-store", path)
        static = self.admin.get("/static/tailwind.css")
        self.assertEqual(static.status_code, 200)
        self.assertNotEqual(static.headers.get("cache-control"), "no-store")

    def test_pages_load_nothing_from_other_sites_and_use_no_inline_scripts_or_styles(self):
        for path in ("/", "/more", "/login"):
            html = self.admin.get(path).text
            self.assertNotIn("http://", html.replace("http://www.w3.org", ""), path)
            self.assertNotIn("https://", html, path)
            self.assertNotIn(" style=", html, path)
            self.assertNotIn("onclick=", html, path)
            for tag in html.split("<script")[1:]:
                self.assertIn(" src=", tag.split(">")[0], path)                    # every script comes from /static

    def test_browsers_are_told_to_keep_using_https_only_when_it_is_https(self):
        self.assertIn("max-age", self.admin.get("/login").headers["strict-transport-security"])
        with patch.object(config, "WEB_COOKIE_SECURE", False):                  # plain http on localhost while developing
            self.assertNotIn("strict-transport-security", self.admin.get("/login").headers)

    def test_the_api_docs_are_not_published(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.admin.get(path).status_code, 404, path)

    def test_missing_pages_and_healthz(self):
        response = self.admin.get("/no-such-page")
        self.assertEqual(response.status_code, 404)
        self.assertIn("Not found", response.text)
        self.assertEqual(self.admin.get("/healthz").json(), {"ok": True})
        self.assertEqual(TestClient(self.app, base_url="https://testserver").get("/healthz").status_code, 200)   # no login needed

    def test_the_two_languages_and_the_menu(self):
        html = self.admin.get("/more").text
        self.assertIn("Monthly bills", html)
        self.assertIn("每月固定开销", html)
        self.assertIn("/whatsapp", html)                                         # the admin sees the WhatsApp and Admin entries
        self.assertIn("/admin", html)
        html = self.user.get("/more").text
        self.assertNotIn('href="/whatsapp"', html)                               # an ordinary user does not
        self.assertNotIn('href="/admin"', html)
        self.assertNotIn('href="/contacts"', self.user.get("/").text)            # nor the contacts tab


class Home(WebCase):
    def setUp(self):
        super().setUp()
        patcher = patch.object(routes_home, "whatsapp_state", return_value={"state": "WORKING", "number": "60100000001"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_it_shows_the_person_their_own_month_and_nothing_of_anybody_elses(self):
        from datetime import datetime
        from core.reminders.schedule import MYT
        today = datetime.now(MYT).strftime("%Y-%m-%d")
        store.save_day(USER, {"lunch": 12.5, "other": 100}, today)
        page = self.user.get("/").text
        self.assertIn("RM 112.50", page)
        self.assertIn("Person 201", page)
        self.assertNotIn("RM 112.50", self.admin.get("/").text)                  # the admin's own month is empty
        self.assertIn("Nothing logged yet", self.admin.get("/").text)

    def test_the_whatsapp_card_is_for_the_admin_only(self):
        self.assertIn("Connected", self.admin.get("/").text)
        self.assertIn("+60100000001", self.admin.get("/").text)
        page = self.user.get("/").text
        self.assertNotIn("Manage connection", page)
        self.assertNotIn('href="/whatsapp"', page)

    def test_whatsapp_states_are_all_shown(self):
        for state, word in (("SCAN_QR_CODE", "Logged out"), ("UNREACHABLE", "Unreachable"), ("NOT_SET_UP", "Not set up"),
                            ("STARTING", "STARTING")):
            with patch.object(routes_home, "whatsapp_state", return_value={"state": state, "number": None}):
                self.assertIn(word, self.admin.get("/").text, state)

    def test_upcoming_reminders_are_listed_soonest_first(self):
        from datetime import date, time, timedelta
        from core.reminders import service
        from core.reminders.schedule import MYT
        from datetime import datetime
        day = (datetime.now(MYT) + timedelta(days=3)).date()
        service.add_once(USER, "later one", day + timedelta(days=2), time(9, 0))
        service.add_once(USER, "sooner one", day, time(9, 0))
        page = self.user.get("/").text
        self.assertLess(page.index("sooner one"), page.index("later one"))


if __name__ == "__main__":
    unittest.main()


class ErrorPages(WebCase):
    def test_a_refused_page_shows_the_menu_and_says_who_you_are(self):
        response = self.user.get("/admin")
        self.assertEqual(response.status_code, 403)
        self.assertIn("Admin only", response.text)
        self.assertIn("You are signed in as", response.text)
        self.assertIn("Person 201", response.text)                              # the name
        self.assertIn('aria-label="Sidebar"', response.text)                    # the menu is there
        self.assertIn("Member", response.text)

    def test_an_error_page_for_somebody_who_is_not_logged_in_has_no_menu(self):
        response = TestClient(self.app, base_url="https://testserver", follow_redirects=False).get("/no-such-page")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn('aria-label="Sidebar"', response.text)
        self.assertNotIn("You are signed in as", response.text)
