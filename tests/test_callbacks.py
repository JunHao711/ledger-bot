"""The Yes/No/Save buttons (bot.expenses.handle_callback). Telegram and Google Sheets are replaced by fakes.

Regression guard for the old bug: `import asyncio` inside handle_callback made the delete button crash.
"""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from bot import expenses
from bot.common import last_actions, sessions
from core import expense_store

USER = 111


def fake_update(data):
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


def last_text(query):
    return query.edit_message_text.call_args_list[-1].args[0]


class Buttons(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sessions.clear()
        last_actions.clear()

    async def press(self, data, store_fn=None):
        update, context, query = fake_update(data)
        if store_fn:
            with patch.object(expense_store, store_fn) as fake:
                await expenses.handle_callback(update, context)
                await asyncio.sleep(0.2)  # let the background task finish
            return query, fake
        await expenses.handle_callback(update, context)
        return query, None

    def delete_session(self, scope, field):
        sessions[USER] = {"intent": "delete", "sheet_id": "fake", "target_date": "2026-11-21", "existing": {},
                          "parsed": {"delete_scope": scope, "edit_field": field}}

    async def test_delete_whole_day(self):
        self.delete_session("row", None)
        query, fake = await self.press("delete_confirm", "delete_day")
        self.assertTrue(fake.called, "delete_day was never called (delete silently did nothing)")
        self.assertIn("Deleted", last_text(query))

    async def test_delete_one_field(self):
        self.delete_session("field", "lunch")
        query, fake = await self.press("delete_confirm", "delete_field")
        fake.assert_called_once_with("fake", "2026-11-21", "lunch")
        self.assertIn("Deleted", last_text(query))

    async def test_save(self):
        sessions[USER] = {"intent": "log", "sheet_id": "fake", "target_date": "2026-11-21", "existing": {"lunch": 5},
                          "parsed": {"lunch": 8, "remarks": None}, "resolved": {},
                          "usage": {"prompt": 1, "completion": 1, "total": 2}}
        query, fake = await self.press("save_confirm", "save_day")
        self.assertTrue(fake.called, "save_day was never called")
        self.assertEqual(last_actions[USER]["snapshot"], {"lunch": 5})  # what /undo will restore
        self.assertIn("Saved", last_text(query))

    async def test_cancel_buttons_clear_the_session(self):
        for data, text in (("delete_cancel", "Nothing was deleted"), ("save_cancel", "Nothing was saved")):
            sessions[USER] = {"intent": "x"}
            query, _ = await self.press(data)
            self.assertIn(text, last_text(query))
            self.assertNotIn(USER, sessions)

    async def test_expired_session(self):
        query, _ = await self.press("save_confirm")
        self.assertIn("Session expired", last_text(query))

    async def test_conflict_then_confirmation(self):
        sessions[USER] = {"intent": "log", "sheet_id": "fake", "target_date": "2026-11-21", "existing": {"lunch": 10},
                          "parsed": {"lunch": 8}, "conflicts": [{"field": "lunch", "old_value": 10, "new_value": 8}],
                          "resolved": {}}
        query, _ = await self.press("conflict_add_lunch")
        self.assertEqual(sessions[USER]["resolved"], {"lunch": "add"})
        self.assertIn("Lunch:      RM 18.00", last_text(query))


if __name__ == "__main__":
    unittest.main()
