# Toybox: where things stand, for Codex and Claude

Blaine runs ten short-video accounts and has Codex (ChatGPT) and Claude working on them together. This repository is
the shared record: read this file first, do your part, and update the "Status" and "Log" sections before you stop, so
the other one can pick up without asking. Last updated 17 Dec 2026 by Claude.

## The ten accounts

| Show | Queue name | Instagram (planned) | YouTube |
| --- | --- | --- | --- |
| People Did That | `people-did-that` | peopledidthat.studio (made; waiting on Instagram's "confirm you're human" check, which only Blaine can do) | live |
| Small Change | `small-change` | smallchangetavern | to make |
| Dead Simple | `dead-simple` | deadsimpleshow | to make |
| Hero Complaints | `hero-complaints` | herocomplaints | to make |
| Word Hoard | `word-hoard` | wordhoardshow | to make |
| Roll for It | `roll-for-it` | rollforitshow | to make |
| Do Not Answer | `do-not-answer` | donotanswer.pov | to make |
| The Long Way Down | `the-long-way-down` | thelongwaydownshow | to make |
| Lost Lights | `lost-lights` | lostlightsshow | to make |
| Lil Spice Gaming | `lil-spice-gaming` | not confirmed (an existing account; set private, old bio) | live |

On 13 Dec Blaine said three of the Instagram accounts exist as Creator accounts but did not say which. Usernames in
`queue.json` are the plan; if an account is made under another name, change it there, or the publisher refuses to post.

## Status

1. **Films.** 31 films are in the queue. Day 1 of all nine story shows is online. The other 22 are only in the Claude
   chat "Social media video quality" as attachments, and may also be in the Mac's launch folder
   (`~/.codex/tmp/claude-video-review/launch`, used on 7 Dec). Codex: run
   `python3 tools/add_films.py ~/.codex/tmp/claude-video-review` first (it searches subfolders, matches each film by
   its exact size and lists what is missing), then the same with `--push`. Anything still missing, Blaine downloads
   from that chat into `~/Downloads` and the tool runs again on that folder. Then `python3 publish.py check --online`.
2. **Dates.** Day 1 is set to 18 Dec 2026 for now. The "Start posting" workflow moves it to the real first day once the
   keys are in, so no slot is missed. A slot more than 20 hours past is never posted late.
3. **Approval.** No film is approved. Only Blaine approves, by running "Start posting" in the Actions tab and choosing
   which films. No agent approves a film or edits `approved` in `queue.json`.
4. **Instagram keys.** Meta's app "Toybox Publisher" is made under Blaine's older Facebook account. Next: the "Toybox"
   business portfolio, each Instagram account (Creator or Business) added to it, one key generated, saved once in the
   repository's secrets as `IG_TOKEN`, then the "Check the keys" workflow. Blaine does every Meta step himself.
5. **YouTube.** Off in `queue.json` until Google's audit of the API project passes; until then uploads from the API stay
   private, so Shorts go up by hand in YouTube Studio. Not started: the Google Cloud project, the OAuth client
   ("TVs and Limited Input devices"), the app set to "In production", the audit form. The privacy page needs a contact
   email from Blaine.
6. **Volume.** The plan is one post a day per account on both platforms. 31 films cover the first six days of the
   two busiest shows and less of the rest. The film studio (`studio/`, with `tools/publish_queue.py`) is not in this
   repository; it lives with Codex or in the Claude chat. New films are needed from day 2 for The Long Way Down and
   Lost Lights, day 3 for Do Not Answer, day 4 for People Did That, day 5 for Hero Complaints, Roll for It and Word Hoard,
   and day 7 for Small Change and Dead Simple. Lil Spice Gaming needs Blaine's own gameplay recordings.

## Rules for any agent here

- Never handle a password, a Meta or Google key, or a sign-in code, and never write one into a file. Blaine makes each
  password in Apple Passwords and pastes each key into GitHub himself.
- Never create an account, accept terms, or do a "confirm you're human" check. Those are Blaine's.
- Never post by hand to any account and never approve a film. Public posts go out only through the publisher, after
  Blaine's approval.
- Change dates and approval only through `publish.py start` and `publish.py approve` (or their workflows). If the studio
  rebuilds `queue.json`, carry `started`, the dates and every `approved` flag over, or films will be re-approved or missed.
- Captions: no em-dashes (the checker refuses them), the AI label stays on, at most 30 hashtags.
- Run `python3 -m unittest discover -s tests` before pushing code. Keep it standard library only.
- This repository is public. Put nothing private in it: no emails, phone numbers, or account details beyond the
  public usernames above.

## Log

- 17 Dec 2026, Claude: moved day 1 to 18 Dec; added Lil Spice Gaming as the tenth account; one shared Meta key
  (`IG_TOKEN`) now covers every account; added `keys`, `start` and `approve`, the "Check the keys" and "Start posting"
  workflows, and `tools/add_films.py`; 116 tests pass.
