"""The clear-next-step rule and review rounds. Pure: no IO.

A window is half-open: start <= t < end. Every function takes a
rules.Policy (bots, stale days, summary review rule).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .rules import (
    PENDING_LABEL,
    author_activity_times,
    classify_turn,
    in_window,
    is_bot,
    is_human_other,
    review_kind,
    ts,
)

OUTCOME_KINDS = ("merged_after_review", "feedback_given", "closed_with_reason", "decision_recorded",
                 "nudged", "thread_reply")
# Kinds that count toward the main numbers and levels. "nudged" and
# "thread_reply" are shown but never counted (owner decision).
COUNTED_KINDS = OUTCOME_KINDS[:4]

DECISION_LABELS = {
    "major-decision-approved",
    "major-decision-deferred",
    # Process labels. They record that the PR is blocked, which the owner
    # counts as a clear next step ("blocked" in KR kd82b0da0).
    "stalled",
    "needs-doc-pr",
    "client-changes-needed",
}
# Close reasons that explain themselves without a comment.
SELF_EXPLAINING_CLOSE = {"DUPLICATE"}
# The comment that explains a close (S5) or a pending decision (N4) must
# be this close to the close / label event.
EXPLAIN_WINDOW = timedelta(hours=24)
EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)
ROUND_CAP = 2.0


def _first_after(times, t):
    return next((a for a in times if a > t), None)


def feedback_credits(pr, policy, activity, reviews=None):
    """[(credit time, review time)] for every feedback review of a PR.
    A summary_wait review is credited at the first author response after
    it, or not at all."""
    author, out = pr.get("author", ""), []
    for r in pr.get("reviews") if reviews is None else reviews:
        kind, t = review_kind(r, author, policy), ts(r["at"])
        if kind == "feedback":
            out.append((t, t))
        elif kind == "summary_wait":
            credit = _first_after(activity, t)
            if credit is not None:
                out.append((credit, t))
    return out


def _comment_items(pr):
    """[(time, actor, actor_type)] of issue comments and of reviews with
    a body or inline comments."""
    items = [(ts(e["at"]), e.get("actor"), e.get("actor_type")) for e in pr.get("events") or []
             if e["type"] == "comment"]
    items += [(ts(r["at"]), r["author"], r.get("author_type")) for r in pr.get("reviews") or []
              if r.get("body_len") or r.get("inline")]
    return items


# -- one rule per kind -----------------------------------------------------

def _merged_event(pr, policy, activity):
    """merged_after_review (S6): before the merge, a human non-author
    APPROVED or CHANGES_REQUESTED review, or a review that passes the
    feedback test. Flags a merge whose approvals are all on an older head
    (shown, not counted)."""
    merged_at = ts(pr.get("merged_at"))
    author = pr.get("author", "")
    before = [r for r in pr.get("reviews") or [] if ts(r["at"]) <= merged_at
              and is_human_other(r["author"], r.get("author_type"), author, policy.bots)]
    ok = any(r["state"] in ("APPROVED", "CHANGES_REQUESTED") for r in before) or any(
        credit <= merged_at for credit, _ in feedback_credits(pr, policy, activity, before))
    if not ok:
        return None
    approvals = [r for r in before if r["state"] == "APPROVED"]
    head = pr.get("head_oid") or ""
    older = bool(approvals and head and all(r.get("commit") and r["commit"] != head for r in approvals))
    return {"kind": "merged_after_review", "at": merged_at, "approved_on_older_head": older}


def _closed_event(pr, policy):
    """closed_with_reason (S5): a human closed the PR, and the closer or
    a non-author human commented within EXPLAIN_WINDOW before the close
    (or the close reason is DUPLICATE)."""
    closed_at = ts(pr.get("closed_at"))
    # The ClosedEvent time can be a second after closedAt (seen on #5629).
    closes = sorted((e for e in pr.get("events") or [] if e["type"] == "closed"), key=lambda e: ts(e["at"]))
    if not closes:
        return None
    close, bots, author = closes[-1], policy.bots, pr.get("author", "")
    closer, ref = close.get("actor"), max(closed_at, ts(close["at"]))
    if is_bot(closer, close.get("actor_type"), bots):
        return None
    explained = close.get("reason") in SELF_EXPLAINING_CLOSE or any(
        ref - EXPLAIN_WINDOW <= t <= ref and not is_bot(who, kind, bots)
        and (who == closer or who != author)
        for t, who, kind in _comment_items(pr))
    return {"kind": "closed_with_reason", "at": closed_at} if explained else None


def _decision_events(pr, start, end, policy):
    """decision_recorded: a human adds a decision label; or adds the
    pending label with a non-author human comment within EXPLAIN_WINDOW
    of the label event (N4)."""
    author, bots, out = pr.get("author", ""), policy.bots, []
    comments = [t for t, who, kind in _comment_items(pr) if is_human_other(who, kind, author, bots)]
    for e in pr.get("events") or []:
        if e["type"] != "labeled" or not in_window(e["at"], start, end):
            continue
        if is_bot(e.get("actor"), e.get("actor_type"), bots):
            continue
        label, t = e.get("label", ""), ts(e["at"])
        explained = any(abs(c - t) <= EXPLAIN_WINDOW for c in comments)
        if label in DECISION_LABELS or (label == PENDING_LABEL and explained):
            out.append({"kind": "decision_recorded", "at": t, "label": label})
    return out


def _shown_events(pr, start, end, policy):
    """Events shown in the feed but never counted: "thread_reply" (a
    reply in a human's review thread), and one "nudged" (a plain human
    non-author comment on a PR whose turn is needs_nudge at that moment)."""
    author, bots, out = pr.get("author", ""), policy.bots, []
    plain = [ts(e["at"]) for e in pr.get("events") or []
             if e["type"] == "comment" and in_window(e["at"], start, end)
             and is_human_other(e.get("actor"), e.get("actor_type"), author, bots)]
    for r in pr.get("reviews") or []:
        if not in_window(r["at"], start, end):
            continue
        kind = review_kind(r, author, policy)
        if kind == "plain":
            plain.append(ts(r["at"]))
        elif kind == "reply_human":
            out.append({"kind": "thread_reply", "at": ts(r["at"])})
    for t in sorted(plain):
        if classify_turn(pr, None, policy, at=t)["reason"] == "needs_nudge":
            out.append({"kind": "nudged", "at": t})
            break
    return out


# -- per PR and window -----------------------------------------------------

def outcome_events(pr, start, end, policy, shown=True):
    """Every outcome event a PR earned in [start, end), earliest first,
    as {kind, at, basis, ...}. basis is the time of the act itself (the
    review time of a summary review that is credited later); at is when
    it counts. A PR can have several events of one kind (two reviews).
    Approvals alone never produce an outcome. shown=False leaves out the
    never-counted kinds (cheaper)."""
    activity, _ = author_activity_times(pr, policy.bots)
    found = []
    merged_at = ts(pr.get("merged_at"))
    if merged_at and start <= merged_at < end:
        found.append(_merged_event(pr, policy, activity))
    for credit, basis in feedback_credits(pr, policy, activity):
        if in_window(credit, start, end) and in_window(basis, start, end):
            found.append({"kind": "feedback_given", "at": credit, "basis": basis})
    closed_at = ts(pr.get("closed_at"))
    if pr.get("state") == "CLOSED" and not merged_at and closed_at and start <= closed_at < end:
        found.append(_closed_event(pr, policy))
    found.extend(_decision_events(pr, start, end, policy))
    if shown:
        found.extend(_shown_events(pr, start, end, policy))
    found = [dict(o, basis=o.get("basis", o["at"])) for o in found if o]
    return sorted(found, key=lambda o: (o["at"], OUTCOME_KINDS.index(o["kind"])))


def outcomes_in_window(pr, start, end, policy):
    """One entry per kind (its first occurrence), earliest first. The
    first counted entry is the PR's outcome for the window; the rest feed
    the event list."""
    first = {}
    for o in outcome_events(pr, start, end, policy):
        first.setdefault(o["kind"], o)
    return sorted(first.values(), key=lambda o: (o["at"], OUTCOME_KINDS.index(o["kind"])))


def review_rounds(pr, start, end, policy):
    """Review rounds on one PR in [start, end), for level points.

    A round is one or more counted outcome events with no author response
    in between: several reviewers before the author answers make one
    round. A new round starts only when an author response comes after
    the last event of the previous round. A round that began before the
    window (a counted event before start with no author response since)
    is not counted again inside the window (N3). Round k in the window is
    worth 1 / 2**(k-1) points; a PR's total in a window is capped at
    ROUND_CAP. Events are ordered by the time of the act (basis).
    Returns [{round, at, points}] (points capped; at = credit time).
    """
    events = sorted(outcome_events(pr, start, end, policy, shown=False), key=lambda o: o["basis"])
    if not events:
        return []
    activity, _ = author_activity_times(pr, policy.bots)
    prior = [o["basis"] for o in outcome_events(pr, EPOCH, start, policy, shown=False)]
    last = max(prior) if prior else None
    rounds = []
    for e in events:
        if last is None or any(last < a < e["basis"] for a in activity):
            rounds.append({"round": len(rounds) + 1, "at": e["at"]})
        last = e["basis"] if last is None else max(last, e["basis"])
    total = 0.0
    for r in rounds:
        r["points"] = max(0.0, min(1.0 / (2 ** (r["round"] - 1)), ROUND_CAP - total))
        total += r["points"]
    return rounds


def counted_outcome(outcomes):
    """The outcome that counts for a PR in a window: the first one of a
    counted kind (never "nudged" or "thread_reply"). None when none."""
    for o in outcomes:
        if o["kind"] in COUNTED_KINDS:
            return o
    return None


def is_decision(outcome):
    """Does this outcome record a core-team decision on a pending PR?"""
    if outcome["kind"] in ("merged_after_review", "closed_with_reason"):
        return True
    return outcome["kind"] == "decision_recorded" and outcome.get("label") != PENDING_LABEL
