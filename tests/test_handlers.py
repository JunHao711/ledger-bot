"""Command handlers end to end against the local test database. Telegram objects are fakes.
Covers the two access-check decorators, the reminder commands (preview + Save/Cancel, one numbered list, delete),
the natural-language reminder path, the one-minute tick, and the recurring-expense commands.
"""
import unittest
from datetime import date, datetime, time
from unittest.mock import AsyncMock, MagicMock, patch

from bot import admin, expenses, guide, recurring, reminders
from bot.common import admin_only, pending_reminders
from config import ADMIN_TELEGRAM_ID
from core import users
from core.database import db_cursor, init_db
from core.reminders import engine, service
from core.reminders.schedule import MYT

OK_USER = -4      # approved fake user
NOT_OK_USER = -5  # known but not approved
NOT_APPROVED_TEXT = "⛔ You are not approved to use this bot."


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (OK_USER, NOT_OK_USER))


def fake(user_id, *args):
    update = MagicMock()
    update.effective_user.id = user_id
    update.message.reply_text = AsyncMock()
    context = MagicMock()
    context.args = list(args)
    context.bot.send_message = AsyncMock()
    return update, context


def reply(update):
    return update.message.reply_text.call_args.args[0]


def press(user_id, data):
    """A fake press of an inline button."""
    query = MagicMock()
    query.from_user.id = user_id
    query.data = data
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update = MagicMock()
    update.callback_query = query
    return update, query


def preview_buttons(update):
    """(save_data, cancel_data) of the Save / Cancel buttons under the last reply."""
    row = update.message.reply_text.call_args.kwargs["reply_markup"].inline_keyboard[0]
    return row[0].callback_data, row[1].callback_data


def mine(kind=None):
    return [r for r in service.list_for(OK_USER) if kind is None or r["kind"] == kind]


class Handlers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        pending_reminders.clear()
        users.add_pending_user(OK_USER, "ok", "Ok User")
        users.approve_user(OK_USER, "sheet-x")        # an approved user also gets the lunar reminder (number 1)
        users.add_pending_user(NOT_OK_USER, "no", "No User")

    def tearDown(self):
        wipe()

    async def save_preview(self, update):
        """Press Save under the last preview. Returns the fake button query."""
        press_update, query = press(OK_USER, preview_buttons(update)[0])
        await reminders.handle_reminder_callback(press_update, MagicMock())
        return query

    # ── the two doors ──
    async def test_not_approved_is_stopped_before_the_handler_runs(self):
        for handler in (reminders.remind, reminders.add_weekly, recurring.add_recurring, guide.guide):
            update, context = fake(NOT_OK_USER, "2099-12-31", "something")
            await handler(update, context)
            self.assertEqual(reply(update), NOT_APPROVED_TEXT, handler.__name__)
        self.assertEqual(service.list_for(NOT_OK_USER), [])

    async def test_admin_only_ignores_everyone_else_silently(self):
        update, context = fake(OK_USER)
        await admin.list_users(update, context)
        update.message.reply_text.assert_not_called()
        update, context = fake(ADMIN_TELEGRAM_ID)
        await admin.list_users(update, context)
        self.assertIn("User List", reply(update))

    async def test_decorators_keep_the_function_name(self):
        self.assertEqual(reminders.remind.__name__, "remind")
        self.assertEqual(admin_only(lambda: None).__name__, "<lambda>")

    # ── one-off reminders: preview first, saved only on Save ──
    async def test_remind_shows_a_preview_and_saves_only_when_you_press_save(self):
        update, context = fake(OK_USER, "2099-12-31", "09:30", "pay", "water", "bill")
        await reminders.remind(update, context)
        text = reply(update)
        for part in ("Reminder preview", "pay water bill", "2099-12-31 09:30", "only at that time", "Save this reminder?"):
            self.assertIn(part, text)
        self.assertEqual(mine("once"), [])                                      # nothing saved yet

        query = await self.save_preview(update)
        [rule] = mine("once")
        self.assertEqual((rule["message"], rule["time_of_day"], rule["lead_days"], rule["channel"]),
                         ("pay water bill", time(9, 30), [0], "telegram"))
        self.assertIn("Reminder saved", query.edit_message_text.call_args.args[0])
        self.assertNotIn("Save this reminder?", query.edit_message_text.call_args.args[0])

    async def test_cancel_saves_nothing(self):
        update, context = fake(OK_USER, "2099-12-31", "09:30", "x")
        await reminders.remind(update, context)
        press_update, query = press(OK_USER, preview_buttons(update)[1])
        await reminders.handle_reminder_callback(press_update, MagicMock())
        self.assertIn("Cancelled", query.edit_message_text.call_args.args[0])
        self.assertEqual(mine("once"), [])
        self.assertEqual(pending_reminders, {})

    async def test_the_time_is_optional_and_defaults_to_nine(self):
        update, context = fake(OK_USER, "2099-12-31", "pay", "bill")
        await reminders.remind(update, context)
        self.assertIn("2099-12-31 09:00", reply(update))
        await self.save_preview(update)
        self.assertEqual(mine("once")[0]["time_of_day"], time(9, 0))

    async def test_only_the_owner_can_press_the_buttons(self):
        update, context = fake(OK_USER, "2099-12-31", "09:30", "x")
        await reminders.remind(update, context)
        stranger, query = press(NOT_OK_USER, preview_buttons(update)[0])
        await reminders.handle_reminder_callback(stranger, MagicMock())
        query.answer.assert_called_once()
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))
        query.edit_message_text.assert_not_called()
        self.assertEqual(mine("once"), [])
        self.assertEqual(len(pending_reminders), 1)                             # still waiting for the real owner

    async def test_pressing_save_twice_or_an_old_button_does_not_save_twice(self):
        update, context = fake(OK_USER, "2099-12-31", "09:30", "x")
        await reminders.remind(update, context)
        await self.save_preview(update)
        again = await self.save_preview(update)
        self.assertIn("expired", again.edit_message_text.call_args.args[0])
        self.assertEqual(len(mine("once")), 1)

    async def test_bad_input_is_explained_and_nothing_is_created(self):
        cases = [(("2000-01-01", "09:00", "x"), "already passed"), (("nonsense", "x"), "Invalid date"),
                 (("2099-12-31",), "Usage"), (("2099-12-31", "09:30"), "Usage"),          # a time but no text
                 (("2026-11-22", "14:01测试一次性"), "space between the time and the text")]  # no space after the time
        for args, expected in cases:
            update, context = fake(OK_USER, *args)
            await reminders.remind(update, context)
            self.assertIn(expected, reply(update), args)
            self.assertNotIn("reply_markup", update.message.reply_text.call_args.kwargs)
            self.assertNotIn("parse_mode", update.message.reply_text.call_args.kwargs)   # plain text: always accepted
        self.assertEqual(mine("once"), [])

    async def test_natural_language_path_can_carry_a_time_and_advance_days(self):
        update, _ = fake(OK_USER)
        await reminders.propose_once(update.message, OK_USER, "call mom", "2099-12-31", "14:00", [3, 1])
        self.assertIn("3 days before", reply(update))
        self.assertIn("提前1天", reply(update))
        await self.save_preview(update)
        [rule] = mine("once")
        self.assertEqual((rule["time_of_day"], rule["lead_days"]), (time(14, 0), [1, 3]))
        for bad_time, bad_leads, expected in (("25:00", None, "Invalid time"), (None, ["x"], "Invalid advance days"),
                                              (None, [-1], "Invalid advance days")):
            update, _ = fake(OK_USER)
            await reminders.propose_once(update.message, OK_USER, "x", "2099-12-31", bad_time, bad_leads)
            self.assertIn(expected, reply(update))

    async def test_a_chat_message_with_a_reminder_intent_shows_the_preview(self):
        parsed = {"intent": "reminder", "reminder_description": "call mom", "reminder_date": "2099-12-31",
                  "reminder_time": "14:00", "reminder_lead_days": None}
        update, context = fake(OK_USER)
        update.message.text = "明天下午2点提醒我打电话给妈妈"
        with patch.object(expenses, "parse_expense", return_value=(parsed, None)):
            await expenses.handle_message(update, context)
        self.assertIn("Reminder preview", reply(update))
        self.assertIn("2099-12-31 14:00", reply(update))
        weekly = {"intent": "recurring_reminder", "reminder_description": "stretch", "reminder_weekdays": [0, 1, 2, 3, 4],
                  "reminder_time": "09:00"}
        update, context = fake(OK_USER)
        update.message.text = "every weekday at 9am remind me to stretch"
        with patch.object(expenses, "parse_expense", return_value=(weekly, None)):
            await expenses.handle_message(update, context)
        self.assertIn("Every Monday, Tuesday, Wednesday, Thursday, Friday at 09:00 MYT", reply(update))

    # ── weekly reminders ──
    async def test_weekly_reminder_preview_save_and_duplicate(self):
        update, context = fake(OK_USER, "09:30", "mon-fri", "parking", "fee")
        await reminders.add_weekly(update, context)
        self.assertIn("Every Monday, Tuesday, Wednesday, Thursday, Friday at 09:30 MYT", reply(update))
        self.assertEqual(mine("weekly"), [])
        await self.save_preview(update)
        [rule] = mine("weekly")
        self.assertEqual((rule["message"], rule["weekdays"], rule["time_of_day"], rule["lead_days"]),
                         ("parking fee", [0, 1, 2, 3, 4], time(9, 30), [0]))

        update, context = fake(OK_USER, "10:00", "daily", "PARKING FEE")           # same text, different case
        await reminders.add_weekly(update, context)
        self.assertIn("already exists", reply(update))

    async def test_weekly_bad_input(self):
        for args, expected in ((("25:00", "mon", "x"), "Invalid time"), (("09:00", "blah", "x"), "Couldn't understand days"),
                               (("09:00", "mon"), "Usage")):
            update, context = fake(OK_USER, *args)
            await reminders.add_weekly(update, context)
            self.assertIn(expected, reply(update), args)

    # ── one numbered list for every kind ──
    async def test_one_list_with_one_numbering_for_all_kinds(self):
        for args, handler in ((("2099-12-31", "09:30", "pay", "rent"), reminders.remind),
                              (("09:30", "mon-fri", "parking"), reminders.add_weekly)):
            update, context = fake(OK_USER, *args)
            await handler(update, context)
            await self.save_preview(update)

        update, context = fake(OK_USER)
        await reminders.show_reminders(update, context)
        text = reply(update)
        self.assertIn("1. 🌕 农历初一、十五 09:00 (3 days before, 1 day before / 提前3天、提前1天) — 记得准备相关开销 🙏", text)
        self.assertIn("2. 📅 2099-12-31 09:30 — pay rent", text)
        self.assertIn("3. 🔁 Mon, Tue, Wed, Thu, Fri 09:30 — parking", text)

        update, context = fake(OK_USER)
        await reminders.list_weekly(update, context)                                # only weekly ones, SAME numbers
        self.assertIn("3. 🔁 Mon, Tue, Wed, Thu, Fri 09:30 — parking", reply(update))
        self.assertNotIn("pay rent", reply(update))

    async def confirm_delete(self, number, press_index=0, handler=None):
        """/delreminder <number>, then press a button of the confirmation. Returns (the question, the button query)."""
        update, context = fake(OK_USER, str(number))
        await (handler or reminders.del_reminder)(update, context)
        question = reply(update)
        press_update, query = press(OK_USER, preview_buttons(update)[press_index])
        await reminders.handle_reminder_callback(press_update, MagicMock())
        return question, query

    async def test_delete_asks_first_and_deletes_only_after_the_button(self):
        for args in (("2099-12-31", "09:30", "first"), ("2099-12-30", "09:30", "second")):
            update, context = fake(OK_USER, *args)
            await reminders.remind(update, context)
            await self.save_preview(update)
        update, context = fake(OK_USER, "3")
        await reminders.del_reminder(update, context)
        self.assertIn("Delete this reminder", reply(update))
        self.assertIn("second", reply(update))                                      # it shows WHICH one
        self.assertEqual(len(mine("once")), 2)                                      # nothing deleted yet
        press_update, query = press(OK_USER, preview_buttons(update)[0])
        await reminders.handle_reminder_callback(press_update, MagicMock())
        self.assertIn("Deleted", query.edit_message_text.call_args.args[0])
        self.assertEqual(sorted(r["message"] for r in mine("once")), ["first"])
        update, context = fake(OK_USER, "9")
        await reminders.del_reminder(update, context)
        self.assertIn("No reminder with that number", reply(update))
        self.assertNotIn("reply_markup", update.message.reply_text.call_args.kwargs)

    async def test_cancelling_a_delete_keeps_the_reminder(self):
        update, context = fake(OK_USER, "09:30", "mon", "gym")
        await reminders.add_weekly(update, context)
        await self.save_preview(update)
        _, query = await self.confirm_delete(2, press_index=1)
        self.assertIn("Nothing was deleted", query.edit_message_text.call_args.args[0])
        self.assertEqual(len(mine("weekly")), 1)

    async def test_the_reminder_shown_is_the_one_deleted_even_if_the_numbers_move(self):
        for args in (("2099-12-30", "09:30", "first"), ("2099-12-31", "09:30", "second")):
            update, context = fake(OK_USER, *args)
            await reminders.remind(update, context)
            await self.save_preview(update)
        update, context = fake(OK_USER, "3")                                        # "second" is number 3
        await reminders.del_reminder(update, context)
        self.assertIn("second", reply(update))
        service.delete(OK_USER, mine("once")[0]["id"])                              # meanwhile "first" goes -> numbers shift
        press_update, query = press(OK_USER, preview_buttons(update)[0])
        await reminders.handle_reminder_callback(press_update, MagicMock())
        self.assertIn("Deleted", query.edit_message_text.call_args.args[0])
        self.assertEqual(mine("once"), [])                                          # "second" went; nothing else was hit
        self.assertEqual(len(mine("lunar")), 1)

    async def test_deleting_twice_or_a_stranger_pressing_does_nothing_wrong(self):
        update, context = fake(OK_USER, "09:30", "mon", "gym")
        await reminders.add_weekly(update, context)
        await self.save_preview(update)
        update, context = fake(OK_USER, "2")
        await reminders.del_reminder(update, context)
        data = preview_buttons(update)[0]
        stranger, q = press(NOT_OK_USER, data)
        await reminders.handle_reminder_callback(stranger, MagicMock())
        self.assertTrue(q.answer.call_args.kwargs.get("show_alert"))
        self.assertEqual(len(mine("weekly")), 1)
        for _ in range(2):
            owner, q = press(OK_USER, data)
            await reminders.handle_reminder_callback(owner, MagicMock())
        self.assertIn("expired", q.edit_message_text.call_args.args[0])
        self.assertEqual(mine("weekly"), [])

    async def test_delweekly_only_deletes_weekly_reminders(self):
        update, context = fake(OK_USER, "09:30", "mon", "gym")
        await reminders.add_weekly(update, context)
        await self.save_preview(update)
        update, context = fake(OK_USER, "1")                                        # number 1 is the lunar reminder
        await reminders.del_weekly(update, context)
        self.assertIn("No weekly reminder with that number", reply(update))
        self.assertEqual(len(mine("lunar")), 1)
        _, query = await self.confirm_delete(2, handler=reminders.del_weekly)
        self.assertIn("Deleted", query.edit_message_text.call_args.args[0])
        self.assertEqual(mine("weekly"), [])

    # ── the one-minute tick ──
    async def test_the_tick_sends_what_is_due_to_the_right_chat(self):
        service.add_once(OK_USER, "ping", date(2026, 11, 22), time(14, 0), now=datetime(2026, 11, 22, 13, tzinfo=MYT))
        _, context = fake(OK_USER)
        await reminders.reminder_tick(context, now=datetime(2026, 11, 22, 14, 0, 30, tzinfo=MYT))
        sent = [(c.kwargs["chat_id"], c.kwargs["text"]) for c in context.bot.send_message.call_args_list]
        self.assertTrue(any(chat == OK_USER and "ping" in text for chat, text in sent), sent)

    async def test_a_reminder_that_cannot_be_delivered_is_reported_to_the_admin(self):
        service.add_once(OK_USER, "lost", date(2026, 11, 22), time(14, 0), now=datetime(2026, 11, 22, 13, tzinfo=MYT))

        async def send(chat_id, text):
            if chat_id == OK_USER:
                raise RuntimeError("user blocked the bot")

        _, context = fake(OK_USER)
        context.bot.send_message = AsyncMock(side_effect=send)                      # an async side effect is awaited
        with patch.object(engine, "MAX_ATTEMPTS", 1):                              # give up after the first failure
            await reminders.reminder_tick(context, now=datetime(2026, 11, 22, 14, 0, 30, tzinfo=MYT))
        alerts = [c.kwargs["text"] for c in context.bot.send_message.call_args_list
                  if c.kwargs["chat_id"] == ADMIN_TELEGRAM_ID]
        self.assertTrue(any("could not be delivered" in a and "lost" in a and "user blocked the bot" in a for a in alerts), alerts)

    async def test_a_broken_tick_does_not_crash_the_job(self):
        _, context = fake(OK_USER)
        with patch.object(engine, "run_tick", AsyncMock(side_effect=RuntimeError("database is down"))):
            await reminders.reminder_tick(context)                                 # must not raise

    # ── recurring expenses ──
    async def test_recurring_lifecycle(self):
        update, context = fake(OK_USER, "gym", "108", "1")
        await recurring.add_recurring(update, context)
        self.assertIn("Added: Gym RM108.00 on day 1", reply(update))
        update, context = fake(OK_USER)
        await recurring.list_recurring(update, context)
        self.assertIn("Gym — RM108.00 (day 1)", reply(update))
        update, context = fake(OK_USER, "gym", "5", "40")  # day out of range
        await recurring.add_recurring(update, context)
        self.assertIn("between 1 and 28", reply(update))
        update, context = fake(OK_USER, "GYM")
        await recurring.del_recurring(update, context)
        self.assertIn("Removed", reply(update))


if __name__ == "__main__":
    unittest.main()
