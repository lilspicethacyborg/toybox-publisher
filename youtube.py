"""YouTube for the Toybox publisher: each approved film goes up as a Short on its channel at its slot.

Off until queue.json says "youtube": {"enabled": true, "since": "YYYY-MM-DD"}. Google keeps every upload from an
unaudited API project locked private, so this stays off until the project has passed Google's audit. If an upload
asked to be public and came back private, that is the lock: the publisher writes it in the ledger and uploads
nothing more to YouTube until a person clears it. Films dated before "since" are left alone.

A channel is connected with a code, not a pasted token: `connect` shows a short code, the owner types it at
google.com/device and picks the channel, and the channel's refresh token goes straight into the repository's
secrets. It is never printed.

Standard library only. A channel's refresh token, and the project's client id and secret, come from environment
variables named in queue.json. None of them is printed, logged or written to a file here.
YouTube Data API v3: resumable upload, videos.insert; OAuth 2.0 for limited-input devices (checked 13 Dec 2026).
"""
import datetime as dt
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://www.googleapis.com"
OAUTH = "https://oauth2.googleapis.com"
SCOPE = "https://www.googleapis.com/auth/youtube"       # the one scope the code flow allows that can upload
MAX_ATTEMPTS = 2
MAX_LATE_HOURS = 20
TITLE_MAX, DESCRIPTION_MAX = 100, 5000
TOKEN_REASONS = {"invalid_grant", "WRONG", "authError", "UNAUTHENTICATED", "invalid_client", "unauthorized_client"}
WAIT_REASONS = {"quotaExceeded", "rateLimitExceeded", "userRateLimitExceeded", "uploadLimitExceeded", "NETWORK"}
DONE = ("published", "held", "missed", "locked")


class YouTubeError(Exception):
    def __init__(self, message, reason=None, status=None):
        super().__init__(message)
        self.reason, self.status = reason, status


def scrub(text, secrets):
    text = str(text)
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


class Google:
    """Calls to Google. Every answer is JSON; every refusal becomes a YouTubeError with Google's own reason."""

    def __init__(self, api=None, oauth=None, timeout=120):
        self.api = (api or os.environ.get("YT_API") or API).rstrip("/")
        self.oauth = (oauth or os.environ.get("YT_OAUTH") or OAUTH).rstrip("/")
        self.timeout = timeout

    def _send(self, req, secrets=()):
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read().decode() or "{}"
                return json.loads(body), dict(r.headers)
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            reason, message = None, body[:200] or str(e.reason)
            try:
                err = json.loads(body).get("error", {})
                if isinstance(err, dict):
                    message = err.get("message", message)
                    reason = (err.get("errors") or [{}])[0].get("reason") or err.get("status")
                else:                                   # the token endpoint answers {"error": "invalid_grant"}
                    reason, message = err, json.loads(body).get("error_description", err)
            except ValueError:
                pass
            raise YouTubeError(scrub(message, secrets), reason, e.code) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise YouTubeError(scrub("network: %s" % getattr(e, "reason", e), secrets), "NETWORK", None) from None

    def _form(self, path, fields, secrets=()):
        req = urllib.request.Request(self.oauth + path, data=urllib.parse.urlencode(fields).encode(), method="POST")
        return self._send(req, secrets)[0]

    def access_token(self, client_id, client_secret, refresh_token):
        return self._form("/token", {"client_id": client_id, "client_secret": client_secret, "refresh_token": refresh_token,
                                     "grant_type": "refresh_token"}, [client_secret, refresh_token])["access_token"]

    def device_code(self, client_id):
        return self._form("/device/code", {"client_id": client_id, "scope": SCOPE})

    def device_token(self, client_id, client_secret, device_code):
        return self._form("/token", {"client_id": client_id, "client_secret": client_secret, "device_code": device_code,
                                     "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, [client_secret, device_code])

    def revoke(self, token):
        return self._form("/revoke", {"token": token}, [token])

    def get(self, path, token, params):
        req = urllib.request.Request(self.api + path + "?" + urllib.parse.urlencode(params), headers={"Authorization": "Bearer " + token})
        return self._send(req, [token])[0]

    def upload(self, token, meta, path, size):
        """Two calls: open a resumable session with the film's details, then send the file to the address it gives."""
        start = urllib.request.Request(
            self.api + "/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status", method="POST",
            data=json.dumps(meta).encode(),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=UTF-8",
                     "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"})
        _, headers = self._send(start, [token])
        session = headers.get("Location") or headers.get("location")
        if not session:
            raise YouTubeError("YouTube opened no upload session", "NOSESSION", None)
        with open(path, "rb") as f:
            put = urllib.request.Request(session, data=f, method="PUT",
                                         headers={"Authorization": "Bearer " + token, "Content-Length": str(size), "Content-Type": "video/mp4"})
            return self._send(put, [token])[0]


def fetch_film(url, timeout=300, opener=None):
    """Bring the film down from its public address to a temporary file. Returns (path, size)."""
    fd, path = tempfile.mkstemp(suffix=".mp4")
    size = 0
    try:
        with (opener or urllib.request.urlopen)(url, timeout=timeout) as r, os.fdopen(fd, "wb") as out:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                size += len(chunk)
    except Exception as e:
        if os.path.exists(path):
            os.remove(path)
        raise YouTubeError("the film could not be fetched (%s)" % type(e).__name__, "NETWORK", None) from None
    if size < 1000:
        os.remove(path)
        raise YouTubeError("the film at its address is %d bytes" % size, "FILM", None)
    return path, size


def details(post, category):
    yt = post["youtube"]
    return {"snippet": {"title": yt["title"][:TITLE_MAX], "description": yt["description"][:DESCRIPTION_MAX],
                        "tags": yt.get("tags", []), "categoryId": str(category)},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": bool(post.get("ai", True))}}


def enabled(q):
    return bool((q.get("youtube") or {}).get("enabled"))


def since(q):
    day = (q.get("youtube") or {}).get("since")
    return dt.date.fromisoformat(day) if day else None


def check(q):
    """What is wrong with the YouTube half of the queue. An empty list means go. Says nothing while YouTube is off."""
    bad = []
    if not enabled(q):
        return bad
    cfg = q["youtube"]
    for name in ("client_id", "client_secret"):
        if not cfg.get(name):
            bad.append("youtube: no %s secret named" % name)
    try:
        if not since(q):
            bad.append("youtube: no since date, so old films would be judged late")
    except ValueError:
        bad.append("youtube: since is not a date")
    for brand, a in q["accounts"].items():
        y = a.get("youtube") or {}
        if not y.get("handle", "").startswith("@") or not y.get("secret"):
            bad.append("%s: youtube needs a handle that starts with @ and a secret" % brand)
    for p in q["posts"]:
        y = p.get("youtube") or {}
        if not y.get("title") or not y.get("description"):
            bad.append("%s: no YouTube title or description" % p["id"])
        elif len(y["title"]) > TITLE_MAX:
            bad.append("%s: YouTube title is %d characters, limit %d" % (p["id"], len(y["title"]), TITLE_MAX))
        if "<" in y.get("title", "") or ">" in y.get("title", ""):
            bad.append("%s: YouTube does not allow < or > in a title" % p["id"])
    return bad


def my_channel(google, token):
    """(handle in lower case, uploads playlist id) of the channel this token belongs to."""
    mine = google.get("/youtube/v3/channels", token, {"part": "id,snippet,contentDetails", "mine": "true"}).get("items") or [{}]
    handle = (mine[0].get("snippet", {}).get("customUrl") or "").lower()
    uploads = mine[0].get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads", "")
    return handle, uploads


def sweep(q, ledger, env, google, now=None, save=lambda: None, log=print, fetch=None):
    """Upload what is due. One film per channel per run, oldest first. Returns what a person must look at."""
    if not enabled(q):
        return []
    cfg = q["youtube"]
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    posts, channels = ledger.setdefault("youtube", {}), ledger.setdefault("channels", {})
    if ledger.get("youtube_lock"):
        return ["youtube: off since %s. An upload came back locked private, which means Google's audit has not passed. "
                "Remove youtube_lock from the ledger to try again." % ledger["youtube_lock"].get("at", "?")]
    client_id, client_secret = env.get(cfg["client_id"]), env.get(cfg["client_secret"])
    if not client_id or not client_secret:
        return ["youtube: no client id or secret in %s and %s" % (cfg["client_id"], cfg["client_secret"])]
    secrets = [client_secret] + [env.get((a.get("youtube") or {}).get("secret", "")) for a in q["accounts"].values()]
    first, needs = since(q), []
    for brand in sorted(q["accounts"]):
        acct = q["accounts"][brand].get("youtube") or {}
        due = sorted((p for p in q["posts"] if p["brand"] == brand and p.get("approved") and p["due"] <= now
                      and dt.date.fromisoformat(p["date"]) >= first and posts.get(p["id"], {}).get("state") not in DONE),
                     key=lambda p: p["due"])
        fresh = []
        for p in due:
            if (now - p["due"]).total_seconds() > MAX_LATE_HOURS * 3600:
                posts[p["id"]] = {"state": "missed", "at": stamp, "brand": brand}
                needs.append("%s on YouTube: missed its slot by more than %d hours, not uploaded" % (p["id"], MAX_LATE_HOURS))
                log("YOUTUBE MISSED %s" % p["id"])
            else:
                fresh.append(p)
        save()
        if not fresh:
            continue
        post, refresh = fresh[0], env.get(acct.get("secret", ""))
        entry = dict(posts.get(post["id"], {}), brand=brand)
        if not refresh:
            needs.append("%s: no YouTube token in %s" % (brand, acct.get("secret")))
            log("YOUTUBE NO TOKEN %s" % brand)
            continue
        path = None
        try:
            token = google.access_token(client_id, client_secret, refresh)
            secrets.append(token)
            handle, uploads = my_channel(google, token)
            if handle != acct["handle"].lower():
                raise YouTubeError("token belongs to another channel, expected %s" % acct["handle"], "WRONG", None)
            title = post["youtube"]["title"][:TITLE_MAX].strip()
            recent = google.get("/youtube/v3/playlistItems", token, {"part": "snippet", "playlistId": uploads, "maxResults": "25"}).get("items", [])
            found = next((it for it in recent if it["snippet"]["title"].strip() == title), None)
            if found:                                   # already on the channel (a lost ledger, or dragged in by hand)
                vid = found["snippet"]["resourceId"]["videoId"]
                entry.update(state="published", video=vid, link="https://www.youtube.com/shorts/" + vid, at=stamp, note="found on the channel")
            else:
                path, size = (fetch or fetch_film)(post["video_url"])
                made = google.upload(token, details(post, acct.get("category", 24)), path, size)
                vid, privacy = made["id"], made.get("status", {}).get("privacyStatus")
                if privacy != "public":                 # asked for public, got something else: the audit lock
                    entry.update(state="locked", video=vid, at=stamp)
                    ledger["youtube_lock"] = {"at": stamp, "video": vid, "brand": brand}
                    needs.append("%s on YouTube: uploaded but locked %s. Google's audit has not passed. YouTube is off until this is cleared."
                                 % (post["id"], privacy))
                else:
                    entry.update(state="published", video=vid, link="https://www.youtube.com/shorts/" + vid, at=stamp)
            channels[brand] = {"state": "ok", "at": stamp}
            log("YOUTUBE %s %s %s" % (entry["state"].upper(), post["id"], entry.get("link", "")))
        except YouTubeError as e:
            why = scrub(e, secrets)
            if e.reason in TOKEN_REASONS or e.status == 401:
                channels[brand] = {"state": "token", "at": stamp, "why": why}
                needs.append("%s: YouTube token problem (%s)" % (brand, why))
            elif e.reason in WAIT_REASONS or (e.status or 0) >= 500:
                entry.update(state=entry.get("state", "waiting"), last=why)        # try again next run, no strike
            else:
                tries = entry.get("attempts", 0) + 1
                entry = {"brand": brand, "attempts": tries, "last": why, "state": "held" if tries >= MAX_ATTEMPTS else "failed"}
                if tries >= MAX_ATTEMPTS:
                    needs.append("%s on YouTube: failed %d times and is held (%s)" % (post["id"], tries, why))
            log("YOUTUBE PROBLEM %s: %s" % (post["id"], why))
        finally:
            if path and os.path.exists(path):
                os.remove(path)
        if len(entry) > 1:
            posts[post["id"]] = entry
        save()
        if ledger.get("youtube_lock"):
            break
    return needs


def connect(q, brand, env, google, write, log=print, sleep=time.sleep):
    """Connect one channel with a code. The owner types the code at Google's page and picks the channel; its refresh
    token is handed to `write(name, value)` and nowhere else. Returns "" when done, or the reason it was not."""
    cfg = q.get("youtube") or {}
    acct = (q["accounts"].get(brand) or {}).get("youtube") or {}
    if not acct.get("secret") or not acct.get("handle"):
        return "%s has no YouTube entry in queue.json" % brand
    client_id, client_secret = env.get(cfg.get("client_id", "")), env.get(cfg.get("client_secret", ""))
    if not client_id or not client_secret:
        return "no client id or secret in %s and %s" % (cfg.get("client_id"), cfg.get("client_secret"))
    secrets = [client_secret]
    try:
        code = google.device_code(client_id)
        secrets.append(code["device_code"])
        log("\n  1. Open  %s\n  2. Type  %s\n  3. Choose the channel %s and allow.\n\n  The code lasts %d minutes. Waiting..."
            % (code.get("verification_url", "https://www.google.com/device"), code["user_code"], acct["handle"], int(code.get("expires_in", 1800)) // 60))
        every, waited, got = int(code.get("interval", 5)), 0, None
        while waited < int(code.get("expires_in", 1800)):
            sleep(every)
            waited += every
            try:
                got = google.device_token(client_id, client_secret, code["device_code"])
                break
            except YouTubeError as e:
                if e.reason == "authorization_pending":
                    continue
                if e.reason == "slow_down":
                    every += 5
                    continue
                if e.reason == "access_denied":
                    return "the request was refused at Google's page. Nothing was stored."
                raise
        if not got:
            return "the code ran out before it was used. Nothing was stored. Run this again."
        secrets += [got.get("access_token"), got.get("refresh_token")]
        if not got.get("refresh_token"):
            return "Google gave no lasting token. Nothing was stored."
        handle, _ = my_channel(google, got["access_token"])
        if handle != acct["handle"].lower():
            try:
                google.revoke(got["refresh_token"])
            except YouTubeError:
                pass
            return "that was the channel %s, not %s. Nothing was stored. Run this again and pick %s." % (handle or "(none)", acct["handle"], acct["handle"])
        write(acct["secret"], got["refresh_token"])
        log("Connected %s. Its key is saved as the secret %s." % (acct["handle"], acct["secret"]))
        return ""
    except YouTubeError as e:
        return scrub("Google refused: %s" % e, secrets)


def numbers(q, ledger, env, google, log=print):
    """Views, likes and comments for every Short that is out. Returns {post id: {...}}; a channel that fails is skipped."""
    out = {}
    if not enabled(q):
        return out
    cfg = q["youtube"]
    client_id, client_secret = env.get(cfg["client_id"]), env.get(cfg["client_secret"])
    by_brand = {}
    for pid, e in ledger.get("youtube", {}).items():
        if e.get("state") == "published" and e.get("video"):
            by_brand.setdefault(e.get("brand"), []).append((pid, e["video"]))
    for brand, vids in sorted(by_brand.items()):
        refresh = env.get((q["accounts"].get(brand, {}).get("youtube") or {}).get("secret", ""))
        if not (client_id and client_secret and refresh):
            continue
        try:
            token = google.access_token(client_id, client_secret, refresh)
            for k in range(0, len(vids), 50):
                part = vids[k:k + 50]
                got = google.get("/youtube/v3/videos", token, {"part": "statistics", "id": ",".join(v for _, v in part)})
                stats = {it["id"]: it.get("statistics", {}) for it in got.get("items", [])}
                for pid, vid in part:
                    s = stats.get(vid)
                    if s is not None:
                        out[pid] = {"views": int(s.get("viewCount", 0)), "likes": int(s.get("likeCount", 0)), "comments": int(s.get("commentCount", 0))}
        except YouTubeError as e:
            log("YOUTUBE NUMBERS %s: %s" % (brand, scrub(e, [client_secret, refresh])))
    return out
