"""Numbers and the calendar page for the Toybox publisher.

    gather(...)    reads likes, comments and views for every film that is out, and keeps one row of totals a day
    calendar(...)  one self-contained page: every show by day, what is out, what is queued, what needs a person

Standard library only. Nothing here posts, uploads or changes an account.
"""
import datetime as dt
import html
import urllib.parse
from zoneinfo import ZoneInfo

KEPT_DAYS = 120
FIELDS = ("views", "likes", "comments")
LABEL = {"out": "posted", "go": "queued", "ask": "waiting for your yes", "work": "working on it", "stop": "needs you",
         "hand": "by hand in YouTube Studio"}


# ---------------------------------------------------------------- numbers


SHARED_KEY = "IG_TOKEN"     # one Unified Login key for the whole business portfolio, saved once


def token_for(acct, env):
    """The Instagram key for one account: its own secret if it has one, otherwise the one shared portfolio key.
    The shared key is used only if it is a Unified Login key (an Instagram Login key covers a single account), and the
    publisher still checks that it covers the account named in the queue before anything is sent."""
    own = env.get(acct.get("secret", "")) if acct.get("secret") else None
    if own:
        return own
    shared = env.get(SHARED_KEY)
    return shared if shared and not str(shared).startswith("IG") else None


def instagram_numbers(q, ledger, env, http, log=print):
    """{post id: {likes, comments, and views, reach, shares, saved where the token is allowed insights}}."""
    out, by_brand = {}, {}
    for pid, e in ledger.get("posts", {}).items():
        if e.get("state") == "published" and e.get("media"):
            by_brand.setdefault(e.get("brand"), []).append((pid, e["media"]))
    for brand, items in sorted(by_brand.items()):
        token = token_for(q["accounts"].get(brand, {}), env)
        if not token:
            continue
        insights = True
        try:
            for pid, media in items:
                got = http.call("GET", "/%s" % media, token, {"fields": "like_count,comments_count"}, base=http.base_for(token))
                n = {"likes": int(got.get("like_count") or 0), "comments": int(got.get("comments_count") or 0)}
                if insights:
                    try:
                        for m in http.call("GET", "/%s/insights" % media, token, {"metric": "views,reach,shares,saved"}, base=http.base_for(token)).get("data", []):
                            n[m["name"]] = int((m.get("values") or [{}])[0].get("value") or 0)
                    except Exception as e:
                        if getattr(e, "code", None) in (190, "NETWORK") or (getattr(e, "status", None) or 0) >= 500:
                            raise
                        insights = False        # this token was not given insights: likes and comments only
                out[pid] = n
        except Exception as e:          # one account failing never stops the others; the message is already scrubbed
            log("INSTAGRAM NUMBERS %s: %s" % (brand, str(e).replace(token, "***")))
    return out


def totals(posts, platform):
    rows = [n[platform] for n in posts.values() if platform in n]
    return dict({f: sum(r.get(f, 0) for r in rows) for f in FIELDS}, posts=len(rows))


def gather(q, ledger, env, http, google, yt_numbers, now=None, old=None, log=print):
    """Today's numbers on top of the last ones. A film whose numbers could not be read keeps what it had."""
    now = now or dt.datetime.now(dt.timezone.utc)
    posts = {pid: dict(n) for pid, n in (old or {}).get("posts", {}).items()}
    for pid, n in instagram_numbers(q, ledger, env, http, log).items():
        posts.setdefault(pid, {})["instagram"] = n
    for pid, n in yt_numbers(q, ledger, env, google, log).items():
        posts.setdefault(pid, {})["youtube"] = n
    day = now.astimezone(ZoneInfo(q.get("tz") or "America/New_York")).date().isoformat()
    row = {"date": day, "instagram": totals(posts, "instagram"), "youtube": totals(posts, "youtube")}
    days = [d for d in (old or {}).get("days", []) if d.get("date") != day] + [row]
    return {"at": now.isoformat(timespec="seconds"), "posts": posts, "days": sorted(days, key=lambda d: d["date"])[-KEPT_DAYS:]}


# ---------------------------------------------------------------- where each film stands

def instagram_state(post, ledger):
    s = ledger.get("posts", {}).get(post["id"], {}).get("state")
    if s == "published":
        return "out"
    if s in ("held", "missed"):
        return "stop"
    if s in ("processing", "waiting", "failed"):
        return "work"
    return "go" if post.get("approved") else "ask"


def youtube_state(post, q, ledger):
    s = ledger.get("youtube", {}).get(post["id"], {}).get("state")
    if s == "published":
        return "out"
    if s in ("held", "missed", "locked"):
        return "stop"
    if s in ("waiting", "failed"):
        return "work"
    cfg = q.get("youtube") or {}
    if not cfg.get("enabled") or (cfg.get("since") and post["date"] < cfg["since"]):
        return "hand"
    return "go" if post.get("approved") else "ask"


def needs(q, ledger, now, days=7):
    """Everything a person has to look at, as plain lines. Newest trouble first is not needed: there should be few."""
    lines = []
    if ledger.get("youtube_lock"):
        lines.append("YouTube uploads are off. An upload came back locked private on %s, which means Google's audit has not passed."
                     % ledger["youtube_lock"].get("at", "?")[:10])
    for brand, a in sorted(ledger.get("accounts", {}).items()):
        if a.get("state") == "token":
            lines.append("%s: the Instagram token needs replacing." % show_name(q, brand))
    for brand, a in sorted(ledger.get("channels", {}).items()):
        if a.get("state") == "token":
            lines.append("%s: the YouTube channel needs connecting again." % show_name(q, brand))
    titles = {p["id"]: p for p in q["posts"]}
    for where, book in (("Instagram", ledger.get("posts", {})), ("YouTube", ledger.get("youtube", {}))):
        for pid, e in sorted(book.items()):
            if e.get("state") in ("held", "missed", "locked") and pid in titles:
                what = {"held": "failed twice and is held", "missed": "missed its slot and was not posted", "locked": "went up locked private"}[e["state"]]
                lines.append("%s, %s on %s: %s." % (show_name(q, titles[pid]["brand"]), nice(titles[pid]["date"]), where, what))
    end = now + dt.timedelta(days=days)
    waiting = [p for p in q["posts"] if not p.get("approved") and now <= p["due"] <= end]
    if waiting:
        lines.append("%d film%s in the next %d days %s waiting for your yes." % (len(waiting), "" if len(waiting) == 1 else "s", days,
                                                                                 "is" if len(waiting) == 1 else "are"))
    return lines


def not_live(q):
    """True while the films have no real public address: the queue can be drawn but cannot run."""
    hosts = {urllib.parse.urlsplit(p.get("video_url", "")).hostname or "" for p in q["posts"]}
    return any(h.endswith((".invalid", ".example", "example.com")) for h in hosts)


def show_name(q, brand):
    return q["accounts"].get(brand, {}).get("show") or brand.replace("-", " ").title()


# ---------------------------------------------------------------- the page

CSS = """
:root{ /* one sheet of paper, cobalt ink for anything live, state shown by fill and outline as well as colour */
  --paper:#f3f4f8; --card:#ffffff; --ink:#141a2e; --muted:#5a6078; --line:#d8dbe6; --accent:#2447b3;
  --out:#1c7c4f; --ask:#a8650a; --stop:#c2362b; --hand:#8087a0;
  --display:'Bricolage Grotesque','Avenir Next','Segoe UI',sans-serif; --body:'IBM Plex Sans','Helvetica Neue',Arial,sans-serif;
}
@media (prefers-color-scheme: dark){ :root:not([data-theme="light"]){ color-scheme:dark;
  --paper:#10131f; --card:#181c2b; --ink:#e8eaf4; --muted:#9aa1b8; --line:#2a3044; --accent:#8ea5ff;
  --out:#4cc38a; --ask:#e0a33c; --stop:#ff7a6b; --hand:#6b7289; } }
:root[data-theme="dark"]{ color-scheme:dark;
  --paper:#10131f; --card:#181c2b; --ink:#e8eaf4; --muted:#9aa1b8; --line:#2a3044; --accent:#8ea5ff;
  --out:#4cc38a; --ask:#e0a33c; --stop:#ff7a6b; --hand:#6b7289; }
*{box-sizing:border-box} html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.5 var(--body);font-variant-numeric:tabular-nums}
main{max-width:1180px;margin:0 auto;padding:28px 16px 56px;display:grid;gap:28px}
main>*{min-width:0}
h1{font:700 30px/1.1 var(--display);margin:0;text-wrap:balance;letter-spacing:-.01em}
h2{font:600 18px/1.2 var(--display);margin:0 0 10px;text-wrap:balance}
p{margin:0} a{color:var(--accent)} a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.sub{color:var(--muted);margin-top:6px}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;border-top:4px solid var(--line)}
.tile b{display:block;font:700 30px/1 var(--display)} .tile span{color:var(--muted);font-size:13px}
.tile.out{border-top-color:var(--out)} .tile.go{border-top-color:var(--accent)} .tile.ask{border-top-color:var(--ask)} .tile.stop{border-top-color:var(--stop)}
.todo{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--stop);border-radius:10px;padding:14px 16px}
.todo.clear{border-left-color:var(--out)} .todo ul{margin:0;padding-left:18px;display:grid;gap:4px}
.hold{background:color-mix(in srgb,var(--ask) 12%,var(--card));border:1px solid var(--ask);border-radius:10px;padding:12px 16px}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%} th,td{padding:8px 10px;text-align:left;white-space:nowrap;border-bottom:1px solid var(--line)}
tr:last-child td{border-bottom:0} thead th{font-weight:600;font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.cal th:first-child,.cal td:first-child{position:sticky;left:0;background:var(--card);border-right:1px solid var(--line);z-index:1}
.cal td:first-child b{display:block;font-weight:600} .cal td:first-child span{color:var(--muted);font-size:12px}
.cal th.day,.cal td.day{text-align:center;min-width:74px} .cal th.day b{display:block;color:var(--ink);font-size:14px;text-transform:none;letter-spacing:0}
.cal .today{background:color-mix(in srgb,var(--accent) 9%,var(--card))}
@media (max-width:560px){.cal td:first-child{white-space:normal;max-width:104px} .cal th.day,.cal td.day{min-width:68px} th,td{padding:8px 6px}}
.none{color:var(--line)}
.chips{display:inline-flex;gap:4px}
.chip{display:inline-block;min-width:30px;padding:2px 5px;border-radius:5px;font-size:11px;font-weight:600;line-height:16px;text-align:center;text-decoration:none;
  border:1.5px solid var(--hand);color:var(--hand)}
.chip.out{background:var(--out);border-color:var(--out);color:var(--card)}
.chip.go{border-color:var(--accent);color:var(--accent)}
.chip.ask{border-style:dashed;border-color:var(--ask);color:var(--ask)}
.chip.work{background:color-mix(in srgb,var(--accent) 16%,var(--card));border-color:var(--accent);color:var(--accent)}
.chip.stop{background:var(--stop);border-color:var(--stop);color:var(--card)}
.chip.hand{border-style:dotted}
.key{display:flex;flex-wrap:wrap;gap:8px 16px;color:var(--muted);font-size:13px;margin-top:10px} .key span{display:inline-flex;gap:6px;align-items:center}
.num td,.num th{text-align:right} .num td:first-child,.num th:first-child{text-align:left}
.num .grp{border-left:1px solid var(--line)} .num tfoot td{font-weight:600;border-top:1px solid var(--line);border-bottom:0}
.spark{display:flex;gap:16px;align-items:center;flex-wrap:wrap;margin-bottom:12px;color:var(--muted);font-size:13px}
.spark svg{display:block} .spark path.l{fill:none;stroke:var(--accent);stroke-width:2} .spark path.a{fill:var(--accent);opacity:.12} .spark circle{fill:var(--accent)}
footer{color:var(--muted);font-size:13px}
"""


def chip(mark, state, link, title):
    text = mark + {"stop": " !", "work": " ..."}.get(state, "")
    tip = html.escape("%s: %s. %s" % ({"IG": "Instagram", "YT": "YouTube"}[mark], LABEL[state], title), quote=True)
    if state == "out" and link:
        return '<a class="chip out" href="%s" title="%s">%s</a>' % (html.escape(link, quote=True), tip, text)
    return '<span class="chip %s" title="%s">%s</span>' % (state, tip, text)


def spark(days):
    """Total views a day across both platforms, drawn to one scale. Empty until there are two days to join."""
    pts = [(d["date"], d.get("instagram", {}).get("views", 0) + d.get("youtube", {}).get("views", 0)) for d in days[-30:]]
    if len(pts) < 2:
        return ""
    w, h, top = 260, 56, max(v for _, v in pts) or 1
    xy = [(6 + i * (w - 12) / (len(pts) - 1), h - 6 - v * (h - 12) / top) for i, (_, v) in enumerate(pts)]
    line = "M" + " L".join("%.1f %.1f" % p for p in xy)
    area = line + " L%.1f %d L6 %d Z" % (xy[-1][0], h - 6, h - 6)
    return ('<div class="spark"><svg width="%d" height="%d" viewBox="0 0 %d %d" role="img" aria-label="Total views by day">'
            '<path class="a" d="%s"/><path class="l" d="%s"/><circle cx="%.1f" cy="%.1f" r="3.5"/></svg>'
            '<span>Views on every film so far, both platforms: <b>%s</b> on %s, up from %s on %s.</span></div>'
            % (w, h, w, h, area, line, xy[-1][0], xy[-1][1], "{:,}".format(pts[-1][1]), nice(pts[-1][0]), "{:,}".format(pts[0][1]), nice(pts[0][0])))


def nice(day):
    d = dt.date.fromisoformat(day)
    return "%d %s" % (d.day, d.strftime("%b"))


def calendar(q, ledger, stats=None, now=None, back=3, ahead=10):
    """The whole page as one string of HTML."""
    stats = stats or {}
    now = now or dt.datetime.now(dt.timezone.utc)
    zone = ZoneInfo(q.get("tz") or "America/New_York")
    today = now.astimezone(zone).date()
    days = [today + dt.timedelta(days=k) for k in range(-back, ahead + 1)]
    brands = sorted(q["accounts"], key=lambda b: min([p["slot"] for p in q["posts"] if p["brand"] == b] or ["99:99"]))
    by = {(p["brand"], p["date"]): p for p in q["posts"]}
    ig = {p["id"]: instagram_state(p, ledger) for p in q["posts"]}
    yt = {p["id"]: youtube_state(p, q, ledger) for p in q["posts"]}
    count = lambda book, state: sum(1 for s in book.values() if s == state)          # noqa: E731
    todo = needs(q, ledger, now)
    e = lambda s: html.escape(str(s))                                                # noqa: E731

    out = ['<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
           "<title>Toybox posting calendar</title>",
           '<meta name="claude:search" content="A posting calendar for nine short-film shows. A grid of shows by day marks each film on Instagram '
           'and YouTube as posted, queued, waiting for approval or needing attention, above a table of views, likes and comments for each show. '
           'A content calendar and social media scheduler view.">',
           '<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family='
           'Bricolage+Grotesque:opsz,wght@12..96,600;12..96,700&family=IBM+Plex+Sans:wght@400;600&display=swap">',
           "<style>%s</style></head><body><main>" % CSS,
           "<header><h1>Toybox posting calendar</h1><p class=\"sub\">%d shows, one slot a day each, New York time. Updated %s.</p></header>"
           % (len(brands), e(now.astimezone(zone).strftime("%a %d %b, %I:%M %p").replace(" 0", " ")))]

    if not_live(q):
        out.append('<p class="hold"><b>Not running yet.</b> The films have no public address, so nothing can post. '
                   'The dates below are a rehearsal: day 1 moves to the day the accounts are set up.</p>')
    out.append('<section class="tiles" aria-label="Summary">'
               '<div class="tile out"><b>%d</b><span>posted on Instagram</span></div>'
               '<div class="tile out"><b>%d</b><span>posted on YouTube</span></div>'
               '<div class="tile go"><b>%d</b><span>queued with your yes</span></div>'
               '<div class="tile ask"><b>%d</b><span>waiting for your yes</span></div>'
               '<div class="tile stop"><b>%d</b><span>need you</span></div></section>'
               % (count(ig, "out"), count(yt, "out"), count(ig, "go"), count(ig, "ask"), count(ig, "stop") + count(yt, "stop")))

    if todo:
        out.append('<section class="todo"><h2>Needs you</h2><ul>%s</ul></section>' % "".join("<li>%s</li>" % e(t) for t in todo))
    else:
        out.append('<section class="todo clear"><h2>Needs you</h2><p>Nothing. Every film that is due has gone out or is on its way.</p></section>')

    out.append('<section><h2>Day by day</h2><div class="scroll"><table class="cal"><thead><tr><th>Show</th>')
    for d in days:
        out.append('<th class="day%s">%s<b>%d %s</b></th>' % (" today" if d == today else "", "Today" if d == today else d.strftime("%a"), d.day, d.strftime("%b")))
    out.append("</tr></thead><tbody>")
    for b in brands:
        slot = next((p["slot"] for p in q["posts"] if p["brand"] == b), "")
        hour = dt.datetime.strptime(slot, "%H:%M").strftime("%I:%M %p").lstrip("0") if slot else ""
        out.append("<tr><td><b>%s</b><span>%s</span></td>" % (e(show_name(q, b)), e(hour)))
        for d in days:
            p = by.get((b, d.isoformat()))
            cls = "day today" if d == today else "day"
            if not p:
                out.append('<td class="%s"><span class="none" aria-label="no film">&middot;</span></td>' % cls)
                continue
            title = (p.get("youtube") or {}).get("title") or p.get("film") or p["id"]
            out.append('<td class="%s"><span class="chips">%s%s</span></td>' % (
                cls, chip("IG", ig[p["id"]], ledger.get("posts", {}).get(p["id"], {}).get("link"), title),
                chip("YT", yt[p["id"]], ledger.get("youtube", {}).get(p["id"], {}).get("link"), title)))
        out.append("</tr>")
    out.append('</tbody></table></div><div class="key">%s</div></section>'
               % "".join('<span><span class="chip %s">%s%s</span> %s</span>' % (s, "YT" if s == "hand" else "IG", {"stop": " !", "work": " ..."}.get(s, ""), e(LABEL[s]))
                         for s in ("out", "go", "ask", "work", "stop", "hand")))

    posts = stats.get("posts", {})
    brand_of = {p["id"]: p["brand"] for p in q["posts"]}
    out.append('<section><h2>Numbers</h2>%s<div class="scroll"><table class="num"><thead><tr><th>Show</th>'
               '<th class="grp">IG films</th><th>Views</th><th>Likes</th><th>Comments</th>'
               '<th class="grp">YT films</th><th>Views</th><th>Likes</th><th>Comments</th></tr></thead><tbody>' % spark(stats.get("days", [])))
    grand = {}
    for b in brands:
        mine = {pid: n for pid, n in posts.items() if brand_of.get(pid) == b}
        cells = []
        for platform in ("instagram", "youtube"):
            t = totals(mine, platform)
            for k, f in enumerate(("posts",) + FIELDS):
                grand[(platform, f)] = grand.get((platform, f), 0) + t[f]
                cells.append('<td%s>%s</td>' % (' class="grp"' if k == 0 else "", "{:,}".format(t[f])))
        out.append("<tr><td>%s</td>%s</tr>" % (e(show_name(q, b)), "".join(cells)))
    out.append("</tbody><tfoot><tr><td>All shows</td>%s</tr></tfoot></table></div>" % "".join(
        '<td%s>%s</td>' % (' class="grp"' if f == "posts" else "", "{:,}".format(grand.get((platform, f), 0)))
        for platform in ("instagram", "youtube") for f in ("posts",) + FIELDS))
    out.append('<p class="sub">%s</p></section>' % (
        "Numbers read %s." % e(stats["at"][:10]) if stats.get("at") else "No numbers yet. They are read once a day after the first film is out."))
    out.append("<footer>Built by the Toybox publisher from queue.json and ledger.json. No film posts without an approval.</footer></main>")
    out.append("<script>(function(){var t=document.querySelector('.cal th.today'),s=t&&t.closest('.scroll'),f=s&&s.querySelector('th');"
               "if(s&&s.scrollWidth>s.clientWidth)s.scrollLeft=Math.max(0,t.offsetLeft-f.offsetWidth-t.offsetWidth);})();</script></body></html>\n")
    return "".join(out)
