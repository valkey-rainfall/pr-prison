from pr_prison.sessions import (
    combine_history,
    load_history,
    make_session_log,
    next_session_number,
    write_session_log,
)


def log(session, freed_m=4, freed_c=1, diff=1000, comments=10, final=100):
    return {"session": session, "repo": "x/y", "start": "", "end": f"2026-07-0{session}T20:00:00+00:00",
            "baseline_open": final + freed_m + freed_c, "final_open": final,
            "freed_merged": freed_m, "freed_closed": freed_c, "freed_events": [],
            "diff_cleared": diff, "comments": comments, "crew": {}}


def test_empty_history(tmp_path):
    h = load_history(tmp_path / "nope")
    assert h == {"sessions": 0, "total_freed": 0, "total_diff_cleared": 0,
                 "total_comments": 0, "burndown": []}
    assert next_session_number(tmp_path / "nope") == 1


def test_aggregation_and_numbering(tmp_path):
    write_session_log(log(1), tmp_path)
    write_session_log(log(2, freed_m=5, diff=2000, final=95), tmp_path)
    h = load_history(tmp_path)
    assert h["sessions"] == 2
    assert h["total_freed"] == 11
    assert h["total_diff_cleared"] == 3000
    assert [b["open_count"] for b in h["burndown"]] == [100, 95]
    assert next_session_number(tmp_path) == 3


def test_corrupt_log_skipped(tmp_path):
    write_session_log(log(1), tmp_path)
    (tmp_path / "session-2.json").write_text("{not json")
    h = load_history(tmp_path)
    assert h["sessions"] == 1  # corrupt file ignored, no exception


def test_combine_history_includes_live_session():
    past = {"sessions": 2, "total_freed": 11, "total_diff_cleared": 3000,
            "total_comments": 20, "burndown": [{"session": 1, "end": "", "open_count": 100}]}
    state = {"generated_at": "now", "freed": {"merged": 2, "closed": 1},
             "diff_cleared": 500, "comments": {"count": 7},
             "backlog": {"open_count": 92}}
    h = combine_history(past, state)
    assert h["sessions"] == 3
    assert h["total_freed"] == 14
    assert h["total_diff_cleared"] == 3500
    assert h["total_comments"] == 27
    assert h["burndown"][-1] == {"session": 3, "end": "now", "open_count": 92}


def test_session_log_round_trip(tmp_path):
    state = {"repo": "x/y", "generated_at": "end-time",
             "session": {"start": "start-time"},
             "backlog": {"open_count": 90, "baseline_count": 95, "session_delta": -5},
             "freed": {"merged": 4, "closed": 1, "events": [{"number": 7}]},
             "diff_cleared": 1234, "comments": {"count": 9, "prs_touched": 3}, "crew": {}}
    path = write_session_log(make_session_log(state, next_session_number(tmp_path)), tmp_path)
    assert path.name == "session-1.json"
    h = load_history(tmp_path)
    assert h["total_freed"] == 5 and h["total_diff_cleared"] == 1234
