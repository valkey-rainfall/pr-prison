from datetime import timedelta

import pytest

from helpers import BOTS, P, T0, at, event, pr, review, window

from pr_prison.outcomes import counted_outcome, outcomes_in_window, review_rounds
from pr_prison.rules import classify_turn, is_bot, labels_at, ts, window_status

S, E = window()


def kinds(p, start=S, end=E):
    return [o["kind"] for o in outcomes_in_window(p, start, end, P)]


def first_kind(p):
    o = counted_outcome(outcomes_in_window(p, S, E, P))
    return o and o["kind"]


class TestBots:
    def test_listed_login(self):
        assert is_bot("coderabbitai", "User", BOTS)
        assert is_bot("CodeRabbitAI", "User", BOTS)

    def test_bot_suffix_and_type(self):
        assert is_bot("dependabot[bot]", "User", BOTS)
        assert is_bot("codecov", "Bot", BOTS)

    def test_human_and_ghost(self):
        assert not is_bot("alice", "User", BOTS)
        assert is_bot("", "", BOTS)  # deleted account: not provably human

    def test_bot_review_is_not_feedback(self):
        p = pr(reviews=[review("coderabbitai", "CHANGES_REQUESTED", 10)])
        assert kinds(p) == []


class TestMergedAfterReview:
    def test_merged_with_prior_human_review(self):
        p = pr(state="MERGED", merged_min=30, reviews=[review("rev", "APPROVED", days=-2)])
        assert first_kind(p) == "merged_after_review"

    def test_merged_without_human_review_does_not_count(self):
        p = pr(state="MERGED", merged_min=30,
               reviews=[review("auth", "COMMENTED", 5), review("coderabbitai", "APPROVED", 6)])
        assert kinds(p) == []

    def test_review_after_merge_does_not_count(self):
        p = pr(state="MERGED", merged_min=30, reviews=[review("rev", "APPROVED", 40, substantive=False)])
        assert kinds(p) == ["review_given"]  # the late review counts, the merge does not


class TestFeedback:
    def test_commented_with_body_counts(self):
        assert kinds(pr(reviews=[review("rev", "COMMENTED", 10)])) == ["review_given"]

    def test_commented_empty_does_not_count(self):
        active = pr(reviews=[review("rev", "COMMENTED", 10, substantive=False)], last_commit_days=-1)
        assert kinds(active) == []

    def test_changes_requested_counts(self):
        assert kinds(pr(reviews=[review("rev", "CHANGES_REQUESTED", 10)])) == ["review_given"]

    def test_approval_counts_but_keeps_the_turn(self):
        p = pr(reviews=[review("rev", "APPROVED", 10)], last_commit_days=-1)
        assert kinds(p) == ["review_given"]
        assert classify_turn(p, T0 + timedelta(minutes=60), P)["turn"] == "reviewer"

    def test_author_review_reply_does_not_count(self):
        assert kinds(pr(reviews=[review("auth", "COMMENTED", 10)])) == []


class TestClosed:
    def test_closed_with_human_comment(self):
        p = pr(state="CLOSED", closed_min=20, events=[event("comment", 19, actor="auth"),
                                                       event("closed", 20, actor="auth")])
        assert first_kind(p) == "closed_with_reason"

    def test_closed_silently_does_not_count(self):
        p = pr(state="CLOSED", closed_min=20, events=[event("closed", 20, actor="auth")])
        assert kinds(p) == []

    def test_closed_with_bot_comment_only_does_not_count(self):
        p = pr(state="CLOSED", closed_min=20, events=[event("comment", 19, actor="github-actions"),
                                                       event("closed", 20, actor="rev")])
        assert kinds(p) == []

    def test_duplicate_reason_counts(self):
        p = pr(state="CLOSED", closed_min=20, events=[event("closed", 20, actor="rev", reason="DUPLICATE")])
        assert kinds(p) == ["closed_with_reason"]

    def test_comment_more_than_a_day_before_close_does_not_count(self):
        p = pr(state="CLOSED", closed_min=20, events=[event("comment", 20 - 24 * 60 - 1, actor="rev"),
                                                       event("closed", 20, actor="rev")])
        assert kinds(p) == []

    def test_comment_just_before_window_counts_when_within_a_day(self):
        p = pr(state="CLOSED", closed_min=20, events=[event("comment", -5, actor="rev"),
                                                       event("closed", 20, actor="rev")])
        assert kinds(p) == ["closed_with_reason"]

    def test_bot_closer_does_not_count(self):
        p = pr(state="CLOSED", closed_min=20, events=[event("comment", 19, actor="rev"),
                                                       event("closed", 20, actor="github-actions")])
        assert "closed_with_reason" not in kinds(p)

    def test_author_comment_counts_only_when_author_closes(self):
        by_other = pr(state="CLOSED", closed_min=20, events=[event("comment", 19, actor="auth"),
                                                              event("closed", 20, actor="rev")])
        assert kinds(by_other) == []
        by_author = pr(state="CLOSED", closed_min=20, events=[event("comment", 19, actor="auth"),
                                                               event("closed", 20, actor="auth")])
        assert kinds(by_author) == ["closed_with_reason"]

    def test_close_event_a_second_after_closed_at(self):
        p = pr(state="CLOSED", closed_min=20, events=[event("comment", 19.9, actor="auth"),
                                                       event("closed", 20.02, actor="auth")])
        assert kinds(p) == ["closed_with_reason"]

    def test_review_body_by_non_author_explains_close(self):
        p = pr(state="CLOSED", closed_min=20, reviews=[review("rev", "COMMENTED", 10)],
               events=[event("closed", 20, actor="auth")])
        assert "closed_with_reason" in kinds(p)


class TestDecisionLabels:
    """TSC decision labels are not tracked (owner decision 2026-12-04)."""

    def test_decision_label_by_human_is_nothing(self):
        p = pr(events=[event("labeled", 5, actor="tsc1", label="major-decision-approved")])
        assert kinds(p) == []

    def test_pending_needs_a_human_comment(self):
        lone = pr(events=[event("labeled", 5, actor="tsc1", label="major-decision-pending")])
        assert kinds(lone) == []
        explained = pr(events=[event("labeled", 5, actor="tsc1", label="major-decision-pending"),
                               event("comment", 6, actor="tsc1")])
        assert kinds(explained) == ["sent_to_tsc"]

    def test_pending_with_only_author_comment_does_not_count(self):
        p = pr(events=[event("labeled", 5, actor="tsc1", label="major-decision-pending"),
                       event("comment", 6, actor="auth")])
        assert kinds(p) == []

    @pytest.mark.parametrize("label", ("stalled", "major-decision-pending"))
    def test_label_by_bot_does_not_count(self, label):
        p = pr(events=[event("labeled", 5, actor="github-actions", label=label),
                       event("comment", 6, actor="tsc1")])
        assert not {"blocked_with_reason", "sent_to_tsc"} & set(kinds(p))


class TestWindowBoundaries:
    def test_start_inclusive_end_exclusive(self):
        assert kinds(pr(reviews=[review("rev", "COMMENTED", 0)])) == ["review_given"]
        assert kinds(pr(reviews=[review("rev", "COMMENTED", 240)])) == []
        assert kinds(pr(reviews=[review("rev", "COMMENTED", -1)])) == []

    def test_window_status(self):
        assert window_status(S - timedelta(seconds=1), S, E) == "before"
        assert window_status(S, S, E) == "during"
        assert window_status(E, S, E) == "after"


class TestFirstOutcomeWins:
    def test_one_count_per_pr_and_list_kept(self):
        p = pr(state="MERGED", merged_min=50,
               reviews=[review("rev", "COMMENTED", 10), review("rev2", "COMMENTED", 20)])
        outs = outcomes_in_window(p, S, E, P)
        assert [o["kind"] for o in outs] == ["review_given", "merged_after_review"]
        assert counted_outcome(outs)["kind"] == "review_given"


def test_labels_at_rebuilds_history():
    p = pr(labels=["major-decision-approved"],
           events=[event("unlabeled", 10, actor="t", label="major-decision-pending"),
                   event("labeled", 11, actor="t", label="major-decision-approved")])
    assert labels_at(p, ts(at(0))) == {"major-decision-pending"}
    assert labels_at(p, ts(at(30))) == {"major-decision-approved"}


# -- whose turn ------------------------------------------------------------

NOW = T0 + timedelta(minutes=120)


def turn(p, now=NOW, at_time=None):
    return classify_turn(p, now, P, at=at_time)


class TestTurns:
    def test_feedback_puts_pr_in_authors_court(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10)], last_commit_days=-3)
        assert turn(p)["turn"] == "author"
        assert turn(p)["reason"] == "feedback_given"

    def test_author_push_returns_to_reviewer(self):
        p = pr(reviews=[review("rev", "CHANGES_REQUESTED", 10)], last_commit_days=-3,
               events=[event("push", 30, actor="auth")])
        t = turn(p)
        assert t["turn"] == "reviewer" and t["reason"] == "rereview_after_author_response"
        assert t["since"] == at(30)

    def test_author_comment_returns_to_reviewer(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10)], last_commit_days=-3,
               events=[event("comment", 15, actor="auth")])
        assert turn(p)["reason"] == "rereview_after_author_response"

    def test_author_review_reply_returns_to_reviewer(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10), review("auth", "COMMENTED", 12)], last_commit_days=-3)
        assert turn(p)["turn"] == "reviewer"

    def test_bot_comment_is_not_an_author_response(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10)], last_commit_days=-3,
               events=[event("comment", 15, actor="coderabbitai")])
        assert turn(p)["turn"] == "author"

    def test_stale_author_court_becomes_needs_nudge(self):
        p = pr(reviews=[review("rev", "COMMENTED", days=-15)], last_commit_days=-20)
        t = turn(p)
        assert t["turn"] == "reviewer" and t["reason"] == "needs_nudge"

    def test_fourteen_days_exactly_is_not_stale(self):
        p = pr(reviews=[review("rev", "COMMENTED", minutes=120, days=-14)], last_commit_days=-20)
        assert turn(p)["turn"] == "author"

    def test_draft_and_tsc(self):
        assert turn(pr(draft=True))["turn"] == "none"
        assert turn(pr(labels=["major-decision-pending"]))["turn"] == "tsc"
        assert turn(pr(labels=["major-decision-deferred"]))["turn"] == "tsc"

    def test_merge_ready_needs_current_approval_and_decision(self):
        ok = pr(reviews=[review("rev", "APPROVED", 10)], last_commit_days=-1, review_decision="APPROVED")
        assert turn(ok)["turn"] == "merge_ready"
        stale = pr(reviews=[review("rev", "APPROVED", days=-2)], last_commit_days=-1, review_decision="APPROVED")
        assert turn(stale)["reason"] == "approval_stale_head"
        more = pr(reviews=[review("rev", "APPROVED", 10)], last_commit_days=-1)
        assert turn(more)["reason"] == "needs_more_approvals"

    def test_conflict_and_red_ci_are_authors_move(self):
        assert turn(pr(mergeable="CONFLICTING", last_commit_days=-1))["reason"] == "merge_conflict"
        assert turn(pr(ci="FAILURE", last_commit_days=-1))["reason"] == "ci_failing"

    def test_first_review(self):
        assert turn(pr(reviews=[review("coderabbitai", "COMMENTED", 5)]))["reason"] == "first_review"

    def test_historical_turn_uses_only_earlier_events(self):
        p = pr(reviews=[review("rev", "COMMENTED", 10)], last_commit_days=-3,
               events=[event("push", 30, actor="auth")])
        assert turn(p, at_time=ts(at(20)))["turn"] == "author"
        assert turn(p, at_time=ts(at(40)))["turn"] == "reviewer"


class TestNudges:
    def stale_pr(self, **kw):
        return pr(reviews=[review("rev", "COMMENTED", days=-20)] + kw.pop("reviews", []),
                  last_commit_days=-25, **kw)

    def test_plain_comment_on_needs_nudge_pr_is_nudged_not_counted(self):
        p = self.stale_pr(events=[event("comment", 30, actor="rev")])
        outs = outcomes_in_window(p, S, E, P)
        assert [o["kind"] for o in outs] == ["nudged"]
        assert "template" not in outs[0]   # a short comment on an inactive PR, not a template
        assert counted_outcome(outs) is None
        assert review_rounds(p, S, E, P) == []

    def test_empty_review_on_needs_nudge_pr_is_nudged(self):
        p = self.stale_pr(reviews=[review("rev", "COMMENTED", 30, substantive=False)])
        assert kinds(p) == ["nudged"]

    def test_real_review_on_needs_nudge_pr_is_feedback(self):
        p = self.stale_pr(reviews=[review("rev", "COMMENTED", 30, substantive=True)])
        outs = outcomes_in_window(p, S, E, P)
        assert counted_outcome(outs)["kind"] == "review_given"
        assert "nudged" not in [o["kind"] for o in outs]

    def test_comment_on_active_pr_is_not_a_nudge(self):
        p = pr(reviews=[review("rev", "COMMENTED", days=-2)], last_commit_days=-3,
               events=[event("comment", 30, actor="rev")])
        assert kinds(p) == []

    def test_closing_stale_pr_with_reason_counts(self):
        p = self.stale_pr(state="CLOSED", closed_min=31,
                          events=[event("comment", 30, actor="rev"), event("closed", 31, actor="rev")])
        assert counted_outcome(outcomes_in_window(p, S, E, P))["kind"] == "closed_with_reason"


class TestRounds:
    def test_overlapping_reviews_before_author_response_are_one_round(self):
        p = pr(reviews=[review("a", "COMMENTED", 10), review("b", "CHANGES_REQUESTED", 20),
                        review("c", "COMMENTED", 30)], last_commit_days=-3)
        rounds = review_rounds(p, S, E, P)
        assert len(rounds) == 1 and rounds[0]["points"] == 1.0

    def test_rounds_separated_by_author_responses_halve(self):
        p = pr(reviews=[review("a", "COMMENTED", 10), review("a", "COMMENTED", 40),
                        review("b", "COMMENTED", 70)],
               events=[event("push", 20, actor="auth"), event("comment", 50, actor="auth")],
               last_commit_days=-3)
        assert [r["points"] for r in review_rounds(p, S, E, P)] == [1.0, 0.5, 0.25]

    def test_merge_after_response_is_a_new_round(self):
        p = pr(state="MERGED", merged_min=60, reviews=[review("a", "COMMENTED", 10)],
               events=[event("push", 20, actor="auth")], last_commit_days=-3)
        assert [r["points"] for r in review_rounds(p, S, E, P)] == [1.0, 0.5]

    def test_cap_two_points_per_pr(self):
        revs, evs = [], []
        for i in range(12):
            revs.append(review("a", "COMMENTED", 10 + i * 10))
            evs.append(event("push", 15 + i * 10, actor="auth"))
        p = pr(reviews=revs, events=evs, last_commit_days=-3)
        rounds = review_rounds(p, S, E, P)
        assert len(rounds) == 12
        assert sum(r["points"] for r in rounds) <= 2.0
        assert abs(sum(r["points"] for r in rounds) - (2.0 - 2.0 ** -11)) < 1e-9

    def test_rereview_after_author_response_only(self):
        p = pr(reviews=[review("a", "COMMENTED", 10), review("a", "COMMENTED", 40)], last_commit_days=-3)
        assert len(review_rounds(p, S, E, P)) == 1
