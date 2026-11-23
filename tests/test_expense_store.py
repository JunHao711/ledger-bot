"""core/expense_store.py against the local test database: saving with replace / add / keep, deleting, undo, and the
monthly summary with numbers worked out by hand."""
import unittest

from core import expense_store as store
from core import users
from core.database import db_cursor, init_db

A, B = -51, -52          # two users, to prove their money never mixes
DAY = "2026-03-10"


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM expenses WHERE telegram_id IN (%s, %s)", (A, B))
        cur.execute("DELETE FROM users WHERE telegram_id IN (%s, %s)", (A, B))


def rows(user=A):
    with db_cursor() as cur:
        cur.execute("SELECT count(*) FROM expenses WHERE telegram_id = %s", (user,))
        return cur.fetchone()[0]


class StoreCase(unittest.TestCase):
    def setUp(self):
        init_db()
        wipe()
        for uid in (A, B):
            users.add_pending_user(uid, f"u{uid}", f"User {uid}")
            users.approve_user(uid)

    def tearDown(self):
        wipe()


class OneDay(StoreCase):
    def test_a_day_with_nothing_is_all_zeros_and_has_no_row(self):
        day = store.get_day(A, DAY)
        self.assertEqual((day["breakfast"], day["lunch"], day["dinner"], day["other"], day["total"]), (0, 0, 0, 0, 0))
        self.assertEqual((day["remarks"], day["status"]), ("", "None"))
        self.assertEqual(rows(), 0)

    def test_save_then_read_with_total_and_status_calculated(self):
        store.save_day(A, {"lunch": 10.5, "other": 20, "remarks": "gym(20)"}, DAY)
        day = store.get_day(A, DAY)
        self.assertEqual((day["lunch"], day["other"], day["total"], day["status"]), (10.5, 20.0, 30.5, "Low"))
        self.assertEqual(day["remarks"], "gym(20)")
        for amount, status in ((100, "Low"), (100.01, "Medium"), (300, "Medium"), (300.01, "High")):
            store.save_day(A, {"other": amount}, DAY, {"other": "replace", "lunch": "replace"})
            store.delete_field(A, DAY, "lunch")
            self.assertEqual(store.get_day(A, DAY)["status"], status, amount)

    def test_replace_add_and_keep(self):
        store.save_day(A, {"lunch": 10, "dinner": 20}, DAY)
        store.save_day(A, {"lunch": 4, "dinner": 5}, DAY, {"lunch": "replace", "dinner": "add"})
        day = store.get_day(A, DAY)
        self.assertEqual((day["lunch"], day["dinner"]), (4.0, 25.0))
        store.save_day(A, {"lunch": 99, "breakfast": 3}, DAY, {"lunch": "keep"})
        day = store.get_day(A, DAY)
        self.assertEqual((day["lunch"], day["breakfast"]), (4.0, 3.0))            # kept the old, added the new field
        store.save_day(A, {"dinner": 1}, DAY)                                      # no resolution given = replace
        self.assertEqual(store.get_day(A, DAY)["dinner"], 1.0)

    def test_fields_that_are_not_mentioned_are_left_alone_and_cents_stay_exact(self):
        store.save_day(A, {"other": 0.1}, DAY)
        store.save_day(A, {"other": 0.2}, DAY, {"other": "add"})
        day = store.get_day(A, DAY)
        self.assertEqual(day["other"], 0.3)                                        # not 0.30000000000000004
        store.save_day(A, {"lunch": 7}, DAY)
        self.assertEqual(store.get_day(A, DAY)["other"], 0.3)

    def test_remarks_are_appended(self):
        store.save_day(A, {"other": 5, "remarks": "gym(5)"}, DAY)
        store.save_day(A, {"other": 6, "remarks": "coffee(6)"}, DAY, {"other": "add"})
        self.assertEqual(store.get_day(A, DAY)["remarks"], "gym(5), coffee(6)")

    def test_conflicts_only_for_a_real_different_old_amount(self):
        existing = {"lunch": 10, "dinner": 0, "other": ""}
        parsed = {"lunch": 12, "dinner": 5, "other": 3, "breakfast": 1}
        self.assertEqual([c["field"] for c in store.detect_conflicts(parsed, existing)], ["lunch"])
        self.assertEqual(store.detect_conflicts({"lunch": 10}, existing), [])      # same amount: no clash

    def test_a_negative_amount_is_refused_and_nothing_is_written(self):
        with self.assertRaises(Exception):
            store.save_day(A, {"lunch": 5, "other": -3}, DAY)
        self.assertEqual(rows(), 0)                                                # the whole save was rolled back
        with self.assertRaises(ValueError):
            store.get_day(A, "not-a-date")

    def test_users_never_see_each_others_money(self):
        store.save_day(A, {"lunch": 10}, DAY)
        store.save_day(B, {"lunch": 99}, DAY)
        self.assertEqual((store.get_day(A, DAY)["lunch"], store.get_day(B, DAY)["lunch"]), (10.0, 99.0))
        store.delete_day(A, DAY)
        self.assertEqual(store.get_day(B, DAY)["lunch"], 99.0)


class DeleteAndUndo(StoreCase):
    def test_delete_one_field_then_the_row_goes_when_nothing_is_left(self):
        store.save_day(A, {"lunch": 10, "dinner": 20, "remarks": "x"}, DAY)
        store.delete_field(A, DAY, "lunch")
        self.assertEqual((store.get_day(A, DAY)["lunch"], store.get_day(A, DAY)["dinner"]), (0.0, 20.0))
        store.delete_field(A, DAY, "remarks")
        self.assertEqual(store.get_day(A, DAY)["remarks"], "")
        self.assertEqual(rows(), 1)
        store.delete_field(A, DAY, "dinner")
        self.assertEqual(rows(), 0)
        store.delete_field(A, DAY, "status")                                       # not a field: ignored, no error
        store.delete_field(A, DAY, "lunch; DROP TABLE expenses")                   # nor is this
        self.assertEqual(rows(), 0)

    def test_delete_the_whole_day(self):
        store.save_day(A, {"lunch": 10, "other": 5, "remarks": "x"}, DAY)
        store.delete_day(A, DAY)
        self.assertEqual(rows(), 0)
        store.delete_day(A, DAY)                                                   # deleting an empty day is fine

    def test_undo_restores_the_exact_earlier_values(self):
        store.save_day(A, {"lunch": 10, "remarks": "a"}, DAY)
        snapshot = store.get_day(A, DAY)
        store.save_day(A, {"lunch": 5, "dinner": 7, "remarks": "b"}, DAY, {"lunch": "add"})
        store.revert_day(A, DAY, snapshot)
        day = store.get_day(A, DAY)
        self.assertEqual((day["lunch"], day["dinner"], day["remarks"]), (10.0, 0.0, "a"))

    def test_undoing_the_very_first_save_of_a_day_leaves_no_row(self):
        snapshot = store.get_day(A, DAY)                                           # the day was empty
        store.save_day(A, {"lunch": 10}, DAY)
        store.revert_day(A, DAY, snapshot)
        self.assertEqual(rows(), 0)
        store.revert_day(A, DAY, {"lunch": "", "remarks": ""})                     # a blank snapshot (old sheet style)
        self.assertEqual(rows(), 0)


class Month(StoreCase):
    def setUp(self):
        super().setUp()
        store.save_day(A, {"lunch": 10, "other": 30, "remarks": "Grab(30)"}, "2026-03-02")                  # Monday
        store.save_day(A, {"breakfast": 5, "dinner": 20, "other": 12.5, "remarks": "Lunch:Nasi(8), gym(12.5)"}, "2026-03-03")
        store.save_day(A, {"other": 100, "remarks": "gym(100)"}, "2026-03-31")                              # last day
        store.save_day(A, {"remarks": "just a note"}, "2026-03-04")                                         # no money
        store.save_day(A, {"other": 999}, "2026-04-01")                                                     # next month
        store.save_day(A, {"other": 50}, "2026-02-28")                                                      # previous month
        store.save_day(B, {"other": 5000}, "2026-03-02")                                                    # someone else

    def test_every_number_of_the_summary(self):
        s = store.month_summary(A, "2026-03")
        self.assertIsNone(s["error"])
        self.assertEqual((s["grand_total"], s["total_breakfast"], s["total_lunch"], s["total_dinner"], s["total_other"]),
                         (177.5, 5.0, 10.0, 20.0, 142.5))
        self.assertEqual((s["days_logged"], s["avg_daily"]), (3, 59.17))           # the note-only day is not a spending day
        self.assertEqual(s["most_expensive_day"], {"date": "2026-03-31", "total": 100.0})
        self.assertEqual(s["other_categories"], [("gym", 112.5), ("Grab", 30.0)])
        self.assertEqual(s["meal_top"]["lunch"], [("Nasi", 8.0)])
        self.assertEqual(s["unaccounted_other"], 0.0)
        self.assertEqual(s["weekday_avg"][0], 40.0)                                # Monday
        self.assertEqual(s["busiest_weekday"], (1, 68.75))                         # Tuesday: (37.5 + 100) / 2
        self.assertEqual(s["month_over_month"], {"prev_month": "2026-02", "prev_total": 50.0, "delta": 127.5, "pct": 255.0})

    def test_a_month_with_no_data_is_reported_as_such(self):
        self.assertEqual(store.month_summary(A, "2026-05")["error"], "No data found for May 2026")
        self.assertIsNone(store.month_summary(A, "2026-02")["month_over_month"])   # January has nothing to compare with

    def test_december_and_the_year_boundary(self):
        store.save_day(A, {"other": 7}, "2026-12-31")
        store.save_day(A, {"other": 8}, "2027-01-01")
        self.assertEqual(store.month_summary(A, "2026-12")["grand_total"], 7.0)
        self.assertEqual(store.month_summary(A, "2027-01")["month_over_month"]["prev_total"], 7.0)

    def test_unmatched_items_are_reported(self):
        store.save_day(A, {"other": 40, "remarks": "tagged(30)"}, "2026-06-01")
        self.assertEqual(store.month_summary(A, "2026-06")["unaccounted_other"], 10.0)
