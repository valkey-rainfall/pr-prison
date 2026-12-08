"""Configuration loading for PR Prison.

All times are configurable so a rehearsal can use other dates. A time is
an ISO 8601 string with a UTC offset ("2026-12-11T11:00:00-08:00",
"2026-12-06T10:00:00Z") or a value relative to the moment the process
starts ("now", "now-4h", "now+30m", "now-7d").
"""

from __future__ import annotations

import dataclasses
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .rulebook import DEFAULT_BOTS, RULE_KEYS, build_rules, merge_keys  # noqa: F401  (DEFAULT_BOTS re-exported)

DEFAULT_WINDOWS = {
    "room": {"start": "2026-12-11T11:00:00-08:00", "end": "2026-12-11T15:00:00-08:00"},
    "global": {"start": "2026-12-06T10:00:00Z", "end": "2026-12-14T12:00:00Z"},
    # Start of the pre-meeting period (when assignments were sent). The
    # period ends at room start. null = no pre-meeting period.
    "assignments_sent": None,
    # Optional extra room-style window for a test run ({start, end}). While
    # it is active the room view shows it; its points and levels are its own.
    "test_room": None,
}

DEFAULT_POLL = {
    "delta_seconds": 60,       # updated:>= search for changed PRs
    "snapshot_seconds": 900,   # full list of open PRs + secondary repo counts
    "ci_seconds": 180,         # mainline CI runs (REST)
    "page_size": 25,           # 50 per page has returned HTTP 502
    "overlap_seconds": 300,    # delta re-reads this much before the last poll (search index lag)
    "secondary_snapshot_seconds": 1800,  # secondary repos: 30 minute repair pass this often
    "review_backfill_days": 180,  # bounty: one-time backfill of review times this far back
}

DEFAULT_SERIES = {
    "room_seconds": 60,        # min time between burn-down samples, room window
    "global_seconds": 900,     # min time between burn-down samples, global window
    "backlog_seconds": 900,    # min time between open-count samples
    "room_points_seconds": 60,     # at most one points sample per bucket, room window
    "global_points_seconds": 600,  # at most one points sample per bucket, global window
}

DEFAULT_SITE_URL = "https://valkey-rainfall.github.io/pr-prison/"

DEFAULT_CI = {"workflow": "ci.yml", "branch": "unstable", "runs": 10, "commits_per_run": 30}


@dataclasses.dataclass
class Config:
    primary_repo: str
    secondary_repos: list
    title: str = "PR PRISON"
    rules_raw: dict = dataclasses.field(default_factory=dict)   # rule keys from config.yaml
    rules_file: str = "rules.yaml"
    rules: object = None          # rulebook.Rules now in force (the collector updates it)
    room_start: datetime = None
    room_end: datetime = None
    global_start: datetime = None
    global_end: datetime = None
    assignments_sent: datetime = None
    test_room_start: datetime = None   # optional test-run window, both or neither
    test_room_end: datetime = None
    assignments_file: str = "assignments.yaml"
    poll: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_POLL))
    series: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_SERIES))
    ci: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_CI))
    pool_size: int = 8
    room_scope: str = "all"       # room view courts: "all" open PRs or only "assigned" ones
    history_weeks: int = 8
    session_log_dir: str = "sessions"
    cache_file: str = "cache.json"
    site_url: str = DEFAULT_SITE_URL   # public page, for og:url and og:image

    @property
    def all_repos(self):
        return [self.primary_repo] + list(self.secondary_repos)

    def __post_init__(self):
        if self.rules is None:
            self.rules = build_rules(self.rules_raw)

    # Shortcuts to the rules now in force.
    @property
    def policy(self):
        return self.rules.policy

    @property
    def levels(self):
        return self.rules.levels

    @property
    def bot_set(self):
        return set(self.rules.policy.bots)

    @property
    def author_stale_days(self):
        return self.rules.policy.stale_days


ROOM_SCOPES = ("all", "assigned")
TOP_KEYS = {"title", "repos", "windows", "assignments_file", "poll", "series", "ci", "pool_size", "room_scope",
            "history_weeks", "session_log_dir", "cache_file", "rules_file", "site_url"} | set(RULE_KEYS)

_REL = re.compile(r"^now(?:([+-])(\d+)([mhd]))?$")


def parse_time(text, now=None):
    """Parse an ISO time with offset, or 'now', 'now-4h', 'now+30m', 'now-7d'."""
    if isinstance(text, datetime):
        if text.tzinfo is None:
            raise ValueError(f"time {text!r} needs a UTC offset")
        return text.astimezone(timezone.utc)
    text = str(text).strip()
    now = now or datetime.now(timezone.utc)
    m = _REL.match(text)
    if m:
        if not m.group(1):
            return now
        amount = int(m.group(2)) * {"m": 60, "h": 3600, "d": 86400}[m.group(3)]
        return now + timedelta(seconds=amount if m.group(1) == "+" else -amount)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"time {text!r} needs a UTC offset, e.g. '2026-12-11T11:00:00-08:00'")
    return parsed.astimezone(timezone.utc)


def _merge(defaults, given, name):
    return merge_keys(defaults, given, name)


def build_config(raw, now=None, overrides=None):
    """Build a Config from a parsed YAML dict. overrides: {room_start: str, ...}."""
    raw = raw or {}
    unknown = set(raw) - TOP_KEYS
    if unknown:
        raise ValueError(f"unknown config keys: {', '.join(sorted(unknown))}")
    repos = raw.get("repos") or {}
    if not repos.get("primary"):
        raise ValueError("'repos.primary' is required (owner/name)")
    for r in [repos["primary"]] + list(repos.get("secondary") or []):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", r):
            raise ValueError(f"bad repo name {r!r}, expected owner/name")

    windows = _merge(DEFAULT_WINDOWS, raw.get("windows"), "windows")
    test = windows.get("test_room")
    if test is not None:
        if not isinstance(test, dict) or set(test) - {"start", "end"}:
            raise ValueError("windows.test_room must be a mapping with start and end")
        if not (test.get("start") and test.get("end")):
            raise ValueError("windows.test_room needs both start and end")
    times = {
        "room_start": (windows.get("room") or {}).get("start"),
        "room_end": (windows.get("room") or {}).get("end"),
        "global_start": (windows.get("global") or {}).get("start"),
        "global_end": (windows.get("global") or {}).get("end"),
        "assignments_sent": windows.get("assignments_sent"),
        "test_room_start": (test or {}).get("start"),
        "test_room_end": (test or {}).get("end"),
    }
    for key, value in (overrides or {}).items():
        if value is not None:
            times[key] = value
    parsed = {}
    for key, value in times.items():
        if value is None:
            if key in ("assignments_sent", "test_room_start", "test_room_end"):
                parsed[key] = None
                continue
            raise ValueError(f"window time {key} is required")
        parsed[key] = parse_time(value, now)
    if parsed["room_end"] <= parsed["room_start"]:
        raise ValueError("room window end must be after its start")
    if parsed["global_end"] <= parsed["global_start"]:
        raise ValueError("global window end must be after its start")
    if parsed["assignments_sent"] and parsed["assignments_sent"] >= parsed["room_start"]:
        raise ValueError("assignments_sent must be before room start")
    if parsed["test_room_start"]:
        if parsed["test_room_end"] <= parsed["test_room_start"]:
            raise ValueError("test_room window end must be after its start")
        # Kept apart from the meeting, so the room view never has two windows at once.
        if parsed["test_room_end"] > parsed["room_start"]:
            raise ValueError("test_room window must end before the room window starts")

    rules_raw = {k: raw[k] for k in RULE_KEYS if k in raw}
    room_scope = raw.get("room_scope", "all")
    if room_scope not in ROOM_SCOPES:
        raise ValueError(f"room_scope must be one of {', '.join(ROOM_SCOPES)}, got {room_scope!r}")

    site_url = str(raw.get("site_url") or DEFAULT_SITE_URL)
    if not re.fullmatch(r"https://[\w.-]+(?::\d+)?(?:/[\w./~-]*)?", site_url):
        raise ValueError(f"site_url must be an https:// URL, got {site_url!r}")
    if not site_url.endswith("/"):
        site_url += "/"

    return Config(
        primary_repo=repos["primary"],
        secondary_repos=list(repos.get("secondary") or []),
        title=raw.get("title", "PR PRISON"),
        rules_raw=rules_raw,
        rules_file=raw.get("rules_file", "rules.yaml"),
        rules=build_rules(rules_raw),
        assignments_file=raw.get("assignments_file", "assignments.yaml"),
        poll=_merge(DEFAULT_POLL, raw.get("poll"), "poll"),
        series=_merge(DEFAULT_SERIES, raw.get("series"), "series"),
        ci=_merge(DEFAULT_CI, raw.get("ci"), "ci"),
        pool_size=int(raw.get("pool_size", 8)),
        room_scope=room_scope,
        history_weeks=int(raw.get("history_weeks", 8)),
        session_log_dir=raw.get("session_log_dir", "sessions"),
        cache_file=raw.get("cache_file", "cache.json"),
        site_url=site_url,
        **parsed,
    )


def load_config(path, now=None, overrides=None) -> Config:
    """Load config.yaml. Unknown keys are rejected to catch typos early."""
    raw = yaml.safe_load(Path(path).read_text()) or {}
    try:
        return build_config(raw, now, overrides)
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from None
