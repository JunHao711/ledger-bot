"""When reminders fire and what they say. Pure functions with a fake clock: no database, no Telegram.
Several tests are the old bugs (backlog a, b, d) written down as scenarios that must now work."""
import unittest
from datetime import date, datetime, time, timezone

from core.reminders.schedule import MYT, next_fire, render


def T(y, m, d, h=0, mi=0, s=0):
    return datetime(y, m, d, h, mi, s, tzinfo=MYT)


def once(d, t, leads=(0,), message="pay rent"):
    return {"kind": "once", "message": message, "once_date": d, "time_of_day": t, "lead_days": list(leads)}


def weekly(days, t, message="parking"):
    return {"kind": "weekly", "message": message, "weekdays": days, "time_of_day": t, "lead_days": [0]}


def lunar(days, t, leads, message="prepare"):
    return {"kind": "lunar", "message": message, "lunar_days": days, "time_of_day": t, "lead_days": list(leads)}


def all_fires(rule, after, limit=20):
    out = []
    while len(out) < limit:
        fire = next_fire(rule, after)
        if fire is None:
            break
        out.append(fire)
        after = fire.at
    return out


class OneOff(unittest.TestCase):
    def test_default_is_one_fire_at_that_time(self):
        fires = all_fires(once(date(2026, 12, 1), time(9, 30)), T(2026, 11, 1))
        self.assertEqual([f.at for f in fires], [T(2026, 12, 1, 9, 30)])

    def test_lead_days_fire_before_the_day(self):
        fires = all_fires(once(date(2026, 12, 1), time(9, 30), leads=(3, 1, 0)), T(2026, 11, 1))
        self.assertEqual([(f.at, f.days_left) for f in fires],
                         [(T(2026, 11, 28, 9, 30), 3), (T(2026, 11, 30, 9, 30), 1), (T(2026, 12, 1, 9, 30), 0)])

    def test_only_the_leads_you_asked_for(self):
        fires = all_fires(once(date(2026, 12, 1), time(9, 30), leads=(3, 1)), T(2026, 11, 1))
        self.assertEqual([f.days_left for f in fires], [3, 1])            # not the day itself

    def test_lead_times_already_past_are_skipped(self):
        fires = all_fires(once(date(2026, 12, 1), time(9, 30), leads=(3, 1, 0)), T(2026, 11, 29, 12))
        self.assertEqual([f.days_left for f in fires], [1, 0])

    def test_BUG_b_set_for_tomorrow_after_9am_still_reminds(self):
        """Old engine: only 3 and 1 day before at the 9am check -> set for tomorrow at 10am = never reminded."""
        fires = all_fires(once(date(2026, 11, 23), time(9, 0), leads=(1, 0)), T(2026, 11, 22, 10))
        self.assertEqual([f.at for f in fires], [T(2026, 11, 23, 9, 0)])

    def test_same_day_reminder_at_a_given_time(self):
        rule = once(date(2026, 11, 22), time(14, 0))
        self.assertEqual(next_fire(rule, T(2026, 11, 22, 13, 0)).at, T(2026, 11, 22, 14, 0))
        self.assertIsNone(next_fire(rule, T(2026, 11, 22, 15, 0)))         # too late: it can never fire

    def test_strictly_after(self):
        rule = once(date(2026, 11, 22), time(14, 0))
        self.assertIsNone(next_fire(rule, T(2026, 11, 22, 14, 0)))


class Weekly(unittest.TestCase):
    def test_BUG_a_early_morning_reminder_is_on_the_right_weekday(self):
        """07:00 Malaysia is 23:00 UTC of the day BEFORE. The old engine fired on the UTC day: Mon-Fri 07:00 really
        fired Tue-Sat 07:00, a day LATE (verified against the real scheduler library)."""
        fire = next_fire(weekly([0, 1, 2, 3, 4], time(7, 0)), T(2026, 11, 22, 12))      # a Sunday
        self.assertEqual(fire.at, T(2026, 11, 23, 7, 0))                                # Monday 07:00 Malaysia
        self.assertEqual(fire.at.weekday(), 0)
        self.assertEqual(fire.at.astimezone(timezone.utc).weekday(), 6)                 # ...which is Sunday in UTC

    def test_skips_the_weekend(self):
        rule = weekly([0, 1, 2, 3, 4], time(9, 30))
        self.assertEqual(next_fire(rule, T(2026, 11, 27, 9, 30)).at, T(2026, 11, 30, 9, 30))   # Fri -> Mon

    def test_later_today_when_the_time_has_not_come_yet(self):
        self.assertEqual(next_fire(weekly([6], time(18, 0)), T(2026, 11, 22, 8)).at, T(2026, 11, 22, 18, 0))

    def test_midnight_and_a_single_day(self):
        self.assertEqual(next_fire(weekly([2], time(0, 15)), T(2026, 11, 22)).at, T(2026, 11, 25, 0, 15))


class Lunar(unittest.TestCase):
    RULE = lunar([1, 15], time(9, 0), (3, 1))

    def test_BUG_d_three_and_one_day_before_chu_yi_and_shi_wu(self):
        """2026-02-17 is lunar day 1, 2026-03-03 is lunar day 15."""
        fires = all_fires(self.RULE, T(2026, 2, 10), limit=4)
        self.assertEqual([(f.at, f.event_date, f.days_left) for f in fires], [
            (T(2026, 2, 14, 9), date(2026, 2, 17), 3), (T(2026, 2, 16, 9), date(2026, 2, 17), 1),
            (T(2026, 2, 28, 9), date(2026, 3, 3), 3), (T(2026, 3, 2, 9), date(2026, 3, 3), 1)])

    def test_never_on_the_day_itself_unless_asked(self):
        nxt = next_fire(self.RULE, T(2026, 2, 16, 9))
        self.assertEqual(nxt.at, T(2026, 2, 28, 9))
        with_day = next_fire(lunar([1, 15], time(9), (3, 1, 0)), T(2026, 2, 16, 9))
        self.assertEqual(with_day.at, T(2026, 2, 17, 9))

    def test_always_finds_the_next_one(self):
        after = T(2026, 1, 1)
        for _ in range(60):                       # two years of fires
            fire = next_fire(self.RULE, after)
            self.assertIsNotNone(fire)
            self.assertGreater(fire.at, after)
            after = fire.at


class Messages(unittest.TestCase):
    def test_one_off(self):
        rule = once(date(2026, 12, 1), time(9, 30), leads=(3, 1, 0))
        fires = all_fires(rule, T(2026, 11, 1))
        texts = [render(rule, f) for f in fires]
        self.assertEqual(texts[0], "⏰ 提醒 / Reminder: pay rent\n📅 2026-12-01 09:30 — in 3 days / 还有3天")
        self.assertIn("tomorrow / 就是明天", texts[1])
        self.assertIn("today / 就是今天", texts[2])

    def test_weekly(self):
        rule = weekly([0], time(9))
        self.assertEqual(render(rule, next_fire(rule, T(2026, 11, 22))), "⏰ parking")

    def test_lunar(self):
        rule = lunar([1, 15], time(9), (3, 1))
        first, _, third, _ = all_fires(rule, T(2026, 2, 10), limit=4)
        self.assertEqual(render(rule, first), "🏮 提醒 / Reminder: 农历初一 in 3 days / 还有3天 (2026-02-17)\nprepare")
        self.assertTrue(render(rule, third).startswith("🌕 提醒 / Reminder: 农历十五 in 3 days"))
        blank = lunar([1], time(9), (3,), message="")
        self.assertFalse(render(blank, next_fire(blank, T(2026, 2, 10))).endswith("\n"))

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            next_fire({"kind": "bogus", "time_of_day": time(9), "lead_days": [0]}, T(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
