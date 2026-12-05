"""Scoring rules and their versions.

The rules (points, rounds, cap, comment length, size weight, levels,
bounty, bot lists, author_stale_days) can live in config.yaml and in a
separate rules file (config key rules_file, default rules.yaml). A key in
the rules file replaces the same top-level key of config.yaml.

The collector re-reads the rules file on each poll when its mtime
changed. A valid change appends a rule version {version, effective_at,
hash, changed}; an invalid file keeps the old rules and is reported as
an error. Versions are persisted in the cache.

Versions are not retroactive: an event is scored with the version in
force at the event time (see RuleBook.version_at), and a scored event
keeps its points (scoring.py). Version 1 covers every event before
version 2, including events older than the first poll.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .rules import DEFAULT_SIZE_BANDS, Policy, iso, ts

# Automation accounts. Any login ending in "[bot]" and any GraphQL actor
# of type Bot is also a bot. Source: research/goal1-milestones.md.
DEFAULT_BOTS = [
    "coderabbitai",
    "valkey-review-bot",
    "copilot-pull-request-reviewer",
    "github-actions",
    "valkeyrie-ops",
]

# Human accounts whose issue comments and thread replies are automation
# (owner decision, 2026-11-30). Their submitted reviews still count.
DEFAULT_BOT_COMMENT_ACCOUNTS = ["rainsupreme"]
# Only comments that contain one of these (case-insensitive substring)
# are bot activity. The owner's automation signs "Comment by Robo-Rain,
# for my human".
DEFAULT_BOT_COMMENT_MARKERS = ["robo-rain"]
# A human comment of any length whose normalized text appears on at
# least this many PRs in a window is a template: nudged, 0 points.
# 0 turns the rule off.
DEFAULT_TEMPLATE_MIN_PRS = 3

# Levels are an unbounded geometric series: step k is
# first_step * ratio**(k-1) points.
DEFAULT_LEVELS = {
    "room": {"first_step": 10, "ratio": 1.5},
    "global": {"first_step": 30, "ratio": 1.5},
}

DEFAULT_POINTS = {"first_round": 1.0, "round_ratio": 0.5, "per_pr_cap": 2.0}
# points.decision was dropped with TSC decision tracking (owner decision,
# 2026-12-04). An older rules file or a stored rule version that still
# sets it loads fine; the value is ignored without a warning.
RETIRED_POINTS = ("decision",)

# Effort paths are fnmatch patterns on the file path ("*" also matches "/").
VALKEY_EFFORT = {
    "ignore": ["*.md", "deps/*", "src/commands.def"],
    "half": ["tests/*", "src/unit/*"],
    "core": ["src/cluster*", "src/replication.c", "src/rdb*", "src/aof*", "src/networking.c",
             "src/zmalloc*", "src/defrag*", "src/server.c", "src/module*"],
}
EFFORT_KEYS = ("ignore", "half", "core")

# bounty.default_ignore: patterns ignored in EVERY repo, added to each
# repo's own ignore list. The default is empty on purpose: a rule version
# stores only the raw rules and is rebuilt with the current code, so a
# non-empty code default would change the effort of every old version.
# The list lives in the rules file instead (rules.yaml), where a change
# is a new rule version.
DEFAULT_BOUNTY = {
    "enabled": True,
    "k": 352,            # pr-prison measure-k: distinct PRs reviewed in 8 weeks / 2
    "neglect_cap": 2.0,
    "core_bonus": 0.2,
    "list_min": 1.5,     # state.json bounties: reviewer's-court PRs at or above this
    "default_ignore": [],
    "repos": {"valkey-io/valkey": VALKEY_EFFORT},
}

RULE_KEYS = ("bots", "bot_comment_accounts", "bot_comment_markers", "template_min_prs", "author_stale_days",
             "substantial_comment_min_chars", "points", "size_weight", "size_weight_bands",
             "levels", "bounty", "bounty_requires_substance")


@dataclasses.dataclass(frozen=True)
class Bounty:
    """Bounty settings (see bounty.py)."""
    enabled: bool = True
    k: float = 352.0
    neglect_cap: float = 2.0
    core_bonus: float = 0.2
    list_min: float = 1.5
    repos: tuple = ()     # ((repo, {ignore, half, core}), ...)
    requires_substance: bool = False  # rule key bounty_requires_substance
    default_ignore: tuple = ()        # patterns ignored in every repo

    def effort_paths(self, repo):
        """{ignore, half, core} pattern lists for one repo: its own lists
        (empty when the repo is not configured) with default_ignore added
        to ignore."""
        paths = dict(self.repos).get(repo) or {k: [] for k in EFFORT_KEYS}
        return dict(paths, ignore=list(self.default_ignore) + list(paths["ignore"]))


@dataclasses.dataclass(frozen=True)
class Rules:
    policy: Policy
    levels: dict
    bounty: Bounty


# -- validation ------------------------------------------------------------

def merge_keys(defaults, given, name):
    given = given or {}
    if not isinstance(given, dict):
        raise ValueError(f"{name} must be a mapping")
    unknown = set(given) - set(defaults)
    if unknown:
        raise ValueError(f"unknown {name} keys: {', '.join(sorted(unknown))}")
    out = dict(defaults)
    out.update(given)
    return out


def _levels(given):
    """{room|global: {first_step > 0, ratio >= 1}}."""
    levels = merge_keys(DEFAULT_LEVELS, given, "levels")
    for name, spec in levels.items():
        spec = merge_keys(DEFAULT_LEVELS[name], spec, f"levels.{name}")
        first, ratio = float(spec["first_step"]), float(spec["ratio"])
        if first <= 0 or ratio < 1:
            raise ValueError(f"levels.{name} needs first_step > 0 and ratio >= 1")
        levels[name] = {"first_step": first, "ratio": ratio}
    return levels


def on_off(value, name):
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


def _points(given):
    if isinstance(given, dict):
        given = {k: v for k, v in given.items() if k not in RETIRED_POINTS}
    p = {k: float(v) for k, v in merge_keys(DEFAULT_POINTS, given, "points").items()}
    if p["first_round"] < 0 or p["per_pr_cap"] < 0 or not 0 <= p["round_ratio"] <= 1:
        raise ValueError("points needs non-negative values and round_ratio in [0, 1]")
    return p


def _logins(value, name):
    if not isinstance(value, (list, tuple)) or not all(isinstance(x, str) and x for x in value):
        raise ValueError(f"{name} must be a list of logins")
    return frozenset(x.lower() for x in value)


def _markers(value):
    """Lower-case markers (matching is case-insensitive)."""
    if not isinstance(value, (list, tuple)) or not all(isinstance(x, str) and x for x in value):
        raise ValueError("bot_comment_markers must be a list of non-empty strings")
    return tuple(x.lower() for x in value)


def _effort_repos(given):
    if not isinstance(given, dict):
        raise ValueError("bounty.repos must be a mapping of repo -> {ignore, half, core}")
    out = []
    for repo, spec in given.items():
        spec = merge_keys({k: [] for k in EFFORT_KEYS}, spec, f"bounty.repos.{repo}")
        for k in EFFORT_KEYS:
            if not isinstance(spec[k], list) or not all(isinstance(x, str) for x in spec[k]):
                raise ValueError(f"bounty.repos.{repo}.{k} must be a list of path patterns")
        out.append((repo, {k: list(spec[k]) for k in EFFORT_KEYS}))
    return tuple(out)


def _bounty(given, requires_substance=False):
    b = merge_keys(DEFAULT_BOUNTY, given, "bounty")
    nums = {k: float(b[k]) for k in ("k", "neglect_cap", "core_bonus", "list_min")}
    if nums["k"] <= 0 or nums["neglect_cap"] < 0 or not 0 <= nums["core_bonus"] <= 1:
        raise ValueError("bounty needs k > 0, neglect_cap >= 0 and core_bonus in [0, 1]")
    ignore = b["default_ignore"]
    if not isinstance(ignore, list) or not all(isinstance(x, str) for x in ignore):
        raise ValueError("bounty.default_ignore must be a list of path patterns")
    return Bounty(enabled=on_off(b["enabled"], "bounty.enabled"), repos=_effort_repos(b["repos"]),
                  default_ignore=tuple(ignore),
                  requires_substance=on_off(requires_substance, "bounty_requires_substance"), **nums)


def build_rules(raw):
    """Validate the rule keys of a raw dict and build Rules. Raises
    ValueError with the first problem."""
    raw = raw or {}
    unknown = set(raw) - set(RULE_KEYS)
    if unknown:
        raise ValueError(f"unknown rule keys: {', '.join(sorted(unknown))}")
    min_chars = int(raw.get("substantial_comment_min_chars", 80))
    if min_chars < 1:
        raise ValueError("substantial_comment_min_chars must be at least 1")
    stale = int(raw.get("author_stale_days", 14))
    if stale < 1:
        raise ValueError("author_stale_days must be at least 1")
    template = int(raw.get("template_min_prs", DEFAULT_TEMPLATE_MIN_PRS))
    if template < 0 or template == 1:
        raise ValueError("template_min_prs must be 0 (off) or at least 2")
    pts = _points(raw.get("points"))
    policy = Policy(
        bots=_logins(raw.get("bots") or DEFAULT_BOTS, "bots"),
        stale_days=stale,
        comment_min_chars=min_chars,
        size_weight=on_off(raw.get("size_weight", "off"), "size_weight"),
        size_bands=_size_bands(raw.get("size_weight_bands")),
        first_round=pts["first_round"], round_ratio=pts["round_ratio"],
        pr_cap=pts["per_pr_cap"],
        comment_accounts=_logins(raw.get("bot_comment_accounts", DEFAULT_BOT_COMMENT_ACCOUNTS),
                                 "bot_comment_accounts"),
        comment_markers=_markers(raw.get("bot_comment_markers", DEFAULT_BOT_COMMENT_MARKERS)),
        template_min_prs=template,
    )
    return Rules(policy=policy, levels=_levels(raw.get("levels")),
                 bounty=_bounty(raw.get("bounty"), raw.get("bounty_requires_substance", False)))


def rules_hash(raw):
    """Short stable hash of a raw rules dict (key order does not matter)."""
    text = json.dumps(raw or {}, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def changed_keys(old, new):
    """Top-level rule keys whose raw value differs."""
    return sorted(k for k in set(old or {}) | set(new or {}) if (old or {}).get(k) != (new or {}).get(k))


def read_rules_file(path):
    """Raw rule dict from a YAML file. A missing file is {}."""
    p = Path(path)
    if not p.exists():
        return {}
    raw = yaml.safe_load(p.read_text()) or {}
    if not isinstance(raw, dict):
        raise ValueError("the rules file must be a mapping")
    return raw


def _mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


# -- versions ----------------------------------------------------------------

# What an invalid rules file raises (bad values, wrong types, bad YAML).
INVALID = (ValueError, TypeError, yaml.YAMLError)
# A rules file changed less than this long ago is read on a later poll,
# so an editor that writes in place is not read half-written.
SETTLE_SECONDS = 2

class RuleBook:
    """Rule versions in force over time.

    base: the rule keys from config.yaml. path: the rules file (may be
    missing). store: the persisted {"versions": [...]} dict from the
    cache (mutated in place). Each version: {version, effective_at,
    hash, changed, raw}.
    """

    def __init__(self, base, path, store, now):
        self.base = dict(base or {})
        self.path = path
        self.store = store
        self.store.setdefault("versions", [])
        self.mtime = None
        self.errors = []
        self.file_error = None    # text of the last invalid rules file, until a valid one loads
        self._built = {}
        if not self.store["versions"]:
            self.mtime = _mtime(self.path) if self.path else None   # this read is version 1
            self._append(self._read_or_base(), now, [])
        self.reload(now)

    def _load(self):
        """Validated raw rules: config.yaml keys, then the file's keys.
        Raises ValueError, TypeError or yaml.YAMLError when invalid."""
        raw = dict(self.base, **read_rules_file(self.path)) if self.path else dict(self.base)
        build_rules(raw)
        return raw

    def _read_or_base(self):
        try:
            return self._load()
        except INVALID as e:
            self.file_error = f"rules file invalid, using config.yaml rules: {str(e)[:200]}"
            self.errors.append(self.file_error)
            return dict(self.base)

    def _append(self, raw, now, changed):
        versions = self.store["versions"]
        versions.append({"version": len(versions) + 1, "effective_at": iso(now), "hash": rules_hash(raw),
                         "changed": changed, "raw": raw})

    def reload(self, now):
        """Re-read the rules file when its mtime changed. Returns True
        when a new version was added. An invalid file keeps the current
        rules and adds an entry to self.errors."""
        mtime = _mtime(self.path) if self.path else None
        if mtime == self.mtime:
            return False
        if mtime is not None and now.timestamp() - mtime < SETTLE_SECONDS:
            return False    # may still be being written; read it on the next poll
        self.mtime = mtime
        try:
            raw = self._load()
        except INVALID as e:
            self.file_error = f"rules file invalid, kept version {self.current_version}: {str(e)[:200]}"
            self.errors.append(self.file_error)
            return False
        self.file_error = None
        last = self.store["versions"][-1]
        if rules_hash(raw) == last["hash"]:
            return False
        self._append(raw, now, changed_keys(last["raw"], raw))
        return True

    @property
    def current_version(self):
        return self.store["versions"][-1]["version"]

    @property
    def current(self):
        return self.rules(self.current_version)

    def rules(self, version):
        """Rules of one version (built once)."""
        if version not in self._built:
            self._built[version] = build_rules(self.store["versions"][version - 1]["raw"])
        return self._built[version]

    def version_at(self, t):
        """The version in force at time t: the last one whose
        effective_at <= t; version 1 for anything earlier."""
        t = ts(t)
        out = 1
        for v in self.store["versions"]:
            if ts(v["effective_at"]) <= t:
                out = v["version"]
        return out

    def spans(self):
        """[(version, start or None, end or None)]: the time span each
        version is in force. Version 1 starts at None (the past)."""
        vs = self.store["versions"]
        out = []
        for i, v in enumerate(vs):
            start = None if i == 0 else ts(v["effective_at"])
            end = ts(vs[i + 1]["effective_at"]) if i + 1 < len(vs) else None
            out.append((v["version"], start, end))
        return out

    def state_block(self):
        """state.json `rules`: current version and every version
        without the raw values."""
        vs = self.store["versions"]
        return {"current_version": self.current_version, "file_error": self.file_error,
                "versions": [{"version": v["version"], "effective_at": v["effective_at"],
                              "changed": list(v["changed"])} for v in vs]}

    def changed_at(self):
        """effective_at of the newest version after the first, or None."""
        vs = self.store["versions"]
        return vs[-1]["effective_at"] if len(vs) > 1 else None


def single_book(rules_raw, now=None):
    """A RuleBook with one version and no file (tests, tools)."""
    return RuleBook(rules_raw, None, {}, now or datetime(2000, 1, 1, tzinfo=timezone.utc))
