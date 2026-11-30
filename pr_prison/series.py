"""Time series sampling for the burn-down charts. Pure: no IO."""

from __future__ import annotations

from .rules import iso, ts


# -- time series sampling --------------------------------------------------

def sample_series(series, now, start, end, values, min_seconds, start_values=None, compare_keys=None):
    """Append a sample {t, **values} when the window is active.

    - nothing before start or at/after end (one last sample is taken on
      the first poll at or after end, stamped at end, so the series closes)
    - the first sample of a window is seeded at start with start_values
    - samples are at least min_seconds apart, except when values change
      (only compare_keys are compared, when given)
    Returns the (possibly new) list; the input list is not modified.
    """
    series = list(series or [])
    if now < start:
        return series
    if series and ts(series[-1]["t"]) >= end:
        return series  # window closed
    if not series and start_values is not None:
        series.append({"t": iso(start), **start_values})
    t = min(now, end)
    last = series[-1] if series else None
    if last is not None:
        keys = compare_keys if compare_keys is not None else list(values)
        same = all(last.get(k) == values[k] for k in keys)
        too_soon = (t - ts(last["t"])).total_seconds() < min_seconds
        if t <= ts(last["t"]) or (same and too_soon and t < end):
            return series
    series.append({"t": iso(t), **values})
    return series


COURT_KEYS = {"reviewer": "reviewer", "author": "author", "tsc": "tsc",
              "merge_ready": "merge_ready", "abandoned_candidate": "possibly_abandoned", "none": "draft"}


def court_counts(turns, numbers):
    """{reviewer, author, tsc, merge_ready, possibly_abandoned, draft}
    counts over `numbers`. reviewer includes needs_nudge and rereview
    PRs; possibly_abandoned is turn abandoned_candidate."""
    counts = {v: 0 for v in COURT_KEYS.values()}
    for n in numbers:
        counts[COURT_KEYS[turns[n]["turn"]]] += 1
    return counts


def sample_courts(state, now, start, end, numbers, turns, min_seconds, on_change=True):
    """Reviewer-court burn-down: sample court counts during [start, end).

    state: {"series": [...], "base": {number: turn}} from earlier polls.
    Each sample also records moves since the previous sample:
    to_author (reviewer -> author, feedback landed) and to_reviewer
    (author -> reviewer, the author responded or went stale). PRs that
    closed or appeared in between are not moves. The series can rise.
    Returns the new state (the input is not modified).
    """
    state = {"series": list((state or {}).get("series") or []), "base": dict((state or {}).get("base") or {})}
    base = state["base"]
    to_author = sum(1 for n in numbers if base.get(str(n)) == "reviewer" and turns[n]["turn"] == "author")
    to_reviewer = sum(1 for n in numbers if base.get(str(n)) == "author" and turns[n]["turn"] == "reviewer")
    counts = court_counts(turns, numbers)
    values = dict(counts, to_author=to_author, to_reviewer=to_reviewer)
    before = len(state["series"])
    # A move is always worth a sample, even when the counts cancel out.
    if on_change:
        state["series"] = sample_series(state["series"], now, start, end, values,
                                        0 if (to_author or to_reviewer) else min_seconds,
                                        compare_keys=list(counts))
    else:
        state["series"] = sample_series(state["series"], now, start, end, values, min_seconds,
                                        compare_keys=[])
    if len(state["series"]) != before:
        state["base"] = {str(n): turns[n]["turn"] for n in numbers}
    return state
