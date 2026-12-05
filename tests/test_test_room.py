"""The optional test_room window: a room-style test run before the meeting.

While it runs the room view shows it; its points, levels and courts are its
own and never reach the meeting's room totals or the session history."""

import json
import shutil

import pytest

from helpers import T0
from test_poller import ASSIGN, Clock, iso, m, make, seed
from test_web_page import render

from pr_prison.cli import session_window
from pr_prison.config import build_config
from pr_prison.sessions import load_history, make_session_log, write_session_log

BASE = {"repos": {"primary": "a/b"}}
TEST = {"start": "2026-12-08T08:00:00-08:00", "end": "2026-12-09T08:00:00-08:00"}


def test_config_test_room_is_optional_and_validated():
    assert build_config(BASE).test_room_start is None
    cfg = build_config(dict(BASE, windows={"test_room": TEST}))
    assert iso(cfg.test_room_start) == "2026-12-08T16:00:00Z" and iso(cfg.test_room_end) == "2026-12-09T16:00:00Z"
    for bad, match in ((dict(start=TEST["start"]), "both start and end"),
                       (dict(TEST, extra=1), "start and end"),
                       ("x", "must be a mapping"),
                       ([TEST["start"], TEST["end"]], "must be a mapping"),
                       (dict(start=TEST["end"], end=TEST["start"]), "end must be after"),
                       (dict(start=TEST["start"], end="2026-12-11T12:00:00-08:00"), "before the room window")):
        with pytest.raises(ValueError, match=match):
            build_config(dict(BASE, windows={"test_room": bad}))


def collector(tmp_path, at):
    """Test run m(0)..m(240), meeting room m(600)..m(840); global covers both.
    The seeded review (m30) and close (m45) fall in the test run."""
    overrides = {"room_start": iso(m(600)), "room_end": iso(m(840)),
                 "global_start": iso(m(-60 * 24)), "global_end": iso(m(60 * 24))}
    extra = {"windows": {"test_room": {"start": iso(m(0)), "end": iso(m(240))}}}
    gql, rest, c = make(tmp_path, Clock(at), ASSIGN, overrides=overrides, extra=extra)
    seed(gql)
    return c


def test_before_the_test_run_the_room_view_shows_the_meeting(tmp_path):
    state = collector(tmp_path, m(-30)).poll(force_full=True)
    assert state["room_window"] == "room"
    assert state["windows"]["test_room"]["status"] == "before"
    assert state["windows"]["room"]["status"] == "before"


def test_during_the_test_run_it_has_its_own_points_and_courts(tmp_path):
    state = collector(tmp_path, m(60)).poll(force_full=True)
    test, room, glob = (state["windows"][k] for k in ("test_room", "room", "global"))
    assert state["room_window"] == "test_room"
    assert test["status"] == "during" and room["status"] == "before"
    assert test["prs_with_outcome"] == 2 and test["levels"]["points"] == 2.0
    assert room["prs_with_outcome"] == 0 and room["levels"]["points"] == 0
    # overlap with the global window: the same outcomes count there too, as for the meeting
    assert glob["prs_with_outcome"] == 2 and glob["levels"]["points"] == 2.0
    assert test["courts"]["scope_id"] == "all" and test["courts"]["now"] == glob["courts"]["now"]
    # a test run uses the room level rule (levels.room in the test harness: first_step 1, ratio 1)
    assert test["levels"]["level"] == 2
    events = [e for e in state["feed"] if e["number"] == 1]
    assert events and events[0]["windows"] == ["test_room", "global"] and events[0]["breakdown"]["window"] == "test_room"
    assert [r["number"] for r in state["turns"]["ready_for_rereview"]] == []   # uses the test-run window
    assert session_window(state) == "test_room"


def test_after_the_test_run_its_points_stay_out_of_the_meeting(tmp_path):
    c = collector(tmp_path, m(60))
    c.poll(force_full=True)
    c.clock.t = m(300)   # test run over, meeting not started
    state = c.poll(force_full=True)
    assert state["room_window"] == "room"
    assert state["windows"]["test_room"]["status"] == "after"
    assert state["windows"]["test_room"]["levels"]["points"] == 2.0   # kept in its own window
    assert state["windows"]["room"]["levels"]["points"] == 0
    cache = json.loads((tmp_path / "cache.json").read_text())["persisted"]
    assert set(cache["scored"]) >= {"room", "test_room", "global"}
    assert "courts_test_room_all" in cache["series"] and "courts_room_all" in cache["series"]
    assert session_window(state) == "test_room"   # a stop after the test run still logs it


def test_without_a_test_window_nothing_changes(tmp_path):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    state = c.poll(force_full=True)
    assert state["room_window"] == "room" and "test_room" not in state["windows"]


def test_test_run_session_log_is_marked_and_left_out_of_history(tmp_path):
    def st(window):
        w = {"start": "s", "end": "e", "prs_with_outcome": 9, "by_kind": {}, "assigned_with_outcome": 1,
             "assigned_open_at_start": 2, "levels": {"level": 1}, "open_at_start": 5}
        return {"primary_repo": "x/y", "generated_at": "t", "backlog": {"open": 4},
                "windows": {"room": dict(w, prs_with_outcome=3), window: w}}
    write_session_log(make_session_log(st("test_room"), 1, "test_room"), tmp_path)
    assert json.loads((tmp_path / "session-1.json").read_text())["test"] is True
    assert load_history(tmp_path)["sessions"] == 0   # the test run adds nothing to the meeting totals
    write_session_log(make_session_log(st("test_room"), 2), tmp_path)
    h = load_history(tmp_path)
    assert h["sessions"] == 1 and h["total_prs_with_outcome"] == 3


def test_session_window_prefers_the_meeting():
    def st(room, test=None):
        w = {"room": {"status": room}}
        if test:
            w["test_room"] = {"status": test}
        return {"windows": w}
    assert session_window(None) is None
    assert session_window(st("before")) is None
    assert session_window(st("before", "before")) is None
    assert session_window(st("before", "during")) == "test_room"
    assert session_window(st("during", "after")) == "room"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_room_view_shows_the_test_run(tmp_path):
    # Test run 08:00 PT Tue to 08:00 PT Wed, meeting Fri: the room view shows
    # the test run with its own numbers, a two-day label and 3-hour ticks.
    overrides = {"room_start": "2026-12-11T19:00:00Z", "room_end": "2026-12-11T23:00:00Z",
                 "global_start": "2026-12-06T10:00:00Z", "global_end": "2026-12-14T12:00:00Z"}
    extra = {"windows": {"test_room": TEST}}
    (tmp_path / "c").mkdir()
    gql, rest, c = make(tmp_path / "c", Clock(m(60)), ASSIGN, overrides=overrides, extra=extra)
    seed(gql)
    now = "2026-12-08T20:00:00Z"
    c.clock.t = T0.__class__.fromisoformat(now.replace("Z", "+00:00"))
    state = c.poll(force_full=True)
    assert state["room_window"] == "test_room"
    room = render(tmp_path, state, "now=" + now)
    assert room["pageError"] is None
    assert room["win"] == "Tue Dec 8, 08:00-Wed 08:00 PT"
    assert room["clock"].endswith("left")
    assert room["lvl"] == "Level %d" % (state["windows"]["test_room"]["levels"]["level"] + 1)   # shown: index + 1
    assert "PRs moved before" not in room["facts"]   # the pre-meeting period belongs to the meeting
    assert "11:00" in room["xLabels"] and "09:00" not in room["xLabels"]   # 3-hour ticks from 08:00
    world = render(tmp_path, state, "now=" + now + "&view=world")
    assert world["other"].startswith("Live now")   # the world view's room card follows the test run
    # an older state without room_window keeps the meeting room
    del state["room_window"]
    assert render(tmp_path, state, "now=" + now + "&view=room")["win"].startswith("Fri Dec 11")


def test_test_run_boundaries_are_half_open(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert collector(tmp_path / "a", m(0)).poll(force_full=True)["room_window"] == "test_room"
    assert collector(tmp_path / "b", m(240)).poll(force_full=True)["room_window"] == "room"


def restart(tmp_path, at, test_room):
    """A new Collector on the same cache, as after a restart of serve or poll."""
    overrides = {"room_start": iso(m(600)), "room_end": iso(m(840)),
                 "global_start": iso(m(-60 * 24)), "global_end": iso(m(60 * 24))}
    extra = {"windows": {"test_room": test_room}} if test_room else None
    gql, rest, c = make(tmp_path, Clock(at), ASSIGN, overrides=overrides, extra=extra)
    seed(gql)
    return c


def persisted(tmp_path):
    return json.loads((tmp_path / "cache.json").read_text())["persisted"]


def keep_parts(p):
    """Everything in the cache that is not the test run's own."""
    return {"backlog": p["series"]["backlog"], "courts_global": p["series"].get("courts_global"),
            "courts_room_all": p["series"].get("courts_room_all"),
            "levels": {k: v for k, v in p["levels"].items() if k != "test_room"},
            "victories": p["victories"]}


TEST_KEYS = ("courts_test_room_all", "courts_test_room")


def test_turning_the_test_run_on_keeps_the_global_and_backlog_series(tmp_path):
    restart(tmp_path, m(-120), None).poll(force_full=True)
    restart(tmp_path, m(-60), None).poll(force_full=True)
    before = keep_parts(persisted(tmp_path))
    assert len(before["backlog"]) == 2 and len(before["courts_global"]["series"]) == 2
    restart(tmp_path, m(-50), {"start": iso(m(0)), "end": iso(m(240))}).poll(force_full=True)
    after = persisted(tmp_path)
    assert after["series"]["backlog"][:2] == before["backlog"]
    assert after["series"]["courts_global"]["series"][:2] == before["courts_global"]["series"]
    assert len(after["series"]["courts_global"]["series"]) >= 2


def test_a_restart_with_the_same_test_run_keeps_its_state(tmp_path):
    test = {"start": iso(m(0)), "end": iso(m(240))}
    restart(tmp_path, m(60), test).poll(force_full=True)
    first = persisted(tmp_path)
    state = restart(tmp_path, m(90), test).poll(force_full=True)
    assert state["windows"]["test_room"]["levels"]["points"] == 2.0
    after = persisted(tmp_path)
    assert after["scored"]["test_room"] == first["scored"]["test_room"]
    assert after["series"]["courts_test_room_all"]["series"][:1] == first["series"]["courts_test_room_all"]["series"]


@pytest.mark.parametrize("new_test", [{"start": iso(m(30)), "end": iso(m(240))}, None])
def test_moving_or_removing_the_test_run_resets_only_its_entries(tmp_path, new_test):
    restart(tmp_path, m(60), {"start": iso(m(0)), "end": iso(m(240))}).poll(force_full=True)
    before = persisted(tmp_path)
    assert before["scored"]["test_room"] and before["series"]["courts_test_room_all"]
    kept = keep_parts(before)
    # load the cache only (no poll), so nothing new is sampled
    c = restart(tmp_path, m(60), new_test)
    p = c.cache["persisted"]
    for part in ("levels", "counted", "scored", "points_series"):
        assert "test_room" not in p[part]
    assert not any(k in p["series"] for k in TEST_KEYS)
    assert keep_parts(p) == kept
    for part in ("counted", "scored", "points_series"):
        assert {k for k in p[part]} == {k for k in before[part] if k != "test_room"}
