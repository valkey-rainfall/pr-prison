"""Recorded GraphQL nodes (see fixtures/record_fixtures.py; sanitized:
logins replaced, bodies reduced to "x" of the measured length, titles
and commit headlines removed) run through the parser and the rules."""

import dataclasses
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pr_prison.config import DEFAULT_BOTS
from pr_prison.fetch import classify_threads, measure_comment, parse_pr
from pr_prison.outcomes import counted_outcome, outcomes_in_window, review_rounds
from pr_prison.rules import Policy, classify_turn

BOTS = frozenset(b.lower() for b in DEFAULT_BOTS)
P = Policy(bots=BOTS)
HERE = Path(__file__).parent / "fixtures"
NODES = json.loads((HERE / "pr_nodes.json").read_text())
THREADS = {t["id"]: classify_threads(t, BOTS) for t in json.loads((HERE / "review_threads.json").read_text())}
WEIGHTED = dataclasses.replace(P, size_weight=True)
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
            info = THREADS.get(r["id"])
            if info:
                r.update(thread=info["kind"], reply_len=info["len"], reply_suggestion=info["suggestion"])
        prs[pr["number"]] = pr
    return prs


PRS = load()


def test_fixture_has_no_secrets_or_real_text():
    raw = json.dumps(NODES) + (HERE / "review_threads.json").read_text()
    assert "gho_" not in raw and "ghp_" not in raw
    assert all(n["title"].endswith("(title removed)") for n in NODES)
    assert all(set(r["body"]) <= {"x"} for n in NODES for r in n["reviews"]["nodes"])
    threads = json.loads((HERE / "review_threads.json").read_text())
    assert all(set(c["body"].replace("```suggestion", "").strip()) <= {"x"}
               for t in threads for c in t["comments"]["nodes"])


def test_parser_reduces_bodies_and_keeps_types():
    pr = PRS[5596]
    assert pr["state"] == "MERGED" and pr["merged_at"] and pr["head_oid"]
    keys = {"id", "author", "author_type", "state", "at", "body_len", "inline", "commit"}
    assert all(set(r) - {"thread", "reply_len", "reply_suggestion"} == keys for r in pr["reviews"])
    assert pr["size"] > 0
    assert {e["type"] for e in pr["events"]} <= {"labeled", "unlabeled", "closed", "reopened", "comment", "push", "commit"}
    assert '"body"' not in json.dumps(pr)
    assert pr["truncated"] == {"reviews": False, "timeline": False}


def test_update_branch_merge_is_not_an_author_response():
    merges = [e for e in PRS[5596]["events"] if e["type"] == "commit" and e["merge"]]
    assert merges and all(e["actor"] != PRS[5596]["author"] for e in merges)


def test_thread_lookup_results():
    assert {v["kind"] for v in THREADS.values()} == {"new", "human", "bot"}
    assert {k[-6:]: v["len"] for k, v in THREADS.items() if v["kind"] == "human"}["a7a3Gw"] == 13


def test_merged_pr_counts_review_comment_merge_and_flags_older_head():
    outs = outcomes_in_window(PRS[5596], S, E, P)
    assert [o["kind"] for o in outs] == ["review_given", "comment_given", "merged_after_review"]
    assert outs[-1]["approved_on_older_head"] is True
    assert [r["points"] for r in review_rounds(PRS[5596], S, E, P)] == [1.0, 0.5, 0.25, 0.125, 0.0625]
    assert [r["points"] for r in review_rounds(PRS[5596], RS, RE, P)] == [1.0]


def test_size_weight_on_a_271_line_pr():
    assert PRS[5596]["size"] == 271
    assert [r["points"] for r in review_rounds(PRS[5596], RS, RE, WEIGHTED)] == [1.5]


def test_tsc_decision_label_earns_nothing():
    # #5585 got major-decision-approved in the room window: TSC decisions
    # are not tracked, so only the comment is an outcome.
    assert any(e.get("label") == "major-decision-approved" for e in PRS[5585]["events"])
    outs = outcomes_in_window(PRS[5585], RS, RE, P)
    assert [o["kind"] for o in outs] == ["comment_given"]
    # N3: the comment continues a round that began before the room window
    # (no author response since 11-28), so the room window earns nothing.
    assert review_rounds(PRS[5585], RS, RE, P) == []
    # Over 8 days: rounds only (1 + 0.5 + 0.25), under the cap.
    assert sum(r["points"] for r in review_rounds(PRS[5585], S, E, P)) == 1.75


def test_hold_review_counts_and_moves_the_turn():
    for n in (5583, 5627):
        assert counted_outcome(outcomes_in_window(PRS[n], RS, RE, P))["kind"] == "review_given"
    assert classify_turn(PRS[5627], NOW, P)["reason"] == "feedback_given"


def test_substantial_reply_in_bot_thread_counts_as_comment():
    assert [o["kind"] for o in outcomes_in_window(PRS[5530], RS, RE, P)] == ["comment_given"]
    assert classify_turn(PRS[5530], NOW, P)["reason"] == "ci_failing"


def test_silent_close_by_author_does_not_count():
    assert outcomes_in_window(PRS[5656], S, E, P) == []


def test_measure_comment_drops_quotes_and_finds_suggestions():
    assert measure_comment(None) == (0, False)
    assert measure_comment("> a long quoted line from the reviewer\n  > another\nok") == (2, False)
    assert measure_comment("```suggestion\nx = 1\n```") == (len("```suggestion\nx = 1\n```"), True)


@pytest.mark.parametrize("body,expected", [
    ("```suggestion\nx = 1\n```", True),
    ("```suggestion\n```", False),                 # empty block
    ("```suggestion\n   \n\t\n```", False),          # only blank lines
    ("```suggestion\n```\nlater text", False),     # text after the block does not count
    ("text\n  ```suggestion\n  y = 2\n  ```", True),  # indented fence
    ("```suggestion\nz = 3", True),                 # unclosed block runs to the end
    ("```python\nx = 1\n```", False),              # other fences are not suggestions
    ("> ```suggestion\n> x = 1\n> ```", False),     # quoted from another comment
])
def test_suggestion_needs_a_non_blank_line(body, expected):
    assert measure_comment(body)[1] is expected


def test_issue_comment_is_measured_and_empty_ones_dropped():
    node = dict(NODES[0], timelineItems={"filteredCount": 2, "nodes": [
        {"__typename": "IssueComment", "createdAt": "2026-11-30T10:00:00Z", "body": "> q\n" + "y" * 90,
         "author": {"__typename": "User", "login": "u"}},
        {"__typename": "IssueComment", "createdAt": "2026-11-30T10:01:00Z", "body": "  ",
         "author": {"__typename": "User", "login": "u"}}]})
    events = parse_pr(node)["events"]
    assert [(e["type"], e["body_len"], e["suggestion"]) for e in events] == [("comment", 90, False)]


def test_classify_threads_edge_cases():
    reply = {"body": "y" * 10, "replyTo": {"author": {"__typename": "User", "login": "h"}}}
    assert classify_threads({"comments": {"totalCount": 0, "nodes": []}}, BOTS)["kind"] == "new"
    assert classify_threads({"comments": {"totalCount": 21, "nodes": [reply]}}, BOTS)["kind"] == "new"
    mixed = {"comments": {"totalCount": 2, "nodes": [reply, {"body": "z", "replyTo": None}]}}
    assert classify_threads(mixed, BOTS) == {"kind": "new", "len": 10, "suggestion": False, "marker_match": False}
    assert classify_threads({"comments": {"totalCount": 1, "nodes": [reply]}}, BOTS)["kind"] == "human"
