"""Small builders for normalized PR records (the shape fetch.parse_pr returns)."""

from datetime import datetime, timedelta, timezone

T0 = datetime(2026, 12, 11, 19, 0, tzinfo=timezone.utc)   # 11:00 Pacific
BOTS = {"coderabbitai", "valkey-review-bot", "github-actions"}


def at(minutes=0, days=0):
    return (T0 + timedelta(minutes=minutes, days=days)).isoformat().replace("+00:00", "Z")


def review(user, state, minutes=0, days=0, substantive=True, user_type="User"):
    return {"author": user, "author_type": user_type, "state": state,
            "at": at(minutes, days), "substantive": substantive}


def event(kind, minutes=0, days=0, actor="", actor_type="User", **extra):
    return {"type": kind, "at": at(minutes, days), "actor": actor, "actor_type": actor_type, **extra}


def pr(number=1, author="auth", state="OPEN", reviews=(), events=(), labels=(), created_days=-30,
       merged_min=None, closed_min=None, draft=False, last_commit_days=None, ci="SUCCESS",
       mergeable="MERGEABLE", review_decision="REVIEW_REQUIRED", title=None):
    return {
        "number": number, "title": title or f"pr {number}", "state": state, "draft": draft,
        "created_at": at(days=created_days), "updated_at": at(),
        "merged_at": at(merged_min) if merged_min is not None else None,
        "closed_at": at(closed_min) if closed_min is not None else (at(merged_min) if merged_min is not None else None),
        "author": author, "labels": list(labels), "mergeable": mergeable,
        "review_decision": review_decision, "ci": ci,
        "last_commit_at": at(days=last_commit_days) if last_commit_days is not None else at(days=created_days),
        "reviews": list(reviews), "events": list(events),
    }


def window(minutes=240):
    return T0, T0 + timedelta(minutes=minutes)
