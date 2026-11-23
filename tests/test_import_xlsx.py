"""scripts/import_xlsx.py on small, made-up workbooks: what is imported, what is ignored, what is flagged, that the SQL
is exact and safe to run twice, and that the reconciliation against the database catches a missing day."""
import datetime
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path

import openpyxl

from core import users
from core.database import db_cursor, init_db
from scripts import import_xlsx as imp

USER = -41
HEADER = ["Date", "Breakfast", "Lunch", "Dinner", "Other", "Total", "Remarks", "Status"]


def d(day):
    return datetime.datetime(2026, 1, day)


def make_workbook(path, month_rows, total_row, notes=(), tab="Jan 2026"):
    wb = openpyxl.Workbook()
    wb.active.title = "Summary"
    wb["Summary"].append(["Month", "Total Expenses"])
    wb["Summary"].append([datetime.datetime(2026, 1, 1), 999999])               # must never be imported
    ws = wb.create_sheet(tab)
    ws.append(HEADER)
    for r in month_rows:
        ws.append(r)
    ws.append(total_row)
    for n in notes:
        ws.append(n)
    wb.save(path)


GOOD_ROWS = [
    [d(1), 0, 10.5, 0, 20, 30.5, "gym(20)", "Low", "Petrol "],                   # column I note is appended
    [d(2), None, None, None, None, None, None, None],                             # an empty day: not imported
    [d(3), 0, 0, 0, 0.30000000000000004, 0.30000000000000004, "it's a test", "Low"],   # float noise + a quote
    [d(4), 0, 0, 0, 0, 0, "remark only", None],                                   # no amount, but information
]
GOOD_TOTAL = ["TOTAL", 0, 10.5, 0, 20.3, 30.8]
NOTES = [["Trip plan"], ["flight", 377, 377]]                                     # below TOTAL: ignored


class ImportXlsx(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.path = self.tmp / "a.xlsx"
        make_workbook(self.path, GOOD_ROWS, GOOD_TOTAL, NOTES)
        init_db()
        self.wipe()
        users.add_pending_user(USER, "imp", "Importer")
        users.approve_user(USER)

    def tearDown(self):
        self.wipe()

    def wipe(self):
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM expenses WHERE telegram_id = %s", (USER,))
            cur.execute("DELETE FROM users WHERE telegram_id = %s", (USER,))

    def months(self, path=None):
        months = imp.read_workbook(path or self.path)
        for m in months:
            imp.check_total_row(m)
        return months

    def load(self, months, replace=False):
        with db_cursor(commit=True) as cur:
            for statement in imp.statements(months, USER, replace):
                cur.execute(statement)

    def rows(self):
        with db_cursor() as cur:
            cur.execute("SELECT day, breakfast, lunch, dinner, other, remarks FROM expenses "
                        "WHERE telegram_id = %s ORDER BY day", (USER,))
            return cur.fetchall()

    # ── reading ──
    def test_only_month_tabs_dated_rows_with_something_in_them_are_imported(self):
        [month] = self.months()                                                   # "Summary" is not a month tab
        self.assertEqual(month["tab"].endswith("Jan 2026"), True)
        self.assertEqual(len(month["days"]), 4)                                   # the notes below TOTAL are not days
        self.assertEqual([x["day"].day for x in month["days"] if imp.keep(x)], [1, 3, 4])

    def test_amounts_are_exact_and_the_column_i_note_joins_the_remarks(self):
        [month] = self.months()
        day1, _, day3, day4 = month["days"]
        self.assertEqual(day1["amounts"], [Decimal("0.00"), Decimal("10.50"), Decimal("0.00"), Decimal("20.00")])
        self.assertEqual(day1["remarks"], "gym(20), Petrol")                      # trailing space trimmed
        self.assertEqual(day3["amounts"][3], Decimal("0.30"))                     # not 0.30000000000000004
        self.assertEqual(day4["remarks"], "remark only")

    def test_float_noise_is_cleaned_to_exact_cents_and_real_extra_digits_are_reported(self):
        warnings = []
        self.assertEqual(imp.money(373.34000000000003, "x", warnings), Decimal("373.34"))   # what the old sheets contain
        self.assertEqual(imp.money(1630.49, "x", warnings), Decimal("1630.49"))
        self.assertEqual(imp.money(None, "x", warnings), Decimal("0.00"))
        self.assertEqual(warnings, [])                                                      # noise is not worth a warning
        self.assertEqual(imp.money(2.675, "x", warnings), Decimal("2.68"))                  # a real third digit: rounded...
        self.assertEqual(len(warnings), 1)                                                  # ...and reported

    def test_text_in_an_amount_cell_or_a_negative_amount_stops_the_import(self):
        for bad in ("RM 12", -5):
            path = self.tmp / "bad.xlsx"
            make_workbook(path, [[d(1), 0, bad, 0, 0, None, None, None]], ["TOTAL"])
            with self.assertRaises(imp.ImportProblem):
                imp.read_workbook(path)

    def test_the_same_date_in_two_files_is_refused(self):
        other = self.tmp / "b.xlsx"
        make_workbook(other, GOOD_ROWS, GOOD_TOTAL, tab="Jan 2026 copy")
        with self.assertRaises(imp.ImportProblem):
            imp.check_duplicates(self.months() + self.months(other))

    # ── the sheet's own mistakes are reported, not copied ──
    def test_a_good_sheet_has_no_warnings(self):
        [month] = self.months()
        self.assertEqual(month["warnings"], [])

    def test_an_empty_total_cell_and_a_wrong_total_row_are_flagged(self):
        rows = [[d(1), 0, 15, 0, 0, None, None, None], [d(2), 0, 0, 0, 5, 5, None, None]]
        make_workbook(self.path, rows, ["TOTAL", 0, 15, 0, 5, 5])                 # sheet total missed the 15
        [month] = self.months()
        text = " ".join(month["warnings"])
        self.assertIn("Total cell is empty", text)
        self.assertIn("TOTAL row total: sheet says 5", text)
        self.assertEqual(imp.expected_by_month([month])["2026-01"], (2, Decimal("20.00")))   # the amounts win

    def test_an_old_style_total_row_with_one_number_is_understood(self):
        make_workbook(self.path, [[d(1), 0, 10, 0, 0, 10, None, None]], ["TOTAL", 10])
        self.assertEqual(self.months()[0]["warnings"], [])
        make_workbook(self.path, [[d(1), 0, 10, 0, 0, 10, None, None]], ["TOTAL", 99])
        self.assertIn("sheet says 99", self.months()[0]["warnings"][0])

    # ── the SQL ──
    def test_the_sql_loads_exactly_and_quotes_survive(self):
        self.load(self.months())
        day1, day3, day4 = self.rows()
        self.assertEqual(day1, (datetime.date(2026, 1, 1), 0, Decimal("10.50"), 0, Decimal("20.00"), "gym(20), Petrol"))
        self.assertEqual(day3[5], "it's a test")
        self.assertEqual(day4[5], "remark only")

    def test_running_it_twice_changes_nothing_and_never_overwrites_by_default(self):
        self.load(self.months())
        with db_cursor(commit=True) as cur:                                       # the bot (or you) edits a day afterwards
            cur.execute("UPDATE expenses SET lunch = 99 WHERE telegram_id = %s AND day = '2026-01-01'", (USER,))
        self.load(self.months())
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(self.rows()[0][2], Decimal("99.00"))                     # untouched
        self.load(self.months(), replace=True)                                    # only the explicit flag overwrites
        self.assertEqual(self.rows()[0][2], Decimal("10.50"))

    def test_the_script_file_is_one_transaction_that_stops_on_error(self):
        text = imp.script_text(self.months(), USER)
        self.assertTrue(text.startswith("\\set ON_ERROR_STOP on\nBEGIN;"))
        self.assertTrue(text.rstrip().endswith("COMMIT;"))

    # ── reconciliation ──
    def test_verify_matches_after_loading_and_catches_a_missing_day(self):
        months = self.months()
        self.load(months)
        with redirect_stdout(io.StringIO()) as out:
            self.assertTrue(imp.verify(months, USER))
        self.assertIn("RECONCILED", out.getvalue())
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM expenses WHERE telegram_id = %s AND day = '2026-01-03'", (USER,))
        with redirect_stdout(io.StringIO()) as out:
            self.assertFalse(imp.verify(months, USER))
        self.assertIn("MISMATCH", out.getvalue())
