"""Meta's newer kind of key: a Unified Login key belongs to a business portfolio's system user, is used at
graph.facebook.com, can cover several Instagram accounts and is not renewed. Same stand-in server, under /fb.

    python3 -m unittest discover -s tests        (from the publisher folder; standard library only)
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import publish  # noqa: E402
import report  # noqa: E402
from test_publish import NOW, PORTFOLIO, TOKENS, StandIn  # noqa: E402


def cap(pid):
    return "Caption of %s.\n\nSecond line.\n\n#money #comedy" % pid


class PortfolioKeys(StandIn):
    def setUp(self):
        super().setUp()
        self.env.update(IG_TOKEN_SMALL_CHANGE=PORTFOLIO, IG_TOKEN_DEAD_SIMPLE=PORTFOLIO)     # one key pasted under both names

    def hosts(self):
        return {"facebook" if path.startswith("/fb/") else "instagram" for method, path, params, auth in self.ig.calls}

    def test_a_portfolio_key_posts_through_the_other_host_to_the_account_named_in_the_queue(self):
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True)))
        self.assertEqual((needs, self.ig.posts("1001"), self.ig.posts("1002")), ([], [cap("sc-1")], []))
        self.assertEqual(self.hosts(), {"facebook"})
        made = next(iter(self.ig.containers.values()))["params"]
        self.assertEqual((made["media_type"], made["is_ai_generated"], made["share_to_feed"]), ("REELS", "true", "true"))
        self.assertTrue(self.ledger["posts"]["sc-1"]["link"].startswith("https://www.instagram.com/reel/"))

    def test_one_key_under_two_names_sends_each_show_to_its_own_account(self):
        self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True), ("ds-1", "dead-simple", 0.5, True)))
        self.assertEqual((self.ig.posts("1001"), self.ig.posts("1002")), ([cap("sc-1")], [cap("ds-1")]))

    def test_a_key_that_does_not_cover_the_account_posts_nothing(self):
        self.ig.portfolio[PORTFOLIO] = ["1002"]                     # the portfolio was only given Dead Simple
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True), ("ds-1", "dead-simple", 0.5, True)))
        self.assertEqual(len(needs), 1)
        self.assertIn("small-change: token problem (token does not cover the account @smallchangetavern)", needs[0])
        self.assertEqual((self.ig.posts("1001"), self.ig.posts("1002")), ([], [cap("ds-1")]))
        self.assertEqual(self.ledger["accounts"]["small-change"]["state"], "token")

    def test_when_the_list_gives_no_names_each_account_is_asked_for_its_own(self):
        self.ig.list_names = False
        self.assertEqual(self.run_sweep(self.queue(("ds-1", "dead-simple", 0.5, True))), [])
        self.assertEqual(self.ig.posts("1002"), [cap("ds-1")])

    def test_an_account_id_written_in_the_queue_is_used_and_still_checked_against_the_name(self):
        q = self.queue(("sc-1", "small-change", 0.5, True), ("ds-1", "dead-simple", 0.5, True))
        q["accounts"]["small-change"]["ig_id"] = "1001"
        q["accounts"]["dead-simple"]["ig_id"] = "1001"              # the wrong account's id under Dead Simple
        needs = self.run_sweep(q)
        self.assertEqual((self.ig.posts("1001"), self.ig.posts("1002")), ([cap("sc-1")], []))
        self.assertIn("dead-simple: token problem", needs[0])
        self.assertNotIn(("GET", "/fb/v26.0/me/assigned_instagram_accounts"), [(m, p) for m, p, *_ in self.ig.calls])

    def test_a_lost_ledger_still_cannot_double_post(self):
        q = self.queue(("sc-1", "small-change", 0.5, True))
        self.run_sweep(q)
        self.ledger["posts"].clear()
        self.run_sweep(q)
        self.assertEqual((len(self.ig.posts("1001")), self.ig.made()), (1, 1))
        self.assertEqual(self.ledger["posts"]["sc-1"]["note"], "found on the account")

    def test_a_revoked_portfolio_key_flags_the_account_and_never_reaches_a_log(self):
        self.ig.expired.add(PORTFOLIO)
        needs = self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True)))
        self.assertIn("small-change: token problem", needs[0])
        self.assertNotIn("SECRET", json.dumps(self.ledger) + "\n".join(self.log) + "\n".join(needs))

    def test_each_kind_of_key_only_works_at_its_own_host(self):
        self.assertFalse(publish.unified(TOKENS["small-change"]))
        self.assertTrue(publish.unified(PORTFOLIO))
        self.assertEqual(self.http.base_for(TOKENS["small-change"]), self.root + "/v26.0")
        self.assertEqual(self.http.base_for(PORTFOLIO), self.root + "/fb/v26.0")
        self.assertEqual((publish.Http().base, publish.Http().fb_base), ("https://graph.instagram.com/v26.0", "https://graph.facebook.com/v26.0"))

    def test_a_mix_of_both_kinds_of_key_posts_each_through_its_own_host(self):
        self.env["IG_TOKEN_SMALL_CHANGE"] = TOKENS["small-change"]
        self.run_sweep(self.queue(("sc-1", "small-change", 0.5, True), ("ds-1", "dead-simple", 0.5, True)))
        self.assertEqual((len(self.ig.posts("1001")), len(self.ig.posts("1002")), self.hosts()), (1, 1, {"facebook", "instagram"}))

    def test_renewal_leaves_a_portfolio_key_alone_and_still_renews_the_other_kind(self):
        self.env["IG_TOKEN_SMALL_CHANGE"] = TOKENS["small-change"]
        publish.REFRESH = self.root + "/refresh_access_token"
        self.addCleanup(setattr, publish, "REFRESH", "https://graph.instagram.com/refresh_access_token")
        saved, said = {}, []
        failed = publish.refresh(self.queue(), self.env, self.http, saved.__setitem__, log=said.append)
        self.assertEqual((failed, list(saved)), ([], ["IG_TOKEN_SMALL_CHANGE"]))
        self.assertIn("IG_TOKEN_DEAD_SIMPLE is a portfolio key and needs no renewal", said)
        self.assertNotIn("SECRET", "\n".join(said))
        self.assertEqual([p for m, p, *_ in self.ig.calls], ["/refresh_access_token"])

    def test_numbers_are_read_through_the_same_host_as_the_key(self):
        q = self.queue(("sc-1", "small-change", 0.5, True))
        self.run_sweep(q)
        media = self.ledger["posts"]["sc-1"]["media"]
        self.ig.numbers[media] = {"likes": 12, "comments": 2, "insights": {"views": 900}}
        self.ig.calls.clear()
        got = report.instagram_numbers(q, self.ledger, self.env, self.http, log=self.log.append)
        self.assertEqual(got, {"sc-1": {"likes": 12, "comments": 2, "views": 900}})
        self.assertEqual(self.hosts(), {"facebook"})


if __name__ == "__main__":
    unittest.main()
