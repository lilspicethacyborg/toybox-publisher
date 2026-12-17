#!/usr/bin/env python3
"""Toybox publisher: posts each approved film to its Instagram account and its YouTube channel at its slot.

    python3 publish.py check            # is queue.json sound? (--online also asks each film's address)
    python3 publish.py plan --days 7    # what would go out, and when. Posts nothing.
    python3 publish.py sweep            # post whatever is due and not yet out. Safe to run twice.
    python3 publish.py refresh          # renew every Instagram token and save it back as a secret
    python3 publish.py connect --brand small-change    # connect that show's YouTube channel with a code
    python3 publish.py stats            # read views, likes and comments into stats.json
    python3 publish.py calendar         # write calendar.html: every show by day, and the numbers
    python3 publish.py keys             # does every account have a key that covers it? Posts nothing
    python3 publish.py start --from 2026-12-19     # move every film not yet out so day 1 falls on that date
    python3 publish.py approve --day 1             # approve films (also --brand, --id, --all); only films that are online

Standard library only. Tokens come from environment variables named in queue.json and are never printed,
logged or written to a file here. Instagram's API: Instagram Login, graph.instagram.com, v26.0 (checked 7 Dec 2026),
and Unified Login, graph.facebook.com, for apps made after Meta stopped offering Instagram Login to new apps
(added 13 Dec 2026). The key itself says which: one that begins IG is Instagram Login.
YouTube lives in youtube.py and stays off until queue.json switches it on; numbers and the calendar live in report.py.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import report  # noqa: E402
import youtube  # noqa: E402

API = "https://graph.instagram.com/v26.0"            # Instagram Login: one token per account, begins IG, lasts 60 days
FB_API = "https://graph.facebook.com/v26.0"          # Unified Login: a business portfolio's system-user token
REFRESH = "https://graph.instagram.com/refresh_access_token"
CAPTION_MAX, TAGS_MAX = 2200, 30
TOKEN_ERRORS = {190}                       # OAuthException: expired, revoked or malformed
LIMIT_ERRORS = {4, 9, 17, 32, 613}         # rate and publishing limits: wait, do not count a failure
MAX_ATTEMPTS = 2                           # a post that fails twice is held for a person
MAX_LATE_HOURS = 20                        # older than this is "missed": never posted on its own


class ApiError(Exception):
    def __init__(self, message, code=None, status=None):
        super().__init__(message)
        self.code, self.status = code, status


def unified(token):
    return not str(token).startswith("IG")


def scrub(text, secrets):
    """No token ever reaches a log line: every secret value is cut out of the text."""
    text = re.sub(r"access_token=[^&\s\"']+", "access_token=***", str(text))
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


class Http:
    """One call to the API. The token rides in the Authorization header, never in the address."""

    def __init__(self, base=None, timeout=45, fb_base=None):
        self.base = (base or os.environ.get("IG_API") or API).rstrip("/")
        self.fb_base = (fb_base or os.environ.get("FB_API") or FB_API).rstrip("/")
        self.timeout = timeout

    def base_for(self, token):
        """Meta hands out two kinds of key. One made with Instagram Login begins IG and is used at graph.instagram.com.
        Any other is a Unified Login key, a business portfolio's system user, and is used at graph.facebook.com."""
        return self.base if unified(token) is False else self.fb_base

    def call(self, method, path, token, params=None, base=None):
        url = (base or self.base) + path
        data = None
        if method == "GET" and params:
            url += "?" + urllib.parse.urlencode(params)
        elif method == "POST":
            data = urllib.parse.urlencode(params or {}).encode()
        req = urllib.request.Request(url, data=data, method=method, headers={"Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            try:
                err = json.loads(body).get("error", {})
            except ValueError:
                err = {}
            raise ApiError(scrub(err.get("message") or body[:200] or e.reason, [token]), err.get("code"), e.code) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise ApiError(scrub("network: %s" % getattr(e, "reason", e), [token]), "NETWORK", None) from None


# ---------------------------------------------------------------- the queue and the ledger

def load_queue(path):
    with open(path, encoding="utf-8") as f:
        q = json.load(f)
    for p in q["posts"]:
        zone = ZoneInfo(p.get("tz") or q.get("tz") or "America/New_York")
        h, m = [int(x) for x in p["slot"].split(":")]
        p["due"] = dt.datetime.combine(dt.date.fromisoformat(p["date"]), dt.time(h, m), zone)
    return q


def load_ledger(path):
    if not os.path.exists(path):
        return {"posts": {}, "accounts": {}, "youtube": {}, "channels": {}}
    with open(path, encoding="utf-8") as f:
        led = json.load(f)
    for book in ("posts", "accounts", "youtube", "channels"):
        led.setdefault(book, {})
    return led


def save_ledger(path, ledger):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def check(q, online=False, opener=None):
    """Every reason the queue is not fit to run. An empty list means go."""
    bad, seen, days = [], set(), set()
    accounts = q.get("accounts", {})
    for p in q.get("posts", []):
        pid = p.get("id", "?")
        for key in ("id", "brand", "date", "slot", "video_url", "caption"):
            if not p.get(key):
                bad.append("%s: no %s" % (pid, key))
        if pid in seen:
            bad.append("%s: id used twice" % pid)
        seen.add(pid)
        if (p.get("brand"), p.get("date")) in days:
            bad.append("%s: second post for %s on %s" % (pid, p.get("brand"), p.get("date")))
        days.add((p.get("brand"), p.get("date")))
        if p.get("brand") not in accounts:
            bad.append("%s: brand %s has no account entry" % (pid, p.get("brand")))
        if not str(p.get("video_url", "")).startswith("https://"):
            bad.append("%s: film address is not https" % pid)
        elif urllib.parse.urlsplit(p["video_url"]).hostname.endswith((".invalid", ".example", "example.com")):
            bad.append("%s: film address is a placeholder" % pid)
        cap = p.get("caption", "")
        if len(cap) > CAPTION_MAX:
            bad.append("%s: caption is %d characters, limit %d" % (pid, len(cap), CAPTION_MAX))
        if len(re.findall(r"#\w+", cap)) > TAGS_MAX:
            bad.append("%s: more than %d hashtags" % (pid, TAGS_MAX))
        if "\u2014" in cap:
            bad.append("%s: em-dash in caption" % pid)
        if online and str(p.get("video_url", "")).startswith("https://"):
            try:
                req = urllib.request.Request(p["video_url"], method="HEAD")
                with (opener or urllib.request.urlopen)(req, timeout=30) as r:
                    kind, size = r.headers.get("Content-Type", ""), int(r.headers.get("Content-Length") or 0)
                if "video" not in kind and "octet-stream" not in kind:
                    bad.append("%s: film address answers with %s, not a video" % (pid, kind or "no type"))
                if size and size > 300 * 1024 * 1024:
                    bad.append("%s: film is over 300 MB" % pid)
            except Exception as e:  # any failure to reach the film is a reason not to run
                bad.append("%s: film address cannot be reached (%s)" % (pid, type(e).__name__))
    for brand, a in accounts.items():
        if not a.get("instagram") or not a.get("secret"):
            bad.append("%s: account entry needs instagram and secret" % brand)
    return bad + youtube.check(q)


def same_caption(a, b):
    def norm(s):
        return re.sub(r"\s+", " ", s or "").strip()[:140]
    return bool(norm(a)) and norm(a) == norm(b)


# ---------------------------------------------------------------- one post

def account_id(http, token, acct):
    """The id of the Instagram account named in the queue, if this key may post to it. Raises WRONG if it may not.
    An Instagram Login key is one account. A Unified Login key covers the accounts its business portfolio assigned."""
    want, base = acct["instagram"].lower(), http.base_for(token)
    if not unified(token):
        me = http.call("GET", "/me", token, {"fields": "user_id,username"})
        if me.get("username", "").lower() != want:
            raise ApiError("token belongs to another account, expected @%s" % acct["instagram"], code="WRONG")
        return me["user_id"]
    if acct.get("ig_id"):
        covered = [{"id": str(acct["ig_id"])}]
    else:
        covered = http.call("GET", "/me/assigned_instagram_accounts", token, {"fields": "id,username", "limit": "100"}, base=base).get("data", [])
    for a in covered:
        name = a.get("username") or http.call("GET", "/%s" % a["id"], token, {"fields": "username"}, base=base).get("username", "")
        if name.lower() == want:
            return str(a["id"])
    raise ApiError("token does not cover the account @%s" % acct["instagram"], code="WRONG")


def post_one(http, token, ig_id, post, entry, wait=300, every=60, sleep=time.sleep, now=None, base=None):
    """Move one film as far as it will go, writing each step into `entry` as it happens, so a container made
    before a failure is not lost. Returns the entry. Raises ApiError on a refusal."""
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    if not entry.get("container"):
        # the ledger may have been lost after a post went out: ask the account before posting again
        recent = http.call("GET", "/%s/media" % ig_id, token, {"fields": "id,caption,permalink,timestamp", "limit": "12"}, base=base)
        for m in recent.get("data", []):
            if same_caption(m.get("caption"), post["caption"]):
                entry.update(state="published", media=m["id"], link=m.get("permalink", ""), at=stamp, note="found on the account")
                return entry
        made = http.call("POST", "/%s/media" % ig_id, token, {
            "media_type": "REELS", "video_url": post["video_url"], "caption": post["caption"],
            "share_to_feed": "true", "is_ai_generated": "true" if post.get("ai", True) else "false"}, base=base)
        entry.update(state="processing", container=made["id"], started=stamp)
    waited = 0
    while True:
        status = http.call("GET", "/%s" % entry["container"], token, {"fields": "status_code"}, base=base).get("status_code")
        if status == "FINISHED":
            done = http.call("POST", "/%s/media_publish" % ig_id, token, {"creation_id": entry["container"]}, base=base)
            entry.update(state="published", media=done["id"], at=stamp)
            try:
                entry["link"] = http.call("GET", "/%s" % done["id"], token, {"fields": "permalink"}, base=base).get("permalink", "")
            except ApiError:
                entry["link"] = ""      # the post is out; the link can be read later
            return entry
        if status == "PUBLISHED":
            entry.update(state="published", at=stamp, note="container already published")
            return entry
        if status in ("ERROR", "EXPIRED"):
            raise ApiError("Instagram could not use the film (%s)" % status, code="FILM")
        if waited >= wait:
            return entry                                # still processing: the next run picks the same container up
        sleep(every)
        waited += every


def sweep(q, ledger, env, http, now=None, save=lambda: None, log=print, wait=300, every=60, sleep=time.sleep):
    """Post what is due. One film per account per run, oldest first. Returns the things a person must look at."""
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    secrets = [env.get(a.get("secret", "")) for a in q["accounts"].values()] + [env.get(report.SHARED_KEY)]
    needs = []
    for brand in sorted(q["accounts"]):
        acct = q["accounts"][brand]
        due = sorted((p for p in q["posts"] if p["brand"] == brand and p.get("approved") and p["due"] <= now
                      and ledger["posts"].get(p["id"], {}).get("state") not in ("published", "held", "missed")),
                     key=lambda p: p["due"])
        fresh = []
        for p in due:
            started = ledger["posts"].get(p["id"], {}).get("container")
            if not started and (now - p["due"]).total_seconds() > MAX_LATE_HOURS * 3600:
                ledger["posts"][p["id"]] = {"state": "missed", "at": stamp, "brand": brand}
                needs.append("%s: missed its slot by more than %d hours, not posted" % (p["id"], MAX_LATE_HOURS))
                log("MISSED %s" % p["id"])
            else:
                fresh.append(p)
        save()
        if not fresh:
            continue
        post, token = fresh[0], report.token_for(acct, env)
        entry = dict(ledger["posts"].get(post["id"], {}), brand=brand)
        if not token:
            needs.append("%s: no token in %s or %s" % (brand, acct["secret"], report.SHARED_KEY))
            log("NO TOKEN %s" % brand)
            continue
        try:
            post_one(http, token, account_id(http, token, acct), post, entry, wait, every, sleep, now, base=http.base_for(token))
            ledger["accounts"][brand] = {"state": "ok", "at": stamp}
            log("%s %s %s" % (entry["state"].upper(), post["id"], entry.get("link", "")))
        except ApiError as e:
            why = scrub(e, secrets)
            if e.code in TOKEN_ERRORS or e.code == "WRONG":
                ledger["accounts"][brand] = {"state": "token", "at": stamp, "why": why}
                needs.append("%s: token problem (%s)" % (brand, why))
            elif e.code in LIMIT_ERRORS or e.code == "NETWORK" or (e.status or 0) >= 500:
                entry.update(state=entry.get("state", "waiting"), last=why)        # try again next run, no strike
            else:
                tries = entry.get("attempts", 0) + 1
                entry = {"brand": brand, "attempts": tries, "last": why, "state": "held" if tries >= MAX_ATTEMPTS else "failed"}
                if tries >= MAX_ATTEMPTS:
                    needs.append("%s: failed %d times and is held (%s)" % (post["id"], tries, why))
            log("PROBLEM %s: %s" % (post["id"], why))
        if len(entry) > 1:
            ledger["posts"][post["id"]] = entry
        save()
    return needs


def plan(q, ledger, now, days=7):
    """The next days of posts as lines of text. Touches nothing."""
    end, lines = now + dt.timedelta(days=days), []
    for p in sorted(q["posts"], key=lambda p: (p["due"], p["brand"])):
        state = ledger["posts"].get(p["id"], {}).get("state")
        if state == "published" or p["due"] > end:
            continue
        mark = state or ("due now" if p["due"] <= now else "queued") if p.get("approved") else "NOT APPROVED"
        first = p["caption"].strip().splitlines()[0][:60]
        lines.append("%s  %-18s @%-22s %-12s %s | %s" % (p["due"].strftime("%a %d %b %I:%M %p"), p["brand"],
                     q["accounts"].get(p["brand"], {}).get("instagram", "?"), mark, p["video_url"].rsplit("/", 2)[-2] + "/" + p["video_url"].rsplit("/", 1)[-1], first))
    return lines


def refresh(q, env, http, write, log=print):
    """Renew each token (good for 60 days from now) and hand it to `write(name, value)`. Prints names only."""
    failed = []
    for brand in sorted(q["accounts"]):
        name = q["accounts"][brand]["secret"]
        token = env.get(name)
        if not token:
            continue
        if unified(token):          # a portfolio's system-user key is renewed by nobody: it lasts until it is revoked
            log("%s is a portfolio key and needs no renewal" % name)
            continue
        try:
            new = http.call("GET", "", token, {"grant_type": "ig_refresh_token", "access_token": token}, base=os.environ.get("IG_REFRESH") or REFRESH)
            write(name, new["access_token"])
            log("renewed %s, good for %d days" % (name, int(new.get("expires_in", 0)) // 86400))
        except Exception as e:
            failed.append(name)
            log("COULD NOT RENEW %s: %s" % (name, scrub(e, [token])))
    return failed


def load_json(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def gh_secret(name, value):
    """Save a secret on the repository through GitHub's own tool. The value goes in on standard input."""
    subprocess.run(["gh", "secret", "set", name, "--repo", os.environ["GITHUB_REPOSITORY"]], input=value.encode(), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- getting the queue ready to go

OUT_STATES = ("published", "processing", "locked")


def out_already(ledger, pid):
    """True if this film has gone out, or started to, on either platform. Such a film keeps its date."""
    for book in ("posts", "youtube"):
        e = ledger.get(book, {}).get(pid, {})
        if e.get("state") in OUT_STATES or e.get("container") or e.get("video"):
            return True
    return False


def start(raw, ledger, first):
    """Move every film that is not out yet so that its show's day 1 falls on `first` (a date) and day N on
    first + N - 1, at the same slot. Films already out keep their dates. Returns (moved, kept) counts.
    A film with no day number keeps its distance from its show's earliest film."""
    earliest = {}
    for p in raw["posts"]:
        d = dt.date.fromisoformat(p["date"])
        earliest[p["brand"]] = min(earliest.get(p["brand"], d), d)
    moved = kept = 0
    for p in raw["posts"]:
        if out_already(ledger, p["id"]):
            kept += 1
            continue
        if p.get("day"):
            offset = int(p["day"]) - 1
        else:
            offset = (dt.date.fromisoformat(p["date"]) - earliest[p["brand"]]).days
        new = (first + dt.timedelta(days=offset)).isoformat()
        if new != p["date"]:
            p["date"] = new
            moved += 1
    raw["started"] = first.isoformat()
    return moved, kept


def film_online(url, opener=None):
    """True if the film's address answers with a video. Asks for the headers only."""
    try:
        req = urllib.request.Request(url, method="HEAD")
        with (opener or urllib.request.urlopen)(req, timeout=30) as r:
            kind = r.headers.get("Content-Type", "")
        return "video" in kind or "octet-stream" in kind
    except Exception:
        return False


def approve(raw, pick, online=film_online):
    """Mark the films that `pick(post)` chooses as approved, but only those whose film answers online, so a
    film that was never uploaded is not approved by mistake. Returns (approved ids, skipped ids)."""
    done, skipped = [], []
    for p in raw["posts"]:
        if not pick(p) or p.get("approved"):
            continue
        if online(p["video_url"]):
            p["approved"] = True
            done.append(p["id"])
        else:
            skipped.append(p["id"])
    return done, skipped


def keys(q, env, http, log=print):
    """Say, for every account, whether it has an Instagram key and whether that key covers it. Posts nothing.
    Returns the accounts that are not ready."""
    secrets = [env.get(a.get("secret", "")) for a in q["accounts"].values()] + [env.get(report.SHARED_KEY)]
    missing = []
    for brand in sorted(q["accounts"]):
        acct = q["accounts"][brand]
        token = report.token_for(acct, env)
        yt = (acct.get("youtube") or {}).get("secret")
        yt_note = "YouTube connected" if yt and env.get(yt) else "YouTube not connected"
        if not token:
            missing.append(brand)
            log("NO KEY      %-18s @%s (%s)" % (brand, acct["instagram"], yt_note))
            continue
        try:
            account_id(http, token, acct)
            log("READY       %-18s @%s (%s)" % (brand, acct["instagram"], yt_note))
        except ApiError as e:
            missing.append(brand)
            log("NOT COVERED %-18s @%s: %s (%s)" % (brand, acct["instagram"], scrub(e, secrets), yt_note))
    return missing


def save_queue(path, raw):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f, indent=1, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def picker(day=None, brand=None, ids=None, everything=False):
    wanted = set(x.strip() for x in (ids or "").split(",") if x.strip())
    def pick(p):
        if everything:
            return True
        if wanted and p["id"] not in wanted:
            return False
        if day and int(p.get("day") or 0) != int(day):
            return False
        if brand and p["brand"] != brand:
            return False
        return bool(wanted or day or brand)
    return pick


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=["check", "plan", "sweep", "refresh", "connect", "stats", "calendar", "keys", "start", "approve"])
    ap.add_argument("--queue", default=os.path.join(HERE, "queue.json"))
    ap.add_argument("--ledger", default=os.path.join(HERE, "ledger.json"))
    ap.add_argument("--stats", default=os.path.join(HERE, "stats.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "calendar.html"))
    ap.add_argument("--brand", help="for connect: the show whose YouTube channel is being connected")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--online", action="store_true")
    ap.add_argument("--from", dest="first", help="for start: the date day 1 falls on (default: tomorrow in New York)")
    ap.add_argument("--day", type=int, help="for approve: every film for this day number")
    ap.add_argument("--id", dest="ids", help="for approve: film ids, separated by commas")
    ap.add_argument("--all", action="store_true", help="for approve: every film that is online")
    a = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    if a.what in ("start", "approve"):          # these two change queue.json itself, and nothing on any account
        with open(a.queue, encoding="utf-8") as f:
            raw = json.load(f)
        if a.what == "start":
            zone = ZoneInfo(raw.get("tz") or "America/New_York")
            first = dt.date.fromisoformat(a.first) if a.first else now.astimezone(zone).date() + dt.timedelta(days=1)
            moved, kept = start(raw, load_ledger(a.ledger), first)
            save_queue(a.queue, raw)
            print("day 1 is now %s: %d films moved, %d already out kept their dates" % (first.isoformat(), moved, kept))
            return 0
        done, skipped = approve(raw, picker(a.day, a.brand, a.ids, a.all))
        save_queue(a.queue, raw)
        print("approved %d: %s" % (len(done), ", ".join(done) or "none"))
        if skipped:
            print("NOT approved, film not online yet: " + ", ".join(skipped))
        return 0
    q = load_queue(a.queue)
    if a.what == "keys":
        return 1 if keys(q, os.environ, Http()) else 0
    if a.what == "refresh":         # tokens are renewed whatever state the queue is in
        return 1 if refresh(q, os.environ, Http(), gh_secret) else 0
    if a.what == "connect":         # a channel can be connected before YouTube is switched on
        why = youtube.connect(q, a.brand or "", os.environ, youtube.Google(), gh_secret)
        if why:
            print("NOT CONNECTED: " + why)
        return 1 if why else 0
    if a.what in ("stats", "calendar"):         # reading numbers and drawing the page change nothing on any account
        ledger, old = load_ledger(a.ledger), load_json(a.stats)
        if a.what == "stats":
            old = report.gather(q, ledger, os.environ, Http(), youtube.Google(), youtube.numbers, now, old)
            save_ledger(a.stats, old)
            print("numbers read for %d films" % len(old["posts"]))
            return 0
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(report.calendar(q, ledger, old, now))
        print("wrote " + a.out)
        return 0
    if a.what == "plan":            # the plan is shown even when the queue is not ready, with the reasons under it
        print("\n".join(plan(q, load_ledger(a.ledger), now, a.days)) or "nothing queued")
    bad = check(q, online=a.online and a.what == "check")
    if bad:
        print("\n".join(["queue.json is not fit to run:"] + ["  " + b for b in bad]))
        return 2
    if a.what == "plan":
        return 0
    if a.what == "check":
        print("queue.json is sound: %d posts, %d accounts" % (len(q["posts"]), len(q["accounts"])))
        return 0
    ledger = load_ledger(a.ledger)
    keep = lambda: save_ledger(a.ledger, ledger)        # noqa: E731
    needs = sweep(q, ledger, os.environ, Http(), now, save=keep)
    needs += youtube.sweep(q, ledger, os.environ, youtube.Google(), now, save=keep)
    save_ledger(a.ledger, ledger)
    if needs:
        print("\nNEEDS A PERSON:\n" + "\n".join("  " + n for n in needs))
    return 1 if needs else 0


if __name__ == "__main__":
    sys.exit(main())
