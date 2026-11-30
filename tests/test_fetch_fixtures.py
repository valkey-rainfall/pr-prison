"""Recorded GraphQL nodes (see fixtures/record_fixtures.py; sanitized:
logins replaced, bodies reduced to "x" of the same length, titles and
commit headlines removed) run through the parser and the rules."""

import dataclasses
import json
from datetime import datetime, timezone
from pathlib import Path

from pr_prison.config import DEFAULT_BOTS
from pr_prison.fetch import classify_threads, parse_pr
from pr_prison.outcomes import counted_outcome, outcomes_in_window, review_rounds
from pr_prison.rules import Policy, classify_turn

BOTS = frozenset(b.lower() for b in DEFAULT_BOTS)
P = Policy(bots=BOTS)
HERE = Path(__file__).parent / "fixtures"
NODES = json.loads((HERE / "pr_nodes.json").read_text())
THREADS = {t["id"]: classify_threads(t, BOTS) for t in json.loads((HERE / "review_threads.json").read_text())}
S = datetime(2026, 11, 23, tzinfo=timezone.utc)
E = datetime(2026, 12, 1, tzinfo=timezone.utc)
# The room window of the first real snapshot (author report, 2026-11-30).
RS = datetime(2026, 11, 30, 14, 24, tzinfo=timezone.utc)
RE = datetime(2026, 11, 30, 18, 26, tzinfo=timezone.utc)
NOW = datetime(2026, 11, 30, 18, 30, tzinfo=timezone.utc)


def load():
    prs = {}
    for node in NODES:
        pr = parse_pr(node)
        for r in pr["reviews"]:
            if r["id"] in THREADS:
                r["thread"] = THREADS[r["id"]]
        prs[pr["number"]] = pr
    return prs


PRS = load()


def kinds(n, start=S, end=E, policy=P):
    return [o["kind"] for o in outcomes_in_window(PRS[n], start, end, policy)]


def test_fixture_has_no_secrets_or_real_text():
    raw = json.dumps(NODES) + (HERE / "review_threads.json").read_text()
    assert "gho_" not in raw and "ghp_" not in raw
    assert all(n["title"].endswith("(title removed)") for n in NODES)
    assert all(set(r["body"]) <= {"x"} for n in NODES for r in n["reviews"]["nodes"])


def test_parser_reduces_bodies_and_keeps_types():
    pr = PRS[5596]
    assert pr["state"] == "MERGED" and pr["merged_at"] and pr["head_oid"]
    keys = {"id", "author", "author_type", "state", "at", "body_len", "inline", "commit"}
    assert all(set(r) - {"thread"} == keys for r in pr["reviews"])
    assert {e["type"] for e in pr["events"]} <= {"labeled", "unlabeled", "closed", "reopened", "comment", "push", "commit"}
    assert '"body"' not in json.dumps(pr)
    assert pr["truncated"] == {"reviews": False, "timeline": False}


def test_update_branch_merge_is_not_an_author_response():
    merges = [e for e in PRS[5596]["events"] if e["type"] == "commit" and e["merge"]]
    assert merges and all(e["actor"] != PRS[5596]["author"] for e in merges)


def test_thread_lookup_results():
    assert set(THREADS.values()) == {"new", "human", "bot"}


def test_merged_pr_counts_feedback_then_merge_and_flags_older_head():
    outs = outcomes_in_window(PRS[5596], S, E, P)
    assert [o["kind"] for o in outs] == ["feedback_given", "merged_after_review"]
    assert outs[-1]["approved_on_older_head"] is True
    assert [r["points"] for r in review_rounds(PRS[5596], S, E, P)] == [1.0, 0.5, 0.25]
    assert [r["points"] for r in review_rounds(PRS[5596], RS, RE, P)] == [1.0]


def test_decision_label_by_human_continues_the_open_round():
    outs = outcomes_in_window(PRS[5585], S, E, P)
    assert outs[-1]["kind"] == "decision_recorded" and outs[-1]["label"] == "major-decision-approved"
    # N3: feedback on 11-29 and no author response since, so the room
    # decision is part of a round that began before the room window.
    assert kinds(5585, RS, RE) == ["decision_recorded"]
    assert review_rounds(PRS[5585], RS, RE, P) == []


def test_hold_review_is_not_feedback_by_default():
    for n in (5583, 5627):
        assert kinds(n, RS, RE) == []
    assert classify_turn(PRS[5627], NOW, P)["turn"] == "reviewer"


def test_hold_review_counts_under_rule_count():
    count = dataclasses.replace(P, summary_rule="count")
    assert counted_outcome(outcomes_in_window(PRS[5583], RS, RE, count))["kind"] == "feedback_given"
    assert classify_turn(PRS[5627], NOW, count)["reason"] == "feedback_given"


def test_hold_review_waits_for_author_under_rule_on_author_response():
    wait = dataclasses.replace(P, summary_rule="on_author_response")
    assert kinds(5627, RS, RE, wait) == []


def test_reply_in_bot_thread_is_no_outcome():
    assert kinds(5530, RS, RE) == []


def test_silent_close_by_author_does_not_count():
    assert outcomes_in_window(PRS[5656], S, E, P) == []
