"""Rule versions are not retroactive; scored entries are locked."""

from datetime import timedelta

import pytest
from helpers import T0, event, pr, review, window

from pr_prison.bounty import ReviewIndex
from pr_prison.levels import update_levels
from pr_prison.rulebook import RuleBook, rules_hash
from pr_prison.rules import iso
from pr_prison.scoring import fresh_entries, score_pr, scored_list

START, END = window()


def m(minutes):
    return T0 + timedelta(minutes=minutes)


def book(*versions):
    """A RuleBook with versions [(effective minute, raw rules)]."""
    store = {"versions": [{"version": i + 1, "effective_at": iso(m(t)), "hash": rules_hash(raw), "changed": [],
                           "raw": dict(raw, bots=["coderabbitai"])}
                          for i, (t, raw) in enumerate(versions)]}
    return RuleBook({}, None, store, T0)


def two_rounds():
    """Feedback at m10, author push at m20, feedback again at m30."""
    return pr(size=10, reviews=[review("rev", "CHANGES_REQUESTED", 10), review("rev", "CHANGES_REQUESTED", 30)],
              events=[event("push", 20, actor="auth")])


V1 = {}
V2 = {"points": {"first_round": 3, "round_ratio": 1, "per_pr_cap": 10}}


class TestVersions:
    def test_event_uses_the_version_in_force_at_its_time(self):
        b = book((0, V1), (25, V2))
        got = [(e["at"], v, e["points"]) for e, v in fresh_entries(two_rounds(), START, END, b)]
        # the m10 round is round 1 under v1; under v2 the m30 round is round 2 worth 3 * 1**1
        assert got == [(m(10), 1, 1.0), (m(30), 2, 3.0)]

    def test_score_stays_after_a_rule_change(self):
        p = pr(size=10, reviews=[review("rev", "CHANGES_REQUESTED", 10)])
        locked = score_pr(p, "1", "o/x", START, END, book((0, V1)), None, None)
        assert [(e["points"], e["version"]) for e in locked] == [(1.0, 1)]
        again = score_pr(p, "1", "o/x", START, END, book((0, V1), (5, V2)), locked, None)
        assert again == locked   # an event already scored never changes

    def test_event_before_the_change_first_seen_after_it_uses_the_old_version(self):
        p = pr(size=10, reviews=[review("rev", "CHANGES_REQUESTED", 10)])
        got = score_pr(p, "1", "o/x", START, END, book((0, V1), (15, V2)), None, None)
        assert [(e["points"], e["version"]) for e in got] == [(1.0, 1)]

    def test_new_events_use_new_rules(self):
        b = book((0, V1), (25, V2))
        first = score_pr(pr(size=10, reviews=[review("rev", "CHANGES_REQUESTED", 10)]), "1", "o/x",
                         START, END, b, None, None)
        got = score_pr(two_rounds(), "1", "o/x", START, END, b, first, None)
        assert [(e["at"], e["points"], e["version"], e["round"]) for e in got] == [
            (iso(m(10)), 1.0, 1, 1), (iso(m(30)), 3.0, 2, 2)]

    def test_cap_counts_locked_entries(self):
        b = book((0, {"points": {"per_pr_cap": 1.2}}))
        got = score_pr(two_rounds(), "1", "o/x", START, END, b, None, None)
        assert [e["base"] for e in got] == [1.0, 0.2]

    def test_late_event_with_an_earlier_time_gets_what_is_left(self):
        b = book((0, V1))
        locked = [{"at": iso(m(50)), "event": "review_given", "kind": "round", "round": 1, "weight": 1.0,
                   "base": 1.5, "bounty": 1.0, "effort": 0.0, "neglect": 0.0, "points": 1.5, "version": 1}]
        p = pr(size=10, reviews=[review("rev", "CHANGES_REQUESTED", 10)])
        got = score_pr(p, "1", "o/x", START, END, b, locked, None)
        assert [(e["at"], e["base"]) for e in got] == [(iso(m(10)), 0.5), (iso(m(50)), 1.5)]


class TestBountyIsLocked:
    def big(self):
        return pr(size=1000, created_days=-30, reviews=[review("rev", "CHANGES_REQUESTED", 10)])

    def test_bounty_at_event_time_never_recomputed(self):
        b = book((0, {"bounty": {"k": 10}}))
        early = ReviewIndex({"2": [m(-100)]})
        got = score_pr(self.big(), "1", "o/x", START, END, b, None, early)
        assert (got[0]["bounty"], got[0]["effort"], got[0]["neglect"], got[0]["points"]) == (2.1, 1.0, 0.1, 2.1)
        later = ReviewIndex({str(n): [m(-100)] for n in range(2, 50)})
        assert score_pr(self.big(), "1", "o/x", START, END, b, got, later) == got

    def test_decisions_are_not_multiplied(self):
        p = dict(self.big(), reviews=[], events=[event("labeled", 10, actor="core", label="major-decision-approved")])
        got = score_pr(p, "1", "o/x", START, END, book((0, V1)), None, ReviewIndex({"2": [m(-100)]}))
        assert [(e["kind"], e["bounty"], e["points"]) for e in got] == [("decision", 1.0, 1.0)]

    def test_no_bounty_for_a_pr_in_the_authors_court(self):
        p = pr(size=1000, reviews=[review("rev", "CHANGES_REQUESTED", 5), review("rev2", "CHANGES_REQUESTED", 10)])
        got = score_pr(p, "1", "o/x", START, END, book((0, V1)), None, ReviewIndex({"2": [m(-100)]}))
        # the m5 review opens the round (PR was in the reviewer's court); m10 continues it
        assert [(e["at"], e["bounty"]) for e in got] == [(iso(m(5)), pytest.approx(2.0028))]


class TestLevelsAfterAChange:
    def test_reached_levels_stay_and_new_levels_use_the_new_rule(self):
        old, new = {"first_step": 10, "ratio": 1.5}, {"first_step": 20, "ratio": 1}

        def spec_at(t):
            return old if t < m(50) else new

        scored = [(m(i), 1.0) for i in range(30)]                     # 30 points by m29: levels 1, 2
        reached, s = update_levels(spec_at, scored, {}, m(40))
        assert s["level"] == 2 and s["next_threshold"] == 47.5
        reached, s = update_levels(spec_at, scored + [(m(60), 15.0)], reached, m(61))
        assert [(r["level"], r["threshold"]) for r in s["reached"]] == [(1, 10.0), (2, 25.0), (3, 45.0)]
        assert s["next_threshold"] == 65.0 and s["level_size"] == 20.0

    def test_level_rule_change_after_reaching_does_not_move_thresholds(self):
        reached, _ = update_levels({"first_step": 10, "ratio": 1.5}, [(m(1), 12.0)], {}, m(2))
        _, s = update_levels({"first_step": 100, "ratio": 2}, [(m(1), 12.0)], reached, m(3))
        assert s["level"] == 1 and s["prev_threshold"] == 10.0 and s["next_threshold"] == 210.0  # 10 + step 2 (100 * 2)


def test_scored_list():
    assert scored_list({"1": [{"at": iso(m(1)), "points": 2.0}]}) == [(m(1), 2.0)]
