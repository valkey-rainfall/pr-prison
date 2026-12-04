"""Collector: live rule versions, bounties and their data (fake GitHub)."""

import json
import os

from test_poller import ASSIGN, Clock, iso, m, make, raw_pr, seed

from pr_prison.cli import measure_k_command


def write_rules(tmp_path, text, mtime):
    f = tmp_path / "rules.yaml"
    f.write_text(text)
    os.utime(f, (mtime, mtime))


def review_node(number, minutes, repo="o/core", who="other"):
    return {"number": number, "repository": {"nameWithOwner": repo}, "author": {"__typename": "User", "login": "w"},
            "reviews": {"nodes": [{"state": "COMMENTED", "submittedAt": iso(m(minutes)),
                                   "author": {"__typename": "User", "login": who}}]}}


class TestRuleVersions:
    def test_change_is_not_retroactive_and_shows_in_state(self, tmp_path):
        write_rules(tmp_path, "author_stale_days: 14\n", 1000)
        clock = Clock(m(60))
        gql, rest, c = make(tmp_path, clock, ASSIGN)
        seed(gql)
        state = c.poll(force_full=True)
        assert state["schema_version"] == 4
        assert state["rules"] == {"current_version": 1, "file_error": None, "versions": [
            {"version": 1, "effective_at": iso(m(60)), "changed": []}]}
        assert state["rules_changed_at"] is None
        assert state["windows"]["room"]["levels"]["points"] == 2.0

        write_rules(tmp_path, "author_stale_days: 14\npoints: {first_round: 5, per_pr_cap: 10}\n", 2000)
        clock.t = m(62)
        gql.open[3] = gql.updated[3] = raw_pr(3, reviews=[("reviewer-z", "CHANGES_REQUESTED", 61)])
        state = c.poll()
        assert state["rules"]["current_version"] == 2 and state["rules_changed_at"] == iso(m(62))
        assert state["rules"]["versions"][1]["changed"] == ["points"]
        # PRs 1 and 2 keep 1.0 each; PR 3's review at m61 is before the change: old rules too
        assert state["windows"]["room"]["levels"]["points"] == 3.0
        clock.t = m(64)
        gql.open[4] = gql.updated[4] = raw_pr(4, reviews=[("reviewer-z", "CHANGES_REQUESTED", 63)])
        state = c.poll()
        assert state["windows"]["room"]["levels"]["points"] == 8.0      # new event, new rules
        feed = {e["number"]: e for e in state["feed"]}
        assert feed[4]["breakdown"]["version"] == 2 and feed[1]["breakdown"]["version"] == 1

    def test_invalid_rules_file_keeps_the_old_rules(self, tmp_path):
        write_rules(tmp_path, "author_stale_days: 14\n", 1000)
        clock = Clock(m(60))
        gql, rest, c = make(tmp_path, clock, ASSIGN)
        seed(gql)
        c.poll(force_full=True)
        write_rules(tmp_path, "points: {per_pr_cap: -3}\n", 2000)
        clock.t = m(61)
        state = c.poll()
        assert state["rules"]["current_version"] == 1
        assert any(e["what"] == "rules file" and "kept version 1" in e["error"] for e in state["errors"])
        assert c.cfg.policy.pr_cap == 2.0

    def test_versions_and_locked_scores_survive_a_restart(self, tmp_path):
        clock = Clock(m(60))
        gql, rest, c = make(tmp_path, clock, ASSIGN)
        seed(gql)
        c.poll(force_full=True)
        write_rules(tmp_path, "points: {first_round: 7, per_pr_cap: 10}\n", 2000)
        clock.t = m(70)
        gql2, rest2, c2 = make(tmp_path, clock, ASSIGN)
        gql2.open, gql2.updated = gql.open, gql.updated
        state = c2.poll()
        assert state["rules"]["current_version"] == 2
        assert state["windows"]["room"]["levels"]["points"] == 2.0


class TestBounties:
    def setup(self, tmp_path, extra=None):
        clock = Clock(m(60))
        gql, rest, c = make(tmp_path, clock, ASSIGN, extra=extra)
        seed(gql)
        gql.open[3] = raw_pr(3, size=1000)
        gql.open_secondary[8] = raw_pr(8, repo="o/docs", size=1000)
        gql.files["PR-o/core-3"] = {"id": "PR-o/core-3", "headRefOid": "", "files": {
            "totalCount": 1, "nodes": [{"path": "src/a.c", "additions": 1000, "deletions": 0}]}}
        gql.review_times = [review_node(n, -100) for n in range(10, 30)]
        return clock, gql, c

    def test_bounty_list_backfill_and_file_lookup(self, tmp_path):
        clock, gql, c = self.setup(tmp_path, {"bounty": {"k": 10}})
        state = c.poll(force_full=True)
        got = {(b["repo"], b["number"]): b["multiplier"] for b in state["bounties"]}
        assert got[("o/core", 3)] == 4.0 and got[("o/docs", 8)] == 4.0     # effort 1, neglect at cap 2
        assert all(b["multiplier"] >= 1.5 for b in state["bounties"])
        assert set(state["bounties"][0]) == {"number", "repo", "title", "multiplier"}
        assert len(gql.backfill_queries) == 1 and "repo:o/core repo:o/docs" in gql.backfill_queries[0]
        calls = gql.file_calls
        clock.t = m(80)
        c.poll(force_full=True)
        assert len(gql.backfill_queries) == 1          # cached
        assert gql.file_calls == calls                   # heads did not change
        cache = json.loads((tmp_path / "cache.json").read_text())
        assert "other" not in json.dumps(cache["review_index"])   # times only, no logins

    def test_review_events_lock_their_bounty(self, tmp_path):
        clock, gql, c = self.setup(tmp_path, {"bounty": {"k": 10}})
        gql.open[3] = gql.updated[3] = raw_pr(3, size=1000, reviews=[("reviewer-z", "CHANGES_REQUESTED", 50)])
        state = c.poll(force_full=True)
        e = [x for x in state["feed"] if x["number"] == 3][0]
        assert (e["breakdown"]["bounty"], e["breakdown"]["effort"], e["breakdown"]["neglect"]) == (4.0, 1.0, 2.0)
        assert e["points"] == 4.0
        assert not any(b["number"] == 3 and b["repo"] == "o/core" for b in state["bounties"])  # author's court now

    def test_backfill_failure_is_an_error(self, tmp_path):
        clock, gql, c = self.setup(tmp_path)
        gql.review_times = None
        state = c.poll(force_full=True)
        assert any(e["what"] == "review backfill" for e in state["errors"])
        # the next full poll tries again and recovers
        gql.review_times = [review_node(n, -100) for n in range(10, 30)]
        clock.t = m(80)
        state = c.poll(force_full=True)
        assert not any(e["what"] == "review backfill" and e["at"] == iso(m(80)) for e in state["errors"])
        assert len(gql.backfill_queries) == 2

    def test_backfill_runs_again_when_a_repo_is_added(self, tmp_path):
        clock, gql, c = self.setup(tmp_path)
        c.poll(force_full=True)
        assert len(gql.backfill_queries) == 1
        clock.t = m(80)
        gql2, _, c2 = make(tmp_path, clock, ASSIGN, extra={"repos": {"primary": "o/core", "secondary": ["o/docs", "o/site"]}})
        gql2.open, gql2.review_times = gql.open, gql.review_times
        c2.poll(force_full=True)
        assert len(gql2.backfill_queries) == 1 and "repo:o/site" in gql2.backfill_queries[0]
        clock.t = m(100)
        c2.poll(force_full=True)
        assert len(gql2.backfill_queries) == 1          # cached for the new repo list

    def test_file_and_secondary_open_failures_are_errors(self, tmp_path):
        clock, gql, c = self.setup(tmp_path)
        gql.files = None                                     # files lookup raises
        gql.open_secondary = None                            # secondary open snapshot raises
        state = c.poll(force_full=True)
        whats = {e["what"] for e in state["errors"]}
        assert {"PR file lookup", "secondary open PRs"} <= whats

    def test_secondary_pr_that_closes_leaves_the_bounty_list(self, tmp_path):
        clock, gql, c = self.setup(tmp_path, {"bounty": {"k": 10}})
        assert any(b["repo"] == "o/docs" for b in c.poll(force_full=True)["bounties"])
        gql.updated_secondary[8] = raw_pr(8, repo="o/docs", size=1000, state="CLOSED", closed=61)
        clock.t = m(62)
        assert not any(b["repo"] == "o/docs" for b in c.poll()["bounties"])

    def test_disabled_bounty_fetches_nothing_extra(self, tmp_path):
        clock, gql, c = self.setup(tmp_path, {"bounty": {"enabled": False}})
        state = c.poll(force_full=True)
        assert state["bounties"] == [] and gql.backfill_queries == [] and gql.file_calls == 0

    def test_measure_k(self, tmp_path, capsys):
        clock, gql, c = self.setup(tmp_path)
        assert measure_k_command(c) == 0
        out = capsys.readouterr().out
        assert "distinct PRs reviewed in the last 8 weeks: 20" in out and "K = 10" in out

    def test_measure_k_needs_8_weeks_of_backfill(self, tmp_path, capsys):
        clock, gql, c = self.setup(tmp_path, {"poll": {"review_backfill_days": 30}})
        assert measure_k_command(c) == 2


def test_template_comment_on_three_prs_earns_nothing(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    body = "Friendly reminder from the review rota: please rebase and answer the open questions on this PR."
    for n in (6, 7, 8):
        node = {"__typename": "IssueComment", "createdAt": iso(m(20 + n)), "body": body,
                "author": {"__typename": "User", "login": "rota-helper"}}
        gql.open[n] = gql.updated[n] = raw_pr(n, timeline=[node])
    room = c.poll(force_full=True)["windows"]["room"]
    assert room["template_comments"] == 1
    assert room["levels"]["points"] == 2.0          # only PRs 1 and 2, as in seed()
    assert room["by_kind"]["comment_given"] == 0


def test_template_copies_split_across_polls_all_end_at_zero(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    body = "Friendly reminder from the review rota: please rebase and answer the open questions on this PR."

    def copy(n, minute):
        node = {"__typename": "IssueComment", "createdAt": iso(m(minute)), "body": body,
                "author": {"__typename": "User", "login": "rota-helper"}}
        gql.open[n] = gql.updated[n] = raw_pr(n, timeline=[node])

    copy(6, 26)
    copy(7, 27)
    room = c.poll(force_full=True)["windows"]["room"]
    assert room["levels"]["points"] == 4.0 and room["levels"]["level"] == 4    # 2 seed PRs + 2 copies
    assert room["template_comments"] == 0
    copy(8, 61)
    clock.t = m(62)
    room = c.poll()["windows"]["room"]
    assert room["template_comments"] == 1
    assert room["levels"]["points"] == 2.0           # all three copies earn 0 now
    assert room["levels"]["level"] == 4              # a reached level is never lost
    assert room["by_kind"]["comment_given"] == 0 and room["prs_with_outcome"] == 2


class TestRulesFileHandling:
    def test_a_file_changed_less_than_2_s_ago_is_read_next_poll(self, tmp_path):
        write_rules(tmp_path, "author_stale_days: 14\n", 1000)
        clock = Clock(m(60))
        gql, rest, c = make(tmp_path, clock, ASSIGN)
        seed(gql)
        c.poll(force_full=True)
        write_rules(tmp_path, "author_stale_days: 9\n", m(61).timestamp() - 1)
        clock.t = m(61)
        assert c.poll()["rules"]["current_version"] == 1     # 1 s old: maybe still being written
        clock.t = m(62)
        state = c.poll()
        assert state["rules"]["current_version"] == 2 and c.cfg.author_stale_days == 9

    def test_invalid_file_stays_visible_until_a_valid_one_loads(self, tmp_path):
        write_rules(tmp_path, "author_stale_days: 14\n", 1000)
        clock = Clock(m(60))
        gql, rest, c = make(tmp_path, clock, ASSIGN)
        seed(gql)
        assert c.poll(force_full=True)["rules"]["file_error"] is None
        write_rules(tmp_path, "points: {per_pr_cap: -3}\n", 2000)
        for minute in (61, 62, 63):
            clock.t = m(minute)
            state = c.poll()
            assert "kept version 1" in state["rules"]["file_error"]
        write_rules(tmp_path, "author_stale_days: 10\n", 3000)
        clock.t = m(64)
        state = c.poll()
        assert state["rules"]["file_error"] is None and state["rules"]["current_version"] == 2

    def test_invalid_file_at_start_is_visible(self, tmp_path):
        write_rules(tmp_path, "nope: 1\n", 1000)
        gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
        seed(gql)
        state = c.poll(force_full=True)
        assert "using config.yaml rules" in state["rules"]["file_error"]
