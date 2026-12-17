#!/usr/bin/env python3
"""Put downloaded films online, where the publisher fetches them: the `films` branch, served by GitHub Pages at
https://lilspicethacyborg.github.io/toybox-publisher/<show>/day-NN.mp4

    python3 tools/add_films.py ~/Downloads             # look, match, and say what it would do. Changes nothing
    python3 tools/add_films.py ~/Downloads --push      # copy the matches onto the films branch and push it
    python3 tools/add_films.py ~/.codex/tmp/claude-video-review --push    # the Mac's launch folder, subfolders too

Each film in the queue that is not online yet is listed in FILMS below with the name and exact size of the file
it was rendered as in the studio chat. Subfolders are searched too ("Social media video quality", files made 2 to 9 Dec 2026). A file in the
folder is matched by its exact size first, so a browser's renamed copy ("... (1).mp4") still matches, then by its
name. Nothing is matched by guess: a film with no match is listed and left alone. Run from the repository.
Standard library and git only.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# queue id: (file name in the studio chat, size in bytes). Day 1 of every show is online already.
# Where the chat holds several renders of a film, the newest is listed ("fast cut" wherever there is one:
# the day 1 films online are the fast cuts, byte for byte).
FILMS = {
    "dead-simple-d02": ("Dead Simple - day 2 fast cut.mp4", 24776549),
    "dead-simple-d03": ("Dead Simple - day 3 fast cut.mp4", 25140544),
    "dead-simple-d04": ("Dead Simple - day 4 fast cut.mp4", 23388708),
    "dead-simple-d05": ("Dead Simple - day 5 fast cut.mp4", 25412502),
    "dead-simple-d06": ("Dead Simple - day 6.mp4", 17485435),
    "small-change-d02": ("Small Change - day 2 fast cut.mp4", 20881876),
    "small-change-d03": ("Small Change - day 3 fast cut.mp4", 21342481),
    "small-change-d04": ("Small Change - day 4 fast cut.mp4", 20532994),
    "small-change-d05": ("Small Change - day 5 fast cut.mp4", 20936224),
    "small-change-d06": ("Small Change - day 6.mp4", 16180785),
    "hero-complaints-d02": ("Hero Complaints - day 2 fast cut.mp4", 20929355),
    "hero-complaints-d03": ("Hero Complaints - day 3.mp4", 16822830),
    "hero-complaints-d04": ("Hero Complaints - day 4.mp4", 19121910),
    "roll-for-it-d02": ("Roll for It - day 2 fast cut.mp4", 22489005),
    "roll-for-it-d03": ("Roll for It - day 3.mp4", 17680459),
    "roll-for-it-d04": ("Roll for It - day 4.mp4", 19177618),
    "word-hoard-d02": ("Word Hoard - day 2 fast cut.mp4", 21930930),
    "word-hoard-d03": ("Word Hoard - day 3.mp4", 16732902),
    "word-hoard-d04": ("Word Hoard - day 4.mp4", 16878117),
    "people-did-that-d02": ("People Did That - day 2.mp4", 37144062),
    "people-did-that-d03": ("People Did That - day 3.mp4", 38459691),
    "do-not-answer-d02": ("Do Not Answer - the call.mp4", 36515573),
}


def target(post):
    """The path on the films branch, taken from the film's address in the queue."""
    path = urllib.parse.urlsplit(post["video_url"]).path
    return path.split("/toybox-publisher/", 1)[1]


def match(folder, films=FILMS):
    """{queue id: path of the file in `folder`} for every film found, and the list of ids not found."""
    files = [os.path.join(root, n) for root, _, names in os.walk(folder) for n in names if n.lower().endswith(".mp4")]
    by_size = {}
    for f in files:
        by_size.setdefault(os.path.getsize(f), []).append(f)
    found, missing = {}, []
    for pid, (name, size) in films.items():
        same = by_size.get(size, [])
        if same:
            found[pid] = sorted(same, key=lambda f: os.path.basename(f) != name)[0]
        else:
            missing.append(pid)
    return found, missing


def git(*args, cwd=HERE):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", help="the folder the films were downloaded to")
    ap.add_argument("--push", action="store_true", help="copy the matches onto the films branch and push it")
    a = ap.parse_args(argv)
    with open(os.path.join(HERE, "queue.json"), encoding="utf-8") as f:
        posts = {p["id"]: p for p in json.load(f)["posts"]}
    found, missing = match(os.path.expanduser(a.folder))
    for pid in sorted(found):
        print("FOUND    %-22s %s  ->  %s" % (pid, os.path.basename(found[pid]), target(posts[pid])))
    for pid in missing:
        print("MISSING  %-22s download \"%s\" (%d bytes) from the studio chat" % (pid, FILMS[pid][0], FILMS[pid][1]))
    if not a.push or not found:
        print("\n%d of %d films found. Nothing changed%s." % (len(found), len(FILMS), "" if a.push else "; add --push to put them online"))
        return 0
    git("fetch", "origin", "films")
    work = tempfile.mkdtemp(prefix="films-")
    try:
        git("worktree", "add", "--detach", work, "origin/films")
        for pid, src in sorted(found.items()):
            dst = os.path.join(work, target(posts[pid]))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            git("add", target(posts[pid]), cwd=work)
        if git("status", "--porcelain", cwd=work):
            git("commit", "-q", "-m", "Films: %d more (%s)" % (len(found), ", ".join(sorted(found))), cwd=work)
            git("push", "origin", "HEAD:films", cwd=work)
            print("\nPushed %d films. GitHub Pages serves them within a few minutes." % len(found))
        else:
            print("\nThose films were online already.")
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", work], cwd=HERE, capture_output=True)
        shutil.rmtree(work, ignore_errors=True)
    print("Then check: python3 publish.py check --online")
    return 0


if __name__ == "__main__":
    sys.exit(main())
