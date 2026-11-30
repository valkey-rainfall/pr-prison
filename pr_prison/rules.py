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
# Review states that hand the PR to the author (whose turn).
FEEDBACK_STATES = {"CHANGES_REQUESTED", "COMMENTED"}
# Submitted review states. A dismissed review was submitted first.
REVIEW_STATES = {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"}
# additions + deletions -> weight; the last band has no upper limit.
DEFAULT_SIZE_BANDS = ((50, 1.0), (300, 1.5), (1000, 2.0), (None, 3.0))


@dataclasses.dataclass(frozen=True)
class Policy:
    """Rule settings from the config.

    comment_min_chars: an issue comment or a review-thread reply is a
    substantial comment when its text, without quoted lines, has at least
    this many characters, or when it has a suggestion block.
    size_weight: when True, round points and the per-PR cap are weighted
    by PR size (additions + deletions) with size_bands [(max lines or
    None, weight)]: a PR with fewer lines than a band's max gets its weight.
    Points: review round k is worth first_round * round_ratio**(k-1); a
    decision earns decision_points; a PR earns at most pr_cap per window
    (all three times the size weight, except decisions).
    comment_accounts: lower-case logins of human accounts whose issue
    comments and thread replies are bot activity (when comment_markers
    is set, only comments whose marker_match flag is true).
    template_min_prs: a substantial comment whose text hash is on at
    least this many PRs in a window is a template (0 = off).
    """
    bots: frozenset = frozenset()
    stale_days: int = 14
    comment_min_chars: int = 80
    size_weight: bool = False
    size_bands: tuple = DEFAULT_SIZE_BANDS
    first_round: float = 1.0
    round_ratio: float = 0.5
    decision_points: float = 1.0
    pr_cap: float = 2.0
    comment_accounts: frozenset = frozenset()
    comment_markers: tuple = ()
    template_min_prs: int = 0
    template_hashes: frozenset = frozenset()   # set per window (outcomes.template_hashes)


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


def is_bot_comment(login, actor_type, marker_match, policy):
    """Is an issue comment or thread reply bot activity? Bots always; a
    bot_comment_accounts login too, unless markers are configured and
    this comment has none of them (then it stays human)."""
    if is_bot(login, actor_type, policy.bots):
        return True
    if (login or "").lower() not in policy.comment_accounts:
        return False
    return not policy.comment_markers or bool(marker_match)


def human_comment_event(e, author, policy):
    """An issue comment event by a human who is not the PR author."""
    return (e["type"] == "comment" and e.get("actor") != author
            and not is_bot_comment(e.get("actor"), e.get("actor_type"), e.get("marker_match"), policy))


# -- what a review is ------------------------------------------------------

THREAD_KINDS = {"new": "review", "human": "reply_human", "bot": "reply_bot"}


def review_kind(r, author, policy):
    """Classify one review:

    None            bot, the PR author, or not a submitted review
    "review"        a review: APPROVED, CHANGES_REQUESTED, DISMISSED, or
                    COMMENTED with a body or a new inline thread
    "plain"         COMMENTED with no body and no inline comment
    "reply_human"   COMMENTED, no body, every inline comment is a reply,
                    at least one in a human's thread (judged as a comment)
    "reply_bot"     same, all in bot threads (judged as a comment)
    "reply_unknown" a reply candidate whose thread lookup is not done yet
                    (nothing until it is known)
    "reply_account" thread replies by a bot_comment_accounts login: bot
                    activity (see is_bot_comment)
    """
    if not is_human_other(r["author"], r.get("author_type"), author, policy.bots):
        return None
    if r["state"] not in REVIEW_STATES:
        return None
    if r["state"] != "COMMENTED" or r.get("body_len"):
        return "review"
    if not int(r.get("inline") or 0):
        return "plain"
    kind = THREAD_KINDS.get(r.get("thread"), "reply_unknown")
    if kind != "reply_unknown" and is_bot_comment(r["author"], r.get("author_type"), r.get("marker_match"), policy):
        return "reply_account"
    return kind


def moves_court(r, kind):
    """A review that hands the PR to the author: CHANGES_REQUESTED, or
    COMMENTED with a body or a new inline thread. An approval does not."""
    return kind == "review" and r["state"] in FEEDBACK_STATES


def is_substantial(length, suggestion, policy):
    """A comment that counts as review work (owner rule)."""
    return bool(suggestion) or int(length or 0) >= policy.comment_min_chars


def is_reply_candidate(r):
    """Reviews whose inline comments must be looked up: COMMENTED, empty
    body, at least one inline comment."""
    return r["state"] == "COMMENTED" and not r.get("body_len") and int(r.get("inline") or 0) > 0


def size_weight(pr, policy):
    """Point weight of a PR (1.0 when size_weight is off)."""
    if not policy.size_weight:
        return 1.0
    size = int(pr.get("size") or 0)
    for limit, weight in policy.size_bands:
        if limit is None or size < limit:
            return float(weight)
    return float(policy.size_bands[-1][1])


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


def _is_activity(e, policy):
    """A timeline event that shows a person (not a bot) acted. Commits
    always count; comments use is_bot_comment."""
    if e["type"] == "commit":
        return True
    if e["type"] == "comment":
        return not is_bot_comment(e.get("actor"), e.get("actor_type"), e.get("marker_match"), policy)
    return not is_bot(e.get("actor"), e.get("actor_type"), policy.bots)


def inactive_at(pr, t, policy):
    """Is the PR inactive at t: its turn is needs_nudge or
    abandoned_candidate, or nothing
    happened on it (no commit, push, comment, label or review by anyone
    but a bot) for more than stale_days before t."""
    if classify_turn(pr, None, policy, at=t)["reason"] in INACTIVE_REASONS:
        return True
    times = [ts(e["at"]) for e in pr.get("events") or [] if ts(e["at"]) < t and _is_activity(e, policy)]
    times += [ts(r["at"]) for r in pr.get("reviews") or []
              if ts(r["at"]) < t and not is_bot(r["author"], r.get("author_type"), policy.bots)
              and review_kind(r, pr.get("author", ""), policy) != "reply_account"]
    head = ts(pr.get("last_commit_at"))
    if head is not None and head < t:
        times.append(head)
    last = max(times) if times else ts(pr["created_at"])
    return t - last > timedelta(days=policy.stale_days)


# -- whose turn ------------------------------------------------------------
#
# A deterministic, per-PR "whose turn is it" classifier. The ideas (feedback
# hands the PR to the author, an author response hands it back for
# re-review, an approval older than the latest push is stale, TSC labels
# own the PR) come from the event-sourced reviewer state machine in
# https://github.com/valkey-io/valkey-maintainer-view (scripts/pr_state.py,
# docs/pr-classifier-state-machine-plan.md). That repo has no license, so
# no code was copied; this is a smaller, independent implementation.

TURNS = ("author", "reviewer", "tsc", "merge_ready", "abandoned_candidate", "none")
INACTIVE_REASONS = {"needs_nudge", "no_response_after_nudge"}
TSC_LABELS = {PENDING_LABEL, "major-decision-deferred", "major-decision-pending-auto-approve"}
# Reviews that do not count as a human looking at the PR (a reply to a
# bot, or a reply whose thread is not looked up yet).
NOT_REVIEWER_ACTIVITY = {"reply_bot", "reply_unknown", "reply_account"}


def court_moves(pr, policy, activity, limit=None):
    """[(time, reason)] of reviewer acts that hand the PR to the author:
    CHANGES_REQUESTED and COMMENTED reviews (reason feedback_given), and
    replies in a human's thread that come after an author response
    (reason reviewer_replied). Approvals do not move the court."""
    author, out = pr.get("author", ""), []
    for r in pr.get("reviews") or []:
        t = ts(r["at"])
        if not _before(t, limit):
            continue
        kind = review_kind(r, author, policy)
        if moves_court(r, kind):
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


NUDGE_REVIEW_KINDS = {"reply_human", "reply_bot", "reply_account"}


def nudge_times(pr, policy, after, limit):
    """Sorted times in (after, limit) of nudges: issue comments by anyone
    but the PR author (human, bot or bot_comment_accounts) and thread
    replies by a non-author. While the PR is in the author's court or
    needs_nudge, a nudge restarts the author's clock."""
    author = pr.get("author", "")

    def inside(t):
        return after < t and (limit is None or t < limit)

    out = [ts(e["at"]) for e in pr.get("events") or []
           if e["type"] == "comment" and e.get("actor") != author and inside(ts(e["at"]))]
    out += [ts(r["at"]) for r in pr.get("reviews") or []
            if inside(ts(r["at"])) and review_kind(r, author, policy) in NUDGE_REVIEW_KINDS]
    return sorted(out)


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
        nudges = nudge_times(pr, policy, since, t) if since is not None else []
        if nudges:
            # A nudge restarts the author's clock (owner rule D).
            if t - nudges[-1] > stale:
                return _result("abandoned_candidate", "no_response_after_nudge", nudges[-1])
            return _result("author", reason, nudges[-1])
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
