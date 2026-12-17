"""Getting the queue ready to go: one shared portfolio key, moving day 1, approving only films that are online,
and checking every account's key without posting. Same stand-in Instagram server as test_publish.

    python3 -m unittest discover -s tests        (from the publisher folder; standard library only)
"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import publish  # noqa: E402
import report  # noqa: E402
from test_publish import PORTFOLIO, TOKENS, StandIn  # noqa: E402


def raw_queue():
    """A queue as it sits in queue.json: dates as text, no due times."""
    posts = []
    for brand, days in (("small-change", 3), ("dead-simple", 2)):
        for d in range(1, days + 1):
            posts.append({"id": "%s-d%02d" % (brand, d), "brand": brand, "day": d, "date": "2026-12-%02d" % (14 + d),
                          "slot": "17:00" if brand == "small-change" else "15:00", "approved": False,
                          "video_url": "https://films.toybox.test/%s/day-%02d.mp4" % (brand, d), "caption": "c %s %d" % (brand, d)})
    return {"tz": "America/New_York", "accounts": {
        "small-change": {"instagram": "smallchangetavern", "secret": "IG_TOKEN_SMALL_CHANGE"},
        "dead-simple": {"instagram": "deadsimpleshow", "secret": "IG_TOKEN_DEAD_SIMPLE"}}, "posts": posts}


def empty_ledger():
    return {"posts": {}, "accounts": {}, "youtube": {}, "channels": {}}


class SharedKey(unittest.TestCase):
    def test_an_accounts_own_key_comes_first(self):
        acct = {"secret": "IG_TOKEN_SMALL_CHANGE"}
        self.assertEqual(report.token_for(acct, {"IG_TOKEN_SMALL_CHANGE": "IGAAown", "IG_TOKEN": PORTFOLIO}), "IGAAown")

    def test_the_shared_portfolio_key_fills_in_for_an_account_with_none(self):
        self.assertEqual(report.token_for({"secret": "IG_TOKEN_SMALL_CHANGE"}, {"IG_TOKEN": PORTFOLIO}), PORTFOLIO)

    def test_a_single_account_key_is_never_shared(self):
        self.assertIsNone(report.token_for({"secret": "IG_TOKEN_SMALL_CHANGE"}, {"IG_TOKEN": "IGAAone-account"}))

    def test_nothing_at_all_means_no_key(self):
        self.assertIsNone(report.token_for({"secret": "IG_TOKEN_SMALL_CHANGE"}, {}))


class OneKeyForEveryAccount(StandIn):
    def setUp(self):
        super().setUp()
        self.env = {"IG_TOKEN": PORTFOLIO}                  # pasted once, under one name

    def test_one_shared_key_posts_each_show_to_its_own_account(self):
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True), ("ds-1", "dead-simple", 0.5, True)))
        self.assertEqual(needs, [])
        self.assertEqual((len(self.ig.posts("1001")), len(self.ig.posts("1002"))), (1, 1))

    def test_a_shared_key_that_does_not_cover_an_account_posts_nothing_there(self):
        self.ig.portfolio[PORTFOLIO] = ["1002"]
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True), ("ds-1", "dead-simple", 0.5, True)))
        self.assertEqual(len(needs), 1)
        self.assertIn("small-change: token problem", needs[0])
        self.assertEqual((self.ig.posts("1001"), len(self.ig.posts("1002"))), ([], 1))

    def test_with_no_key_anywhere_the_run_says_where_it_looked(self):
        self.env = {}
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True)))
        self.assertEqual(needs, ["small-change: no token in IG_TOKEN_SMALL_CHANGE or IG_TOKEN"])

    def test_the_shared_key_never_reaches_a_log_line(self):
        self.ig.create_error = (400, 100, "bad request %s" % PORTFOLIO)
        self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True)))
        self.assertNotIn("SECRET", json.dumps(self.log) + json.dumps(self.ledger))


class KeysCheck(StandIn):
    def test_each_account_is_reported_ready_or_not_and_nothing_is_posted(self):
        self.env = {"IG_TOKEN_SMALL_CHANGE": TOKENS["small-change"]}
        lines = []
        missing = publish.keys(self.queue(), self.env, self.http, log=lines.append)
        self.assertEqual(missing, ["dead-simple"])
        self.assertTrue(any(l.startswith("READY") and "smallchangetavern" in l for l in lines))
        self.assertTrue(any(l.startswith("NO KEY") and "deadsimpleshow" in l for l in lines))
        self.assertEqual(self.ig.made(), 0)
        self.assertFalse([c for c in self.ig.calls if c[0] == "POST"])

    def test_a_key_saved_under_the_wrong_name_is_caught(self):
        self.env = {"IG_TOKEN_SMALL_CHANGE": TOKENS["dead-simple"], "IG_TOKEN_DEAD_SIMPLE": TOKENS["dead-simple"]}
        lines = []
        self.assertEqual(publish.keys(self.queue(), self.env, self.http, log=lines.append), ["small-change"])
        self.assertTrue(any(l.startswith("NOT COVERED") for l in lines))
        self.assertNotIn("SECRET", "\n".join(lines))

    def test_the_shared_key_counts(self):
        self.env = {"IG_TOKEN": PORTFOLIO}
        self.assertEqual(publish.keys(self.queue(), self.env, self.http, log=lambda s: None), [])


class MovingDayOne(unittest.TestCase):
    def test_every_show_starts_on_the_new_day_and_keeps_its_order_and_slot(self):
        raw = raw_queue()
        moved, kept = publish.start(raw, empty_ledger(), dt.date(2026, 12, 20))
        self.assertEqual((moved, kept), (5, 0))
        got = {p["id"]: (p["date"], p["slot"]) for p in raw["posts"]}
        self.assertEqual(got["small-change-d01"], ("2026-12-20", "17:00"))
        self.assertEqual(got["small-change-d03"], ("2026-12-22", "17:00"))
        self.assertEqual(got["dead-simple-d02"], ("2026-12-21", "15:00"))
        self.assertEqual(raw["started"], "2026-12-20")

    def test_a_film_that_is_already_out_keeps_its_date(self):
        raw, led = raw_queue(), empty_ledger()
        led["posts"]["small-change-d01"] = {"state": "published"}
        led["youtube"]["dead-simple-d01"] = {"state": "locked", "video": "abc"}
        moved, kept = publish.start(raw, led, dt.date(2026, 12, 20))
        self.assertEqual(kept, 2)
        dates = {p["id"]: p["date"] for p in raw["posts"]}
        self.assertEqual((dates["small-change-d01"], dates["dead-simple-d01"]), ("2026-12-15", "2026-12-15"))
        self.assertEqual(dates["small-change-d02"], "2026-12-21")

    def test_a_film_with_no_day_number_keeps_its_distance_from_its_shows_first_film(self):
        raw = raw_queue()
        for p in raw["posts"]:
            p.pop("day")
        publish.start(raw, empty_ledger(), dt.date(2027, 1, 1))
        self.assertEqual({p["id"]: p["date"] for p in raw["posts"]}["small-change-d03"], "2027-01-03")

    def test_moved_films_are_no_longer_missed_by_the_sweep(self):
        raw = raw_queue()
        for p in raw["posts"]:
            p["approved"] = True
        publish.start(raw, empty_ledger(), dt.date(2026, 12, 20))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "queue.json")
            publish.save_queue(path, raw)
            q = publish.load_queue(path)
        led = empty_ledger()
        now = dt.datetime(2026, 12, 19, 12, tzinfo=dt.timezone.utc)
        needs = publish.sweep(q, led, {}, None, now, log=lambda s: None)
        self.assertEqual((needs, led["posts"]), ([], {}))          # nothing due yet, nothing missed


class Approving(unittest.TestCase):
    def test_only_the_films_chosen_and_online_are_approved(self):
        raw = raw_queue()
        online = lambda url: "small-change" in url                  # noqa: E731
        done, skipped = publish.approve(raw, publish.picker(day=1), online=online)
        self.assertEqual((done, skipped), (["small-change-d01"], ["dead-simple-d01"]))
        self.assertEqual([p["id"] for p in raw["posts"] if p["approved"]], ["small-change-d01"])

    def test_every_film_that_is_online(self):
        raw = raw_queue()
        done, skipped = publish.approve(raw, publish.picker(everything=True), online=lambda url: "day-03" not in url)
        self.assertEqual(len(done), 4)
        self.assertEqual(skipped, ["small-change-d03"])

    def test_by_show_and_by_id(self):
        raw = raw_queue()
        done, _ = publish.approve(raw, publish.picker(brand="dead-simple"), online=lambda url: True)
        self.assertEqual(done, ["dead-simple-d01", "dead-simple-d02"])
        done, _ = publish.approve(raw, publish.picker(ids="small-change-d02, small-change-d03"), online=lambda url: True)
        self.assertEqual(done, ["small-change-d02", "small-change-d03"])

    def test_no_choice_approves_nothing(self):
        raw = raw_queue()
        self.assertEqual(publish.approve(raw, publish.picker(), online=lambda url: True), ([], []))

    def test_the_command_line_writes_the_queue_and_keeps_its_shape(self):
        with tempfile.TemporaryDirectory() as d:
            path, led = os.path.join(d, "queue.json"), os.path.join(d, "ledger.json")
            publish.save_queue(path, raw_queue())
            self.assertEqual(publish.main(["start", "--from", "2026-12-24", "--queue", path, "--ledger", led]), 0)
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual(sorted({p["date"] for p in raw["posts"]}), ["2026-12-24", "2026-12-25", "2026-12-26"])
            self.assertNotIn("due", raw["posts"][0])


class FindingDownloadedFilms(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
        import add_films
        self.add = add_films
        self.films = {"sc-2": ("Small Change - day 2 fast cut.mp4", 2001), "ds-6": ("Dead Simple - day 6.mp4", 2002),
                      "pdt-3": ("People Did That - day 3.mp4", 2003)}

    def make(self, folder, name, size):
        with open(os.path.join(folder, name), "wb") as f:
            f.truncate(size)

    def test_a_file_is_matched_by_its_exact_size_even_when_the_browser_renamed_it(self):
        with tempfile.TemporaryDirectory() as d:
            self.make(d, "Small Change - day 2 fast cut (1).mp4", 2001)
            self.make(d, "People Did That - day 3.mp4", 1999)            # an older render under the same name
            found, missing = self.add.match(d, self.films)
            self.assertEqual({k: os.path.basename(v) for k, v in found.items()}, {"sc-2": "Small Change - day 2 fast cut (1).mp4"})
            self.assertEqual(sorted(missing), ["ds-6", "pdt-3"])

    def test_when_two_files_have_the_size_the_one_with_the_studio_name_wins(self):
        with tempfile.TemporaryDirectory() as d:
            self.make(d, "copy.mp4", 2002)
            self.make(d, "Dead Simple - day 6.mp4", 2002)
            found, _ = self.add.match(d, self.films)
            self.assertEqual(os.path.basename(found["ds-6"]), "Dead Simple - day 6.mp4")

    def test_the_path_online_comes_from_the_queue(self):
        self.assertEqual(self.add.target({"video_url": "https://lilspicethacyborg.github.io/toybox-publisher/word-hoard/day-03.mp4"}),
                         "word-hoard/day-03.mp4")


if __name__ == "__main__":
    unittest.main()
