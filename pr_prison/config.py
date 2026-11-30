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

from .rules import DEFAULT_SIZE_BANDS, Policy

# Accounts that are automation, not human reviewers. Any login ending in
# "[bot]" and any GraphQL actor of type Bot is also treated as a bot.
# Source: research/goal1-milestones.md, section 1 "Review state".
DEFAULT_BOTS = [
    "coderabbitai",
    "valkey-review-bot",
    "copilot-pull-request-reviewer",
    "github-actions",
    "valkeyrie-ops",
]

DEFAULT_WINDOWS = {
    "room": {"start": "2026-12-11T11:00:00-08:00", "end": "2026-12-11T15:00:00-08:00"},
    "global": {"start": "2026-12-06T10:00:00Z", "end": "2026-12-14T12:00:00Z"},
    # Start of the pre-meeting period (when assignments were sent). The
    # period ends at room start. null = no pre-meeting period.
    "assignments_sent": None,
}

DEFAULT_POLL = {
    "delta_seconds": 60,       # updated:>= search for changed PRs
    "snapshot_seconds": 900,   # full list of open PRs + secondary repo counts
    "ci_seconds": 180,         # mainline CI runs (REST)
    "page_size": 25,           # 50 per page has returned HTTP 502
    "overlap_seconds": 300,    # delta re-reads this much before the last poll (search index lag)
    "secondary_snapshot_seconds": 1800,  # secondary repos: 30 minute repair pass this often
}

# Levels are an unbounded geometric series: step k is
# first_step * ratio**(k-1) points, level n needs the sum of n steps.
DEFAULT_LEVELS = {
    "room": {"first_step": 10, "ratio": 1.5},
    "global": {"first_step": 30, "ratio": 1.5},
}

DEFAULT_SERIES = {
    "room_seconds": 60,        # min time between burn-down samples, room window
    "global_seconds": 900,     # min time between burn-down samples, global window
    "backlog_seconds": 900,    # min time between open-count samples
    "room_points_seconds": 60,     # at most one points sample per bucket, room window
    "global_points_seconds": 600,  # at most one points sample per bucket, global window
}

DEFAULT_CI = {"workflow": "ci.yml", "branch": "unstable", "runs": 10, "commits_per_run": 30}


@dataclasses.dataclass
class Config:
    primary_repo: str
    secondary_repos: list
    title: str = "PR PRISON"
    bots: list = dataclasses.field(default_factory=lambda: list(DEFAULT_BOTS))
    room_start: datetime = None
    room_end: datetime = None
    global_start: datetime = None
    global_end: datetime = None
    assignments_sent: datetime = None
    assignments_file: str = "assignments.yaml"
    poll: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_POLL))
    levels: dict = dataclasses.field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_LEVELS.items()})
    series: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_SERIES))
    ci: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_CI))
    pool_size: int = 8
    author_stale_days: int = 14    # author's court this long with no author activity -> needs_nudge
    substantial_comment_min_chars: int = 80   # see rules.Policy
    size_weight: bool = False                  # PENDING owner decision; default off
    size_weight_bands: tuple = DEFAULT_SIZE_BANDS
    history_weeks: int = 8
    session_log_dir: str = "sessions"
    cache_file: str = "cache.json"

    @property
    def all_repos(self):
        return [self.primary_repo] + list(self.secondary_repos)

    @property
    def bot_set(self):
        return {b.lower() for b in self.bots}

    @property
    def policy(self):
        return Policy(bots=frozenset(self.bot_set), stale_days=self.author_stale_days,
                      comment_min_chars=self.substantial_comment_min_chars,
                      size_weight=self.size_weight, size_bands=self.size_weight_bands)


TOP_KEYS = {"title", "repos", "bots", "windows", "assignments_file", "poll", "levels",
            "series", "ci", "pool_size", "author_stale_days", "history_weeks", "session_log_dir", "cache_file",
            "substantial_comment_min_chars", "size_weight", "size_weight_bands"}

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
    given = given or {}
    unknown = set(given) - set(defaults)
    if unknown:
        raise ValueError(f"unknown {name} keys: {', '.join(sorted(unknown))}")
    out = dict(defaults)
    out.update(given)
    return out


def _levels(given):
    """{room|global: {first_step > 0, ratio >= 1}}."""
    levels = _merge(DEFAULT_LEVELS, given, "levels")
    for name, spec in levels.items():
        spec = _merge(DEFAULT_LEVELS[name], spec, f"levels.{name}")
        first, ratio = float(spec["first_step"]), float(spec["ratio"])
        if first <= 0 or ratio < 1:
            raise ValueError(f"levels.{name} needs first_step > 0 and ratio >= 1")
        levels[name] = {"first_step": first, "ratio": ratio}
    return levels


def _on_off(value, name):
    """YAML reads a bare on/off as a boolean; accept both spellings."""
    if isinstance(value, bool):
        return value
    if str(value).lower() in ("on", "off"):
        return str(value).lower() == "on"
    raise ValueError(f"{name} must be on or off")


def _size_bands(given):
    """[[max lines, weight], ..., [null, weight]] -> ((max, weight), ...).
    Limits strictly increase; only the last band has no limit."""
    if given is None:
        return DEFAULT_SIZE_BANDS
    bands = []
    for item in given:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("size_weight_bands items must be [max lines or null, weight]")
        limit, weight = item
        bands.append((None if limit is None else int(limit), float(weight)))
    limits = [b[0] for b in bands]
    ok = (bands and limits[-1] is None and None not in limits[:-1]
          and all(a < b for a, b in zip(limits[:-2], limits[1:-1]))
          and all(w > 0 for _, w in bands) and all(x > 0 for x in limits[:-1]))
    if not ok:
        raise ValueError("size_weight_bands needs increasing positive limits, positive weights "
                         "and a last band with limit null")
    return tuple(bands)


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
    times = {
        "room_start": (windows.get("room") or {}).get("start"),
        "room_end": (windows.get("room") or {}).get("end"),
        "global_start": (windows.get("global") or {}).get("start"),
        "global_end": (windows.get("global") or {}).get("end"),
        "assignments_sent": windows.get("assignments_sent"),
    }
    for key, value in (overrides or {}).items():
        if value is not None:
            times[key] = value
    parsed = {}
    for key, value in times.items():
        if value is None:
            if key == "assignments_sent":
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

    levels = _levels(raw.get("levels"))
    min_chars = int(raw.get("substantial_comment_min_chars", 80))
    if min_chars < 1:
        raise ValueError("substantial_comment_min_chars must be at least 1")

    return Config(
        primary_repo=repos["primary"],
        secondary_repos=list(repos.get("secondary") or []),
        title=raw.get("title", "PR PRISON"),
        bots=list(raw.get("bots") or DEFAULT_BOTS),
        assignments_file=raw.get("assignments_file", "assignments.yaml"),
        poll=_merge(DEFAULT_POLL, raw.get("poll"), "poll"),
        levels=levels,
        series=_merge(DEFAULT_SERIES, raw.get("series"), "series"),
        ci=_merge(DEFAULT_CI, raw.get("ci"), "ci"),
        pool_size=int(raw.get("pool_size", 8)),
        author_stale_days=int(raw.get("author_stale_days", 14)),
        substantial_comment_min_chars=min_chars,
        size_weight=_on_off(raw.get("size_weight", "off"), "size_weight"),
        size_weight_bands=_size_bands(raw.get("size_weight_bands")),
        history_weeks=int(raw.get("history_weeks", 8)),
        session_log_dir=raw.get("session_log_dir", "sessions"),
        cache_file=raw.get("cache_file", "cache.json"),
        **parsed,
    )


def load_config(path, now=None, overrides=None) -> Config:
    """Load config.yaml. Unknown keys are rejected to catch typos early."""
    raw = yaml.safe_load(Path(path).read_text()) or {}
    try:
        return build_config(raw, now, overrides)
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from None
