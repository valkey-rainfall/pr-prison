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


class TestRoboRainMarker:
    """Owner decision: only rainsupreme comments signed by Robo-Rain are bot activity."""

    def node(self, body):
        return {"__typename": "IssueComment", "createdAt": "2026-12-11T19:10:00Z", "body": body,
                "author": {"__typename": "User", "login": "rainsupreme"}}

    def test_default_marker_is_matched_case_insensitively(self):
        from pr_prison.fetch import parse_event
        from pr_prison.rulebook import build_rules
        policy = build_rules({}).policy
        signed = parse_event(self.node("Any update?\n\nComment by Robo-Rain, for my human"), policy.comment_markers)
        plain = parse_event(self.node("I reviewed the cluster bus change and the slot math. " * 3),
                            policy.comment_markers)
        assert signed["marker_match"] and not plain["marker_match"]
        p = pr(events=[dict(signed, at="2026-12-11T19:10:00Z"), dict(plain, at="2026-12-11T19:20:00Z")])
        assert [o["kind"] for o in outcome_events(p, START, END, policy)] == ["comment_given"]
        assert parse_event(self.node("ROBO-RAIN"), policy.comment_markers)["marker_match"]


class TestTemplateComments:
    TEXT = "Hi @%s, friendly reminder: this PR has been waiting on you for %d days. Please take a look at the review."

    def prs(self, n, policy):
        from pr_prison.fetch import measure_comment, text_hash
        out = []
        for i in range(n):
            body = self.TEXT % (f"user{i}", 10 + i)
            length, sug = measure_comment(body)
            e = event("comment", 10 + i, actor="helper", body_len=length, suggestion=sug, text_hash=text_hash(body))
            out.append((str(i), pr(number=i, events=[e])))
        return out

    def test_same_text_on_three_prs_is_nudged_with_no_points(self):
        from pr_prison.outcomes import template_hashes
        records = self.prs(3, P3)
        templates = template_hashes(records, START, END, P3)
        assert len(templates) == 1
        import dataclasses
        pol = dataclasses.replace(P3, template_hashes=templates)
        for _, p in records:
            assert [o["kind"] for o in outcome_events(p, START, END, pol)] == ["nudged"]
            assert outcome_events(p, START, END, pol)[0]["template"] is True
            assert review_rounds(p, START, END, pol) == []

    def test_feed_marks_template_nudges_only(self):
        from pr_prison.metrics import feed_block
        score = {"points": 0.0, "round": None}
        outs = [dict(o, repo="o/r", number=n, title="t", score=score)
                for n, o in ((1, {"kind": "nudged", "at": T0, "template": True}),
                             (2, {"kind": "nudged", "at": T0}))]
        feed = {e["number"]: e for e in feed_block({"room": outs}, "o/r", {})}
        assert feed[1]["template"] is True
        assert "template" not in feed[2]

    def test_two_copies_or_rule_off_still_count(self):
        from pr_prison.outcomes import template_hashes
        assert template_hashes(self.prs(2, P3), START, END, P3) == frozenset()
        assert template_hashes(self.prs(5, ACCT), START, END, ACCT) == frozenset()   # template_min_prs 0

    def test_hash_ignores_mentions_numbers_case_and_quotes(self):
        from pr_prison.fetch import text_hash
        assert text_hash("Hi @a, 3 days\n> quoted") == text_hash("hi   @bob-x, 41 DAYS")
        assert text_hash("one text") != text_hash("another text")


P3 = Policy(bots=frozenset(BOTS), template_min_prs=3)


class TestTemplateRuleRound3:
    """Re-review: any length, any author; the marker line is not part of the hash."""

    LONG = ("Sorry for the long wait on this one! Are you still interested in getting this merged? "
            "If so, please rebase on the latest unstable branch and resolve the conflicts. " * 2)

    def comment_on(self, n, body, who="helper", markers=()):
        from pr_prison.fetch import measure_comment, text_hash
        length, sug = measure_comment(body)
        return (str(n), pr(number=n, last_commit_days=-1, events=[event("comment", 10 + n, actor=who, body_len=length, suggestion=sug,
                                                   text_hash=text_hash(body, markers))]))

    def test_marker_line_is_left_out_of_the_hash(self):
        from pr_prison.fetch import text_hash
        signed = self.LONG + "\n\U0001F916 Comment by Robo-Rain, for my human"
        assert text_hash(signed, ("robo-rain",)) == text_hash(self.LONG, ("robo-rain",))
        assert text_hash(signed) != text_hash(self.LONG)

    def test_short_template_is_nudged_even_on_an_active_pr(self):
        import dataclasses
        from pr_prison.outcomes import template_hashes
        records = [self.comment_on(n, "Gentle ping, any update?") for n in (1, 2, 3)]
        templates = template_hashes(records, START, END, P3)
        pol = dataclasses.replace(P3, template_hashes=templates)
        p = records[0][1]
        assert not inactive_at(p, m(11), pol)
        assert [o["kind"] for o in outcome_events(p, START, END, pol)] == ["nudged"]

    def test_unsigned_copies_from_the_bot_account_are_caught_by_the_template_rule(self):
        import dataclasses
        from pr_prison.outcomes import template_hashes
        pol = dataclasses.replace(MARKED, template_min_prs=3)
        records = [self.comment_on(n, self.LONG, who="rainsupreme", markers=pol.comment_markers) for n in (1, 2, 3)]
        templates = template_hashes(records, START, END, pol)
        assert len(templates) == 1
        pol = dataclasses.replace(pol, template_hashes=templates)
        assert all([o["kind"] for o in outcome_events(p, START, END, pol)] == ["nudged"] for _, p in records)

    def test_marked_comments_stay_bot_activity_and_are_not_templates(self):
        from pr_prison.outcomes import template_hashes
        import dataclasses
        pol = dataclasses.replace(MARKED, template_min_prs=3)
        records = []
        for n in (1, 2, 3):
            key, p = self.comment_on(n, self.LONG + "\n[auto]", who="rainsupreme", markers=pol.comment_markers)
            p["events"][0]["marker_match"] = True
            records.append((key, p))
        assert template_hashes(records, START, END, pol) == frozenset()
        assert outcome_events(records[0][1], START, END, pol) == []
