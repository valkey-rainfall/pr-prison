from datetime import timedelta

from helpers import T0

from pr_prison.ci import build_ci
from pr_prison.rules import (
    ci_status,
    commit_summary,
    plan_commit_ranges,
    sample_courts,
    sample_series,
    ts,
    update_levels,
)

TH = [15, 35, 60, 90, 125]


def m(minutes):
    return T0 + timedelta(minutes=minutes)


def scored(n, points=1.0):
    return [(m(i), points) for i in range(n)]


class TestLevels:
    def test_threshold_math(self):
        _, s = update_levels(TH, scored(40), {}, m(100))
        assert s["level"] == 2 and s["points"] == 40.0 and s["points_floor"] == 40
        assert s["previous_threshold"] == 35 and s["next_threshold"] == 60
        assert [r["threshold"] for r in s["reached"]] == [15, 35]

    def test_level_time_is_when_running_total_crossed(self):
        reached, s = update_levels(TH, scored(20), {}, m(500))
        assert reached["15"] == m(14).isoformat().replace("+00:00", "Z")

    def test_half_points_and_floor(self):
        _, s = update_levels(TH, scored(31, 0.5), {}, m(100))
        assert s["points"] == 15.5 and s["points_floor"] == 15 and s["level"] == 1

    def test_zero(self):
        _, s = update_levels(TH, [], {}, m(0))
        assert s["level"] == 0 and s["previous_threshold"] == 0 and s["next_threshold"] == 15

    def test_all_reached(self):
        _, s = update_levels(TH, scored(130), {}, m(200))
        assert s["level"] == 5 and s["next_threshold"] is None

    def test_monotonic_when_points_drop(self):
        reached, s = update_levels(TH, scored(36), {}, m(100))
        assert s["level"] == 2
        reached2, s2 = update_levels(TH, scored(10), reached, m(101))
        assert s2["level"] == 2 and s2["points"] == 10.0
        assert reached2 == reached

    def test_no_pace_field(self):
        _, s = update_levels(TH, scored(5), {}, m(10))
        assert not any("rate" in k or "pace" in k or "per_" in k for k in s)


class TestSampleSeries:
    def test_nothing_before_start(self):
        assert sample_series([], m(-1), m(0), m(240), {"v": 1}, 60) == []

    def test_seed_at_start_then_samples(self):
        s = sample_series([], m(5), m(0), m(240), {"v": 3}, 60, start_values={"v": 0})
        assert [p["v"] for p in s] == [0, 3]
        assert ts(s[0]["t"]) == m(0)

    def test_min_interval_skips_unchanged(self):
        s = sample_series([], m(1), m(0), m(240), {"v": 1}, 60)
        s = sample_series(s, m(1.5), m(0), m(240), {"v": 1}, 60)
        assert len(s) == 1
        s = sample_series(s, m(1.5), m(0), m(240), {"v": 2}, 60)  # changed -> kept
        assert len(s) == 2
        s = sample_series(s, m(3), m(0), m(240), {"v": 2}, 60)
        assert len(s) == 3

    def test_closes_at_end(self):
        s = sample_series([], m(100), m(0), m(240), {"v": 1}, 60)
        s = sample_series(s, m(300), m(0), m(240), {"v": 1}, 60)
        assert ts(s[-1]["t"]) == m(240)
        s2 = sample_series(s, m(400), m(0), m(240), {"v": 9}, 60)
        assert s2 == s

    def test_restart_keeps_series(self):
        s = sample_series([], m(1), m(0), m(240), {"v": 1}, 60)
        assert sample_series(list(s), m(1), m(0), m(240), {"v": 1}, 60) == s


def turns(**by_number):
    return {int(n[1:]): {"turn": t, "reason": "", "since": None} for n, t in by_number.items()}


class TestCourtSeries:
    def test_counts_and_author_response_transitions(self):
        t1 = turns(p1="reviewer", p2="reviewer", p3="author", p4="tsc", p5="none")
        st = sample_courts(None, m(1), m(0), m(240), [1, 2, 3, 4, 5], t1, 60)
        first = st["series"][-1]
        assert first["reviewer"] == 2 and first["author"] == 1 and first["tsc"] == 1 and first["draft"] == 1
        assert first["to_author"] == 0 and first["to_reviewer"] == 0
        # feedback on 1 (-> author), author of 3 responds (-> reviewer)
        t2 = turns(p1="author", p2="reviewer", p3="reviewer", p4="tsc", p5="none")
        st = sample_courts(st, m(3), m(0), m(240), [1, 2, 3, 4, 5], t2, 60)
        s = st["series"][-1]
        assert s["reviewer"] == 2 and s["author"] == 1
        assert s["to_author"] == 1 and s["to_reviewer"] == 1

    def test_reviewer_count_can_rise(self):
        t1 = turns(p1="author", p2="author")
        st = sample_courts(None, m(1), m(0), m(240), [1, 2], t1, 60)
        t2 = turns(p1="reviewer", p2="reviewer")
        st = sample_courts(st, m(3), m(0), m(240), [1, 2], t2, 60)
        assert [p["reviewer"] for p in st["series"]] == [0, 2]
        assert st["series"][-1]["to_reviewer"] == 2

    def test_transitions_measured_from_last_recorded_sample(self):
        t1 = turns(p1="reviewer")
        st = sample_courts(None, m(1), m(0), m(240), [1], t1, 600)
        t2 = turns(p1="author")
        st = sample_courts(st, m(2), m(0), m(240), [1], t2, 600)  # changed -> recorded
        assert st["series"][-1]["to_author"] == 1
        st = sample_courts(st, m(3), m(0), m(240), [1], t2, 600)  # unchanged, too soon
        assert len(st["series"]) == 2

    def test_closed_pr_is_not_a_move(self):
        st = sample_courts(None, m(1), m(0), m(240), [1, 2], turns(p1="reviewer", p2="author"), 60)
        st = sample_courts(st, m(3), m(0), m(240), [2], turns(p2="author"), 60)
        assert st["series"][-1]["to_author"] == 0 and st["series"][-1]["reviewer"] == 0


def run(i, conclusion, status="completed", minute=0):
    return {"id": i, "status": status, "conclusion": conclusion if status == "completed" else "",
            "started_at": m(minute).isoformat(), "finished_at": m(minute + 20).isoformat() if status == "completed" else None,
            "head_sha": f"sha{i}", "html_url": f"https://example.invalid/run/{i}"}


class TestCommitRanges:
    def test_each_run_covers_commits_since_previous_run(self):
        plan = plan_commit_ranges([run(1, "success"), run(2, "success"), run(3, "failure")])
        assert [(r["id"], base) for r, base, _ in plan] == [(1, None), (2, "sha1"), (3, "sha2")]

    def test_cancelled_runs_are_absorbed_by_next_run(self):
        plan = plan_commit_ranges([run(1, "success"), run(2, "cancelled"), run(3, "cancelled"),
                                   run(4, "success")])
        by_id = {r["id"]: (base, sup) for r, base, sup in plan}
        assert by_id[2] == (None, []) and by_id[3] == (None, [])
        assert by_id[4] == ("sha1", [2, 3])

    def test_in_progress_run_after_completed(self):
        plan = plan_commit_ranges([run(1, "success"), run(2, None, status="in_progress")])
        assert plan[-1][1] == "sha1"

    def test_build_ci_compares_each_run_once(self):
        calls = []

        def compare(base, head):
            calls.append((base, head))
            return {"commits": [commit_summary("a" * 40, "Fix thing (#1234)\n\nbody"),
                                commit_summary("b" * 40, "Other")], "total_commits": 2, "truncated": False}

        runs = [run(4, "success", minute=30), run(3, "cancelled", minute=20), run(2, "success", minute=10),
                run(1, "success", minute=0)]
        cache = {}
        ci = build_ci(runs, compare, cache, keep=10, room_start=m(0), global_start=m(0))
        assert sorted(calls) == [("sha1", "sha2"), ("sha2", "sha4")]
        top = ci["runs"][0]
        assert top["id"] == 4 and top["absorbed_runs"] == [3] and top["covers_multiple_commits"]
        assert top["commits"][0] == {"sha": "aaaaaaaaaa", "title": "Fix thing (#1234)", "pr": 1234}
        assert top["commits"][1]["pr"] is None
        assert [r["id"] for r in ci["runs"]] == [4, 3, 2, 1]
        assert ci["runs"][-1]["range_known"] is False
        build_ci(runs, compare, cache, keep=10, room_start=m(0), global_start=m(0))
        assert len(calls) == 2  # cached

    def test_keep_limits_completed_runs_but_shows_in_progress(self):
        runs = [run(5, None, status="in_progress")] + [run(i, "success") for i in range(4, 0, -1)]
        ci = build_ci(runs, lambda b, h: {"commits": [], "total_commits": 1}, {}, keep=2,
                      room_start=m(0), global_start=m(0))
        assert [r["id"] for r in ci["runs"]] == [5, 4, 3]


class TestCiStatus:
    def test_passing(self):
        assert ci_status([run(2, "success"), run(1, "failure")], m(0), m(0))["state"] == "passing"

    def test_failure_streak_start_ignores_cancelled(self):
        runs = [run(4, "failure", minute=60), run(3, "cancelled", minute=40), run(2, "failure", minute=30),
                run(1, "success", minute=0)]
        st = ci_status(runs, room_start=m(45), global_start=m(-100))
        assert st["state"] == "failing" and st["failure_began_exact"]
        assert ts(st["failure_began_at"]) == m(50)
        assert st["failure_after_room_start"] is True and st["failure_after_global_start"] is True
        st = ci_status(runs, room_start=m(55), global_start=m(-100))
        assert st["failure_after_room_start"] is False

    def test_streak_past_known_runs_is_not_exact(self):
        st = ci_status([run(2, "failure"), run(1, "failure")], m(-100), m(-100))
        assert st["failure_began_exact"] is False and st["failure_after_room_start"] is False


def test_global_court_series_samples_by_interval_only():
    st = sample_courts(None, m(1), m(0), m(240), [1], turns(p1="reviewer"), 900, on_change=False)
    st = sample_courts(st, m(2), m(0), m(240), [1], turns(p1="author"), 900, on_change=False)
    assert len(st["series"]) == 1
    st = sample_courts(st, m(17), m(0), m(240), [1], turns(p1="author"), 900, on_change=False)
    assert len(st["series"]) == 2 and st["series"][-1]["to_author"] == 1
