from datetime import timedelta

import pytest
from helpers import T0

from pr_prison.levels import (
    VICTORIES,
    level_for,
    merge_scored,
    sample_points,
    scored_list,
    threshold,
    update_levels,
    update_victories,
    victory_checks,
)
from pr_prison.rules import iso, ts

ROOM = {"first_step": 10, "ratio": 1.5}


def m(minutes):
    return T0 + timedelta(minutes=minutes)


def scored(n, points=1.0):
    return [(m(i), points) for i in range(n)]


class TestThresholds:
    def test_geometric_sum(self):
        assert [threshold(n, 10, 1.5) for n in range(5)] == [0.0, 10.0, 25.0, 47.5, 81.25]
        assert threshold(2, 30, 1.5) == 75.0

    def test_ratio_one_is_linear(self):
        assert [threshold(n, 4, 1) for n in range(4)] == [0.0, 4.0, 8.0, 12.0]

    def test_level_for(self):
        assert level_for(0, 10, 1.5) == 0
        assert level_for(9.99, 10, 1.5) == 0
        assert level_for(10, 10, 1.5) == 1
        assert level_for(81.25, 10, 1.5) == 4

    def test_unbounded(self):
        assert level_for(threshold(40, 10, 1.5), 10, 1.5) == 40


class TestUpdateLevels:
    def test_fields(self):
        _, s = update_levels(ROOM, scored(30), {}, m(100))
        assert s == {
            "level": 2, "points": 30.0, "points_floor": 30, "prev_threshold": 25.0, "next_threshold": 47.5,
            "points_in_level": 5.0, "level_size": 22.5,
            "reached": [{"level": 1, "at": iso(m(9)), "threshold": 10.0},
                        {"level": 2, "at": iso(m(24)), "threshold": 25.0}],
        }

    def test_zero(self):
        _, s = update_levels(ROOM, [], {}, m(0))
        assert s["level"] == 0 and s["prev_threshold"] == 0 and s["next_threshold"] == 10
        assert s["level_size"] == 10 and s["points_in_level"] == 0 and s["reached"] == []

    def test_half_points_and_floor(self):
        _, s = update_levels(ROOM, scored(21, 0.5), {}, m(100))
        assert s["points"] == 10.5 and s["points_floor"] == 10 and s["level"] == 1

    def test_one_round_can_cross_several_levels(self):
        reached, s = update_levels({"first_step": 1, "ratio": 1}, [(m(5), 3.0)], {}, m(9))
        assert s["level"] == 3 and set(reached) == {"1", "2", "3"}

    def test_monotonic_when_points_drop(self):
        reached, s = update_levels(ROOM, scored(26), {}, m(100))
        assert s["level"] == 2
        reached2, s2 = update_levels(ROOM, scored(5), reached, m(101))
        assert s2["level"] == 2 and s2["points"] == 5.0 and s2["points_in_level"] == 0
        assert reached2 == reached

    def test_reached_threshold_matches_the_level_rule(self):
        spec = {"first_step": 30, "ratio": 1.5}
        _, s = update_levels(spec, scored(150), {}, m(200))
        assert [(r["level"], r["threshold"]) for r in s["reached"]] == [(1, 30.0), (2, 75.0), (3, 142.5)]
        assert s["reached"][-1]["threshold"] == s["prev_threshold"]

    def test_level_time_is_capped_at_now(self):
        reached, _ = update_levels(ROOM, [(m(50), 10.0)], {}, m(40))
        assert reached["1"] == iso(m(40))

    def test_no_pace_field(self):
        _, s = update_levels(ROOM, scored(5), {}, m(10))
        assert not any("rate" in k or "pace" in k or "per_" in k for k in s)


class TestMergeScored:
    def test_keeps_higher_earlier_rounds(self):
        old = {"1": [{"at": iso(m(1)), "points": 1.0}, {"at": iso(m(5)), "points": 0.5}]}
        new = merge_scored(old, {"1": [{"at": iso(m(1)), "points": 1.0}]})
        assert new == old

    def test_takes_fresh_when_not_lower(self):
        fresh = {"1": [{"at": iso(m(1)), "points": 1.0}, {"at": iso(m(9)), "points": 0.5}],
                 "2": [{"at": iso(m(3)), "points": 1.0}]}
        new = merge_scored({"1": [{"at": iso(m(1)), "points": 1.0}]}, fresh)
        assert new == fresh

    def test_pr_missing_from_fresh_is_kept(self):
        old = {"7": [{"at": iso(m(1)), "points": 1.0}]}
        assert merge_scored(old, {}) == old
        assert scored_list(old) == [(m(1), 1.0)]


class TestPointsSeries:
    def test_nothing_before_start(self):
        assert sample_points([], m(-1), m(0), m(240), 0, 60) == []

    def test_seed_then_one_sample_per_bucket(self):
        s = sample_points([], m(0.5), m(0), m(240), 1.0, 60)
        assert s == [{"t": iso(m(0)), "points": 0.0}, {"t": iso(m(0.5)), "points": 1.0}]
        s = sample_points(s, m(0.75), m(0), m(240), 2.0, 60)  # same bucket: replaced
        assert len(s) == 2 and s[-1]["points"] == 2.0
        s = sample_points(s, m(1.5), m(0), m(240), 2.5, 60)  # next bucket: appended
        assert [p["points"] for p in s] == [0.0, 2.0, 2.5]

    def test_seed_is_never_replaced(self):
        s = sample_points([], m(0), m(0), m(240), 0.0, 60)
        assert s == [{"t": iso(m(0)), "points": 0.0}]
        s = sample_points(s, m(0.2), m(0), m(240), 1.0, 60)
        assert len(s) == 2

    def test_closes_at_end(self):
        s = sample_points([], m(10), m(0), m(240), 3.0, 60)
        s = sample_points(s, m(300), m(0), m(240), 4.0, 60)
        assert ts(s[-1]["t"]) == m(240) and s[-1]["points"] == 4.0
        assert sample_points(s, m(400), m(0), m(240), 9.0, 60) == s

    def test_same_time_is_ignored(self):
        s = sample_points([], m(10), m(0), m(240), 3.0, 60)
        assert sample_points(s, m(10), m(0), m(240), 5.0, 60) == s

    def test_bounded(self):
        s = []
        for i in range(0, 240 * 4):
            s = sample_points(s, m(i / 4), m(0), m(240), float(i), 60)
        assert len(s) <= 241 + 1


def turns(**kw):
    return {int(k[1:]): {"turn": v} for k, v in kw.items()}


def open_prs(**ages):
    return {int(k[1:]): {"created_at": iso(m(0) - timedelta(days=d))} for k, d in ages.items()}


class TestVictories:
    def test_checks(self):
        prs = open_prs(p1=10, p2=400, p3=5)
        c = victory_checks(m(0), prs, {1: "a"}, turns(p1="author", p2="reviewer", p3="none"))
        assert c == {"room_clear": True, "inbox_zero": False, "year_old_cleared": False}
        c = victory_checks(m(0), prs, {2: "a"}, turns(p1="reviewer", p2="author", p3="tsc"))
        assert c == {"room_clear": True, "inbox_zero": False, "year_old_cleared": True}

    def test_room_clear_needs_an_assigned_pr(self):
        assert not victory_checks(m(0), {}, {}, {})["room_clear"]
        assert victory_checks(m(0), {}, {9: "a"}, {})["room_clear"]  # assigned PR closed

    def test_reached_only_during_its_window_and_monotonic(self):
        checks = {"room_clear": True, "inbox_zero": True, "year_old_cleared": False}
        reached, out = update_victories({}, m(0), {"room": "before", "global": "during"}, checks)
        assert reached == {"inbox_zero": iso(m(0))}
        assert [v["id"] for v in out] == [v[0] for v in VICTORIES]
        assert {v["id"]: v["reached_at"] for v in out}["room_clear"] is None
        reached, out = update_victories(reached, m(5), {"room": "during", "global": "during"},
                                        {"room_clear": True, "inbox_zero": False})
        assert reached == {"inbox_zero": iso(m(0)), "room_clear": iso(m(5))}
        assert all(v["window"] in ("room", "global") and v["title"] for v in out)


@pytest.mark.parametrize("n", [1, 5, 12])
def test_thresholds_increase(n):
    assert threshold(n + 1, 10, 1.5) - threshold(n, 10, 1.5) > threshold(n, 10, 1.5) - threshold(n - 1, 10, 1.5)
