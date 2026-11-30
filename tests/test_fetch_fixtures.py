"""Recorded GraphQL nodes (sanitized: logins replaced, bodies reduced to
"x", titles removed) run through the parser and the rules."""

import json
from datetime import datetime, timezone
from pathlib import Path

from pr_prison.config import DEFAULT_BOTS
from pr_prison.fetch import parse_pr
from pr_prison.rules import classify_turn, counted_outcome, outcomes_in_window, review_rounds

BOTS = {b.lower() for b in DEFAULT_BOTS}
NODES = json.loads((Path(__file__).parent / "fixtures" / "pr_nodes.json").read_text())
PRS = {n["number"]: parse_pr(n) for n in NODES}
S = datetime(2026, 11, 23, tzinfo=timezone.utc)
E = datetime(2026, 12, 1, tzinfo=timezone.utc)


def test_fixture_has_no_secrets_or_real_text():
    raw = json.dumps(NODES)
    assert "gho_" not in raw and "ghp_" not in raw
    assert all(n["title"].endswith("(title removed)") for n in NODES)


def test_parser_reduces_bodies_and_keeps_types():
    pr = PRS[5596]
    assert pr["state"] == "MERGED" and pr["merged_at"]
    assert all(set(r) == {"author", "author_type", "state", "at", "substantive"} for r in pr["reviews"])
    assert {e["type"] for e in pr["events"]} <= {"labeled", "unlabeled", "closed", "reopened", "comment", "push", "commit"}
    assert "body" not in json.dumps(pr)


def test_merged_pr_counts_feedback_then_merge():
    outs = outcomes_in_window(PRS[5596], S, E, BOTS)
    assert [o["kind"] for o in outs] == ["feedback_given", "merged_after_review"]
    assert [r["points"] for r in review_rounds(PRS[5596], S, E, BOTS)] == [1.0, 0.5, 0.25]


def test_decision_label_by_human():
    outs = outcomes_in_window(PRS[5585], S, E, BOTS)
    assert outs[-1]["kind"] == "decision_recorded" and outs[-1]["label"] == "major-decision-approved"


def test_changes_requested_puts_pr_in_authors_court():
    pr = PRS[5583]
    assert counted_outcome(outcomes_in_window(pr, S, E, BOTS))["kind"] == "feedback_given"
    now = datetime(2026, 11, 30, 18, 20, tzinfo=timezone.utc)
    assert classify_turn(pr, now, BOTS)["turn"] == "author"


def test_silent_close_by_author_does_not_count():
    assert outcomes_in_window(PRS[5656], S, E, BOTS) == []
