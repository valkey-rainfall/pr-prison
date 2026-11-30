"""Collector: GraphQL polling, a persistent cache, and state.json output.

Schedule (see config.poll):
  - delta every delta_seconds: search `updated:>=<last poll - overlap>`
    and merge the changed PRs into the cache (about 1 point)
  - full snapshot every snapshot_seconds: all open PRs of the primary
    repo, 25 per page (about 21 points for 518 PRs), open counts for the
    secondary repos (1 point), and a 30 minute repair delta
  - secondary delta every poll: one search over all secondary repos
    (about 1 point), with a 30 minute repair pass every
    secondary_snapshot_seconds; these PRs feed points and levels only
  - CI every ci_seconds: 1 REST call, plus 1 compare call per new run
  - weekly history for secondary repos: rebuilt at most once a day
    before the global window, then frozen (2 search counts per point,
    batched 20 per query)

The cache file (config.cache_file) keeps PR records, the delta
watermark, sampled series, reached levels, counted PRs, weekly history
and CI commit ranges, so a restart loses nothing and refetches little.
It holds no token and no comment text.

Thread replies (S1): after each fetch, new COMMENTED reviews with an
empty body and inline comments are looked up by id (fetch_review_threads,
about 1 point per 100 reviews). The answer is cached by review id,
because a submitted review does not change, and copied onto the review
records as `thread`, `reply_len` and `reply_suggestion`.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

from . import ci as ci_mod
from .assignments import load_assignments
from .config import parse_time  # noqa: F401  (re-exported for callers)
from .fetch import (
    SEARCH_CAP,
    fetch_open_counts,
    fetch_open_prs,
    fetch_review_threads,
    fetch_search_counts,
    fetch_updated_prs,
)
from .history import history_anchor, rebuild_weekly
from .metrics import build_state, data_floor, windows_of
from .rules import is_reply_candidate, iso, ts

CACHE_VERSION = 5


def utcnow():
    return datetime.now(timezone.utc)


def write_json_atomic(obj, path, indent=1):
    """Write JSON without ever exposing a torn file to a reader."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".state-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=indent)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


write_state_atomic = write_json_atomic


def windows_key(cfg):
    return "|".join(f"{n}:{iso(s)}:{iso(e)}" for n, s, e in windows_of(cfg)) + f"|{cfg.primary_repo}"


def empty_persisted():
    """Per-window state that must never go back down, and the series."""
    return {"series": {}, "levels": {}, "counted": {}, "scored": {}, "points_series": {}, "victories": {}}


def empty_cache(cfg):
    return {"version": CACHE_VERSION, "windows_key": windows_key(cfg), "repo": cfg.primary_repo,
            "sync": {}, "details": {}, "secondary_details": {}, "threads": {},
            "persisted": empty_persisted(),
            "weekly": None, "ci_ranges": {}, "secondary_counts": {}}


def load_cache(cfg, path):
    try:
        with open(path) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        return empty_cache(cfg)
    if cache.get("version") != CACHE_VERSION or cache.get("repo") != cfg.primary_repo:
        return empty_cache(cfg)
    if cache.get("windows_key") != windows_key(cfg):
        # New window times (for example a rehearsal): series, levels and
        # counted sets belong to the old windows. PR records stay valid.
        cache["windows_key"] = windows_key(cfg)
        cache["persisted"] = empty_persisted()
        cache["weekly"] = None
    return cache


class Collector:
    def __init__(self, cfg, gql, rest, cache_path=None, clock=utcnow):
        self.cfg = cfg
        self.gql = gql
        self.rest = rest
        self.clock = clock
        self.cache_path = cache_path or cfg.cache_file
        self.cache = load_cache(cfg, self.cache_path)
        self.details = {int(n): pr for n, pr in self.cache["details"].items()}
        self.secondary = {repo: {int(n): pr for n, pr in (self.cache["secondary_details"].get(repo) or {}).items()}
                          for repo in cfg.secondary_repos}
        self.open_prs = None          # {number: record}; None until the first snapshot
        self.ci = None
        self.last_snapshot = None
        self.last_ci = None
        self.errors = []

    # -- steps -------------------------------------------------------------

    def snapshot(self, now):
        total, prs = fetch_open_prs(self.gql, self.cfg.primary_repo, self.cfg.poll["page_size"])
        if len(prs) != total:
            self._error("open PR snapshot", f"read {len(prs)} open PRs, GitHub reports {total}")
        self.open_prs = {p["number"]: p for p in prs}
        try:
            self.cache["secondary_counts"] = fetch_open_counts(self.gql, self.cfg.secondary_repos)
        except Exception as e:  # noqa: BLE001 - one failed part must not stop the poll
            self._error("secondary open counts", e)
        self._weekly(now)
        self.last_snapshot = now

    def _since(self, sync, now, lookback):
        """Search start for one sync group (its coverage and watermark)."""
        floor = data_floor(self.cfg)
        overlap = timedelta(seconds=self.cfg.poll["overlap_seconds"])
        coverage, watermark = ts(sync.get("coverage_from")), ts(sync.get("watermark"))
        if coverage is None or coverage > floor or watermark is None:
            sync["coverage_from"] = iso(min(floor, now - overlap))
            return min(floor, now - overlap)
        if lookback is not None:
            return min(watermark - overlap, now - lookback)
        return watermark - overlap

    def _search(self, repos, since, what):
        count, prs = fetch_updated_prs(self.gql, repos, iso(since), self.cfg.poll["page_size"])
        if count > SEARCH_CAP:
            self._error(what, f"{count} PRs updated since {iso(since)}; search returns at most "
                              f"{SEARCH_CAP}, so some updates are missing")
        return prs

    def delta(self, now, lookback=None):
        """Fetch primary-repo PRs updated since the watermark (or since the
        data floor on first run, or `lookback` before now for a repair pass)."""
        sync = self.cache["sync"].setdefault("primary", {})
        prs = self._search(self.cfg.primary_repo, self._since(sync, now, lookback), "updated PR search")
        for pr in prs:
            self.details[pr["number"]] = pr
            if self.open_prs is not None:
                if pr["state"] == "OPEN":
                    self.open_prs[pr["number"]] = pr
                else:
                    self.open_prs.pop(pr["number"], None)
        sync["watermark"] = iso(now)
        return len(prs)

    def secondary_delta(self, now, lookback=None):
        """Same for every secondary repo, in one search (repo: qualifiers
        are ORed): about 1 point per poll. Their PRs only feed points."""
        if not self.cfg.secondary_repos:
            return 0
        sync = self.cache["sync"].setdefault("secondary", {})
        prs = self._search(self.cfg.secondary_repos, self._since(sync, now, lookback), "updated PR search (secondary)")
        for pr in prs:
            if pr.get("repo") in self.secondary:
                self.secondary[pr["repo"]][pr["number"]] = pr
        sync["watermark"] = iso(now)
        if lookback is not None:
            sync["last_repair"] = iso(now)
        return len(prs)

    def lookup_threads(self):
        """S1: look up thread replies for reviews not seen before, then
        copy the cached answer onto every review record."""
        records = list(self.details.values()) + list((self.open_prs or {}).values())
        records += [pr for prs in self.secondary.values() for pr in prs.values()]
        known = self.cache.setdefault("threads", {})
        todo = {r["id"] for pr in records for r in pr.get("reviews") or []
                if r.get("id") and is_reply_candidate(r) and r["id"] not in known}
        if todo:
            try:
                known.update(fetch_review_threads(self.gql, sorted(todo), self.cfg.bot_set))
            except Exception as e:  # noqa: BLE001 - unknown replies stay uncounted until the next poll
                self._error("review thread lookup", e)
        for pr in records:
            for r in pr.get("reviews") or []:
                info = known.get(r.get("id"))
                if info:
                    r["thread"], r["reply_len"], r["reply_suggestion"] = info["kind"], info["len"], info["suggestion"]

    def _secondary_step(self, now, force_full):
        """Secondary deltas every poll; a 30 minute repair pass every
        poll.secondary_snapshot_seconds. A failure is recorded, not raised:
        the primary repo still updates."""
        last = ts(self.cache["sync"].get("secondary", {}).get("last_repair"))
        repair = force_full or last is None or \
            (now - last).total_seconds() >= self.cfg.poll["secondary_snapshot_seconds"]
        try:
            self.secondary_delta(now, lookback=timedelta(minutes=30) if repair else None)
        except Exception as e:  # noqa: BLE001
            self._error("secondary repos", e)

    def refresh_ci(self, now):
        c = self.cfg.ci
        runs = ci_mod.fetch_runs(self.rest, self.cfg.primary_repo, c["workflow"], c["branch"])
        compare = ci_mod.make_compare(self.rest, self.cfg.primary_repo, int(c["commits_per_run"]))
        self.ci = ci_mod.build_ci(runs, compare, self.cache["ci_ranges"], int(c["runs"]),
                                  self.cfg.room_start, self.cfg.global_start)
        self.ci["workflow"] = c["workflow"]
        self.ci["branch"] = c["branch"]
        self.last_ci = now

    def _weekly(self, now):
        anchor = history_anchor(now, self.cfg.global_start)
        w = self.cache.get("weekly")
        repos = list(self.cfg.secondary_repos)
        if w and w.get("anchor") == iso(anchor) and w.get("repos") == repos and w.get("weeks") == self.cfg.history_weeks:
            return
        if not repos:
            self.cache["weekly"] = {"anchor": iso(anchor), "repos": [], "weeks": self.cfg.history_weeks, "data": {}}
            return
        try:
            data = rebuild_weekly(lambda qs: fetch_search_counts(self.gql, qs), repos, anchor,
                                  self.cfg.history_weeks)
            self.cache["weekly"] = {"anchor": iso(anchor), "repos": repos, "weeks": self.cfg.history_weeks,
                                    "data": data}
        except Exception as e:  # noqa: BLE001
            self._error("weekly history", e)

    def stale_state(self, last_state, exc):
        """S3: the last good state again, with the current generated_at and
        the error in `errors`, so the screen can show that its data is old.
        data_as_of stays at the last good poll. None when there is none."""
        self._error("poll", f"{type(exc).__name__}: {exc}")
        if last_state is None:
            return None
        return dict(last_state, generated_at=iso(self.clock()), errors=list(self.errors))

    def _error(self, what, exc):
        self.errors.append({"at": iso(self.clock()), "what": what, "error": str(exc)[:200]})
        self.errors = self.errors[-10:]

    # -- one poll ------------------------------------------------------------

    def poll(self, force_full=False):
        """Run whatever is due, build the state, save the cache. Returns state."""
        now = self.clock()
        p = self.cfg.poll
        full_due = force_full or self.open_prs is None or \
            (now - self.last_snapshot).total_seconds() >= p["snapshot_seconds"]
        ci_due = force_full or self.last_ci is None or (now - self.last_ci).total_seconds() >= p["ci_seconds"]

        if full_due:
            self.snapshot(now)
            self.delta(now, lookback=timedelta(minutes=30))
        else:
            self.delta(now)
        self._secondary_step(now, force_full)
        self.lookup_threads()
        if ci_due:
            try:
                self.refresh_ci(now)
            except Exception as e:  # noqa: BLE001
                self._error("mainline CI", e)

        for message in self.gql.partial_errors:
            self._error("GraphQL", message)
        self.gql.partial_errors.clear()
        assignments = load_assignments(self.cfg.assignments_file)
        weekly = (self.cache.get("weekly") or {}).get("data") or {}
        rate = self.gql.rate_info()
        rate["rest_calls_since_start"] = getattr(self.rest, "calls", None)
        state = build_state(self.cfg, now, self.open_prs, self.details, assignments,
                            self.cache.get("secondary_counts") or {}, weekly, self.ci,
                            rate, self.cache["persisted"], self.errors, secondary_details=self.secondary)
        state["last_full_snapshot"] = iso(self.last_snapshot)
        state["data_as_of"] = state["generated_at"]
        self.save_cache()
        return state

    def save_cache(self):
        self.cache["details"] = {str(n): pr for n, pr in self.details.items()}
        self.cache["secondary_details"] = {repo: {str(n): pr for n, pr in prs.items()}
                                           for repo, prs in self.secondary.items()}
        write_json_atomic(self.cache, self.cache_path, indent=None)
