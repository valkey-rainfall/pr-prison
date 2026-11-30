"""Scored entries: review rounds and decisions, locked once scored. Pure.

Each poll finds a PR's point entries (outcomes.review_rounds) with the
rule version in force at each entry's time (rulebook.RuleBook). A new
entry gets its points then, including the bounty multiplier at that
moment, and is locked: later polls never change it, whatever the rules
or the data say later. Locked entries are kept per window and PR key in
the cache (persisted["scored"]).

Entry: {at, event, kind, round, weight, base, bounty, effort, neglect,
points, version, substantive, text_hash, zeroed?}. base = round points
after the per-PR cap; points = base * bounty (decisions: bounty 1.0).

The one exception to "a scored entry never changes": a comment_given
entry whose text_hash later becomes a template in the window (a third
copy appears on another PR) is set to 0 points (zeroed: "template"), so
every copy of a template earns nothing whichever poll saw it first.
Reached levels still never go down.

Edge cases (documented in docs/state-schema.md):
- An event that happened before a rule change but is first seen after it
  (search lag, a restart) is scored with the old version, because the
  version is chosen by event time.
- A late event with an earlier time than locked entries is added with
  what is left of the per-PR cap; the locked entries keep their points.
"""

from __future__ import annotations

import dataclasses

from .bounty import NO_BOUNTY, bounty_for
from .outcomes import review_rounds
from .rules import classify_turn, iso, ts

EPS = 1e-9


def _in_span(t, start, end):
    return (start is None or t >= start) and (end is None or t < end)


def fresh_entries(pr, start, end, book, templates=frozenset()):
    """[(entry, version)] of review_rounds entries, each from the rule
    version in force at its time. templates: the window's template
    comment hashes (outcomes.template_hashes)."""
    out = []
    for version, vstart, vend in book.spans():
        if (vend is not None and vend <= start) or (vstart is not None and vstart >= end):
            continue
        policy = dataclasses.replace(book.rules(version).policy, template_hashes=templates)
        for e in review_rounds(pr, start, end, policy):
            if _in_span(e["at"], vstart, vend):
                out.append((e, version))
    return sorted(out, key=lambda x: x[0]["at"])


def entry_key(e):
    return e["event"], iso(ts(e["at"]))


def _bounty(pr, key, repo, entry, rules, index):
    """The multiplier at the entry's time (rounds only; decisions and
    0-point entries get 1.0). With bounty_requires_substance, only a
    substantive event (outcomes.is_substantive_review, a substantial
    comment, or a merge or close made to count by one) gets a bounty."""
    if entry["kind"] != "round" or entry["base"] <= 0 or index is None:
        return dict(NO_BOUNTY)
    if rules.bounty.requires_substance and not entry.get("substantive"):
        return dict(NO_BOUNTY)
    turn = classify_turn(pr, None, rules.policy, at=entry["at"])
    return bounty_for(pr, key, repo, turn, rules, index, at=entry["at"])


def score_pr(pr, key, repo, start, end, book, locked, index, templates=frozenset()):
    """New locked entry list for one PR in [start, end). locked: the
    entries from earlier polls (not modified)."""
    entries = [dict(e) for e in locked or []]
    seen = {entry_key(e) for e in entries}
    for e, version in fresh_entries(pr, start, end, book, templates):
        if entry_key(e) in seen:
            continue
        rules = book.rules(version)
        left = rules.policy.pr_cap * e["weight"] - sum(x["base"] for x in entries)
        new = {"at": iso(e["at"]), "event": e["event"], "kind": e["kind"], "round": e["round"],
               "weight": e["weight"], "base": round(max(0.0, min(e["points"], left)), 4), "version": version,
               "substantive": bool(e.get("substantive")), "text_hash": e.get("text_hash") or ""}
        new.update(_bounty(pr, key, repo, dict(new, at=e["at"]), rules, index))
        new["points"] = round(new["base"] * new["bounty"], 4)
        entries.append(new)
        seen.add(entry_key(new))
    for e in entries:
        if e.get("text_hash") in templates and e["event"] == "comment_given" and not e.get("zeroed"):
            e.update(base=0.0, points=0.0, zeroed="template")
    return sorted(entries, key=lambda x: ts(x["at"]))


def scored_list(scored_map):
    """[(datetime, points)] over every PR of a locked map."""
    return [(ts(r["at"]), r["points"]) for rounds in scored_map.values() for r in rounds]
