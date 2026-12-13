"""Numbers and the calendar page, against the same stand-in Instagram and Google servers the posting tests use.

    python3 -m unittest discover -s tests        (from the publisher folder; standard library only)
"""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import publish  # noqa: E402
import report  # noqa: E402
import youtube  # noqa: E402
from test_publish import NOW, TOKENS, read, write  # noqa: E402
from test_youtube import CLIENT_ID, CLIENT_SECRET, REFRESH, WithGoogle  # noqa: E402

VOID = {"meta", "link", "br", "img", "input", "hr", "path", "circle"}


class Balance(HTMLParser):
    """Every tag that opens closes, in order. A page that fails this can lose half its table in a browser."""

    def __init__(self):
        super().__init__()
        self.open, self.wrong, self.seen = [], [], []

    def handle_starttag(self, tag, attrs):
        self.seen.append((tag, dict(attrs)))
        if tag not in VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):             # <path .../> opens and closes itself
        self.seen.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        if not self.open or self.open.pop() != tag:
            self.wrong.append(tag)


def parsed(page):
    b = Balance()
    b.feed(page)
    return b


class Out(WithGoogle):
    """Two films out on both platforms, with numbers on each."""

    def setUp(self):
        super().setUp()
        self.q = self.yq(("sc-1", "small-change", 0.5, True), ("ds-1", "dead-simple", 0.5, True))
        self.run_sweep(self.q)
        self.up_sweep(self.q)
        self.media = {pid: self.ledger["posts"][pid]["media"] for pid in ("sc-1", "ds-1")}
        self.video = {pid: self.ledger["youtube"][pid]["video"] for pid in ("sc-1", "ds-1")}
        self.ig.numbers = {self.media["sc-1"]: {"likes": 40, "comments": 3, "insights": {"views": 1200, "reach": 900, "shares": 5, "saved": 7}},
                           self.media["ds-1"]: {"likes": 9, "comments": 1, "insights": {"views": 300, "reach": 250, "shares": 0, "saved": 2}}}
        self.g.stats = {self.video["sc-1"]: {"viewCount": "5300", "likeCount": "210", "commentCount": "12"},
                        self.video["ds-1"]: {"viewCount": "700", "likeCount": "31", "commentCount": "0"}}
        self.ig.calls.clear()
        self.g.calls.clear()

    def gather(self, when=NOW, old=None, q=None):
        return report.gather(q or self.q, self.ledger, self.env, self.http, self.google, youtube.numbers, when, old, log=self.log.append)


class Numbers(Out):
    def test_it_reads_both_platforms_for_every_film_that_is_out_and_totals_the_day(self):
        stats = self.gather()
        self.assertEqual(stats["posts"]["sc-1"], {"instagram": {"likes": 40, "comments": 3, "views": 1200, "reach": 900, "shares": 5, "saved": 7},
                                                  "youtube": {"views": 5300, "likes": 210, "comments": 12}})
        self.assertEqual(stats["days"], [{"date": "2026-12-08", "instagram": {"views": 1500, "likes": 49, "comments": 4, "posts": 2},
                                          "youtube": {"views": 6000, "likes": 241, "comments": 12, "posts": 2}}])
        self.assertEqual(self.log, self.log[:4])            # the four lines the two sweeps wrote, and no complaint since

    def test_reading_numbers_changes_nothing_on_any_account(self):
        before = json.dumps(self.ledger, sort_keys=True)
        self.gather()
        self.assertEqual(json.dumps(self.ledger, sort_keys=True), before)
        self.assertEqual({m for m, *_ in self.ig.calls}, {"GET"})
        self.assertEqual({(m, p) for m, p, *_ in self.g.calls}, {("POST", "/token"), ("GET", "/youtube/v3/videos")})

    def test_a_token_that_is_not_allowed_insights_still_gets_likes_and_comments_and_is_asked_once(self):
        q = self.yq(("sc-1", "small-change", 0.5, True), ("sc-2", "small-change", 0.4, True), ("ds-1", "dead-simple", 0.5, True))
        self.run_sweep(q)                                   # sc-2 goes out on the second run
        self.ig.insights_ok = False
        self.ig.calls.clear()
        stats = self.gather(q=q)
        self.assertEqual(stats["posts"]["sc-1"]["instagram"], {"likes": 40, "comments": 3})
        self.assertIn("instagram", stats["posts"]["sc-2"])
        asked = [p for m, p, params, auth in self.ig.calls if p.endswith("/insights") and auth == "Bearer " + TOKENS["small-change"]]
        self.assertEqual(len(asked), 1)
        self.assertEqual(stats["days"][-1]["instagram"]["views"], 0)

    def test_a_read_that_fails_keeps_the_last_numbers_and_the_same_day_is_one_row(self):
        first = self.gather()
        self.ig.expired.add(TOKENS["small-change"])
        self.g.revoked.add(REFRESH["small-change"])
        self.ig.numbers[self.media["ds-1"]]["likes"] = 15
        second = self.gather(NOW + dt.timedelta(hours=1), first)
        self.assertEqual(second["posts"]["sc-1"], first["posts"]["sc-1"])
        self.assertEqual(second["posts"]["ds-1"]["instagram"]["likes"], 15)
        self.assertEqual([d["date"] for d in second["days"]], ["2026-12-08"])
        self.assertEqual(second["days"][0]["instagram"]["likes"], 55)
        third = self.gather(NOW + dt.timedelta(days=1), second)
        self.assertEqual([d["date"] for d in third["days"]], ["2026-12-08", "2026-12-09"])
        self.assertNotIn("SECRET", "\n".join(self.log) + json.dumps(third))
        self.assertIn("INSTAGRAM NUMBERS small-change", "\n".join(self.log))
        self.assertIn("YOUTUBE NUMBERS small-change", "\n".join(self.log))

    def test_only_the_last_120_days_are_kept(self):
        old = {"posts": {}, "days": [{"date": (dt.date(2026, 1, 1) + dt.timedelta(days=k)).isoformat(), "instagram": {}, "youtube": {}} for k in range(130)]}
        days = self.gather(old=old)["days"]
        self.assertEqual((len(days), days[-1]["date"], days[0]["date"]), (120, "2026-12-08", "2026-01-12"))

    def test_with_youtube_off_only_instagram_is_read(self):
        self.q["youtube"]["enabled"] = False
        stats = self.gather()
        self.assertEqual(self.g.calls, [])
        self.assertEqual(stats["days"][0]["youtube"], {"views": 0, "likes": 0, "comments": 0, "posts": 0})


class ThePage(Out):
    def week(self):
        """Small Change has a film a day around today in every state; Dead Simple has the one that is out."""
        q = self.yq(("sc-1", "small-change", 0.5, True), ("ds-1", "dead-simple", 0.5, True), ("sc-held", "small-change", 24.5, True),
                    ("sc-missed", "small-change", 48.5, True), ("sc-go", "small-change", -23.5, True), ("sc-ask", "small-change", -47.5, False),
                    ("sc-work", "small-change", -71.5, True), ("ds-ask", "dead-simple", -23.5, False), since="2026-12-08")
        self.ledger["posts"].update({"sc-held": {"state": "held", "brand": "small-change"}, "sc-missed": {"state": "missed", "brand": "small-change"},
                                     "sc-work": {"state": "processing", "brand": "small-change", "container": "C9"}})
        return q

    def page(self, q=None, stats=None, when=NOW):
        return report.calendar(q or self.week(), self.ledger, stats, when)

    def cell(self, page, show, column):
        """The chips in one cell: the row of `show`, day column counted from 0."""
        row = page.split("<tr><td><b>%s</b>" % show, 1)[1].split("</tr>", 1)[0]
        return row.split("<td class=\"day")[column + 1]

    def test_it_is_one_whole_document_with_every_show_and_fourteen_days(self):
        page = self.page()
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        doc = parsed(page)
        self.assertEqual((doc.wrong, doc.open), ([], []))
        self.assertEqual(sum(1 for tag, a in doc.seen if tag == "th" and "day" in a.get("class", "")), 14)
        self.assertEqual(sum(1 for tag, a in doc.seen if tag == "th" and a.get("class") == "day today"), 1)
        for words in ("Small Change", "Dead Simple", "Today<b>8 Dec</b>", "Sat<b>5 Dec</b>", "Fri<b>18 Dec</b>", "5:00 PM", "<title>Toybox posting calendar</title>"):
            self.assertIn(words, page)

    def test_a_film_that_is_out_links_to_its_reel_and_its_short(self):
        page = self.page()
        today = self.cell(page, "Small Change", 3)
        self.assertIn('<a class="chip out" href="%s"' % self.ledger["posts"]["sc-1"]["link"], today)
        self.assertIn('<a class="chip out" href="https://www.youtube.com/shorts/%s"' % self.video["sc-1"], today)
        self.assertIn("Title of sc-1", today)

    def test_every_state_has_its_own_mark_in_its_own_day(self):
        page = self.page()
        marks = [self.cell(page, "Small Change", k) for k in range(14)]
        self.assertIn('class="none"', marks[0])                                     # three days ago: no film
        self.assertIn('chip stop" title="Instagram: needs you', marks[1])           # two days ago: missed
        self.assertIn('chip stop" title="Instagram: needs you', marks[2])           # yesterday: held
        self.assertIn(">IG !<", marks[2])
        self.assertIn('chip go" title="Instagram: queued', marks[4])                # tomorrow: approved
        self.assertIn('chip ask" title="Instagram: waiting for your yes', marks[5])
        self.assertIn('chip work" title="Instagram: working on it', marks[6])
        self.assertIn(">IG ...<", marks[6])
        self.assertIn('chip ask" title="YouTube: waiting for your yes', marks[5])
        self.assertIn('chip go" title="YouTube: queued', marks[4])

    def test_youtube_is_by_hand_while_it_is_off_and_for_films_dated_before_the_switch(self):
        q = self.week()
        before = self.cell(self.page(q), "Small Change", 1)                         # 6 Dec, before since 8 Dec
        self.assertIn('chip hand" title="YouTube: by hand in YouTube Studio', before)
        q["youtube"]["enabled"] = False
        tomorrow = self.cell(self.page(q), "Small Change", 4)
        self.assertIn('chip hand" title="YouTube: by hand in YouTube Studio', tomorrow)
        self.assertIn('chip go" title="Instagram: queued', tomorrow)

    def test_what_needs_a_person_is_listed_in_plain_words(self):
        self.ledger["accounts"]["dead-simple"] = {"state": "token"}
        self.ledger["channels"]["small-change"] = {"state": "token"}
        self.ledger["youtube_lock"] = {"at": "2026-12-08T22:30:00+00:00", "video": "V1"}
        page = self.page()
        todo = page.split('<section class="todo">', 1)[1].split("</section>", 1)[0]
        for line in ("YouTube uploads are off. An upload came back locked private on 2026-12-08", "Dead Simple: the Instagram token needs replacing.",
                     "Small Change: the YouTube channel needs connecting again.", "Small Change, 7 Dec on Instagram: failed twice and is held.",
                     "Small Change, 6 Dec on Instagram: missed its slot and was not posted.", "2 films in the next 7 days are waiting for your yes."):
            self.assertIn("<li>" + line, todo)
        self.assertEqual(todo.count("<li>"), 6)
        self.assertIn('<div class="tile stop"><b>2</b>', page)
        self.assertIn('<div class="tile ask"><b>2</b>', page)

    def test_when_nothing_needs_a_person_it_says_so(self):
        page = self.page(self.q)
        self.assertIn('<section class="todo clear">', page)
        self.assertIn("Nothing.", page)
        self.assertIn('<div class="tile out"><b>2</b><span>posted on Instagram</span>', page)
        self.assertIn('<div class="tile out"><b>2</b><span>posted on YouTube</span>', page)

    def test_a_title_cannot_break_the_page(self):
        q = self.week()
        next(p for p in q["posts"] if p["id"] == "sc-go")["youtube"]["title"] = 'A "quoted" <script>alert(1)</script> & more'
        page = self.page(q)
        self.assertNotIn("<script>alert", page)
        self.assertEqual(page.count("<script"), 1)                                  # the page's own, which slides the grid to today
        self.assertIn("A &quot;quoted&quot; &lt;script&gt;alert(1)&lt;/script&gt; &amp; more", page)
        self.assertEqual(parsed(page).wrong, [])

    def test_the_numbers_add_up_by_show_and_overall(self):
        stats = report.gather(self.q, self.ledger, self.env, self.http, self.google, youtube.numbers, NOW, log=self.log.append)
        page = self.page(self.q, stats)
        table = page.split('<table class="num">', 1)[1]
        row = lambda name: [c.split("</td>")[0].split(">")[-1] for c in table.split(">%s</td>" % name, 1)[1].split("</tr>", 1)[0].split("<td")[1:]]  # noqa: E731
        self.assertEqual(row("Small Change"), ["1", "1,200", "40", "3", "1", "5,300", "210", "12"])
        self.assertEqual(row("Dead Simple"), ["1", "300", "9", "1", "1", "700", "31", "0"])
        self.assertEqual(row("All shows"), ["2", "1,500", "49", "4", "2", "6,000", "241", "12"])
        self.assertIn("Numbers read 2026-12-08.", page)
        self.assertNotIn("<svg", page)                                              # one day is not a trend

    def test_the_trend_is_drawn_once_there_are_two_days_and_ends_on_the_latest(self):
        stats = report.gather(self.q, self.ledger, self.env, self.http, self.google, youtube.numbers, NOW, log=self.log.append)
        self.g.stats[self.video["sc-1"]]["viewCount"] = "9300"
        stats = report.gather(self.q, self.ledger, self.env, self.http, self.google, youtube.numbers, NOW + dt.timedelta(days=1), stats, log=self.log.append)
        page = self.page(self.q, stats, NOW + dt.timedelta(days=1))
        self.assertIn("<b>11,500</b> on 9 Dec, up from 7,500 on 8 Dec", page)
        self.assertEqual(page.count("<svg"), 1)
        self.assertEqual(parsed(page).wrong, [])

    def test_with_no_numbers_yet_the_table_is_all_zeros_and_says_why(self):
        page = self.page(self.q)
        self.assertIn("No numbers yet.", page)
        self.assertIn(">All shows</td><td class=\"grp\">0</td>", page)

    def test_a_show_is_called_by_its_own_name_when_the_queue_gives_one(self):
        q = self.week()
        q["accounts"]["small-change"]["show"] = "Small Change & Co"
        self.ledger["accounts"]["small-change"] = {"state": "token"}
        page = self.page(q)
        self.assertIn("<tr><td><b>Small Change &amp; Co</b>", page)
        self.assertIn("<li>Small Change &amp; Co: the Instagram token needs replacing.</li>", page)

    def test_a_queue_with_no_real_film_address_says_it_is_a_rehearsal(self):
        self.assertNotIn("Not running yet", self.page())
        q = self.week()
        q["posts"][0]["video_url"] = "https://films.invalid/toybox/small-change/day-01.mp4"
        self.assertIn("<b>Not running yet.</b>", self.page(q))

    def test_no_secret_and_no_long_dash_reaches_the_page(self):
        page = self.page()
        self.assertNotIn("SECRET", page)
        self.assertNotIn("—", page)
        self.assertNotIn("–", page)

    def test_both_themes_define_every_colour_the_page_uses(self):
        used = set(__import__("re").findall(r"var\((--[a-z0-9]+)\)", report.CSS))
        light = report.CSS.split("@media (prefers-color-scheme: dark)")[0]
        for name in used:
            self.assertIn(name + ":", light, name)
        dark = report.CSS.split(':root[data-theme="dark"]{', 1)[1].split("}", 1)[0]
        for name in used - {"--display", "--body"}:
            self.assertIn(name + ":", dark, name)


class ReportsFromTheCommandLine(Out):
    def run_main(self, *argv):
        real = publish.dt.datetime

        class Clock(real):
            @classmethod
            def now(cls, tz=None):
                return NOW.astimezone(tz) if tz else NOW

        names = {"IG_API": self.root + "/v26.0", "IG_TOKEN_SMALL_CHANGE": TOKENS["small-change"], "IG_TOKEN_DEAD_SIMPLE": TOKENS["dead-simple"],
                 "YT_API": self.groot, "YT_OAUTH": self.groot, "YT_CLIENT_ID": CLIENT_ID, "YT_CLIENT_SECRET": CLIENT_SECRET,
                 "YT_TOKEN_SMALL_CHANGE": REFRESH["small-change"], "YT_TOKEN_DEAD_SIMPLE": REFRESH["dead-simple"]}
        old = {k: os.environ.get(k) for k in names}
        os.environ.update(names)
        publish.dt.datetime = Clock
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = publish.main(list(argv))
        finally:
            publish.dt.datetime = real
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        return code, out.getvalue()

    def files(self):
        folder = tempfile.mkdtemp()
        q = json.loads(json.dumps(self.q, default=str))
        for p in q["posts"]:
            del p["due"]
        write(os.path.join(folder, "queue.json"), q)
        write(os.path.join(folder, "ledger.json"), self.ledger)
        at = lambda name: os.path.join(folder, name)        # noqa: E731
        return ["--queue", at("queue.json"), "--ledger", at("ledger.json"), "--stats", at("stats.json"), "--out", at("calendar.html")], at

    def test_stats_then_calendar_write_their_files_and_post_nothing(self):
        args, at = self.files()
        code, said = self.run_main("stats", *args)
        self.assertEqual((code, said.strip()), (0, "numbers read for 2 films"))
        self.assertEqual(json.loads(read(at("stats.json")))["days"][0]["youtube"]["views"], 6000)
        code, said = self.run_main("calendar", *args)
        self.assertEqual(code, 0)
        page = read(at("calendar.html"))
        self.assertIn("6,000", page)
        self.assertEqual(parsed(page).wrong, [])
        self.assertEqual({m for m, *_ in self.ig.calls}, {"GET"})
        self.assertNotIn("SECRET", read(at("stats.json")) + page)
        self.assertEqual(json.loads(read(at("ledger.json"))), json.loads(json.dumps(self.ledger)))

    def test_the_calendar_draws_before_anything_is_out_even_from_a_queue_that_cannot_run_yet(self):
        folder = tempfile.mkdtemp()
        real = os.path.join(os.path.dirname(HERE), "queue.json")
        out = os.path.join(folder, "calendar.html")
        code, _ = self.run_main("calendar", "--queue", real, "--ledger", os.path.join(folder, "none.json"), "--stats", os.path.join(folder, "none2.json"), "--out", out)
        self.assertEqual(code, 0)
        page = read(out)
        doc = parsed(page)
        self.assertEqual((doc.wrong, doc.open), ([], []))
        self.assertEqual(page.count("<tr><td><b>"), len(json.loads(read(real))["accounts"]))
        self.assertIn("No numbers yet.", page)
        self.assertEqual(self.ig.calls + self.g.calls, [])


if __name__ == "__main__":
    unittest.main()
