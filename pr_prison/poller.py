"""Collector: GraphQL polling, a persistent cache, and state.json output.

Schedule (see config.poll):
  - delta every delta_seconds: search `updated:>=<last poll - overlap>`
    and merge the changed PRs into the cache (about 1 point)
  - full snapshot every snapshot_seconds: all open PRs of the primary
    repo, 25 per page (about 21 points for 518 PRs), open counts for the
    secondary repos (1 point), and a 30 minute repair delta. The poll
    loop (cli) runs a delta poll and writes state just before it, and
    starts polls delta_seconds apart (not delta_seconds after the end of
    a slow poll), so a review shows within about two minutes
  - secondary delta every poll: one search over all secondary repos
    (about 1 point), with a 30 minute repair pass every
    secondary_snapshot_seconds; these PRs feed points and levels only
  - CI every ci_seconds: 1 REST call, plus 1 compare call per new run
  - weekly history for secondary repos: rebuilt at most once a day
    before the global window, then frozen (2 search counts per point,
    batched 20 per query)

The cache file (config.cache_file) keeps PR records, the delta
watermark, sampled series, reached levels, counted PRs, weekly history,
CI commit ranges and the last known mergeable value of each open
PR, so a restart loses nothing and refetches little.
It holds no token and no comment text.

Thread replies (S1): after each fetch, new COMMENTED reviews with an
empty body and inline comments are looked up by id (fetch_review_threads,
about 1 point per 100 reviews). The answer is cached by review id,
because a submitted review does not change, and copied onto the review
records as `thread`, `reply_len`, `reply_suggestion` and `marker_match`.

Rules: the rules file (config rules_file) is re-read on each poll when
its mtime changed (rulebook.RuleBook); versions are kept in the cache.

Bounties (bounty.py), when bounty.enabled:
  - one-time backfill of qualifying review times for every in-scope repo,
    poll.review_backfill_days back (about 1 point per 100 PRs), cached;
    later polls add the reviews of every fetched PR record (free)
  - changed-file lists per PR head (fetch_pr_files, about 1 point per 50
    PRs), cached by PR id and refetched only when the head commit changes
  - open PRs of the secondary repos with each full snapshot (about 1
    point per 25 PRs), for their live multiplier
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

from . import ci as ci_mod
from .assignments import load_assignments
from .bounty import ReviewIndex, qualifying_review_times
from .fetch import (
    SEARCH_CAP,
    fetch_open_counts,
    fetch_open_prs,
    fetch_pr_files,
    fetch_review_threads,
    fetch_review_times,
    fetch_search_counts,
    fetch_updated_prs,
)
from .history import history_anchor, rebuild_weekly
from .metrics import build_state, data_floor, pr_key, windows_of
from .rulebook import RuleBook
from .rules import is_reply_candidate, iso, ts

CACHE_VERSION = 6
# GitHub answers mergeable UNKNOWN while it recomputes, for a few minutes
# after every push to the base branch. Only these two values are kept.
KNOWN_MERGEABLE = ("CONFLICTING", "MERGEABLE")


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
    """Times of every window except test_room, which has its own key so a
    change to it resets only the test run (test_room_key)."""
    return "|".join(f"{n}:{iso(s)}:{iso(e)}" for n, s, e in windows_of(cfg)
                    if n != "test_room") + f"|{cfg.primary_repo}"


def test_room_key(cfg):
    if not cfg.test_room_start:
        return ""
    return f"{iso(cfg.test_room_start)}:{iso(cfg.test_room_end)}"


def drop_test_room(persisted):
    """Remove the test_room entries and keep everything else."""
    for part in ("levels", "counted", "scored", "points_series"):
        persisted.get(part, {}).pop("test_room", None)
    for key in ("courts_test_room_all", "courts_test_room"):
        persisted.get("series", {}).pop(key, None)


def empty_persisted():
    """Per-window state that must never go back down, and the series."""
    return {"series": {}, "levels": {}, "counted": {}, "scored": {}, "points_series": {}, "victories": {}}


def empty_cache(cfg):
    return {"version": CACHE_VERSION, "windows_key": windows_key(cfg),
            "test_room_key": test_room_key(cfg), "repo": cfg.primary_repo,
            "sync": {}, "details": {}, "secondary_details": {}, "threads": {},
            "persisted": empty_persisted(), "rules": {}, "files": {}, "review_index": None,
            "weekly": None, "ci_ranges": {}, "secondary_counts": {}, "mergeable": {}}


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
    if cache.get("test_room_key") != test_room_key(cfg):
        # The test run was turned on, off or moved: only its own entries
        # are stale. The meeting, global and backlog state stays.
        cache["test_room_key"] = test_room_key(cfg)
        drop_test_room(cache["persisted"])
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
        self.secondary_open = {repo: {} for repo in cfg.secondary_repos}  # bounty only
        self.open_prs = None          # {number: record}; None until the first snapshot
        self.ci = None
        self.last_snapshot = None
        self.last_ci = None
        self.errors = []
        self.book = RuleBook(cfg.rules_raw, cfg.rules_file, self.cache.setdefault("rules", {}), self.clock())
        self._use_rules()

    # -- rules -------------------------------------------------------------

    def _use_rules(self):
        self.cfg.rules = self.book.current
        for message in self.book.errors:
            self._error("rules file", message)
        self.book.errors.clear()

    def reload_rules(self, now):
        """Re-read the rules file if it changed; returns True on a new version."""
        changed = self.book.reload(now)
        self._use_rules()
        return changed

    @property
    def markers(self):
        return self.cfg.policy.comment_markers

    @property
    def bounty_on(self):
        return self.cfg.rules.bounty.enabled

    # -- steps -------------------------------------------------------------

    def _keep_mergeable(self, prs):
        """Remember each open PR's last known mergeable value, and use it
        when GitHub answers UNKNOWN (or nothing). Without this, a PR in
        the author's court only for a merge conflict moves to the
        reviewer's court for one poll after every push to the base
        branch. A PR with no known value keeps the value GitHub gave.
        Entries of PRs that are not open are dropped."""
        known = self.cache.setdefault("mergeable", {})  # old caches have no map
        for pr in prs:
            key = str(pr["number"])
            if pr.get("state") != "OPEN":
                known.pop(key, None)
            elif pr.get("mergeable") in KNOWN_MERGEABLE:
                known[key] = pr["mergeable"]
            elif key in known:
                pr["mergeable"] = known[key]

    def snapshot(self, now):
        total, prs = fetch_open_prs(self.gql, self.cfg.primary_repo, self.cfg.poll["page_size"], self.markers)
        if len(prs) != total:
            self._error("open PR snapshot", f"read {len(prs)} open PRs, GitHub reports {total}")
        self._keep_mergeable(prs)
        self.open_prs = {p["number"]: p for p in prs}
        known = self.cache["mergeable"]
        for key in [k for k in known if int(k) not in self.open_prs]:
            del known[key]
        try:
            self.cache["secondary_counts"] = fetch_open_counts(self.gql, self.cfg.secondary_repos)
        except Exception as e:  # noqa: BLE001 - one failed part must not stop the poll
            self._error("secondary open counts", e)
        if self.bounty_on:
            self._secondary_open()
        self._weekly(now)
        self.last_snapshot = now

    def _secondary_open(self):
        """Open PRs of every secondary repo (their live bounty)."""
        for repo in self.cfg.secondary_repos:
            try:
                _, prs = fetch_open_prs(self.gql, repo, self.cfg.poll["page_size"], self.markers)
                self.secondary_open[repo] = {p["number"]: p for p in prs}
            except Exception as e:  # noqa: BLE001
                self._error("secondary open PRs", e)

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
        count, prs = fetch_updated_prs(self.gql, repos, iso(since), self.cfg.poll["page_size"], markers=self.markers)
        if count > SEARCH_CAP:
            self._error(what, f"{count} PRs updated since {iso(since)}; search returns at most "
                              f"{SEARCH_CAP}, so some updates are missing")
        return prs

    def delta(self, now, lookback=None):
        """Fetch primary-repo PRs updated since the watermark (or since the
        data floor on first run, or `lookback` before now for a repair pass)."""
        sync = self.cache["sync"].setdefault("primary", {})
        prs = self._search(self.cfg.primary_repo, self._since(sync, now, lookback), "updated PR search")
        self._keep_mergeable(prs)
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
                if pr["state"] == "OPEN":
                    self.secondary_open[pr["repo"]][pr["number"]] = pr
                else:
                    self.secondary_open[pr["repo"]].pop(pr["number"], None)
        sync["watermark"] = iso(now)
        if lookback is not None:
            sync["last_repair"] = iso(now)
        return len(prs)

    def _records(self):
        """[(repo, record)] of every PR record held (duplicates possible)."""
        out = [(self.cfg.primary_repo, pr) for pr in self.details.values()]
        out += [(self.cfg.primary_repo, pr) for pr in (self.open_prs or {}).values()]
        for group in (self.secondary, self.secondary_open):
            out += [(repo, pr) for repo, prs in group.items() for pr in prs.values()]
        return out

    def lookup_threads(self):
        """S1: look up thread replies for reviews not seen before, then
        copy the cached answer onto every review record."""
        records = [pr for _, pr in self._records()]
        known = self.cache.setdefault("threads", {})
        todo = {r["id"] for pr in records for r in pr.get("reviews") or []
                if r.get("id") and is_reply_candidate(r) and r["id"] not in known}
        if todo:
            try:
                known.update(fetch_review_threads(self.gql, sorted(todo), self.cfg.bot_set, markers=self.markers))
            except Exception as e:  # noqa: BLE001 - unknown replies stay uncounted until the next poll
                self._error("review thread lookup", e)
        for pr in records:
            for r in pr.get("reviews") or []:
                info = known.get(r.get("id"))
                if info:
                    r["thread"], r["reply_len"], r["reply_suggestion"] = info["kind"], info["len"], info["suggestion"]
                    r["marker_match"] = bool(info.get("marker_match"))

    def lookup_files(self):
        """Changed files of every PR record whose head is not cached yet
        (bounty effort), then copy them onto the records."""
        known = self.cache.setdefault("files", {})
        records = [pr for _, pr in self._records() if pr.get("id")]
        todo = {pr["id"] for pr in records if (known.get(pr["id"]) or {}).get("head") != pr.get("head_oid")}
        if todo:
            try:
                found = fetch_pr_files(self.gql, sorted(todo))
            except Exception as e:  # noqa: BLE001 - effort falls back to the PR size
                self._error("PR file lookup", e)
                found = None
            if found is not None:
                heads = {pr["id"]: pr.get("head_oid") for pr in records}
                # A PR GitHub did not answer for counts its whole size (no list).
                known.update({i: {"head": heads[i], "files": [], "complete": False} for i in todo})
                known.update(found)
        for pr in records:
            info = known.get(pr["id"])
            if info:
                pr["files"], pr["files_complete"] = info["files"], info["complete"]

    def backfill_reviews(self, now, force=False):
        """One-time backfill of qualifying review times (bounty neglect).
        It runs again when the repo list changes, so a repo added later
        gets its review history too (passed_over counts every repo)."""
        days = int(self.cfg.poll["review_backfill_days"])
        start = now - timedelta(days=days)
        idx = self.cache.get("review_index")
        repos = list(self.cfg.all_repos)
        if idx and not force and idx.get("from") and ts(idx["from"]) <= start + timedelta(days=1) \
                and idx.get("repos") == repos:
            return False
        found = fetch_review_times(self.gql, repos, start, now, self.cfg.bot_set)
        prs = {}
        for repo, number, times in found:
            key = pr_key(repo, number, self.cfg.primary_repo)
            prs[key] = sorted(set(prs.get(key, [])) | set(times))
        self.cache["review_index"] = {"from": iso(start), "fetched_at": iso(now), "repos": repos, "prs": prs}
        return True

    def review_index(self):
        """ReviewIndex from the cached backfill plus every record held."""
        idx = self.cache.get("review_index") or {"from": None, "fetched_at": None, "prs": {}}
        self.cache["review_index"] = idx
        prs, bots = idx["prs"], self.cfg.bot_set
        for repo, pr in self._records():
            times = {iso(t) for t in qualifying_review_times(pr, bots)}
            key = pr_key(repo, pr["number"], self.cfg.primary_repo)
            if times - set(prs.get(key) or []):
                prs[key] = sorted(set(prs.get(key) or []) | times)
        return ReviewIndex(prs)

    def _bounty_step(self, full_due):
        """Backfill (on full polls until it succeeds) and file lists."""
        if not self.bounty_on:
            return None
        if full_due:
            try:
                self.backfill_reviews(self.clock())
            except Exception as e:  # noqa: BLE001 - neglect is low until the backfill works
                self._error("review backfill", e)
        self.lookup_files()
        return self.review_index()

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

    def snapshot_due(self, now):
        """True when the next poll would run a full snapshot."""
        return self.open_prs is None or \
            (now - self.last_snapshot).total_seconds() >= self.cfg.poll["snapshot_seconds"]

    def poll(self, force_full=False, defer_full=False):
        """Run whatever is due, build the state, save the cache. Returns state.
        defer_full=True skips a snapshot that is only due by time (the poll
        loop then runs it in the next call); the first snapshot always runs."""
        now = self.clock()
        self.reload_rules(now)
        p = self.cfg.poll
        full_due = force_full or self.open_prs is None or (not defer_full and self.snapshot_due(now))
        ci_due = force_full or self.last_ci is None or (now - self.last_ci).total_seconds() >= p["ci_seconds"]

        if full_due:
            self.snapshot(now)
            self.delta(now, lookback=timedelta(minutes=30))
        else:
            self.delta(now)
        self._secondary_step(now, force_full)
        self.lookup_threads()
        index = self._bounty_step(full_due)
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
                            rate, self.cache["persisted"], self.errors, secondary_details=self.secondary,
                            book=self.book, index=index, secondary_open=self.secondary_open)
        state["last_full_snapshot"] = iso(self.last_snapshot)
        state["data_as_of"] = state["generated_at"]
        self.save_cache()
        return state

    def save_cache(self):
        self.cache["details"] = {str(n): pr for n, pr in self.details.items()}
        self.cache["secondary_details"] = {repo: {str(n): pr for n, pr in prs.items()}
                                           for repo, prs in self.secondary.items()}
        write_json_atomic(self.cache, self.cache_path, indent=None)
