"""Shared by the website tests: a logged-in browser (httpx TestClient) for the admin or for an ordinary user, against the
LOCAL test database. Every change request carries the CSRF secret, like the real pages do."""
import unittest

from fastapi.testclient import TestClient

import config
from core import users, web_auth
from core.database import db_cursor, init_db
from web.app import create_app

ADMIN = config.ADMIN_TELEGRAM_ID
USER = -201                      # an ordinary approved user
OTHER = -202                     # a second ordinary user (to check that people cannot see each other's data)


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM expenses WHERE telegram_id IN (%s, %s, %s)", (ADMIN, USER, OTHER))
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s, %s)", (ADMIN, USER, OTHER))


class Browser:
    """A browser that is logged in as one person."""

    def __init__(self, telegram_id: int, app):
        self.client = TestClient(app, base_url="https://testserver", follow_redirects=False)
        token = web_auth.create_login_link(telegram_id)
        response = self.client.post(f"/login/{token}")
        assert response.status_code == 303, response.text
        self.csrf = web_auth.get_session(self.client.cookies.get("session"))["csrf"]

    def get(self, path, **kw):
        return self.client.get(path, **kw)

    def post(self, path, data=None, **kw):
        return self.client.post(path, data={"csrf": self.csrf, **(data or {})}, **kw)

    def htmx_post(self, path, data=None, **kw):
        """Like a button inside a page: no csrf field, the header carries it."""
        headers = {"HX-Request": "true", "X-CSRF-Token": self.csrf, **kw.pop("headers", {})}
        return self.client.post(path, data=data or {}, headers=headers, **kw)


class WebCase(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        for uid in (ADMIN, USER, OTHER):
            users.add_pending_user(uid, f"u{abs(uid)}", f"Person {abs(uid)}")
            users.approve_user(uid)
        self.app = create_app()
        self.admin = Browser(ADMIN, self.app)
        self.user = Browser(USER, self.app)
        self.addCleanup(wipe)
