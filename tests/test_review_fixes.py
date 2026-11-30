"""Tests for the review findings S1-S6, N3, N4 (collector-v2 review)."""

import dataclasses
from datetime import timedelta

import pytest
from helpers import P, T0, at, event, pr, review, window

from pr_prison.outcomes import counted_outcome, outcome_events, outcomes_in_window, review_rounds
from pr_prison.rules import author_activity_times, classify_turn, has_human_review, review_kind, ts

S, E = window()
NOW = T0 + timedelta(minutes=120)


def kinds(p, policy=P):
    return [o["kind"] for o in outcomes_in_window(p, S, E, policy)]


def points(p, policy=P):
    return [r["points"] for r in review_rounds(p, S, E, policy)]


def turn(p, policy=P):
    return classify_turn(p, NOW, policy)


def rule(name):
    return dataclasses.replace(P, summary_rule=name)


class TestReviewKind:
    @pytest.mark.parametrize("state,body,inline,thread,expected", [
        ("COMMENTED", 0, 2, "new", "feedback"),
        ("COMMENTED", 0, 2, "human", "reply_human"),
        ("COMMENTED", 0, 2, "bot", "reply_bot"),
        ("COMMENTED", 0, 2, None, "reply_unknown"),
        ("COMMENTED", 5, 2, "bot", "feedback"),          # a body with inline comments is a review
        ("CHANGES_REQUESTED", 0, 1, None, "feedback"),   # no lookup for CHANGES_REQUESTED
        ("COMMENTED", 0, 0, None, "plain"),
        ("APPROVED", 100, 0, None, None),
        ("DISMISSED", 100, 3, None, None),
    ])
    def test_matrix(self, state, body, inline, thread, expected):
        r = review("rev", state, body=body, inline=inline, thread=thread)
        assert review_kind(r, "auth", P) == expected

    def test_bot_and_author_are_none(self):
        assert review_kind(review("coderabbitai", "COMMENTED"), "auth", P) is None
        assert review_kind(review("auth", "COMMENTED"), "auth", P) is None

    @pytest.mark.parametrize("name,body,expected", [
        ("count", 35, "feedback"),
        ("min_chars", 79, "plain"),
        ("min_chars", 80, "feedback"),
        ("on_author_response", 500, "summary_wait"),
    ])
    def test_summary_rules(self, name, body, expected):
        r = review("rev", "CHANGES_REQUESTED", body=body)
        assert review_kind(r, "auth", rule(name)) == expected


class TestSummaryRules:
    def hold(self, **kw):
        return pr(reviews=[review("rev", "CHANGES_REQUESTED", 10, body=35)], last_commit_days=-3, **kw)

    def test_min_chars_short_hold_is_no_outcome_and_no_court_move(self):
        p = self.hold()
        assert kinds(p) == [] and points(p) == []
        assert turn(p)["turn"] == "reviewer"

    def test_count_rule_counts_the_hold(self):
        p = self.hold()
        assert kinds(p, rule("count")) == ["feedback_given"]
        assert turn(p, rule("count"))["turn"] == "author"

    def test_on_author_response_credits_at_the_response(self):
        p = self.hold(events=[event("comment", 40, actor="auth")])
        outs = outcomes_in_window(p, S, E, rule("on_author_response"))
        assert [(o["kind"], o["at"], o["basis"]) for o in outs] == [("feedback_given", ts(at(40)), ts(at(10)))]
        assert points(p, rule("on_author_response")) == [1.0]

    def test_on_author_response_without_response_is_nothing(self):
        p = self.hold()
        assert kinds(p, rule("on_author_response")) == []
        assert turn(p, rule("on_author_response"))["turn"] == "reviewer"

    def test_on_author_response_after_window_is_not_counted(self):
        p = self.hold(events=[event("comment", 300, actor="auth")])
        assert kinds(p, rule("on_author_response")) == []

    def test_on_author_response_rounds_use_review_time(self):
        # summary at 10 (credited at 20), new review at 30 after the
        # author response at 20: two rounds.
        p = pr(reviews=[review("rev", "COMMENTED", 10, body=200), review("rev2", "COMMENTED", 30, inline=1,
                                                                         body=0, thread="new")],
               events=[event("comment", 20, actor="auth")], last_commit_days=-3)
        assert points(p, rule("on_author_response")) == [1.0, 0.5]


class TestThreadReplies:
    def test_bot_thread_reply_is_no_outcome_no_court_change(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10, body=0, inline=1, thread="bot")])
        assert kinds(p) == [] and points(p) == []
        assert turn(p)["reason"] == "first_review"
        assert not has_human_review(p, P)

    def test_unknown_reply_is_not_counted(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10, body=0, inline=1)])
        assert kinds(p) == [] and turn(p)["reason"] == "first_review"

    def test_human_thread_reply_is_shown_with_no_points(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10, body=0, inline=1, thread="human")], last_commit_days=-3)
        outs = outcomes_in_window(p, S, E, P)
        assert [o["kind"] for o in outs] == ["thread_reply"]
        assert counted_outcome(outs) is None and points(p) == []

    def test_human_thread_reply_after_author_response_moves_court(self):
        p = pr(reviews=[review("rev", "COMMENTED", -60, inline=2, body=0, thread="new"),
                        review("rev", "COMMENTED", 30, body=0, inline=1, thread="human")],
               events=[event("push", 20, actor="auth")], last_commit_days=-3)
        t = turn(p)
        assert t["turn"] == "author" and t["reason"] == "reviewer_replied" and t["since"] == at(30)
        assert points(p) == []  # the reply earns nothing

    def test_human_thread_reply_without_author_response_keeps_court(self):
        p = pr(reviews=[review("rev", "COMMENTED", 30, body=0, inline=1, thread="human")],
               last_commit_author="other", last_commit_days=-3)
        assert turn(p)["turn"] == "reviewer"


class TestAuthorResponses:
    def feedback_then(self, *events, **kw):
        return pr(reviews=[review("rev", "CHANGES_REQUESTED", 10)], events=list(events), last_commit_days=-3, **kw)

    def test_commit_by_author_is_a_response(self):
        p = self.feedback_then(event("commit", 20, actor="auth"))
        assert turn(p)["reason"] == "rereview_after_author_response"

    def test_commit_by_someone_else_is_not(self):
        p = self.feedback_then(event("commit", 20, actor="maint"))
        assert turn(p)["turn"] == "author"

    def test_merge_from_base_by_author_is_not(self):
        p = self.feedback_then(event("commit", 20, actor="auth", merge=True))
        assert turn(p)["turn"] == "author"

    def test_force_push_by_someone_else_is_not(self):
        p = self.feedback_then(event("push", 20, actor="maint"))
        assert turn(p)["turn"] == "author"

    def test_other_commit_does_not_open_a_new_round(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10), review("rev", "COMMENTED", 40)],
               events=[event("commit", 20, actor="maint")], last_commit_days=-3)
        assert points(p) == [1.0]

    def test_other_commit_still_makes_approval_stale(self):
        p = pr(reviews=[review("rev", "APPROVED", 10)], events=[event("commit", 20, actor="maint")],
               last_commit_days=-3, review_decision="APPROVED")
        assert turn(p)["reason"] == "approval_stale_head"

    def test_head_commit_author_decides(self):
        mine = pr(last_commit_days=-1)
        other = pr(last_commit_days=-1, last_commit_author="maint")
        assert author_activity_times(mine, P.bots)[0]
        assert author_activity_times(other, P.bots) == ([], [ts(at(days=-1))])


class TestMergedAfterReview:
    def merged(self, *reviews):
        return pr(state="MERGED", merged_min=60, reviews=list(reviews), last_commit_days=-3)

    @pytest.mark.parametrize("r,counts", [
        (review("rev", "APPROVED", 10, substantive=False), True),
        (review("rev", "CHANGES_REQUESTED", 10, body=35), True),
        (review("rev", "COMMENTED", 10, body=0, inline=1, thread="new"), True),
        (review("rev", "COMMENTED", 10, body=0, inline=1, thread="human"), False),
        (review("rev", "COMMENTED", 10, substantive=False), False),
        (review("rev", "COMMENTED", 10, body=35), False),
        (review("rev", "DISMISSED", 10), False),
    ])
    def test_review_kinds(self, r, counts):
        assert ("merged_after_review" in kinds(self.merged(r))) is counts

    def test_older_head_flag(self):
        old = self.merged(review("rev", "APPROVED", 10, commit="c1"))
        outs = outcome_events(old, S, E, P)
        assert outs[0]["approved_on_older_head"] is True
        cur = self.merged(review("rev", "APPROVED", 10, commit="c1"), review("rev2", "APPROVED", 20, commit="head"))
        assert outcome_events(cur, S, E, P)[0]["approved_on_older_head"] is False
        unknown = self.merged(review("rev", "APPROVED", 10))
        assert outcome_events(unknown, S, E, P)[0]["approved_on_older_head"] is False


class TestRoundsBeforeWindow:
    def test_round_started_before_window_is_not_counted_again(self):
        p = pr(reviews=[review("a", "COMMENTED", -1), review("b", "COMMENTED", 5)], last_commit_days=-3)
        assert kinds(p) == ["feedback_given"]
        assert points(p) == []

    def test_author_response_before_window_opens_a_new_round(self):
        p = pr(reviews=[review("a", "COMMENTED", -30), review("b", "COMMENTED", 5)],
               events=[event("push", -10, actor="auth")], last_commit_days=-3)
        assert points(p) == [1.0]

    def test_author_response_inside_window_opens_a_new_round(self):
        p = pr(reviews=[review("a", "COMMENTED", -30), review("b", "COMMENTED", 5), review("b", "COMMENTED", 50)],
               events=[event("push", 20, actor="auth")], last_commit_days=-3)
        assert points(p) == [1.0]


class TestPendingDecision:
    def labeled(self, comment_min, actor="tsc2"):
        return pr(events=[event("labeled", 30, actor="tsc1", label="major-decision-pending"),
                          event("comment", comment_min, actor=actor)])

    def test_comment_within_a_day_after(self):
        assert kinds(self.labeled(30 + 24 * 60)) == ["decision_recorded"]

    def test_comment_within_a_day_before(self):
        assert kinds(self.labeled(30 - 24 * 60)) == ["decision_recorded"]

    def test_comment_more_than_a_day_away(self):
        assert kinds(self.labeled(30 + 24 * 60 + 1)) == []

    def test_review_body_counts_as_comment(self):
        p = pr(reviews=[review("tsc2", "COMMENTED", 31)],
               events=[event("labeled", 30, actor="tsc1", label="major-decision-pending")])
        assert "decision_recorded" in kinds(p)

    def test_process_labels_are_decisions(self):
        for label in ("stalled", "needs-doc-pr", "client-changes-needed"):
            assert kinds(pr(events=[event("labeled", 5, actor="tsc1", label=label)])) == ["decision_recorded"]
