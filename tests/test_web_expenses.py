"""The website's expense pages: month view with charts, the day editor, validation, delete, and that people only ever
see and change their own days. Everything goes through core.expense_store, so the Telegram bot sees the same data."""
import json
import re
import unittest

from core import expense_store as store
from tests.web_helpers import ADMIN, USER, WebCase

DAY = "2026-07-12"
MONTH = "2026-07"


def chart(html, kind):
    """The JSON a chart is drawn from."""
    match = re.search(rf'data-chart="{kind}" data-config=\'(.*?)\'', html)
    return json.loads(match.group(1).replace("&#34;", '"')) if match else None


class MonthPage(WebCase):
    def setUp(self):
        super().setUp()
        store.save_day(USER, {"lunch": 12.3, "other": 362.5, "remarks": "lens(150), coat(200)"}, DAY)
        store.save_day(USER, {"breakfast": 5, "dinner": 20}, "2026-07-03")
        store.save_day(USER, {"lunch": 8}, "2026-06-30")

    def test_totals_days_and_charts_are_the_months(self):
        html = self.user.get(f"/expenses?month={MONTH}").text
        self.assertIn("Jul 2026", html)
        self.assertIn("RM 399.80", html)                                       # 374.80 + 25.00
        self.assertIn("lens", html)
        self.assertIn("RM 374.80", html)
        daily = chart(html, "daily")
        self.assertEqual(len(daily["labels"]), 31)
        self.assertEqual(daily["values"][11], 374.8)                            # 12 July
        self.assertEqual(daily["values"][2], 25.0)                              # 3 July
        self.assertEqual(sum(daily["values"]), 399.8)
        meals = chart(html, "meals")
        self.assertEqual(meals["values"], [5.0, 12.3, 20.0, 362.5])
        self.assertEqual(len(chart(html, "weekday")["values"]), 7)

    def test_days_are_listed_newest_first_with_a_status_word_not_just_a_colour(self):
        html = self.user.get(f"/expenses?month={MONTH}").text
        self.assertLess(html.index("/expenses/day/2026-07-12"), html.index("/expenses/day/2026-07-03"))
        self.assertIn("pill-high", html)                                        # 374.80 > 300
        self.assertIn("高", html)                                               # a word, not only a colour
        self.assertIn("pill-low", html)                                         # 25.00

    def test_the_month_arrows_and_a_bad_month_value(self):
        html = self.user.get(f"/expenses?month=2026-12").text
        self.assertIn("month=2026-11", html)
        self.assertIn("month=2027-01", html)                                    # December rolls over to the next year
        self.assertIn("No expenses in Dec 2026", html)
        html = self.user.get("/expenses?month=banana").text                     # falls back to the current month
        self.assertEqual(self.user.get("/expenses?month=2026-13").status_code, 200)
        self.assertIn("Expenses", html)

    def test_the_notice_is_chosen_from_a_fixed_list_never_taken_from_the_address(self):
        page = self.user.get(f"/expenses?month={MONTH}&msg=saved").text
        self.assertIn("Saved.", page)
        self.assertIn("已保存", page)
        html = self.user.get(f"/expenses?month={MONTH}&msg=<script>alert(1)</script>").text
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("alert(1)", html)

    def test_somebody_elses_days_never_show(self):
        html = self.admin.get(f"/expenses?month={MONTH}").text
        self.assertNotIn("RM 399.80", html)
        self.assertNotIn("lens", html)
        self.assertIn("No expenses in Jul 2026", html)

    def test_remarks_are_escaped(self):
        store.save_day(USER, {"remarks": "<b>bold</b><img src=x onerror=alert(1)>", "other": 1}, "2026-07-20")
        html = self.user.get(f"/expenses?month={MONTH}").text
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;img", html)


class DayEditor(WebCase):
    def test_an_empty_day_and_an_existing_day(self):
        html = self.user.get(f"/expenses/day/{DAY}").text
        self.assertIn("12 Jul 2026", html)
        self.assertIn("Sunday", html)
        self.assertNotIn("Delete this day", html)                              # nothing to delete yet
        store.save_day(USER, {"lunch": 12.3, "remarks": "nasi lemak"}, DAY)
        html = self.user.get(f"/expenses/day/{DAY}").text
        self.assertIn('value="12.3"', html)
        self.assertIn("nasi lemak", html)
        self.assertIn("Delete this day", html)

    def test_saving_replaces_the_day_exactly_nothing_is_merged(self):
        store.save_day(USER, {"lunch": 10, "dinner": 30, "remarks": "old note"}, DAY)
        response = self.user.post(f"/expenses/day/{DAY}", {"lunch": "5", "dinner": "", "breakfast": "2.5", "other": "",
                                                            "remarks": "new note"})
        self.assertEqual((response.status_code, response.headers["location"]), (303, f"/expenses?month={MONTH}&msg=saved"))
        day = store.get_day(USER, DAY)
        self.assertEqual((day["breakfast"], day["lunch"], day["dinner"], day["other"], day["remarks"]),
                         (2.5, 5.0, 0.0, 0.0, "new note"))                      # dinner cleared, old note gone, no adding up
        self.assertEqual(day["total"], 7.5)

    def test_what_the_website_saves_is_what_the_bot_reads_and_the_other_way_round(self):
        self.user.post(f"/expenses/day/{DAY}", {"lunch": "1,200.50", "remarks": "big lunch"})
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 1200.5)             # a comma is fine
        store.save_day(USER, {"dinner": 15}, DAY)                               # the bot adds a dinner
        self.assertIn('value="15.0"', self.user.get(f"/expenses/day/{DAY}").text.replace('value="15"', 'value="15.0"'))

    def test_amounts_are_rounded_half_up_to_cents(self):
        self.user.post(f"/expenses/day/{DAY}", {"lunch": "12.345", "dinner": "0.005"})
        day = store.get_day(USER, DAY)
        self.assertEqual((day["lunch"], day["dinner"]), (12.35, 0.01))

    def test_a_completely_empty_form_removes_the_day(self):
        store.save_day(USER, {"lunch": 10}, DAY)
        self.user.post(f"/expenses/day/{DAY}", {"lunch": "", "remarks": "   "})
        self.assertEqual(store.month_days(USER, MONTH), [])

    def test_bad_input_is_explained_shows_what_was_typed_and_saves_nothing(self):
        store.save_day(USER, {"lunch": 10}, DAY)
        for field, value, words in (("lunch", "abc", "type a number"), ("dinner", "-5", "between 0 and"),
                                    ("other", "nan", "between 0 and"), ("breakfast", "inf", "between 0 and"),
                                    ("lunch", "1e9", "between 0 and"), ("lunch", "1000001", "between 0 and"),
                                    ("remarks", "x" * 501, "at most 500")):
            response = self.user.post(f"/expenses/day/{DAY}", {"lunch": "99", field: value})
            self.assertEqual(response.status_code, 400, (field, value))
            self.assertIn(words, response.text)
            if field != "remarks":
                self.assertIn(value, response.text)                             # what the person typed is still there
            self.assertEqual(store.get_day(USER, DAY)["lunch"], 10.0, (field, value))

    def test_bad_dates_are_not_found(self):
        for day in ("2026-13-01", "banana", "2026-02-30", "1999-12-31", "2101-01-01"):
            self.assertEqual(self.user.get(f"/expenses/day/{day}").status_code, 404, day)
            self.assertEqual(self.user.post(f"/expenses/day/{day}", {"lunch": "1"}).status_code, 404, day)
        self.assertEqual(self.user.get("/expenses/go?day=2026-07-12").headers["location"], "/expenses/day/2026-07-12")
        self.assertEqual(self.user.get("/expenses/go?day=nope").status_code, 404)

    def test_delete_removes_the_day_and_needs_the_secret(self):
        store.save_day(USER, {"lunch": 10}, DAY)
        self.assertEqual(self.user.client.post(f"/expenses/day/{DAY}/delete").status_code, 403)
        self.assertEqual(store.get_day(USER, DAY)["lunch"], 10.0)
        response = self.user.post(f"/expenses/day/{DAY}/delete")
        self.assertEqual(response.headers["location"], f"/expenses?month={MONTH}&msg=deleted")
        self.assertEqual(store.get_day(USER, DAY)["total"], 0.0)

    def test_a_change_without_the_secret_is_refused(self):
        response = self.user.client.post(f"/expenses/day/{DAY}", data={"lunch": "50"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(store.get_day(USER, DAY)["total"], 0.0)

    def test_people_change_only_their_own_days(self):
        store.save_day(ADMIN, {"lunch": 10}, DAY)
        store.save_day(USER, {"lunch": 20}, DAY)
        self.user.post(f"/expenses/day/{DAY}", {"lunch": "21"})
        self.user.post(f"/expenses/day/{DAY}/delete")
        self.assertEqual(store.get_day(ADMIN, DAY)["lunch"], 10.0)              # the admin's day is untouched
        self.assertIn('value="10.0"', self.admin.get(f"/expenses/day/{DAY}").text.replace('value="10"', 'value="10.0"'))


if __name__ == "__main__":
    unittest.main()
