"""Pure rules about one PR: bots, what a review is, author responses,
label history and whose turn it is.

Nothing here does IO. Times in PR records are ISO strings; windows are
timezone-aware datetimes. A window is half-open: start <= t < end.
Outcomes and review rounds are in outcomes.py, levels in levels.py,
series sampling in series.py, mainline CI in ci.py.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

PENDING_LABEL = "major-decision-pending"
FEEDBACK_STATES = {"CHANGES_REQUESTED", "COMMENTED"}
SUMMARY_RULES = ("count", "min_chars", "on_author_response")


@dataclasses.dataclass(frozen=True)
class Policy:
    """Rule settings from the config.

    summary_rule decides when a summary-only review (CHANGES_REQUESTED
    or COMMENTED, a body, no inline comment) is feedback:
      count               always
      min_chars           when the body has at least summary_min_chars
                          characters (shorter ones are plain comments)
      on_author_response  when the PR author responds after it; it is
                          counted at the time of that response
    """
    bots: frozenset = frozenset()
    stale_days: int = 14
    summary_rule: str = "min_chars"
    summary_min_chars: int = 80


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


# -- what a review is ------------------------------------------------------

THREAD_KINDS = {"new": "feedback", "human": "reply_human", "bot": "reply_bot"}


def review_kind(r, author, policy):
    """Classify one review for outcomes and turns:

    None            bot, the PR author, or not CHANGES_REQUESTED/COMMENTED
    "feedback"      a real review: new inline threads, inline comments
                    with a body, or a summary that passes summary_rule
    "summary_wait"  summary-only review under on_author_response
    "plain"         no body and no inline comment, or a summary shorter
                    than summary_min_chars: a comment, a nudge at most
    "reply_human"   COMMENTED, no body, every inline comment is a reply,
                    at least one in a human's thread
    "reply_bot"     same, all in bot threads: the human answers a bot
    "reply_unknown" a reply candidate whose thread lookup is not done yet
                    (not counted until it is known)
    """
    if not is_human_other(r["author"], r.get("author_type"), author, policy.bots):
        return None
    if r["state"] not in FEEDBACK_STATES:
        return None
    body, inline = int(r.get("body_len") or 0), int(r.get("inline") or 0)
    if inline:
        if body or r["state"] != "COMMENTED":
            return "feedback"
        return THREAD_KINDS.get(r.get("thread"), "reply_unknown")
    if not body:
        return "plain"
    if policy.summary_rule == "count":
        return "feedback"
    if policy.summary_rule == "min_chars":
        return "feedback" if body >= policy.summary_min_chars else "plain"
    return "summary_wait"


def is_reply_candidate(r):
    """Reviews whose thread status must be looked up (S1): COMMENTED,
    empty body, at least one inline comment."""
    return r["state"] == "COMMENTED" and not r.get("body_len") and int(r.get("inline") or 0) > 0


# -- author responses ------------------------------------------------------

CODE_EVENTS = {"commit", "push"}


def _before(t, limit):
    return t is not None and (limit is None or t < limit)


def _code_event(e, author, bots):
    """(changes the head, is an author response) for a commit or push.

    S2: a commit is an author response only when its git author is the
    PR author and it is not a merge from the base branch; a force push
    only when the PR author pushed it. Any non-bot code change still
    makes an older approval stale."""
    if e["type"] == "push":
        human = not is_bot(e.get("actor"), e.get("actor_type"), bots)
        return human, human and e.get("actor") == author
    return True, bool(author) and e.get("actor") == author and not e.get("merge")


def author_activity_times(pr, bots, limit=None):
    """(author responses, code changes) before limit, as sorted datetimes.

    Author responses: the PR author's own commits (not merges from base),
    force pushes, issue comments and reviews. Code changes: every commit
    and every non-bot force push."""
    author = pr.get("author", "")
    code, responses = [], []
    for e in pr.get("events") or []:
        t = ts(e["at"])
        if not _before(t, limit):
            continue
        if e["type"] in CODE_EVENTS:
            changes, response = _code_event(e, author, bots)
            if changes:
                code.append(t)
            if response:
                responses.append(t)
        elif e["type"] == "comment" and e.get("actor") == author:
            responses.append(t)
    last_commit = ts(pr.get("last_commit_at"))
    if _before(last_commit, limit):
        code.append(last_commit)
        if author and pr.get("last_commit_author") == author and not pr.get("last_commit_merge"):
            responses.append(last_commit)
    for r in pr.get("reviews") or []:
        t = ts(r["at"])
        if r["author"] == author and _before(t, limit):
            responses.append(t)
    return sorted(set(responses)), sorted(set(code))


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
# Reviews that do not count as a human looking at the PR (a reply to a
# bot, or a reply whose thread is not looked up yet).
NOT_REVIEWER_ACTIVITY = {"reply_bot", "reply_unknown"}


def court_moves(pr, policy, activity, limit=None):
    """[(time, reason)] of reviewer acts that hand the PR to the author:
    feedback reviews (reason feedback_given), and replies in a human's
    thread that come after an author response (reason reviewer_replied).
    A summary_wait review does not move the court."""
    author, out = pr.get("author", ""), []
    for r in pr.get("reviews") or []:
        t = ts(r["at"])
        if not _before(t, limit):
            continue
        kind = review_kind(r, author, policy)
        if kind == "feedback":
            out.append((t, "feedback_given"))
        elif kind == "reply_human" and any(a < t for a in activity):
            out.append((t, "reviewer_replied"))
    return sorted(out)


def human_reviews(pr, policy, limit=None):
    """Non-author human reviews that show someone looked at the PR."""
    author = pr.get("author", "")
    return [r for r in pr.get("reviews") or [] if _before(ts(r["at"]), limit)
            and is_human_other(r["author"], r.get("author_type"), author, policy.bots)
            and review_kind(r, author, policy) not in NOT_REVIEWER_ACTIVITY]


def _result(turn, reason, since):
    return {"turn": turn, "reason": reason, "since": iso(ts(since)) if since else None}


def classify_turn(pr, now, policy, at=None):
    """Whose move is it? Returns {turn, reason, since}.

    at=None classifies the PR now, with its current labels, CI and merge
    state. With at=<datetime> it rebuilds the turn from reviews and
    events before that time only (CI and conflicts are not known then).
    """
    t = at or now
    stale = timedelta(days=policy.stale_days)

    def author_court(reason, since):
        if since is not None and t - since > stale:
            return _result("reviewer", "needs_nudge", since)
        return _result("author", reason, since)

    if pr.get("draft"):
        return _result("none", "draft", None)
    labels = labels_at(pr, at) if at else set(pr.get("labels") or [])
    if labels & TSC_LABELS:
        return _result("tsc", "major_decision", None)

    activity, code = author_activity_times(pr, policy.bots, at)
    moves = court_moves(pr, policy, activity, at)
    last_move, move_reason = moves[-1] if moves else (None, None)
    last_activity = activity[-1] if activity else None

    if last_move and (last_activity is None or last_activity <= last_move):
        return author_court(move_reason, last_move)
    if at is None:
        since = last_activity or ts(pr["created_at"])
        if pr.get("mergeable") == "CONFLICTING":
            return author_court("merge_conflict", since)
        if pr.get("ci") in ("FAILURE", "ERROR"):
            return author_court("ci_failing", since)
    human = human_reviews(pr, policy, at)
    if last_move and not any(ts(r["at"]) > last_activity for r in human):
        return _result("reviewer", "rereview_after_author_response", last_activity)
    return _review_turn(pr, human, code[-1] if code else None, at is None)


def _review_turn(pr, human, last_code, live):
    approvals = [ts(r["at"]) for r in human if r["state"] == "APPROVED"]
    current = [a for a in approvals if last_code is None or a >= last_code]
    if current and live and pr.get("review_decision") in ("APPROVED", ""):
        return _result("merge_ready", "approved", max(current))
    if approvals and not current:
        return _result("reviewer", "approval_stale_head", last_code)
    if current:
        return _result("reviewer", "needs_more_approvals", max(current))
    if not human:
        return _result("reviewer", "first_review", ts(pr["created_at"]))
    return _result("reviewer", "review", max(ts(r["at"]) for r in human))


def has_human_review(pr, policy):
    return bool(human_reviews(pr, policy))


AGE_BUCKETS = (("lt_30d", 30), ("d30_90", 90), ("d90_365", 365), ("gt_365d", None))


def age_bucket(created_at, now):
    days = (now - ts(created_at)).days
    for name, limit in AGE_BUCKETS:
        if limit is None or days < limit:
            return name
    return AGE_BUCKETS[-1][0]
