# Toybox publisher

Posts each approved film to its Instagram account and its YouTube channel at its slot, through each platform's own
publishing API, and keeps a calendar page and the numbers. Three files of Python, standard library only. This folder is
what goes into the `toybox-publisher` repository.

## What is here

| File | What it is |
| --- | --- |
| `publish.py` | The program: `check`, `plan`, `sweep`, `refresh`, `connect`, `stats`, `calendar`, `keys`, `start`, `approve`. Instagram lives here |
| `youtube.py` | YouTube: upload, the audit lock, connecting a channel with a code, reading numbers |
| `report.py` | `stats.json` and `calendar.html` |
| `queue.json` | Every post: show, date, slot, film address, caption, YouTube title and description, approved or not. Built in the studio by `tools/publish_queue.py`. Never edited by hand |
| `ledger.json` | What went out, with its link. Written by `sweep`, committed by the workflow |
| `stats.json` | Views, likes and comments for every film that is out, and one row of totals a day |
| `calendar.html` | One page: every show by day, what is out, what is queued, what needs a person, and the numbers |
| `.github/workflows/sweep.yml` | Runs `sweep` every hour and redraws the calendar when something went out |
| `.github/workflows/stats.yml` | Reads the numbers once a day and redraws the calendar |
| `.github/workflows/refresh.yml` | Renews every Instagram token on Mondays |
| `.github/workflows/start.yml` | "Start posting": moves day 1 to the date given and approves the films chosen (only films that are online) |
| `.github/workflows/keys.yml` | "Check the keys": says which accounts have a key that covers them. Posts nothing |
| `tools/add_films.py` | Puts downloaded films on the `films` branch, matched by exact size to the studio's renders |
| `AGENTS.md` | Where things stand and who does what, for Codex and Claude |
| `.github/workflows/connect.yml` | "Connect a YouTube channel": shows a code to type at google.com/device |
| `tests/` | 116 tests against a stand-in Instagram server and a stand-in Google server |

## The rules it keeps

- A film posts only when it is approved, due, and not already out.
- One film per account per run, oldest first. Instagram and YouTube keep separate books, so trouble on one never holds the other.
- Before it posts, it asks the account for its recent posts. A film whose caption (Instagram) or title (YouTube) is already there is recorded and not posted again, so a lost ledger cannot cause a double post. A Short dragged into YouTube Studio by hand is recognised the same way.
- A film Instagram is still processing is picked up by the next run with the same container.
- A slot missed by more than 20 hours is never posted late. It is reported.
- A film that fails twice is held for a person.
- A rate limit, a daily quota, a network fault or a server fault is not a failure. The next run tries again.
- A token is checked against the account name in `queue.json` before anything is sent. A token saved under the wrong name posts nothing.
- Tokens ride in the Authorization header. They are never printed, logged or written to a file.
- A run that needs a person exits 1, so the run shows red on GitHub and GitHub emails the owner.
- Reading numbers and drawing the calendar change nothing on any account.

## Two kinds of Instagram key

Meta hands out two kinds, and the publisher takes either. It tells them apart by how the key begins.

| | Instagram Login | Unified Login |
| --- | --- | --- |
| Offered to | Apps that already had it | Apps made recently |
| Key begins | `IG` | anything else, usually `EAA` |
| Used at | `graph.instagram.com` | `graph.facebook.com` |
| Covers | One account | Every account the business portfolio shared with it |
| Lasts | 60 days, renewed on Mondays by `refresh` | Until it is revoked; `refresh` leaves it alone |

With a Unified Login key the publisher asks which accounts the key covers and posts only to the one whose name matches
`queue.json`. Save it once as `IG_TOKEN` and every account without a key of its own uses it; an account's own secret
(`IG_TOKEN_SMALL_CHANGE` and so on) still wins where there is one. An Instagram Login key is never shared this way. If the list of accounts cannot be read, the builder's
`--ig-id brand=<id>` writes the account's id into the queue; the name is still checked.

## YouTube

YouTube is off until `queue.json` says `"youtube": {"enabled": true, "since": "YYYY-MM-DD"}`. The builder writes that when it is
given `--youtube-on`.

- Google keeps every upload from an unaudited API project locked private. So YouTube stays off until Google's audit of the project has passed, and Shorts go through YouTube Studio by hand until then.
- If an upload asks to be public and comes back anything else, that is the lock. The publisher writes `youtube_lock` in the ledger, reports it, and uploads nothing more to YouTube until a person removes `youtube_lock`.
- Films dated before `since` are never uploaded by the publisher. They were dragged in by hand.
- Every upload is marked as made with AI tools (`containsSyntheticMedia`) and as not made for kids.
- A channel is connected with a code, never a pasted token: run the "Connect a YouTube channel" workflow, type the code it shows at google.com/device, pick the channel. The channel's refresh token goes straight into the repository's secrets through `SECRETS_WRITER`. If the wrong channel is picked, nothing is stored and the grant is withdrawn.
- The code flow needs an OAuth client of the type "TVs and Limited Input devices", and the app published ("In production"), or its tokens stop working after 7 days.
- The pinned comment is not posted by the publisher on either platform. It is in `queue.json` for whoever pins it.

## Setting it up (Blaine, once)

1. Put this folder's contents in the `toybox-publisher` repository.
2. In the repository: Settings, Secrets and variables, Actions. With a Unified Login key (the Toybox portfolio's), add it once as `IG_TOKEN`. With Instagram Login keys, add one per account, named exactly as in `queue.json` (`IG_TOKEN_SMALL_CHANGE` and so on). Then run "Check the keys" in the Actions tab.
3. Add one more secret, `SECRETS_WRITER`: a fine-grained GitHub token limited to this repository with Secrets set to read and write. The Monday refresh and the channel connection use it to save tokens.
4. Actions tab: run `tests`. When the films are approved, run "Start posting" with the date day 1 should go out. The sweep that is always running picks the new queue up within ten minutes.
5. After Google's audit passes: add `YT_CLIENT_ID` and `YT_CLIENT_SECRET`, run "Connect a YouTube channel" once per show, then rebuild the queue with `--youtube-on`.

## Running it by hand

    python3 publish.py check --online     # is the queue sound, and does every film address answer?
    python3 publish.py plan --days 7      # what goes out and when; posts nothing
    python3 publish.py sweep              # post what is due, on both platforms
    python3 publish.py stats              # read the numbers into stats.json
    python3 publish.py calendar           # write calendar.html
    python3 publish.py connect --brand small-change
    python3 publish.py keys               # which accounts have a key that covers them; posts nothing
    python3 publish.py start --from 2026-12-19    # day 1 on that date; films already out keep theirs
    python3 publish.py approve --day 1    # or --brand, --id a,b, --all; only films whose address answers
    python3 tools/add_films.py ~/Downloads --push
    python3 -m unittest discover -s tests

## What the ledger says

`posts` is Instagram, `youtube` is YouTube, `accounts` and `channels` hold each one's token state.

| State | Meaning |
| --- | --- |
| `published` | Out. `link` is the Reel or the Short |
| `processing` | Instagram has the film and is still working. The next run finishes it |
| `waiting` | A limit, a quota or an outage. The next run tries again |
| `failed` | One failure. One more try is left |
| `held` | Two failures. A person has to look. It will not be tried again until its ledger entry is removed |
| `missed` | Its slot passed more than 20 hours ago. Not posted |
| `locked` | YouTube only: uploaded, but Google locked it private. See `youtube_lock` |

## Not built

TikTok. Its posting API keeps every post from an unaudited app private, and there are no TikTok accounts in the plan.
