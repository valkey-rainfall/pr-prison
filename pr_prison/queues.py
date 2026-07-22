"""Queue heuristics: who should pick up which PR next.

Two queues are produced:
  - merge:  PRs closest to done, for people with write access. Tiers:
            "ship" (required approvals met, CI green) and "near"
            (some approvals, CI green, needs more review).
  - review: PRs genuinely waiting on a reviewer, for everyone else.

Waiting-on-author detection (prototype heuristic): a PR with a current
CHANGES_REQUESTED review is treated as the author's move and excluded
from both queues. Drafts and WIP-titled PRs are likewise excluded.

Enrichment (per-PR detail, reviews, check runs) is cached against the
PR's updated_at so steady-state polls only re-fetch PRs that changed.
CI state can change without bumping updated_at, so check runs get a
short TTL instead.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

REVIEW_STATES = {"APPROVED", "CHANGES_REQUESTED"}


# ── pure logic ───────────────────────────────────────────────────────────────

def summarize_reviews(reviews, author):
    """Collapse a review list to current per-reviewer state.

    Later reviews supersede earlier ones from the same reviewer; DISMISSED
    clears the reviewer's state; COMMENTED counts as activity but not as an
    opinion. The PR author's own reviews are ignored.
    """
    current = {}
    for review in reviews:
        login = ((review.get("user") or {}).get("login")) or ""
        if not login or login == author:
            continue
        state = review.get("state", "")
        if state in REVIEW_STATES:
            current[login] = state
        elif state == "DISMISSED":
            current.pop(login, None)
    approvals = sorted(l for l, s in current.items() if s == "APPROVED")
    blocked = sorted(l for l, s in current.items() if s == "CHANGES_REQUESTED")
    return {
        "approvals": approvals,
        "changes_requested": blocked,
        "has_any_review": bool(reviews),
    }


def ci_state(check_runs, required_checks):
    """'green', 'pending', 'red', or 'unknown' (no check runs reported)."""
    runs = check_runs or []
    if required_checks:
        wanted = set(required_checks)
        runs = [r for r in runs if r.get("name") in wanted]
        if len({r.get("name") for r in runs}) < len(wanted):
            return "pending"  # a required check hasn't been reported yet
    if not runs:
        return "unknown"
    ok = {"success", "neutral", "skipped"}
    worst = "green"
    for run in runs:
        if run.get("status") != "completed":
            worst = "pending" if worst != "red" else worst
        elif run.get("conclusion") not in ok:
            return "red"
    return worst


def is_wip(pr):
    title = pr.get("title", "").upper()
    return bool(pr.get("draft")) or title.startswith(("WIP", "[WIP]"))


def age_days(pr, now):
    created = datetime.fromisoformat(pr["created_at"].replace("Z", "+00:00"))
    return max(0, (now - created.astimezone(timezone.utc)).days)


def classify(pr, review_summary, ci, now, thresholds):
    """Attach queue/badge decisions to one enriched PR. Returns None if the
    PR is not actionable by the room (draft/WIP, or waiting on its author)."""
    if is_wip(pr):
        return None
    if review_summary["changes_requested"]:
        return None  # author's move

    approvals = len(review_summary["approvals"])
    needed = int(thresholds.get("approvals_to_ship", 2))
    loc = pr.get("loc", 0)
    days = age_days(pr, now)
    entry = {
        "number": pr["number"],
        "title": pr["title"],
        "author": pr.get("author", ""),
        "loc": loc,
        "age_days": days,
        "approvals": approvals,
    }

    if approvals >= 1 and ci == "green":
        entry["queue"] = "merge"
        if approvals >= needed:
            entry["tier"] = "ship"
            entry["badge"] = f"{'✓' * min(approvals, 3)} CI GREEN — SHIP"
        else:
            entry["tier"] = "near"
            entry["badge"] = f"{approvals}✓ · CI GREEN"
        return entry

    entry["queue"] = "review"
    small = loc <= int(thresholds.get("small_loc", 100))
    stale = days >= int(thresholds.get("stale_days", 30))
    dense = loc >= int(thresholds.get("dense_loc", 1000))
    if small and stale:
        entry["badge"], entry["tier"] = "SMALL+STALE", "small_stale"
    elif not review_summary["has_any_review"]:
        entry["badge"], entry["tier"] = "0 REVIEWS YET", "zero_reviews"
    elif dense:
        entry["badge"], entry["tier"] = f"DENSE +{loc:,}", "dense"
    elif stale:
        entry["badge"], entry["tier"] = "STALE", "stale"
    else:
        entry["badge"], entry["tier"] = "", "plain"
    return entry


_REVIEW_ORDER = {"small_stale": 0, "zero_reviews": 1, "dense": 2, "stale": 3, "plain": 4}


def build_queues(entries, max_each=8):
    """Split classified entries into sorted, capped queues."""
    merge = [e for e in entries if e and e["queue"] == "merge"]
    review = [e for e in entries if e and e["queue"] == "review"]
    merge.sort(key=lambda e: (e["tier"] != "ship", -e["approvals"], e["loc"]))
    review.sort(key=lambda e: (_REVIEW_ORDER[e["tier"]], -e["age_days"]))
    return {"merge": merge[:max_each], "review": review[:max_each]}


# ── enrichment with caching ──────────────────────────────────────────────────

class Enricher:
    def __init__(self, gh, repo, required_checks=None, ci_ttl_seconds=300):
        self.gh = gh
        self.repo = repo
        self.required_checks = required_checks or []
        self.ci_ttl = ci_ttl_seconds
        self._cache = {}     # number -> (updated_at, {loc, reviews_summary_input})
        self._ci_cache = {}  # head_sha -> (fetched_monotonic, state)

    def _detail_and_reviews(self, summary):
        number, key = summary["number"], summary["updated_at"]
        cached = self._cache.get(number)
        if cached and cached[0] == key:
            return cached[1]
        detail = self.gh.get_json(f"/repos/{self.repo}/pulls/{number}")
        reviews = self.gh.paginate(f"/repos/{self.repo}/pulls/{number}/reviews")
        data = {
            "loc": int(detail.get("additions") or 0) + int(detail.get("deletions") or 0),
            "reviews": reviews,
        }
        self._cache[number] = (key, data)
        return data

    def _ci(self, head_sha):
        cached = self._ci_cache.get(head_sha)
        if cached and time.monotonic() - cached[0] < self.ci_ttl:
            return cached[1]
        payload = self.gh.get_json(f"/repos/{self.repo}/commits/{head_sha}/check-runs")
        state = ci_state(payload.get("check_runs"), self.required_checks)
        self._ci_cache[head_sha] = (time.monotonic(), state)
        return state

    def classify_all(self, open_prs, thresholds, now):
        """Enrich + classify every open PR (dict from fetch_open_prs)."""
        entries = []
        for summary in open_prs.values():
            if is_wip(summary):
                continue  # skip before spending requests on it
            data = self._detail_and_reviews(summary)
            review_summary = summarize_reviews(data["reviews"], summary.get("author", ""))
            if review_summary["changes_requested"]:
                entries.append(None)
                continue  # author's move; skip the CI fetch too
            ci = "unknown"
            if len(review_summary["approvals"]) >= 1 and summary.get("head_sha"):
                ci = self._ci(summary["head_sha"])
            pr = dict(summary)
            pr["loc"] = data["loc"]
            entries.append(classify(pr, review_summary, ci, now, thresholds))
        return entries
