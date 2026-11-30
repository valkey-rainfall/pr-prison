"""Mainline CI: status and per-run commit ranges for one push workflow.

REST cost per refresh: 1 call for the run list, plus 1 compare call for
each run not seen before (cached by run id, so each run is compared once).
"""

from __future__ import annotations

from .rules import commit_summary, ci_status, plan_commit_ranges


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
