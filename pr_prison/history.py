"""Open-PR count history rebuilt from search counts.

open at t = (created <= t and open now) + (created <= t and closed > t)

Merged PRs are closed, so `closed:>t` covers merges too. A PR closed
before t and reopened after t is counted as open at t (rare; accepted).
"""

from __future__ import annotations

from datetime import timedelta

from .rules import iso


def open_at_queries(repo, t):
    stamp = iso(t)
    return (f"repo:{repo} is:pr created:<={stamp} is:open",
            f"repo:{repo} is:pr created:<={stamp} closed:>{stamp}")


def open_at(counts, repo, t):
    a, b = open_at_queries(repo, t)
    return counts[a] + counts[b]


def weekly_points(anchor, weeks):
    """`weeks` points, one week apart, the last one at anchor (oldest first)."""
    return [anchor - timedelta(days=7 * k) for k in range(weeks - 1, -1, -1)]


def history_anchor(now, global_start):
    """Weekly history ends at the global window start (or now, if earlier),
    floored to the day so it is rebuilt at most once a day before the window."""
    t = min(now, global_start)
    if t == global_start:
        return t
    return t.replace(hour=0, minute=0, second=0, microsecond=0)


def rebuild_weekly(count_fn, repos, anchor, weeks):
    """count_fn(list of search strings) -> {query: count}. Returns {repo: [{t, open}]}."""
    points = weekly_points(anchor, weeks)
    queries = [q for repo in repos for t in points for q in open_at_queries(repo, t)]
    counts = count_fn(queries)
    return {repo: [{"t": iso(t), "open": open_at(counts, repo, t), "source": "weekly"} for t in points]
            for repo in repos}
