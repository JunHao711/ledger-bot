"""The reminder engine (core.reminders.engine) against the LOCAL test database, with a fake clock and fake senders.
Nothing is sent anywhere: the "Telegram" is a Python object that records what it was asked to send."""
import unittest
from unittest.mock import patch
from datetime import date, datetime, time

from core import contacts, users
from core.database import db_cursor, init_db
from core.reminders import engine, service
from core.reminders.schedule import MYT

U = -8  # fake user used only by these tests


def T(y, m, d, h=0, mi=0, s=0):
    return datetime(y, m, d, h, mi, s, tzinfo=MYT)


class FakeTelegram:
    """Records what it is asked to send. Raises while `down` is True."""

    def __init__(self):
        self.sent = []
        self.down = False

    async def __call__(self, recipient, text):
        if self.down:
            raise RuntimeError("telegram is down")
        self.sent.append((recipient, text))

    def mine(self):
        return [text for recipient, text in self.sent if recipient == str(U)]


def wipe():
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE telegram_id = %s", (U,))   # cascades to rules and deliveries


def deliveries():
    with db_cursor() as cur:
        cur.execute("SELECT d.status, d.attempts, d.last_error, d.fire_at FROM deliveries d "
                    "JOIN reminder_rules r ON r.id = d.rule_id WHERE r.telegram_id = %s ORDER BY d.fire_at, d.id", (U,))
        return cur.fetchall()


def rule():
    with db_cursor() as cur:
        cur.execute("SELECT next_fire_at, last_fired_at, finished_at FROM reminder_rules WHERE telegram_id = %s", (U,))
        return cur.fetchone()


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()
        wipe()
        users.add_pending_user(U, "t", "T")        # not approved on purpose: approval adds a lunar reminder
        allow = patch.object(service, "whatsapp_allowed", return_value=True)   # (who may use WhatsApp: see test_web_auth)
        allow.start()
        self.addCleanup(allow.stop)
        self.tg = FakeTelegram()
        self.senders = {"telegram": self.tg}

    def tearDown(self):
        wipe()

    async def tick(self, now):
        return await engine.run_tick(now, self.senders)

    async def test_one_off_is_sent_once_at_its_time(self):
        service.add_once(U, "call mom", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13, 0))
        await self.tick(T(2026, 11, 22, 13, 59))
        self.assertEqual(self.tg.mine(), [])                                   # not yet
        await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual(self.tg.mine(), ["⏰ 提醒 / Reminder: call mom\n📅 2026-11-22 14:00 — today / 就是今天"])
        await self.tick(T(2026, 11, 22, 14, 1))
        await self.tick(T(2026, 11, 22, 15, 0))
        self.assertEqual(len(self.tg.mine()), 1)                               # never twice
        self.assertEqual([d[0] for d in deliveries()], ["sent"])
        self.assertIsNotNone(rule()[2])                                        # finished
        self.assertEqual(service.list_for(U), [])

    async def test_lead_days_each_fire_once(self):
        service.add_once(U, "rent", date(2026, 12, 1), time(9, 30), lead_days=(3, 1, 0), now=T(2026, 11, 1))
        for when in (T(2026, 11, 28, 9, 31), T(2026, 11, 30, 9, 31), T(2026, 12, 1, 9, 31)):
            await self.tick(when)
        texts = self.tg.mine()
        self.assertEqual(len(texts), 3)
        for text, expected in zip(texts, ("in 3 days / 还有3天", "tomorrow / 就是明天", "today / 就是今天")):
            self.assertIn(expected, text)

    async def test_weekly_repeats_on_the_right_days(self):
        service.add_weekly(U, "parking", [0, 1, 2, 3, 4], time(7, 0), now=T(2026, 11, 22, 12))     # created on a Sunday
        await self.tick(T(2026, 11, 22, 23, 0))
        self.assertEqual(self.tg.mine(), [])                                   # Sunday: nothing
        await self.tick(T(2026, 11, 23, 7, 0, 10))                             # Monday 07:00 Malaysia
        await self.tick(T(2026, 11, 23, 7, 5))
        self.assertEqual(self.tg.mine(), ["⏰ parking"])
        self.assertEqual(rule()[0], T(2026, 11, 24, 7, 0))                     # Tuesday is next

    async def test_scheduling_twice_creates_one_delivery(self):
        service.add_once(U, "x", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13))
        engine.schedule_due(T(2026, 11, 22, 14, 0, 5))
        engine.schedule_due(T(2026, 11, 22, 14, 0, 5))
        self.assertEqual(len(deliveries()), 1)

    async def test_failed_send_is_retried_with_backoff_then_given_up(self):
        service.add_once(U, "important", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13))
        self.tg.down = True
        r = await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual((r.sent, r.retrying, r.failed), (0, 1, []))
        await self.tick(T(2026, 11, 22, 14, 0, 40))                            # inside the 1 minute backoff: not tried
        self.assertEqual(deliveries()[0][:2], ("pending", 1))
        for minute, attempts in ((2, 2), (10, 3), (20, 4)):
            await self.tick(T(2026, 11, 22, 14, minute))
            self.assertEqual(deliveries()[0][:2], ("pending", attempts), minute)
        r = await self.tick(T(2026, 11, 22, 14, 40))                           # 5th and last attempt
        self.assertEqual(deliveries()[0][:2], ("failed", 5))
        self.assertEqual([f["recipient"] for f in r.failed], [str(U)])
        self.assertIn("important", r.failed[0]["message"])
        self.assertIn("telegram is down", deliveries()[0][2])
        r = await self.tick(T(2026, 11, 22, 16, 0))                            # nothing is retried after giving up
        self.assertEqual((r.sent, r.retrying, r.failed), (0, 0, []))

    async def test_send_that_recovers_is_delivered_not_lost(self):
        service.add_once(U, "pay", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13))
        self.tg.down = True
        await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.tg.down = False
        await self.tick(T(2026, 11, 22, 14, 2))
        self.assertEqual(len(self.tg.mine()), 1)
        self.assertEqual(deliveries()[0][:2], ("sent", 2))

    async def test_after_downtime_recent_fires_are_sent_and_old_ones_skipped(self):
        service.add_weekly(U, "daily", [0, 1, 2, 3, 4, 5, 6], time(9, 0), now=T(2026, 11, 20, 8))
        await self.tick(T(2026, 11, 22, 10, 0))                                # the bot was down for two days
        self.assertEqual(len(self.tg.mine()), 1)                               # only today's 09:00
        self.assertEqual([d[0] for d in deliveries()], ["skipped", "skipped", "sent"])
        self.assertEqual(rule()[0], T(2026, 11, 23, 9, 0))

    async def test_rule_without_next_fire_time_is_scheduled_by_the_engine(self):
        """Rows from the migration, or inserted by the website / n8n, have no next_fire_at."""
        service.add_once(U, "from elsewhere", date(2026, 11, 22), time(9, 0), now=T(2026, 11, 22, 8))
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE reminder_rules SET next_fire_at = NULL WHERE telegram_id = %s", (U,))
        await self.tick(T(2026, 11, 22, 9, 0, 30))
        self.assertEqual(len(self.tg.mine()), 1)

    async def test_a_channel_without_a_sender_is_a_failure_not_a_crash(self):
        service.add_once(U, "wa", date(2026, 11, 22), time(14, 0), channel="whatsapp", now=T(2026, 11, 22, 13),
                         recipient="60123456789")
        r = await self.tick(T(2026, 11, 22, 14, 0, 30))                        # self.senders has no "whatsapp" yet
        self.assertEqual((r.sent, r.retrying), (0, 1))
        self.assertIn("no sender for channel 'whatsapp'", deliveries()[0][2])
        whatsapp_sent = []

        async def whatsapp_sender(recipient, text):
            whatsapp_sent.append(recipient)
        self.senders["whatsapp"] = whatsapp_sender                             # the channel comes online later...
        await self.tick(T(2026, 11, 22, 14, 3))
        self.assertEqual(whatsapp_sent, ["60123456789"])                       # ...and the waiting message goes out
        self.assertEqual(self.tg.mine(), [])                                   # and never on Telegram

    async def test_a_whatsapp_reminder_goes_to_its_own_recipient_not_their_telegram_id(self):
        service.add_once(U, "wa", date(2026, 11, 22), time(14, 0), channel="whatsapp", now=T(2026, 11, 22, 13),
                         recipient="60123456789", recipient_label="Mom (+60123456789)")
        service.add_once(U, "tg", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13))
        sent = []

        async def whatsapp_sender(recipient, text):
            sent.append((recipient, text))
        self.senders["whatsapp"] = whatsapp_sender
        await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual([r for r, _ in sent], ["60123456789"])
        self.assertIn("wa", sent[0][1])
        self.assertEqual(len(self.tg.mine()), 1)                               # the other reminder stayed on Telegram
        self.assertIn("tg", self.tg.mine()[0])

    async def test_a_confirmed_reminder_keeps_its_recipient_whatever_happens_to_contacts_or_the_old_number(self):
        service.add_once(U, "wa", date(2026, 11, 22), time(14, 0), channel="whatsapp", now=T(2026, 11, 22, 13),
                         recipient="60111111111")
        contacts.add(U, "Mom", "60111111111")
        contacts.remove(U, "Mom")                                              # deleted after the reminder was saved
        contacts.add(U, "Mom", "60222222222")                                  # and the name now points elsewhere
        sent = []

        async def whatsapp_sender(recipient, text):
            sent.append(recipient)
        self.senders["whatsapp"] = whatsapp_sender
        await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual(sent, ["60111111111"])                                # what the user saw when pressing Save

    async def test_a_reminder_can_be_sent_to_a_group(self):
        group = "120363012345678901@g.us"
        service.add_weekly(U, "stand-up", [6], time(9, 0), channel="whatsapp", now=T(2026, 11, 21, 13),
                           recipient=group, recipient_label="Team (group)")
        sent = []

        async def whatsapp_sender(recipient, text):
            sent.append(recipient)
        self.senders["whatsapp"] = whatsapp_sender
        await self.tick(T(2026, 11, 22, 9, 0, 30))                             # 2026-11-22 is a Sunday
        self.assertEqual(sent, [group])
        [rule] = service.list_for(U)
        self.assertEqual((rule["recipient"], rule["recipient_label"]), (group, "Team (group)"))

    def test_a_whatsapp_reminder_cannot_be_created_without_a_valid_recipient(self):
        for bad in (None, "", "abc", "12345", "+60123456789", "60123456789@c.us", "abc@g.us"):
            with self.assertRaisesRegex(ValueError, "recipient", msg=repr(bad)):
                service.add_once(U, "wa", date(2026, 11, 22), time(14, 0), channel="whatsapp", now=T(2026, 11, 22, 13),
                                 recipient=bad)
        with self.assertRaisesRegex(ValueError, "recipient"):
            service.add_weekly(U, "wa", [0], time(9, 0), channel="whatsapp", now=T(2026, 11, 22, 13))
        self.assertEqual(service.list_for(U), [])

    def test_a_telegram_reminder_never_stores_a_recipient(self):
        service.add_once(U, "tg", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13), recipient="60123456789")
        [rule] = service.list_for(U)
        self.assertEqual((rule["recipient"], rule["recipient_label"]), (None, None))

    async def test_the_hourly_cap_holds_the_rest_back_without_failing_them_and_releases_them_later(self):
        for n in range(3):
            service.add_once(U, f"wa{n}", date(2026, 11, 22), time(14, 0), channel="whatsapp", now=T(2026, 11, 22, 13),
                             recipient="60123456789")
        sent = []

        async def whatsapp_sender(recipient, text):
            sent.append(text)
        self.senders["whatsapp"] = whatsapp_sender
        with patch.dict(engine.HOURLY_CAP, {"whatsapp": 2}):
            r = await self.tick(T(2026, 11, 22, 14, 0, 30))
            self.assertEqual((r.sent, r.deferred, r.retrying, r.failed), (2, 1, 0, []))
            self.assertEqual(sorted(d[:2] for d in deliveries()), [("pending", 0), ("sent", 1), ("sent", 1)])   # no attempt used up
            r = await self.tick(T(2026, 11, 22, 14, 6))                         # later, but still inside the hour
            self.assertEqual((r.sent, r.deferred), (0, 1))
            self.assertEqual(len(sent), 2)
            r = await self.tick(T(2026, 11, 22, 15, 1))                         # the hour has moved on
            self.assertEqual((r.sent, r.deferred), (1, 0))
        self.assertEqual(len(sent), 3)
        self.assertEqual(sorted(d[:2] for d in deliveries()), [("sent", 1)] * 3)

    async def test_the_cap_is_per_channel_and_the_default_is_30_for_whatsapp(self):
        self.assertEqual(engine.HOURLY_CAP, {"whatsapp": 30})
        service.add_once(U, "wa", date(2026, 11, 22), time(14, 0), channel="whatsapp", now=T(2026, 11, 22, 13),
                         recipient="60123456789")
        for n in range(3):
            service.add_once(U, f"tg{n}", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13))
        self.senders["whatsapp"] = FakeTelegram()
        with patch.dict(engine.HOURLY_CAP, {"whatsapp": 0}):                    # nothing may go out on WhatsApp...
            r = await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual((r.sent, r.deferred), (3, 1))                          # ...but Telegram is not affected
        self.assertEqual(len(self.tg.mine()), 3)

    async def test_a_failure_does_not_count_towards_the_cap(self):
        for n in range(2):
            service.add_once(U, f"wa{n}", date(2026, 11, 22), time(14, 0), channel="whatsapp", now=T(2026, 11, 22, 13),
                             recipient="60123456789")
        wa = FakeTelegram()
        wa.down = True
        self.senders["whatsapp"] = wa
        with patch.dict(engine.HOURLY_CAP, {"whatsapp": 1}):
            r = await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual((r.sent, r.retrying, r.deferred), (0, 2, 0))           # both were tried: nothing had gone out yet

    async def test_a_rule_edited_after_scheduling_is_rescheduled(self):
        service.add_once(U, "moved", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13))
        with db_cursor(commit=True) as cur:                                    # e.g. changed in the website
            cur.execute("UPDATE reminder_rules SET time_of_day = '16:00' WHERE telegram_id = %s", (U,))
        await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual(self.tg.mine(), [])                                   # the old time no longer fires
        self.assertEqual(rule()[0], T(2026, 11, 22, 16, 0))
        await self.tick(T(2026, 11, 22, 16, 0, 30))
        self.assertEqual(len(self.tg.mine()), 1)

    async def test_disabled_rule_does_not_fire(self):
        service.add_once(U, "paused", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13))
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE reminder_rules SET enabled = false WHERE telegram_id = %s", (U,))
        await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual((self.tg.mine(), deliveries()), ([], []))

    async def test_deleting_a_reminder_removes_its_waiting_deliveries(self):
        service.add_weekly(U, "gone", [0, 1, 2, 3, 4, 5, 6], time(14, 0), now=T(2026, 11, 22, 13))   # a weekly one never "finishes"
        self.tg.down = True
        await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual(len(deliveries()), 1)
        self.assertIsNotNone(service.delete(U, 1))
        self.assertEqual(deliveries(), [])

    async def test_a_finished_one_off_is_hidden_but_its_failing_delivery_keeps_retrying(self):
        service.add_once(U, "last", date(2026, 11, 22), time(14, 0), now=T(2026, 11, 22, 13))
        self.tg.down = True
        await self.tick(T(2026, 11, 22, 14, 0, 30))
        self.assertEqual(service.list_for(U), [])                                # nothing left to schedule: not listed
        self.tg.down = False
        await self.tick(T(2026, 11, 22, 14, 3))
        self.assertEqual(len(self.tg.mine()), 1)                                 # ...but the waiting message still goes out


if __name__ == "__main__":
    unittest.main()
