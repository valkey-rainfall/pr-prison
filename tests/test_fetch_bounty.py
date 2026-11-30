"""Fetch helpers for bounties and comment markers (fake GraphQL)."""

from datetime import datetime, timedelta, timezone

from pr_prison.fetch import classify_threads, fetch_pr_files, fetch_review_times, has_marker, parse_event

T = datetime(2026, 11, 1, tzinfo=timezone.utc)
USER = {"__typename": "User", "login": "rev"}


def page(nodes, count=None, more=False):
    return {"search": {"issueCount": len(nodes) if count is None else count,
                       "pageInfo": {"hasNextPage": more, "endCursor": "c" if more else None}, "nodes": nodes}}


def pr_node(n, reviews, author="auth"):
    return {"number": n, "repository": {"nameWithOwner": "o/x"}, "author": {"__typename": "User", "login": author},
            "reviews": {"nodes": reviews}}


def rv(who, at, state="COMMENTED", kind="User"):
    return {"state": state, "submittedAt": at, "author": {"__typename": kind, "login": who}}


class SplitGQL:
    """Answers a review-times search; ranges longer than 10 days report
    more than 1000 results, so the fetcher must split them."""

    def __init__(self):
        self.queries = []

    def execute(self, query, variables):
        q = variables["q"]
        self.queries.append((q, variables.get("after")))
        lo, hi = q.split("updated:")[1].split("..")
        span = datetime.fromisoformat(hi.replace("Z", "+00:00")) - datetime.fromisoformat(lo.replace("Z", "+00:00"))
        if span > timedelta(days=10):
            return page([], count=1001)
        if variables.get("after") is None:
            return page([pr_node(len(self.queries), [rv("rev", lo), rv("auth", lo), rv("bot[bot]", lo, kind="Bot"),
                                                     rv("rev2", lo, state="PENDING")])], more=True)
        return page([None, {"x": 1}])


def test_review_times_split_ranges_and_keep_only_qualifying_reviews():
    gql = SplitGQL()
    out = fetch_review_times(gql, ["o/x", "o/y"], T, T + timedelta(days=40), {"coderabbitai"})
    assert gql.queries[0][0].startswith("repo:o/x repo:o/y is:pr updated:2026-11-01T00:00:00Z..")
    assert len(out) == 4                                  # 40 days -> four 10-day ranges
    assert all(repo == "o/x" and len(times) == 1 for repo, _, times in out)
    assert sum(1 for _, after in gql.queries if after == "c") == 4   # each small range read to its last page


def test_pr_files():
    class G:
        calls = 0

        def execute(self, query, variables):
            G.calls += 1
            return {"nodes": [None, {"id": "A", "headRefOid": "h1", "files": {
                "totalCount": 3, "nodes": [{"path": "a.c", "additions": 3, "deletions": 1}, None]}},
                {"id": "B", "headRefOid": "h2", "files": {"totalCount": 0, "nodes": []}}]}

    got = fetch_pr_files(G(), ["A", "B", "A", ""], batch=1)
    assert got == {"A": {"head": "h1", "files": [["a.c", 4]], "complete": False},
                   "B": {"head": "h2", "files": [], "complete": True}}
    assert G.calls == 2


def test_markers_are_kept_as_a_flag_only():
    assert has_marker("hello [auto] bot", ("[auto]",)) and not has_marker(None, ("[auto]",))
    e = parse_event({"__typename": "IssueComment", "createdAt": "2026-11-30T10:00:00Z",
                     "body": "ping [auto]", "author": USER}, ("[auto]",))
    assert e["marker_match"] is True and "body" not in e
    reply = {"body": "x [auto]", "replyTo": {"author": USER}}
    assert classify_threads({"comments": {"totalCount": 1, "nodes": [reply]}}, set(), ("[auto]",))["marker_match"]
