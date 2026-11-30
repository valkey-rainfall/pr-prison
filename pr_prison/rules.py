"""Pure rules: bot filtering, the clear-next-step rule, label history,
levels, burn-down sampling, CI streaks and CI commit ranges.

Nothing here does IO. Times in PR records are ISO strings; windows are
timezone-aware datetimes. A window is half-open: start <= t < end.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

OUTCOME_KINDS = ("merged_after_review", "feedback_given", "closed_with_reason", "decision_recorded", "nudged")
# Kinds that count toward the main numbers and levels. "nudged" is shown
# but never counted (owner decision).
COUNTED_KINDS = OUTCOME_KINDS[:4]

PENDING_LABEL = "major-decision-pending"
DECISION_LABELS = {
    "major-decision-approved",
    "major-decision-deferred",
    "stalled",
    "needs-doc-pr",
    "client-changes-needed",
}
FEEDBACK_STATES = {"CHANGES_REQUESTED", "COMMENTED"}
# Review states that show a human looked at the PR (for merged_after_review).
REVIEWED_STATES = {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"}
# Close reasons that explain themselves without a comment.
SELF_EXPLAINING_CLOSE = {"DUPLICATE"}


def ts(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if dt else None


def in_window(t, start, end):
    t = ts(t)
    return t is not None and start <= t < end


def window_status(now, start, end):
    if now < start:
        return "before"
    if now < end:
        return "during"
    return "after"


# -- bots -----------------------------------------------------------------

def is_bot(login, actor_type, bots):
    """bots: set of lower-case logins."""
    if not login:
        return True  # deleted ("ghost") accounts: cannot prove a human acted
    if actor_type == "Bot":
        return True
    low = login.lower()
    return low.endswith("[bot]") or low in bots


def is_human_other(login, actor_type, author, bots):
    """A human who is not the PR author."""
    return not is_bot(login, actor_type, bots) and login != author


# -- the clear-next-step rule ---------------------------------------------

def outcome_events(pr, start, end, bots, stale_days=14):
    """Every outcome event a PR earned in [start, end), earliest first,
    as {kind, at, ...}. A PR can have several of one kind (two reviews).
    Approvals alone never produce an outcome.
    """
    author = pr.get("author", "")
    reviews = pr.get("reviews") or []
    events = pr.get("events") or []
    found = []

    def add(kind, at, **extra):
        found.append({"kind": kind, "at": ts(at), **extra})

    human_reviews = [r for r in reviews if is_human_other(r["author"], r.get("author_type"), author, bots)]
    human_comments_in_window = [
        e for e in events
        if e["type"] == "comment" and in_window(e["at"], start, end)
        and not is_bot(e.get("actor"), e.get("actor_type"), bots)
    ]
    substantive_reviews_in_window = [
        r for r in reviews
        if r.get("substantive") and in_window(r["at"], start, end)
        and not is_bot(r["author"], r.get("author_type"), bots)
    ]

    # 1. merged, with at least one human non-author review before the merge
    merged_at = ts(pr.get("merged_at"))
    if merged_at and start <= merged_at < end:
        if any(r["state"] in REVIEWED_STATES and ts(r["at"]) <= merged_at for r in human_reviews):
            add("merged_after_review", merged_at)

    # 2. human feedback: CHANGES_REQUESTED or COMMENTED, with a body or
    #    inline comments. Also on a needs_nudge PR: a real review is feedback.
    for r in human_reviews:
        if in_window(r["at"], start, end) and is_feedback_review(r, author, bots):
            add("feedback_given", r["at"])

    # 3. closed unmerged, with a human comment (author included) or a reason
    closed_at = ts(pr.get("closed_at"))
    if pr.get("state") == "CLOSED" and not merged_at and closed_at and start <= closed_at < end:
        close_events = [e for e in events if e["type"] == "closed" and in_window(e["at"], start, end)]
        has_reason = any(e.get("reason") in SELF_EXPLAINING_CLOSE for e in close_events)
        if human_comments_in_window or substantive_reviews_in_window or has_reason:
            add("closed_with_reason", closed_at)

    # 4. decision labels added by a human
    other_human_comment = any(e.get("actor") != author for e in human_comments_in_window) or any(
        r["author"] != author for r in substantive_reviews_in_window)
    for e in events:
        if e["type"] != "labeled" or not in_window(e["at"], start, end):
            continue
        if is_bot(e.get("actor"), e.get("actor_type"), bots):
            continue
        label = e.get("label", "")
        if label in DECISION_LABELS or (label == PENDING_LABEL and other_human_comment):
            add("decision_recorded", e["at"], label=label)

    # 5. nudge: on a PR whose turn is needs_nudge at that moment, a plain
    #    human non-author comment (issue comment, or a COMMENTED /
    #    CHANGES_REQUESTED review with no body and no inline comments).
    #    Shown, never counted (see COUNTED_KINDS).
    plain = [ts(e["at"]) for e in human_comments_in_window if e.get("actor") != author]
    plain += [ts(r["at"]) for r in human_reviews
              if in_window(r["at"], start, end) and r["state"] in FEEDBACK_STATES and not r.get("substantive")]
    for t in sorted(plain):
        if classify_turn(pr, None, bots, stale_days, at=t)["reason"] == "needs_nudge":
            add("nudged", t)
            break

    return sorted(found, key=lambda o: (o["at"], OUTCOME_KINDS.index(o["kind"])))


def outcomes_in_window(pr, start, end, bots, stale_days=14):
    """One entry per kind (its first occurrence), earliest first. The
    first counted entry is the PR's outcome for the window; the rest feed
    the event list."""
    first = {}
    for o in outcome_events(pr, start, end, bots, stale_days):
        first.setdefault(o["kind"], o)
    return sorted(first.values(), key=lambda o: (o["at"], OUTCOME_KINDS.index(o["kind"])))


ROUND_CAP = 2.0


def review_rounds(pr, start, end, bots, stale_days=14):
    """Review rounds on one PR in [start, end), for level points.

    A round is one or more counted outcome events (feedback_given,
    merged_after_review, closed_with_reason, decision_recorded) with no
    author response in between: several reviewers before the author
    answers make one round. A new round starts only when an author
    response (commit, force push, author comment or review reply) comes
    after the last event of the previous round. Round k is worth
    1 / 2**(k-1) points; a PR's total in a window is capped at ROUND_CAP.
    Returns [{round, at, points}] (points already capped).
    """
    events = [o for o in outcome_events(pr, start, end, bots, stale_days) if o["kind"] in COUNTED_KINDS]
    if not events:
        return []
    activity, _ = author_activity_times(pr, bots)
    rounds = [{"round": 1, "at": events[0]["at"]}]
    last = events[0]["at"]
    for e in events[1:]:
        if any(last < a < e["at"] for a in activity):
            rounds.append({"round": len(rounds) + 1, "at": e["at"]})
        last = e["at"]
    total = 0.0
    for r in rounds:
        value = 1.0 / (2 ** (r["round"] - 1))
        r["points"] = max(0.0, min(value, ROUND_CAP - total))
        total += r["points"]
    return rounds


def counted_outcome(outcomes):
    """The outcome that counts for a PR in a window: the first one of a
    counted kind (never "nudged"). Returns None when there is none."""
    for o in outcomes:
        if o["kind"] in COUNTED_KINDS:
            return o
    return None


def is_decision(outcome):
    """Does this outcome record a core-team decision on a pending PR?"""
    if outcome["kind"] in ("merged_after_review", "closed_with_reason"):
        return True
    return outcome["kind"] == "decision_recorded" and outcome.get("label") != PENDING_LABEL


# -- state at a past time -------------------------------------------------

def labels_at(pr, t):
    """Labels a PR had at time t, rebuilt from current labels and events."""
    labels = set(pr.get("labels") or [])
    later = sorted((e for e in pr.get("events") or []
                    if e["type"] in ("labeled", "unlabeled") and ts(e["at"]) > t),
                   key=lambda e: ts(e["at"]), reverse=True)
    for e in later:
        if e["type"] == "labeled":
            labels.discard(e["label"])
        else:
            labels.add(e["label"])
    return labels


def was_open_at(pr, t):
    """For a detail PR (any state) or an open-snapshot PR (no state key)."""
    created = ts(pr["created_at"])
    if created > t:
        return False
    if pr.get("state", "OPEN") == "OPEN":
        return True
    closed = ts(pr.get("closed_at") or pr.get("merged_at"))
    return closed is None or closed > t


# -- whose turn ------------------------------------------------------------
#
# A deterministic, per-PR "whose turn is it" classifier. The ideas (feedback
# hands the PR to the author, an author response hands it back for
# re-review, an approval older than the latest push is stale, TSC labels
# own the PR) come from the event-sourced reviewer state machine in
# https://github.com/valkey-io/valkey-maintainer-view (scripts/pr_state.py,
# docs/pr-classifier-state-machine-plan.md). That repo has no license, so
# no code was copied; this is a smaller, independent implementation.

TURNS = ("author", "reviewer", "tsc", "merge_ready", "none")
TSC_LABELS = {PENDING_LABEL, "major-decision-deferred", "major-decision-pending-auto-approve"}
CODE_EVENTS = {"commit", "push"}


def _before(t, limit):
    return t is not None and (limit is None or t < limit)


def is_feedback_review(r, author, bots):
    """A real review: human, not the author, CHANGES_REQUESTED or
    COMMENTED, with a non-empty body or at least one inline comment."""
    if not is_human_other(r["author"], r.get("author_type"), author, bots):
        return False
    return r["state"] in FEEDBACK_STATES and bool(r.get("substantive"))


def author_activity_times(pr, bots, limit=None):
    """(all author responses, code pushes) before limit, as sorted datetimes.
    Commits and force pushes count whoever pushed them (not bots); comments
    and review replies count only when the PR author wrote them."""
    author = pr.get("author", "")
    code, other = [], []
    for e in pr.get("events") or []:
        t = ts(e["at"])
        if not _before(t, limit):
            continue
        if e["type"] in CODE_EVENTS:
            if e["type"] == "push" and is_bot(e.get("actor"), e.get("actor_type"), bots):
                continue
            code.append(t)
        elif e["type"] == "comment" and e.get("actor") == author:
            other.append(t)
    last_commit = ts(pr.get("last_commit_at"))
    if _before(last_commit, limit):
        code.append(last_commit)
    for r in pr.get("reviews") or []:
        t = ts(r["at"])
        if r["author"] == author and _before(t, limit):
            other.append(t)
    return sorted(code + other), sorted(code)


def classify_turn(pr, now, bots, stale_days=14, at=None):
    """Whose move is it? Returns {turn, reason, since}.

    at=None classifies the PR now, with its current labels, CI and merge
    state. With at=<datetime> it rebuilds the turn from reviews and
    events before that time only (CI and conflicts are not known then).
    """
    t = at or now
    stale = timedelta(days=stale_days)

    def result(turn, reason, since):
        return {"turn": turn, "reason": reason, "since": iso(ts(since)) if since else None}

    def author_court(reason, since):
        if since is not None and t - since > stale:
            return result("reviewer", "needs_nudge", since)
        return result("author", reason, since)

    if pr.get("draft"):
        return result("none", "draft", None)
    labels = labels_at(pr, at) if at else set(pr.get("labels") or [])
    if labels & TSC_LABELS:
        return result("tsc", "major_decision", None)

    author = pr.get("author", "")
    reviews = [r for r in pr.get("reviews") or [] if _before(ts(r["at"]), at)]
    feedback = [ts(r["at"]) for r in reviews if is_feedback_review(r, author, bots)]
    last_feedback = max(feedback) if feedback else None
    activity, code = author_activity_times(pr, bots, at)
    last_activity = activity[-1] if activity else None
    last_code = code[-1] if code else None

    if last_feedback and (last_activity is None or last_activity <= last_feedback):
        return author_court("feedback_given", last_feedback)

    if at is None:
        since = last_activity or ts(pr["created_at"])
        if pr.get("mergeable") == "CONFLICTING":
            return author_court("merge_conflict", since)
        if pr.get("ci") in ("FAILURE", "ERROR"):
            return author_court("ci_failing", since)

    human = [r for r in reviews if is_human_other(r["author"], r.get("author_type"), author, bots)]
    approvals = [ts(r["at"]) for r in human if r["state"] == "APPROVED"]
    current = [a for a in approvals if last_code is None or a >= last_code]
    decision_ok = at is None and pr.get("review_decision") in ("APPROVED", "")

    if last_feedback and last_activity > last_feedback:
        if not any(ts(r["at"]) > last_activity for r in human):
            return result("reviewer", "rereview_after_author_response", last_activity)
    if current and decision_ok:
        return result("merge_ready", "approved", max(current))
    if approvals and not current:
        return result("reviewer", "approval_stale_head", last_code)
    if current:
        return result("reviewer", "needs_more_approvals", max(current))
    if not human:
        return result("reviewer", "first_review", ts(pr["created_at"]))
    return result("reviewer", "review", max(ts(r["at"]) for r in human))


def has_human_review(pr, bots):
    author = pr.get("author", "")
    return any(is_human_other(r["author"], r.get("author_type"), author, bots) for r in pr.get("reviews") or [])


AGE_BUCKETS = (("lt_30d", 30), ("d30_90", 90), ("d90_365", 365), ("gt_365d", None))


def age_bucket(created_at, now):
    days = (now - ts(created_at)).days
    for name, limit in AGE_BUCKETS:
        if limit is None or days < limit:
            return name
    return AGE_BUCKETS[-1][0]


# -- levels ---------------------------------------------------------------

def update_levels(thresholds, scored, reached, now):
    """Monotonic levels on cumulative points.

    thresholds: sorted cumulative point totals. scored: [(datetime, points)]
    for every review round in the window, any order. reached: {str(threshold):
    iso time} from earlier polls; it never shrinks, so a level stays reached
    even when points later drop (a reopen undoes a closed_with_reason).
    A level's time is when the running total first reached it.
    Returns (new_reached, summary).
    """
    reached = dict(reached or {})
    total, crossing = 0.0, {}
    for t, pts in sorted(scored, key=lambda x: x[0]):
        total += pts
        for th in thresholds:
            if th not in crossing and total + 1e-9 >= th:
                crossing[th] = min(t, now)
    for th in thresholds:
        if str(th) not in reached and th in crossing:
            reached[str(th)] = iso(crossing[th])
    level = sum(1 for th in thresholds if str(th) in reached)
    prev = thresholds[level - 1] if level > 0 else 0
    nxt = thresholds[level] if level < len(thresholds) else None
    summary = {
        "level": level,
        "max_level": len(thresholds),
        "points": round(total, 4),
        "points_floor": int(total + 1e-9),
        "previous_threshold": prev,
        "next_threshold": nxt,
        "thresholds": list(thresholds),
        "reached": [{"level": i + 1, "threshold": th, "at": reached[str(th)]}
                    for i, th in enumerate(thresholds) if str(th) in reached],
    }
    return reached, summary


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
              "merge_ready": "merge_ready", "none": "draft"}


def court_counts(turns, numbers):
    """{reviewer, author, tsc, merge_ready, draft} counts over `numbers`.
    reviewer includes needs_nudge and rereview PRs."""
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


# -- mainline CI ----------------------------------------------------------

PASS = {"success"}
NEUTRAL = {"cancelled", "skipped", "neutral", "stale", ""}


def ci_status(runs_newest_first, room_start, global_start):
    """Passing/failing from completed runs, ignoring cancelled/skipped ones.

    failure_began_at is the finish time of the oldest failing run in the
    current failure streak; exact is False when the streak runs past the
    runs we have, so it began even earlier.
    """
    decisive = [r for r in runs_newest_first if r.get("conclusion") not in NEUTRAL]
    if not decisive:
        return {"state": "unknown", "latest_at": None, "failure_began_at": None,
                "failure_began_exact": None, "failure_after_room_start": None,
                "failure_after_global_start": None}
    latest = decisive[0]
    if latest["conclusion"] in PASS:
        return {"state": "passing", "latest_at": latest.get("finished_at") or latest.get("at"),
                "failure_began_at": None, "failure_began_exact": None,
                "failure_after_room_start": False, "failure_after_global_start": False}
    began, exact = None, False
    for r in decisive:
        if r["conclusion"] in PASS:
            exact = True
            break
        began = ts(r.get("finished_at") or r.get("at"))
    return {
        "state": "failing",
        "latest_at": latest.get("finished_at") or latest.get("at"),
        "failure_began_at": iso(began),
        "failure_began_exact": exact,
        "failure_after_room_start": bool(exact and began >= room_start),
        "failure_after_global_start": bool(exact and began >= global_start),
    }


SUPERSEDED = {"cancelled", "skipped"}
PR_REF = re.compile(r"\(#(\d+)\)")


def commit_summary(sha, message):
    first = (message or "").splitlines()[0] if message else ""
    m = PR_REF.findall(first)
    return {"sha": sha[:10], "title": first[:200], "pr": int(m[-1]) if m else None}


def plan_commit_ranges(runs_oldest_first):
    """Decide which commit range each run newly covers.

    A run covers the commits after the head of the nearest earlier run
    that actually tested something (not cancelled or skipped) up to its
    own head. A cancelled or skipped run covers nothing itself; its
    commits move to the next run that is not cancelled. Returns a list of
    (run, base_sha or None, superseded_run_ids) in the input order. The
    oldest run has no base and gets None.
    """
    plan = []
    base = None
    pending_superseded = []
    for run in runs_oldest_first:
        if run.get("conclusion") in SUPERSEDED:
            plan.append((run, None, []))
            pending_superseded.append(run["id"])
            continue
        plan.append((run, base, list(pending_superseded)))
        pending_superseded = []
        base = run["head_sha"]
    return plan
