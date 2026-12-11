"""GraphQL queries and parsers: raw GitHub nodes -> small normalized dicts.

The full snapshot of open PRs and the updated:>= delta search select the
same PR fields (PR_FIELDS), so both produce the same record:

    id, number, repo, title, state, draft, created_at, updated_at, merged_at,
    closed_at, author, labels, mergeable, review_decision, ci,
    last_commit_at, last_commit_author, last_commit_merge, head_oid, size,
    truncated {reviews, timeline},
    reviews [{id, author, author_type, state, at, body_len, inline, commit}],
    events  [{type, at, actor, actor_type, label?, reason?, merge?,
              body_len?, suggestion?, marker_match?}]

event types: labeled, unlabeled, closed, reopened, comment, push, commit.
"push" is a force push (rebase) of the head branch. A "commit" event has
the commit author's GitHub login as actor ("" when the git author has no
GitHub account) and merge=True for a merge-from-base headline.

Comment and review bodies are reduced to a length (comments: without
quoted lines) and a has-suggestion flag at parse time; no body text is
kept in memory, the cache or state.json. size = additions + deletions.
marker_match: the comment contains one of the configured
bot_comment_markers, case-insensitive (computed at fetch time; only the
flag is kept). text_hash: a short hash of the normalized comment text
(template detection); the text itself is not kept.

Thread replies: whether a review's inline comments are replies (and in
whose thread) is not in PR_FIELDS, because `replyTo` there costs 14
points per page instead of 1. fetch_review_threads looks it up by review
id for the few reviews that need it, with the reply bodies reduced the
same way (about 1 point per 100 reviews, body included; measured
2026-11-30).
"""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta

from .gql import RATE_FIELDS
from .rules import is_bot, iso

# commit.author is a single GitActor, so it is free. authors(first: 1)
# is a connection and costs 26 points per page of 25 PRs (measured
# 2026-11-30), so it is not used.
_COMMIT_WHO = "messageHeadline author { user { login } }"
REVIEW_CAP = 50
TIMELINE_CAP = 100
SEARCH_CAP = 1000

PR_FIELDS = """
  id number title state isDraft createdAt updatedAt mergedAt closedAt
  mergeable reviewDecision additions deletions
  repository { nameWithOwner }
  author { __typename login }
  mergedBy { __typename login avatarUrl(size: 160) }
  labels(first: 30) { nodes { name } }
  commits(last: 1) { nodes { commit { oid committedDate %s statusCheckRollup { state } } } }
  reviews(last: %d) {
    totalCount
    nodes { id state submittedAt body comments { totalCount } commit { oid } author { __typename login avatarUrl(size: 160) } }
  }
  timelineItems(last: %d, itemTypes: [LABELED_EVENT, UNLABELED_EVENT, CLOSED_EVENT, REOPENED_EVENT,
                                       ISSUE_COMMENT, HEAD_REF_FORCE_PUSHED_EVENT, PULL_REQUEST_COMMIT]) {
    filteredCount
    nodes {
      __typename
      ... on LabeledEvent { createdAt label { name } actor { __typename login avatarUrl(size: 160) } }
      ... on UnlabeledEvent { createdAt label { name } actor { __typename login } }
      ... on ClosedEvent { createdAt stateReason actor { __typename login avatarUrl(size: 160) } }
      ... on ReopenedEvent { createdAt actor { __typename login } }
      ... on IssueComment { createdAt body author { __typename login avatarUrl(size: 160) } }
      ... on HeadRefForcePushedEvent { createdAt actor { __typename login } }
      ... on PullRequestCommit { commit { committedDate %s } }
    }
  }
""" % (_COMMIT_WHO, REVIEW_CAP, TIMELINE_CAP, _COMMIT_WHO)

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


def _avatar(actor):
    """GitHub avatar URL (numeric user id, never a login), or empty string."""
    url = ((actor or {}).get("avatarUrl")) or ""
    return url if url.startswith("https://avatars.githubusercontent.com/") else ""


def _labels(node):
    return sorted(l["name"] for l in ((node.get("labels") or {}).get("nodes") or []) if l)


MERGE_HEADLINES = ("Merge branch ", "Merge remote-tracking branch ")


def is_merge_headline(headline):
    """A merge-from-base commit ("Update branch" button or a local merge)."""
    return (headline or "").startswith(MERGE_HEADLINES)


SUGGESTION_FENCE = "```suggestion"


def _has_suggestion(lines):
    """True when a suggestion block holds at least one non-blank line.
    An unclosed block runs to the end of the text."""
    inside = False
    for line in lines:
        stripped = line.strip()
        if not inside:
            inside = stripped.startswith(SUGGESTION_FENCE)
        elif stripped.startswith("```"):
            inside = False
        elif stripped:
            return True
    return False


def measure_comment(body):
    """(length without quoted lines, has a non-empty suggestion block).
    Quoted lines start with '>' (after leading spaces). Only these two
    facts are kept; the text itself is dropped."""
    lines = (body or "").splitlines()
    own = "\n".join(line for line in lines if not line.lstrip().startswith(">"))
    return len(own.strip()), _has_suggestion(lines)


def has_marker(body, markers):
    """Does the text contain one of the markers (case-insensitive
    substring)? Only this flag is kept."""
    text = (body or "").lower()
    return any(m.lower() in text for m in markers)


_MENTION = re.compile(r"@[\w-]+")
_DIGITS = re.compile(r"\d+")
_SPACE = re.compile(r"\s+")


def text_hash(body, markers=()):
    """16 hex chars of sha256 over the normalized text: quoted lines and
    lines with a bot_comment_markers string removed, @mentions and
    numbers removed, lower case, spaces collapsed. Two copies of one
    template on different PRs get the same hash; the text is not kept."""
    own = "\n".join(line for line in (body or "").splitlines()
                    if not line.lstrip().startswith(">") and not has_marker(line, markers))
    norm = _SPACE.sub(" ", _DIGITS.sub("", _MENTION.sub("", own.lower()))).strip()
    return hashlib.sha256(norm.encode()).hexdigest()[:16]


def _commit_login(commit):
    return (((commit.get("author") or {}).get("user")) or {}).get("login") or ""


def _total(conn):
    return int((conn or {}).get("totalCount") or 0)


def parse_review(r):
    out = {
        "id": r.get("id") or "",
        "author": _login(r.get("author")),
        "author_type": _type(r.get("author")),
        "state": r.get("state") or "",
        "at": r["submittedAt"],
        "body_len": len((r.get("body") or "").strip()),
        "inline": _total(r.get("comments")),
        "commit": ((r.get("commit") or {}).get("oid")) or "",
    }
    avatar = _avatar(r.get("author"))
    if avatar:
        out["avatar_url"] = avatar
    return out


def parse_event(item, markers=()):
    """One timeline node -> event dict, or None when it is not kept."""
    kind = item.get("__typename")
    actor = item.get("actor") or item.get("author")
    base = {"actor": _login(actor), "actor_type": _type(actor)}
    avatar = _avatar(actor)
    if avatar:
        base["avatar_url"] = avatar
    if kind in ("LabeledEvent", "UnlabeledEvent"):
        return {"type": "labeled" if kind == "LabeledEvent" else "unlabeled", "at": item["createdAt"],
                "label": ((item.get("label") or {}).get("name")) or "", **base}
    if kind == "ClosedEvent":
        return {"type": "closed", "at": item["createdAt"], "reason": item.get("stateReason") or "", **base}
    if kind == "ReopenedEvent":
        return {"type": "reopened", "at": item["createdAt"], **base}
    if kind == "IssueComment":
        length, suggestion = measure_comment(item.get("body"))
        if not (item.get("body") or "").strip():
            return None
        return {"type": "comment", "at": item["createdAt"], "body_len": length, "suggestion": suggestion,
                "marker_match": has_marker(item.get("body"), markers), "text_hash": text_hash(item.get("body"), markers),
                **base}
    if kind == "HeadRefForcePushedEvent":
        return {"type": "push", "at": item["createdAt"], **base}
    if kind == "PullRequestCommit":
        commit = item.get("commit") or {}
        if not commit.get("committedDate"):
            return None
        return {"type": "commit", "at": commit["committedDate"], "actor": _commit_login(commit),
                "actor_type": "", "merge": is_merge_headline(commit.get("messageHeadline"))}
    return None


def parse_pr(node, markers=()):
    commits = ((node.get("commits") or {}).get("nodes") or [])
    head = (commits[-1].get("commit") or {}) if commits else {}
    rollup = head.get("statusCheckRollup") or {}
    review_conn = node.get("reviews") or {}
    timeline_conn = node.get("timelineItems") or {}
    review_nodes = [r for r in (review_conn.get("nodes") or []) if r]
    timeline_nodes = [i for i in (timeline_conn.get("nodes") or []) if i]
    # PENDING reviews have no submittedAt
    reviews = [parse_review(r) for r in review_nodes if r.get("submittedAt")]
    events = [e for e in (parse_event(i, markers) for i in timeline_nodes) if e]
    out = {
        "id": node.get("id") or "",
        "number": node["number"],
        "repo": ((node.get("repository") or {}).get("nameWithOwner")) or "",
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
        "last_commit_author": _commit_login(head),
        "last_commit_merge": is_merge_headline(head.get("messageHeadline")),
        "head_oid": head.get("oid") or "",
        "size": int(node.get("additions") or 0) + int(node.get("deletions") or 0),
        # N1: more items exist than the connection returned; old reviews
        # or events may be missing from this record.
        "truncated": {"reviews": _total(review_conn) > len(review_nodes),
                      # filteredCount: items of the selected types only
                      "timeline": int(timeline_conn.get("filteredCount") or 0) > len(timeline_nodes)},
        "reviews": reviews,
        "events": events,
    }
    merged_by = node.get("mergedBy")
    if merged_by:
        out["merged_by"] = _login(merged_by)
        out["merged_by_type"] = _type(merged_by)
        avatar = _avatar(merged_by)
        if avatar:
            out["merged_by_avatar"] = avatar
    return out


# -- fetchers -------------------------------------------------------------

def fetch_open_prs(gql, repo, page_size=25, markers=()):
    """All open PRs of one repo. Returns (total_count, [PR record])."""
    owner, name = repo.split("/", 1)
    out, after, total = [], None, 0
    while True:
        data = gql.execute(OPEN_PRS_QUERY, {"owner": owner, "name": name, "n": page_size, "after": after})
        conn = data["repository"]["pullRequests"]
        total = conn["totalCount"]
        out.extend(parse_pr(n, markers) for n in conn["nodes"] if n)
        if not conn["pageInfo"]["hasNextPage"]:
            return total, out
        after = conn["pageInfo"]["endCursor"]


def search_query_updated_since(repos, since_iso):
    """One search for one repo or several (repo: qualifiers are ORed).
    sort:updated-asc keeps paging stable while new updates arrive."""
    repos = [repos] if isinstance(repos, str) else list(repos)
    scope = " ".join(f"repo:{r}" for r in repos)
    return f"{scope} is:pr updated:>={since_iso} sort:updated-asc"


def fetch_updated_prs(gql, repos, since_iso, page_size=25, max_pages=60, markers=()):
    """(issue_count, [PR record]) for every PR of one repo or several
    updated at or after since_iso. Each record has its `repo`.

    Search returns at most SEARCH_CAP results; the caller reports an error
    when issue_count is above it (N2). Fine for one repo over about a week
    (about 350 updated PRs in 8 days, measured 2026-11-30).
    """
    query = search_query_updated_since(repos, since_iso)
    out, after, count = [], None, 0
    for _ in range(max_pages):
        data = gql.execute(DETAIL_SEARCH_QUERY, {"q": query, "n": page_size, "after": after})
        conn = data["search"]
        count = conn.get("issueCount") or 0
        out.extend(parse_pr(n, markers) for n in conn["nodes"] if n and "number" in n)
        if not conn["pageInfo"]["hasNextPage"]:
            break
        after = conn["pageInfo"]["endCursor"]
    return count, out


REVIEW_THREADS_QUERY = """
query($ids: [ID!]!) {
  %s
  nodes(ids: $ids) {
    ... on PullRequestReview {
      id
      comments(first: %d) { totalCount nodes { body replyTo { author { __typename login } } } }
    }
  }
}
"""
THREAD_COMMENTS = 20


def classify_threads(node, bots, markers=()):
    """{kind, len, suggestion, marker_match} for one looked-up review.

    kind: "new" when the review opens at least one new inline thread (or
    its comments could not all be read), "human" when every inline
    comment is a reply and at least one is in a human's thread, "bot"
    when every inline comment is a reply in a bot's thread. len and
    suggestion describe the longest reply (rules.is_substantial);
    marker_match: a reply contains a bot_comment_markers string."""
    conn = node.get("comments") or {}
    nodes = [c for c in (conn.get("nodes") or []) if c]
    sizes = [measure_comment(c.get("body")) for c in nodes]
    out = {"kind": "new", "len": max((n for n, _ in sizes), default=0),
           "suggestion": any(sug for _, sug in sizes),
           "marker_match": any(has_marker(c.get("body"), markers) for c in nodes)}
    # shortcut: a review with more than THREAD_COMMENTS inline comments is
    # treated as a normal review; page the comments if that ever matters.
    if not nodes or _total(conn) > len(nodes) or any(not c.get("replyTo") for c in nodes):
        return out
    owners = [c["replyTo"].get("author") for c in nodes]
    out["kind"] = "bot" if all(is_bot(_login(a), _type(a), bots) for a in owners) else "human"
    return out


def fetch_review_threads(gql, review_ids, bots, batch=100, markers=()):
    """{review id: {kind, len, suggestion, marker_match}} (see classify_threads)."""
    out = {}
    ids = list(dict.fromkeys(i for i in review_ids if i))
    query = REVIEW_THREADS_QUERY % (RATE_FIELDS, THREAD_COMMENTS)
    for start in range(0, len(ids), batch):
        data = gql.execute(query, {"ids": ids[start:start + batch]})
        for node in data.get("nodes") or []:
            if node and node.get("id"):
                out[node["id"]] = classify_threads(node, bots, markers)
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


# -- bounty data ---------------------------------------------------------------

PR_FILES_QUERY = """
query($ids: [ID!]!) {
  %s
  nodes(ids: $ids) {
    ... on PullRequest { id headRefOid files(first: 100) { totalCount nodes { path additions deletions } } }
  }
}
""" % RATE_FIELDS


def fetch_pr_files(gql, pr_ids, batch=50):
    """{PR node id: {head, files [[path, lines]], complete}}. Files past
    the first 100 are not listed (complete false; bounty.pr_files counts
    their lines in full)."""
    out = {}
    ids = list(dict.fromkeys(i for i in pr_ids if i))
    for start in range(0, len(ids), batch):
        data = gql.execute(PR_FILES_QUERY, {"ids": ids[start:start + batch]})
        for node in data.get("nodes") or []:
            if not node or not node.get("id"):
                continue
            conn = node.get("files") or {}
            files = [[f["path"], int(f.get("additions") or 0) + int(f.get("deletions") or 0)]
                     for f in conn.get("nodes") or [] if f]
            out[node["id"]] = {"head": node.get("headRefOid") or "", "files": files,
                               "complete": _total(conn) <= len(files)}
    return out


REVIEW_TIMES_QUERY = """
query($q: String!, $after: String) {
  %s
  search(query: $q, type: ISSUE, first: 100, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { number repository { nameWithOwner } author { __typename login }
            reviews(last: 100) { nodes { state submittedAt author { __typename login } } } } }
  }
}
""" % RATE_FIELDS


def _review_times_page(node, bots):
    """(repo, number, [times]) of qualifying reviews: submitted, by a
    human who is not the PR author. No login is returned."""
    author = _login(node.get("author"))
    times = [r["submittedAt"] for r in ((node.get("reviews") or {}).get("nodes") or [])
             if r and r.get("submittedAt") and r.get("state") != "PENDING"
             and not is_bot(_login(r.get("author")), _type(r.get("author")), bots)
             and _login(r.get("author")) != author]
    return ((node.get("repository") or {}).get("nameWithOwner")) or "", node["number"], times


def _search_range(repos, start, end):
    scope = " ".join(f"repo:{r}" for r in repos)
    return f"{scope} is:pr updated:{start}..{end}"


_MIN_SPLIT = timedelta(hours=1)


def fetch_review_times(gql, repos, start, end, bots):
    """[(repo, number, [review times])] for every PR of `repos` updated in
    [start, end] (datetimes). A range whose search has more than
    SEARCH_CAP results is split in two, so no PR is missed. reviews(last:
    100): a PR with more reviews loses its oldest ones, which only matter
    for very old court entries."""
    out, after = [], None
    query = _search_range(repos, iso(start), iso(end))
    while True:
        data = gql.execute(REVIEW_TIMES_QUERY, {"q": query, "after": after})
        conn = data["search"]
        if (conn.get("issueCount") or 0) > SEARCH_CAP and end - start > _MIN_SPLIT:
            mid = start + (end - start) / 2
            return (fetch_review_times(gql, repos, start, mid, bots)
                    + fetch_review_times(gql, repos, mid, end, bots))
        out.extend(_review_times_page(n, bots) for n in conn["nodes"] if n and "number" in n)
        if not conn["pageInfo"]["hasNextPage"]:
            return out
        after = conn["pageInfo"]["endCursor"]
