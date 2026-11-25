"""Website login (migration 007, core/web_auth.py, /weblogin) and the two rules that moved into core/ so that the website
cannot get around them: only the admin may use WhatsApp, and a weekly reminder is never made twice."""
import unittest
from datetime import date, time
from unittest.mock import AsyncMock, MagicMock, patch

import psycopg2

import config
from bot import web as bot_web
from core import users, web_auth
from core.database import db_cursor, init_db, run_migrations
from core.reminders import service
from tests.test_handlers import fake, reply
from tests.test_migrations import MigrationTestCase, one

U, V = -101, -102                    # fake users used only by these tests
ADMIN = config.ADMIN_TELEGRAM_ID


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s, %s)", (U, V, ADMIN))


class Migration007(MigrationTestCase):
    def test_tables_exist_and_follow_the_user(self):
        run_migrations(self.conn)
        cur = self.conn.cursor()
        cur.execute("INSERT INTO users (telegram_id, username, full_name, approved) VALUES (1, 'a', 'A', true)")
        cur.execute("INSERT INTO web_login_links (token_hash, telegram_id, expires_at) VALUES ('h', 1, now())")
        cur.execute("INSERT INTO web_sessions (token_hash, telegram_id, csrf, expires_at) VALUES ('s', 1, 'c', now())")
        self.conn.commit()
        with self.assertRaises(psycopg2.Error):                            # a link or session needs a real user
            cur.execute("INSERT INTO web_sessions (token_hash, telegram_id, csrf, expires_at) VALUES ('t', 99, 'c', now())")
        self.conn.rollback()
        cur.execute("DELETE FROM users WHERE telegram_id = 1")
        self.conn.commit()
        self.assertEqual(one(self.conn, "SELECT count(*) FROM web_sessions"), 0)      # removed user = logged out everywhere
        self.assertEqual(one(self.conn, "SELECT count(*) FROM web_login_links"), 0)


class Login(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        for uid in (U, V):
            users.add_pending_user(uid, f"u{-uid}", "User")
        users.approve_user(U)                                              # V stays pending
        self.addCleanup(wipe)

    def expire(self, table):
        with db_cursor(commit=True) as cur:
            cur.execute(f"UPDATE {table} SET expires_at = now() - interval '1 second'")

    def test_a_link_works_once_and_becomes_a_session(self):
        token = web_auth.create_login_link(U)
        self.assertTrue(web_auth.link_is_valid(token))                     # looking is not using it up
        self.assertTrue(web_auth.link_is_valid(token))
        self.assertEqual(web_auth.consume_login_link(token), U)
        self.assertIsNone(web_auth.consume_login_link(token))              # the second time: no
        self.assertFalse(web_auth.link_is_valid(token))
        cookie, csrf = web_auth.create_session(U)
        self.assertEqual(web_auth.get_session(cookie), {"telegram_id": U, "csrf": csrf})

    def test_nothing_secret_is_stored(self):
        token = web_auth.create_login_link(U)
        cookie, csrf = web_auth.create_session(U)
        with db_cursor() as cur:
            cur.execute("SELECT token_hash FROM web_login_links UNION ALL SELECT token_hash FROM web_sessions")
            stored = {r[0] for r in cur.fetchall()}
        self.assertNotIn(token, stored)
        self.assertNotIn(cookie, stored)
        self.assertTrue(all(len(h) == 64 for h in stored))                 # SHA-256 hex

    def test_unknown_expired_and_garbage_links_are_refused(self):
        for bad in ("", None, "nope", "x" * 500):
            self.assertIsNone(web_auth.consume_login_link(bad))
            self.assertFalse(web_auth.link_is_valid(bad))
            self.assertIsNone(web_auth.get_session(bad))
        token = web_auth.create_login_link(U)
        self.expire("web_login_links")
        self.assertFalse(web_auth.link_is_valid(token))
        self.assertIsNone(web_auth.consume_login_link(token))

    def test_only_approved_users_get_in(self):
        token = web_auth.create_login_link(V)                              # pending user (the bot would not even make one)
        self.assertFalse(web_auth.link_is_valid(token))
        self.assertIsNone(web_auth.consume_login_link(token))
        cookie, _ = web_auth.create_session(V)
        self.assertIsNone(web_auth.get_session(cookie))

    def test_a_session_ends_on_logout_on_expiry_and_when_the_user_is_removed(self):
        cookie, _ = web_auth.create_session(U)
        web_auth.delete_session(cookie)
        self.assertIsNone(web_auth.get_session(cookie))
        cookie, _ = web_auth.create_session(U)
        self.expire("web_sessions")
        self.assertIsNone(web_auth.get_session(cookie))
        cookie, _ = web_auth.create_session(U)
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE users SET approved = false WHERE telegram_id = %s", (U,))   # no longer approved
        self.assertIsNone(web_auth.get_session(cookie))

    def test_logout_everywhere_only_touches_that_user(self):
        users.approve_user(V)
        a1, _ = web_auth.create_session(U)
        a2, _ = web_auth.create_session(U)
        b, _ = web_auth.create_session(V)
        self.assertEqual(web_auth.delete_all_sessions(U), 2)
        self.assertIsNone(web_auth.get_session(a1))
        self.assertIsNone(web_auth.get_session(a2))
        self.assertIsNotNone(web_auth.get_session(b))

    def test_the_csrf_secret_is_different_for_every_session(self):
        (_, c1), (_, c2) = web_auth.create_session(U), web_auth.create_session(U)
        self.assertNotEqual(c1, c2)
        self.assertGreater(len(c1), 20)


class WebLoginCommand(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        users.add_pending_user(U, "u", "U")
        users.approve_user(U)
        self.addCleanup(wipe)

    async def test_the_bot_sends_a_link_that_works_once_without_a_preview(self):
        update, context = fake(U)
        with patch.object(config, "WEB_BASE_URL", "https://ledger.example.ts.net"):
            await bot_web.web_login(update, context)
        text = reply(update)
        self.assertIn("https://ledger.example.ts.net/login/", text)
        self.assertTrue(update.message.reply_text.call_args.kwargs["link_preview_options"].is_disabled)
        token = text.split("/login/")[1].split()[0]
        self.assertEqual(web_auth.consume_login_link(token), U)
        self.assertIsNone(web_auth.consume_login_link(token))

    async def test_not_set_up_not_approved_and_logout(self):
        update, context = fake(U)
        with patch.object(config, "WEB_BASE_URL", ""):
            await bot_web.web_login(update, context)
        self.assertIn("not set up", reply(update))
        with db_cursor() as cur:
            cur.execute("SELECT count(*) FROM web_login_links WHERE telegram_id = %s", (U,))
            self.assertEqual(cur.fetchone()[0], 0)                          # no link was made
        update, context = fake(-12345)                                      # a stranger
        with patch.object(config, "WEB_BASE_URL", "https://x"):
            await bot_web.web_login(update, context)
        self.assertNotIn("https://x/login", str(update.message.reply_text.call_args_list))
        web_auth.create_session(U)
        update, context = fake(U)
        await bot_web.web_logout(update, context)
        self.assertIn("1 browser", reply(update))


class RulesThatLiveInCore(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        for uid in (U, ADMIN):
            users.add_pending_user(uid, f"u{uid}", "User")
            users.approve_user(uid)
        self.addCleanup(wipe)

    def test_only_the_admin_can_create_whatsapp_reminders_at_any_door(self):
        self.assertTrue(service.whatsapp_allowed(ADMIN))
        self.assertFalse(service.whatsapp_allowed(U))
        with self.assertRaisesRegex(ValueError, "only available to the admin"):
            service.add_once(U, "x", date(2099, 1, 1), time(9, 0), channel="whatsapp", recipient="60123456789")
        with self.assertRaisesRegex(ValueError, "only available to the admin"):
            service.add_weekly(U, "x", [0], time(9, 0), channel="whatsapp", recipient="60123456789")
        service.add_once(ADMIN, "x", date(2099, 1, 1), time(9, 0), channel="whatsapp", recipient="60123456789")
        service.add_once(U, "x", date(2099, 1, 1), time(9, 0))              # Telegram is for everybody

    def test_a_weekly_reminder_is_never_made_twice_but_may_go_to_other_places(self):
        service.add_weekly(U, "Gym", [0], time(9, 0))
        with self.assertRaisesRegex(ValueError, "already exists"):
            service.add_weekly(U, " gym ", [2], time(10, 0))                # same text, other day: still a duplicate
        service.add_weekly(U, "Run", [0], time(9, 0))
        service.add_weekly(ADMIN, "Gym", [0], time(9, 0), channel="whatsapp", recipient="60123456789")
        service.add_weekly(ADMIN, "Gym", [0], time(9, 0), channel="whatsapp", recipient="60199999999")   # another person
        with self.assertRaisesRegex(ValueError, "already exists"):
            service.add_weekly(ADMIN, "gym", [1], time(9, 0), channel="whatsapp", recipient="60123456789")
        self.assertTrue(service.weekly_exists(U, "GYM", "telegram"))
        self.assertFalse(service.weekly_exists(U, "GYM", "whatsapp", "60123456789"))


if __name__ == "__main__":
    unittest.main()
