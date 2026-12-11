"""Demo state.json for the room screen, so the page can be checked without GitHub.

    python3 -m pr_prison.web.demo --phase during      # serve on 127.0.0.1:8321
    python3 -m pr_prison.web.demo --write state.json  # write the file and exit

Numbers come from the collector-v2 real snapshot of 2026-11-30 (518 open,
112 major-decision-pending, global level 1 at 95 points, turns 310 / 70 /
102 / 3 / 33). Room numbers are invented but plausible. PR titles are
made up. The state carries "demo": true, and the page shows "DEMO DATA".

The meeting times are the real ones (Fri Dec 11, 11:00-15:00 PT). The
printed URL has ?now=<time>, which runs the page clock from that time. In
serve mode generated_at and data_as_of move forward with the real clock, so
the page does not mark the data stale.

The state follows schema 3 (docs/state-schema.md). The long series (court
samples, global 15-minute samples, levels.series) are generated with fixed
seeds, so a phase always gives the same state. tests/fixtures/demo_state.json
is a small hand-written state of the same shape.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The level rule and the time format are the collector's own, not copies.
from ..levels import threshold
from ..rules import iso
from ..server import start_server

ROOM_START = datetime(2026, 12, 11, 19, 0, tzinfo=timezone.utc)   # 11:00 PT
ROOM_END = ROOM_START + timedelta(hours=4)
GLOBAL_START = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
GLOBAL_END = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
PRE_START = datetime(2026, 12, 9, 17, 0, tzinfo=timezone.utc)
NOW = {
    "before": ROOM_START - timedelta(minutes=40),
    "during": ROOM_START + timedelta(hours=2, minutes=5),
    "after": ROOM_END + timedelta(minutes=20),
}
# Levels never end (schema 3): step k costs first_step * ratio^(k-1). These
# are the collector defaults (docs/state-schema.md).
ROOM_LEVELS = (10.0, 1.5)
GLOBAL_LEVELS = (30.0, 1.5)
NO_POINT_KINDS = ("nudged", "blocked_with_reason", "sent_to_tsc")   # shown, never earn points
# (id, title, window, reached_at) -- schema 3 always lists all three.
VICTORIES = [
    ("room_clear", "Room clear: every assigned PR has a next step", "room", ROOM_START + timedelta(hours=3, minutes=41)),
    ("inbox_zero", "Inbox zero: no PR waiting on a reviewer", "global", ROOM_START + timedelta(hours=3, minutes=50)),
    ("year_old_cleared", "No year-old PR waiting on a reviewer", "global", ROOM_START + timedelta(hours=2, minutes=15)),
]


# Public numeric-ID GitHub avatars for demo feed events (never logins/names).
DEMO_AVATARS = (
    "https://avatars.githubusercontent.com/u/22739141?s=160&v=4",
    "https://avatars.githubusercontent.com/u/20649182?s=160&v=4",
    "https://avatars.githubusercontent.com/u/34459052?s=160&v=4",
    "https://avatars.githubusercontent.com/u/7045099?s=160&v=4",
)


TITLES = [
    "Fix replica buffer limit check during full sync",
    "Add CLUSTER SLOT-STATS memory-bytes column",
    "Avoid rehash during fork for large dicts",
    "Defrag: skip keys with active iterators",
    "Make lazyfree threshold configurable per database",
    "Report io-threads queue depth in INFO",
    "Handle MOVED during MULTI in valkey-cli",
    "Fix memory leak in module key-space notifications",
    "Use monotonic clock for cluster node timeouts",
    "Add HGETDEL command",
    "Reduce latency spike when AOF rewrite starts",
    "Free client query buffer after large pipeline",
    "Allow TLS certificate reload without restart",
    "Fix flaky test: replication with diskless load",
    "Add RDB checksum verify on replica load",
    "Expose primary link down time in ROLE output",
    "Cluster bus: send PONG after failover vote",
    "Document new config lazyfree-lazy-user-flush",
    "Lua: limit script cache memory",
    "Speed up ZRANGESTORE for large ranges",
    "Fix overflow in OBJECT FREQ for big counters",
    "valkey-benchmark: add --rps option",
    "Atomic slot migration: handle target restart",
    "Remove unused dict scan callback argument",
]


def _series(rng, until):
    """Reviewer-court burn-down for the assigned PRs, sampled on change."""
    c = {"reviewer": 92, "author": 9, "tsc": 14, "merge_ready": 0, "possibly_abandoned": 1, "draft": 2}
    out = [dict(t=iso(ROOM_START), to_author=0, to_reviewer=0, **c)]
    t = ROOM_START
    while True:
        t += timedelta(minutes=rng.choice([3, 4, 5, 6]))
        if t >= min(until, ROOM_END):
            break
        elapsed = (t - ROOM_START).total_seconds() / 3600
        to_author = rng.choice([1, 1, 2, 2, 3, 3])
        # authors start answering after the first hour
        to_reviewer = rng.choice([0, 0, 0, 1, 2]) if elapsed > 0.8 else 0
        to_reviewer = min(to_reviewer, c["author"])
        approve = rng.choice([0, 0, 0, 1]) if c["reviewer"] > 5 else 0
        merged = 1 if c["merge_ready"] and rng.random() < 0.4 else 0
        to_author = min(to_author, c["reviewer"] - approve)
        c["reviewer"] += to_reviewer - to_author - approve
        c["author"] += to_author - to_reviewer
        c["merge_ready"] += approve - merged
        if elapsed > 1.5 and c["possibly_abandoned"] == 1 and c["author"] > 0:
            # an author nudged 14 days ago still has not answered
            c["author"] -= 1
            c["possibly_abandoned"] += 1
        out.append(dict(t=iso(t), to_author=to_author, to_reviewer=to_reviewer, **c))
    return out


def _levels(points, spec, reached_at):
    """Schema 3 levels block; reached_at[i] is when level i+1 was reached."""
    level = 0
    while threshold(level + 1, *spec) <= points:
        level += 1
    prev, nxt = threshold(level, *spec), threshold(level + 1, *spec)
    return {
        "level": level,
        "points": points,
        "points_floor": int(points),
        "prev_threshold": round(prev, 4),
        "next_threshold": round(nxt, 4),
        "points_in_level": round(points - prev, 4),
        "level_size": round(nxt - prev, 4),
        "reached": [{"level": i + 1, "at": iso(reached_at[i]), "threshold": round(threshold(i + 1, *spec), 4)}
                    for i in range(level)],
    }


def _ci_runs(now):
    runs = []
    t = now - timedelta(minutes=7)
    # cancelled and skipped runs happen on real data (mainline pushes cancel older runs)
    plan = ["success", "cancelled", "success", "failure", "failure", "success",
            "skipped", "success", "cancelled", "success"]
    rid = 46300000000
    n = 0
    if now < ROOM_END:   # one run still going
        runs.append({"status": "in_progress", "conclusion": None, "started_at": iso(t),
                     "finished_at": None})
        t -= timedelta(minutes=31)
    for c in plan:
        runs.append({"status": "completed", "conclusion": c, "started_at": iso(t),
                     "finished_at": iso(t + timedelta(minutes=27))})
        t -= timedelta(minutes=34)
    for r in runs:
        rid -= 1
        k = 1 + (rid % 3)
        commits = []
        for j in range(k):
            pr = 5560 + (n * 7 + j * 3) % 90
            commits.append({"sha": "%040x" % (rid * 31 + j), "title": TITLES[(n + j) % len(TITLES)] + " (#%d)" % pr, "pr": pr})
        n += 1
        r.update({"id": rid, "head_sha": commits[-1]["sha"], "base_sha": "%040x" % (rid * 17),
                  "html_url": "", "commits": commits, "total_commits": k, "truncated": False,
                  "range_known": True, "absorbed_runs": [],
                  "covers_multiple_commits": k > 1, "superseded_by_later_run": False})
    return runs


def _points_series(levels, spec, start, now, rng):
    """levels.series [{t, points}] (schema 3): a seed {start, 0}, then
    samples between each level-up (at its threshold) and now."""
    anchors = [(start, 0.0)] + [(datetime.strptime(r["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc),
                                 round(threshold(r["level"], *spec), 4)) for r in levels["reached"]] + [(now, levels["points"])]
    out = [{"t": iso(start), "points": 0.0}]
    for (t0, p0), (t1, p1) in zip(anchors, anchors[1:]):
        if t1 <= t0:
            continue
        k = max(1, int((p1 - p0) / 0.75))
        span = int((t1 - t0).total_seconds())
        times = sorted(rng.sample(range(1, span), min(k - 1, span - 1))) if k > 1 else []
        for j, sec in enumerate(times, 1):
            out.append({"t": iso(t0 + timedelta(seconds=sec)), "points": round(p0 + (p1 - p0) * j / k, 3)})
        out.append({"t": iso(t1), "points": p1})
    return out


COURT_KEYS = ("reviewer", "author", "tsc", "merge_ready", "possibly_abandoned", "draft")
PRIMARY = "valkey-io/valkey"
# Secondary repos as in config.example.yaml: (repo, 8 weekly open counts;
# the last one is open now). The new four are from the real
# weekly history of 2026-12-04.
SECONDARY = [
    ("valkey-io/valkey-doc", [22, 21, 19, 20, 18, 18, 17, 16]),
    ("valkey-io/valkey-io.github.io", [29, 30, 31, 33, 32, 34, 35, 36]),
    ("valkey-io/valkey-search", [97, 101, 94, 98, 105, 102, 108, 116]),
    ("valkey-io/libvalkey", [9, 9, 9, 9, 9, 9, 10, 11]),
    ("valkey-io/valkey-bloom", [13, 13, 13, 13, 13, 12, 11, 10]),
    ("valkey-io/valkey-perf-benchmark", [5, 6, 6, 6, 6, 7, 8, 6]),
]


def build_demo_state(phase="during", victories=False, rules_error=False, room_scope="all"):
    """Schema 4 demo state. Long series are generated here with fixed seeds,
    so the same phase always gives the same state. rules_error: the rules
    file is invalid (the page shows a warning). room_scope: the room courts
    count "all" open PRs (the collector default) or only the "assigned" ones."""
    now = NOW[phase]
    rng = random.Random(7)
    series = _series(rng, now) if phase != "before" else []
    room_now = (dict(series[-1]) if series else
                {"reviewer": 94, "author": 8, "tsc": 13, "merge_ready": 0, "possibly_abandoned": 1, "draft": 2})
    for k in ("t", "to_author", "to_reviewer"):
        room_now.pop(k, None)
    started = phase != "before"
    points = {"before": 0.0, "during": 34.5, "after": 63.25}[phase]
    with_outcome = {"before": None, "during": 31, "after": 52}[phase]
    # level-up times: room levels 1-3 at 10 / 25 / 47.5 points
    room_reached = [ROOM_START + timedelta(minutes=m) for m in (35, 88, 172)]

    def window(start, end, status, prs, kinds, rereviews, nudges):
        return {
            "start": iso(start), "end": iso(end), "status": status,
            "prs_with_outcome": prs, "by_kind": kinds, "rereviews": rereviews, "nudges": nudges,
            "assigned_total": 120, "assigned_open_at_start": 118 if status != "before" else None,
            "assigned_with_outcome": prs if status != "before" else None,
            "open_at_start": 515 if status != "before" else None,
        }

    room_kinds = ({"merged_after_review": 6, "review_given": 13, "comment_given": 4, "closed_with_reason": 3, "blocked_with_reason": 2, "sent_to_tsc": 3}
                  if phase == "during" else
                  {"merged_after_review": 11, "review_given": 20, "comment_given": 6, "closed_with_reason": 6, "blocked_with_reason": 4, "sent_to_tsc": 5}
                  if phase == "after" else None)
    room = window(ROOM_START, ROOM_END, phase, with_outcome, room_kinds,
                  {"before": None, "during": 7, "after": 15}[phase],
                  {"before": None, "during": 4, "after": 6}[phase])
    room["courts"] = {"scope": "assigned open PRs", "scope_id": "assigned", "now": room_now, "series": series}
    room["levels"] = _levels(points, ROOM_LEVELS, room_reached)
    if series:   # the first sample is taken at the room start: the assigned PRs open then
        room["assigned_open_at_start"] = sum(series[0][k] for k in COURT_KEYS)

    gseries = []
    gt, gv = GLOBAL_START, 322
    grng = random.Random(3)
    steps = int((now - GLOBAL_START).total_seconds() // 900) + 1
    while gt <= now:
        # author's court grows from 34 at the start (493 open) to 70 now
        author = 34 + round(36 * len(gseries) / max(1, steps - 1))
        gseries.append({"t": iso(gt), "reviewer": gv, "author": author, "tsc": 101, "merge_ready": 3,
                        "possibly_abandoned": 17, "draft": 33, "to_author": 0, "to_reviewer": 0})
        gt += timedelta(seconds=900)
        gv = max(250, gv + grng.choice([-1, 0, 0, 0, 1]))
    gpoints = {"before": 95.125, "during": 131.625, "after": 162.75}[phase]
    glob = window(GLOBAL_START, GLOBAL_END, "during", 83 + (with_outcome or 0), None, 30, 10)
    glob.update({"assigned_total": 120, "assigned_open_at_start": room["assigned_open_at_start"],
                 "assigned_with_outcome": with_outcome or 0,
                 "open_at_start": sum(gseries[0][k] for k in COURT_KEYS)})
    glob["by_kind"] = {"merged_after_review": 24, "review_given": 36, "comment_given": 9, "closed_with_reason": 11, "blocked_with_reason": 2, "sent_to_tsc": 1}
    glob["courts"] = {"scope": "all open PRs in the primary repo", "scope_id": "all",
                      # 17 PRs nudged with no author answer: the review found the world total 17 short
                      "now": {"reviewer": 310 - (with_outcome or 0) // 2, "author": 70, "tsc": 102, "merge_ready": 3,
                              "possibly_abandoned": 17, "draft": 33},
                      "series": gseries}
    # global levels 1-3 at 30 / 75 / 142.5 points
    glob["levels"] = _levels(gpoints, GLOBAL_LEVELS,
                             [datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc),
                              datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc),
                              datetime(2026, 12, 11, 22, 30, tzinfo=timezone.utc)])
    pre = window(PRE_START, ROOM_START, "during" if phase == "before" else "after", 6,
                 {"merged_after_review": 1, "review_given": 3, "comment_given": 1, "closed_with_reason": 1, "blocked_with_reason": 0, "sent_to_tsc": 0},
                 0, 1)

    def event(repo, number, title, kind, at, windows, assigned, points, rnd, weight=1.0, bounty=1.0,
              avatar=None, review_state=None):
        """A feed event with what it earned in each of its windows (schema 4):
        points = base x bounty; effort and neglect are the bounty's parts."""
        effort, neglect = (0.4, (bounty - 1) / 0.4 - 1) if bounty > 1 else (0.0, 0.0)
        score = {w: {"points": round(points, 4), "round": rnd, "weight": weight, "base": round(points / bounty, 4),
                     "bounty": bounty, "effort": effort, "neglect": round(neglect, 4),
                     "version": None if kind in NO_POINT_KINDS else 1} for w in windows}
        main = "room" if "room" in windows else windows[0]
        out = {"repo": repo, "number": number, "title": title, "kind": kind, "at": iso(at), "windows": windows,
               "assigned": assigned, "score": score, "points": points,
               "breakdown": dict(score[main], window=main)}
        if avatar and kind != "nudged":
            out["warden_avatar"] = avatar
        if review_state and kind == "review_given":
            out["review_state"] = review_state
        return out

    feed = []
    ref = min(now, ROOM_END - timedelta(minutes=1))   # recorded events stop at the room end
    if started:
        # (kind, points, round, weight, bounty, review_state): first review round 1.0, later rounds halve,
        # a PR sent to TSC with a reason 0, a nudge 0, a second event in an open round 0,
        # one large PR with size weight 1.5
        # and one review of a long-waiting hard PR with bounty x2.4 (points = base x bounty)
        plan = [("review_given", 2.4, 1, 1.0, 2.4, "APPROVED"), ("merged_after_review", 1.0, 1, 1.0, 1.0, None),
                ("comment_given", 0.5, 2, 1.0, 1.0, None), ("sent_to_tsc", 0.0, None, 1.0, 1.0, None),
                ("closed_with_reason", 0.25, 3, 1.0, 1.0, None), ("nudged", 0.0, None, 1.0, 1.0, None),
                ("review_given", 0.0, None, 1.0, 1.0, "CHANGES_REQUESTED"),
                ("merged_after_review", 1.5, 1, 1.5, 1.0, None)]
        for i in range(12):
            kind, pts, rnd, wt, bty, rstate = plan[i % 8]
            e = event(PRIMARY, 5650 - i * 37, TITLES[i], kind, ref - timedelta(minutes=2 + i * 9),
                      ["room", "global"], i % 3 != 2, pts, rnd, wt, bty,
                      avatar=DEMO_AVATARS[i % len(DEMO_AVATARS)], review_state=rstate)
            if i == 7:
                e["approved_on_older_head"] = True
            feed.append(e)
        # secondary repos earn points by the same rules
        feed.append(event("valkey-io/valkey-doc", 412, "Document CLUSTER SLOT-STATS memory-bytes", "review_given",
                          ref - timedelta(minutes=6), ["room", "global"], False, 1.0, 1,
                          avatar=DEMO_AVATARS[1], review_state="APPROVED"))
        feed.append(event("valkey-io/valkey-io.github.io", 298, "Blog: Valkey 9.1 release notes", "merged_after_review",
                          ref - timedelta(minutes=33), ["room", "global"], False, 0.5, 2,
                          avatar=DEMO_AVATARS[2]))
        feed.sort(key=lambda e: e["at"], reverse=True)
        feed = feed[:20]
    else:
        for i in range(4):
            feed.append(event(PRIMARY, 5590 - i * 11, TITLES[12 + i], "review_given", now - timedelta(hours=3 + i),
                              ["pre_meeting", "global"], True, 1.0, 1,
                              avatar=DEMO_AVATARS[i % len(DEMO_AVATARS)], review_state="APPROVED"))

    # points per repo: the secondary repos' share, the rest is the primary repo's.
    # (points, PRs with an outcome) per window, in SECONDARY order.
    sec_share = {
        "room": {"before": [(0.0, 0)] * 6,
                 "during": [(1.5, 2), (1.0, 1), (2.0, 2), (0.0, 0), (0.5, 1), (0.0, 0)],
                 "after": [(2.5, 3), (1.5, 2), (3.5, 3), (1.0, 1), (0.5, 1), (0.0, 0)]}[phase],
        "global": [(6.0, 6), (4.5, 4), (9.0, 7), (2.0, 2), (1.5, 1), (1.0, 1)],
        "pre_meeting": [(1.0, 1), (0.0, 0), (1.0, 1), (0.0, 0), (0.0, 0), (0.0, 0)]}
    for name, win, total in (("room", room, points), ("global", glob, gpoints), ("pre_meeting", pre, 6.0)):
        share = sec_share[name]
        win["by_repo"] = [{"repo": PRIMARY, "prs_with_outcome": win["prs_with_outcome"] or 0,
                           "points": round(total - sum(p for p, _ in share), 4)}]
        win["by_repo"] += [{"repo": repo, "prs_with_outcome": n, "points": p}
                           for (repo, _), (p, n) in zip(SECONDARY, share)]

    rerev = [] if not started else [
        {"number": 5421 + i * 13, "title": TITLES[(i + 5) % len(TITLES)],
         "waiting_since": iso(ref - timedelta(minutes=34 - i * 7)), "assigned": True} for i in range(5)]
    reasons = ["first_review", "needs_nudge", "approval_stale_head", "first_review", "review",
               "needs_more_approvals", "first_review", "review"]
    pool = [{"number": 4810 + i * 61, "title": TITLES[(i + 14) % len(TITLES)], "age_days": 40 + i * 23,
             "turn": "reviewer", "reason": reasons[i], "labels": []} for i in range(8)]
    # live bounties (reviewer's court, not needs_nudge), highest first; three are pool PRs
    bounties = [
        {"number": 4932, "repo": PRIMARY, "title": TITLES[16], "multiplier": 2.4},
        {"number": 4810, "repo": PRIMARY, "title": TITLES[14], "multiplier": 1.8},
        {"number": 377, "repo": "valkey-io/valkey-doc", "title": "Explain cluster bus ports", "multiplier": 1.7},
        {"number": 5115, "repo": PRIMARY, "title": TITLES[19], "multiplier": 1.6},
    ]
    # rule version 2 (a bounty change) took effect 4 minutes before now
    changed = now - timedelta(minutes=4)
    rules = {"current_version": 2,
             "file_error": "rules.yaml: unknown key bounty.k2" if rules_error else None,
             "versions": [{"version": 1, "effective_at": iso(GLOBAL_START), "changed": []},
                          {"version": 2, "effective_at": iso(changed), "changed": ["bounty"]}]}
    for name, win, n in (("room", room, 1), ("global", glob, 3), ("pre_meeting", pre, 0)):
        win["template_comments"] = n if (name != "room" or started) else 0

    runs = _ci_runs(now)
    fail = [r for r in runs if r["conclusion"] == "failure"]
    srng = random.Random(11)
    room["levels"]["series"] = (_points_series(room["levels"], ROOM_LEVELS, ROOM_START, min(now, ROOM_END), srng)
                                if started else [])
    glob["levels"]["series"] = _points_series(glob["levels"], GLOBAL_LEVELS, GLOBAL_START, now, srng)
    gnow = glob["courts"]["now"]
    g_open = sum(gnow.values())   # backlog and turns agree with the world-view courts
    if room_scope == "all":
        # All open PRs: the assigned burn-down plus the other open PRs, which
        # stay at what they are now (gnow minus the assigned PRs now).
        off = {k: gnow[k] - room_now[k] for k in COURT_KEYS}
        room["courts"] = {"scope": "all open PRs in the primary repo", "scope_id": "all", "now": dict(gnow),
                          "series": [dict(p, **{k: p[k] + off[k] for k in COURT_KEYS}) for p in series]}
    state = {
        "schema_version": 4,
        "demo": True,
        "rules": rules,
        "rules_changed_at": iso(changed),
        "bounties": bounties,
        "generated_at": iso(now),
        "data_as_of": iso(now),
        "last_full_snapshot": iso(now - timedelta(minutes=6)),
        "title": "PR PRISON",
        "primary_repo": "valkey-io/valkey",
        "windows": {"room": room, "global": glob, "pre_meeting": pre},
        "assignments": {"loaded": True, "assigned_total": 120, "assigned_open_now": sum(room_now.values()),
                        "attendees": 12, "pool_total": 30, "warnings": []},
        "backlog": {"repo": PRIMARY, "open": g_open, "draft": 33,
                    "open_by_repo": {PRIMARY: g_open, **{repo: hist[-1] for repo, hist in SECONDARY}},
                    "ready": g_open - 33, "ready_no_human_review": 208,
                    "major_decision_pending": 112 - ({"before": 0, "during": 9, "after": 21}[phase]),
                    "age_buckets": {"all": {"lt_30d": 175, "d30_90": 147, "d90_365": 140, "gt_365d": 56},
                                    "ready": {"lt_30d": 167, "d30_90": 140, "d90_365": 129, "gt_365d": 49}},
                    "open_at_room_start": 515 if started else None, "open_at_global_start": glob["open_at_start"],
                    "delta_since_room_start": (g_open - 515) if started else None,
                    "delta_since_global_start": g_open - glob["open_at_start"],
                    "series": [{"t": s["t"], "open": 493 + i // 20} for i, s in enumerate(gseries)]},
        "turns": {
            "all_open": {"total": g_open, "by_turn": {"author": gnow["author"], "reviewer": gnow["reviewer"],
                                                      "tsc": gnow["tsc"], "merge_ready": gnow["merge_ready"],
                                                      "abandoned_candidate": gnow["possibly_abandoned"],
                                                      "none": gnow["draft"]},
                         "by_reason": {"needs_nudge": 100, "first_review": 110, "rereview_after_author_response": 65},
                         "needs_nudge": 100, "back_to_reviewer_in_room": 9, "back_to_reviewer_in_global": 40},
            "assigned_open": {"total": sum(room_now.values()),
                              "by_turn": {"author": room_now["author"], "reviewer": room_now["reviewer"],
                                          "tsc": room_now["tsc"], "merge_ready": room_now["merge_ready"],
                                          "abandoned_candidate": room_now["possibly_abandoned"],
                                          "none": room_now["draft"]},
                              "by_reason": {}, "needs_nudge": 6, "back_to_reviewer_in_room": 9,
                              "back_to_reviewer_in_global": 12},
            "ready_for_rereview": rerev,
        },
        "feed": feed,
        "pool": pool,
        "secondary": [
            {"repo": repo, "open_now": hist[-1],
             "history": [{"t": iso(GLOBAL_START - timedelta(weeks=8 - i)), "open": v, "source": "weekly"}
                         for i, v in enumerate(hist)]}
            for repo, hist in SECONDARY],
        "ci": {"workflow": "ci.yml", "branch": "unstable",
               "status": {"state": "passing", "latest_at": runs[1 if runs[0]["status"] != "completed" else 0]["finished_at"],
                          "failure_began_at": None, "failure_began_exact": True,
                          "failure_after_room_start": bool(fail) and started,
                          "failure_after_global_start": bool(fail)},
               "runs": runs},
        "rate_limit": {"remaining": 4490, "limit": 5000, "reset_at": iso(now + timedelta(minutes=40)),
                       "points_last_hour": 160, "points_since_start": 900, "calls_since_start": 400,
                       "rest_calls_since_start": 60},
        "errors": [],
        # always all three; reached_at stays null unless --victories and already reached
        "victories": [{"id": i, "title": ti, "window": win, "reached_at": iso(at) if victories and at <= now else None}
                      for i, ti, win, at in VICTORIES],
        "history": {"sessions": 0, "total_prs_with_outcome": 0, "burndown": []},
    }
    return state



def _append_live_event(state, step, now_dt):
    """Push one fresh PR completion onto the demo feed so live polling
    triggers a Jail Break celebration automatically."""
    samples = [
        (PRIMARY, 5661, "Fix replica buffer limit check during full sync", "merged_after_review", None, 2.4, 2.4),
        (PRIMARY, 5672, "Add CLUSTER SLOT-STATS memory-bytes column", "review_given", "APPROVED", 1.8, 1.8),
        (PRIMARY, 5684, "Free client query buffer after large pipeline", "closed_with_reason", None, 1.0, 1.0),
        ("valkey-io/valkey-doc", 419, "Document new config lazyfree-lazy-user-flush", "merged_after_review", None, 1.0, 1.0),
        (PRIMARY, 5695, "Atomic slot migration: handle target restart", "review_given", "CHANGES_REQUESTED", 1.5, 1.5),
    ]
    repo, number, title, kind, rstate, pts, bty = samples[step % len(samples)]
    num = number + (step // len(samples)) * 100
    effort, neglect = (0.4, (bty - 1) / 0.4 - 1) if bty > 1 else (0.0, 0.0)
    sc = {"points": round(pts, 4), "round": 1, "weight": 1.0, "base": round(pts / bty, 4),
          "bounty": bty, "effort": effort, "neglect": round(neglect, 4), "version": 1}
    ev = {"repo": repo, "number": num, "title": title, "kind": kind, "at": iso(now_dt),
          "windows": ["room", "global"], "assigned": repo == PRIMARY,
          "score": {"room": sc, "global": sc}, "points": pts,
          "breakdown": dict(sc, window="room"),
          "warden_avatar": DEMO_AVATARS[step % len(DEMO_AVATARS)]}
    if rstate:
        ev["review_state"] = rstate
    state["feed"] = ([ev] + list(state.get("feed") or []))[:20]
    for wname in ("room", "global"):
        w = state["windows"][wname]
        if repo == PRIMARY and w.get("prs_with_outcome") is not None:
            w["prs_with_outcome"] += 1
        lv = w.get("levels")
        if lv and lv.get("points") is not None:
            lv["points"] = round(lv["points"] + pts, 4)
            lv["points_floor"] = int(lv["points"])


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m pr_prison.web.demo",
                                 description="Serve or write a demo state.json for the room screen.")
    ap.add_argument("--phase", choices=sorted(NOW), default="during")
    ap.add_argument("--port", type=int, default=8321, help="loopback port")
    ap.add_argument("--victories", action="store_true", help="add the three demo victories")
    ap.add_argument("--rules-error", action="store_true", help="the rules file is invalid (rules.file_error)")
    ap.add_argument("--room-scope", choices=("all", "assigned"), default="all",
                    help="room courts count all open PRs (default) or only the assigned ones")
    ap.add_argument("--live-jailbreaks", action="store_true",
                    help="append a fresh PR completion to state.json every --interval seconds")
    ap.add_argument("--interval", type=int, default=15,
                    help="seconds between live demo ticks (default 15)")

    ap.add_argument("--write", metavar="PATH", help="write the demo state.json and exit")
    args = ap.parse_args(argv)
    state = build_demo_state(args.phase, args.victories, args.rules_error, args.room_scope)
    if args.write:
        Path(args.write).write_text(json.dumps(state, indent=1) + "\n")
        return 0
    path = Path(tempfile.mkdtemp(prefix="pr-prison-demo-")) / "state.json"
    path.write_text(json.dumps(state))
    _, url = start_server(path, args.port)
    nominal = NOW[args.phase]
    print(f"demo ({args.phase}): {url}?now={iso(nominal)}&theme=prison&jailbreak=demo   "
          f"(press J or click 'Jail Break!' to replay; T toggles theme)",
          file=sys.stderr)
    t0 = time.monotonic()
    step = 0
    try:
        while True:
            time.sleep(max(1, args.interval))
            now_dt = nominal + timedelta(seconds=time.monotonic() - t0)
            state["generated_at"] = state["data_as_of"] = iso(now_dt)
            if args.live_jailbreaks and args.phase == "during":
                _append_live_event(state, step, now_dt)
                step += 1
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state))
            tmp.replace(path)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
