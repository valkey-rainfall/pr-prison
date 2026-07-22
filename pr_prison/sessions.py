"""Session logs and cross-session history.

At the end of each meeting a JSON log is written to the configured
session_log_dir (one file per session). Committing those files to the
repo is what gives the dashboard its "all sessions" totals and the
burn-down trend — history is recomputed from the logs on every startup,
so the files are the single source of truth.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_LOG_PATTERN = re.compile(r"^session-(\d+)\.json$")


def make_session_log(state, session_number):
    """Distill a final state.json document into a durable session record."""
    return {
        "session": session_number,
        "repo": state["repo"],
        "start": state["session"]["start"],
        "end": state["generated_at"],
        "baseline_open": state["backlog"]["baseline_count"],
        "final_open": state["backlog"]["open_count"],
        "freed_merged": state["freed"]["merged"],
        "freed_closed": state["freed"]["closed"],
        "freed_events": state["freed"]["events"],
        "diff_cleared": state["diff_cleared"],
        "comments": state["comments"]["count"],
        "crew": state["crew"],
    }


def next_session_number(log_dir):
    return max((n for n, _ in _iter_logs(log_dir)), default=0) + 1


def write_session_log(log, log_dir):
    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"session-{log['session']}.json"
    path.write_text(json.dumps(log, indent=1) + "\n")
    return path


def _iter_logs(log_dir):
    directory = Path(log_dir)
    if not directory.is_dir():
        return
    for path in directory.iterdir():
        match = _LOG_PATTERN.match(path.name)
        if match:
            yield int(match.group(1)), path


def load_history(log_dir):
    """Aggregate past session logs into totals + a burn-down series."""
    logs = []
    for number, path in sorted(_iter_logs(log_dir)):
        try:
            logs.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue  # a corrupt log shouldn't kill the dashboard
    return {
        "sessions": len(logs),
        "total_freed": sum(l.get("freed_merged", 0) + l.get("freed_closed", 0) for l in logs),
        "total_diff_cleared": sum(l.get("diff_cleared", 0) for l in logs),
        "total_comments": sum(l.get("comments", 0) for l in logs),
        "burndown": [
            {"session": l.get("session"), "end": l.get("end"), "open_count": l.get("final_open")}
            for l in logs
        ],
    }


def combine_history(past, state):
    """Past totals + the live session's numbers = what the screen shows."""
    freed_now = state["freed"]["merged"] + state["freed"]["closed"]
    return {
        "sessions": past["sessions"] + 1,
        "total_freed": past["total_freed"] + freed_now,
        "total_diff_cleared": past["total_diff_cleared"] + state["diff_cleared"],
        "total_comments": past["total_comments"] + state["comments"]["count"],
        "burndown": past["burndown"] + [{
            "session": past["sessions"] + 1,
            "end": state["generated_at"],
            "open_count": state["backlog"]["open_count"],
        }],
    }
