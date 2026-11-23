"""The whole expense journey through the bot with the REAL database: chat message -> preview -> Save -> row in Postgres
-> query / conflict / delete / undo / monthly summary / auto-logged subscriptions. Only Telegram and the LLM are fakes.
A user who was never given a Google Sheet must be able to do all of it."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from bot import admin, expenses, recurring
from bot.common import last_actions, sessions
from config import ADMIN_TELEGRAM_ID
from core import expense_store as store
from core import users
from core.database import db_cursor, init_db
from core.llm import myt_now
from core.recurring import add_item

USER = -61
DAY = "2026-03-10"


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM expenses WHERE telegram_id = %s", (USER,))
        cur.execute("DELETE FROM users WHERE telegram_id = %s", (USER,))


def chat(text):
    update = MagicMock()
    update.effective_user.id = USER
    update.message.text = text
    update.message.reply_text = AsyncMock()
    context = MagicMock()
    context.bot.send_message = AsyncMock()
    return update, context


def button(data):
    query = MagicMock()
    query.from_user.id = USER
    query.data = data
    query.answer = AsyncMock()
    query.edit_message_reply_markup = AsyncMock()
    query.edit_message_text = AsyncMock()
    update = MagicMock()
    update.callback_query = query
    context = MagicMock()
    context.bot.send_message = AsyncMock()
    return update, context, query


def all_replies(update):
    return " | ".join(c.args[0] for c in update.message.reply_text.call_args_list)


class ExpenseFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        sessions.clear()
        last_actions.clear()
        users.add_pending_user(USER, "flow", "Flow")
        users.approve_user(USER)                                  # approved, and NO sheet anywhere

    def tearDown(self):
        wipe()

    async def say(self, text, parsed):
        update, context = chat(text)
        with patch.object(expenses, "parse_expense", return_value=(parsed, {"prompt": 1, "completion": 1, "total": 2})):
            await expenses.handle_message(update, context)
        return update

    async def press(self, data):
        update, context, query = button(data)
        await expenses.handle_callback(update, context)
        await asyncio.sleep(0.4)                                  # the save / delete run in a background task
        return query

    async def log(self, **amounts):
        await self.say("log", {"intent": "log", "target_date": DAY, **amounts})
        return await self.press("save_confirm")

    # ── logging ──
    async def test_no_sheet_is_needed_to_log_and_the_row_lands_in_postgres(self):
        update = await self.say("lunch 8", {"intent": "log", "target_date": DAY, "lunch": 8, "remarks": "nasi(8)"})
        self.assertIn("Expense Summary", all_replies(update))
        self.assertNotIn("not linked", all_replies(update))
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 0.0)                   # nothing saved before the button
        query = await self.press("save_confirm")
        self.assertIn("Saved", query.edit_message_text.call_args_list[-1].args[0])
        day = store.get_day(USER, DAY)
        self.assertEqual((day["lunch"], day["remarks"], day["status"]), (8.0, "nasi(8)", "Low"))

    async def test_a_clashing_amount_asks_replace_add_or_keep(self):
        await self.log(lunch=8)
        update = await self.say("lunch 5", {"intent": "log", "target_date": DAY, "lunch": 5})
        self.assertIn("Replace", str(update.message.reply_text.call_args.kwargs["reply_markup"]))
        await self.press("conflict_add_lunch")
        await self.press("save_confirm")
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 13.0)

    async def test_undo_puts_the_day_back_and_undoing_the_first_save_empties_it(self):
        await self.log(lunch=8)
        await self.log(dinner=20)
        update, context = chat("/undo")
        await expenses.undo(update, context)
        self.assertIn("Undone", all_replies(update))
        self.assertEqual((store.get_day(USER, DAY)["lunch"], store.get_day(USER, DAY)["dinner"]), (8.0, 0.0))
        self.assertEqual(last_actions.get(USER), None)                             # one undo per save

    async def test_undo_with_nothing_to_undo(self):
        update, context = chat("/undo")
        await expenses.undo(update, context)
        self.assertIn("Nothing to undo", all_replies(update))

    # ── reading ──
    async def test_asking_about_a_day(self):
        await self.log(lunch=8, other=12.5)
        update = await self.say("how much on 10 March", {"intent": "query", "target_date": DAY})
        self.assertIn("RM 20.50", all_replies(update))

    async def test_monthly_summary_reads_the_database(self):
        await self.log(lunch=8, other=12.5)
        processing = MagicMock()
        processing.edit_text = AsyncMock()
        update, context = chat("march summary")
        update.message.reply_text = AsyncMock(return_value=processing)
        with patch.object(expenses, "parse_expense", return_value=({"intent": "monthly_query", "month": "2026-03"}, None)), \
             patch.object(expenses.llm, "get_financial_insight", return_value=None):
            await expenses.handle_message(update, context)
        text = processing.edit_text.call_args.args[0]
        self.assertIn("March 2026", text)
        self.assertIn("20.50", text)

    # ── deleting ──
    async def test_delete_one_field_then_the_whole_day(self):
        await self.log(lunch=8, dinner=20)
        await self.say("delete lunch", {"intent": "delete", "target_date": DAY, "delete_scope": "field", "edit_field": "lunch"})
        query = await self.press("delete_confirm")
        self.assertIn("Deleted", query.edit_message_text.call_args_list[-1].args[0])
        self.assertEqual((store.get_day(USER, DAY)["lunch"], store.get_day(USER, DAY)["dinner"]), (0.0, 20.0))
        await self.say("clear the day", {"intent": "delete", "target_date": DAY, "delete_scope": "row"})
        await self.press("delete_confirm")
        self.assertEqual(store.get_day(USER, DAY)["total"], 0.0)

    async def test_cancelling_a_delete_keeps_the_money(self):
        await self.log(lunch=8)
        await self.say("clear the day", {"intent": "delete", "target_date": DAY, "delete_scope": "row"})
        await self.press("delete_cancel")
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 8.0)

    # ── things that are not expenses must also work without a sheet ──
    async def test_chat_and_reminders_are_no_longer_blocked(self):
        update = await self.say("hi", {"intent": "chat", "chat_reply": "hello there"})
        self.assertEqual(all_replies(update).count("hello there"), 1)
        update = await self.say("remind me", {"intent": "reminder", "reminder_description": "call mom",
                                              "reminder_date": "2099-12-31", "reminder_time": "14:00"})
        self.assertIn("Reminder preview", all_replies(update))

    async def test_an_unapproved_user_is_still_stopped(self):
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE users SET approved = FALSE WHERE telegram_id = %s", (USER,))
        update = await self.say("lunch 8", {"intent": "log", "target_date": DAY, "lunch": 8})
        self.assertIn("not approved", all_replies(update))

    # ── monthly subscriptions ──
    async def test_a_subscription_is_logged_on_its_day_and_added_to_what_is_there(self):
        today = myt_now()
        iso = today.strftime("%Y-%m-%d")
        add_item(USER, "gym", 108.0, today.day)
        await self.say("coffee", {"intent": "log", "target_date": iso, "other": 5, "remarks": "coffee(5)"})
        await self.press("save_confirm")
        context = MagicMock()
        context.job.data = USER
        context.bot.send_message = AsyncMock()
        await recurring.run_recurring_check(context)
        day = store.get_day(USER, iso)
        self.assertEqual((day["other"], day["remarks"]), (113.0, "coffee(5), gym(108.0)"))
        self.assertIn("Auto-logged", context.bot.send_message.call_args.kwargs["text"])


class ApprovalNeedsNoSheet(unittest.IsolatedAsyncioTestCase):
    """/approve replaces the old approve + /setsheet dance: one command, user can start logging immediately."""

    def setUp(self):
        init_db()
        wipe()
        users.add_pending_user(USER, "flow", "Flow")

    def tearDown(self):
        wipe()

    async def test_approve_schedules_their_subscriptions_and_welcomes_them(self):
        update = MagicMock()
        update.effective_user.id = ADMIN_TELEGRAM_ID
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.args = [str(USER)]
        context.bot.send_message = AsyncMock()
        with patch.object(admin, "schedule_recurring_job") as scheduled:
            await admin.approve(update, context)
        self.assertTrue(users.is_approved(USER))
        scheduled.assert_called_once_with(context.job_queue, USER)
        self.assertNotIn("setsheet", update.message.reply_text.call_args.args[0])
        welcome = context.bot.send_message.call_args.kwargs
        self.assertEqual(welcome["chat_id"], USER)
        self.assertIn("approved", welcome["text"])
        self.assertNotIn("sheet", welcome["text"].lower())
