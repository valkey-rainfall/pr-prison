from pr_prison.sessions import (
    combine_history,
    load_history,
    make_session_log,
    next_session_number,
    write_session_log,
)


def state(prs=5, open_now=90):
    room = {"start": "s", "end": "e", "prs_with_outcome": prs, "by_kind": {}, "assigned_with_outcome": 3,
            "assigned_open_at_start": 10, "decisions": {"pending_at_start": 4, "decided": 1},
            "levels": {"level": 1}, "open_at_start": 95}
    return {"primary_repo": "x/y", "generated_at": "end-time", "windows": {"room": room},
            "backlog": {"open": open_now}}


def test_empty_history(tmp_path):
    h = load_history(tmp_path / "nope")
    assert h == {"sessions": 0, "total_prs_with_outcome": 0, "burndown": []}
    assert next_session_number(tmp_path / "nope") == 1


def test_round_trip_and_numbering(tmp_path):
    write_session_log(make_session_log(state(), 1), tmp_path)
    write_session_log(make_session_log(state(prs=7, open_now=85), 2), tmp_path)
    h = load_history(tmp_path)
    assert h["sessions"] == 2 and h["total_prs_with_outcome"] == 12
    assert [b["open_count"] for b in h["burndown"]] == [90, 85]
    assert next_session_number(tmp_path) == 3


def test_corrupt_log_skipped(tmp_path):
    write_session_log(make_session_log(state(), 1), tmp_path)
    (tmp_path / "session-2.json").write_text("{not json")
    assert load_history(tmp_path)["sessions"] == 1


def test_combine_history_includes_live_session():
    past = {"sessions": 2, "total_prs_with_outcome": 11, "burndown": [{"session": 1, "end": "", "open_count": 100}]}
    h = combine_history(past, state(prs=4, open_now=92))
    assert h["sessions"] == 3 and h["total_prs_with_outcome"] == 15
    assert h["burndown"][-1] == {"session": 3, "end": "end-time", "open_count": 92}


def test_log_has_no_logins():
    log = make_session_log(state(), 1)
    assert "crew" not in log
