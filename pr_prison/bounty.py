"""Bounties: a point multiplier for hard and neglected PRs. Pure: no IO.

    effort     = clamp((log10(effective_lines) - 1) / 2, 0, 1),
                 + core_bonus when a changed file is in a core path, clamp 1
    neglect    = min(passed_over / k, neglect_cap)
    multiplier = 1 + effort * (1 + neglect)

effective_lines counts each changed file's additions + deletions, except
files matching the repo's `ignore` patterns (0) and `half` patterns (x
0.5). Patterns are fnmatch patterns ("*" also matches "/").
bounty.default_ignore patterns are ignored in every repo; apart from
those, a repo with no entry in bounty.repos counts every file in full.

passed_over: the number of OTHER distinct PRs, over every in-scope repo,
that got a qualifying review (a submitted review by a human who is not
that PR's author) since the neglect start: the LATEST of the PR entering
the reviewer's court (its creation, or the last author response after
the last feedback) and the last qualifying review on the PR itself. Any
human review means the PR got attention, so the clock restarts there
even when the turn stays with the reviewers (owner decision, as in the
calibration).

Only a PR in the reviewer's court gets a multiplier; needs_nudge PRs and
PRs in any other court get 1.0.
The defaults (K = 352, cap 2: multipliers stay in 1.0 - 4.0) were
calibrated on the Valkey backlog on 2026-11-30.
"""

from __future__ import annotations

import bisect
import math
from datetime import timedelta
from fnmatch import fnmatch

from .rules import REVIEW_STATES, author_activity_times, court_moves, is_human_other, ts

NO_BOUNTY = {"bounty": 1.0, "effort": 0.0, "neglect": 0.0}


def _clamp(x, low=0.0, high=1.0):
    return max(low, min(high, x))


def _matches(path, patterns):
    return any(fnmatch(path, p) for p in patterns)


def effective_lines(files, paths):
    """(weighted lines, touches a core path) for [(path, lines)]."""
    total, core = 0.0, False
    for path, lines in files:
        if _matches(path, paths["ignore"]):
            continue
        total += lines * (0.5 if _matches(path, paths["half"]) else 1.0)
        core = core or _matches(path, paths["core"])
    return total, core


def pr_files(pr):
    """[(path, lines)] of a PR record. Without a file list (not looked
    up yet) the PR's size counts as one file with an empty path. When the
    list is incomplete (more than 100 files), the lines not listed count
    in full as one more such file."""
    files = [(f[0], int(f[1])) for f in pr.get("files") or []]
    rest = int(pr.get("size") or 0) - sum(n for _, n in files)
    if pr.get("files") is None or (not pr.get("files_complete", True) and rest > 0):
        files.append(("", max(rest, 0)))
    return files


def effort(pr, paths, core_bonus):
    """Effort in [0, 1] for one PR record."""
    lines, core = effective_lines(pr_files(pr), paths)
    base = _clamp((math.log10(lines) - 1) / 2) if lines > 0 else 0.0
    return _clamp(base + (core_bonus if core else 0.0))


def qualifying_review_times(pr, bots):
    """Times (datetimes) of submitted reviews by a human non-author."""
    author = pr.get("author", "")
    return [ts(r["at"]) for r in pr.get("reviews") or []
            if r.get("state") in REVIEW_STATES and is_human_other(r.get("author"), r.get("author_type"), author, bots)]


class ReviewIndex:
    """Qualifying review times per PR key (rules: metrics.pr_key)."""

    def __init__(self, times_by_key):
        self.times = {k: sorted(ts(t) for t in v) for k, v in times_by_key.items() if v}
        self.lasts = sorted(v[-1] for v in self.times.values())

    def _reviewed(self, key, since, until):
        times = self.times.get(key) or []
        i = bisect.bisect_right(times, since)
        return i < len(times) and (until is None or times[i] < until)

    def passed_over(self, key, since, until=None):
        """Other PRs with a qualifying review in (since, until); until=None
        means up to now (uses the sorted last-review times)."""
        if until is None:
            count = len(self.lasts) - bisect.bisect_right(self.lasts, since)
        else:
            count = sum(1 for k in self.times if self._reviewed(k, since, until))
        return max(0, count - (1 if self._reviewed(key, since, until) else 0))

    def distinct_since(self, since):
        """PRs with a qualifying review after since."""
        return len(self.lasts) - bisect.bisect_right(self.lasts, since)


def measure_k(index, now, weeks=8):
    """K = distinct PRs reviewed in the last `weeks` weeks / 2 (rounded)."""
    count = index.distinct_since(now - timedelta(weeks=weeks))
    return count, max(1, round(count / 2))


def court_entry(pr, policy, at=None):
    """When the PR last entered the reviewer's court before `at`: its
    creation when no reviewer act ever handed it to the author, else the
    last author response after the last such act. None when the author
    has not responded since (the PR is not in the reviewer's court by a
    response; needs_nudge PRs are excluded anyway)."""
    activity, _ = author_activity_times(pr, policy.bots, at)
    moves = court_moves(pr, policy, activity, at)
    if not moves:
        return ts(pr["created_at"])
    after = [a for a in activity if a > moves[-1][0]]
    return after[-1] if after else None


def neglect_start(pr, policy, at=None):
    """The later of court_entry and the PR's last qualifying review
    before `at`; None when the PR has no court entry."""
    entry = court_entry(pr, policy, at)
    if entry is None:
        return None
    reviews = [t for t in qualifying_review_times(pr, policy.bots) if at is None or t < at]
    return max([entry] + reviews)


def bounty_for(pr, key, repo, turn, rules, index, at=None):
    """{bounty, effort, neglect} for a PR whose turn (rules.classify_turn
    result) is known, at time `at` (None = now). 1.0 unless the bounty is
    on and the PR is in the reviewer's court and not needs_nudge."""
    b = rules.bounty
    if not b.enabled or turn["turn"] != "reviewer" or turn["reason"] == "needs_nudge":
        return dict(NO_BOUNTY)
    e = effort(pr, b.effort_paths(repo), b.core_bonus)
    start = neglect_start(pr, rules.policy, ts(at) if at else None)
    passed = index.passed_over(key, start, ts(at) if at else None) if start is not None else 0
    n = min(passed / b.k, b.neglect_cap)
    return {"bounty": round(1 + e * (1 + n), 4), "effort": round(e, 4), "neglect": round(n, 4)}
