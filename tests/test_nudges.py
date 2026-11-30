"""Bot comments from human accounts (C) and the nudge clock (D)."""

from datetime import timedelta

from helpers import BOTS, T0, event, pr, review, window

from pr_prison.outcomes import outcome_events, review_rounds
from pr_prison.rules import Policy, classify_turn, inactive_at, is_bot_comment, nudge_times, review_kind
from pr_prison.series import court_counts

ACCT = Policy(bots=frozenset(BOTS), comment_accounts=frozenset({"rainsupreme"}))
MARKED = Policy(bots=frozenset(BOTS), comment_accounts=frozenset({"rainsupreme"}), comment_markers=("[auto]",))
START, END = window()
LONG = 200


def m(minutes=0, days=0):
    return T0 + timedelta(minutes=minutes, days=days)


def comment(who, minutes=0, days=0, length=LONG, marker=False, actor_type="User"):
    return event("comment", minutes, days, actor=who, actor_type=actor_type, body_len=length, suggestion=False,
                 marker_match=marker)


class TestBotCommentAccounts:
    def test_is_bot_comment(self):
        assert is_bot_comment("RainSupreme", "User", False, ACCT)
        assert not is_bot_comment("someone", "User", False, ACCT)
        assert is_bot_comment("coderabbitai", "Bot", False, ACCT)
        assert is_bot_comment("rainsupreme", "User", True, MARKED)
        assert not is_bot_comment("rainsupreme", "User", False, MARKED)

    def test_account_comments_earn_nothing_and_make_no_feed_entry(self):
        p = pr(events=[comment("rainsupreme", 10), comment("rainsupreme", 20, length=5)])
        assert outcome_events(p, START, END, ACCT) == []
        assert review_rounds(p, START, END, ACCT) == []

    def test_markers_keep_unmarked_comments_human(self):
        p = pr(events=[comment("rainsupreme", 10, marker=True), comment("rainsupreme", 20)])
        assert [(o["kind"], o["at"]) for o in outcome_events(p, START, END, MARKED)] == [("comment_given", m(20))]

    def test_submitted_reviews_of_the_account_still_count(self):
        p = pr(reviews=[review("rainsupreme", "CHANGES_REQUESTED", 10)])
        assert [o["kind"] for o in outcome_events(p, START, END, ACCT)] == ["review_given"]

    def test_thread_replies_of_the_account_are_bot_activity(self):
        r = review("rainsupreme", "COMMENTED", 10, body=0, inline=1, thread="human", reply_len=LONG)
        assert review_kind(r, "auth", ACCT) == "reply_account"
        p = pr(reviews=[r])
        assert outcome_events(p, START, END, ACCT) == []
        assert classify_turn(p, m(30), ACCT)["reason"] == "first_review"    # not a human review
        marked = dict(r, marker_match=False)
        assert review_kind(marked, "auth", MARKED) == "reply_human"

    def test_account_comment_is_not_activity_for_inactive_at(self):
        p = pr(created_days=-30, last_commit_days=-30, events=[comment("rainsupreme", days=-1)])
        assert inactive_at(p, m(), ACCT)
        assert not inactive_at(p, m(), Policy(bots=frozenset(BOTS)))


class TestNudgeClock:
    def fed(self, *extra_events, review_days=-20):
        return pr(created_days=-60, reviews=[review("rev", "CHANGES_REQUESTED", days=review_days)],
                  events=list(extra_events))

    def test_without_a_nudge_the_pr_goes_stale(self):
        t = classify_turn(self.fed(), m(), ACCT)
        assert (t["turn"], t["reason"]) == ("reviewer", "needs_nudge")

    def test_a_nudge_on_a_needs_nudge_pr_puts_it_back_in_the_authors_court(self):
        t = classify_turn(self.fed(comment("rev2", days=-2, length=5)), m(), ACCT)
        assert (t["turn"], t["reason"], t["since"]) == ("author", "feedback_given", "2026-12-09T19:00:00Z")

    def test_bot_and_account_comments_are_nudges_too(self):
        for who, kind in (("coderabbitai", "Bot"), ("rainsupreme", "User")):
            t = classify_turn(self.fed(comment(who, days=-2, actor_type=kind)), m(), ACCT)
            assert t["turn"] == "author", who

    def test_no_author_response_after_a_nudge_is_abandoned_candidate(self):
        t = classify_turn(self.fed(comment("rainsupreme", days=-15), review_days=-40), m(), ACCT)
        assert (t["turn"], t["reason"], t["since"]) == ("abandoned_candidate", "no_response_after_nudge",
                                                        "2026-11-26T19:00:00Z")

    def test_nudge_in_the_authors_court_restarts_the_clock(self):
        p = self.fed(comment("rev2", days=-5), review_days=-12)
        assert classify_turn(p, m(days=4), ACCT)["turn"] == "author"         # 9 days after the nudge
        assert classify_turn(p, m(days=10), ACCT)["turn"] == "abandoned_candidate"

    def test_author_response_after_a_nudge_hands_the_pr_back(self):
        p = self.fed(comment("rev2", days=-15), event("push", days=-1, actor="auth"), review_days=-40)
        t = classify_turn(p, m(), ACCT)
        assert (t["turn"], t["reason"]) == ("reviewer", "rereview_after_author_response")

    def test_author_comments_are_not_nudges(self):
        p = self.fed()
        assert nudge_times(dict(p, events=[comment("auth", days=-2)]), ACCT, m(days=-20), m()) == []

    def test_thread_replies_are_nudges(self):
        r = review("rev2", "COMMENTED", days=-2, body=0, inline=1, thread="bot", reply_len=5)
        p = dict(self.fed(), reviews=self.fed()["reviews"] + [r])
        assert nudge_times(p, ACCT, m(days=-20), None) == [m(days=-2)]

    def test_abandoned_is_inactive_and_has_its_own_court(self):
        p = self.fed(comment("rainsupreme", days=-15), review_days=-40)
        assert inactive_at(p, m(), ACCT)
        turns = {1: classify_turn(p, m(), ACCT), 2: classify_turn(pr(), m(), ACCT)}
        counts = court_counts(turns, [1, 2])
        assert counts["possibly_abandoned"] == 1 and counts["reviewer"] == 1

    def test_ci_failure_court_also_uses_the_nudge_clock(self):
        bot = comment("coderabbitai", days=-20, actor_type="Bot")
        p = pr(ci="FAILURE", last_commit_days=-40, created_days=-40, events=[bot])
        assert classify_turn(p, m(), ACCT)["turn"] == "abandoned_candidate"
