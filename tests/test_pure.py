"""Characterization tests: pin down what the pure helper functions do TODAY.
No database, no Telegram, no Google. If a refactor changes any answer here, it changed behaviour.

Run all tests from the project root:  python -m unittest discover -s tests -t . -v
"""
import unittest

# --- imports (the only lines that change when files move) ---
from bot.reminders import parse_weekdays
from core.llm import _fix_remarks_amounts
from core.database import sslmode_for
from core.expense_store import safe_float, calculate_status as sheet_status
from bot import formatting as fmt
# -------------------------------------------------------------


class ParseWeekdays(unittest.TestCase):
    def test_ranges_and_lists(self):
        self.assertEqual(parse_weekdays("mon-fri"), [0, 1, 2, 3, 4])
        self.assertEqual(parse_weekdays("MON-FRI"), [0, 1, 2, 3, 4])
        self.assertEqual(parse_weekdays("fri-mon"), [4, 5, 6, 0])  # wraps over the weekend
        self.assertEqual(parse_weekdays("mon,wed,fri"), [0, 2, 4])
        self.assertEqual(parse_weekdays("周一,周三"), [0, 2])

    def test_keywords(self):
        self.assertEqual(parse_weekdays("weekdays"), [0, 1, 2, 3, 4])
        self.assertEqual(parse_weekdays("工作日"), [0, 1, 2, 3, 4])
        self.assertEqual(parse_weekdays("weekends"), [5, 6])
        self.assertEqual(parse_weekdays("daily"), list(range(7)))
        self.assertEqual(parse_weekdays("每天"), list(range(7)))

    def test_single_and_compact_chinese(self):
        self.assertEqual(parse_weekdays("sun"), [6])
        self.assertEqual(parse_weekdays("周一"), [0])
        self.assertEqual(parse_weekdays("一二三四五"), [0, 1, 2, 3, 4])

    def test_garbage(self):
        self.assertEqual(parse_weekdays("garbage"), [])
        self.assertEqual(parse_weekdays(""), [])


class FixRemarks(unittest.TestCase):
    def test_single_bare_item_gets_whole_total(self):
        self.assertEqual(_fix_remarks_amounts("Grab", 12), "Grab(12)")

    def test_one_missing_gets_remainder(self):
        self.assertEqual(_fix_remarks_amounts("Grab(12), Gym", 120), "Grab(12), Gym(108.0)")

    def test_cannot_disambiguate_stays_unchanged(self):
        self.assertEqual(_fix_remarks_amounts("A, B", 100), "A, B")

    def test_nothing_to_fix(self):
        self.assertEqual(_fix_remarks_amounts("Grab(12)", 12), "Grab(12)")
        self.assertIsNone(_fix_remarks_amounts(None, 12))
        self.assertEqual(_fix_remarks_amounts("Grab", None), "Grab")


class SslMode(unittest.TestCase):
    def test_default_rules_are_unchanged(self):
        self.assertEqual(sslmode_for("postgresql://u:p@localhost:5432/x"), "disable")
        self.assertEqual(sslmode_for("postgresql://u:p@127.0.0.1:5433/x"), "disable")
        self.assertEqual(sslmode_for("postgresql://u:p@ec2-1.compute.amazonaws.com:5432/x"), "require")
        self.assertEqual(sslmode_for("postgresql://u:p@db:5432/x"), "require")  # why the override exists
        self.assertEqual(sslmode_for(None), "require")

    def test_override_wins(self):
        self.assertEqual(sslmode_for("postgresql://u:p@db:5432/x", "disable"), "disable")
        self.assertEqual(sslmode_for("postgresql://u:p@localhost/x", "require"), "require")
        self.assertEqual(sslmode_for("postgresql://u:p@db:5432/x", ""), "require")  # empty = not set


class ExpenseHelpers(unittest.TestCase):
    def test_safe_float(self):
        self.assertEqual(safe_float("RM 1,234.50"), 1234.5)
        self.assertEqual(safe_float(None), 0.0)
        self.assertEqual(safe_float("abc"), 0.0)
        self.assertEqual(safe_float(""), 0.0)
        self.assertEqual(safe_float(8), 8.0)

    def test_status_thresholds(self):
        for total, expected in [(0, "None"), (0.01, "Low"), (100, "Low"), (101, "Medium"), (300, "Medium"), (301, "High")]:
            self.assertEqual(sheet_status(total), expected, total)
            self.assertEqual(fmt.calculate_status(total), expected, total)  # parser.py has its own copy


class Formatting(unittest.TestCase):
    def test_small_helpers(self):
        self.assertEqual(fmt.fmt_rm(0), "RM 0.00")
        self.assertEqual(fmt.fmt_rm(12), "RM 12.00")
        self.assertEqual(fmt.fmt_rm("x"), "—")
        self.assertEqual(fmt.fmt_field("lunch"), "Lunch")
        self.assertEqual(fmt.fmt_field(None), "Unknown")
        self.assertEqual(fmt.date_label("2026-05-20"), "20 May, Wed")
        self.assertEqual(fmt.date_label("bad"), "bad")
        self.assertTrue(fmt.has_any_expense({"lunch": 8}))
        self.assertFalse(fmt.has_any_expense({"lunch": None, "remarks": "x"}))

    def test_confirmation(self):
        text = fmt.format_confirmation({"lunch": 8}, {}, [], "2026-05-20", {})
        for line in ("Expense Summary — 20 May, Wed", "Lunch:      RM 8.00", "Total:     RM 8.00", "Status:    Low", "Save this entry?"):
            self.assertIn(line, text)
        added = fmt.format_confirmation({"lunch": 8}, {"lunch": 10}, [], "2026-05-20", {"lunch": "add"})
        self.assertIn("Lunch:      RM 18.00", added)
        kept = fmt.format_confirmation({"lunch": 8}, {"lunch": 10}, [], "2026-05-20", {"lunch": "keep"})
        self.assertIn("Lunch:      RM 10.00", kept)

    def test_conflict_and_delete_and_query(self):
        c = fmt.format_conflict({"field": "lunch", "old_value": 10, "new_value": 8})
        self.assertIn("Conflict — Lunch", c)
        self.assertIn("Combined:  RM 18.00", c)
        self.assertIn("Delete entire day", fmt.format_delete_confirmation({"delete_scope": "row"}, {}, "2026-05-20"))
        d = fmt.format_delete_confirmation({"delete_scope": "field", "edit_field": "lunch"}, {"lunch": 8}, "2026-05-20")
        self.assertIn("Current value: RM 8.00", d)
        q = fmt.format_query_reply({"lunch": 8, "other": 12, "remarks": "Grab(12)"}, "2026-05-20")
        self.assertIn("Total:     RM 20.00", q)
        self.assertIn("Status:    Low", q)
        self.assertIn("Remarks:   Grab(12)", q)
        self.assertTrue(fmt.format_nothing_found().startswith("🤔"))

    def test_monthly_summary(self):
        self.assertIn("No data found", fmt.format_monthly_summary({"error": "No data found for Nov 2026"}))
        summary = {
            "month": "2026-11", "grand_total": 300.0, "total_breakfast": 20.0, "total_lunch": 80.0,
            "total_dinner": 70.0, "total_other": 130.0, "days_logged": 10, "avg_daily": 30.0,
            "most_expensive_day": {"date": "2026-11-05", "total": 120.0}, "other_categories": [("Grab", 30.0)],
            "other_remainder": None, "unaccounted_other": 0.0, "meal_top": {}, "busiest_weekday": (2, 80.0),
            "month_over_month": None,
        }
        text = fmt.format_monthly_summary(summary)
        for line in ("Monthly Summary — November 2026", "RM 300.00", "Wed/周三", "Grab: RM 30.00", "日均花费控制得很好"):
            self.assertIn(line, text)


if __name__ == "__main__":
    unittest.main()


class GuideTests(unittest.TestCase):
    def test_every_button_has_a_topic_and_commands_exist(self):
        import re
        from bot.guide import GUIDE_TOPICS, guide_menu_keyboard
        from main import COMMANDS
        buttons = [row[0].callback_data for row in guide_menu_keyboard().inline_keyboard]
        self.assertEqual(buttons, list(GUIDE_TOPICS))
        known = {name for name, _ in COMMANDS}
        for key, text in GUIDE_TOPICS.items():
            self.assertLessEqual(set(re.findall(r"/([a-z]+)", text)), known, key)
            # Telegram rejects the whole message when a Markdown mark is left open
            outside = re.sub(r"`[^`]*`", "", text)
            self.assertNotIn("`", outside, key)
            self.assertEqual((outside.count("*") % 2, outside.count("_") % 2, outside.count("[")), (0, 0, 0), key)
