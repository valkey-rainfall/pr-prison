"""Assemble state.json from collected data. Pure: no IO.

Room-level numbers only. No login, display name or per-person count is
ever written to the state (tests check this).
"""

from __future__ import annotations

from .bounty import bounty_for
from .levels import sample_points, update_levels, update_victories, victory_checks
import dataclasses

from .outcomes import (
    COUNTED_KINDS,
    counted_outcome,
    outcome_events,
    outcomes_in_window,
    template_hashes,
)
from .rulebook import single_book
from .scoring import entry_key, score_pr, scored_list
from .rules import (
    AGE_BUCKETS,
    PENDING_LABEL,
    TURNS,
    age_bucket,
    classify_turn,
    has_human_review,
    in_window,
    iso,
    size_weight,
    ts,
    was_open_at,
    window_status,
)
from .series import court_counts, sample_courts, sample_series

SCHEMA_VERSION = 4
FEED_SIZE = 20


ROOM_LIKE = ("room", "test_room")


def windows_of(cfg):
    """[(name, start, end)]; pre_meeting only when assignments_sent is set,
    test_room only when windows.test_room is set."""
    out = []
    if cfg.assignments_sent:
        out.append(("pre_meeting", cfg.assignments_sent, cfg.room_start))
    out.append(("room", cfg.room_start, cfg.room_end))
    if cfg.test_room_start:
        out.append(("test_room", cfg.test_room_start, cfg.test_room_end))
    out.append(("global", cfg.global_start, cfg.global_end))
    return out


def active_room(cfg, now):
    """(name, start, end) of the window the room view shows: the test_room
    window while it runs, else the meeting's room window. The test window
    ends before the room window starts (config), so they never overlap."""
    if cfg.test_room_start and cfg.test_room_start <= now < cfg.test_room_end:
        return "test_room", cfg.test_room_start, cfg.test_room_end
    return "room", cfg.room_start, cfg.room_end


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


def pr_key(repo, number, primary):
    """Key of a PR in the persisted maps: the number for the primary repo
    (as before), "owner/name#number" for a secondary repo."""
    return str(number) if repo == primary else f"{repo}#{number}"


SCORE_KEYS = ("points", "round", "weight", "base", "bounty", "effort", "neglect", "version")


def event_score(entry, o, pr, policy):
    """What one outcome event earned: its locked entry, or 0 points."""
    if entry:
        return {k: entry.get(k) for k in SCORE_KEYS}
    return {"points": 0.0, "round": None, "weight": size_weight(pr, policy), "base": 0.0, "bounty": 1.0, "effort": 0.0,
            "neglect": 0.0, "version": None}


def _uncount_template(counted, key, entries, outs):
    """A PR counted only for a comment that is now a template copy (its
    entry was zeroed) is counted by its next counted outcome, or not at
    all, so counts follow points."""
    o = counted.get(key)
    zeroed = {e["at"] for e in entries if e.get("zeroed")}
    if not o or o["kind"] != "comment_given" or iso(o["at"]) not in zeroed:
        return
    first = counted_outcome(outs)
    if first:
        counted[key] = {"kind": first["kind"], "at": first["at"]}
    else:
        del counted[key]


def data_records(cfg, details, secondary):
    """[(PR key, record)] of every PR record held, all repos."""
    out = [(pr_key(cfg.primary_repo, n, cfg.primary_repo), pr) for n, pr in details.items()]
    out += [(pr_key(r, n, cfg.primary_repo), pr) for r, prs in (secondary or {}).items() for n, pr in prs.items()]
    return out


def templates_in(templates, records, start, end):
    """How many template texts have a copy in [start, end)."""
    return len({e["text_hash"] for _, pr in records for e in pr.get("events") or []
                if e.get("text_hash") in templates and in_window(e["at"], start, end)})


def score_repo(repo, details, start, end, ctx, counted, scored, events):
    """Outcomes and points of one repo's PRs in [start, end).

    Adds first counted outcomes to `counted` and new locked point entries
    to `scored` (both keyed by pr_key), and every outcome event, with what
    it earned, to `events`. ctx: (cfg, book, index, template hashes).
    Returns ({number: outcomes}, nudges, rereviews)."""
    cfg, book, index, templates = ctx
    policy = dataclasses.replace(cfg.policy, template_hashes=templates)
    outcomes, nudges, rereviews = {}, 0, 0
    for n, pr in details.items():
        outs = outcomes_in_window(pr, start, end, policy)
        if not outs:
            continue
        key = pr_key(repo, n, cfg.primary_repo)
        outcomes[n] = outs
        nudges += sum(1 for o in outs if o["kind"] == "nudged")
        first = counted_outcome(outs)
        if first and key not in counted:
            counted[key] = {"kind": first["kind"], "at": first["at"]}
        entries = score_pr(pr, key, repo, start, end, book, scored.get(key), index, templates)
        if entries:
            scored[key] = entries
        _uncount_template(counted, key, entries, outs)
        rereviews += max(0, sum(1 for e in entries if e["kind"] == "round") - 1)
        earned = {entry_key(e): e for e in entries}
        for o in outcome_events(pr, start, end, policy):
            score = event_score(earned.get(entry_key({"event": o["kind"], "at": o["at"]})), o, pr, policy)
            events.append(dict(o, repo=repo, number=n, title=pr.get("title") or "", score=score))
    return outcomes, nudges, rereviews


def review_round_count(scored):
    """Review rounds given in a window, all repos: the locked "round"
    entries (outcomes.review_rounds) that are not zeroed. Several reviews
    before an author response are one round; a template comment is 0; a
    round that began before the window has no entry. Read from the
    locked map, the same source as points: a PR missing from one poll
    keeps its rounds, and the count drops only when a scored comment
    later becomes a template copy (zeroed, as its points are)."""
    return sum(1 for rs in scored.values() for e in rs if e.get("kind") == "round" and not e.get("zeroed"))


def _repo_totals(cfg, counted, scored):
    """[{repo, prs_with_outcome, points}] for every configured repo."""
    out = []
    for repo in cfg.all_repos:
        mine = (lambda k: "#" not in k) if repo == cfg.primary_repo else (lambda k, r=repo: k.startswith(r + "#"))
        out.append({"repo": repo, "prs_with_outcome": sum(1 for k in counted if mine(k)),
                    "points": round(float(sum(e["points"] for k, rs in scored.items() if mine(k) for e in rs)), 4)})
    return out


def window_block(name, start, end, now, ctx, open_prs, details, assigned, turns, persisted, secondary=None):
    """Metrics for one window. ctx: (cfg, book, index, template hashes). persisted
    (mutated): series, levels, counted, scored, points_series.

    prs_with_outcome, by_kind and the assignment numbers are
    for the primary repo. Points and levels are summed over every
    configured repo (owner decision); by_repo splits them. Counted PRs and
    scored rounds are persisted, so neither ever drops.
    Returns (block, primary outcomes by number, events).
    """
    cfg = ctx[0]
    status = window_status(now, start, end)
    t0 = min(start, now)
    open_at_start = open_set_at(t0, open_prs, details)

    # A cache written before TSC decisions were dropped (2026-12-04) can hold
    # decision_recorded outcomes and "decision" entries: drop them, so they
    # neither count nor earn points (a PR with another outcome is counted again).
    # Any other counted kind this code does not know (for example from a newer
    # version) is dropped the same way, so an old or new cache never crashes it.
    counted = {k: dict(o, at=ts(o["at"])) for k, o in (persisted["counted"].get(name) or {}).items()
               if o["kind"] in COUNTED_KINDS}
    scored = {k: kept for k, rs in (persisted["scored"].get(name) or {}).items()
              if (kept := [e for e in rs if e.get("kind") != "decision"])}
    events, nudges, rereviews, all_outcomes = [], 0, 0, {}
    if now >= start:
        block_templates = templates_in(ctx[3], data_records(cfg, details, secondary), start, end)
        all_outcomes, nudges, rereviews = score_repo(cfg.primary_repo, details, start, end, ctx,
                                                     counted, scored, events)
        for repo, prs in (secondary or {}).items():
            score_repo(repo, prs, start, end, ctx, counted, scored, events)
    else:
        block_templates = 0
    persisted["counted"][name] = {k: {"kind": o["kind"], "at": iso(o["at"])} for k, o in counted.items()}
    persisted["scored"][name] = scored

    primary = {int(k): o for k, o in counted.items() if "#" not in k}
    by_kind = {k: 0 for k in COUNTED_KINDS}
    for o in primary.values():
        by_kind[o["kind"]] += 1

    assigned_set = set(assigned)
    assigned_scope = assigned_set & open_at_start

    block = {
        "start": iso(start),
        "end": iso(end),
        "status": status,
        "prs_with_outcome": len(primary),
        # [[number, first counted at], ...] in time order (then number): the
        # PRs behind prs_with_outcome. No kind and no person, on purpose: the
        # unlock crowd shows every PR the same way. About 30 bytes a PR.
        "moved_prs": [[n, iso(o["at"])] for n, o in sorted(primary.items(), key=lambda x: (x[1]["at"], x[0]))],
        "by_kind": by_kind,
        "by_repo": _repo_totals(cfg, counted, persisted["scored"][name]),
        "rereviews": rereviews,
        "review_rounds": review_round_count(persisted["scored"][name]),
        "nudges": nudges,
        "template_comments": block_templates,
        "assigned_total": len(assigned_set),
        "assigned_open_at_start": len(assigned_scope),
        "assigned_with_outcome": len(assigned_scope & set(primary)),
        "open_at_start": len(open_at_start) if now >= start else None,
    }

    if name in ROOM_LIKE + ("global",):
        # Reviewer-court burn-down: all open PRs, or only the assigned open PRs
        # in the room window when room_scope is "assigned". Each room scope
        # keeps its own persisted series, so a scope change never mixes them.
        room_like = name in ROOM_LIKE
        only_assigned = room_like and cfg.room_scope == "assigned"
        numbers = [n for n in assigned if n in open_prs] if only_assigned else list(open_prs)
        key = f"courts_{name}_all" if room_like and not only_assigned else f"courts_{name}"
        persisted["series"][key] = sample_courts(
            persisted["series"].get(key), now, start, end, numbers, turns,
            cfg.series["room_seconds" if room_like else f"{name}_seconds"], on_change=room_like)
        block["courts"] = {
            "scope": "assigned open PRs" if only_assigned else "all open PRs in the primary repo",
            "scope_id": "assigned" if only_assigned else "all",
            "now": court_counts(turns, numbers),
            "series": persisted["series"][key]["series"],
        }
        block["levels"] = levels_block(name, start, end, now, ctx, persisted)
    return block, all_outcomes, events


def levels_block(name, start, end, now, ctx, persisted):
    """Level fields plus the points series for one window (persisted).
    Each level not reached yet uses the level rule in force when the
    running total crosses it."""
    cfg, book = ctx[0], ctx[1]

    kind = "room" if name in ROOM_LIKE else name   # a test room levels like the room

    def spec_at(t):
        return book.rules(book.version_at(t)).levels[kind]

    reached, summary = update_levels(spec_at, scored_list(persisted["scored"][name]),
                                     persisted["levels"].get(name), now)
    persisted["levels"][name] = reached
    persisted["points_series"][name] = sample_points(
        persisted["points_series"].get(name), now, start, end, summary["points"],
        cfg.series[f"{kind}_points_seconds"])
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
    _, room_start, room_end = active_room(cfg, now)
    room_back = back_to_reviewer(all_open, room_start, room_end)
    return {
        "all_open": dict(dist(all_open), back_to_reviewer_in_room=len(room_back),
                         back_to_reviewer_in_global=len(back_to_reviewer(all_open, cfg.global_start, cfg.global_end))),
        "assigned_open": dict(dist(assigned_open),
                              back_to_reviewer_in_room=len(back_to_reviewer(assigned_open, room_start, room_end)),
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
    (score); no logins or display names. Optional warden_avatar carries
    the numeric-ID GitHub avatar URL of the human who acted (never a login
    or per-person count). points / breakdown repeat the score of the room
    window when the event is in it, else of the first window it is in."""
    events = {}
    for name, outs in window_events.items():
        for o in outs:
            at = iso(o["at"])
            e = events.setdefault((o["repo"], o["number"], o["kind"], at), {
                "repo": o["repo"], "number": o["number"], "title": o["title"], "kind": o["kind"], "at": at,
                "windows": [], "assigned": o["repo"] == primary and o["number"] in assigned, "score": {},
            })
            for flag in ("approved_on_older_head", "template"):
                if o.get(flag):
                    e[flag] = True
            if o.get("avatar_url") and o["kind"] != "nudged" and not e.get("warden_avatar"):
                e["warden_avatar"] = o["avatar_url"]
            if o.get("state") and o["kind"] == "review_given" and not e.get("review_state"):
                e["review_state"] = o["state"]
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
        if not pr or turns[n]["turn"] in ("author", "abandoned_candidate", "none"):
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


def bounties_block(now, ctx, open_sets, turn_by_pr):
    """Open reviewer's-court PRs whose live multiplier is at least
    bounty.list_min, highest first: [{number, repo, title, multiplier}].
    open_sets: {repo: {number: record}}; turn_by_pr: primary-repo turns
    (other repos are classified here)."""
    cfg, book, index = ctx[:3]
    rules = cfg.rules
    if not rules.bounty.enabled or index is None:
        return []
    out = []
    for repo, prs in open_sets.items():
        for n, pr in prs.items():
            turn = turn_by_pr.get(n) if repo == cfg.primary_repo else None
            turn = turn or classify_turn(pr, now, rules.policy)
            b = bounty_for(pr, pr_key(repo, n, cfg.primary_repo), repo, turn, rules, index)
            if b["bounty"] >= rules.bounty.list_min:
                out.append({"number": n, "repo": repo, "title": pr.get("title") or "", "multiplier": b["bounty"]})
    return sorted(out, key=lambda b: (-b["multiplier"], b["repo"], b["number"]))


def build_state(cfg, now, open_prs, details, assignments, secondary_counts, weekly,
                ci, rate, persisted, errors=(), secondary_details=None, book=None, index=None,
                secondary_open=None):
    persisted.setdefault("series", {})
    persisted.setdefault("levels", {})
    persisted.setdefault("counted", {})
    persisted.setdefault("scored", {})
    persisted.setdefault("points_series", {})
    assigned = assignments.get("assigned") or {}

    book = book or single_book(cfg.rules_raw)
    # One template set over every window's span (review G3): a text copied
    # on 3 PRs anywhere in the data is a template in every window.
    spans = windows_of(cfg)
    templates = template_hashes(data_records(cfg, details, secondary_details),
                                min(s for _, s, _ in spans), max(e for _, _, e in spans), cfg.policy)
    ctx = (cfg, book, index, templates)
    turns, turn_by_pr = turns_block(now, cfg, open_prs, assigned)
    windows, window_events = {}, {}
    for name, start, end in windows_of(cfg):
        block, _, events = window_block(name, start, end, now, ctx, open_prs, details, assigned, turn_by_pr,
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
        "room_window": active_room(cfg, now)[0],   # which window the room view shows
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
        "rules": book.state_block(),
        "rules_changed_at": book.changed_at(),
        "bounties": bounties_block(now, ctx, {cfg.primary_repo: open_prs, **(secondary_open or {})}, turn_by_pr),
        "pool": pool_block(now, cfg, open_prs, pool, turn_by_pr),
        "secondary": secondary_block(now, cfg, secondary_counts, weekly, persisted),
        "ci": ci,
        "rate_limit": rate,
        "errors": list(errors),
    }


__all__ = ["build_state", "windows_of", "data_floor", "open_set_at", "in_window"]
