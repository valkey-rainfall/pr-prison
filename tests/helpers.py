"""Small builders for normalized PR records (the shape fetch.parse_pr returns)."""

from datetime import datetime, timedelta, timezone

T0 = datetime(2026, 12, 11, 19, 0, tzinfo=timezone.utc)   # 11:00 Pacific
from pr_prison.rules import Policy

BOTS = {"coderabbitai", "valkey-review-bot", "github-actions"}
P = Policy(bots=frozenset(BOTS))
LONG = 120  # a review body length


def at(minutes=0, days=0):
    return (T0 + timedelta(minutes=minutes, days=days)).isoformat().replace("+00:00", "Z")


def review(user, state, minutes=0, days=0, substantive=True, user_type="User", body=None, inline=0,
           thread=None, commit="", rid=None, reply_len=0, reply_suggestion=False):
    """A review record. substantive=True gives a long summary body;
    False gives no body; body= and inline= set them exactly."""
    r = {"id": rid or f"R{user}{state}{minutes}{days}", "author": user, "author_type": user_type,
         "state": state, "at": at(minutes, days),
         "body_len": (LONG if substantive else 0) if body is None else body, "inline": inline, "commit": commit}
    if thread is not None:
        r.update(thread=thread, reply_len=reply_len, reply_suggestion=reply_suggestion)
    return r


def event(kind, minutes=0, days=0, actor="", actor_type="User", **extra):
    return {"type": kind, "at": at(minutes, days), "actor": actor, "actor_type": actor_type, **extra}


def pr(number=1, author="auth", state="OPEN", reviews=(), events=(), labels=(), created_days=-30,
       merged_min=None, closed_min=None, draft=False, last_commit_days=None, ci="SUCCESS",
       mergeable="MERGEABLE", review_decision="REVIEW_REQUIRED", title=None, last_commit_author=None,
       head_oid="head", size=10):
    return {
        "number": number, "title": title or f"pr {number}", "state": state, "draft": draft,
        "created_at": at(days=created_days), "updated_at": at(),
        "merged_at": at(merged_min) if merged_min is not None else None,
        "closed_at": at(closed_min) if closed_min is not None else (at(merged_min) if merged_min is not None else None),
        "author": author, "labels": list(labels), "mergeable": mergeable,
        "review_decision": review_decision, "ci": ci,
        "last_commit_at": at(days=last_commit_days) if last_commit_days is not None else at(days=created_days),
        "last_commit_author": author if last_commit_author is None else last_commit_author,
        "last_commit_merge": False, "head_oid": head_oid, "size": size,
        "reviews": list(reviews), "events": list(events),
    }


def window(minutes=240):
    return T0, T0 + timedelta(minutes=minutes)
