"""Session poller: baseline snapshot, deltas, and state.json production.

The poller tracks a live review session:
  - at start, snapshot the set of open PRs (the baseline)
  - each poll, re-list open PRs and diff against the previous set; PRs that
    disappeared are fetched individually to record merged vs closed
  - review comments and issue comments are re-fetched with ?since=<start>
    each poll (idempotent, and a meeting's worth of comments is small)
  - the result is written atomically to state.json for the page to render

Pure computation is kept out of the IO paths so it can be unit tested.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone

from .queues import Enricher, build_queues
from .sessions import combine_history, load_history


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_time(text):
    """Parse 'now' or an ISO-ish timestamp ('2026-07-24 12:00 -0700')."""
    if text == "now":
        return utcnow()
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError(f"start time {text!r} needs a UTC offset, e.g. '2026-07-24 12:00 -0700'")
    return parsed


# ── fetching ─────────────────────────────────────────────────────────────────

def fetch_open_prs(gh, repo, limit=None):
    """List open PRs. Returns {number: summary}. Drafts are kept (flagged)."""
    prs = gh.paginate(f"/repos/{repo}/pulls", {"state": "open"})
    if limit:
        prs = prs[:limit]
    out = {}
    for pr in prs:
        out[pr["number"]] = {
            "number": pr["number"],
            "title": pr["title"],
            "author": (pr.get("user") or {}).get("login", ""),
            "draft": bool(pr.get("draft")),
            "created_at": pr["created_at"],
            "updated_at": pr["updated_at"],
            "head_sha": (pr.get("head") or {}).get("sha", ""),
        }
    return out


def fetch_pr_detail(gh, repo, number):
    """Single-PR fetch; includes additions/deletions and merge outcome."""
    pr = gh.get_json(f"/repos/{repo}/pulls/{number}")
    return {
        "number": pr["number"],
        "title": pr["title"],
        "author": (pr.get("user") or {}).get("login", ""),
        "loc": int(pr.get("additions") or 0) + int(pr.get("deletions") or 0),
        "merged": bool(pr.get("merged")),
        "merged_by": ((pr.get("merged_by") or {}).get("login") or ""),
        "closed_at": pr.get("closed_at") or pr.get("merged_at") or "",
    }


def fetch_session_comments(gh, repo, start):
    """All PR-related comments in the repo since session start.

    Two repo-wide endpoints cover it: review (diff) comments and issue
    comments. Issue comments are filtered to ones attached to PRs.
    Returns a list of {pr, author, created_at}.
    """
    since = {"since": iso(start), "sort": "created", "direction": "asc"}
    out = []
    for c in gh.paginate(f"/repos/{repo}/pulls/comments", dict(since)):
        pr_url = c.get("pull_request_url") or ""
        out.append({
            "pr": int(pr_url.rsplit("/", 1)[-1]) if pr_url else 0,
            "author": (c.get("user") or {}).get("login", ""),
            "created_at": c.get("created_at", ""),
        })
    for c in gh.paginate(f"/repos/{repo}/issues/comments", dict(since)):
        if "/pull/" not in (c.get("html_url") or ""):
            continue  # plain issue comment, not a PR
        issue_url = c.get("issue_url") or ""
        out.append({
            "pr": int(issue_url.rsplit("/", 1)[-1]) if issue_url else 0,
            "author": (c.get("user") or {}).get("login", ""),
            "created_at": c.get("created_at", ""),
        })
    return out


class ProfileCache:
    """GitHub profile display names + avatars, with config overrides."""

    def __init__(self, gh, display_names=None):
        self.gh = gh
        self.overrides = display_names or {}
        self._cache = {}

    def lookup(self, login):
        if not login:
            return {"display": "", "avatar": ""}
        if login not in self._cache:
            name, avatar = "", ""
            try:
                profile = self.gh.get_json(f"/users/{login}")
                name = profile.get("name") or ""
                avatar = profile.get("avatar_url") or ""
            except Exception:
                pass  # profile fetch is cosmetic; never fail the poll
            self._cache[login] = {"display": name or login, "avatar": avatar}
        entry = dict(self._cache[login])
        if login in self.overrides:
            entry["display"] = self.overrides[login]
        return entry


# ── pure computation ─────────────────────────────────────────────────────────

def crew_stats(comments, freed, mergers):
    """Per-person session stats from comment + freed-PR records. Unranked."""
    crew = {}

    def entry(login):
        return crew.setdefault(login, {"comments": 0, "prs_touched": set(), "merges": 0})

    for c in comments:
        if not c["author"]:
            continue
        e = entry(c["author"])
        e["comments"] += 1
        if c["pr"]:
            e["prs_touched"].add(c["pr"])
    for f in freed:
        if f.get("merged") and f.get("merged_by"):
            entry(f["merged_by"])["merges"] += 1

    out = {}
    for login, e in crew.items():
        out[login] = {
            "comments": e["comments"],
            "prs_touched": len(e["prs_touched"]),
            "merges": e["merges"],
            "merger": login in (mergers or []),
        }
    return out


def build_state(cfg, start, now, baseline_count, open_count, freed, comments, crew, profiles):
    """Assemble the state.json document."""
    freed_sorted = sorted(freed, key=lambda f: f.get("closed_at", ""), reverse=True)
    merged = [f for f in freed if f.get("merged")]
    closed = [f for f in freed if not f.get("merged")]
    crew_out = {}
    for login, stats in crew.items():
        crew_out[login] = {**profiles.lookup(login), **stats}
    return {
        "generated_at": iso(now),
        "repo": cfg.repo,
        "title": cfg.title,
        "session": {"start": iso(start), "elapsed_seconds": int((now - start).total_seconds())},
        "backlog": {
            "open_count": open_count,
            "baseline_count": baseline_count,
            "session_delta": open_count - baseline_count,
        },
        "freed": {"merged": len(merged), "closed": len(closed), "events": freed_sorted},
        "diff_cleared": sum(f.get("loc", 0) for f in freed),
        "comments": {
            "count": len(comments),
            "prs_touched": len({c["pr"] for c in comments if c["pr"]}),
        },
        "crew": crew_out,
        "queues": {"merge": [], "review": []},  # populated by queue heuristics
    }


def write_state_atomic(state, path):
    """Write state.json without ever exposing a torn file to the page."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".state-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=1)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ── the poller ───────────────────────────────────────────────────────────────

class Poller:
    def __init__(self, gh, cfg, start, limit=None):
        self.gh = gh
        self.cfg = cfg
        self.start = start
        self.limit = limit
        self.profiles = ProfileCache(gh, cfg.display_names)
        self.enricher = Enricher(gh, cfg.repo, cfg.required_checks)
        self.past_history = load_history(cfg.session_log_dir)
        self.baseline_count = None
        self.prev_open = None
        self.freed = []       # accumulated freed-PR records
        self._freed_numbers = set()

    def poll_once(self):
        now = utcnow()
        current = fetch_open_prs(self.gh, self.cfg.repo, self.limit)

        if self.prev_open is None:
            self.baseline_count = len(current)
        else:
            for number, summary in self.prev_open.items():
                if number in current or number in self._freed_numbers:
                    continue
                detail = fetch_pr_detail(self.gh, self.cfg.repo, number)
                self.freed.append(detail)
                self._freed_numbers.add(number)

        self.prev_open = current
        comments = fetch_session_comments(self.gh, self.cfg.repo, self.start)
        crew = crew_stats(comments, self.freed, self.cfg.mergers)
        state = build_state(
            self.cfg, self.start, now,
            self.baseline_count, len(current),
            self.freed, comments, crew, self.profiles,
        )
        entries = self.enricher.classify_all(current, self.cfg.thresholds, now)
        state["queues"] = build_queues(entries)
        state["history"] = combine_history(self.past_history, state)
        return state, current
