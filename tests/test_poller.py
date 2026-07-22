import json
from datetime import timedelta

from pr_prison.config import Config
from pr_prison.poller import Poller, crew_stats, utcnow, write_state_atomic


class FakeGH:
    """Offline GitHub stub: two-poll session where PR 2 gets merged."""
    token = "fake"

    def __init__(self):
        self.open = []

    def paginate(self, path, params=None, **kwargs):
        if path.endswith("/pulls"):
            now = utcnow().isoformat()
            # draft=True so the enricher skips per-PR fetches
            return [{"number": n, "title": f"pr {n}", "user": {"login": f"u{n}"},
                     "draft": True, "created_at": now, "updated_at": now,
                     "head": {"sha": f"s{n}"}} for n in self.open]
        if "/pulls/comments" in path:
            return [{"pull_request_url": "api/pulls/1",
                     "user": {"login": "alice"}, "created_at": "t"}]
        if "/issues/comments" in path:
            return []
        return []

    def get_json(self, path, params=None):
        if path.endswith("/pulls/2"):
            return {"number": 2, "title": "pr 2", "user": {"login": "u2"},
                    "additions": 300, "deletions": 200, "merged": True,
                    "merged_by": {"login": "karthik"},
                    "closed_at": "2026-07-22T01:00:00Z"}
        if path.startswith("/users/"):
            return {"name": "", "avatar_url": ""}
        raise AssertionError(f"unexpected fetch: {path}")


def make_poller(tmp_path):
    cfg = Config(repo="x/y", mergers=["karthik"], session_log_dir=str(tmp_path / "sessions"))
    gh = FakeGH()
    return gh, Poller(gh, cfg, utcnow() - timedelta(minutes=30))


def test_baseline_and_delta(tmp_path):
    gh, poller = make_poller(tmp_path)
    gh.open = [1, 2, 3]
    state, _ = poller.poll_once()
    assert state["backlog"] == {"open_count": 3, "baseline_count": 3, "session_delta": 0}

    gh.open = [1, 3]
    state, _ = poller.poll_once()
    assert state["backlog"]["session_delta"] == -1
    assert state["freed"]["merged"] == 1 and state["freed"]["closed"] == 0
    assert state["diff_cleared"] == 500
    assert state["freed"]["events"][0]["number"] == 2


def test_freed_pr_not_double_counted(tmp_path):
    gh, poller = make_poller(tmp_path)
    gh.open = [1, 2]
    poller.poll_once()
    gh.open = [1]
    poller.poll_once()
    state, _ = poller.poll_once()  # PR 2 still gone; must not be re-fetched
    assert state["freed"]["merged"] == 1


def test_crew_attribution(tmp_path):
    gh, poller = make_poller(tmp_path)
    gh.open = [1, 2]
    poller.poll_once()
    gh.open = [1]
    state, _ = poller.poll_once()
    assert state["crew"]["karthik"]["merges"] == 1
    assert state["crew"]["karthik"]["merger"] is True
    assert state["crew"]["alice"]["comments"] == 1
    assert state["crew"]["alice"]["merger"] is False


def test_crew_stats_pure():
    comments = [{"pr": 10, "author": "a", "created_at": ""},
                {"pr": 10, "author": "a", "created_at": ""},
                {"pr": 12, "author": "a", "created_at": ""}]
    crew = crew_stats(comments, [], [])
    assert crew["a"] == {"comments": 3, "prs_touched": 2, "merges": 0, "merger": False}


def test_write_state_atomic(tmp_path):
    target = tmp_path / "state.json"
    write_state_atomic({"x": 1}, str(target))
    assert json.loads(target.read_text()) == {"x": 1}
    write_state_atomic({"x": 2}, str(target))
    assert json.loads(target.read_text()) == {"x": 2}
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith(".state-")]
    assert not leftovers
