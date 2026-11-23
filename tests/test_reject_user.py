"""Deleting a user who has expenses: refused by default, allowed only after an explicit confirmation, and the
expenses go together with the user in one step. Uses the local test database."""
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

from bot import admin
from bot.common import pending_reminders
from config import ADMIN_TELEGRAM_ID
from core import users
from core.database import db_cursor, init_db
from core.reminders import service
from tests.test_handlers import fake, press, preview_buttons, reply

RICH, OTHER = -31, -32          # RICH has expenses, OTHER is an innocent bystander


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM expenses WHERE telegram_id IN (%s, %s)", (RICH, OTHER))
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (RICH, OTHER))


def count(table, user):
    with db_cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {table} WHERE telegram_id = %s", (user,))
        return cur.fetchone()[0]


class RejectUser(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        pending_reminders.clear()
        for uid, name in ((RICH, "Rich"), (OTHER, "Other")):
            users.add_pending_user(uid, name.lower(), name)
            users.approve_user(uid)
        with db_cursor(commit=True) as cur:
            cur.execute("INSERT INTO expenses (telegram_id, day, lunch, other, remarks) VALUES "
                        "(%s, '2026-01-01', 10.50, 20, 'gym(20)'), (%s, '2026-01-02', 5, 0, ''), (%s, '2026-01-01', 99, 0, '')",
                        (RICH, RICH, OTHER))

    def tearDown(self):
        wipe()

    # ── the data layer ──
    def test_summary_counts_days_and_adds_up_every_amount(self):
        self.assertEqual(users.expense_summary(RICH), (2, Decimal("35.50")))
        self.assertEqual(users.expense_summary(-999), (0, 0))

    def test_deleting_a_user_with_expenses_is_refused_by_default(self):
        with self.assertRaises(users.UserHasExpenses):
            users.reject_user(RICH)
        self.assertIsNotNone(users.get_user(RICH))
        self.assertEqual(count("expenses", RICH), 2)

    def test_explicit_delete_removes_the_expenses_with_the_user_and_nothing_else(self):
        users.reject_user(RICH, delete_expenses=True)
        self.assertIsNone(users.get_user(RICH))
        self.assertEqual(count("expenses", RICH), 0)
        self.assertEqual(count("reminder_rules", RICH), 0)                      # reminders still go with the user
        self.assertEqual(count("expenses", OTHER), 1)                           # someone else's money is untouched
        self.assertEqual(len(service.list_for(OTHER)), 1)

    def test_a_user_without_expenses_is_deleted_without_the_flag(self):
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM expenses WHERE telegram_id = %s", (OTHER,))
        users.reject_user(OTHER)
        self.assertIsNone(users.get_user(OTHER))

    # ── the /reject command ──
    async def test_a_user_without_expenses_is_removed_immediately(self):
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM expenses WHERE telegram_id = %s", (OTHER,))
        update, context = fake(ADMIN_TELEGRAM_ID, str(OTHER))
        await admin.reject(update, context)
        self.assertIn("rejected and removed", reply(update))
        self.assertNotIn("reply_markup", update.message.reply_text.call_args.kwargs)
        self.assertIsNone(users.get_user(OTHER))

    async def test_a_user_with_expenses_gets_a_warning_and_nothing_is_deleted_yet(self):
        update, context = fake(ADMIN_TELEGRAM_ID, str(RICH))
        await admin.reject(update, context)
        text = reply(update)
        self.assertIn("2 days of expenses", text)
        self.assertIn("RM 35.50", text)
        self.assertIn("PERMANENTLY", text)
        self.assertIsNotNone(users.get_user(RICH))
        self.assertEqual(count("expenses", RICH), 2)
        context.bot.send_message.assert_not_called()                            # the user is not told anything yet

    async def press_button(self, update, index, presser=ADMIN_TELEGRAM_ID):
        press_update, query = press(presser, preview_buttons(update)[index])
        context = MagicMock()
        context.bot.send_message = AsyncMock()
        await admin.handle_reject_callback(press_update, context)
        return query, context

    async def test_cancel_keeps_everything(self):
        update, context = fake(ADMIN_TELEGRAM_ID, str(RICH))
        await admin.reject(update, context)
        query, _ = await self.press_button(update, 1)
        self.assertIn("Nothing was deleted", query.edit_message_text.call_args.args[0])
        self.assertEqual(count("expenses", RICH), 2)
        self.assertIsNotNone(users.get_user(RICH))

    async def test_confirming_deletes_the_user_and_the_expenses_and_tells_the_user(self):
        update, context = fake(ADMIN_TELEGRAM_ID, str(RICH))
        await admin.reject(update, context)
        query, ctx = await self.press_button(update, 0)
        self.assertIn("expenses were deleted too", query.edit_message_text.call_args.args[0])
        self.assertIsNone(users.get_user(RICH))
        self.assertEqual(count("expenses", RICH), 0)
        self.assertEqual(count("expenses", OTHER), 1)
        self.assertEqual(ctx.bot.send_message.call_args.kwargs["chat_id"], RICH)

    async def test_only_the_admin_can_confirm_and_a_second_press_does_nothing(self):
        update, context = fake(ADMIN_TELEGRAM_ID, str(RICH))
        await admin.reject(update, context)
        query, _ = await self.press_button(update, 0, presser=OTHER)            # a stranger presses Delete
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))
        self.assertEqual(count("expenses", RICH), 2)
        await self.press_button(update, 0)                                      # the admin confirms
        query, _ = await self.press_button(update, 0)                           # and an old button is pressed again
        self.assertIn("expired", query.edit_message_text.call_args.args[0])
