from datetime import timedelta

import pytest
from helpers import T0, event, pr, review

from pr_prison.bounty import (
    ReviewIndex,
    bounty_for,
    court_entry,
    neglect_start,
    effective_lines,
    effort,
    measure_k,
    pr_files,
    qualifying_review_times,
)
from pr_prison.rulebook import VALKEY_EFFORT, build_rules
from pr_prison.rules import classify_turn

NONE = {"ignore": [], "half": [], "core": []}
RULES = build_rules({"bots": ["coderabbitai"]})


def m(minutes=0, days=0):
    return T0 + timedelta(minutes=minutes, days=days)


class TestEffort:
    def test_formula_and_clamp(self):
        assert effort(pr(size=10), NONE, 0.2) == 0.0           # log10(10) = 1
        assert effort(pr(size=100), NONE, 0.2) == pytest.approx(0.5)
        assert effort(pr(size=1000), NONE, 0.2) == pytest.approx(1.0)
        assert effort(pr(size=10 ** 6), NONE, 0.2) == 1.0
        assert effort(pr(size=0), NONE, 0.2) == 0.0
        assert effort(pr(size=3), NONE, 0.2) == 0.0             # below 10 lines

    def test_valkey_exclusions_half_and_core(self):
        files = [["README.md", 500], ["deps/lua/x.c", 900], ["src/commands.def", 300],
                 ["tests/unit/a.tcl", 100], ["src/unit/t.c", 60], ["src/t_set.c", 20]]
        assert effective_lines([tuple(f) for f in files], VALKEY_EFFORT) == (100.0, False)
        p = dict(pr(size=1880), files=files, files_complete=True)
        assert effort(p, VALKEY_EFFORT, 0.2) == pytest.approx(0.5)
        core = dict(p, files=files + [["src/cluster_legacy.c", 0]])
        assert effort(core, VALKEY_EFFORT, 0.2) == pytest.approx(0.7)
        assert effort(dict(p, files=[["src/server.c", 5000]]), VALKEY_EFFORT, 0.2) == 1.0  # clamp after bonus

    def test_doc_repos_count_markdown(self):
        p = dict(pr(size=1000), files=[["content/blog/x.md", 1000]])
        assert effort(p, NONE, 0.2) == pytest.approx(1.0)
        assert effort(p, VALKEY_EFFORT, 0.2) == 0.0

    def test_file_list_fallbacks(self):
        assert pr_files(pr(size=50)) == [("", 50)]                   # not looked up yet
        partial = dict(pr(size=120), files=[["a.c", 100]], files_complete=False)
        assert pr_files(partial) == [("a.c", 100), ("", 20)]          # more than 100 files
        assert pr_files(dict(partial, files_complete=True)) == [("a.c", 100)]


class TestReviewIndex:
    IDX = ReviewIndex({"1": [m(10)], "2": [m(20), m(40)], "3": [m(5)], "4": [], "o/d#5": ["2026-12-11T19:30:00Z"]})

    def test_passed_over_live_excludes_the_pr_itself(self):
        assert self.IDX.passed_over("9", m(0)) == 4
        assert self.IDX.passed_over("2", m(0)) == 3
        assert self.IDX.passed_over("9", m(15)) == 2

    def test_passed_over_until_a_time(self):
        assert self.IDX.passed_over("9", m(0), m(25)) == 3   # 1, 2 (m20), 3
        assert self.IDX.passed_over("1", m(0), m(25)) == 2
        assert self.IDX.passed_over("9", m(21), m(35)) == 1  # only o/d#5 at m30

    def test_measure_k(self):
        idx = ReviewIndex({str(n): [m(days=-n)] for n in range(1, 101)})   # one PR per day back
        assert measure_k(idx, m(), weeks=8) == (55, 28)
        assert measure_k(ReviewIndex({}), m()) == (0, 1)

    def test_qualifying_reviews(self):
        p = pr(author="auth", reviews=[review("rev", "COMMENTED", 1), review("auth", "COMMENTED", 2),
                                       review("coderabbitai", "COMMENTED", 3, user_type="Bot"),
                                       review("rev2", "PENDING", 4), review("rev3", "DISMISSED", 5)])
        assert qualifying_review_times(p, {"coderabbitai"}) == [m(1), m(5)]


class TestCourtEntryAndBounty:
    def test_court_entry(self):
        assert court_entry(pr(created_days=-30), RULES.policy) == m(days=-30)
        fed = pr(reviews=[review("rev", "CHANGES_REQUESTED", days=-10)],
                 events=[event("push", days=-5, actor="auth"), event("push", days=-2, actor="auth")])
        assert court_entry(fed, RULES.policy) == m(days=-2)          # last response after feedback
        waiting = pr(reviews=[review("rev", "CHANGES_REQUESTED", days=-1)])
        assert court_entry(waiting, RULES.policy) is None
        assert court_entry(fed, RULES.policy, at=m(days=-6)) is None

    def test_multiplier_in_reviewer_court(self):
        p = pr(created_days=-30, size=1000)
        idx = ReviewIndex({str(n): [m(days=-1)] for n in range(2, 800)})
        turn = classify_turn(p, m(), RULES.policy)
        assert turn["turn"] == "reviewer"
        b = bounty_for(p, "1", "o/x", turn, RULES, idx)
        assert b == {"bounty": 4.0, "effort": 1.0, "neglect": 2.0}   # neglect capped at 2
        small = ReviewIndex({str(n): [m(days=-1)] for n in range(2, 178)})  # 176 others
        assert bounty_for(p, "1", "o/x", turn, RULES, small) == {"bounty": 2.5, "effort": 1.0, "neglect": 0.5}

    def test_multiplier_at_a_past_time(self):
        p = pr(created_days=-30, size=1000)
        idx = ReviewIndex({"2": [m(days=-20)], "3": [m(days=-1)]})
        turn = classify_turn(p, None, RULES.policy, at=m(days=-10))
        b = bounty_for(p, "1", "o/x", turn, RULES, idx, at=m(days=-10))
        assert b["neglect"] == pytest.approx(round(1 / 352, 4))

    def test_no_bounty_outside_the_reviewer_court(self):
        idx = ReviewIndex({"2": [m(days=-1)]})
        author = pr(reviews=[review("rev", "CHANGES_REQUESTED", days=-1)], size=1000)
        assert bounty_for(author, "1", "o/x", classify_turn(author, m(), RULES.policy), RULES, idx)["bounty"] == 1.0
        stale = pr(reviews=[review("rev", "CHANGES_REQUESTED", days=-20)], size=1000)
        turn = classify_turn(stale, m(), RULES.policy)
        assert turn["reason"] == "needs_nudge"
        assert bounty_for(stale, "1", "o/x", turn, RULES, idx) == {"bounty": 1.0, "effort": 0.0, "neglect": 0.0}

    def test_disabled(self):
        off = build_rules({"bounty": {"enabled": False}})
        p = pr(size=1000)
        assert bounty_for(p, "1", "o/x", classify_turn(p, m(), off.policy), off, ReviewIndex({}))["bounty"] == 1.0

    def test_recent_non_moving_review_restarts_the_neglect_clock(self):
        # An approval keeps the PR in the reviewer's court, but it got attention: neglect counts from it.
        p = pr(size=1000, created_days=-30, reviews=[review("rev", "APPROVED", days=-3)])
        turn = classify_turn(p, m(), RULES.policy)
        assert (turn["turn"], turn["reason"]) == ("reviewer", "needs_more_approvals")
        assert neglect_start(p, RULES.policy) == m(days=-3)
        idx = ReviewIndex({"2": [m(days=-20)], "3": [m(days=-10)], "4": [m(days=-1)]})
        b = bounty_for(p, "1", "o/x", turn, RULES, idx)
        assert b["neglect"] == pytest.approx(round(1 / 352, 4))      # only PR 4 is after the approval
        assert neglect_start(p, RULES.policy, at=m(days=-4)) == m(days=-30)   # before the approval: creation

    def test_neglect_start_after_an_author_response_and_a_later_comment_review(self):
        p = pr(reviews=[review("rev", "CHANGES_REQUESTED", days=-10), review("rev2", "APPROVED", days=-1)],
               events=[event("push", days=-5, actor="auth")])
        assert neglect_start(p, RULES.policy) == m(days=-1)
        assert neglect_start(pr(reviews=[review("rev", "CHANGES_REQUESTED", days=-1)]), RULES.policy) is None

    def test_reviewer_court_by_response_with_no_reviews_since(self):
        p = pr(size=1000, reviews=[review("rev", "CHANGES_REQUESTED", days=-10)],
               events=[event("push", days=-5, actor="auth")])
        idx = ReviewIndex({"2": [m(days=-6)], "3": [m(days=-4)]})
        b = bounty_for(p, "1", "o/x", classify_turn(p, m(), RULES.policy), RULES, idx)
        assert b["neglect"] == pytest.approx(round(1 / 352, 4))      # only PR 3 is after the response
