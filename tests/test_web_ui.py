"""The look of the website: bilingual text, icons, the quick-add dialog, the theme and language switches, the compiled CSS,
and a smoke test that every page draws for both kinds of person. Behaviour of the pages is in the other test_web_* files."""
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from core import whatsapp
from tests.web_helpers import WebCase
from web import deps, routes_home

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "templates"


class Language(unittest.TestCase):
    def test_a_text_in_both_languages_is_two_spans_that_the_browser_shows_or_hides(self):
        self.assertEqual(str(deps.t("Home", "首页")), '<span class="en">Home</span><span class="zh">首页</span>')

    def test_text_is_escaped(self):
        self.assertIn("&lt;b&gt;", str(deps.t("<b>x</b>", "y")))
        self.assertNotIn("<b>", str(deps.bi("<b>bold</b>")))

    def test_a_bilingual_message_is_split_into_its_languages(self):
        two_lines = str(deps.bi("A name is one word.\n名字要一个词。"))
        self.assertEqual(two_lines, '<span class="en">A name is one word.</span><span class="zh">名字要一个词。</span>')
        slash = str(deps.bi("No contact called Dad. / 没有叫 Dad 的联系人。"))
        self.assertIn('<span class="en">No contact called Dad.</span>', slash)
        self.assertIn('<span class="zh">没有叫 Dad 的联系人。</span>', slash)

    def test_a_chinese_name_inside_an_english_sentence_stays_english(self):
        shown = str(deps.bi("There is no contact called 家人群. Save one first.\n没有叫 家人群 的联系人。"))
        self.assertIn('<span class="en">There is no contact called 家人群. Save one first.</span>', shown)

    def test_english_only_and_chinese_only_messages_do_not_vanish_in_either_language(self):
        self.assertEqual(str(deps.bi("Plain English")), "Plain English")
        chinese = str(deps.bi("只有中文"))
        self.assertIn('<span class="en">只有中文</span>', chinese)
        self.assertIn('<span class="zh">只有中文</span>', chinese)
        self.assertEqual(str(deps.bi(None)), "")


class Icons(unittest.TestCase):
    def test_an_icon_is_inline_svg_that_takes_the_text_colour(self):
        svg = str(deps.icon("house", "w-4 h-4"))
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn('stroke="currentColor"', svg)
        self.assertIn("w-4 h-4", svg)
        self.assertIn('aria-hidden="true"', svg)

    def test_every_icon_a_template_asks_for_exists(self):
        wanted = set()
        for path in TEMPLATES.glob("*.html"):
            text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"), flags=re.S)       # not the comments
            for start in (m.end() for m in re.finditer(r"icon\(", text)):
                depth, end = 1, start
                while depth and end < len(text):                              # the whole call, including nested brackets
                    depth += {"(": 1, ")": -1}.get(text[end], 0)
                    end += 1
                call = text[start:end - 1]
                first_argument = re.split(r",\s*\"w-", call)[0]               # the second argument is the size
                wanted |= set(re.findall(r'(?<!==\s)"([a-z0-9-]+)"', first_argument))
        self.assertGreater(len(wanted), 15)
        self.assertEqual(sorted(w for w in wanted if w not in deps._ICONS), [])


class Smoke(WebCase):
    def setUp(self):
        super().setUp()
        for name, value in (("configured", True), ("status", {"state": "WORKING", "number": "60100000001", "name": "Lim"}),
                            ("list_groups", [{"id": "120363012345678901@g.us", "name": "Family", "members": 3}])):
            patcher = patch.object(whatsapp, name, return_value=value)
            self.addCleanup(patcher.stop)
            patcher.start()

    ADMIN_PAGES = ["/", "/more", "/expenses", "/expenses?month=2026-07", "/expenses/day/2026-07-12", "/reminders", "/reminders/new",
                   "/reminders/new?kind=weekly", "/recurring", "/contacts", "/contacts/groups", "/whatsapp", "/admin"]

    def test_every_page_draws_for_the_admin(self):
        for path in self.ADMIN_PAGES:
            self.assertEqual(self.admin.get(path).status_code, 200, path)

    def test_every_page_an_ordinary_user_may_see_draws_and_the_others_are_refused(self):
        for path in [p for p in self.ADMIN_PAGES if p not in ("/contacts", "/contacts/groups", "/whatsapp", "/admin")]:
            self.assertEqual(self.user.get(path).status_code, 200, path)
        for path in ("/contacts", "/contacts/groups", "/whatsapp", "/admin"):
            self.assertEqual(self.user.get(path).status_code, 403, path)


class Shell(WebCase):
    def test_the_quick_add_dialog_offers_an_expense_and_a_reminder_on_every_page(self):
        from core.reminders.schedule import MYT
        from datetime import datetime
        today = datetime.now(MYT).date().isoformat()
        for path in ("/", "/expenses", "/reminders", "/more", "/recurring"):
            html = self.user.get(path).text
            self.assertIn('<dialog id="quick-add"', html, path)
            self.assertIn(f'href="/expenses/day/{today}"', html, path)
            self.assertIn('href="/reminders/new"', html, path)
            self.assertIn('data-open="quick-add"', html, path)                 # the red + button (phone) and the New button (desktop)
        self.assertNotIn("quick-add", self.user.client.get("/login").text)       # not on the login page

    def test_theme_and_language_switches_exist_and_apply_before_the_page_is_drawn(self):
        html = self.admin.get("/").text
        for attribute in ('data-theme-set="light"', 'data-theme-set="auto"', 'data-theme-set="dark"',
                          'data-lang-set="en"', 'data-lang-set="zh"', 'data-lang-set="both"'):
            self.assertIn(attribute, html)
        self.assertLess(html.index("/static/theme.js"), html.index("<body"))      # in <head>: no flash of the wrong theme
        self.assertIn('data-lang="en"', html.split("<head>")[0])                  # English is the default
        self.assertEqual(self.admin.get("/static/theme.js").status_code, 200)

    def test_the_navigation_has_no_brand_name(self):
        html = self.admin.get("/").text
        self.assertNotIn("Ledger", html)
        self.assertNotIn("Expense Tracker", html)
        for path in ("/", "/expenses", "/reminders"):
            title = re.search(r"<title>(.*?)</title>", self.admin.get(path).text).group(1)
            self.assertNotIn("Expense Tracker", title)

    def test_the_menu_has_contacts_only_for_people_who_may_use_whatsapp(self):
        self.assertIn('href="/contacts"', self.admin.get("/").text)
        self.assertNotIn('href="/contacts"', self.user.get("/").text)

    def test_every_visible_navigation_label_comes_in_both_languages(self):
        html = self.admin.get("/").text
        for en, zh in (("Home", "首页"), ("Expenses", "账目"), ("Reminders", "提醒"), ("More", "更多")):
            self.assertIn(f'<span class="en">{en}</span><span class="zh">{zh}</span>', html)


class Assets(WebCase):
    def test_the_compiled_stylesheet_has_the_design_system(self):
        css = self.admin.get("/static/tailwind.css")
        self.assertEqual(css.status_code, 200)
        for needle in (".card", ".pill-high", ".chip", ".bottombar", "dialog.sheet", "--canvas", ".dark{", "data-lang=both", "html[data-lang=en] .zh,html[data-lang=zh] .en{display:none}"):
            self.assertIn(needle, css.text, needle)
        self.assertLess(len(css.content), 120_000)                              # a small file: only what the templates use

    def test_the_font_and_icons_are_ours_and_nothing_old_is_left(self):
        font = self.admin.get("/static/fonts/inter-latin-wght-normal.woff2")
        self.assertEqual((font.status_code, font.content[:4]), (200, b"wOF2"))
        self.assertIn("font/woff2", font.headers["content-type"])
        for template in TEMPLATES.glob("*.html"):
            self.assertNotIn("pico", template.read_text(encoding="utf-8").lower(), template.name)
        self.assertEqual(self.admin.get("/static/vendor/pico.min.css").status_code, 404)

    def test_pages_still_use_no_inline_style_script_or_remote_files(self):
        for path in ("/", "/expenses", "/reminders", "/reminders/new", "/more"):
            html = self.admin.get(path).text
            self.assertNotIn(" style=", html, path)
            self.assertNotIn("onclick=", html, path)
            self.assertNotIn("https://", html.replace("http://www.w3.org", ""), path)


class Home(unittest.TestCase):
    def test_the_sparkline_fits_its_box_and_is_empty_when_there_is_nothing_to_draw(self):
        self.assertEqual(routes_home.sparkline([]), "")
        self.assertEqual(routes_home.sparkline([5]), "")
        self.assertEqual(routes_home.sparkline([0, 0, 0]), "")
        points = [tuple(map(float, p.split(","))) for p in routes_home.sparkline([0, 10, 5, 2]).split()]
        self.assertEqual(len(points), 4)
        self.assertEqual((points[0][0], points[-1][0]), (0.0, 300.0))
        self.assertTrue(all(0 <= y <= 56 for _, y in points))
        self.assertEqual(min(points, key=lambda p: p[1])[0], 100.0)             # the biggest day is the highest point

    def test_the_greeting_follows_the_hour(self):
        self.assertIn("Good morning", str(routes_home._greeting(8)))
        self.assertIn("Good afternoon", str(routes_home._greeting(14)))
        self.assertIn("Good evening", str(routes_home._greeting(21)))


if __name__ == "__main__":
    unittest.main()
