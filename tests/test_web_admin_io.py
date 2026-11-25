"""What was missing from the website after the first version: the AI model setting, the bot mailbox (approve / remove people,
reschedule bills), the bot heartbeat, disconnecting WhatsApp, the monthly-bills time, backfilling days, CSV export and import.
Local test database; WAHA is the fake gateway or a patch; the bot's Telegram is a fake."""
import json
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest.mock import AsyncMock, MagicMock, patch

import config
from bot import tasks as bot_tasks_job
from core import bot_tasks, expense_io, llm, recurring, settings, users, whatsapp
from core import expense_store as store
from core.database import db_cursor, init_db, run_migrations
from core.reminders import service
from core.reminders.schedule import MYT
from tests.test_migrations import MigrationTestCase
from tests.test_whatsapp_link import KEY, FakeWaha, Handler
from tests.web_helpers import ADMIN, OTHER, USER, WebCase, wipe

import psycopg2

DAY = "2026-07-12"


def clean():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bot_tasks")
        cur.execute("DELETE FROM app_settings")


class Migration009(MigrationTestCase):
    def test_tables_exist_and_a_task_must_be_a_known_kind(self):
        run_migrations(self.conn)
        cur = self.conn.cursor()
        cur.execute("INSERT INTO app_settings (key, value) VALUES ('a', 'b')")
        cur.execute("INSERT INTO bot_tasks (kind, payload) VALUES ('approve', '{\"telegram_id\": 1}')")
        self.conn.commit()
        with self.assertRaises(psycopg2.Error):
            cur.execute("INSERT INTO bot_tasks (kind) VALUES ('delete everything')")
        self.conn.rollback()


class Settings(unittest.TestCase):
    def setUp(self):
        init_db()
        clean()
        self.addCleanup(clean)
        llm._model_cache.update(at=0.0, value=None)
        self.addCleanup(lambda: llm._model_cache.update(at=0.0, value=None))

    def test_get_set_and_overwrite(self):
        self.assertIsNone(settings.get("x"))
        self.assertEqual(settings.get("x", "d"), "d")
        settings.set("x", "1")
        settings.set("x", "2")
        self.assertEqual(settings.get("x"), "2")

    def test_only_real_looking_model_names_are_accepted(self):
        for ok in ("google/gemini-2.5-flash-lite", "deepseek/deepseek-v4-flash", "meta-llama/llama-3.1-8b-instruct:free"):
            self.assertTrue(settings.valid_model_name(ok), ok)
        for bad in ("", "nomodel", "a b/c", "x/" + "y" * 200, "../../etc/passwd", "vendor/model;rm -rf", "<script>/x", None):
            self.assertFalse(settings.valid_model_name(bad), bad)

    def test_the_bot_uses_the_database_model_and_falls_back_to_the_default(self):
        self.assertEqual(llm.current_model(), llm.LLM_MODEL)                     # nothing set: the default
        llm.switch_model("deepseek/deepseek-v4-flash")
        self.assertEqual(llm.current_model(), "deepseek/deepseek-v4-flash")
        self.assertEqual(settings.get(settings.MODEL_KEY), "deepseek/deepseek-v4-flash")     # saved: survives a restart
        llm._model_cache.update(at=0.0, value=None)                              # "a restart"
        self.assertEqual(llm.current_model(), "deepseek/deepseek-v4-flash")

    def test_a_change_made_on_the_website_reaches_the_bot_within_the_cache_time(self):
        self.assertEqual(llm.current_model(), llm.LLM_MODEL)
        settings.set(settings.MODEL_KEY, "google/gemini-2.5-flash-lite")
        self.assertEqual(llm.current_model(), llm.LLM_MODEL)                     # still cached for a few seconds...
        llm._model_cache["at"] -= llm.MODEL_CACHE_SECONDS + 1
        settings.set(settings.MODEL_KEY, "deepseek/deepseek-v4-flash")
        self.assertEqual(llm.current_model(), "deepseek/deepseek-v4-flash")      # ...then it is picked up

    def test_a_database_problem_never_breaks_reading_a_message(self):
        llm._model_cache.update(at=0.0, value="deepseek/deepseek-v4-flash")
        with patch.object(llm.settings, "get", side_effect=RuntimeError("db down")):
            self.assertEqual(llm.current_model(), "deepseek/deepseek-v4-flash")  # keeps the last known model


class Mailbox(unittest.TestCase):
    def setUp(self):
        init_db()
        clean()
        self.addCleanup(clean)

    def test_tasks_are_taken_once_in_order_and_finished(self):
        first = bot_tasks.enqueue("approve", {"telegram_id": 5})
        second = bot_tasks.enqueue("reschedule_recurring", {"telegram_id": 6})
        taken = bot_tasks.claim()
        self.assertEqual([t["id"] for t in taken], [first, second])
        self.assertEqual(taken[0]["payload"], {"telegram_id": 5})
        self.assertEqual(bot_tasks.claim(), [])                                  # nobody takes a task twice
        bot_tasks.finish(first)
        bot_tasks.finish(second, "boom")
        statuses = {t["id"]: (t["status"], t["error"]) for t in bot_tasks.recent()}
        self.assertEqual(statuses, {first: ("done", None), second: ("failed", "boom")})

    def test_a_task_taken_by_a_bot_that_crashed_is_offered_again_later(self):
        task = bot_tasks.enqueue("approve", {"telegram_id": 5})
        bot_tasks.claim()
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE bot_tasks SET started_at = now() - interval '3 minutes' WHERE id = %s", (task,))
        self.assertEqual([t["id"] for t in bot_tasks.claim()], [task])

    def test_an_unknown_kind_is_refused_and_waiting_tasks_are_listed(self):
        with self.assertRaises(ValueError):
            bot_tasks.enqueue("format the disk", {})
        bot_tasks.enqueue("approve", {"telegram_id": 5})
        self.assertEqual(bot_tasks.recent()[0]["status"], "waiting")


class BotSide(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        clean()
        wipe()
        users.add_pending_user(USER, "u", "Person U")
        users.add_pending_user(OTHER, "o", "Person O")
        self.addCleanup(clean)
        self.addCleanup(wipe)
        self.context = MagicMock()
        self.context.bot.send_message = AsyncMock()
        schedule = patch.object(bot_tasks_job, "schedule_recurring_job")
        self.schedule = schedule.start()
        self.addCleanup(schedule.stop)

    async def test_approve_approves_schedules_the_bills_job_and_welcomes_the_person(self):
        task = bot_tasks.enqueue("approve", {"telegram_id": USER})
        await bot_tasks_job.run_bot_tasks(self.context)
        self.assertTrue(users.is_approved(USER))
        self.assertEqual(self.context.bot.send_message.call_args.kwargs["chat_id"], USER)
        self.assertIn("approved", self.context.bot.send_message.call_args.kwargs["text"])
        self.assertEqual(bot_tasks.recent()[0]["status"], "done")
        self.assertEqual(bot_tasks.recent()[0]["id"], task)

    async def test_remove_deletes_the_person_and_only_deletes_expenses_when_told_to(self):
        users.approve_user(OTHER)
        store.save_day(OTHER, {"lunch": 5}, DAY)
        bot_tasks.enqueue("reject", {"telegram_id": USER})
        bot_tasks.enqueue("reject", {"telegram_id": OTHER, "delete_expenses": False})     # has expenses: the database refuses
        await bot_tasks_job.run_bot_tasks(self.context)
        self.assertIsNone(users.get_user(USER))
        self.assertIsNotNone(users.get_user(OTHER))
        statuses = [t["status"] for t in bot_tasks.recent()]
        self.assertEqual(sorted(statuses), ["done", "failed"])
        bot_tasks.enqueue("reject", {"telegram_id": OTHER, "delete_expenses": True})
        await bot_tasks_job.run_bot_tasks(self.context)
        self.assertIsNone(users.get_user(OTHER))

    async def test_reschedule_moves_the_bills_job_and_a_failing_task_does_not_stop_the_others(self):
        bot_tasks.enqueue("approve", {"telegram_id": 999999})                      # nobody has this id
        bot_tasks.enqueue("reschedule_recurring", {"telegram_id": USER})
        await bot_tasks_job.run_bot_tasks(self.context)
        self.schedule.assert_called_once_with(self.context.job_queue, USER)
        bad, good = bot_tasks.recent()[1], bot_tasks.recent()[0]
        self.assertEqual((bad["status"], good["status"]), ("failed", "done"))
        self.assertIn("no longer exists", bad["error"])

    async def test_every_run_writes_a_heartbeat_the_website_can_read(self):
        await bot_tasks_job.run_bot_tasks(self.context)
        data = json.loads(settings.get(settings.BOT_STATUS_KEY))
        self.assertEqual(set(data), {"started_at", "seen_at", "messages", "tokens", "model"})
        seen = datetime.fromisoformat(data["seen_at"])
        self.assertLess(abs((datetime.now(timezone.utc) - seen).total_seconds()), 5)

    async def test_the_job_never_raises_even_when_the_database_does(self):
        with patch.object(bot_tasks_job.bot_tasks, "claim", side_effect=RuntimeError("db down")):
            await bot_tasks_job.run_bot_tasks(self.context)                        # no exception escapes


class Helpers(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        users.add_pending_user(USER, "u", "U")
        self.addCleanup(wipe)

    def test_bill_time_is_kept_in_utc_and_shown_in_malaysia_time(self):
        self.assertEqual(recurring.get_log_time_myt(USER), "08:00")               # the default 00:00 UTC
        self.assertEqual(recurring.set_log_time_myt(USER, "9:05"), "09:05")
        self.assertEqual(recurring.get_log_time(USER), "01:05")
        recurring.set_log_time_myt(USER, "06:30")
        self.assertEqual(recurring.get_log_time(USER), "22:30")                   # the previous day in UTC
        self.assertEqual(recurring.get_log_time_myt(USER), "06:30")
        for bad in ("", "25:00", "12:60", "noon", "1230", None):
            with self.assertRaises(ValueError, msg=bad):
                recurring.set_log_time_myt(USER, bad)
        self.assertEqual(recurring.get_log_time_myt(USER), "06:30")                # a bad value changed nothing

    def test_whatsapp_reminders_still_waiting_are_counted(self):
        from datetime import date, time
        with patch.object(service, "whatsapp_allowed", return_value=True):
            service.add_once(USER, "a", date(2099, 1, 1), time(9, 0), channel="whatsapp", recipient="60123456789")
            service.add_once(USER, "b", date(2099, 1, 1), time(9, 0))
        before = service.whatsapp_reminders_waiting()
        self.assertGreaterEqual(before, 1)
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE reminder_rules SET enabled = false WHERE telegram_id = %s", (USER,))
        self.assertEqual(service.whatsapp_reminders_waiting(), before - 1)


class WhatsAppLogout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeWaha.reset("WORKING")
        for patcher in (patch.object(config, "WAHA_URL", self.url), patch.object(config, "WAHA_API_KEY", KEY)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_logging_out_asks_waha_and_the_session_comes_back_waiting_for_a_scan(self):
        self.assertEqual(whatsapp.logout()["state"], "SCAN_QR_CODE")
        self.assertIn(("POST", "/api/sessions/default/logout"), [(m, p) for m, p, _, _ in FakeWaha.requests])


class ExpenseIO(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        for uid in (USER, OTHER):
            users.add_pending_user(uid, "u", "U")
        self.addCleanup(wipe)

    def test_text_that_a_spreadsheet_would_run_as_a_formula_is_defused(self):
        for risky in ("=SUM(A1)", "+1", "-1", "@x", "\tx"):
            self.assertTrue(expense_io.safe_cell(risky).startswith("'"), risky)
        self.assertEqual(expense_io.safe_cell("grab(12)"), "grab(12)")
        store.save_day(USER, {"lunch": 5, "remarks": "=HYPERLINK(\"http://evil\")"}, DAY)
        self.assertIn("'=HYPERLINK", expense_io.expenses_csv(USER))

    def test_export_has_the_calculated_columns_and_a_month_filter(self):
        store.save_day(USER, {"lunch": 12.3, "other": 362.5, "remarks": "lens(150)"}, DAY)
        store.save_day(USER, {"lunch": 8}, "2026-06-30")
        everything = expense_io.expenses_csv(USER).splitlines()
        self.assertEqual(everything[0], "Date,Breakfast,Lunch,Dinner,Other,Total,Status,Remarks")
        self.assertEqual(len(everything), 3)
        self.assertIn("2026-07-12,0.00,12.30,0.00,362.50,374.80,High,lens(150)", everything[2])
        self.assertEqual(len(expense_io.expenses_csv(USER, "2026-07").splitlines()), 2)
        self.assertEqual(expense_io.expenses_csv(OTHER).strip(), "Date,Breakfast,Lunch,Dinner,Other,Total,Status,Remarks")

    def test_reading_a_csv_is_forgiving_about_columns_and_dates_and_strict_about_numbers(self):
        rows, errors = expense_io.parse_csv("﻿date, LUNCH ,Other,notes,Total\n2026-07-12,12.3,\"1,000.50\",big day,999\n13/07/2026,RM 5,,,\n")
        self.assertEqual(errors, [])
        self.assertEqual([(str(r["day"]), float(r["lunch"]), float(r["other"]), r["remarks"]) for r in rows],
                         [("2026-07-12", 12.3, 1000.5, "big day"), ("2026-07-13", 5.0, 0.0, "")])

    def test_bad_rows_are_reported_and_left_out_the_good_ones_stay(self):
        rows, errors = expense_io.parse_csv("Date,Lunch\n2026-07-12,5\nnope,5\n2026-07-14,abc\n2026-07-12,9\n1999-01-01,1\n2026-07-15,-3\n,,\n")
        self.assertEqual([str(r["day"]) for r in rows], ["2026-07-12"])
        self.assertEqual(len(errors), 5)
        self.assertTrue(errors[0].startswith("Row 3:"))
        self.assertIn("also in row 2", errors[2])                                    # the duplicate date

    def test_a_file_that_cannot_be_used_at_all_is_refused_with_a_reason(self):
        for text, words in (("", "empty"), ("Lunch,Other\n1,2\n", "Date"), ("Date\n" + "2026-01-01\n" * 5001, "5000")):
            with self.assertRaisesRegex(ValueError, words):
                expense_io.parse_csv(text)

    def test_import_adds_new_days_skips_existing_ones_unless_told_otherwise_and_ignores_empty_rows(self):
        store.save_day(USER, {"lunch": 1}, DAY)
        rows, _ = expense_io.parse_csv("Date,Lunch,Remarks\n2026-07-12,50,new\n2026-07-13,7,x\n2026-07-14,,\n")
        self.assertEqual(expense_io.plan(USER, rows), {"total": 3, "new": 1, "existing": 1, "empty": 1})
        self.assertEqual(store.get_day(USER, "2026-07-13")["lunch"], 0.0)            # the plan wrote nothing
        self.assertEqual(expense_io.import_days(USER, rows), {"added": 1, "replaced": 0, "skipped": 2})
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 1.0)                     # the existing day was left alone
        self.assertEqual(store.get_day(USER, "2026-07-13")["lunch"], 7.0)
        self.assertEqual(expense_io.import_days(USER, rows, overwrite=True), {"added": 0, "replaced": 2, "skipped": 1})
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 50.0)
        self.assertEqual(store.get_day(OTHER, DAY)["total"], 0.0)                    # another person's data is never touched

    def test_what_is_exported_can_be_imported_again_unchanged(self):
        store.save_day(USER, {"breakfast": 5, "lunch": 11.5, "other": 28, "remarks": "spaylater(28), =x"}, DAY)
        csv_text = expense_io.expenses_csv(USER)
        rows, errors = expense_io.parse_csv(csv_text)
        self.assertEqual(errors, [])
        expense_io.import_days(OTHER, rows)
        self.assertEqual(store.get_day(OTHER, DAY), {**store.get_day(USER, DAY), "date": DAY})
        self.assertEqual(store.get_day(OTHER, DAY)["remarks"], "spaylater(28), =x")   # even the protected text comes back as typed

    def test_a_failure_in_the_middle_imports_nothing(self):
        rows, _ = expense_io.parse_csv("Date,Lunch\n2026-07-12,5\n2026-07-13,6\n")
        rows[1]["day"] = "not a date"                                                # something the database refuses
        with self.assertRaises(Exception):
            expense_io.import_days(USER, rows)
        self.assertEqual(store.month_days(USER, "2026-07"), [])


class BackfillDays(WebCase):
    def test_any_day_can_be_opened_navigated_to_and_filled_in_and_a_filled_day_is_prefilled(self):
        today = datetime.now(MYT).date()
        yesterday = (today - timedelta(days=1)).isoformat()
        page = self.user.get(f"/expenses/day/{yesterday}").text
        self.assertIn('name="day"', page)                                             # the date picker
        self.assertIn(f'value="{yesterday}"', page)
        self.assertIn(f"/expenses/day/{(today - timedelta(days=2)).isoformat()}", page)     # previous day
        self.assertIn(f"/expenses/day/{today.isoformat()}", page)                           # next day / today
        self.assertIn("Yesterday", page)
        self.assertEqual(self.user.get(f"/expenses/go?day={yesterday}").headers["location"], f"/expenses/day/{yesterday}")
        self.user.post(f"/expenses/day/{yesterday}", {"lunch": "12.5", "remarks": "forgot yesterday"})        # filled in afterwards
        again = self.user.get(f"/expenses/day/{yesterday}").text
        self.assertIn('value="12.5"', again)                                          # prefilled with what was saved
        self.assertIn("forgot yesterday", again)

    def test_a_telegram_entry_is_prefilled_on_the_website_for_that_day(self):
        store.save_day(USER, {"dinner": 18, "remarks": "mamak"}, "2026-07-10")
        page = self.user.get("/expenses/day/2026-07-10").text
        self.assertIn('value="18.0"', page)
        self.assertIn("mamak", page)


class AdminPage(WebCase):
    def setUp(self):
        super().setUp()
        clean()
        self.addCleanup(clean)

    def test_only_the_admin_may_see_or_change_any_of_it(self):
        for method, path, data in (("get", "/admin", None), ("post", "/admin/model", {"model": "a/b"}),
                                   ("post", "/admin/users/approve", {"telegram_id": OTHER}), ("post", "/admin/users/remove", {"telegram_id": OTHER})):
            response = self.user.get(path) if method == "get" else self.user.post(path, data)
            self.assertEqual(response.status_code, 403, path)
        self.assertEqual(bot_tasks.recent(), [])
        self.assertIsNone(settings.get(settings.MODEL_KEY))

    def test_the_bot_is_shown_as_running_only_while_its_heartbeat_is_fresh(self):
        self.assertIn("Not responding", self.admin.get("/admin").text)
        now = datetime.now(timezone.utc)
        beat = {"started_at": (now - timedelta(minutes=125)).isoformat(), "seen_at": now.isoformat(), "messages": 7, "tokens": 1234, "model": "m"}
        settings.set(settings.BOT_STATUS_KEY, json.dumps(beat))
        page = self.admin.get("/admin").text
        self.assertIn("Running", page)
        self.assertIn("2h 5m", page)
        self.assertIn("1234", page)
        beat["seen_at"] = (now - timedelta(minutes=5)).isoformat()
        settings.set(settings.BOT_STATUS_KEY, json.dumps(beat))
        self.assertIn("Not responding", self.admin.get("/admin").text)
        settings.set(settings.BOT_STATUS_KEY, "garbage")
        self.assertEqual(self.admin.get("/admin").status_code, 200)               # a broken heartbeat never breaks the page

    def test_the_model_can_be_chosen_or_typed_and_a_bad_name_is_refused(self):
        page = self.admin.get("/admin").text
        for model in settings.AVAILABLE_MODELS:
            self.assertIn(model, page)
        self.assertEqual(self.admin.post("/admin/model", {"model": "deepseek/deepseek-v4-flash"}).headers["location"], "/admin?msg=model")
        self.assertEqual(settings.get(settings.MODEL_KEY), "deepseek/deepseek-v4-flash")
        self.assertIn("· ", self.admin.get("/admin").text)                         # the current one is marked
        self.admin.post("/admin/model", {"model": "deepseek/deepseek-v4-flash", "custom": " openai/gpt-4o-mini "})
        self.assertEqual(settings.get(settings.MODEL_KEY), "openai/gpt-4o-mini")        # a typed name wins
        response = self.admin.post("/admin/model", {"model": "x", "custom": "rm -rf /"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(settings.get(settings.MODEL_KEY), "openai/gpt-4o-mini")        # unchanged
        self.assertEqual(self.admin.client.post("/admin/model", data={"model": "a/b"}).status_code, 403)      # no CSRF secret

    def test_approving_puts_a_task_in_the_mailbox_and_the_page_shows_it_waiting(self):
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE users SET approved = false WHERE telegram_id = %s", (OTHER,))
        self.assertIn("waiting for approval", self.admin.get("/admin").text)
        response = self.admin.post("/admin/users/approve", {"telegram_id": OTHER})
        self.assertEqual(response.headers["location"], "/admin?msg=queued")
        [task] = bot_tasks.recent()
        self.assertEqual((task["kind"], task["payload"], task["status"]), ("approve", {"telegram_id": OTHER}, "waiting"))
        self.assertIn("Waiting", self.admin.get("/admin?msg=queued").text)
        self.assertEqual(self.admin.post("/admin/users/approve", {"telegram_id": USER}).status_code, 400)        # already approved
        self.assertEqual(self.admin.post("/admin/users/approve", {"telegram_id": 424242}).status_code, 404)

    def test_removing_a_person_with_expenses_needs_the_box_ticked_and_the_admin_cannot_be_removed(self):
        store.save_day(USER, {"lunch": 5}, DAY)
        response = self.admin.post("/admin/users/remove", {"telegram_id": USER})
        self.assertEqual(response.status_code, 400)
        self.assertIn("1 days of expenses", response.text.replace("1 </span>", "1 ").replace("<span", "<span"))
        self.assertEqual(bot_tasks.recent(), [])
        self.admin.post("/admin/users/remove", {"telegram_id": USER, "delete_expenses": "1"})
        self.assertEqual(bot_tasks.recent()[0]["payload"], {"telegram_id": USER, "delete_expenses": True})
        self.admin.post("/admin/users/remove", {"telegram_id": OTHER})                       # no expenses: no box needed
        self.assertEqual(bot_tasks.recent()[0]["payload"], {"telegram_id": OTHER, "delete_expenses": False})
        self.assertEqual(self.admin.post("/admin/users/remove", {"telegram_id": ADMIN}).status_code, 400)

    def test_the_task_list_shows_failures_with_their_reason(self):
        task = bot_tasks.enqueue("approve", {"telegram_id": OTHER})
        bot_tasks.finish(task, "RuntimeError: that user no longer exists")
        page = self.admin.get("/admin").text
        self.assertIn("Failed", page)
        self.assertIn("no longer exists", page)


class RecurringTime(WebCase):
    def test_the_time_can_be_set_and_the_bot_is_asked_to_reschedule(self):
        clean()
        self.addCleanup(clean)
        response = self.user.post("/recurring/time", {"time": "07:45"})
        self.assertEqual(response.headers["location"], "/recurring?msg=time")
        self.assertEqual(recurring.get_log_time_myt(USER), "07:45")
        self.assertIn('value="07:45"', self.user.get("/recurring").text)
        self.assertEqual([(t["kind"], t["payload"]) for t in bot_tasks.recent()], [("reschedule_recurring", {"telegram_id": USER})])
        response = self.user.post("/recurring/time", {"time": "25:99"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(recurring.get_log_time_myt(USER), "07:45")
        self.assertEqual(len(bot_tasks.recent()), 1)
        self.assertEqual(self.user.client.post("/recurring/time", data={"time": "01:00"}).status_code, 403)


class WhatsAppPageControls(WebCase):
    def setUp(self):
        super().setUp()
        self.patches = {}
        for name, value in (("configured", True), ("status", {"state": "WORKING", "number": "60100000001", "name": "Lim"}),
                            ("logout", {"state": "SCAN_QR_CODE", "number": None, "name": None}),
                            ("qr_png", b"\x89PNG\r\n\x1a\nx")):
            patcher = patch.object(whatsapp, name, return_value=value)
            self.addCleanup(patcher.stop)
            self.patches[name] = patcher.start()

    def test_the_page_says_which_number_is_linked_its_name_and_its_state(self):
        html = self.admin.get("/whatsapp").text
        self.assertIn("+60100000001", html)
        self.assertIn("Lim", html)
        self.assertIn("Connected", html)
        self.assertIn("WORKING", html)

    def test_disconnecting_warns_how_many_reminders_are_waiting_and_then_shows_the_qr_for_the_next_number(self):
        from datetime import date, time
        service.add_once(ADMIN, "to Mom", date(2099, 1, 1), time(9, 0), channel="whatsapp", recipient="60123456789")
        html = self.admin.get("/whatsapp").text
        self.assertIn("Disconnect", html)
        self.assertIn('hx-post="/whatsapp/disconnect"', html)
        self.assertRegex(html, r"\d+ <span class=\"en\">WhatsApp reminder\(s\) are still waiting")
        self.patches["status"].return_value = {"state": "SCAN_QR_CODE", "number": None, "name": None}
        response = self.admin.htmx_post("/whatsapp/disconnect")
        self.assertEqual(response.status_code, 200)
        self.patches["logout"].assert_called_once()
        self.assertIn("/whatsapp/qr.png", response.text)                              # the next number can scan right here
        self.assertIn('hx-get="/whatsapp/panel"', response.text)

    def test_only_the_admin_with_the_secret_can_disconnect_and_a_failure_never_shows_an_error_page(self):
        self.assertEqual(self.user.htmx_post("/whatsapp/disconnect").status_code, 403)
        self.assertEqual(self.admin.client.post("/whatsapp/disconnect").status_code, 403)
        self.patches["logout"].assert_not_called()
        self.patches["logout"].side_effect = whatsapp.WhatsAppError("gateway down")
        self.assertEqual(self.admin.htmx_post("/whatsapp/disconnect").status_code, 200)


class Navigation(WebCase):
    def test_the_admin_menu_lists_whatsapp_and_admin_and_an_ordinary_user_does_not_see_them(self):
        html = self.admin.get("/").text
        for href in ('href="/whatsapp"', 'href="/admin"', 'href="/contacts"'):
            self.assertIn(href, html)
        html = self.user.get("/").text
        for href in ('href="/whatsapp"', 'href="/admin"', 'href="/contacts"'):
            self.assertNotIn(href, html)

    def test_more_links_to_import_and_export(self):
        self.assertIn('href="/data"', self.user.get("/more").text)


class DataPages(WebCase):
    CSV = "Date,Breakfast,Lunch,Dinner,Other,Remarks\n2026-07-12,,12.3,,100,a\n2026-07-13,5,,,,b\nbad,1\n"

    def upload(self, browser, content, overwrite=False, name="e.csv"):
        data = {"csrf": browser.csrf, **({"overwrite": "1"} if overwrite else {})}
        return browser.client.post("/data/import", data=data, files={"file": (name, content if isinstance(content, bytes) else content.encode("utf-8"), "text/csv")})

    def test_expenses_are_downloaded_as_csv_that_excel_reads_and_only_your_own(self):
        store.save_day(USER, {"lunch": 12.3, "remarks": "中文 ok"}, DAY)
        store.save_day(OTHER, {"lunch": 99}, DAY)
        response = self.user.get("/export/expenses.csv?month=2026-07")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.headers["content-type"])
        self.assertIn('filename="expenses-2026-07.csv"', response.headers["content-disposition"])
        self.assertTrue(response.content.startswith("﻿".encode("utf-8")))       # the BOM: Excel shows the Chinese correctly
        self.assertIn("中文 ok", response.text)
        self.assertNotIn("99.00", response.text)
        self.assertIn('filename="expenses-all.csv"', self.user.get("/export/expenses.csv?month=nonsense").headers["content-disposition"])

    def test_reminders_and_contacts_can_be_downloaded_and_contacts_are_admin_only(self):
        from datetime import date, time
        from core import contacts
        service.add_once(USER, "=evil()", date(2099, 1, 1), time(9, 0))
        csv_text = self.user.get("/export/reminders.csv").text
        self.assertIn("'=evil()", csv_text)                                          # defused
        self.assertIn("Kind,Message", csv_text)
        contacts.add(ADMIN, "Mom", "60123456789")
        self.assertIn("Mom,person,60123456789", self.admin.get("/export/contacts.csv").text)
        self.assertEqual(self.user.get("/export/contacts.csv").status_code, 403)

    def test_import_shows_a_preview_first_and_saves_nothing_until_confirmed(self):
        response = self.upload(self.user, self.CSV)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Nothing has been saved yet", response.text)
        self.assertIn("Row 4:", response.text)                                       # the bad row is listed
        self.assertIn("2026-07-12", response.text)
        self.assertEqual(store.month_days(USER, "2026-07"), [])
        self.assertIn('name="data"', response.text)
        self.assertIn("/data/import/confirm", response.text)

    def test_confirming_imports_the_good_rows_and_reports_the_numbers(self):
        store.save_day(USER, {"lunch": 1}, DAY)                                      # exists: skipped
        response = self.user.post("/data/import/confirm", {"data": self.CSV})
        self.assertEqual(response.headers["location"], "/data?msg=imported&added=1&replaced=0&skipped=1")
        self.assertEqual(store.get_day(USER, "2026-07-13")["breakfast"], 5.0)
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 1.0)
        self.assertIn("1", self.user.get("/data?msg=imported&added=1&replaced=0&skipped=1").text)
        self.user.post("/data/import/confirm", {"data": self.CSV, "overwrite": "1"})
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 12.3)                     # now replaced
        self.assertEqual(store.get_day(OTHER, DAY)["total"], 0.0)

    def test_files_that_cannot_be_used_are_refused_with_a_reason_and_nothing_changes(self):
        for content, words in ((b"", "Choose a CSV"), (b"x" * 1_000_001, "too big"), ("Date\n2026-01-01\n".encode("utf-16"), "UTF-8"),
                               (b"Lunch\n5\n", "Date")):
            response = self.upload(self.user, content)
            self.assertEqual(response.status_code, 400, words)
            self.assertIn(words, response.text)
        self.assertEqual(self.user.client.post("/data/import/confirm", data={"data": self.CSV, "csrf": ""}).status_code, 403)
        self.assertEqual(store.month_days(USER, "2026-07"), [])

    def test_the_confirm_step_does_not_trust_the_preview_it_checks_the_file_again(self):
        response = self.user.post("/data/import/confirm", {"data": "Lunch\n5\n"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(store.month_days(USER, "2026-07"), [])

    def test_the_page_and_the_csrf_rule(self):
        html = self.user.get("/data").text
        self.assertIn("/export/expenses.csv", html)
        self.assertIn('enctype="multipart/form-data"', html)
        no_secret = self.user.client.post("/data/import", files={"file": ("e.csv", b"Date\n2026-07-01\n", "text/csv")})
        self.assertEqual(no_secret.status_code, 403)


if __name__ == "__main__":
    unittest.main()
