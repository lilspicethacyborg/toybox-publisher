"""The YouTube half against a stand-in Google: a real local web server that answers like Google's token service,
the YouTube Data API and its resumable upload, and that also hands out the films.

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
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import publish  # noqa: E402
import youtube  # noqa: E402
from test_publish import NOW, TOKENS, StandIn, read, write  # noqa: E402

FILM = bytes(range(256)) * 200                                  # 51,200 bytes standing in for a film
REFRESH = {"small-change": "1//refresh-small-SECRET", "dead-simple": "1//refresh-dead-SECRET"}
CLIENT_ID, CLIENT_SECRET = "1234-toybox.apps.test", "GOCSPX-client-SECRET"


def api_error(status, reason, message):
    return status, {"error": {"code": status, "message": message, "errors": [{"reason": reason, "message": message}]}}, {}


class FakeGoogle:
    """Channels, their uploads, upload sessions and the code flow. Counts every call it gets."""

    def __init__(self):
        self.channels = {REFRESH["small-change"]: ("@SmallChangeTavern", "UUsmall"), REFRESH["dead-simple"]: ("@deadsimpleshow", "UUdead"),
                         "1//refresh-stranger-SECRET": ("@someoneelse", "UUother")}
        self.videos = {"UUsmall": [], "UUdead": [], "UUother": []}      # newest first: {"id", "title", "privacy", "meta", "bytes"}
        self.revoked, self.access, self.sessions, self.calls, self.n = set(), {}, {}, [], 0
        self.lock_private = False           # an unaudited project: every upload comes back private
        self.start_error = None             # (status, reason, message), used once when an upload session is opened
        self.stats = {}
        self.pending, self.device_answer, self.device_error, self.device_polls = 2, REFRESH["small-change"], None, 0
        self.expires_in, self.interval = 1800, 5

    def token(self, params):
        if params.get("client_id") != CLIENT_ID or params.get("client_secret") != CLIENT_SECRET:
            return 401, {"error": "invalid_client", "error_description": "The OAuth client was not found."}, {}
        if params.get("grant_type") == "refresh_token":
            refresh = params.get("refresh_token")
            if refresh not in self.channels or refresh in self.revoked:
                return 400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked. " + str(refresh)}, {}
            return 200, {"access_token": self.grant(refresh), "expires_in": 3599, "token_type": "Bearer"}, {}
        if params.get("grant_type") == "urn:ietf:params:oauth:grant-type:device_code" and params.get("device_code") == "DEVICE-code-SECRET":
            self.device_polls += 1
            if self.device_error:
                return 403, {"error": self.device_error, "error_description": "no"}, {}
            if self.pending > 0:
                self.pending -= 1
                return 428, {"error": "authorization_pending", "error_description": "Precondition Required"}, {}
            return 200, {"access_token": self.grant(self.device_answer), "refresh_token": self.device_answer, "expires_in": 3599, "scope": youtube.SCOPE}, {}
        return 400, {"error": "unsupported_grant_type"}, {}

    def grant(self, refresh):
        self.n += 1
        access = "ya29.access-%d-SECRET" % self.n
        self.access[access] = refresh
        return access

    def handle(self, method, path, query, headers, body):
        self.calls.append((method, path, dict(query), headers.get("Authorization")))
        form = dict(urllib.parse.parse_qsl(body.decode())) if headers.get("Content-Type", "").startswith("application/x-www-form") or path in (
            "/token", "/device/code", "/revoke") else {}
        if path.startswith("/films/"):
            if path.endswith("missing.mp4"):
                return 404, b"", {}
            return 200, b"tiny" if path.endswith("tiny.mp4") else FILM, {"Content-Type": "video/mp4"}
        if path == "/token":
            return self.token(form)
        if path == "/device/code":
            if form.get("client_id") != CLIENT_ID or form.get("scope") != youtube.SCOPE:
                return 400, {"error": "invalid_scope"}, {}
            return 200, {"device_code": "DEVICE-code-SECRET", "user_code": "WXYZ-BCDF", "verification_url": "https://www.google.com/device",
                         "expires_in": self.expires_in, "interval": self.interval}, {}
        if path == "/revoke":
            self.revoked.add(form.get("token"))
            return 200, {}, {}
        if path.startswith("/upload/session/"):
            session = self.sessions[path.rsplit("/", 1)[-1]]
            self.n += 1
            video = {"id": "V%d" % self.n, "title": session["meta"]["snippet"]["title"], "meta": session["meta"], "bytes": body,
                     "privacy": "private" if self.lock_private else session["meta"]["status"]["privacyStatus"], "declared": session["declared"]}
            self.videos[session["uploads"]].insert(0, video)
            return 200, {"id": video["id"], "snippet": session["meta"]["snippet"], "status": {"privacyStatus": video["privacy"], "uploadStatus": "uploaded"}}, {}
        refresh = self.access.get((headers.get("Authorization") or "").replace("Bearer ", ""))
        if not refresh or refresh in self.revoked:
            return 401, {"error": {"code": 401, "message": "Invalid Credentials", "errors": [{"reason": "authError"}], "status": "UNAUTHENTICATED"}}, {}
        handle, uploads = self.channels[refresh]
        if path == "/youtube/v3/channels":
            return 200, {"items": [{"id": "UC" + uploads[2:], "snippet": {"title": handle[1:], "customUrl": handle.lower()},
                                    "contentDetails": {"relatedPlaylists": {"uploads": uploads}}}]}, {}
        if path == "/youtube/v3/playlistItems":
            return 200, {"items": [{"snippet": {"title": v["title"], "resourceId": {"videoId": v["id"]}}} for v in self.videos[query["playlistId"]]]}, {}
        if path == "/youtube/v3/videos":
            return 200, {"items": [{"id": v, "statistics": self.stats[v]} for v in query["id"].split(",") if v in self.stats]}, {}
        if path == "/upload/youtube/v3/videos":
            if self.start_error:
                err, self.start_error = self.start_error, None
                return api_error(*err)
            self.n += 1
            sid = "S%d" % self.n
            self.sessions[sid] = {"meta": json.loads(body.decode()), "uploads": uploads, "query": dict(query),
                                  "declared": (headers.get("X-Upload-Content-Length"), headers.get("X-Upload-Content-Type"))}
            return 200, {}, {"Location": "http://%s/upload/session/%s" % (headers["Host"], sid)}
        return 404, {"error": {"code": 404, "message": "no such thing", "errors": [{"reason": "notFound"}]}}, {}

    def up(self, uploads="UUsmall"):
        return [v["title"] for v in self.videos[uploads]]


class WithGoogle(StandIn):
    def setUp(self):
        super().setUp()
        fake = self.g = FakeGoogle()

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                url = urllib.parse.urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                status, out, extra = fake.handle(self.command, url.path, dict(urllib.parse.parse_qsl(url.query)), self.headers, body)
                data = out if isinstance(out, bytes) else json.dumps(out).encode()
                self.send_response(status)
                for k, v in dict({"Content-Type": "application/json"}, **extra).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = answer

            def log_message(self, *a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        self.groot = "http://127.0.0.1:%d" % server.server_port
        self.google = youtube.Google(api=self.groot, oauth=self.groot, timeout=5)
        self.env.update(YT_CLIENT_ID=CLIENT_ID, YT_CLIENT_SECRET=CLIENT_SECRET,
                        YT_TOKEN_SMALL_CHANGE=REFRESH["small-change"], YT_TOKEN_DEAD_SIMPLE=REFRESH["dead-simple"])
        self.ledger.update(youtube={}, channels={})

    def yq(self, *posts, enabled=True, since="2026-12-01"):
        """The stand-in queue with its YouTube half: posts are (id, brand, hours ago it was due, approved)."""
        q = self.queue(*posts)
        q["youtube"] = {"enabled": enabled, "since": since, "client_id": "YT_CLIENT_ID", "client_secret": "YT_CLIENT_SECRET"}
        q["accounts"]["small-change"]["youtube"] = {"handle": "@smallchangetavern", "secret": "YT_TOKEN_SMALL_CHANGE", "category": 24}
        q["accounts"]["dead-simple"]["youtube"] = {"handle": "@deadsimpleshow", "secret": "YT_TOKEN_DEAD_SIMPLE", "category": 27}
        for p in q["posts"]:
            local = p["due"].astimezone(ZoneInfo("America/New_York"))
            p.update(date=local.date().isoformat(), slot=local.strftime("%H:%M"), video_url=self.groot + "/films/%s.mp4" % p["id"],
                     youtube={"title": "Title of %s" % p["id"], "description": "About %s.\n\nAnimated with AI tools." % p["id"], "tags": ["money", "comedy"]})
        return q

    def up_sweep(self, q, google=None, when=NOW):
        return youtube.sweep(q, self.ledger, self.env, google or self.google, when, log=self.log.append)

    def ystate(self, pid):
        return self.ledger["youtube"].get(pid, {}).get("state")


class Uploading(WithGoogle):
    def test_youtube_is_off_until_the_queue_switches_it_on(self):
        self.assertEqual(self.up_sweep(self.yq(("sc-1", "small-change", 0.5, True), enabled=False)), [])
        self.assertEqual((self.g.calls, self.ledger["youtube"]), ([], {}))
        q = self.yq(("sc-1", "small-change", 0.5, True))
        del q["youtube"]
        self.assertEqual(self.up_sweep(q), [])
        self.assertEqual(self.g.calls, [])

    def test_a_due_film_goes_up_public_with_its_title_description_tags_and_the_ai_label(self):
        needs = self.up_sweep(self.yq(("sc-1", "small-change", 0.5, True)))
        self.assertEqual(needs, [])
        video = self.g.videos["UUsmall"][0]
        self.assertEqual(video["bytes"], FILM)
        self.assertEqual(video["declared"], (str(len(FILM)), "video/mp4"))
        self.assertEqual(video["meta"]["snippet"], {"title": "Title of sc-1", "description": "About sc-1.\n\nAnimated with AI tools.",
                                                    "tags": ["money", "comedy"], "categoryId": "24"})
        self.assertEqual(video["meta"]["status"], {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True})
        entry = self.ledger["youtube"]["sc-1"]
        self.assertEqual((entry["state"], entry["link"]), ("published", "https://www.youtube.com/shorts/" + video["id"]))
        self.assertEqual(self.ledger["channels"]["small-change"]["state"], "ok")
        session = next(iter(self.g.sessions.values()))
        self.assertEqual(session["query"], {"uploadType": "resumable", "part": "snippet,status"})

    def test_each_show_uploads_in_its_own_category(self):
        self.up_sweep(self.yq(("ds-1", "dead-simple", 0.5, True)))
        self.assertEqual(self.g.videos["UUdead"][0]["meta"]["snippet"]["categoryId"], "27")

    def test_a_second_run_uploads_nothing(self):
        q = self.yq(("sc-1", "small-change", 0.5, True))
        for _ in range(3):
            self.up_sweep(q)
        self.assertEqual(self.g.up(), ["Title of sc-1"])
        self.assertEqual(len(self.g.sessions), 1)

    def test_each_channel_uploads_one_film_a_run_oldest_first(self):
        q = self.yq(("sc-new", "small-change", 1, True), ("sc-old", "small-change", 6, True), ("ds-1", "dead-simple", 1, True))
        self.up_sweep(q)
        self.assertEqual((self.g.up(), self.g.up("UUdead")), (["Title of sc-old"], ["Title of ds-1"]))
        self.up_sweep(q)
        self.assertEqual(self.g.up(), ["Title of sc-new", "Title of sc-old"])

    def test_a_film_not_yet_due_or_not_approved_stays_put(self):
        needs = self.up_sweep(self.yq(("sc-later", "small-change", -2, True), ("ds-held", "dead-simple", 1, False)))
        self.assertEqual((needs, self.g.calls, self.ledger["youtube"]), ([], [], {}))

    def test_a_film_already_on_the_channel_is_recorded_and_not_uploaded_again(self):
        q = self.yq(("sc-1", "small-change", 0.5, True))
        self.g.videos["UUsmall"].append({"id": "Vhand", "title": "Title of sc-1 ", "privacy": "public"})    # dragged in by hand, or a lost ledger
        self.assertEqual(self.up_sweep(q), [])
        entry = self.ledger["youtube"]["sc-1"]
        self.assertEqual((entry["state"], entry["video"], entry["note"]), ("published", "Vhand", "found on the channel"))
        self.assertEqual(self.g.sessions, {})

    def test_an_upload_that_comes_back_private_locks_youtube_until_a_person_clears_it(self):
        self.g.lock_private = True
        q = self.yq(("ds-1", "dead-simple", 1, True), ("sc-1", "small-change", 1, True), ("sc-2", "small-change", 0.5, True))
        needs = self.up_sweep(q)
        self.assertEqual(len(needs), 1)
        self.assertIn("locked private", needs[0])
        self.assertIn("audit", needs[0])
        self.assertEqual((self.ystate("ds-1"), self.ystate("sc-1")), ("locked", None))            # it stopped at the first one
        self.assertEqual(len(self.g.sessions), 1)
        again = self.up_sweep(q)
        self.assertIn("youtube: off since", again[0])
        self.assertEqual(len(self.g.sessions), 1)
        self.g.lock_private = False
        del self.ledger["youtube_lock"]                                                           # the audit passed and a person cleared it
        self.assertEqual(self.up_sweep(q), [])
        self.assertEqual((self.ystate("sc-1"), self.ystate("ds-1")), ("published", "locked"))

    def test_a_revoked_token_flags_that_channel_and_the_others_still_upload(self):
        self.g.revoked.add(REFRESH["small-change"])
        needs = self.up_sweep(self.yq(("sc-1", "small-change", 1, True), ("ds-1", "dead-simple", 1, True)))
        self.assertEqual(len(needs), 1)
        self.assertIn("small-change: YouTube token problem", needs[0])
        self.assertEqual((self.ledger["channels"]["small-change"]["state"], self.ystate("sc-1"), self.ystate("ds-1")), ("token", None, "published"))

    def test_a_token_saved_under_the_wrong_show_uploads_nothing(self):
        self.env["YT_TOKEN_SMALL_CHANGE"] = REFRESH["dead-simple"]
        needs = self.up_sweep(self.yq(("sc-1", "small-change", 1, True)))
        self.assertIn("another channel, expected @smallchangetavern", needs[0])
        self.assertEqual((self.g.sessions, self.g.up(), self.g.up("UUdead")), ({}, [], []))

    def test_a_missing_token_or_client_is_reported_and_nothing_is_tried(self):
        q = self.yq(("sc-1", "small-change", 1, True))
        del self.env["YT_TOKEN_SMALL_CHANGE"]
        self.assertEqual(self.up_sweep(q), ["small-change: no YouTube token in YT_TOKEN_SMALL_CHANGE"])
        del self.env["YT_CLIENT_SECRET"]
        self.assertIn("no client id or secret", self.up_sweep(q)[0])
        self.assertEqual(self.g.calls, [])

    def test_the_daily_quota_waits_for_the_next_run_without_a_strike(self):
        q = self.yq(("sc-1", "small-change", 1, True))
        self.g.start_error = (403, "quotaExceeded", "The request cannot be completed because you have exceeded your quota.")
        self.assertEqual(self.up_sweep(q), [])
        self.assertEqual((self.ystate("sc-1"), self.ledger["youtube"]["sc-1"].get("attempts")), ("waiting", None))
        self.assertEqual(self.up_sweep(q), [])
        self.assertEqual(self.ystate("sc-1"), "published")

    def test_a_film_youtube_refuses_fails_once_then_is_held_for_a_person(self):
        q = self.yq(("sc-1", "small-change", 1, True))
        self.g.start_error = (400, "invalidTitle", "The request metadata specifies an invalid video title.")
        self.assertEqual(self.up_sweep(q), [])
        self.assertEqual(self.ystate("sc-1"), "failed")
        self.g.start_error = (400, "invalidTitle", "The request metadata specifies an invalid video title.")
        needs = self.up_sweep(q)
        self.assertIn("failed 2 times and is held", needs[0])
        self.assertEqual(self.up_sweep(q), [])                                  # held films are left alone
        self.assertEqual(self.g.up(), [])

    def test_a_film_that_cannot_be_fetched_waits_and_one_that_is_empty_counts_as_a_failure(self):
        q = self.yq(("missing", "small-change", 1, True), ("tiny", "dead-simple", 1, True))
        self.assertEqual(self.up_sweep(q), [])
        self.assertEqual((self.ystate("missing"), self.ystate("tiny")), ("waiting", "failed"))
        self.assertEqual(self.g.sessions, {})
        self.assertEqual([f for f in os.listdir(tempfile.gettempdir()) if f.endswith(".mp4") and os.path.getsize(os.path.join(tempfile.gettempdir(), f)) == 4], [])

    def test_films_dated_before_the_switch_date_are_left_alone(self):
        q = self.yq(("sc-old", "small-change", 24 * 5, True), ("sc-1", "small-change", 1, True), since="2026-12-08")
        self.assertEqual(self.up_sweep(q), [])
        self.assertEqual((self.ystate("sc-old"), self.ystate("sc-1")), (None, "published"))

    def test_a_slot_missed_by_most_of_a_day_is_reported_and_never_uploaded_late(self):
        needs = self.up_sweep(self.yq(("sc-late", "small-change", 30, True)))
        self.assertIn("missed its slot", needs[0])
        self.assertEqual((self.ystate("sc-late"), self.g.calls), ("missed", []))
        self.assertEqual(self.up_sweep(self.yq(("sc-late", "small-change", 30, True))), [])

    def test_google_being_down_is_not_a_strike_and_not_an_upload(self):
        dead = youtube.Google(api="http://127.0.0.1:9", oauth="http://127.0.0.1:9", timeout=2)
        self.assertEqual(self.up_sweep(self.yq(("sc-1", "small-change", 1, True)), google=dead), [])
        self.assertEqual((self.ystate("sc-1"), self.ledger["youtube"]["sc-1"].get("attempts")), ("waiting", None))

    def test_no_secret_reaches_a_log_line_the_ledger_or_a_report(self):
        self.g.revoked.add(REFRESH["small-change"])                             # the stand-in echoes the token in its error
        self.g.start_error = (400, "invalidTitle", "bad title for Bearer " + "ya29.access-1-SECRET")
        q = self.yq(("sc-1", "small-change", 1, True), ("ds-1", "dead-simple", 1, True))
        needs = self.up_sweep(q) + self.up_sweep(q)
        everything = json.dumps(self.ledger) + "\n".join(self.log) + "\n".join(needs)
        self.assertIn("YouTube token problem", everything)
        self.assertNotIn("SECRET", everything)
        for method, path, query, auth in self.g.calls:
            self.assertNotIn("SECRET", path + json.dumps(query))

    def test_instagram_and_youtube_keep_separate_books(self):
        q = self.yq(("sc-1", "small-change", 0.5, True))
        self.run_sweep(q)
        self.assertEqual((self.state("sc-1"), self.ystate("sc-1")), ("published", None))
        self.up_sweep(q)
        self.assertEqual((self.state("sc-1"), self.ystate("sc-1")), ("published", "published"))
        self.assertEqual((len(self.ig.posts()), self.g.up()), (1, ["Title of sc-1"]))


class TheYouTubeHalfOfTheQueue(WithGoogle):
    def good(self):
        return {"tz": "America/New_York", "youtube": {"enabled": True, "since": "2026-12-08", "client_id": "YT_CLIENT_ID", "client_secret": "YT_CLIENT_SECRET"},
                "accounts": {"small-change": {"instagram": "smallchangetavern", "secret": "IG_TOKEN_SMALL_CHANGE",
                                              "youtube": {"handle": "@smallchangetavern", "secret": "YT_TOKEN_SMALL_CHANGE", "category": 24}}},
                "posts": [{"id": "small-change-d1", "brand": "small-change", "date": "2026-12-08", "slot": "17:00", "approved": True,
                           "video_url": "https://films.toybox.test/small-change/day-01.mp4", "caption": "He is 300 gold down.\n\n#money",
                           "youtube": {"title": "He is 300 gold down", "description": "A tavern, a tab.", "tags": ["money"]}}]}

    def test_a_sound_queue_has_nothing_against_it_on_or_off(self):
        q = self.good()
        self.assertEqual(publish.check(q), [])
        q["youtube"]["enabled"] = False
        del q["accounts"]["small-change"]["youtube"], q["posts"][0]["youtube"]
        self.assertEqual(publish.check(q), [])

    def test_check_names_every_youtube_fault_once_it_is_on(self):
        q = self.good()
        q["youtube"] = {"enabled": True, "since": "soon", "client_id": "YT_CLIENT_ID"}
        q["accounts"]["small-change"]["youtube"]["handle"] = "smallchangetavern"
        first = q["posts"][0]
        q["posts"] += [dict(first, id="x2", date="2026-12-09", youtube={"title": "t" * 101, "description": "d"}),
                       dict(first, id="x3", date="2026-12-10", youtube={"title": "a <b> c", "description": "d"}),
                       dict(first, id="x4", date="2026-12-11", youtube={"title": "no words"})]
        said = "\n".join(publish.check(q))
        for fault in ("no client_secret secret named", "since is not a date", "handle that starts with @", "x2: YouTube title is 101 characters",
                      "x3: YouTube does not allow < or >", "x4: no YouTube title or description"):
            self.assertIn(fault, said)
        del q["youtube"]["since"]
        self.assertIn("no since date", "\n".join(publish.check(q)))


class Connecting(WithGoogle):
    def connect(self, brand="small-change", **kw):
        saved, said, slept = {}, [], []
        why = youtube.connect(self.yq(), brand, self.env, self.google, saved.__setitem__, log=said.append, sleep=slept.append, **kw)
        return why, saved, "\n".join(said), slept

    def test_a_channel_is_connected_with_a_code_and_its_token_goes_only_to_the_secret(self):
        why, saved, said, slept = self.connect()
        self.assertEqual((why, saved), ("", {"YT_TOKEN_SMALL_CHANGE": REFRESH["small-change"]}))
        self.assertIn("https://www.google.com/device", said)
        self.assertIn("WXYZ-BCDF", said)
        self.assertIn("@smallchangetavern", said)
        self.assertIn("Connected @smallchangetavern", said)
        self.assertNotIn("SECRET", said)
        self.assertEqual((slept, self.g.device_polls), ([5, 5, 5], 3))                # two "not yet" answers, then the token

    def test_picking_the_wrong_channel_stores_nothing_and_the_grant_is_withdrawn(self):
        self.g.device_answer = "1//refresh-stranger-SECRET"
        why, saved, said, _ = self.connect()
        self.assertEqual(saved, {})
        self.assertIn("that was the channel @someoneelse, not @smallchangetavern", why)
        self.assertIn("1//refresh-stranger-SECRET", self.g.revoked)
        self.assertNotIn("SECRET", why + said)

    def test_a_refusal_at_googles_page_stores_nothing(self):
        self.g.device_error = "access_denied"
        why, saved, _, _ = self.connect()
        self.assertEqual(saved, {})
        self.assertIn("refused", why)

    def test_a_code_that_runs_out_stores_nothing(self):
        self.g.pending, self.g.expires_in = 99, 20
        why, saved, _, slept = self.connect()
        self.assertEqual((saved, slept), ({}, [5, 5, 5, 5]))
        self.assertIn("ran out", why)

    def test_being_told_to_slow_down_lengthens_the_wait(self):
        polls = []
        real = self.g.token

        def token(params):
            polls.append(1)
            if len(polls) == 1:
                return 403, {"error": "slow_down"}, {}
            return real(params)

        self.g.token, self.g.pending = token, 0
        why, saved, _, slept = self.connect()
        self.assertEqual((why, slept, list(saved)), ("", [5, 10], ["YT_TOKEN_SMALL_CHANGE"]))

    def test_a_show_with_no_entry_or_a_missing_client_is_said_plainly(self):
        self.assertIn("no YouTube entry", self.connect("nobody")[0])
        del self.env["YT_CLIENT_ID"]
        why, saved, _, _ = self.connect()
        self.assertIn("no client id or secret", why)
        self.assertEqual((saved, self.g.calls), ({}, []))

    def test_a_wrong_client_secret_is_reported_without_showing_it(self):
        self.env["YT_CLIENT_SECRET"] = "GOCSPX-wrong-SECRET"
        self.g.pending = 0
        why, saved, said, _ = self.connect()
        self.assertEqual(saved, {})
        self.assertIn("Google refused", why)
        self.assertNotIn("SECRET", why + said)


class YouTubeFromTheCommandLine(WithGoogle):
    def files(self, hours_ago, enabled=True):
        folder = tempfile.mkdtemp()
        due = (NOW - dt.timedelta(hours=hours_ago)).astimezone(ZoneInfo("America/New_York"))
        q = TheYouTubeHalfOfTheQueue.good(self)
        q["youtube"]["enabled"] = enabled
        q["posts"][0].update(date=due.date().isoformat(), slot=due.strftime("%H:%M"))
        write(os.path.join(folder, "queue.json"), q)
        return ["--queue", os.path.join(folder, "queue.json"), "--ledger", os.path.join(folder, "ledger.json")], os.path.join(folder, "ledger.json")

    def run_main(self, *argv):
        real, fetch = publish.dt.datetime, youtube.fetch_film

        class Clock(real):
            @classmethod
            def now(cls, tz=None):
                return NOW.astimezone(tz) if tz else NOW

        names = {"IG_API": self.root + "/v26.0", "IG_TOKEN_SMALL_CHANGE": TOKENS["small-change"], "YT_API": self.groot, "YT_OAUTH": self.groot,
                 "YT_CLIENT_ID": CLIENT_ID, "YT_CLIENT_SECRET": CLIENT_SECRET, "YT_TOKEN_SMALL_CHANGE": REFRESH["small-change"]}
        old = {k: os.environ.get(k) for k in names}
        os.environ.update(names)
        publish.dt.datetime = Clock
        youtube.fetch_film = lambda url, **kw: fetch(self.groot + "/films/" + url.rsplit("/", 1)[-1], **kw)   # the https address, served here
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = publish.main(list(argv))
        finally:
            publish.dt.datetime, youtube.fetch_film = real, fetch
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        return code, out.getvalue()

    def test_one_sweep_posts_the_reel_and_uploads_the_short(self):
        args, ledger = self.files(0.5)
        code, said = self.run_main("sweep", *args)
        self.assertEqual(code, 0)
        self.assertIn("PUBLISHED small-change-d1 https://www.instagram.com/reel/", said)
        self.assertIn("YOUTUBE PUBLISHED small-change-d1 https://www.youtube.com/shorts/", said)
        book = json.loads(read(ledger))
        self.assertEqual((book["posts"]["small-change-d1"]["state"], book["youtube"]["small-change-d1"]["state"]), ("published", "published"))
        self.assertEqual(self.g.videos["UUsmall"][0]["bytes"], FILM)
        code, said = self.run_main("sweep", *args)
        self.assertEqual((code, said, len(self.ig.posts()), len(self.g.up())), (0, "", 1, 1))
        self.assertNotIn("SECRET", read(ledger))

    def test_with_youtube_off_the_same_sweep_touches_only_instagram(self):
        args, ledger = self.files(0.5, enabled=False)
        code, said = self.run_main("sweep", *args)
        self.assertEqual((code, self.g.calls), (0, []))
        self.assertEqual(json.loads(read(ledger))["youtube"], {})

    def test_a_locked_upload_turns_the_run_red(self):
        args, ledger = self.files(0.5)
        self.g.lock_private = True
        code, said = self.run_main("sweep", *args)
        self.assertEqual(code, 1)
        self.assertIn("NEEDS A PERSON", said)
        self.assertIn("locked private", said)
        self.assertEqual(json.loads(read(ledger))["posts"]["small-change-d1"]["state"], "published")      # Instagram is not held back by it

    def test_connect_from_the_command_line_saves_the_secret_and_says_so(self):
        args, _ = self.files(-3)
        saved, real = {}, publish.gh_secret
        publish.gh_secret = saved.__setitem__
        youtube_sleep, youtube.time.sleep = youtube.time.sleep, lambda s: None
        try:
            code, said = self.run_main("connect", "--brand", "small-change", *args)
            self.assertEqual((code, saved), (0, {"YT_TOKEN_SMALL_CHANGE": REFRESH["small-change"]}))
            self.assertIn("WXYZ-BCDF", said)
            self.assertNotIn("SECRET", said)
            self.g.device_error = "access_denied"
            code, said = self.run_main("connect", "--brand", "small-change", *args)
            self.assertEqual(code, 1)
            self.assertIn("NOT CONNECTED", said)
        finally:
            publish.gh_secret, youtube.time.sleep = real, youtube_sleep


if __name__ == "__main__":
    unittest.main()
