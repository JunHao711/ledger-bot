"""The website's reminder and contact pages: making, listing and deleting reminders (one-off, weekly, WhatsApp, opening
words), the admin-only WhatsApp rule, and the contact book. WhatsApp is a patch; the database is the local test one."""
import re
import unittest
from datetime import datetime, time, timedelta
from unittest.mock import patch

from core import contacts, whatsapp
from core.database import db_cursor
from core.reminders import engine, service
from core.reminders.schedule import MYT
from tests.web_helpers import ADMIN, OTHER, USER, WebCase

MOM, ME = "60123456789", "60111111111"
GROUP = "120363012345678901@g.us"


def future(days=3):
    return (datetime.now(MYT) + timedelta(days=days)).date().isoformat()


def mine(telegram_id, kind=None):
    return [r for r in service.list_for(telegram_id) if r["kind"] != "lunar" and (kind is None or r["kind"] == kind)]


class Base(WebCase):
    def setUp(self):
        super().setUp()
        for name, value in (("configured", True), ("status", {"state": "WORKING", "number": "60198765432", "name": None}),
                            ("check_number", True), ("list_groups", [{"id": GROUP, "name": "Family chat", "members": 5}])):
            patcher = patch.object(whatsapp, name, return_value=value)
            self.addCleanup(patcher.stop)
            setattr(self, name, patcher.start())


class OneOff(Base):
    def test_a_one_off_reminder_is_made_with_its_leads_and_the_default_opening(self):
        response = self.user.post("/reminders/new", {"kind": "once", "message": "pay  rent", "when_date": future(),
                                                      "when_time": "08:30", "lead": ["0", "3"], "prefix_mode": "default"})
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/reminders?msg=created"))
        [rule] = mine(USER)
        self.assertEqual((rule["message"], rule["channel"], rule["time_of_day"], rule["lead_days"], rule["prefix"]),
                         ("pay  rent", "telegram", time(8, 30), [0, 3], None))       # typed spaces are kept, default words = NULL
        self.assertIn("pay  rent", self.user.get("/reminders").text)

    def test_the_three_choices_of_opening_words(self):
        for mode, text, expected in (("default", "", None), ("none", "ignored", ""), ("custom", "  🎂 Cake:  ", "🎂 Cake:")):
            self.user.post("/reminders/new", {"kind": "once", "message": f"m-{mode}", "when_date": future(),
                                               "when_time": "09:00", "prefix_mode": mode, "prefix_text": text})
        self.assertEqual({r["message"]: r["prefix"] for r in mine(USER)}, {"m-default": None, "m-none": "", "m-custom": "🎂 Cake:"})
        page = self.user.get("/reminders").text
        self.assertIn("no opening words", page)
        self.assertIn("🎂 Cake:", page)

    def test_every_mistake_is_explained_keeps_what_was_typed_and_saves_nothing(self):
        good = {"kind": "once", "message": "x", "when_date": future(), "when_time": "09:00"}
        yesterday = (datetime.now(MYT) - timedelta(days=2)).date().isoformat()
        for change, words in (({"message": "  "}, "What should the reminder say"), ({"message": "x" * 3001}, "At most 3000"),
                              ({"when_time": "25:99"}, "Choose a time"),
                              ({"when_date": ""}, "Choose a date"), ({"when_date": "2026-02-30"}, "Choose a date"),
                              ({"when_date": yesterday}, "already passed"),
                              ({"prefix_mode": "custom", "prefix_text": " "}, "opening words"),
                              ({"prefix_mode": "custom", "prefix_text": "x" * 41}, "at most 40")):
            response = self.user.post("/reminders/new", {**good, **change})
            self.assertEqual(response.status_code, 400, change)
            self.assertIn(words, response.text, change)
        response = self.user.post("/reminders/new", {**good, "message": "keep me", "when_date": ""})
        self.assertIn(">keep me</textarea>", response.text)
        self.assertEqual(mine(USER), [])

    def test_unknown_leads_are_ignored_and_none_means_the_same_day(self):
        self.user.post("/reminders/new", {"kind": "once", "message": "x", "when_date": future(), "when_time": "09:00",
                                           "lead": ["99", "abc"]})
        self.assertEqual(mine(USER)[0]["lead_days"], [0])


class Layout(Base):
    LAYOUT = "Shopping list:\n\t- milk  (2)\n\t- eggs\n\nThanks!"

    def test_line_breaks_tabs_and_spaces_are_saved_exactly_as_typed(self):
        typed = "\r\n" + self.LAYOUT.replace("\n", "\r\n") + "  \r\n"          # a browser sends CRLF line breaks and may add blanks at the ends
        response = self.user.post("/reminders/new", {"kind": "once", "message": typed, "when_date": future(), "when_time": "09:00"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(mine(USER)[0]["message"], self.LAYOUT)               # only the ends are trimmed; the inside is untouched

    def test_the_message_that_is_sent_has_the_same_layout(self):
        from core.reminders.schedule import Fire, render
        from datetime import date as d
        rule = {"kind": "weekly", "message": self.LAYOUT, "prefix": ""}
        self.assertEqual(render(rule, Fire(None, d(2026, 1, 1))), self.LAYOUT)

    def test_the_form_has_a_multi_line_box_that_takes_the_tab_key(self):
        html = self.user.get("/reminders/new").text
        self.assertIn("<textarea", html)
        self.assertIn("data-tabs", html)
        self.assertIn("Tab", html)

    def test_the_list_shows_every_line(self):
        self.user.post("/reminders/new", {"kind": "once", "message": self.LAYOUT, "when_date": future(), "when_time": "09:00"})
        page = self.user.get("/reminders").text
        self.assertIn("whitespace-pre-wrap", page)
        self.assertIn("milk  (2)", page)


class Weekly(Base):
    def test_a_weekly_reminder_and_the_mistakes(self):
        response = self.user.post("/reminders/new", {"kind": "weekly", "message": "gym", "when_time": "07:00", "days": ["0", "2", "9"]})
        self.assertEqual(response.headers["location"], "/reminders?msg=created")
        [rule] = mine(USER, "weekly")
        self.assertEqual((rule["weekdays"], rule["time_of_day"]), ([0, 2], time(7, 0)))        # "9" is not a day: ignored
        self.assertIn("Choose at least one day", self.user.post("/reminders/new", {"kind": "weekly", "message": "y", "when_time": "07:00"}).text)
        response = self.user.post("/reminders/new", {"kind": "weekly", "message": "GYM", "when_time": "08:00", "days": ["1"]})
        self.assertEqual(response.status_code, 400)
        self.assertIn("already exists", response.text)
        self.assertEqual(len(mine(USER)), 1)

    def test_the_form_pages(self):
        once = self.user.get("/reminders/new?kind=once").text
        self.assertIn('name="when_date"', once)
        self.assertIn('name="lead" value="0" checked', once)
        weekly = self.user.get("/reminders/new?kind=weekly").text
        self.assertIn('name="days"', weekly)
        self.assertNotIn('name="when_date"', weekly)
        self.assertIn('name="when_date"', self.user.get("/reminders/new?kind=banana").text)     # unknown kind = one-off
        for page in (once, weekly):
            self.assertIn('value="telegram"', page)                                            # "Send to": Telegram for everybody...
            self.assertNotIn('value="wa:', page)                                               # ...WhatsApp only for the admin
            self.assertNotIn('value="number"', page)
            self.assertIn("admin only for now", page)                                          # and the page says why
        admin = self.admin.get("/reminders/new").text
        for choice in ('value="telegram"', 'value="wa:"', 'value="number"'):
            self.assertIn(choice, admin)


class WhatsApp(Base):
    def setUp(self):
        super().setUp()
        contacts.add(ADMIN, "Mom", MOM)
        contacts.add(ADMIN, "家人群", GROUP, "group")
        contacts.add(ADMIN, "me", ME)

    def make(self, **fields):
        return self.admin.post("/reminders/new", {"kind": "once", "message": "call", "when_date": future(), "when_time": "09:00",
                                                  "channel": "whatsapp", **fields})

    def test_to_a_contact_a_group_or_myself_with_a_snapshot_of_who(self):
        self.assertEqual(self.make(contact="Mom").status_code, 303)
        self.make(contact="家人群")
        self.make()                                                                          # nobody chosen = me
        got = {r["recipient_label"]: r["recipient"] for r in mine(ADMIN)}
        self.assertEqual(got, {"Mom (+60123456789)": MOM, "家人群 (group)": GROUP, "me (+60111111111)": ME})
        page = self.admin.get("/reminders").text
        self.assertIn("WhatsApp → Mom (+60123456789)", page)
        self.assertIn("WhatsApp → 家人群 (group)", page)

    def test_a_number_typed_in_is_checked_with_whatsapp_and_a_wrong_one_is_refused(self):
        self.assertEqual(self.make(number="+60 17-777 7777").status_code, 303)
        self.check_number.assert_called_once_with("60177777777")
        self.assertEqual(mine(ADMIN)[-1]["recipient"], "60177777777")
        self.check_number.return_value = False
        response = self.make(number="0188888888")
        self.assertEqual(response.status_code, 400)
        self.assertIn("is not on WhatsApp", response.text)
        self.assertEqual(len(mine(ADMIN)), 1)

    def test_an_unknown_contact_and_no_me_contact_are_explained(self):
        self.assertIn("no contact called Dad", self.make(contact="Dad").text)
        contacts.remove(ADMIN, "me")
        self.assertIn("/addcontact me", self.make().text)
        self.assertEqual(mine(ADMIN), [])

    def test_the_first_reminder_to_a_person_warns_once_and_a_group_never(self):
        self.assertEqual(self.make(contact="Mom").headers["location"], "/reminders?msg=created&first=1")
        self.assertIn("first reminder to that number", self.admin.get("/reminders?msg=created&first=1").text)
        self.assertNotIn("first reminder to that number", self.admin.get("/reminders?msg=created").text)
        self.assertEqual(self.make(contact="Mom").headers["location"], "/reminders?msg=created")       # second time: no warning
        self.assertEqual(self.make(contact="家人群").headers["location"], "/reminders?msg=created")

    def test_an_ordinary_user_cannot_use_whatsapp_by_any_route(self):
        response = self.user.post("/reminders/new", {"kind": "once", "message": "x", "when_date": future(), "when_time": "09:00",
                                                      "channel": "whatsapp", "number": "0177777777"})
        self.assertEqual(response.status_code, 403)
        self.check_number.assert_not_called()
        self.assertEqual(mine(USER), [])

    def test_opening_words_on_whatsapp_and_the_weekly_duplicate_is_per_recipient(self):
        self.make(contact="Mom", prefix_mode="none")
        self.assertEqual(mine(ADMIN)[0]["prefix"], "")
        for who in ("Mom", "家人群"):
            self.assertEqual(self.admin.post("/reminders/new", {"kind": "weekly", "message": "gym", "when_time": "07:00", "days": ["0"],
                                                                 "channel": "whatsapp", "contact": who}).status_code, 303)
        self.assertEqual(self.admin.post("/reminders/new", {"kind": "weekly", "message": "gym", "when_time": "08:00", "days": ["1"],
                                                             "channel": "whatsapp", "contact": "Mom"}).status_code, 400)


class DeleteAndHistory(Base):
    def test_delete_needs_the_secret_and_only_removes_your_own(self):
        service.add_once(USER, "mine", datetime.now(MYT).date() + timedelta(days=5), time(9, 0))
        service.add_once(OTHER, "theirs", datetime.now(MYT).date() + timedelta(days=5), time(9, 0))
        mine_id, theirs_id = str(mine(USER)[0]["id"]), str(mine(OTHER)[0]["id"])
        self.assertEqual(self.user.client.post(f"/reminders/{mine_id}/delete").status_code, 403)     # no secret
        self.assertEqual(len(mine(USER)), 1)
        self.assertEqual(self.user.post(f"/reminders/{theirs_id}/delete").status_code, 404)           # not yours
        self.assertEqual(len(mine(OTHER)), 1)
        self.assertEqual(self.user.post("/reminders/not-a-uuid/delete").status_code, 404)
        self.assertEqual(self.user.post(f"/reminders/{mine_id}/delete").headers["location"], "/reminders?msg=deleted")
        self.assertEqual(mine(USER), [])
        self.assertEqual(self.user.post(f"/reminders/{mine_id}/delete").status_code, 404)             # already gone

    def test_what_the_reminder_says_is_escaped(self):
        service.add_once(USER, "<script>alert(1)</script>", datetime.now(MYT).date() + timedelta(days=5), time(9, 0))
        page = self.user.get("/reminders").text
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)

    def test_the_latest_sends_show_what_happened(self):
        import asyncio
        from datetime import date
        from core.reminders.schedule import MYT as tz

        async def ok(recipient, text):
            return None

        async def down(recipient, text):
            raise RuntimeError("telegram is down")
        day = date(2026, 11, 22)
        service.add_once(USER, "sent one", day, time(14, 0), now=datetime(2026, 11, 22, 13, tzinfo=tz))
        service.add_once(USER, "stuck one", day, time(14, 0), now=datetime(2026, 11, 22, 13, tzinfo=tz))
        asyncio.run(engine.run_tick(datetime(2026, 11, 22, 14, 0, 30, tzinfo=tz), {"telegram": down}))      # both fail once
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE deliveries SET next_attempt_at = now() WHERE status = 'pending'")
        service.add_once(USER, "third", day, time(15, 0), now=datetime(2026, 11, 22, 13, tzinfo=tz))
        asyncio.run(engine.run_tick(datetime.now(tz) + timedelta(days=1), {"telegram": ok}))
        page = self.user.get("/reminders").text
        self.assertIn("pill-ok", page)
        self.assertIn("已发送", page)
        self.assertIn("sent one", page)
        self.assertIn("third", page)

    def test_a_failed_send_is_visible_with_its_reason(self):
        import asyncio
        from datetime import date
        from core.reminders.schedule import MYT as tz

        async def down(recipient, text):
            raise RuntimeError("telegram is down")
        service.add_once(USER, "stuck", date(2026, 11, 22), time(14, 0), now=datetime(2026, 11, 22, 13, tzinfo=tz))
        asyncio.run(engine.run_tick(datetime(2026, 11, 22, 14, 0, 30, tzinfo=tz), {"telegram": down}))
        page = self.user.get("/reminders").text
        self.assertIn("等待中", page)
        self.assertIn("(1x)", page)
        self.assertIn("telegram is down", page)

    def test_somebody_elses_reminders_and_history_never_show(self):
        service.add_once(OTHER, "secret plan", datetime.now(MYT).date() + timedelta(days=5), time(9, 0))
        self.assertNotIn("secret plan", self.user.get("/reminders").text)


class Contacts(Base):
    def test_only_the_admin_gets_in_and_nothing_can_be_changed_by_others(self):
        for method, path in (("get", "/contacts"), ("get", "/contacts/groups"), ("post", "/contacts"), ("post", "/contacts/groups"),
                             ("post", "/contacts/delete")):
            response = getattr(self.user, method)(path) if method == "get" else self.user.post(path, {"name": "x", "number": "0123456789"})
            self.assertEqual(response.status_code, 403, path)
        self.assertEqual(contacts.list_for(USER), [])

    def test_the_list_shows_people_groups_and_the_reminders_still_waiting(self):
        self.assertIn("No contacts yet", self.admin.get("/contacts").text)
        contacts.add(ADMIN, "Mom", MOM)
        contacts.add(ADMIN, "家人群", GROUP, "group")
        service.add_once(ADMIN, "x", datetime.now(MYT).date() + timedelta(days=5), time(9, 0), channel="whatsapp", recipient=MOM)
        page = self.admin.get("/contacts").text
        self.assertIn("Mom", page)
        self.assertIn("+60123456789", page)
        self.assertIn("家人群", page)
        self.assertNotIn(GROUP, page)                                                         # an id means nothing to a person
        self.assertIn("saved reminder(s)", page)

    def test_adding_a_person_checks_it_and_sends_nothing(self):
        with patch.object(whatsapp, "send_text") as send:
            response = self.admin.post("/contacts", {"name": "Mom", "number": "+60 12-345 6789"})
        self.assertEqual(response.headers["location"], "/contacts?msg=added")
        send.assert_not_called()
        self.assertEqual(contacts.find(ADMIN, "mom")["target"], MOM)
        self.assertIn("Nothing was sent", self.admin.get("/contacts?msg=added").text)

    def test_adding_mistakes_are_explained_and_typing_is_kept(self):
        self.check_number.return_value = False
        for fields, words in (({"name": "Mom", "number": "0123456789"}, "is not on WhatsApp"),
                              ({"name": "two words", "number": "0123456789"}, "one word"),
                              ({"name": "Mom", "number": "abc"}, "country code")):
            response = self.admin.post("/contacts", fields)
            self.assertEqual(response.status_code, 400, fields)
            self.assertIn(words, response.text)
            self.assertIn(f'value="{fields["name"]}"', response.text)
        self.assertEqual(contacts.list_for(ADMIN), [])
        self.check_number.return_value = True
        self.admin.post("/contacts", {"name": "Mom", "number": "0123456789"})
        self.assertIn("already have", self.admin.post("/contacts", {"name": "mom", "number": "0123456780"}).text)

    def test_groups_are_listed_and_saved_but_an_invented_id_is_refused(self):
        page = self.admin.get("/contacts/groups").text
        self.assertIn("Family chat", page)
        self.assertIn("members", page)
        response = self.admin.post("/contacts/groups", {"group_id": GROUP, "name": "家人群"})
        self.assertEqual(response.headers["location"], "/contacts?msg=group_added")
        self.assertEqual(contacts.find(ADMIN, "家人群")["target"], GROUP)
        self.assertIn("Saved as", self.admin.get("/contacts/groups").text)
        response = self.admin.post("/contacts/groups", {"group_id": "120363999999999999@g.us", "name": "Invented"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("not in that group", response.text)
        self.assertIsNone(contacts.find(ADMIN, "Invented"))

    def test_groups_page_when_whatsapp_is_down_or_empty(self):
        self.list_groups.side_effect = whatsapp.WhatsAppError("not connected")
        self.assertIn("not connected", self.admin.get("/contacts/groups").text)
        self.list_groups.side_effect = None
        self.list_groups.return_value = []
        self.assertIn("not in any group yet", self.admin.get("/contacts/groups").text)

    def test_delete_keeps_the_reminders_that_already_have_the_number(self):
        contacts.add(ADMIN, "Mom", MOM)
        service.add_once(ADMIN, "x", datetime.now(MYT).date() + timedelta(days=5), time(9, 0), channel="whatsapp", recipient=MOM)
        self.assertEqual(self.admin.client.post("/contacts/delete", data={"name": "Mom"}).status_code, 403)    # needs the secret
        self.assertIsNotNone(contacts.find(ADMIN, "Mom"))
        self.assertEqual(self.admin.post("/contacts/delete", {"name": "mom"}).headers["location"], "/contacts?msg=deleted")
        self.assertIsNone(contacts.find(ADMIN, "Mom"))
        self.assertEqual(mine(ADMIN)[0]["recipient"], MOM)
        self.assertEqual(self.admin.post("/contacts/delete", {"name": "Mom"}).status_code, 404)

    def test_names_with_html_are_escaped(self):
        contacts.add(ADMIN, "<b>x</b>", MOM)
        page = self.admin.get("/contacts").text
        self.assertNotIn("<b>x</b>", page)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)


class Lunar(Base):
    GOOD = {"kind": "lunar", "message": "拜拜", "when_time": "09:00", "lunar": ["1", "15"], "lead": ["0"], "lead_custom": "2"}

    def own(self):
        return [r for r in service.list_for(ADMIN) if r["kind"] == "lunar" and r["message"] == "拜拜"]

    def test_a_lunar_reminder_for_a_group_is_made_from_the_website(self):
        contacts.add(ADMIN, "Family", GROUP, "group")
        self.assertIn('name="lunar"', self.admin.get("/reminders/new?kind=lunar").text)
        response = self.admin.post("/reminders/new", {**self.GOOD, "target": "wa:Family"})
        self.assertEqual(response.status_code, 303)
        [rule] = self.own()
        self.assertEqual((rule["lunar_days"], rule["lead_days"], rule["channel"], rule["recipient"]),
                         ([1, 15], [0, 2], "whatsapp", GROUP))

    def test_mistakes_save_nothing(self):
        for change, words in (({"lunar": ["99"]}, "at least one lunar day"), ({"lead_custom": "30"}, "0 to 29")):
            response = self.admin.post("/reminders/new", {**self.GOOD, **change})
            self.assertEqual(response.status_code, 400, change)
            self.assertIn(words, response.text, change)
        self.admin.post("/reminders/new", self.GOOD)
        self.assertIn("already exists", self.admin.post("/reminders/new", self.GOOD).text)
        self.assertEqual(len(self.own()), 1)

    def test_two_lunar_days_due_at_the_same_moment_are_both_named(self):
        from core.reminders.schedule import next_fire, render
        rule = {"kind": "lunar", "lunar_days": [1, 3], "lead_days": [0, 2], "time_of_day": time(9, 0),
                "message": "拜拜", "prefix": None}
        fire = next_fire(rule, datetime(2026, 12, 12, tzinfo=MYT))
        while not fire.also:
            fire = next_fire(rule, fire.at)
        text = render(rule, fire)
        self.assertIn("农历初一", text)
        self.assertIn("农历初三", text)


if __name__ == "__main__":
    unittest.main()
