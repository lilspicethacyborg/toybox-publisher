"""The publisher against a stand-in Instagram: a real local web server that answers like graph.instagram.com.

    python3 -m unittest discover -s tests        (from the publisher folder; standard library only)
"""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import publish  # noqa: E402

NOW = dt.datetime(2026, 12, 8, 22, 30, tzinfo=dt.timezone.utc)      # 5:30 pm in New York


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, thing):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(thing, f)
TOKENS = {"small-change": "IGAAtoken-small-SECRET", "dead-simple": "IGAAtoken-dead-SECRET"}
PORTFOLIO = "EAAportfolio-key-SECRET"            # a Unified Login key: one system user for the whole business portfolio


class FakeInstagram:
    """Holds accounts, containers and posts, and counts every call it gets."""

    def __init__(self):
        self.users = {TOKENS["small-change"]: ("1001", "smallchangetavern"), TOKENS["dead-simple"]: ("1002", "deadsimpleshow")}
        self.expired, self.media, self.containers, self.calls = set(), {"1001": [], "1002": []}, {}, []
        self.statuses = ["FINISHED"]        # what each new container answers, in order; the last one repeats
        self.create_error = None            # (http status, code, message), used once
        self.n = 0
        self.numbers, self.insights_ok = {}, True       # media id -> {"likes", "comments", "insights": {...}}
        self.portfolio = {PORTFOLIO: ["1001", "1002"]}  # Unified Login: which accounts each system-user key covers
        self.names, self.list_names = {"1001": "smallchangetavern", "1002": "deadsimpleshow"}, True

    def handle(self, method, path, params, auth):
        self.calls.append((method, path, params, auth))
        if path == "/refresh_access_token":
            return 200, {"access_token": params["access_token"] + "-renewed", "token_type": "bearer", "expires_in": 5184000}
        token = (auth or "").replace("Bearer ", "")
        facebook = path.startswith("/fb/")              # the stand-in for graph.facebook.com lives under /fb
        path = path[3:] if facebook else path
        book = self.portfolio if facebook else self.users
        if token not in book or token in self.expired:  # each host only knows its own kind of key
            return 400, {"error": {"code": 190, "type": "OAuthException", "message": "Error validating access token: Session has expired. token=" + token}}
        parts = path.strip("/").split("/")[1:]          # drop the version
        if facebook:
            covered = self.portfolio[token]
            if parts == ["me"]:
                return 200, {"id": "9001", "name": "Toybox system user"}
            if parts == ["me", "assigned_instagram_accounts"]:
                return 200, {"data": [dict({"id": i}, **({"username": self.names[i]} if self.list_names else {})) for i in covered]}
            if not parts or parts[0] not in covered and parts[0] not in self.containers and not any(parts[0] == m["id"] for u in covered for m in self.media[u]):
                return 400, {"error": {"code": 100, "message": "Unsupported get request. Object does not exist or is not shared with this key"}}
            if len(parts) == 1 and parts[0] in covered:
                return 200, {"id": parts[0], "username": self.names[parts[0]]}
            uid = parts[0] if parts[0] in covered else None
        else:
            uid, name = self.users[token]
            if parts == ["me"]:
                return 200, {"user_id": uid, "username": name}
        if parts == [uid, "media"] and method == "GET":
            return 200, {"data": self.media[uid]}
        if parts == [uid, "media"] and method == "POST":
            if self.create_error:
                status, code, message = self.create_error
                self.create_error = None
                return status, {"error": {"code": code, "message": message}}
            self.n += 1
            cid = "C%d" % self.n
            self.containers[cid] = {"uid": uid, "params": params, "statuses": list(self.statuses)}
            return 200, {"id": cid}
        if parts == [uid, "media_publish"]:
            c = self.containers[params["creation_id"]]
            if c["statuses"][0] != "FINISHED":
                return 400, {"error": {"code": 9007, "message": "Media ID is not available"}}
            self.n += 1
            mid = "M%d" % self.n
            c["statuses"] = ["PUBLISHED"]
            self.media[uid].insert(0, {"id": mid, "caption": c["params"]["caption"], "permalink": "https://www.instagram.com/reel/%s/" % mid})
            return 200, {"id": mid}
        if len(parts) == 2 and parts[1] == "insights":
            if not self.insights_ok:
                return 400, {"error": {"code": 10, "message": "Application does not have permission for this action"}}
            return 200, {"data": [{"name": m, "period": "lifetime", "values": [{"value": v}]}
                                  for m, v in self.numbers.get(parts[0], {}).get("insights", {}).items()]}
        if len(parts) == 1 and "like_count" in params.get("fields", ""):
            n = self.numbers.get(parts[0], {})
            return 200, {"id": parts[0], "like_count": n.get("likes", 0), "comments_count": n.get("comments", 0)}
        if len(parts) == 1 and parts[0] in self.containers:
            c = self.containers[parts[0]]
            status = c["statuses"][0]
            if len(c["statuses"]) > 1:
                c["statuses"].pop(0)
            return 200, {"status_code": status}
        if len(parts) == 1:
            return 200, {"permalink": "https://www.instagram.com/reel/%s/" % parts[0]}
        return 404, {"error": {"code": 100, "message": "no such thing"}}

    def posts(self, uid="1001"):
        return [m["caption"] for m in self.media[uid]]

    def made(self):
        return len(self.containers)


class StandIn(unittest.TestCase):
    def setUp(self):
        fake = self.ig = FakeInstagram()

        class Handler(BaseHTTPRequestHandler):
            def answer(self, method):
                url = urllib.parse.urlsplit(self.path)
                raw = url.query if method == "GET" else self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                status, body = fake.handle(method, url.path, dict(urllib.parse.parse_qsl(raw)), self.headers.get("Authorization"))
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.answer("GET")

            def do_POST(self):
                self.answer("POST")

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.root = "http://127.0.0.1:%d" % self.server.server_port
        self.http = publish.Http(base=self.root + "/v26.0", timeout=5, fb_base=self.root + "/fb/v26.0")
        self.env = {"IG_TOKEN_SMALL_CHANGE": TOKENS["small-change"], "IG_TOKEN_DEAD_SIMPLE": TOKENS["dead-simple"]}
        self.ledger = {"posts": {}, "accounts": {}}
        self.log = []

    def queue(self, *posts):
        """posts: (id, brand, hours ago it was due, approved)."""
        q = {"tz": "America/New_York", "posts": [], "accounts": {
            "small-change": {"instagram": "smallchangetavern", "secret": "IG_TOKEN_SMALL_CHANGE"},
            "dead-simple": {"instagram": "deadsimpleshow", "secret": "IG_TOKEN_DEAD_SIMPLE"}}}
        for pid, brand, ago, approved in posts:
            q["posts"].append({"id": pid, "brand": brand, "approved": approved, "due": NOW - dt.timedelta(hours=ago),
                               "video_url": "https://films.toybox.test/%s/%s.mp4" % (brand, pid),
                               "caption": "Caption of %s.\n\nSecond line.\n\n#money #comedy" % pid})
        return q

    def run_sweep(self, q, wait=120, http=None, when=NOW):
        return publish.sweep(q, self.ledger, self.env, http or self.http, when, log=self.log.append, wait=wait, every=60, sleep=lambda s: None)

    def state(self, pid):
        return self.ledger["posts"].get(pid, {}).get("state")


class Posting(StandIn):
    def test_a_due_film_goes_out_as_a_reel_with_its_caption_and_the_ai_label(self):
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True)))
        self.assertEqual(needs, [])
        self.assertEqual(self.ig.posts(), ["Caption of sc-1.\n\nSecond line.\n\n#money #comedy"])
        sent = self.ig.containers["C1"]["params"]
        self.assertEqual((sent["media_type"], sent["is_ai_generated"], sent["share_to_feed"]), ("REELS", "true", "true"))
        self.assertEqual(sent["video_url"], "https://films.toybox.test/small-change/sc-1.mp4")
        entry = self.ledger["posts"]["sc-1"]
        self.assertEqual(entry["state"], "published")
        self.assertTrue(entry["link"].startswith("https://www.instagram.com/reel/"))

    def test_a_second_run_posts_nothing(self):
        q = self.queue(("sc-1", "small-change", 0.5, True))
        self.run_sweep(q)
        self.run_sweep(q)
        self.run_sweep(q)
        self.assertEqual(len(self.ig.posts()), 1)
        self.assertEqual(self.ig.made(), 1)

    def test_the_token_rides_in_the_header_and_never_in_an_address(self):
        self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True)))
        self.assertTrue(self.ig.calls)
        for method, path, params, auth in self.ig.calls:
            self.assertEqual(auth, "Bearer " + TOKENS["small-change"])
            self.assertNotIn("SECRET", path + json.dumps(params))

    def test_a_film_not_yet_due_or_not_approved_stays_put(self):
        needs = self.run_sweep(self.queue(("sc-later", "small-change", -2, True), ("ds-held", "dead-simple", 1, False)))
        self.assertEqual((needs, self.ig.made(), self.ledger["posts"]), ([], 0, {}))

    def test_each_account_posts_one_film_a_run_oldest_first(self):
        q = self.queue(("sc-old", "small-change", 5, True), ("sc-new", "small-change", 1, True), ("ds-1", "dead-simple", 1, True))
        self.run_sweep(q)
        self.assertEqual((self.state("sc-old"), self.state("sc-new"), self.state("ds-1")), ("published", None, "published"))
        self.run_sweep(q)
        self.assertEqual(self.state("sc-new"), "published")
        self.assertEqual((len(self.ig.posts("1001")), len(self.ig.posts("1002"))), (2, 1))

    def test_slow_processing_is_picked_up_by_the_next_run_with_the_same_container(self):
        self.ig.statuses = ["IN_PROGRESS"] * 4 + ["FINISHED"]
        q = self.queue(("sc-1", "small-change", 0.5, True))
        self.assertEqual(self.run_sweep(q, wait=120), [])               # three looks, still processing
        self.assertEqual((self.state("sc-1"), self.ig.posts()), ("processing", []))
        self.run_sweep(q, wait=120)
        self.assertEqual((self.state("sc-1"), len(self.ig.posts()), self.ig.made()), ("published", 1, 1))

    def test_a_lost_ledger_does_not_post_the_film_twice(self):
        q = self.queue(("sc-1", "small-change", 0.5, True))
        self.run_sweep(q)
        self.ledger = {"posts": {}, "accounts": {}}                     # the run died before the ledger was saved
        self.run_sweep(q)
        self.assertEqual((len(self.ig.posts()), self.ig.made()), (1, 1))
        self.assertEqual(self.ledger["posts"]["sc-1"]["note"], "found on the account")

    def test_an_expired_token_flags_that_account_and_the_others_still_post(self):
        self.ig.expired.add(TOKENS["small-change"])
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 1, True), ("ds-1", "dead-simple", 1, True)))
        self.assertEqual(len(needs), 1)
        self.assertIn("small-change: token problem", needs[0])
        self.assertEqual(self.ledger["accounts"]["small-change"]["state"], "token")
        self.assertEqual((self.state("sc-1"), self.state("ds-1")), (None, "published"))
        self.ig.expired.clear()                                         # he makes a new token
        self.assertEqual(self.run_sweep(self.queue(("sc-1", "small-change", 1, True))), [])
        self.assertEqual((self.state("sc-1"), self.ledger["accounts"]["small-change"]["state"]), ("published", "ok"))

    def test_a_token_pasted_under_the_wrong_name_posts_nothing(self):
        self.env["IG_TOKEN_SMALL_CHANGE"] = TOKENS["dead-simple"]
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 1, True)))
        self.assertIn("expected @smallchangetavern", needs[0])
        self.assertEqual((self.ig.made(), self.ig.posts("1002")), (0, []))

    def test_a_missing_token_is_reported_and_nothing_is_tried(self):
        del self.env["IG_TOKEN_SMALL_CHANGE"]
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 1, True)))
        self.assertEqual((needs, self.ig.calls), (["small-change: no token in IG_TOKEN_SMALL_CHANGE or IG_TOKEN"], []))

    def test_the_daily_limit_waits_for_the_next_run_without_a_strike(self):
        self.ig.create_error = (400, 9, "Application request limit reached")
        q = self.queue(("sc-1", "small-change", 1, True))
        self.assertEqual(self.run_sweep(q), [])
        self.assertEqual((self.state("sc-1"), self.ledger["posts"]["sc-1"].get("attempts")), ("waiting", None))
        self.run_sweep(q)
        self.assertEqual(self.state("sc-1"), "published")

    def test_a_film_instagram_cannot_use_fails_once_then_is_held_for_a_person(self):
        self.ig.statuses = ["ERROR"]
        q = self.queue(("sc-1", "small-change", 1, True))
        self.assertEqual(self.run_sweep(q), [])
        self.assertEqual((self.state("sc-1"), self.ledger["posts"]["sc-1"]["attempts"]), ("failed", 1))
        needs = self.run_sweep(q)
        self.assertIn("sc-1: failed 2 times and is held", needs[0])
        self.ig.statuses = ["FINISHED"]
        self.run_sweep(q)                                               # held means held: no third try
        self.assertEqual((self.state("sc-1"), self.ig.made(), self.ig.posts()), ("held", 2, []))

    def test_a_slot_missed_by_most_of_a_day_is_reported_and_never_posted_late(self):
        q = self.queue(("sc-stale", "small-change", 26, True))
        needs = self.run_sweep(q)
        self.assertIn("sc-stale: missed its slot", needs[0])
        self.assertEqual(self.run_sweep(q), [])
        self.assertEqual((self.state("sc-stale"), self.ig.made()), ("missed", 0))

    def test_a_film_already_processing_is_finished_even_if_the_run_comes_back_late(self):
        self.ig.statuses = ["IN_PROGRESS"] * 6 + ["FINISHED"]
        q = self.queue(("sc-1", "small-change", 19.5, True))
        self.run_sweep(q, wait=60)
        self.run_sweep(q, wait=600, when=NOW + dt.timedelta(hours=2))  # now 21.5 hours after the slot
        self.assertEqual((self.state("sc-1"), len(self.ig.posts())), ("published", 1))

    def test_instagram_being_down_is_not_a_strike_and_not_a_post(self):
        dead = publish.Http(base="http://127.0.0.1:9/v26.0", timeout=2)
        q = self.queue(("sc-1", "small-change", 1, True))
        self.assertEqual(self.run_sweep(q, http=dead), [])
        self.assertEqual((self.state("sc-1"), self.ledger["posts"]["sc-1"].get("attempts")), ("waiting", None))
        self.run_sweep(q)
        self.assertEqual(self.state("sc-1"), "published")

    def test_no_token_reaches_a_log_line_the_ledger_or_a_report(self):
        self.ig.expired.add(TOKENS["small-change"])                     # the stand-in echoes the token in its error
        self.ig.statuses = ["ERROR"]
        q = self.queue(("sc-1", "small-change", 1, True), ("ds-1", "dead-simple", 1, True))
        needs = self.run_sweep(q) + self.run_sweep(q)
        everything = json.dumps(self.ledger) + "\n".join(self.log) + "\n".join(needs)
        self.assertIn("token problem", everything)
        self.assertNotIn("SECRET", everything)


class TheQueue(StandIn):
    def good(self):
        return {"tz": "America/New_York", "accounts": {"small-change": {"instagram": "smallchangetavern", "secret": "IG_TOKEN_SMALL_CHANGE"}},
                "posts": [{"id": "small-change-d1", "brand": "small-change", "date": "2026-12-08", "slot": "17:00", "approved": True,
                           "video_url": "https://films.toybox.test/small-change/day-01.mp4", "caption": "He is 300 gold down.\n\n#money"}]}

    def test_a_sound_queue_has_nothing_against_it(self):
        self.assertEqual(publish.check(self.good()), [])

    def test_check_names_every_fault(self):
        q = self.good()
        first = q["posts"][0]
        q["posts"] += [dict(first), dict(first, id="x2", date="2026-12-09", video_url="http://films.toybox.test/a.mp4"),
                       dict(first, id="x3", date="2026-12-10", caption="word " * 500), dict(first, id="x4", date="2026-12-11", caption="#a " * 31),
                       dict(first, id="x5", date="2026-12-12", brand="nobody"), dict(first, id="x6", date="2026-12-13", caption="a \u2014 b")]
        said = "\n".join(publish.check(q))
        for fault in ("id used twice", "second post for small-change on 2026-12-08", "not https", "limit 2200", "more than 30 hashtags",
                      "brand nobody has no account entry", "em-dash"):
            self.assertIn(fault, said)

    def test_a_placeholder_address_can_be_planned_but_never_swept(self):
        q = self.good()
        q["posts"][0]["video_url"] = "https://films.invalid/small-change/day-01.mp4"
        self.assertEqual(publish.check(q), ["small-change-d1: film address is a placeholder"])

    def test_the_slot_is_new_york_time_in_winter_and_in_summer(self):
        q = self.good()
        q["posts"].append(dict(q["posts"][0], id="july", date="2027-07-01"))
        path = os.path.join(tempfile.mkdtemp(), "queue.json")
        write(path, q)
        winter, summer = [p["due"].astimezone(dt.timezone.utc) for p in publish.load_queue(path)["posts"]]
        self.assertEqual((winter.hour, summer.hour), (22, 21))

    def test_the_plan_lists_what_is_coming_and_marks_what_is_not_approved(self):
        q = self.queue(("sc-1", "small-change", -1, True), ("ds-1", "dead-simple", -30, False), ("sc-far", "small-change", -24 * 9, True))
        lines = publish.plan(q, self.ledger, NOW, days=7)
        self.assertEqual(len(lines), 2)
        self.assertIn("@smallchangetavern", lines[0])
        self.assertIn("queued", lines[0])
        self.assertIn("small-change/sc-1.mp4", lines[0])
        self.assertIn("NOT APPROVED", lines[1])
        self.assertEqual(self.ig.calls, [])

    def test_the_address_check_reports_a_film_that_is_not_there(self):
        said = publish.check(self.good(), online=True, opener=lambda req, timeout: (_ for _ in ()).throw(OSError("refused")))
        self.assertIn("film address cannot be reached", said[0])


class Tokens(StandIn):
    def test_refresh_renews_every_token_and_prints_names_only(self):
        publish.REFRESH = self.root + "/refresh_access_token"
        self.addCleanup(setattr, publish, "REFRESH", "https://graph.instagram.com/refresh_access_token")
        saved, said = {}, []
        failed = publish.refresh(self.queue(), self.env, self.http, saved.__setitem__, log=said.append)
        self.assertEqual(failed, [])
        self.assertEqual(saved, {"IG_TOKEN_SMALL_CHANGE": TOKENS["small-change"] + "-renewed", "IG_TOKEN_DEAD_SIMPLE": TOKENS["dead-simple"] + "-renewed"})
        self.assertIn("renewed IG_TOKEN_DEAD_SIMPLE, good for 60 days", said)
        self.assertNotIn("SECRET", "\n".join(said))

    def test_a_token_that_will_not_renew_is_named_and_the_rest_still_renew(self):
        publish.REFRESH = self.root + "/refresh_access_token"
        self.addCleanup(setattr, publish, "REFRESH", "https://graph.instagram.com/refresh_access_token")
        saved = {}

        def write(name, value):
            if name == "IG_TOKEN_DEAD_SIMPLE":
                raise RuntimeError("could not save " + value)
            saved[name] = value

        said = []
        self.assertEqual(publish.refresh(self.queue(), self.env, self.http, write, log=said.append), ["IG_TOKEN_DEAD_SIMPLE"])
        self.assertEqual(list(saved), ["IG_TOKEN_SMALL_CHANGE"])
        self.assertNotIn("SECRET", "\n".join(said))


class CommandLine(StandIn):
    def files(self, hours_ago):
        folder = tempfile.mkdtemp()
        due = (NOW - dt.timedelta(hours=hours_ago)).astimezone(publish.ZoneInfo("America/New_York"))
        q = TheQueue.good(self)
        q["posts"][0].update(date=due.date().isoformat(), slot=due.strftime("%H:%M"))
        write(os.path.join(folder, "queue.json"), q)
        return ["--queue", os.path.join(folder, "queue.json"), "--ledger", os.path.join(folder, "ledger.json")], os.path.join(folder, "ledger.json")

    def run_main(self, *argv):
        real = publish.dt.datetime

        class Clock(real):
            @classmethod
            def now(cls, tz=None):
                return NOW.astimezone(tz) if tz else NOW

        out = io.StringIO()
        old = {k: os.environ.get(k) for k in ("IG_API", "IG_TOKEN_SMALL_CHANGE")}
        os.environ.update(IG_API=self.root + "/v26.0", IG_TOKEN_SMALL_CHANGE=TOKENS["small-change"])
        publish.dt.datetime = Clock
        try:
            with contextlib.redirect_stdout(out):
                code = publish.main(list(argv))
        finally:
            publish.dt.datetime = real
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        return code, out.getvalue()

    def test_sweep_from_the_command_line_posts_writes_the_ledger_and_is_quiet_the_second_time(self):
        args, ledger = self.files(0.5)
        code, said = self.run_main("sweep", *args)
        self.assertEqual(code, 0)
        self.assertIn("PUBLISHED small-change-d1 https://www.instagram.com/reel/", said)
        self.assertEqual(json.loads(read(ledger))["posts"]["small-change-d1"]["state"], "published")
        code, said = self.run_main("sweep", *args)
        self.assertEqual((code, said, len(self.ig.posts())), (0, "", 1))
        self.assertNotIn("SECRET", read(ledger))

    def test_sweep_exits_1_when_a_person_is_needed_so_the_run_shows_red(self):
        args, _ = self.files(0.5)
        self.ig.expired.add(TOKENS["small-change"])
        code, said = self.run_main("sweep", *args)
        self.assertEqual(code, 1)
        self.assertIn("NEEDS A PERSON", said)
        self.assertNotIn("SECRET", said)

    def test_plan_and_check_post_nothing(self):
        args, _ = self.files(-3)
        code, said = self.run_main("check", *args)
        self.assertEqual((code, said.strip()), (0, "queue.json is sound: 1 posts, 1 accounts"))
        code, said = self.run_main("plan", *args)
        self.assertIn("queued", said)
        self.assertEqual(self.ig.calls, [])

    def test_a_faulty_queue_stops_every_command_before_anything_is_sent(self):
        args, _ = self.files(0.5)
        q = json.loads(read(args[1]))
        q["posts"][0]["video_url"] = "http://films.toybox.test/x.mp4"
        write(args[1], q)
        code, said = self.run_main("sweep", *args)
        self.assertEqual(code, 2)
        self.assertIn("not https", said)
        self.assertEqual(self.ig.calls, [])
        code, said = self.run_main("plan", *args)                      # the plan still shows, with the reason under it
        self.assertEqual(code, 2)
        self.assertIn("@smallchangetavern", said)
        self.assertIn("not https", said)


if __name__ == "__main__":
    unittest.main()
