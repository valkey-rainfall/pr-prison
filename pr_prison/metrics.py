"""Assemble state.json from collected data. Pure: no IO.

Room-level numbers only. No login, display name or per-person count is
ever written to the state (tests check this).
"""

from __future__ import annotations

from .levels import merge_scored, sample_points, scored_list, update_levels, update_victories, victory_checks
from .outcomes import COUNTED_KINDS, counted_outcome, is_decision, outcome_events, outcomes_in_window, review_rounds
from .rules import (
    AGE_BUCKETS,
    PENDING_LABEL,
    TURNS,
    age_bucket,
    classify_turn,
    has_human_review,
    in_window,
    iso,
    labels_at,
    size_weight,
    ts,
    was_open_at,
)
from .series import court_counts, sample_courts, sample_series

SCHEMA_VERSION = 3
FEED_SIZE = 20


def windows_of(cfg):
    """[(name, start, end)]; pre_meeting only when assignments_sent is set."""
    out = []
    if cfg.assignments_sent:
        out.append(("pre_meeting", cfg.assignments_sent, cfg.room_start))
    out.append(("room", cfg.room_start, cfg.room_end))
    out.append(("global", cfg.global_start, cfg.global_end))
    return out


def data_floor(cfg):
    """Earliest time any window needs detail data from."""
    return min(start for _, start, _ in windows_of(cfg))


def open_set_at(t, open_prs, details):
    """PR numbers open at time t. Details cover every PR updated since the
    data floor, so a PR absent from them has not changed since then."""
    out = set()
    for n, pr in details.items():
        if was_open_at(pr, t):
            out.add(n)
    for n, pr in open_prs.items():
        if n not in details and ts(pr["created_at"]) <= t:
            out.add(n)
    return out


def _labels_at(n, t, open_prs, details):
    if n in details:
        return labels_at(details[n], t)
    return set(open_prs.get(n, {}).get("labels") or [])


def pr_key(repo, number, primary):
    """Key of a PR in the persisted maps: the number for the primary repo
    (as before), "owner/name#number" for a secondary repo."""
    return str(number) if repo == primary else f"{repo}#{number}"


def score_repo(repo, details, start, end, cfg, counted, fresh, events):
    """Outcomes and points of one repo's PRs in [start, end).

    Adds first counted outcomes to `counted` and fresh point entries to
    `fresh` (both keyed by pr_key), and every outcome event, with what it
    earned, to `events`. Returns ({number: outcomes}, nudges, rereviews)."""
    outcomes, nudges, rereviews = {}, 0, 0
    for n, pr in details.items():
        outs = outcomes_in_window(pr, start, end, cfg.policy)
        if not outs:
            continue
        key = pr_key(repo, n, cfg.primary_repo)
        outcomes[n] = outs
        nudges += sum(1 for o in outs if o["kind"] == "nudged")
        first = counted_outcome(outs)
        if first and key not in counted:
            counted[key] = {"kind": first["kind"], "at": first["at"]}
        rounds = review_rounds(pr, start, end, cfg.policy)
        rereviews += max(0, sum(1 for r in rounds if r["kind"] == "round") - 1)
        if rounds:
            fresh[key] = [{"at": iso(r["at"]), "points": r["points"]} for r in rounds]
        earned = {(r["event"], r["at"]): r for r in rounds}
        weight = size_weight(pr, cfg.policy)
        for o in outcome_events(pr, start, end, cfg.policy):
            r = earned.get((o["kind"], o["at"]))
            events.append(dict(o, repo=repo, number=n, title=pr.get("title") or "", score={
                "points": r["points"] if r else 0.0,
                "round": r["round"] if r else None,
                "weight": r["weight"] if r else (1.0 if o["kind"] == "decision_recorded" else weight)}))
    return outcomes, nudges, rereviews


def _repo_totals(cfg, counted, scored):
    """[{repo, prs_with_outcome, points}] for every configured repo."""
    out = []
    for repo in cfg.all_repos:
        mine = (lambda k: "#" not in k) if repo == cfg.primary_repo else (lambda k, r=repo: k.startswith(r + "#"))
        out.append({"repo": repo, "prs_with_outcome": sum(1 for k in counted if mine(k)),
                    "points": round(float(sum(e["points"] for k, rs in scored.items() if mine(k) for e in rs)), 4)})
    return out


def window_block(name, start, end, now, cfg, open_prs, details, assigned, turns, persisted, secondary=None):
    """Metrics for one window. persisted (mutated): series, levels,
    counted, scored, points_series.

    prs_with_outcome, by_kind and the assignment and decision numbers are
    for the primary repo. Points and levels are summed over every
    configured repo (owner decision); by_repo splits them. Counted PRs and
    scored rounds are persisted, so neither ever drops.
    Returns (block, primary outcomes by number, events).
    """
    status = "before" if now < start else ("during" if now < end else "after")
    t0 = min(start, now)
    open_at_start = open_set_at(t0, open_prs, details)

    counted = {k: dict(o, at=ts(o["at"])) for k, o in (persisted["counted"].get(name) or {}).items()}
    fresh, events, nudges, rereviews, all_outcomes = {}, [], 0, 0, {}
    if now >= start:
        all_outcomes, nudges, rereviews = score_repo(cfg.primary_repo, details, start, end, cfg,
                                                     counted, fresh, events)
        for repo, prs in (secondary or {}).items():
            score_repo(repo, prs, start, end, cfg, counted, fresh, events)
    persisted["counted"][name] = {k: {"kind": o["kind"], "at": iso(o["at"])} for k, o in counted.items()}
    persisted["scored"][name] = merge_scored(persisted["scored"].get(name), fresh)

    primary = {int(k): o for k, o in counted.items() if "#" not in k}
    by_kind = {k: 0 for k in COUNTED_KINDS}
    for o in primary.values():
        by_kind[o["kind"]] += 1

    assigned_set = set(assigned)
    assigned_scope = assigned_set & open_at_start

    pending = {n for n in open_at_start if PENDING_LABEL in _labels_at(n, t0, open_prs, details)}
    decided = {n for n in pending if any(is_decision(o) for o in all_outcomes.get(n, []))}

    block = {
        "start": iso(start),
        "end": iso(end),
        "status": status,
        "prs_with_outcome": len(primary),
        "by_kind": by_kind,
        "by_repo": _repo_totals(cfg, counted, persisted["scored"][name]),
        "rereviews": rereviews,
        "nudges": nudges,
        "assigned_total": len(assigned_set),
        "assigned_open_at_start": len(assigned_scope),
        "assigned_with_outcome": len(assigned_scope & set(primary)),
        "open_at_start": len(open_at_start) if now >= start else None,
        "decisions": {"pending_at_start": len(pending), "decided": len(decided)},
    }

    if name in ("room", "global"):
        # Reviewer-court burn-down: assigned open PRs (room) or all open PRs (global).
        numbers = [n for n in assigned if n in open_prs] if name == "room" else list(open_prs)
        key = f"courts_{name}"
        persisted["series"][key] = sample_courts(
            persisted["series"].get(key), now, start, end, numbers, turns, cfg.series[f"{name}_seconds"],
            on_change=(name == "room"))
        block["courts"] = {
            "scope": "assigned open PRs" if name == "room" else "all open PRs in the primary repo",
            "now": court_counts(turns, numbers),
            "series": persisted["series"][key]["series"],
        }
        block["levels"] = levels_block(name, start, end, now, cfg, persisted)
    return block, all_outcomes, events


def levels_block(name, start, end, now, cfg, persisted):
    """Level fields plus the points series for one window (persisted)."""
    reached, summary = update_levels(cfg.levels[name], scored_list(persisted["scored"][name]),
                                     persisted["levels"].get(name), now)
    persisted["levels"][name] = reached
    persisted["points_series"][name] = sample_points(
        persisted["points_series"].get(name), now, start, end, summary["points"],
        cfg.series[f"{name}_points_seconds"])
    return dict(summary, series=persisted["points_series"][name])


def turns_block(now, cfg, open_prs, assigned):
    """Live whose-turn distribution for all open PRs and assigned open PRs,
    plus PRs handed back to the reviewer during the room / global window."""
    turns = {n: classify_turn(pr, now, cfg.policy) for n, pr in open_prs.items()}

    def dist(numbers):
        counts = {k: 0 for k in TURNS}
        reasons = {}
        for n in numbers:
            t = turns[n]
            counts[t["turn"]] += 1
            reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
        return {"total": len(numbers), "by_turn": counts, "by_reason": dict(sorted(reasons.items())),
                "needs_nudge": reasons.get("needs_nudge", 0)}

    def back_to_reviewer(numbers, start, end):
        return sorted((n for n in numbers
                       if turns[n]["reason"] == "rereview_after_author_response"
                       and in_window(turns[n]["since"], start, end)),
                      key=lambda n: (turns[n]["since"], n))

    all_open = list(open_prs)
    assigned_open = [n for n in assigned if n in open_prs]
    room_back = back_to_reviewer(all_open, cfg.room_start, cfg.room_end)
    return {
        "all_open": dict(dist(all_open), back_to_reviewer_in_room=len(room_back),
                         back_to_reviewer_in_global=len(back_to_reviewer(all_open, cfg.global_start, cfg.global_end))),
        "assigned_open": dict(dist(assigned_open),
                              back_to_reviewer_in_room=len(back_to_reviewer(assigned_open, cfg.room_start, cfg.room_end)),
                              back_to_reviewer_in_global=len(back_to_reviewer(assigned_open, cfg.global_start, cfg.global_end))),
        "ready_for_rereview": [
            {"number": n, "title": open_prs[n]["title"], "waiting_since": turns[n]["since"],
             "assigned": n in assigned}
            for n in room_back[:10]
        ],
    }, turns


def backlog_block(now, cfg, open_prs, details, persisted):
    prs = list(open_prs.values())
    ready = [p for p in prs if not p.get("draft")]
    ages_all = {name: 0 for name, _ in AGE_BUCKETS}
    ages_ready = {name: 0 for name, _ in AGE_BUCKETS}
    for p in prs:
        ages_all[age_bucket(p["created_at"], now)] += 1
    for p in ready:
        ages_ready[age_bucket(p["created_at"], now)] += 1

    def open_at(t):
        return len(open_set_at(t, open_prs, details)) if now >= t else None

    at_room, at_global = open_at(cfg.room_start), open_at(cfg.global_start)
    persisted["series"]["backlog"] = sample_series(
        persisted["series"].get("backlog"), now, cfg.global_start, cfg.global_end,
        {"open": len(prs)}, cfg.series["backlog_seconds"])
    return {
        "repo": cfg.primary_repo,
        "open": len(prs),
        "draft": len(prs) - len(ready),
        "ready": len(ready),
        "ready_no_human_review": sum(1 for p in ready if not has_human_review(p, cfg.policy)),
        "major_decision_pending": sum(1 for p in prs if PENDING_LABEL in (p.get("labels") or [])),
        "truncated_prs": sum(1 for p in prs if any((p.get("truncated") or {}).values())),
        "age_buckets": {"all": ages_all, "ready": ages_ready},
        "open_at_room_start": at_room,
        "open_at_global_start": at_global,
        "delta_since_room_start": None if at_room is None else len(prs) - at_room,
        "delta_since_global_start": None if at_global is None else len(prs) - at_global,
        "series": persisted["series"]["backlog"],
    }


def feed_block(window_events, primary, assigned):
    """Last FEED_SIZE outcome events of every repo, newest first. Repo,
    PR number, title, kind, time and what the event earned in each window
    (score); no actors. points / breakdown repeat the score of the room
    window when the event is in it, else of the first window it is in."""
    events = {}
    for name, outs in window_events.items():
        for o in outs:
            at = iso(o["at"])
            e = events.setdefault((o["repo"], o["number"], o["kind"], at), {
                "repo": o["repo"], "number": o["number"], "title": o["title"], "kind": o["kind"], "at": at,
                "windows": [], "assigned": o["repo"] == primary and o["number"] in assigned, "score": {},
            })
            if o.get("approved_on_older_head"):
                e["approved_on_older_head"] = True
            e["windows"].append(name)
            e["score"][name] = o["score"]
    for e in events.values():
        main = "room" if "room" in e["score"] else e["windows"][0]
        e["points"] = e["score"][main]["points"]
        e["breakdown"] = dict(e["score"][main], window=main)
    return sorted(events.values(), key=lambda e: (e["at"], e["repo"], e["number"]), reverse=True)[:FEED_SIZE]


def pool_block(now, cfg, open_prs, pool, turns):
    """Up to pool_size pool PRs that are open and not the author's move
    (author's court, or a draft)."""
    out = []
    for n in pool:
        pr = open_prs.get(n)
        if not pr or turns[n]["turn"] in ("author", "none"):
            continue
        out.append({"number": n, "title": pr["title"], "age_days": (now - ts(pr["created_at"])).days,
                    "turn": turns[n]["turn"], "reason": turns[n]["reason"],
                    "labels": pr.get("labels") or []})
        if len(out) >= cfg.pool_size:
            break
    return out


def secondary_block(now, cfg, counts, weekly, persisted):
    out = []
    for repo in cfg.secondary_repos:
        key = f"open_{repo}"
        if repo in counts:
            persisted["series"][key] = sample_series(
                persisted["series"].get(key), now, cfg.global_start, cfg.global_end,
                {"open": counts[repo]}, cfg.series["backlog_seconds"])
        live = [dict(p, source="live") for p in persisted["series"].get(key) or []]
        out.append({"repo": repo, "open_now": counts.get(repo),
                    "history": list(weekly.get(repo) or []) + live})
    return out


def build_state(cfg, now, open_prs, details, assignments, secondary_counts, weekly,
                ci, rate, persisted, errors=(), secondary_details=None):
    persisted.setdefault("series", {})
    persisted.setdefault("levels", {})
    persisted.setdefault("counted", {})
    persisted.setdefault("scored", {})
    persisted.setdefault("points_series", {})
    assigned = assignments.get("assigned") or {}

    turns, turn_by_pr = turns_block(now, cfg, open_prs, assigned)
    windows, window_events = {}, {}
    for name, start, end in windows_of(cfg):
        block, _, events = window_block(name, start, end, now, cfg, open_prs, details, assigned, turn_by_pr,
                                        persisted, secondary_details)
        windows[name] = block
        window_events[name] = events
    if "pre_meeting" not in windows:
        windows["pre_meeting"] = None

    pool = assignments.get("pool") or []
    persisted["victories"], victories = update_victories(
        persisted.get("victories"), now, {k: (w or {}).get("status") for k, w in windows.items()},
        victory_checks(now, open_prs, assigned, turn_by_pr))
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": iso(now),
        "title": cfg.title,
        "primary_repo": cfg.primary_repo,
        "windows": windows,
        "assignments": {
            "loaded": bool(assignments.get("loaded")),
            "assigned_total": len(assigned),
            "assigned_open_now": sum(1 for n in assigned if n in open_prs),
            "attendees": len(set(assigned.values())),
            "pool_total": len(pool),
            "warnings": list(assignments.get("warnings") or []),
        },
        "backlog": dict(backlog_block(now, cfg, open_prs, details, persisted),
                        open_by_repo={cfg.primary_repo: len(open_prs),
                                      **{r: secondary_counts.get(r) for r in cfg.secondary_repos}}),
        "feed": feed_block(window_events, cfg.primary_repo, assigned),
        "turns": turns,
        "victories": victories,
        "pool": pool_block(now, cfg, open_prs, pool, turn_by_pr),
        "secondary": secondary_block(now, cfg, secondary_counts, weekly, persisted),
        "ci": ci,
        "rate_limit": rate,
        "errors": list(errors),
    }


__all__ = ["build_state", "windows_of", "data_floor", "open_set_at", "in_window"]
