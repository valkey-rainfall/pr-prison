"""The clear-next-step rule and review points. Pure: no IO.

A window is half-open: start <= t < end. Every function takes a
rules.Policy (bots, stale days, comment length, size weight).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from .rules import (
    PENDING_LABEL,
    author_activity_times,
    human_comment_event,
    in_window,
    inactive_at,
    is_bot,
    is_bot_comment,
    is_human_other,
    is_substantial,
    review_kind,
    size_weight,
    ts,
)

OUTCOME_KINDS = ("merged_after_review", "review_given", "comment_given", "closed_with_reason",
                 "blocked_with_reason", "sent_to_tsc", "nudged")
# Kinds that count toward the main numbers (a clear next step). "nudged"
# is shown but never counted (owner decision).
COUNTED_KINDS = OUTCOME_KINDS[:6]
# Counted kinds that form review rounds and earn points.
# blocked_with_reason and sent_to_tsc count as a clear next step but earn
# no points (owner decision, 2026-12-04): finding that a PR is blocked or
# needs a TSC decision is a resolution, recording the TSC decision itself
# (major-decision-approved / -deferred) is not tracked at all. The TSC
# court in rules.classify_turn is separate and unchanged.
ROUND_KINDS = {"merged_after_review", "review_given", "comment_given", "closed_with_reason"}

# Process labels. They record that the PR is blocked, which the owner
# counts as a clear next step ("blocked" in KR kd82b0da0). They and the
# pending label count only with a reason: a non-author human comment
# within EXPLAIN_WINDOW, and a labeler who is not the author.
PROCESS_LABELS = {
    "stalled",
    "needs-doc-pr",
    "client-changes-needed",
}
# Close reasons that explain themselves without a comment.
SELF_EXPLAINING_CLOSE = {"DUPLICATE"}
# The comment that explains a close (S5), a process label or the pending
# label (N4) must be this close to the close / label event.
EXPLAIN_WINDOW = timedelta(hours=24)
EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)


def _comment_items(pr, policy):
    """[(time, actor, actor_type)] of issue comments (not bot comments,
    see rules.is_bot_comment) and of reviews with a body or inline
    comments."""
    items = [(ts(e["at"]), e.get("actor"), e.get("actor_type"),
              is_substantial(e.get("body_len"), e.get("suggestion"), policy)) for e in pr.get("events") or []
             if e["type"] == "comment"
             and not is_bot_comment(e.get("actor"), e.get("actor_type"), e.get("marker_match"), policy)]
    items += [(ts(r["at"]), r["author"], r.get("author_type"), is_substantive_review(r, policy))
              for r in pr.get("reviews") or [] if r.get("body_len") or r.get("inline")]
    return items


def is_substantive_review(r, policy):
    """A review with at least one inline comment or a body of at least
    comment_min_chars (bounty_requires_substance)."""
    return int(r.get("inline") or 0) > 0 or int(r.get("body_len") or 0) >= policy.comment_min_chars


def human_comments(pr, policy):
    """[(time, substantial, template, text hash, avatar_url)] of human
    non-author comments: issue comments and review-thread replies (reviews
    whose inline comments are all replies). Substantial = at least
    comment_min_chars without quoted lines, or a suggestion block.
    template = an issue comment whose text hash is in
    policy.template_hashes. The hash is "" for replies."""
    author, out = pr.get("author", ""), []
    for e in pr.get("events") or []:
        if human_comment_event(e, author, policy):
            out.append((ts(e["at"]), is_substantial(e.get("body_len"), e.get("suggestion"), policy),
                        e.get("text_hash") in policy.template_hashes, e.get("text_hash") or "",
                        e.get("avatar_url") or ""))
    for r in pr.get("reviews") or []:
        kind = review_kind(r, author, policy)
        if kind in ("reply_human", "reply_bot"):
            out.append((ts(r["at"]), is_substantial(r.get("reply_len"), r.get("reply_suggestion"), policy),
                        False, "", r.get("avatar_url") or ""))
        elif kind == "plain":
            out.append((ts(r["at"]), False, False, "", r.get("avatar_url") or ""))
    return out


def template_hashes(records, start, end, policy):
    """Text hashes of human non-author issue comments (any length; bot
    comments excluded, see rules.is_bot_comment) in [start, end) that
    appear on at least policy.template_min_prs distinct PRs. records:
    iterable of (PR key, record). Empty when the rule is off. shortcut: thread replies are not hashed; add their hash to the
    thread lookup if template replies show up."""
    if not policy.template_min_prs:
        return frozenset()
    prs = defaultdict(set)
    for key, pr in records:
        author = pr.get("author", "")
        for e in pr.get("events") or []:
            if e.get("text_hash") and in_window(e["at"], start, end) and human_comment_event(e, author, policy):
                prs[e["text_hash"]].add(key)
    return frozenset(h for h, keys in prs.items() if len(keys) >= policy.template_min_prs)


# -- one rule per kind -----------------------------------------------------

def _merged_event(pr, policy):
    """merged_after_review (S6): a human non-author review (see
    rules.review_kind) before the merge. Flags a merge whose approvals
    are all on an older head (shown, not counted)."""
    merged_at = ts(pr.get("merged_at"))
    author = pr.get("author", "")
    before = [r for r in pr.get("reviews") or [] if ts(r["at"]) <= merged_at
              and review_kind(r, author, policy) == "review"]
    if not before:
        return None
    approvals = [r for r in before if r["state"] == "APPROVED"]
    head = pr.get("head_oid") or ""
    older = bool(approvals and head and all(r.get("commit") and r["commit"] != head for r in approvals))
    avatar = ""
    if pr.get("merged_by_avatar") and not is_bot(pr.get("merged_by"), pr.get("merged_by_type"), policy.bots):
        avatar = pr["merged_by_avatar"]
    else:
        for group in (approvals, before):
            with_av = sorted((r for r in group if r.get("avatar_url")), key=lambda r: ts(r["at"]))
            if with_av:
                avatar = with_av[-1]["avatar_url"]
                break
    out = {"kind": "merged_after_review", "at": merged_at, "approved_on_older_head": older,
           "substantive": any(is_substantive_review(r, policy) for r in before)}
    if avatar:
        out["avatar_url"] = avatar
    return out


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
    reasons = [substantial for t, who, kind, substantial in _comment_items(pr, policy)
               if ref - EXPLAIN_WINDOW <= t <= ref and not is_bot(who, kind, bots)
               and (who == closer or who != author)]
    if not reasons and close.get("reason") not in SELF_EXPLAINING_CLOSE:
        return None
    out = {"kind": "closed_with_reason", "at": closed_at, "substantive": any(reasons)}
    if close.get("avatar_url"):
        out["avatar_url"] = close["avatar_url"]
    return out


def _label_events(pr, start, end, policy):
    """blocked_with_reason (a process label) and sent_to_tsc (the pending
    label, N4): a human who is not the author adds the label, with a
    non-author human comment within EXPLAIN_WINDOW of the label event."""
    author, bots, out = pr.get("author", ""), policy.bots, []
    comments = [t for t, who, who_type, _ in _comment_items(pr, policy) if is_human_other(who, who_type, author, bots)]
    for e in pr.get("events") or []:
        label = e.get("label")
        kind = "sent_to_tsc" if label == PENDING_LABEL else "blocked_with_reason" if label in PROCESS_LABELS else None
        if e["type"] != "labeled" or not kind or not in_window(e["at"], start, end):
            continue
        if is_bot(e.get("actor"), e.get("actor_type"), bots) or e.get("actor") == author:
            continue
        t = ts(e["at"])
        if any(abs(c - t) <= EXPLAIN_WINDOW for c in comments):
            item = {"kind": kind, "at": t, "label": label}
            if e.get("avatar_url"):
                item["avatar_url"] = e["avatar_url"]
            out.append(item)
    return out


def _comment_events(pr, start, end, policy, shown):
    """comment_given for each substantial human non-author comment that
    is not a template; one "nudged" (shown, never counted) for the first
    template comment or the first short comment made while the PR was
    inactive (rules.inactive_at); it has template: True when a template
    comment caused it. Other short comments are ignored."""
    out, nudged = [], not shown
    for t, substantial, template, text_hash, avatar in sorted(human_comments(pr, policy)):
        if not in_window(t, start, end):
            continue
        if substantial and not template:
            item = {"kind": "comment_given", "at": t, "substantive": True, "text_hash": text_hash}
            if avatar:
                item["avatar_url"] = avatar
            out.append(item)
        elif not nudged and (template or inactive_at(pr, t, policy)):
            nudge = {"kind": "nudged", "at": t}
            if template:
                nudge["template"] = True
            out.append(nudge)
            nudged = True
    return out


# -- per PR and window -----------------------------------------------------

def outcome_events(pr, start, end, policy, shown=True):
    """Every outcome event a PR earned in [start, end), earliest first,
    as {kind, at, ...}. A PR can have several events of one kind (two
    reviews). shown=False leaves out the never-counted "nudged" kind."""
    author = pr.get("author", "")
    found = []
    merged_at = ts(pr.get("merged_at"))
    if merged_at and start <= merged_at < end:
        found.append(_merged_event(pr, policy))
    for r in pr.get("reviews") or []:
        if in_window(r["at"], start, end) and review_kind(r, author, policy) == "review":
            item = {"kind": "review_given", "at": ts(r["at"]), "state": r["state"],
                    "substantive": is_substantive_review(r, policy)}
            if r.get("avatar_url"):
                item["avatar_url"] = r["avatar_url"]
            found.append(item)
    found.extend(_comment_events(pr, start, end, policy, shown))
    closed_at = ts(pr.get("closed_at"))
    if pr.get("state") == "CLOSED" and not merged_at and closed_at and start <= closed_at < end:
        found.append(_closed_event(pr, policy))
    found.extend(_label_events(pr, start, end, policy))
    return sorted((o for o in found if o), key=lambda o: (o["at"], OUTCOME_KINDS.index(o["kind"])))


def outcomes_in_window(pr, start, end, policy):
    """One entry per kind (its first occurrence), earliest first. The
    first counted entry is the PR's outcome for the window; the rest feed
    the event list."""
    first = {}
    for o in outcome_events(pr, start, end, policy):
        first.setdefault(o["kind"], o)
    return sorted(first.values(), key=lambda o: (o["at"], OUTCOME_KINDS.index(o["kind"])))


def _round_starts(pr, start, end, policy):
    """The events that open a new review round in the window."""
    events = [o for o in outcome_events(pr, start, end, policy, shown=False) if o["kind"] in ROUND_KINDS]
    if not events:
        return []
    activity, _ = author_activity_times(pr, policy.bots)
    prior = [o["at"] for o in outcome_events(pr, EPOCH, start, policy, shown=False) if o["kind"] in ROUND_KINDS]
    last = max(prior) if prior else None
    opened = []
    for e in events:
        if last is None or any(last < a < e["at"] for a in activity):
            opened.append(e)
        last = e["at"]
    return opened


def review_rounds(pr, start, end, policy):
    """Point entries for one PR in [start, end), for levels.

    A review round is one or more round events (review_given,
    comment_given, merged_after_review, closed_with_reason) with no author
    response in between: several reviewers before the author answers
    make one round. A new round starts only when an author response comes
    after the last event of the previous round. A round that began before
    the window (a round event before start with no author response since)
    is not counted again inside the window (N3). Round k in the window is
    worth w * first_round * round_ratio**(k-1), w = rules.size_weight (1
    when off). A PR's total in a window is capped at pr_cap * w (policy
    fields). blocked_with_reason and sent_to_tsc events earn nothing.
    Returns [{kind: "round", round, at, event, weight, points}]
    in time order; event is the outcome kind that earned the entry,
    points are already capped.
    """
    w = size_weight(pr, policy)
    entries = [{"kind": "round", "round": k + 1, "at": e["at"], "event": e["kind"], "weight": w,
                "value": w * policy.first_round * policy.round_ratio ** k,
                "substantive": bool(e.get("substantive")), "text_hash": e.get("text_hash") or ""}
               for k, e in enumerate(_round_starts(pr, start, end, policy))]
    total, cap = 0.0, policy.pr_cap * w
    for e in sorted(entries, key=lambda e: e["at"]):
        e["points"] = max(0.0, min(e.pop("value"), cap - total))
        total += e["points"]
    return sorted(entries, key=lambda e: e["at"])


def counted_outcome(outcomes):
    """The outcome that counts for a PR in a window: the first one of a
    counted kind (never "nudged"). None when none."""
    for o in outcomes:
        if o["kind"] in COUNTED_KINDS:
            return o
    return None
