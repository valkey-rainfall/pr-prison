"""Tests for the review rules (owner decisions of 2026-11-30) and the
review findings S1-S6, N3, N4."""

import dataclasses
from datetime import timedelta

import pytest
from helpers import P, T0, at, event, pr, review, window

from pr_prison.outcomes import counted_outcome, outcome_events, outcomes_in_window, review_rounds
from pr_prison.rules import author_activity_times, classify_turn, has_human_review, review_kind, size_weight, ts

S, E = window()
NOW = T0 + timedelta(minutes=120)
WEIGHTED = dataclasses.replace(P, size_weight=True)


def kinds(p, policy=P):
    return [o["kind"] for o in outcomes_in_window(p, S, E, policy)]


def points(p, policy=P):
    return [r["points"] for r in review_rounds(p, S, E, policy)]


def turn(p, policy=P):
    return classify_turn(p, NOW, policy)


def active(**kw):
    """A PR with a commit yesterday, so short comments are ignored."""
    return pr(last_commit_days=-1, **kw)


class TestReviewKind:
    @pytest.mark.parametrize("state,body,inline,thread,expected", [
        ("APPROVED", 0, 0, None, "review"),
        ("CHANGES_REQUESTED", 35, 0, None, "review"),     # a short "please hold" is a review
        ("DISMISSED", 0, 0, None, "review"),
        ("COMMENTED", 5, 0, None, "review"),
        ("COMMENTED", 5, 2, "bot", "review"),             # a body makes it a review
        ("COMMENTED", 0, 2, "new", "review"),             # a new inline thread
        ("COMMENTED", 0, 2, "human", "reply_human"),
        ("COMMENTED", 0, 2, "bot", "reply_bot"),
        ("COMMENTED", 0, 2, None, "reply_unknown"),
        ("COMMENTED", 0, 0, None, "plain"),
        ("PENDING", 100, 0, None, None),
    ])
    def test_matrix(self, state, body, inline, thread, expected):
        r = review("rev", state, body=body, inline=inline, thread=thread)
        assert review_kind(r, "auth", P) == expected

    def test_bot_and_author_are_none(self):
        assert review_kind(review("coderabbitai", "COMMENTED"), "auth", P) is None
        assert review_kind(review("auth", "COMMENTED"), "auth", P) is None


class TestReviews:
    @pytest.mark.parametrize("state,body", [("APPROVED", 0), ("CHANGES_REQUESTED", 35), ("COMMENTED", 5)])
    def test_every_submitted_review_counts(self, state, body):
        p = active(reviews=[review("rev", state, 10, body=body)])
        assert kinds(p) == ["review_given"] and points(p) == [1.0]

    def test_approval_does_not_move_the_turn(self):
        p = active(reviews=[review("rev", "APPROVED", 10)])
        assert turn(p)["turn"] == "reviewer"

    @pytest.mark.parametrize("state,body,inline,thread", [
        ("CHANGES_REQUESTED", 35, 0, None), ("COMMENTED", 5, 0, None), ("COMMENTED", 0, 1, "new")])
    def test_feedback_moves_the_turn_to_the_author(self, state, body, inline, thread):
        p = active(reviews=[review("rev", state, 10, body=body, inline=inline, thread=thread)])
        assert turn(p)["reason"] == "feedback_given"

    def test_bot_review_is_nothing(self):
        assert kinds(active(reviews=[review("coderabbitai", "CHANGES_REQUESTED", 10)])) == []


class TestComments:
    def test_substantial_issue_comment_counts(self):
        p = active(events=[event("comment", 10, actor="rev", body_len=80)])
        assert kinds(p) == ["comment_given"] and points(p) == [1.0]

    def test_suggestion_block_counts_whatever_its_length(self):
        p = active(events=[event("comment", 10, actor="rev", body_len=3, suggestion=True)])
        assert kinds(p) == ["comment_given"]

    def test_short_comment_on_active_pr_is_ignored(self):
        assert kinds(active(events=[event("comment", 10, actor="rev", body_len=79)])) == []

    def test_short_comment_on_inactive_pr_is_a_nudge(self):
        p = pr(last_commit_days=-20, events=[event("comment", 10, actor="rev", body_len=10)])
        outs = outcomes_in_window(p, S, E, P)
        assert [o["kind"] for o in outs] == ["nudged"]
        assert counted_outcome(outs) is None and points(p) == []

    def test_only_one_nudge_per_window(self):
        p = pr(last_commit_days=-20, events=[event("comment", 10, actor="rev"), event("comment", 20, actor="rev2")])
        assert [o["kind"] for o in outcome_events(p, S, E, P)] == ["nudged"]

    def test_author_and_bot_comments_are_nothing(self):
        p = pr(last_commit_days=-20, events=[event("comment", 10, actor="auth", body_len=200),
                                             event("comment", 11, actor="coderabbitai", body_len=200)])
        assert kinds(p) == []

    def test_comment_does_not_move_the_turn(self):
        p = active(events=[event("comment", 10, actor="rev", body_len=200)])
        assert turn(p)["turn"] == "reviewer"


class TestThreadReplies:
    def reply(self, thread, length=0, suggestion=False, minutes=10):
        return review("rev", "COMMENTED", minutes, body=0, inline=1, thread=thread, reply_len=length,
                      reply_suggestion=suggestion)

    @pytest.mark.parametrize("thread", ["human", "bot"])
    def test_substantial_reply_counts(self, thread):
        p = active(reviews=[self.reply(thread, length=120)])
        assert kinds(p) == ["comment_given"] and points(p) == [1.0]

    def test_reply_with_suggestion_counts(self):
        assert kinds(active(reviews=[self.reply("human", length=2, suggestion=True)])) == ["comment_given"]

    def test_short_reply_on_active_pr_is_ignored(self):
        assert kinds(active(reviews=[self.reply("human", length=12)])) == []

    def test_short_reply_on_inactive_pr_is_a_nudge(self):
        assert kinds(pr(last_commit_days=-20, reviews=[self.reply("bot", length=12)])) == ["nudged"]

    def test_bot_thread_reply_does_not_change_the_turn(self):
        p = active(reviews=[self.reply("bot", length=200)])
        assert turn(p)["reason"] == "first_review"
        assert not has_human_review(p, P)

    def test_unknown_reply_is_nothing_until_looked_up(self):
        p = active(reviews=[review("rev", "COMMENTED", 10, body=0, inline=1)])
        assert kinds(p) == [] and turn(p)["reason"] == "first_review"

    def test_human_thread_reply_after_author_response_moves_court(self):
        p = pr(reviews=[review("rev", "COMMENTED", -60, inline=2, body=0, thread="new"), self.reply("human", minutes=30)],
               events=[event("push", 20, actor="auth")], last_commit_days=-3)
        t = turn(p)
        assert t["turn"] == "author" and t["reason"] == "reviewer_replied" and t["since"] == at(30)

    def test_human_thread_reply_without_author_response_keeps_court(self):
        p = pr(reviews=[self.reply("human", minutes=30)], last_commit_author="other", last_commit_days=-3)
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
        (review("rev", "COMMENTED", 10, body=35), True),
        (review("rev", "COMMENTED", 10, body=0, inline=1, thread="new"), True),
        (review("rev", "COMMENTED", 10, body=0, inline=1, thread="human", reply_len=200), False),
        (review("rev", "COMMENTED", 10, substantive=False), False),
        (review("auth", "APPROVED", 10), False),
    ])
    def test_review_kinds(self, r, counts):
        assert ("merged_after_review" in kinds(self.merged(r))) is counts

    def test_older_head_flag(self):
        old = self.merged(review("rev", "APPROVED", 10, commit="c1"))
        assert outcome_events(old, S, E, P)[-1]["approved_on_older_head"] is True
        cur = self.merged(review("rev", "APPROVED", 10, commit="c1"), review("rev2", "APPROVED", 20, commit="head"))
        assert outcome_events(cur, S, E, P)[-1]["approved_on_older_head"] is False
        unknown = self.merged(review("rev", "APPROVED", 10))
        assert outcome_events(unknown, S, E, P)[-1]["approved_on_older_head"] is False


class TestRoundsBeforeWindow:
    def test_round_started_before_window_is_not_counted_again(self):
        p = pr(reviews=[review("a", "COMMENTED", -1), review("b", "COMMENTED", 5)], last_commit_days=-3)
        assert kinds(p) == ["review_given"]
        assert points(p) == []

    def test_author_response_before_window_opens_a_new_round(self):
        p = pr(reviews=[review("a", "COMMENTED", -30), review("b", "COMMENTED", 5)],
               events=[event("push", -10, actor="auth")], last_commit_days=-3)
        assert points(p) == [1.0]

    def test_author_response_inside_window_opens_a_new_round(self):
        p = pr(reviews=[review("a", "COMMENTED", -30), review("b", "COMMENTED", 5), review("b", "COMMENTED", 50)],
               events=[event("push", 20, actor="auth")], last_commit_days=-3)
        assert points(p) == [1.0]


TSC_DECISIONS = ("major-decision-approved", "major-decision-deferred")


class TestTscDecisionsAreNotTracked:
    """Owner decision 2026-12-04, case (a): the TSC recording its decision
    (major-decision-approved / -deferred) gives no outcome and no points."""

    @pytest.mark.parametrize("label", TSC_DECISIONS)
    @pytest.mark.parametrize("actor", ("tsc1", "auth"))
    def test_label_alone_is_nothing(self, label, actor):
        p = pr(events=[event("labeled", 5, actor=actor, label=label)])
        assert kinds(p) == [] and points(p) == []

    @pytest.mark.parametrize("label", TSC_DECISIONS)
    def test_label_with_a_reason_is_nothing(self, label):
        p = pr(events=[event("labeled", 30, actor="tsc1", label=label), event("comment", 40, actor="tsc2")])
        assert kinds(p) == [] and points(p) == []

    @pytest.mark.parametrize("label", TSC_DECISIONS + ("major-decision-pending", "stalled"))
    def test_label_adds_no_points_to_a_round(self, label):
        # the review body (within 24 h) explains a pending or process label
        p = pr(reviews=[review("a", "COMMENTED", 10)], events=[event("labeled", 30, actor="tsc1", label=label)],
               last_commit_days=-3)
        extra = {"major-decision-pending": ["sent_to_tsc"], "stalled": ["blocked_with_reason"]}.get(label, [])
        assert kinds(p) == ["review_given"] + extra
        assert [(r["kind"], r["points"]) for r in review_rounds(p, S, E, P)] == [("round", 1.0)]

    @pytest.mark.parametrize("label", ("major-decision-pending", "major-decision-deferred"))
    def test_tsc_court_still_counts(self, label):
        p = pr(labels=[label], events=[event("labeled", 5, actor="tsc1", label=label)])
        assert turn(p)["turn"] == "tsc"


class TestSentToTsc:
    """Case (b): a non-author adds major-decision-pending with a non-author
    human comment within 24 h (N4). A clear next step, no points."""

    def labeled(self, comment_min, actor="tsc2", labeler="tsc1"):
        return pr(events=[event("labeled", 30, actor=labeler, label="major-decision-pending"),
                          event("comment", comment_min, actor=actor)])

    def test_comment_within_a_day_after(self):
        assert kinds(self.labeled(30 + 24 * 60)) == ["sent_to_tsc"]

    def test_comment_within_a_day_before(self):
        assert kinds(self.labeled(30 - 24 * 60)) == ["sent_to_tsc"]

    def test_labeler_may_give_the_reason(self):
        assert kinds(self.labeled(40, actor="tsc1")) == ["sent_to_tsc"]

    def test_comment_more_than_a_day_away(self):
        assert "sent_to_tsc" not in kinds(self.labeled(30 + 24 * 60 + 1))

    def test_author_comment_is_no_reason(self):
        assert "sent_to_tsc" not in kinds(self.labeled(40, actor="auth"))

    def test_author_as_labeler_is_nothing(self):
        assert "sent_to_tsc" not in kinds(self.labeled(40, labeler="auth"))

    def test_without_a_comment_is_nothing(self):
        assert kinds(pr(events=[event("labeled", 30, actor="tsc1", label="major-decision-pending")])) == []

    def test_review_body_counts_as_comment(self):
        p = pr(reviews=[review("tsc2", "COMMENTED", 31)],
               events=[event("labeled", 30, actor="tsc1", label="major-decision-pending")])
        assert "sent_to_tsc" in kinds(p)

    def test_counts_as_a_clear_next_step_with_no_points(self):
        p = self.labeled(40)
        assert counted_outcome(outcomes_in_window(p, S, E, P))["kind"] == "sent_to_tsc"
        assert points(p) == []


class TestSizeWeight:
    @pytest.mark.parametrize("size,weight", [(0, 1.0), (49, 1.0), (50, 1.5), (299, 1.5), (300, 2.0),
                                             (999, 2.0), (1000, 3.0), (50000, 3.0)])
    def test_bands(self, size, weight):
        assert size_weight({"size": size}, WEIGHTED) == weight
        assert size_weight({"size": size}, P) == 1.0

    def test_custom_bands(self):
        policy = dataclasses.replace(P, size_weight=True, size_bands=((10, 1.0), (None, 4.0)))
        assert size_weight({"size": 10}, policy) == 4.0

    def rounds_pr(self, size):
        revs, evs = [], []
        for i in range(12):
            revs.append(review("a", "COMMENTED", 10 + i * 10))
            evs.append(event("push", 15 + i * 10, actor="auth"))
        return pr(reviews=revs, events=evs, last_commit_days=-3, size=size)

    def test_off_ignores_size(self):
        assert points(self.rounds_pr(5000))[:3] == [1.0, 0.5, 0.25]
        assert abs(sum(points(self.rounds_pr(5000))) - (2.0 - 2.0 ** -11)) < 1e-9

    def test_on_weights_rounds_and_cap(self):
        pts = points(self.rounds_pr(400), WEIGHTED)
        assert pts[:3] == [2.0, 1.0, 0.5]
        assert sum(pts) <= 4.0 and abs(sum(pts) - (4.0 - 2.0 ** -10)) < 1e-9

    def test_blocked_with_reason_earns_nothing_when_weighted(self):
        p = pr(events=[event("labeled", 5, actor="tsc1", label="stalled"), event("comment", 6, actor="tsc2")],
               size=2000)
        assert points(p, WEIGHTED) == []


PROCESS = ("stalled", "needs-doc-pr", "client-changes-needed")


class TestProcessLabels:
    def labeled(self, label, labeler="tsc1", commenter="tsc2", comment_min=40):
        evs = [event("labeled", 30, actor=labeler, label=label)]
        if commenter:
            evs.append(event("comment", comment_min, actor=commenter))
        return pr(events=evs)

    @pytest.mark.parametrize("label", PROCESS)
    def test_with_a_reason_is_blocked_with_reason(self, label):
        assert kinds(self.labeled(label)) == ["blocked_with_reason"]

    @pytest.mark.parametrize("label", PROCESS)
    def test_counts_as_a_clear_next_step_with_no_points(self, label):
        p = self.labeled(label)
        assert counted_outcome(outcomes_in_window(p, S, E, P))["kind"] == "blocked_with_reason"
        assert points(p) == []

    def test_comment_within_a_day_before_the_label(self):
        assert kinds(self.labeled("stalled", comment_min=30 - 24 * 60)) == ["blocked_with_reason"]

    def test_review_body_counts_as_the_reason(self):
        p = pr(reviews=[review("tsc2", "COMMENTED", 31)], events=[event("labeled", 30, actor="tsc1", label="stalled")])
        assert "blocked_with_reason" in kinds(p)

    def test_does_not_use_up_the_cap(self):
        evs = [event("labeled", 5, actor="tsc1", label="stalled"), event("comment", 6, actor="tsc2")]
        revs = []
        for i in range(6):
            revs.append(review("a", "COMMENTED", 10 + i * 10))
            evs.append(event("push", 15 + i * 10, actor="auth"))
        rounds = review_rounds(pr(reviews=revs, events=evs, last_commit_days=-3), S, E, P)
        assert {r["kind"] for r in rounds} == {"round"}
        assert [r["points"] for r in rounds] == [1.0, 0.5, 0.25, 0.125, 0.0625, 0.03125]

    @pytest.mark.parametrize("label", PROCESS)
    def test_labeler_may_give_the_reason(self, label):
        assert kinds(self.labeled(label, commenter="tsc1")) == ["blocked_with_reason"]

    @pytest.mark.parametrize("label", PROCESS)
    def test_without_a_comment_is_nothing(self, label):
        assert "blocked_with_reason" not in kinds(self.labeled(label, commenter=None))

    @pytest.mark.parametrize("label", PROCESS)
    def test_comment_more_than_a_day_away_is_nothing(self, label):
        assert "blocked_with_reason" not in kinds(self.labeled(label, comment_min=30 + 24 * 60 + 1))

    @pytest.mark.parametrize("label", PROCESS)
    def test_author_comment_is_no_reason(self, label):
        assert "blocked_with_reason" not in kinds(self.labeled(label, commenter="auth"))

    @pytest.mark.parametrize("label", PROCESS)
    def test_author_as_labeler_is_nothing(self, label):
        assert "blocked_with_reason" not in kinds(self.labeled(label, labeler="auth"))

    def test_bot_comment_is_no_reason(self):
        assert "blocked_with_reason" not in kinds(self.labeled("stalled", commenter="coderabbitai"))
