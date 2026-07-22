"""Configuration loading for PR Prison."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import yaml

DEFAULT_THRESHOLDS = {
    "small_loc": 100,
    "stale_days": 30,
    "dense_loc": 1000,
    "approvals_to_ship": 2,
}


@dataclasses.dataclass
class Config:
    repo: str
    title: str = "PR PRISON"
    mergers: list = dataclasses.field(default_factory=list)
    display_names: dict = dataclasses.field(default_factory=dict)
    thresholds: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_THRESHOLDS))
    required_checks: list = dataclasses.field(default_factory=list)
    poll_seconds: int = 30
    session_log_dir: str = "sessions"


def load_config(path) -> Config:
    """Load config.yaml. Unknown keys are rejected to catch typos early."""
    raw = yaml.safe_load(Path(path).read_text()) or {}
    if "repo" not in raw:
        raise ValueError(f"{path}: 'repo' is required (owner/name)")

    known = {f.name for f in dataclasses.fields(Config)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"{path}: unknown config keys: {', '.join(sorted(unknown))}")

    thresholds = dict(DEFAULT_THRESHOLDS)
    thresholds.update(raw.get("thresholds") or {})
    raw["thresholds"] = thresholds
    return Config(**raw)
