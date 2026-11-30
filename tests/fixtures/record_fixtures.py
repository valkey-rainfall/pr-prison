"""Re-record tests/fixtures/*.json from GitHub (read-only GraphQL).

    PR_PRISON_TOKEN=$(gh auth token) python3 tests/fixtures/record_fixtures.py

Sanitized before writing: human logins become user1, user2, ... (bots
keep their login), every body becomes "x" repeated to its measured
length (fetch.measure_comment: quoted lines dropped), plus a bare
suggestion fence when it had one, so the parser measures the same
numbers; titles are removed, and commit headlines keep only the
merge-from-base prefix.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pr_prison.config import DEFAULT_BOTS  # noqa: E402
from pr_prison.fetch import (  # noqa: E402
    MERGE_HEADLINES,
    PR_FIELDS,
    REVIEW_THREADS_QUERY,
    SUGGESTION_FENCE,
    THREAD_COMMENTS,
    measure_comment,
)
from pr_prison.gql import RATE_FIELDS, GraphQL  # noqa: E402
from pr_prison.rules import is_bot, is_reply_candidate  # noqa: E402

REPO = ("valkey-io", "valkey")
NUMBERS = (5585, 5596, 5583, 5656, 5530, 5627)
HERE = Path(__file__).parent
BOTS = {b.lower() for b in DEFAULT_BOTS}


class Sanitizer:
    def __init__(self):
        self.names = {}

    def login(self, actor):
        if not actor or not actor.get("login"):
            return
        login = actor["login"]
        if is_bot(login, actor.get("__typename"), BOTS):
            return
        actor["login"] = self.names.setdefault(login, f"user{len(self.names) + 1}")

    def walk(self, obj):
        if isinstance(obj, list):
            for x in obj:
                self.walk(x)
            return
        if not isinstance(obj, dict):
            return
        for key in ("author", "actor"):
            if isinstance(obj.get(key), dict):
                self.login(obj[key])
                user = obj[key].get("user")
                if isinstance(user, dict):
                    self.login(user)
        if isinstance(obj.get("body"), str):
            length, suggestion = measure_comment(obj["body"])
            obj["body"] = "x" * length + ("\n" + SUGGESTION_FENCE if suggestion else "")
        if isinstance(obj.get("messageHeadline"), str):
            head = obj["messageHeadline"]
            obj["messageHeadline"] = next((p + "x" for p in MERGE_HEADLINES if head.startswith(p)), "x")
        for value in obj.values():
            self.walk(value)


def main():
    gql = GraphQL()
    parts = [f"p{n}: pullRequest(number: {n}) {{ {PR_FIELDS} }}" for n in NUMBERS]
    query = "query { %s repository(owner: \"%s\", name: \"%s\") { %s } }" % (
        RATE_FIELDS, REPO[0], REPO[1], "\n".join(parts))
    data = gql.execute(query)["repository"]
    nodes = [data[f"p{n}"] for n in NUMBERS]
    ids = [r["id"] for n in nodes for r in n["reviews"]["nodes"]
           if r.get("submittedAt") and is_reply_candidate(
               {"state": r["state"], "body_len": len((r.get("body") or "").strip()),
                "inline": r["comments"]["totalCount"]})]
    threads = gql.execute(REVIEW_THREADS_QUERY % (RATE_FIELDS, THREAD_COMMENTS), {"ids": ids})["nodes"]
    s = Sanitizer()
    s.walk(nodes)
    s.walk(threads)
    for n in nodes:
        n["title"] = f"PR {n['number']} (title removed)"
    (HERE / "pr_nodes.json").write_text(json.dumps(nodes, indent=1) + "\n")
    (HERE / "review_threads.json").write_text(json.dumps([t for t in threads if t], indent=1) + "\n")
    print(f"recorded {len(nodes)} PRs and {len(ids)} thread lookups, {gql.points_total} points", file=sys.stderr)


if __name__ == "__main__":
    main()
