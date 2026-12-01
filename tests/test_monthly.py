"""Monthly reminders ("every month on day N"): when they fire (short months, advance days, the year end), the engine,
/addmonthly and /addmonthlywa, the natural-language path, and the website. The database is the local test one, WhatsApp
and the AI are patches, numbers are made up."""
import random
import unittest
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from bot import expenses, reminders
from core import contacts, whatsapp
from core.database import db_cursor
from core.reminders import engine, service
from core.reminders.schedule import MYT, month_date, next_fire, render
from tests.test_handlers import fake, reply
from tests.test_whatsapp_recipients import ADMIN, MOM, OTHER, Base
from tests.web_helpers import USER, WebCase


def myt(y, m, d, hh=0, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=MYT)


def rule(day, leads=(0,), at=time(9, 0), **more):
    return {"kind": "monthly", "month_day": day, "lead_days": list(leads), "time_of_day": at, "message": "pay rent", **more}


def fires(r, start, end):
    out, after = [], start
    while True:
        fire = next_fire(r, after)
        if fire.at > end:
            return out
        out.append(fire)
        after = fire.at


class Schedule(unittest.TestCase):
    def test_a_month_without_the_day_uses_its_last_day(self):
        self.assertEqual(month_date(2027, 2, 31), date(2027, 2, 28))
        self.assertEqual(month_date(2028, 2, 30), date(2028, 2, 29))           # leap year
        self.assertEqual(month_date(2027, 4, 31), date(2027, 4, 30))
        got = [f.at.date() for f in fires(rule(31), myt(2026, 12, 1), myt(2027, 5, 31, 23))]
        self.assertEqual(got, [date(2026, 12, 31), date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31),
                               date(2027, 4, 30), date(2027, 5, 31)])

    def test_advance_days_count_back_from_the_day_across_the_month_and_year_end(self):
        got = [(f.at.date(), f.event_date) for f in fires(rule(5, (7, 3, 1, 0)), myt(2026, 12, 20), myt(2027, 1, 6))]
        event = date(2027, 1, 5)
        self.assertEqual(got, [(date(2026, 12, 29), event), (date(2027, 1, 2), event), (date(2027, 1, 4), event),
                               (event, event)])
        # counted from the LAST day in a short month
        got = [f.at.date() for f in fires(rule(31, (3,)), myt(2027, 2, 1), myt(2027, 2, 28))]
        self.assertEqual(got, [date(2027, 2, 25)])

    def test_the_time_of_day_decides_whether_today_still_counts(self):
        self.assertEqual(next_fire(rule(5), myt(2027, 1, 5, 8, 59)).at, myt(2027, 1, 5, 9))
        self.assertEqual(next_fire(rule(5), myt(2027, 1, 5, 9, 0)).at, myt(2027, 2, 5, 9))

    def test_30_days_ahead_meeting_the_previous_day_makes_one_message_that_names_both(self):
        # 16 April is 30 days before 16 May, and it is April's own day
        r = rule(16, (30, 0))
        fire = next_fire(r, myt(2027, 4, 15, 12))
        self.assertEqual((fire.at, fire.event_date, fire.also), (myt(2027, 4, 16, 9), date(2027, 4, 16), (date(2027, 5, 16),)))
        self.assertEqual(render(r, fire), "⏰ 提醒 / Reminder: pay rent\n📅 2027-04-16 09:00 — today / 就是今天\n"
                                          "📅 2027-05-16 09:00 — in 30 days / 还有30天")

    def test_no_advance_message_is_ever_lost_or_doubled_over_two_years(self):
        random.seed(7)
        cases = [(31, (31, 30, 0)), (1, (31, 28, 0)), (28, (30, 14, 1, 0))]
        cases += [(random.randint(1, 31), tuple(random.sample(range(32), 3))) for _ in range(40)]
        start, end = myt(2027, 1, 1), myt(2028, 12, 31, 23)
        for day, leads in cases:
            expected = set()
            for k in range(-1, 28):
                year, month = divmod(2027 * 12 + k, 12)
                event = month_date(year, month + 1, day)
                for lead in leads:
                    at = datetime.combine(event - timedelta(days=lead), time(9), tzinfo=MYT)
                    if start < at <= end:
                        expected.add((at.date(), event))
            got = [(f.at.date(), event) for f in fires(rule(day, leads), start, end) for event in (f.event_date, *f.also)]
            self.assertEqual(len(got), len(set(got)), (day, leads))
            self.assertEqual(set(got), expected, (day, leads))

    def test_the_message_and_its_opening_words(self):
        fire = next_fire(rule(5, (3,)), myt(2027, 1, 1))
        self.assertEqual(render(rule(5, (3,)), fire),
                         "⏰ 提醒 / Reminder: pay rent\n📅 2027-01-05 09:00 — in 3 days / 还有3天")
        self.assertTrue(render(rule(5, (3,), prefix=""), fire).startswith("pay rent\n"))


class ServiceAndEngine(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        Base.setUp(self)

    def test_bad_values_are_refused(self):
        for day, leads in ((0, (0,)), (32, (0,)), (5, (32,)), (5, (-1,))):
            with self.assertRaises(ValueError, msg=(day, leads)):
                service.add_monthly(ADMIN, "x", day, time(9), leads)
        service.add_monthly(ADMIN, "Rent", 5, time(9))
        with self.assertRaises(ValueError):
            service.add_monthly(ADMIN, "rent ", 5, time(10))                   # the same text on the same day
        service.add_monthly(ADMIN, "rent", 15, time(9))                        # another day is a different reminder
        with self.assertRaises(ValueError):
            service.add_monthly(OTHER, "x", 5, time(9), channel="whatsapp", recipient=MOM)    # admin only

    def test_typed_advance_days(self):
        self.assertEqual(service.parse_leads(" 30, 14，3、0 14 ", 31), [0, 3, 14, 30])
        self.assertEqual(service.parse_leads("", 31), [])
        for text in ("32", "abc", "1.5", "-1", "1234"):
            with self.assertRaises(ValueError, msg=text):
                service.parse_leads(text, 31)

    def test_the_database_refuses_a_monthly_rule_without_a_valid_day(self):
        import psycopg2
        for value in (None, 0, 32):
            with self.assertRaises(psycopg2.errors.CheckViolation, msg=value):
                with db_cursor(commit=True) as cur:
                    cur.execute("INSERT INTO reminder_rules (telegram_id, kind, message, time_of_day, month_day) "
                                "VALUES (%s, 'monthly', 'x', '09:00', %s)", (ADMIN, value))

    async def test_the_engine_sends_each_message_once_and_moves_to_next_month(self):
        rule_id = service.add_monthly(ADMIN, "pay rent", 31, time(9), (3, 0), now=myt(2027, 1, 20))
        sent = []

        async def send(recipient, text):
            if "pay rent" in text:
                sent.append(text)

        for moment in (myt(2027, 1, 28, 9, 0), myt(2027, 1, 28, 9, 1), myt(2027, 1, 31, 9, 0), myt(2027, 1, 31, 9, 1),
                       myt(2027, 2, 25, 9, 0), myt(2027, 2, 28, 9, 0)):
            await engine.run_tick(moment, {"telegram": send})
        self.assertEqual([t.split("📅 ")[1][:10] for t in sent],
                         ["2027-01-31", "2027-01-31", "2027-02-28", "2027-02-28"])
        [saved] = [r for r in service.list_for(ADMIN) if str(r["id"]) == rule_id]
        self.assertEqual(saved["next_fire_at"], myt(2027, 3, 28, 9))
        self.assertIsNone(saved["finished_at"])                                 # it never finishes


class Telegram(Base):
    async def test_the_command_with_time_and_advance_days_previews_then_saves(self):
        update = await self.command(reminders.add_monthly, "5", "08:30", "before=30,14,0", "pay", "rent")
        text = reply(update)
        self.assertIn("Every month on day 5 at 08:30", text)
        self.assertIn("30 days before, 14 days before, the same day", text)
        self.assertNotIn("last day", text)
        self.assertEqual(self.mine(), [])
        await self.save(update)
        [saved] = self.mine()
        self.assertEqual((saved["kind"], saved["month_day"], saved["time_of_day"], saved["lead_days"], saved["message"]),
                         ("monthly", 5, time(8, 30), [0, 14, 30], "pay rent"))
        listing = reply(await self.command(reminders.show_reminders))
        self.assertIn("每月5号 / monthly day 5 08:30", listing)

    async def test_the_options_are_optional_in_either_order_and_chinese_words_work(self):
        update = await self.command(reminders.add_monthly, "31号", "提前=3，0", "10:00", "对账")
        self.assertIn("A month without this day uses its last day", reply(update))
        await self.save(update)
        update = await self.command(reminders.add_monthly, "15th", "stretch")
        self.assertIn("on the day only", reply(update))
        await self.save(update)
        self.assertEqual([(r["month_day"], r["time_of_day"], r["lead_days"], r["message"]) for r in self.mine()],
                         [(31, time(10), [0, 3], "对账"), (15, time(9), [0], "stretch")])

    async def test_mistakes_are_explained_and_nothing_is_saved(self):
        for args, words in ((("pay",), "Usage: /addmonthly"), (("5",), "Usage: /addmonthly"),
                            (("5", "09:00"), "Usage: /addmonthly"), (("40", "x"), "1 to 31"),
                            (("5", "before=40", "x"), "from 0 to 31"), (("5", "before=", "x"), "from 0 to 31"),
                            (("5", "before=7,", "3", "x"), "from 0 to 31"), (("5", "09:00pay", "x"), "space between")):
            update = await self.command(reminders.add_monthly, *args)
            self.assertIn(words, reply(update), args)
            self.assertFalse(self.has_preview(update), args)
        self.assertEqual(self.mine(), [])

    async def test_whatsapp_to_a_contact_and_admin_only(self):
        update = await self.command(reminders.add_monthly_wa, "Mom", "20", "before=3", "insurance")
        self.assertIn("Mom (+60123456789)", reply(update))
        await self.save(update)
        [saved] = self.mine()
        self.assertEqual((saved["channel"], saved["recipient"], saved["month_day"]), ("whatsapp", MOM, 20))
        update = await self.command(reminders.add_monthly_wa, "Mom", "20", "x", user=OTHER)
        self.assertIn("only available to the admin", reply(update))

    async def test_a_sentence_makes_a_monthly_reminder(self):
        parsed = {"intent": "monthly_reminder", "reminder_description": "pay rent", "reminder_month_day": 5,
                  "reminder_time": None, "reminder_lead_days": [14, 0]}
        update, context = fake(ADMIN)
        update.message.text = "remind me every month"
        with patch.object(expenses, "parse_expense", return_value=(parsed, None)):
            await expenses.handle_message(update, context)
        self.assertIn("Every month on day 5 at 09:00", reply(update))
        await self.save(update)
        self.assertEqual((self.mine()[0]["month_day"], self.mine()[0]["lead_days"]), (5, [0, 14]))
        for bad in ({"reminder_month_day": None}, {"reminder_month_day": 40}, {"reminder_lead_days": [60]}):
            update, context = fake(ADMIN)
            update.message.text = "remind me every month"
            with patch.object(expenses, "parse_expense", return_value=({**parsed, **bad}, None)):
                await expenses.handle_message(update, context)
            self.assertFalse(self.has_preview(update), bad)


class Website(WebCase):
    def mine(self):
        return [r for r in service.list_for(USER) if r["kind"] != "lunar"]

    def test_a_monthly_reminder_with_ticked_and_typed_advance_days(self):
        response = self.user.post("/reminders/new", {"kind": "monthly", "message": "pay rent", "month_day": "31",
                                                      "when_time": "08:00", "lead": ["0", "7"], "lead_custom": "14, 30"})
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/reminders?msg=created"))
        [saved] = self.mine()
        self.assertEqual((saved["kind"], saved["month_day"], saved["time_of_day"], saved["lead_days"]),
                         ("monthly", 31, time(8), [0, 7, 14, 30]))
        page = self.user.get("/reminders").text
        self.assertIn("每月 31 号", page)
        self.assertIn("30, 14, 7, 0d", page)
        self.assertIn("pay rent", self.user.get("/").text)
        self.assertIn("monthly,pay rent,31,08:00", self.user.get("/export/reminders.csv").text)

    def test_the_form_has_the_monthly_tab_and_the_custom_box(self):
        page = self.user.get("/reminders/new?kind=monthly").text
        for needle in ('name="month_day"', 'name="lead_custom"', 'name="lead"', 'data-kind="monthly"'):
            self.assertIn(needle, page)
        self.assertNotIn('name="when_date"', page)
        self.assertIn('name="lead_custom"', self.user.get("/reminders/new?kind=once").text)
        self.assertNotIn('name="lead_custom"', self.user.get("/reminders/new?kind=weekly").text)

    def test_only_typed_days_means_only_those_days(self):
        self.user.post("/reminders/new", {"kind": "monthly", "message": "x", "month_day": "5", "when_time": "09:00",
                                           "lead_custom": "14"})
        self.assertEqual(self.mine()[0]["lead_days"], [14])

    def test_a_one_off_reminder_takes_typed_days_too(self):
        day = (datetime.now(MYT) + timedelta(days=90)).date().isoformat()
        self.user.post("/reminders/new", {"kind": "once", "message": "x", "when_date": day, "when_time": "09:00",
                                           "lead": ["0"], "lead_custom": "60 30"})
        self.assertEqual(self.mine()[0]["lead_days"], [0, 30, 60])

    def test_mistakes_keep_what_was_typed_and_save_nothing(self):
        good = {"kind": "monthly", "message": "keep me", "month_day": "5", "when_time": "09:00"}
        for change, words in (({"month_day": ""}, "1 to 31"), ({"month_day": "0"}, "1 to 31"),
                              ({"month_day": "32"}, "1 to 31"), ({"month_day": "abc"}, "1 to 31"),
                              ({"lead_custom": "32"}, "from 0 to 31"), ({"lead_custom": "two"}, "from 0 to 31")):
            response = self.user.post("/reminders/new", {**good, **change})
            self.assertEqual(response.status_code, 400, change)
            self.assertIn(words, response.text, change)
            self.assertIn(">keep me</textarea>", response.text)
        response = self.user.post("/reminders/new", {**good, "month_day": "", "lead_custom": "14"})
        self.assertIn('value="14"', response.text)
        self.assertNotRegex(response.text, r'name="lead" value="0" checked')     # an unticked box stays unticked
        self.assertEqual(self.mine(), [])


if __name__ == "__main__":
    unittest.main()
