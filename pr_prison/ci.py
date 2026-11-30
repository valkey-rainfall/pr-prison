"""Mainline CI: status and per-run commit ranges for one push workflow.

REST cost per refresh: 1 call for the run list, plus 1 compare call for
each run not seen before (cached by run id, so each run is compared once).
"""

from __future__ import annotations

import re

from .rules import iso, ts


# -- mainline CI ----------------------------------------------------------

PASS = {"success"}
NEUTRAL = {"cancelled", "skipped", "neutral", "stale", ""}


def ci_status(runs_newest_first, room_start, global_start):
    """Passing/failing from completed runs, ignoring cancelled/skipped ones.

    failure_began_at is the finish time of the oldest failing run in the
    current failure streak; exact is False when the streak runs past the
    runs we have, so it began even earlier.
    """
    decisive = [r for r in runs_newest_first if r.get("conclusion") not in NEUTRAL]
    if not decisive:
        return {"state": "unknown", "latest_at": None, "failure_began_at": None,
                "failure_began_exact": None, "failure_after_room_start": None,
                "failure_after_global_start": None}
    latest = decisive[0]
    if latest["conclusion"] in PASS:
        return {"state": "passing", "latest_at": latest.get("finished_at") or latest.get("at"),
                "failure_began_at": None, "failure_began_exact": None,
                "failure_after_room_start": False, "failure_after_global_start": False}
    began, exact = None, False
    for r in decisive:
        if r["conclusion"] in PASS:
            exact = True
            break
        began = ts(r.get("finished_at") or r.get("at"))
    return {
        "state": "failing",
        "latest_at": latest.get("finished_at") or latest.get("at"),
        "failure_began_at": iso(began),
        "failure_began_exact": exact,
        "failure_after_room_start": bool(exact and began >= room_start),
        "failure_after_global_start": bool(exact and began >= global_start),
    }


SUPERSEDED = {"cancelled", "skipped"}
PR_REF = re.compile(r"\(#(\d+)\)")


def commit_summary(sha, message):
    first = (message or "").splitlines()[0] if message else ""
    m = PR_REF.findall(first)
    return {"sha": sha[:10], "title": first[:200], "pr": int(m[-1]) if m else None}


def plan_commit_ranges(runs_oldest_first):
    """Decide which commit range each run newly covers.

    A run covers the commits after the head of the nearest earlier run
    that actually tested something (not cancelled or skipped) up to its
    own head. A cancelled or skipped run covers nothing itself; its
    commits move to the next run that is not cancelled. Returns a list of
    (run, base_sha or None, superseded_run_ids) in the input order. The
    oldest run has no base and gets None.
    """
    plan = []
    base = None
    pending_superseded = []
    for run in runs_oldest_first:
        if run.get("conclusion") in SUPERSEDED:
            plan.append((run, None, []))
            pending_superseded.append(run["id"])
            continue
        plan.append((run, base, list(pending_superseded)))
        pending_superseded = []
        base = run["head_sha"]
    return plan


def parse_run(r):
    status = r.get("status") or ""
    return {
        "id": r["id"],
        "status": status,
        "conclusion": (r.get("conclusion") or "") if status == "completed" else "",
        "started_at": r.get("run_started_at") or r.get("created_at"),
        "finished_at": r.get("updated_at") if status == "completed" else None,
        "head_sha": r.get("head_sha") or "",
        "html_url": r.get("html_url") or "",
    }


def fetch_runs(rest, repo, workflow, branch, per_page=30):
    """Newest first; all statuses, so in-progress runs are included."""
    payload = rest.get_json(f"/repos/{repo}/actions/workflows/{workflow}/runs",
                            {"branch": branch, "event": "push", "per_page": per_page})
    return [parse_run(r) for r in payload.get("workflow_runs") or []]


def make_compare(rest, repo, cap):
    def compare(base, head):
        payload = rest.get_json(f"/repos/{repo}/compare/{base}...{head}")
        commits = payload.get("commits") or []          # oldest first, max 250
        total = int(payload.get("total_commits") or len(commits))
        kept = commits[-cap:]
        return {
            "commits": [commit_summary(c["sha"], (c.get("commit") or {}).get("message")) for c in kept],
            "total_commits": total,
            "truncated": total > len(kept),
        }
    return compare


def build_ci(runs_newest_first, compare, run_cache, keep, room_start, global_start):
    """runs_newest_first: parse_run dicts. compare(base, head) -> range dict.
    run_cache: {"<run id>:<base>": range dict}, updated in place.
    keep: number of completed runs to show (in-progress runs are extra)."""
    oldest_first = list(reversed(runs_newest_first))
    plan = plan_commit_ranges(oldest_first)

    shown_ids = set()
    completed = 0
    for r in runs_newest_first:
        if r["status"] != "completed":
            shown_ids.add(r["id"])
        elif completed < keep:
            shown_ids.add(r["id"])
            completed += 1

    out = []
    for run, base, superseded in plan:
        if run["id"] not in shown_ids:
            continue
        entry = dict(run)
        if run.get("conclusion") in ("cancelled", "skipped"):
            entry.update({"commits": [], "total_commits": 0, "range_known": True,
                          "superseded_by_later_run": True})
        elif base is None:
            entry.update({"commits": [], "total_commits": None, "range_known": False})
        else:
            key = f"{run['id']}:{base}"
            if key not in run_cache:
                run_cache[key] = compare(base, run["head_sha"])
            rng = run_cache[key]
            entry.update({"commits": rng["commits"], "total_commits": rng["total_commits"],
                          "truncated": rng.get("truncated", False), "range_known": True})
        entry["base_sha"] = base
        entry["absorbed_runs"] = superseded
        entry["covers_multiple_commits"] = bool(entry.get("total_commits") and entry["total_commits"] > 1)
        out.append(entry)
    out.reverse()  # newest first for display

    # Drop cache entries for runs that fell out of the list.
    live = {f"{run['id']}:{base}" for run, base, _ in plan}
    for key in list(run_cache):
        if key not in live:
            del run_cache[key]

    completed_runs = [dict(r, at=r["finished_at"]) for r in runs_newest_first if r["status"] == "completed"]
    return {"status": ci_status(completed_runs, room_start, global_start), "runs": out}
