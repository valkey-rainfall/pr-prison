import json
from datetime import timedelta

from helpers import T0

from pr_prison.config import build_config
from pr_prison.poller import Collector, empty_persisted, write_state_atomic


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def m(minutes):
    return T0 + timedelta(minutes=minutes)


def raw_pr(number, state="OPEN", author="writer1", created=-60 * 24 * 40, reviews=(), timeline=(),
           merged=None, closed=None, labels=(), draft=False, repo="o/core", size=10):
    """A GraphQL PullRequest node with the fields PR_FIELDS selects."""
    return {
        "id": f"PR-{repo}-{number}", "number": number, "title": f"PR {number}", "state": state, "isDraft": draft,
        "repository": {"nameWithOwner": repo}, "additions": size, "deletions": 0,
        "createdAt": iso(m(created)), "updatedAt": iso(m(0)),
        "mergedAt": iso(m(merged)) if merged is not None else None,
        "closedAt": iso(m(closed)) if closed is not None else (iso(m(merged)) if merged is not None else None),
        "mergeable": "MERGEABLE", "reviewDecision": "REVIEW_REQUIRED",
        "author": {"__typename": "User", "login": author},
        "labels": {"nodes": [{"name": n} for n in labels]},
        "commits": {"nodes": [{"commit": {"committedDate": iso(m(created)), "statusCheckRollup": {"state": "SUCCESS"}}}]},
        "reviews": {"nodes": [
            {"id": f"R{number}-{t}", "state": st, "submittedAt": iso(m(t)), "body": "please fix",
             "comments": {"totalCount": 1}, "author": {"__typename": "User", "login": who}}
            for who, st, t in reviews]},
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
        self.updated_secondary = {}  # number -> node returned by the secondary-repo search
        self.fail_secondary = False
        self.queries = []
        self.points_total = 0
        self.partial_errors = []
        self.threads = {}    # review id -> nodes() answer
        self.thread_calls = 0
        self.open_secondary = {}   # number -> node (open PRs of o/docs)
        self.review_times = []     # nodes returned by the review backfill search
        self.backfill_queries = []
        self.files = {}            # PR id -> nodes() answer of the file lookup
        self.file_calls = 0

    def execute(self, query, variables=None):
        variables = variables or {}
        self.points_total += 1
        rate = {"cost": 1, "remaining": 4999, "limit": 5000, "resetAt": "2026-12-11T20:00:00Z"}
        if "reviews(last: 100) { nodes { state submittedAt" in query:
            self.backfill_queries.append(variables["q"])
            return {"rateLimit": rate, "search": {"issueCount": len(self.review_times),
                    "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": self.review_times}}
        if "files(first: 100)" in query:
            self.file_calls += 1
            return {"rateLimit": rate, "nodes": [self.files.get(i) for i in variables["ids"]]}
        if "pullRequests(states: OPEN, first:" in query:
            nodes = list((self.open if variables["name"] == "core" else self.open_secondary).values())
            return {"rateLimit": rate, "repository": {"pullRequests": {
                "totalCount": len(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}
        if "search(query: $q" in query:
            self.queries.append(variables["q"])
            secondary = "repo:o/docs" in variables["q"]
            if secondary and self.fail_secondary:
                raise RuntimeError("secondary search down")
            nodes = list((self.updated_secondary if secondary else self.updated).values())
            return {"rateLimit": rate, "search": {"issueCount": len(nodes),
                                                  "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}
        if "nodes(ids:" in query:
            self.thread_calls += 1
            return {"rateLimit": rate, "nodes": [self.threads.get(i) for i in variables["ids"]]}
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


def make(tmp_path, clock, assignments=None, overrides=None, extra=None):
    if assignments is not None:
        (tmp_path / "assignments.yaml").write_text(assignments)
    cfg = build_config({
        "repos": {"primary": "o/core", "secondary": ["o/docs"]},
        "assignments_file": str(tmp_path / "assignments.yaml"),
        "cache_file": str(tmp_path / "cache.json"),
        "rules_file": str(tmp_path / "rules.yaml"),
        "session_log_dir": str(tmp_path / "sessions"),
        "levels": {"room": {"first_step": 1, "ratio": 1}, "global": {"first_step": 1, "ratio": 4}},
        **(extra or {}),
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


def breakdown(points, round_, base=None, version=1):
    """A feed breakdown with no bounty (effort 0: test PRs are small)."""
    return {"points": points, "round": round_, "weight": 1.0, "window": "room",
            "base": points if base is None else base,
            "bounty": 1.0, "effort": 0.0, "neglect": 0.0, "version": version}


def test_full_poll_builds_room_level_state(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    state = c.poll(force_full=True)
    room = state["windows"]["room"]
    assert room["status"] == "during"
    assert room["prs_with_outcome"] == 2
    assert room["by_kind"]["review_given"] == 1 and room["by_kind"]["closed_with_reason"] == 1
    assert room["assigned_open_at_start"] == 3 and room["assigned_with_outcome"] == 2
    assert room["levels"]["level"] == 2 and room["levels"]["points"] == 2.0
    assert state["backlog"]["open"] == 4
    assert state["assignments"]["attendees"] == 2 and state["assignments"]["assigned_total"] == 3
    assert state["turns"]["assigned_open"]["by_turn"]["author"] == 1  # PR 1 after feedback
    # room_scope "all" (default): the room courts count every open primary PR, like the world view
    assert room["courts"]["scope_id"] == "all"
    assert room["courts"]["now"] == state["windows"]["global"]["courts"]["now"]
    assert room["courts"]["now"]["reviewer"] == 3  # PRs 3, 4, 5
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
    assert len(cache["persisted"]["series"]["courts_room_all"]["series"]) == 1

    clock.t = m(62)
    gql2, rest2, c2 = make(tmp_path, clock, ASSIGN)
    gql2.open, gql2.updated = gql.open, {}
    state = c2.poll()  # full (no snapshot yet in this process), then repair delta
    assert len(state["windows"]["room"]["courts"]["series"]) == 2
    assert state["windows"]["room"]["prs_with_outcome"] == 2   # from cached PR records
    clock.t = m(63)
    c2.poll()
    primary = [q for q in gql2.queries if "repo:o/core" in q]
    assert "updated:>=" + iso(m(62) - timedelta(seconds=300)) in primary[-1]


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
    # N5: the scored rounds are persisted, so points never drop either
    assert room["levels"]["points"] == 2.0 and room["levels"]["level"] == 2


def test_new_windows_reset_series(tmp_path):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    c.poll(force_full=True)
    gql2, rest2, c2 = make(tmp_path, Clock(m(60)), ASSIGN, overrides={
        "room_start": iso(m(10)), "room_end": iso(m(240)),
        "global_start": iso(m(-60 * 24)), "global_end": iso(m(60 * 24))})
    assert c2.cache["persisted"] == empty_persisted()
    assert c2.details  # PR records are kept


def test_write_state_atomic(tmp_path):
    target = tmp_path / "state.json"
    write_state_atomic({"x": 1}, str(target))
    write_state_atomic({"x": 2}, str(target))
    assert json.loads(target.read_text()) == {"x": 2}
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".state-")]


# -- S1 thread lookup, S3/S4/N1/N2 errors, levels series, victories ----------

def reply_review(number, t, who="reviewer-z"):
    return {"id": f"T{number}-{t}", "state": "COMMENTED", "submittedAt": iso(m(t)), "body": "",
            "comments": {"totalCount": 1}, "author": {"__typename": "User", "login": who}}


def thread_node(rid, owner, owner_type="User", body="ok"):
    return {"id": rid, "comments": {"totalCount": 1, "nodes": [
        {"body": body, "replyTo": {"author": {"__typename": owner_type, "login": owner}}}]}}


def test_thread_replies_are_looked_up_once_and_cached(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    node = raw_pr(3)
    node["reviews"]["nodes"].append(reply_review(3, 20))
    gql.open[3] = gql.updated[3] = node
    gql.threads["T3-20"] = thread_node("T3-20", "coderabbitai", "Bot")
    state = c.poll(force_full=True)
    assert gql.thread_calls == 1
    assert state["windows"]["room"]["prs_with_outcome"] == 2  # a short reply on an active PR is nothing
    assert state["turns"]["assigned_open"]["by_reason"]["first_review"] == 1  # bot thread: no turn change
    clock.t = m(61)
    c.poll()
    assert gql.thread_calls == 1  # cached by review id
    assert json.loads((tmp_path / "cache.json").read_text())["threads"] == {
        "T3-20": {"kind": "bot", "len": 2, "suggestion": False, "marker_match": False}}


def test_failed_thread_lookup_is_an_error_and_counts_nothing(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    node = raw_pr(3)
    node["reviews"]["nodes"].append(reply_review(3, 20))
    gql.open[3] = gql.updated[3] = node
    real = gql.execute

    def broken(query, variables=None):
        if "nodes(ids:" in query:
            raise RuntimeError("lookup down")
        return real(query, variables)

    gql.execute = broken
    state = c.poll(force_full=True)
    assert any(e["what"] == "review thread lookup" for e in state["errors"])
    assert state["windows"]["room"]["prs_with_outcome"] == 2
    gql.execute = real
    gql.threads["T3-20"] = thread_node("T3-20", "writer1", body="> quoted text is not counted\n" + "y" * 80)
    clock.t = m(61)
    state = c.poll()
    assert [e["kind"] for e in state["feed"] if e["number"] == 3] == ["comment_given"]
    assert state["windows"]["room"]["prs_with_outcome"] == 3


def test_partial_errors_count_mismatch_and_search_cap_are_reported(tmp_path):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    real = gql.execute

    def lossy(query, variables=None):
        data = real(query, variables)
        if "pullRequests(states: OPEN, first:" in query:
            data["repository"]["pullRequests"]["totalCount"] += 1
            gql.partial_errors.append("GraphQL partial errors (1): node failed")
        if "search(query: $q" in query:
            data["search"]["issueCount"] = 1500
        return data

    gql.execute = lossy
    state = c.poll(force_full=True)
    what = {e["what"] for e in state["errors"]}
    assert {"open PR snapshot", "GraphQL", "updated PR search"} <= what
    assert gql.partial_errors == []


def test_poll_once_survives_any_error_and_rewrites_last_state(tmp_path, capsys):
    from pr_prison.cli import poll_once
    from pr_prison.sessions import load_history
    past = load_history(tmp_path / "sessions")
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    out = tmp_path / "state.json"
    good = poll_once(c, past, str(out), None)
    assert good["data_as_of"] == good["generated_at"] == iso(m(60))

    def boom(query, variables=None):
        raise TypeError("'NoneType' object is not subscriptable")

    gql.execute = boom
    clock.t = m(65)
    assert poll_once(c, past, str(out), good) is good
    written = json.loads(out.read_text())
    assert written["generated_at"] == iso(m(65)) and written["data_as_of"] == iso(m(60))
    assert written["errors"][-1]["what"] == "poll" and "TypeError" in written["errors"][-1]["error"]
    assert "poll failed" in capsys.readouterr().err
    assert poll_once(c, past, str(tmp_path / "none.json"), None) is None
    assert not (tmp_path / "none.json").exists()


def test_levels_series_and_victories_persist(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    state = c.poll(force_full=True)
    room = state["windows"]["room"]["levels"]
    assert room["series"] == [{"t": iso(m(0)), "points": 0.0}, {"t": iso(m(60)), "points": 2.0}]
    assert set(room) >= {"level", "points", "points_floor", "prev_threshold", "next_threshold",
                         "points_in_level", "level_size", "reached", "series"}
    victories = {v["id"]: v for v in state["victories"]}
    assert set(victories) == {"room_clear", "inbox_zero", "year_old_cleared"}
    assert victories["room_clear"]["reached_at"] is None  # PR 3 waits on a reviewer
    # PR 3 gets a review: no assigned PR waits on a reviewer any more
    gql.open[3] = gql.updated[3] = raw_pr(3, reviews=[("reviewer-x", "CHANGES_REQUESTED", 61)])
    clock.t = m(62)
    c.poll()
    gql2, rest2, c2 = make(tmp_path, clock, ASSIGN)
    gql2.open, gql2.updated = gql.open, {}
    clock.t = m(63)
    state = c2.poll()
    victories = {v["id"]: v for v in state["victories"]}
    assert victories["room_clear"]["reached_at"] == iso(m(62))
    assert [p["t"] for p in state["windows"]["room"]["levels"]["series"]][-3:] == [iso(m(60)), iso(m(62)), iso(m(63))]


def test_truncated_records_are_counted(tmp_path):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    gql.open[3]["reviews"]["totalCount"] = 80
    state = c.poll(force_full=True)
    assert state["backlog"]["truncated_prs"] == 1


# -- secondary repos feed points --------------------------------------------

def seed_docs(gql):
    gql.updated_secondary[9] = raw_pr(9, repo="o/docs", reviews=[("doc-reviewer", "APPROVED", 20)])


def test_secondary_reviews_add_points_not_primary_counts(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    seed_docs(gql)
    state = c.poll(force_full=True)
    room = state["windows"]["room"]
    assert room["prs_with_outcome"] == 2  # primary only
    assert room["levels"]["points"] == 3.0  # 2 primary + 1 secondary
    assert room["by_repo"] == [{"repo": "o/core", "prs_with_outcome": 2, "points": 2.0},
                               {"repo": "o/docs", "prs_with_outcome": 1, "points": 1.0}]
    docs = [e for e in state["feed"] if e["repo"] == "o/docs"]
    assert [(e["number"], e["kind"], e["points"], e["assigned"]) for e in docs] == [(9, "review_given", 1.0, False)]
    assert docs[0]["breakdown"] == breakdown(1.0, 1)
    assert state["backlog"]["open_by_repo"] == {"o/core": 4, "o/docs": 7}
    cache = json.loads((tmp_path / "cache.json").read_text())
    assert list(cache["secondary_details"]["o/docs"]) == ["9"]
    assert "doc-reviewer" not in json.dumps(state)


def test_secondary_search_is_one_query_and_repairs_every_30_minutes(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    c.poll(force_full=True)
    docs = [q for q in gql.queries if "repo:o/docs" in q]
    assert len(docs) == 1 and "updated:>=" + iso(m(-60 * 24)) in docs[0]  # first run: data floor
    clock.t = m(61)
    c.poll()
    docs = [q for q in gql.queries if "repo:o/docs" in q]
    assert "updated:>=" + iso(m(60) - timedelta(seconds=300)) in docs[-1]
    clock.t = m(89)
    c.poll()
    docs = [q for q in gql.queries if "repo:o/docs" in q]
    assert "updated:>=" + iso(m(56)) in docs[-1]  # not due yet: watermark (m61) minus overlap
    clock.t = m(90)
    c.poll()
    docs = [q for q in gql.queries if "repo:o/docs" in q]
    assert "updated:>=" + iso(m(60)) in docs[-1]  # repair pass: 30 minutes back


def test_secondary_failure_is_an_error_and_primary_goes_on(tmp_path):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    gql.fail_secondary = True
    state = c.poll(force_full=True)
    assert any(e["what"] == "secondary repos" for e in state["errors"])
    assert state["windows"]["room"]["prs_with_outcome"] == 2


def test_feed_scores_later_rounds_and_continuations(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    push = {"__typename": "HeadRefForcePushedEvent", "createdAt": iso(m(35)),
            "actor": {"__typename": "User", "login": "writer1"}}
    gql.open[1] = gql.updated[1] = raw_pr(1, reviews=[("reviewer-x", "COMMENTED", 30), ("reviewer-y", "COMMENTED", 31),
                                                      ("reviewer-x", "COMMENTED", 40)], timeline=[push])
    state = c.poll(force_full=True)
    feed = {(e["number"], e["at"]): e for e in state["feed"] if e["number"] == 1}
    assert feed[(1, iso(m(30)))]["breakdown"] == breakdown(1.0, 1)
    assert feed[(1, iso(m(31)))]["breakdown"] == breakdown(0.0, None, version=None)
    assert feed[(1, iso(m(40)))]["breakdown"] == breakdown(0.5, 2)
    assert set(feed[(1, iso(m(40)))]["score"]) == {"room", "global"}


def test_points_count_every_pr_but_assigned_numbers_only_assigned(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    # PR 4 is in the pool and PR 6 is in nobody's chunk; both get a review in the room
    gql.open[4] = gql.updated[4] = raw_pr(4, reviews=[("reviewer-x", "APPROVED", 20)])
    gql.open[6] = gql.updated[6] = raw_pr(6, reviews=[("reviewer-z", "CHANGES_REQUESTED", 25)])
    seed_docs(gql)  # a secondary-repo review
    room = c.poll(force_full=True)["windows"]["room"]
    assert room["prs_with_outcome"] == 4                     # PRs 1, 2, 4, 6
    assert room["levels"]["points"] == 5.0                   # 4 primary + 1 secondary
    assert room["assigned_open_at_start"] == 3 and room["assigned_with_outcome"] == 2  # only PRs 1 and 2
    assert room["courts"]["scope"] == "all open PRs in the primary repo"
    assert sum(room["courts"]["now"].values()) == 5  # PRs 1 and 3-6 still open


def test_moved_prs_lists_the_counted_primary_prs_in_time_order(tmp_path):
    # The crowd preview's source: one [number, first counted at] per PR
    # behind prs_with_outcome, oldest first; no kind, no login.
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    gql.open[4] = gql.updated[4] = raw_pr(4, reviews=[("reviewer-x", "APPROVED", 20)])
    gql.open[6] = gql.updated[6] = raw_pr(6, reviews=[("reviewer-z", "CHANGES_REQUESTED", 25)])
    seed_docs(gql)  # a secondary-repo review: not in the primary list
    state = c.poll(force_full=True)
    room = state["windows"]["room"]
    moved = room["moved_prs"]
    assert len(moved) == room["prs_with_outcome"] == 4
    assert sorted(n for n, _ in moved) == [1, 2, 4, 6]
    assert [at for _, at in moved] == sorted(at for _, at in moved)
    assert all(isinstance(n, int) and len(x) == 2 for x in moved for n in x[:1])
    text = json.dumps(moved)
    assert "reviewer" not in text and "login" not in text
    # the same rule in every window that counts outcomes
    for name, w in state["windows"].items():
        if isinstance(w, dict) and "prs_with_outcome" in w:
            assert len(w["moved_prs"]) == w["prs_with_outcome"], name


def test_room_scope_assigned_counts_only_assigned_open_prs(tmp_path):
    # room_scope: assigned brings back the assigned-only room courts. Points,
    # levels and the assigned numbers are the same in both scopes.
    states = {}
    for scope in ("all", "assigned"):
        d = tmp_path / scope
        d.mkdir()
        gql, rest, c = make(d, Clock(m(60)), ASSIGN, extra={"room_scope": scope})
        seed(gql)
        states[scope] = c.poll(force_full=True)
    a, b = states["all"]["windows"]["room"], states["assigned"]["windows"]["room"]
    assert b["courts"]["scope"] == "assigned open PRs" and b["courts"]["scope_id"] == "assigned"
    assert b["courts"]["now"]["reviewer"] == 1 and sum(b["courts"]["now"].values()) == 2  # PRs 1 and 3
    assert a["courts"]["now"]["reviewer"] == 3 and sum(a["courts"]["now"].values()) == 4
    for k in ("levels", "prs_with_outcome", "assigned_open_at_start", "assigned_with_outcome", "by_kind"):
        if k == "levels":
            assert {x: y for x, y in a[k].items() if x != "series"} == {x: y for x, y in b[k].items() if x != "series"}
        else:
            assert a[k] == b[k], k
    assert states["all"]["feed"] == states["assigned"]["feed"]
    assert states["all"]["turns"] == states["assigned"]["turns"]
    cache = json.loads((tmp_path / "assigned" / "cache.json").read_text())
    assert "courts_room" in cache["persisted"]["series"] and "courts_room_all" not in cache["persisted"]["series"]


def labeled_ev(who, t, label):
    return {"__typename": "LabeledEvent", "createdAt": iso(m(t)), "label": {"name": label},
            "actor": {"__typename": "User", "login": who}}


def test_tsc_labels_in_the_collector(tmp_path):
    """Owner decisions 2026-12-04: a TSC decision label is no outcome; a PR
    sent to the TSC or blocked with a reason is a clear next step with 0
    points; the TSC court still counts; the window has no decisions block."""
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    for n in (4, 5):
        gql.open[n] = raw_pr(n)
    # PR 1: the TSC records its decision (with a comment); PR 2: sent to the TSC
    # with a reason; PR 3: blocked with a reason. All three are assigned.
    gql.open[1] = gql.updated[1] = raw_pr(1, labels=["major-decision-approved"],
                                          timeline=[labeled_ev("tsc-x", 20, "major-decision-approved"),
                                                    comment("tsc-y", 21)])
    gql.open[2] = gql.updated[2] = raw_pr(2, labels=["major-decision-pending"],
                                          timeline=[labeled_ev("tsc-x", 30, "major-decision-pending"),
                                                    comment("tsc-y", 31)])
    gql.open[3] = gql.updated[3] = raw_pr(3, labels=["stalled"],
                                          timeline=[labeled_ev("tsc-x", 40, "stalled"), comment("tsc-y", 41)])
    state = c.poll(force_full=True)
    room = state["windows"]["room"]
    assert "decisions" not in room and "decision_recorded" not in room["by_kind"]
    assert room["by_kind"]["sent_to_tsc"] == 1 and room["by_kind"]["blocked_with_reason"] == 1
    assert room["prs_with_outcome"] == 2 and room["assigned_with_outcome"] == 2   # PRs 2 and 3, not 1
    assert room["levels"]["points"] == 0.0
    assert {e["number"]: e["points"] for e in state["feed"] if e["kind"] != "nudged"} == {2: 0.0, 3: 0.0}
    assert room["courts"]["now"]["tsc"] == 1                   # PR 2 (major-decision-pending)
    assert state["backlog"]["major_decision_pending"] == 1


def test_old_cache_decisions_are_dropped(tmp_path):
    # A cache from before 2026-12-04 can hold a counted decision_recorded
    # outcome and a scored "decision" entry: neither counts any more.
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    c.poll(force_full=True)
    p = c.cache["persisted"]
    p["counted"]["room"]["3"] = {"kind": "decision_recorded", "at": iso(m(10))}
    p["counted"]["room"]["99"] = {"kind": "kind_from_a_newer_version", "at": iso(m(10))}
    p["scored"]["room"]["3"] = [{"at": iso(m(10)), "event": "decision_recorded", "kind": "decision", "round": None,
                                 "weight": 1.0, "base": 1.0, "bounty": 1.0, "effort": 0.0, "neglect": 0.0,
                                 "points": 1.0, "version": 1, "substantive": False, "text_hash": ""}]
    room = c.poll()["windows"]["room"]
    assert room["prs_with_outcome"] == 2 and room["assigned_with_outcome"] == 2
    assert "decision_recorded" not in room["by_kind"]
    assert room["levels"]["points"] == 2.0
    assert "3" not in c.cache["persisted"]["counted"]["room"] and "3" not in c.cache["persisted"]["scored"]["room"]
    assert "99" not in c.cache["persisted"]["counted"]["room"] and "kind_from_a_newer_version" not in room["by_kind"]


# -- mergeable UNKNOWN after a push to the base branch ----------------------

def reasons(state):
    return state["turns"]["all_open"]["by_reason"]


def conflicting(number, mergeable="CONFLICTING", state="OPEN"):
    # created an hour ago, so the conflict keeps it in the author's court
    node = raw_pr(number, created=-60, state=state, closed=50 if state != "OPEN" else None)
    node["mergeable"] = mergeable
    return node


def test_unknown_mergeable_keeps_the_last_known_value_in_the_snapshot(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    gql.open[6] = conflicting(6)
    state = c.poll(force_full=True)
    assert reasons(state)["merge_conflict"] == 1
    assert c.cache["mergeable"]["6"] == "CONFLICTING" and c.cache["mergeable"]["3"] == "MERGEABLE"
    author = state["windows"]["room"]["courts"]["now"]["author"]

    clock.t = m(70)
    gql.open[6] = conflicting(6, "UNKNOWN")      # GitHub recomputes after a base push
    state = c.poll(force_full=True)
    assert reasons(state)["merge_conflict"] == 1
    room = state["windows"]["room"]["courts"]
    assert room["now"]["author"] == author
    assert room["series"][-1]["to_reviewer"] == 0
    assert c.cache["mergeable"]["6"] == "CONFLICTING"

    clock.t = m(80)
    gql.open[6] = conflicting(6, "MERGEABLE")    # the conflict is really gone
    state = c.poll(force_full=True)
    assert "merge_conflict" not in reasons(state)
    assert c.cache["mergeable"]["6"] == "MERGEABLE"


def test_unknown_mergeable_without_history_is_not_a_conflict(tmp_path):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    gql.open[6] = conflicting(6, "UNKNOWN")
    gql.open[7] = conflicting(7)
    gql.open[7]["mergeable"] = None             # no value at all
    state = c.poll(force_full=True)
    assert "merge_conflict" not in reasons(state)
    assert c.open_prs[6]["mergeable"] == "UNKNOWN" and c.open_prs[7]["mergeable"] == ""
    assert "6" not in c.cache["mergeable"] and "7" not in c.cache["mergeable"]


def test_unknown_mergeable_in_the_delta_keeps_the_last_known_value(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    gql.open[6] = conflicting(6)
    c.poll(force_full=True)
    clock.t = m(62)
    gql.updated = {6: conflicting(6, "UNKNOWN")}
    state = c.poll()                             # delta only: no snapshot due yet
    assert c.last_snapshot == m(60)
    assert reasons(state)["merge_conflict"] == 1
    assert c.open_prs[6]["mergeable"] == "CONFLICTING"

    clock.t = m(64)
    gql.updated = {6: conflicting(6, "MERGEABLE")}
    state = c.poll()
    assert "merge_conflict" not in reasons(state)
    assert c.cache["mergeable"]["6"] == "MERGEABLE"


def test_mergeable_entries_of_closed_prs_are_dropped(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    gql.open[6] = conflicting(6)
    gql.open[7] = conflicting(7)
    c.poll(force_full=True)
    assert {"6", "7"} <= set(c.cache["mergeable"])
    # PR 6 closes: the delta drops it
    clock.t = m(62)
    gql.updated = {6: conflicting(6, state="CLOSED")}
    gql.open.pop(6)
    c.poll()
    assert "6" not in c.cache["mergeable"] and "7" in c.cache["mergeable"]
    # PR 7 is gone from the next snapshot (closed outside the delta window)
    clock.t = m(80)
    gql.updated = {}
    gql.open.pop(7)
    c.poll(force_full=True)
    assert set(c.cache["mergeable"]) == {str(n) for n in gql.open}
    saved = json.loads((tmp_path / "cache.json").read_text())
    assert saved["mergeable"] == c.cache["mergeable"]


def test_cache_without_mergeable_map_loads_and_keeps_everything_else(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    c.poll(force_full=True)
    old = json.loads((tmp_path / "cache.json").read_text())
    del old["mergeable"]                         # a cache from before this change
    (tmp_path / "cache.json").write_text(json.dumps(old))

    clock.t = m(62)
    gql2, rest2, c2 = make(tmp_path, clock, ASSIGN)
    assert c2.cache["persisted"] == old["persisted"] and c2.cache["details"] == old["details"]
    gql2.open, gql2.updated = gql.open, {}
    state = c2.poll()
    assert len(state["windows"]["room"]["courts"]["series"]) == 2
    assert state["windows"]["room"]["prs_with_outcome"] == 2
    assert c2.cache["mergeable"] == {str(n): "MERGEABLE" for n in gql.open}


def test_warden_avatars_and_review_state_in_feed_without_logins(tmp_path):
    """GitHub numeric-ID avatar URLs propagate to feed events for the Jail Break
    warden without ever leaking logins or non-GitHub URLs."""
    av_rev = "https://avatars.githubusercontent.com/u/1001?s=160&v=4"
    av_close = "https://avatars.githubusercontent.com/u/1002?s=160&v=4"
    av_merge = "https://avatars.githubusercontent.com/u/1003?s=160&v=4"
    av_comment = "https://avatars.githubusercontent.com/u/1004?s=160&v=4"
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)

    # PR 1: approved review with GitHub avatar
    p1 = raw_pr(1, reviews=[("secret-rev-1", "APPROVED", 20)])
    p1["reviews"]["nodes"][0]["author"]["avatarUrl"] = av_rev
    gql.open[1] = gql.updated[1] = p1

    # PR 2: closed with reason, closer avatar
    c_ev = closed_ev("secret-closer", 30)
    c_ev["actor"]["avatarUrl"] = av_close
    gql.updated[2] = raw_pr(2, state="CLOSED", closed=30,
                            timeline=[comment("secret-closer", 29), c_ev])

    # PR 3: merged by human maintainer after review -> uses mergedBy avatar
    p3 = raw_pr(3, state="MERGED", merged=40, reviews=[("secret-rev-1", "APPROVED", 25)])
    p3["reviews"]["nodes"][0]["author"]["avatarUrl"] = av_rev
    p3["mergedBy"] = {"__typename": "User", "login": "secret-merger", "avatarUrl": av_merge}
    gql.updated[3] = p3

    # PR 4: merged by bot -> falls back to approving human reviewer avatar
    p4 = raw_pr(4, state="MERGED", merged=45, reviews=[("secret-rev-1", "APPROVED", 35)])
    p4["reviews"]["nodes"][0]["author"]["avatarUrl"] = av_rev
    p4["mergedBy"] = {"__typename": "Bot", "login": "github-actions[bot]",
                      "avatarUrl": "https://avatars.githubusercontent.com/in/15368?v=4"}
    gql.updated[4] = p4

    # PR 5: substantial comment with avatar + untrusted avatar on another PR is dropped
    cm = {"__typename": "IssueComment", "createdAt": iso(m(50)), "body": "x" * 90,
          "author": {"__typename": "User", "login": "secret-commenter", "avatarUrl": av_comment}}
    gql.open[5] = gql.updated[5] = raw_pr(5, timeline=[cm])

    p6 = raw_pr(6, reviews=[("secret-evil", "COMMENTED", 52)])
    p6["reviews"]["nodes"][0]["author"]["avatarUrl"] = "https://evil.example/a.png"
    gql.open[6] = gql.updated[6] = p6

    state = c.poll(force_full=True)
    text = json.dumps(state)
    for login in ("secret-rev-1", "secret-closer", "secret-merger", "secret-commenter", "secret-evil"):
        assert login not in text
    assert "evil.example" not in text

    by = {(e["number"], e["kind"]): e for e in state["feed"]}
    assert by[(1, "review_given")]["warden_avatar"] == av_rev
    assert by[(1, "review_given")]["review_state"] == "APPROVED"
    assert by[(2, "closed_with_reason")]["warden_avatar"] == av_close
    assert by[(3, "merged_after_review")]["warden_avatar"] == av_merge
    assert by[(4, "merged_after_review")]["warden_avatar"] == av_rev
    assert by[(5, "comment_given")]["warden_avatar"] == av_comment
    assert "warden_avatar" not in by[(6, "review_given")]
