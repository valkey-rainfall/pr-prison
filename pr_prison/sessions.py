"""Session logs and cross-session history.

At the end of each meeting a JSON log is written to the configured
session_log_dir (one file per session). Committing those files to the
repo is what gives the dashboard its "all sessions" totals and the
burn-down trend - history is recomputed from the logs on every startup,
so the files are the single source of truth. Logs hold room-level
numbers only, like state.json.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_LOG_PATTERN = re.compile(r"^session-(\d+)\.json$")


def make_session_log(state, session_number, window="room"):
    """Distill a final state.json document into a durable session record.
    window: "room" (the meeting) or "test_room" (a test run, marked test:
    true and left out of the history totals)."""
    room = state["windows"][window]
    return {
        "session": session_number,
        "test": window == "test_room",
        "repo": state["primary_repo"],
        "start": room["start"],
        "end": room["end"],
        "logged_at": state["generated_at"],
        "prs_with_outcome": room["prs_with_outcome"],
        "by_kind": room["by_kind"],
        "assigned_with_outcome": room["assigned_with_outcome"],
        "assigned_open_at_start": room["assigned_open_at_start"],
        "decisions": room["decisions"],
        "levels_reached": room.get("levels", {}).get("level", 0),
        "open_at_start": room["open_at_start"],
        "final_open": state["backlog"]["open"],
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
            log = json.loads(path.read_text())
        except (OSError, ValueError):
            continue  # a corrupt log shouldn't kill the dashboard
        if not log.get("test"):   # a test run never adds to the meeting totals
            logs.append(log)
    return {
        "sessions": len(logs),
        "total_prs_with_outcome": sum(l.get("prs_with_outcome", 0) for l in logs),
        "burndown": [
            {"session": l.get("session"), "end": l.get("end"), "open_count": l.get("final_open")}
            for l in logs
        ],
    }


def combine_history(past, state):
    """Past totals + the live session's numbers = what the screen shows."""
    room = state["windows"]["room"]
    return {
        "sessions": past["sessions"] + 1,
        "total_prs_with_outcome": past["total_prs_with_outcome"] + room["prs_with_outcome"],
        "burndown": past["burndown"] + [{
            "session": past["sessions"] + 1,
            "end": state["generated_at"],
            "open_count": state["backlog"]["open"],
        }],
    }
