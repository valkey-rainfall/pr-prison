"""Levels, the points series and victories. Pure: no IO.

Levels are an unbounded geometric series per window: step k is
first_step * ratio**(k-1) points and level n is reached at the sum of
the first n steps. Reached levels, points and victories are persisted
by the caller, so none of them ever goes back down.
"""

from __future__ import annotations

from .rules import iso, ts

EPS = 1e-9
# A guard against a bad config: levels past this are never computed.
MAX_LEVEL = 10000


def threshold(n, first_step, ratio):
    """Total points needed for level n (0 for level 0)."""
    if n <= 0:
        return 0.0
    if ratio == 1:
        return float(first_step * n)
    return first_step * (ratio ** n - 1) / (ratio - 1)


def level_for(points, first_step, ratio):
    """Highest level whose threshold is <= points."""
    n = 0
    while n < MAX_LEVEL and threshold(n + 1, first_step, ratio) <= points + EPS:
        n += 1
    return n


def update_levels(spec, scored, reached, now):
    """Monotonic levels on cumulative points.

    spec: {first_step, ratio}. scored: [(datetime, points)] for every
    review round in the window, any order. reached: {str(level): iso
    time} from earlier polls; it never shrinks. A level's time is when
    the running total first reached its threshold.
    Returns (new_reached, summary).
    """
    first, ratio = spec["first_step"], spec["ratio"]
    reached = dict(reached or {})
    total, level = 0.0, 0
    for t, pts in sorted(scored, key=lambda x: x[0]):
        total += pts
        while level < MAX_LEVEL and threshold(level + 1, first, ratio) <= total + EPS:
            level += 1
            reached.setdefault(str(level), iso(min(t, now)))
    level = max([int(k) for k in reached] + [0])
    prev, nxt = threshold(level, first, ratio), threshold(level + 1, first, ratio)
    summary = {
        "level": level,
        "points": round(total, 4),
        "points_floor": int(total + EPS),
        "prev_threshold": round(prev, 4),
        "next_threshold": round(nxt, 4),
        "points_in_level": round(max(0.0, total - prev), 4),
        "level_size": round(nxt - prev, 4),
        "reached": [{"level": int(k), "at": reached[k], "threshold": round(threshold(int(k), first, ratio), 4)}
                    for k in sorted(reached, key=int)],
    }
    return reached, summary


def merge_scored(persisted, fresh):
    """N5: per-PR scored rounds that never lose points.

    persisted, fresh: {str(pr): [{at, points}]}. A PR keeps its earlier
    rounds when the fresh total is lower (a reopen, a dismissed review).
    Returns the new map; inputs are not modified."""
    out = {k: list(v) for k, v in (persisted or {}).items()}
    for n, rounds in fresh.items():
        old = sum(r["points"] for r in out.get(n) or [])
        if sum(r["points"] for r in rounds) + EPS >= old:
            out[n] = list(rounds)
    return out


def scored_list(scored_map):
    """[(datetime, points)] from a merge_scored map."""
    return [(ts(r["at"]), r["points"]) for rounds in scored_map.values() for r in rounds]


def sample_points(series, now, start, end, points, bucket_seconds):
    """Points series [{t, points}] for one window.

    Seeded with 0 points at start. After that, at most one sample per
    bucket of bucket_seconds (counted from start): a later poll in the
    same bucket replaces the bucket's sample. The last sample is stamped
    at end on the first poll at or after end; then the series is closed.
    Returns the new list; the input is not modified."""
    series = list(series or [])
    if now < start:
        return series
    if not series:
        series.append({"t": iso(start), "points": 0.0})
    last_t = ts(series[-1]["t"])
    if last_t >= end:
        return series
    t = min(now, end)
    if t <= last_t:
        return series
    sample = {"t": iso(t), "points": round(points, 4)}

    def bucket(x):
        return int((x - start).total_seconds() // bucket_seconds)

    if len(series) > 1 and bucket(last_t) == bucket(t):
        series[-1] = sample
    else:
        series.append(sample)
    return series


# -- victories ---------------------------------------------------------------

VICTORIES = (
    ("room_clear", "Room clear: every assigned PR has a next step", "room"),
    ("inbox_zero", "Inbox zero: no PR waiting on a reviewer", "global"),
    ("year_old_cleared", "No year-old PR waiting on a reviewer", "global"),
)
YEAR_DAYS = 365


def victory_checks(now, open_prs, assigned, turns):
    """{victory id: bool}, true when the condition holds right now.

    room_clear: at least one assigned PR, and no assigned open PR in the
    reviewer's court. inbox_zero: no open non-draft PR in the reviewer's
    court (drafts are never in it). year_old_cleared: no reviewer's-court
    PR created more than YEAR_DAYS days ago."""
    reviewer = [n for n in open_prs if turns[n]["turn"] == "reviewer"]
    return {
        "room_clear": bool(assigned) and not any(n in assigned for n in reviewer),
        "inbox_zero": not reviewer,
        "year_old_cleared": not any((now - ts(open_prs[n]["created_at"])).days > YEAR_DAYS for n in reviewer),
    }


def update_victories(reached, now, statuses, checks):
    """Monotonic victories. reached: {id: iso time}; statuses: {window
    name: "before" | "during" | "after"}. A victory is reached the first
    time its check holds while its window is "during".
    Returns (new_reached, [{id, title, window, reached_at}]) with every
    victory listed; reached_at is null until reached."""
    reached = dict(reached or {})
    out = []
    for vid, title, window in VICTORIES:
        if vid not in reached and statuses.get(window) == "during" and checks.get(vid):
            reached[vid] = iso(now)
        out.append({"id": vid, "title": title, "window": window, "reached_at": reached.get(vid)})
    return reached, out
