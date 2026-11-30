import json
from datetime import timedelta

from helpers import T0

from pr_prison.config import build_config
from pr_prison.poller import Collector, write_state_atomic


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def m(minutes):
    return T0 + timedelta(minutes=minutes)


def raw_pr(number, state="OPEN", author="writer1", created=-60 * 24 * 40, reviews=(), timeline=(),
           merged=None, closed=None, labels=(), draft=False):
    """A GraphQL PullRequest node with the fields PR_FIELDS selects."""
    return {
        "number": number, "title": f"PR {number}", "state": state, "isDraft": draft,
        "createdAt": iso(m(created)), "updatedAt": iso(m(0)),
        "mergedAt": iso(m(merged)) if merged is not None else None,
        "closedAt": iso(m(closed)) if closed is not None else (iso(m(merged)) if merged is not None else None),
        "mergeable": "MERGEABLE", "reviewDecision": "REVIEW_REQUIRED",
        "author": {"__typename": "User", "login": author},
        "labels": {"nodes": [{"name": n} for n in labels]},
        "commits": {"nodes": [{"commit": {"committedDate": iso(m(created)), "statusCheckRollup": {"state": "SUCCESS"}}}]},
        "reviews": {"nodes": [
            {"state": st, "submittedAt": iso(m(t)), "body": "please fix", "comments": {"totalCount": 1},
             "author": {"__typename": "User", "login": who}} for who, st, t in reviews]},
        "timelineItems": {"nodes": list(timeline)},
    }


def comment(who, t):
    return {"__typename": "IssueComment", "createdAt": iso(m(t)), "body": "reason",
            "author": {"__typename": "User", "login": who}}


def closed_ev(who, t):
    return {"__typename": "ClosedEvent", "createdAt": iso(m(t)), "stateReason": None,
            "actor": {"__typename": "User", "login": who}}


class FakeGQL:
    def __init__(self):
        self.open = {}       # number -> node (open PRs)
        self.updated = {}    # number -> node returned by the updated:>= search
        self.queries = []
        self.points_total = 0

    def execute(self, query, variables=None):
        variables = variables or {}
        self.points_total += 1
        rate = {"cost": 1, "remaining": 4999, "limit": 5000, "resetAt": "2026-12-11T20:00:00Z"}
        if "pullRequests(states: OPEN, first:" in query:
            nodes = list(self.open.values())
            return {"rateLimit": rate, "repository": {"pullRequests": {
                "totalCount": len(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}
        if "search(query: $q" in query:
            self.queries.append(variables["q"])
            nodes = list(self.updated.values())
            return {"rateLimit": rate, "search": {"issueCount": len(nodes),
                                                  "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}
        if "issueCount" in query:
            n = query.count("issueCount")
            return {"rateLimit": rate, **{f"s{i}": {"issueCount": 1} for i in range(n)}}
        n = query.count("totalCount")
        return {"rateLimit": rate, **{f"r{i}": {"pullRequests": {"totalCount": 7}} for i in range(n)}}

    def rate_info(self):
        return {"remaining": 4999, "limit": 5000, "reset_at": None, "points_last_hour": self.points_total,
                "points_since_start": self.points_total, "calls_since_start": self.points_total}


class FakeREST:
    calls = 0

    def get_json(self, path, params=None):
        self.calls += 1
        if path.endswith("/runs"):
            return {"workflow_runs": [
                {"id": 2, "status": "completed", "conclusion": "success", "run_started_at": iso(m(1)),
                 "updated_at": iso(m(20)), "head_sha": "b" * 40, "html_url": "u2"},
                {"id": 1, "status": "completed", "conclusion": "success", "run_started_at": iso(m(-60)),
                 "updated_at": iso(m(-40)), "head_sha": "a" * 40, "html_url": "u1"}]}
        if "/compare/" in path:
            return {"total_commits": 1, "commits": [{"sha": "b" * 40, "commit": {"message": "Fix (#77)"}}]}
        raise AssertionError(path)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def make(tmp_path, clock, assignments=None, overrides=None):
    if assignments is not None:
        (tmp_path / "assignments.yaml").write_text(assignments)
    cfg = build_config({
        "repos": {"primary": "o/core", "secondary": ["o/docs"]},
        "assignments_file": str(tmp_path / "assignments.yaml"),
        "cache_file": str(tmp_path / "cache.json"),
        "session_log_dir": str(tmp_path / "sessions"),
        "levels": {"room": [1, 2], "global": [1, 5]},
    }, now=T0, overrides=overrides or {
        "room_start": iso(m(0)), "room_end": iso(m(240)),
        "global_start": iso(m(-60 * 24)), "global_end": iso(m(60 * 24)),
    })
    gql, rest = FakeGQL(), FakeREST()
    return gql, rest, Collector(cfg, gql, rest, clock=clock)


ASSIGN = "assignments:\n  1: secret-attendee-a\n  2: secret-attendee-b\n  3: secret-attendee-a\npool: [4, 5]\n"


def seed(gql):
    for n in (1, 2, 3, 4, 5):
        gql.open[n] = raw_pr(n)
    # PR 1 gets feedback in the room; PR 2 is closed with a reason in the room
    gql.open[1] = raw_pr(1, reviews=[("reviewer-x", "COMMENTED", 30)])
    gql.updated[1] = gql.open[1]
    closed = raw_pr(2, state="CLOSED", closed=45, timeline=[comment("reviewer-y", 44), closed_ev("reviewer-y", 45)])
    gql.updated[2] = closed
    gql.open.pop(2)


def test_full_poll_builds_room_level_state(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    state = c.poll(force_full=True)
    room = state["windows"]["room"]
    assert room["status"] == "during"
    assert room["prs_with_outcome"] == 2
    assert room["by_kind"]["feedback_given"] == 1 and room["by_kind"]["closed_with_reason"] == 1
    assert room["assigned_open_at_start"] == 3 and room["assigned_with_outcome"] == 2
    assert room["levels"]["level"] == 2 and room["levels"]["points"] == 2.0
    assert state["backlog"]["open"] == 4
    assert state["assignments"]["attendees"] == 2 and state["assignments"]["assigned_total"] == 3
    assert state["turns"]["assigned_open"]["by_turn"]["author"] == 1  # PR 1 after feedback
    assert room["courts"]["now"]["reviewer"] == 1  # PR 3
    assert [p["number"] for p in state["pool"]] == [4, 5]
    assert state["secondary"][0]["open_now"] == 7
    assert state["ci"]["status"]["state"] == "passing"
    assert state["ci"]["runs"][0]["commits"][0]["pr"] == 77
    assert {e["number"] for e in state["feed"]} == {1, 2}


def test_no_logins_or_per_person_numbers_in_state(tmp_path):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    text = json.dumps(c.poll(force_full=True))
    for login in ("secret-attendee-a", "secret-attendee-b", "reviewer-x", "reviewer-y", "writer1"):
        assert login not in text


def test_cache_survives_restart_and_delta_uses_watermark(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    c.poll(force_full=True)
    cache = json.loads((tmp_path / "cache.json").read_text())
    assert "token" not in json.dumps(cache).lower()
    assert len(cache["persisted"]["series"]["courts_room"]["series"]) == 1

    clock.t = m(62)
    gql2, rest2, c2 = make(tmp_path, clock, ASSIGN)
    gql2.open, gql2.updated = gql.open, {}
    state = c2.poll()  # full (no snapshot yet in this process), then repair delta
    assert len(state["windows"]["room"]["courts"]["series"]) == 2
    assert state["windows"]["room"]["prs_with_outcome"] == 2   # from cached PR records
    clock.t = m(63)
    c2.poll()
    assert "updated:>=" + iso(m(62) - timedelta(seconds=300)) in gql2.queries[-1]


def test_counts_and_levels_stay_after_reopen(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    c.poll(force_full=True)
    # PR 2 is reopened: closed_with_reason no longer derivable
    gql.updated = {2: raw_pr(2, timeline=[comment("reviewer-y", 44)])}
    gql.open[2] = gql.updated[2]
    clock.t = m(70)
    state = c.poll()
    room = state["windows"]["room"]
    assert room["prs_with_outcome"] == 2
    assert room["levels"]["points"] == 1.0 and room["levels"]["level"] == 2


def test_new_windows_reset_series(tmp_path):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    c.poll(force_full=True)
    gql2, rest2, c2 = make(tmp_path, Clock(m(60)), ASSIGN, overrides={
        "room_start": iso(m(10)), "room_end": iso(m(240)),
        "global_start": iso(m(-60 * 24)), "global_end": iso(m(60 * 24))})
    assert c2.cache["persisted"] == {"series": {}, "levels": {}, "counted": {}}
    assert c2.details  # PR records are kept


def test_write_state_atomic(tmp_path):
    target = tmp_path / "state.json"
    write_state_atomic({"x": 1}, str(target))
    write_state_atomic({"x": 2}, str(target))
    assert json.loads(target.read_text()) == {"x": 2}
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".state-")]
