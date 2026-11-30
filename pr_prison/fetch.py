"""GraphQL queries and parsers: raw GitHub nodes -> small normalized dicts.

The full snapshot of open PRs and the updated:>= delta search select the
same PR fields (PR_FIELDS), so both produce the same record:

    number, title, state, draft, created_at, updated_at, merged_at,
    closed_at, author, labels, mergeable, review_decision, ci,
    last_commit_at,
    reviews [{author, author_type, state, at, substantive}],
    events  [{type, at, actor, actor_type, label?, reason?}]

event types: labeled, unlabeled, closed, reopened, comment, push.
"push" is a force push (rebase) of the head branch; plain pushes are
seen through last_commit_at and commit events.

Comment and review bodies are reduced to a boolean at parse time; no
body text is kept in memory, the cache or state.json.
"""

from __future__ import annotations

from .gql import RATE_FIELDS

PR_FIELDS = """
  number title state isDraft createdAt updatedAt mergedAt closedAt
  mergeable reviewDecision
  author { __typename login }
  labels(first: 30) { nodes { name } }
  commits(last: 1) { nodes { commit { committedDate statusCheckRollup { state } } } }
  reviews(last: 50) {
    nodes { state submittedAt body comments { totalCount } author { __typename login } }
  }
  timelineItems(last: 100, itemTypes: [LABELED_EVENT, UNLABELED_EVENT, CLOSED_EVENT, REOPENED_EVENT,
                                       ISSUE_COMMENT, HEAD_REF_FORCE_PUSHED_EVENT, PULL_REQUEST_COMMIT]) {
    nodes {
      __typename
      ... on LabeledEvent { createdAt label { name } actor { __typename login } }
      ... on UnlabeledEvent { createdAt label { name } actor { __typename login } }
      ... on ClosedEvent { createdAt stateReason actor { __typename login } }
      ... on ReopenedEvent { createdAt actor { __typename login } }
      ... on IssueComment { createdAt body author { __typename login } }
      ... on HeadRefForcePushedEvent { createdAt actor { __typename login } }
      ... on PullRequestCommit { commit { committedDate } }
    }
  }
"""

OPEN_PRS_QUERY = """
query($owner: String!, $name: String!, $n: Int!, $after: String) {
  %s
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: $n, after: $after) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes { %s }
    }
  }
}
""" % (RATE_FIELDS, PR_FIELDS)

DETAIL_SEARCH_QUERY = """
query($q: String!, $n: Int!, $after: String) {
  %s
  search(query: $q, type: ISSUE, first: $n, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { %s } }
  }
}
""" % (RATE_FIELDS, PR_FIELDS)

OPEN_COUNTS_QUERY_ITEM = """
  r%d: repository(owner: "%s", name: "%s") { pullRequests(states: OPEN) { totalCount } }"""

SEARCH_COUNT_ITEM = """
  s%d: search(query: "%s", type: ISSUE, first: 0) { issueCount }"""


def _login(actor):
    return ((actor or {}).get("login")) or ""


def _type(actor):
    return ((actor or {}).get("__typename")) or ""


def _labels(node):
    return sorted(l["name"] for l in ((node.get("labels") or {}).get("nodes") or []) if l)


def parse_pr(node):
    commits = ((node.get("commits") or {}).get("nodes") or [])
    head = (commits[-1].get("commit") or {}) if commits else {}
    rollup = head.get("statusCheckRollup") or {}
    reviews = []
    for r in ((node.get("reviews") or {}).get("nodes") or []):
        if not r or not r.get("submittedAt"):
            continue  # PENDING reviews have no submittedAt
        reviews.append({
            "author": _login(r.get("author")),
            "author_type": _type(r.get("author")),
            "state": r.get("state") or "",
            "at": r["submittedAt"],
            "substantive": bool((r.get("body") or "").strip())
                           or int(((r.get("comments") or {}).get("totalCount")) or 0) > 0,
        })
    events = []
    for item in ((node.get("timelineItems") or {}).get("nodes") or []):
        if not item:
            continue
        kind = item.get("__typename")
        actor = item.get("actor") or item.get("author")
        base = {"actor": _login(actor), "actor_type": _type(actor)}
        if kind in ("LabeledEvent", "UnlabeledEvent"):
            events.append({"type": "labeled" if kind == "LabeledEvent" else "unlabeled",
                           "at": item["createdAt"], "label": ((item.get("label") or {}).get("name")) or "",
                           **base})
        elif kind == "ClosedEvent":
            events.append({"type": "closed", "at": item["createdAt"], "reason": item.get("stateReason") or "",
                           **base})
        elif kind == "ReopenedEvent":
            events.append({"type": "reopened", "at": item["createdAt"], **base})
        elif kind == "IssueComment":
            if (item.get("body") or "").strip():
                events.append({"type": "comment", "at": item["createdAt"], **base})
        elif kind == "HeadRefForcePushedEvent":
            events.append({"type": "push", "at": item["createdAt"], **base})
        elif kind == "PullRequestCommit":
            at = ((item.get("commit") or {}).get("committedDate"))
            if at:
                events.append({"type": "commit", "at": at, "actor": "", "actor_type": ""})
    return {
        "number": node["number"],
        "title": node.get("title") or "",
        "state": node.get("state") or "",
        "draft": bool(node.get("isDraft")),
        "created_at": node["createdAt"],
        "updated_at": node.get("updatedAt"),
        "merged_at": node.get("mergedAt"),
        "closed_at": node.get("closedAt"),
        "author": _login(node.get("author")),
        "labels": _labels(node),
        "mergeable": node.get("mergeable") or "",
        "review_decision": node.get("reviewDecision") or "",
        "ci": rollup.get("state") or "",
        "last_commit_at": head.get("committedDate"),
        "reviews": reviews,
        "events": events,
    }


# -- fetchers -------------------------------------------------------------

def fetch_open_prs(gql, repo, page_size=25):
    """All open PRs of one repo. Returns (total_count, [PR record])."""
    owner, name = repo.split("/", 1)
    out, after, total = [], None, 0
    while True:
        data = gql.execute(OPEN_PRS_QUERY, {"owner": owner, "name": name, "n": page_size, "after": after})
        conn = data["repository"]["pullRequests"]
        total = conn["totalCount"]
        out.extend(parse_pr(n) for n in conn["nodes"] if n)
        if not conn["pageInfo"]["hasNextPage"]:
            return total, out
        after = conn["pageInfo"]["endCursor"]


def search_query_updated_since(repo, since_iso):
    # sort:updated-asc keeps paging stable while new updates arrive.
    return f"repo:{repo} is:pr updated:>={since_iso} sort:updated-asc"


def fetch_updated_prs(gql, repo, since_iso, page_size=25, max_pages=60):
    """PR records for every PR updated at or after since_iso.

    shortcut: search returns at most 1000 results; a window with more
    updated PRs than that is truncated. Fine for one repo over about a week.
    """
    query = search_query_updated_since(repo, since_iso)
    out, after = [], None
    for _ in range(max_pages):
        data = gql.execute(DETAIL_SEARCH_QUERY, {"q": query, "n": page_size, "after": after})
        conn = data["search"]
        out.extend(parse_pr(n) for n in conn["nodes"] if n and "number" in n)
        if not conn["pageInfo"]["hasNextPage"]:
            break
        after = conn["pageInfo"]["endCursor"]
    return out


def fetch_open_counts(gql, repos):
    """{repo: open PR count} for several repos in one query."""
    if not repos:
        return {}
    parts = [OPEN_COUNTS_QUERY_ITEM % (i, *r.split("/", 1)) for i, r in enumerate(repos)]
    data = gql.execute("query {\n  %s%s\n}" % (RATE_FIELDS, "".join(parts)))
    return {r: data[f"r{i}"]["pullRequests"]["totalCount"] for i, r in enumerate(repos)}


def fetch_search_counts(gql, queries, batch=20):
    """{query: issueCount} for many search strings, batched by alias."""
    out = {}
    queries = list(dict.fromkeys(queries))
    for start in range(0, len(queries), batch):
        chunk = queries[start:start + batch]
        parts = [SEARCH_COUNT_ITEM % (i, q.replace('"', '\\"')) for i, q in enumerate(chunk)]
        data = gql.execute("query {\n  %s%s\n}" % (RATE_FIELDS, "".join(parts)))
        for i, q in enumerate(chunk):
            out[q] = data[f"s{i}"]["issueCount"]
    return out

