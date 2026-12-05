import dataclasses
import os
from datetime import timedelta
from pathlib import Path

import pytest
from helpers import T0

from pr_prison.bounty import effective_lines, effort
from pr_prison.config import build_config
from pr_prison.rulebook import RuleBook, build_rules, changed_keys, read_rules_file, rules_hash, single_book


def m(minutes):
    return T0 + timedelta(minutes=minutes)


def write(path, text, mtime):
    path.write_text(text)
    os.utime(path, (mtime, mtime))


class TestBuildRules:
    def test_defaults(self):
        r = build_rules({})
        p = r.policy
        assert (p.first_round, p.round_ratio, p.pr_cap) == (1.0, 0.5, 2.0)
        assert not hasattr(p, "decision_points")
        assert p.comment_accounts == frozenset({"rainsupreme"}) and p.comment_markers == ("robo-rain",)
        assert p.template_min_prs == 3
        assert "coderabbitai" in p.bots and p.stale_days == 14
        assert r.levels["room"] == {"first_step": 10.0, "ratio": 1.5}
        b = r.bounty
        assert (b.enabled, b.k, b.neglect_cap, b.core_bonus, b.list_min) == (True, 352.0, 2.0, 0.2, 1.5)
        assert "src/commands.def" in b.effort_paths("valkey-io/valkey")["ignore"]
        assert b.effort_paths("valkey-io/valkey-doc") == {"ignore": [], "half": [], "core": []}
        assert b.default_ignore == ()     # empty in code; the deployment sets it in rules.yaml

    def test_old_decision_points_key_loads_and_is_ignored(self):
        p = build_rules({"points": {"first_round": 2.0, "decision": 5.0}}).policy
        assert (p.first_round, p.round_ratio, p.pr_cap) == (2.0, 0.5, 2.0)
        with pytest.raises(ValueError):
            build_rules({"points": {"bogus": 1.0}})

    def test_values(self):
        r = build_rules({"points": {"per_pr_cap": 3, "round_ratio": 1}, "bot_comment_accounts": ["Me"],
                         "bot_comment_markers": ["[Bot]"], "template_min_prs": 0, "bounty": {"enabled": "off", "k": 10,
                                                                      "repos": {"o/x": {"core": ["src/*"]}}}})
        assert r.policy.pr_cap == 3.0 and r.policy.round_ratio == 1.0
        assert r.policy.comment_accounts == frozenset({"me"}) and r.policy.comment_markers == ("[bot]",)
        assert r.policy.template_min_prs == 0
        assert r.bounty.enabled is False and r.bounty.k == 10.0
        assert r.bounty.effort_paths("o/x") == {"ignore": [], "half": [], "core": ["src/*"]}

    @pytest.mark.parametrize("raw, words", [
        ({"nope": 1}, "unknown rule keys"),
        ({"points": {"cap": 2}}, "unknown points keys"),
        ({"points": {"round_ratio": 2}}, "round_ratio"),
        ({"author_stale_days": 0}, "author_stale_days"),
        ({"substantial_comment_min_chars": 0}, "substantial_comment_min_chars"),
        ({"bot_comment_accounts": "rainsupreme"}, "list of logins"),
        ({"bot_comment_markers": [""]}, "bot_comment_markers"),
        ({"template_min_prs": 1}, "template_min_prs"),
        ({"template_min_prs": -2}, "template_min_prs"),
        ({"bounty": {"k": 0}}, "k > 0"),
        ({"bounty": {"repos": []}}, "bounty.repos"),
        ({"bounty": {"default_ignore": "*.lock"}}, "bounty.default_ignore"),
        ({"bounty": {"default_ignore": [1]}}, "bounty.default_ignore"),
        ({"bounty": {"repos": {"o/x": {"core": "src"}}}}, "path patterns"),
        ({"bounty": {"repos": {"o/x": {"heavy": []}}}}, "unknown bounty.repos.o/x keys"),
        ({"bounty": "on"}, "bounty must be a mapping"),
        ({"bounty": {"enabled": "maybe"}}, "bounty.enabled"),
    ])
    def test_invalid(self, raw, words):
        with pytest.raises(ValueError, match=words):
            build_rules(raw)

    def test_hash_and_changed_keys(self):
        assert rules_hash({"a": 1, "b": 2}) == rules_hash({"b": 2, "a": 1})
        assert rules_hash({"a": 1}) != rules_hash({"a": 2})
        assert changed_keys({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 4}) == ["b", "c"]


class TestRuleBook:
    def test_first_version_from_config_and_file(self, tmp_path):
        f = tmp_path / "rules.yaml"
        write(f, "author_stale_days: 7\n", 1000)
        store = {}
        book = RuleBook({"author_stale_days": 14, "substantial_comment_min_chars": 40}, str(f), store, m(0))
        assert book.current_version == 1
        assert book.current.policy.stale_days == 7          # the file wins
        assert book.current.policy.comment_min_chars == 40  # config.yaml keeps the rest
        assert book.state_block() == {"current_version": 1, "file_error": None,
                                      "versions": [{"version": 1, "effective_at": "2026-12-11T19:00:00Z",
                                                    "changed": []}]}
        assert book.changed_at() is None

    def test_change_adds_a_version_only_when_content_changes(self, tmp_path):
        f = tmp_path / "rules.yaml"
        write(f, "author_stale_days: 7\n", 1000)
        store = {}
        book = RuleBook({}, str(f), store, m(0))
        assert book.reload(m(1)) is False                    # same mtime
        write(f, "author_stale_days: 7\n", 2000)
        assert book.reload(m(2)) is False                    # touched, same content
        write(f, "author_stale_days: 3\npoints: {per_pr_cap: 4}\n", 3000)
        assert book.reload(m(3)) is True
        assert book.current_version == 2 and book.current.policy.stale_days == 3
        assert store["versions"][1]["changed"] == ["author_stale_days", "points"]
        assert book.changed_at() == "2026-12-11T19:03:00Z"
        assert book.rules(1).policy.stale_days == 7

    def test_old_file_with_decision_points_loads_without_error(self, tmp_path):
        f = tmp_path / "rules.yaml"
        write(f, "points:\n  first_round: 1.0\n  decision: 1.0\n  per_pr_cap: 3.0\n", 1000)
        book = RuleBook({}, str(f), {}, m(0))
        assert book.errors == [] and book.file_error is None
        assert book.current.policy.pr_cap == 3.0

    def test_invalid_file_keeps_old_rules_and_records_an_error(self, tmp_path):
        f = tmp_path / "rules.yaml"
        write(f, "author_stale_days: 7\n", 1000)
        book = RuleBook({}, str(f), {}, m(0))
        write(f, "points: {per_pr_cap: -1}\n", 2000)
        assert book.reload(m(1)) is False
        assert book.current_version == 1 and book.current.policy.stale_days == 7
        assert "kept version 1" in book.errors[-1]
        write(f, "points: [\n", 3000)                         # not YAML
        assert book.reload(m(2)) is False and len(book.errors) == 2
        write(f, "- a list\n", 4000)                          # not a mapping
        assert book.reload(m(3)) is False and "must be a mapping" in book.errors[-1]

    def test_invalid_file_at_start_uses_config_rules(self, tmp_path):
        f = tmp_path / "rules.yaml"
        write(f, "nope: 1\n", 1000)
        book = RuleBook({"author_stale_days": 5}, str(f), {}, m(0))
        assert book.current.policy.stale_days == 5
        assert any("unknown rule keys" in e for e in book.errors)

    def test_versions_survive_a_restart(self, tmp_path):
        f = tmp_path / "rules.yaml"
        write(f, "author_stale_days: 7\n", 1000)
        store = {}
        RuleBook({}, str(f), store, m(0))
        write(f, "author_stale_days: 9\n", 2000)
        book = RuleBook({}, str(f), store, m(10))             # changed while stopped
        assert book.current_version == 2 and store["versions"][1]["effective_at"] == "2026-12-11T19:10:00Z"

    def test_version_at_and_spans(self, tmp_path):
        f = tmp_path / "rules.yaml"
        write(f, "author_stale_days: 7\n", 1000)
        book = RuleBook({}, str(f), {}, m(0))
        write(f, "author_stale_days: 8\n", 2000)
        book.reload(m(30))
        assert book.version_at(m(-1000)) == 1                # older than the first poll: version 1
        assert book.version_at(m(29)) == 1
        assert book.version_at(m(30)) == 2
        assert book.spans() == [(1, None, m(30)), (2, m(30), None)]

    def test_missing_file_and_single_book(self, tmp_path):
        book = RuleBook({"author_stale_days": 5}, str(tmp_path / "none.yaml"), {}, m(0))
        assert book.current.policy.stale_days == 5 and book.reload(m(1)) is False
        assert single_book({}).current_version == 1


COMMITTED = Path(__file__).resolve().parent.parent / "rules.yaml"
GENERATED = ["*.lock", "*package-lock.json", "*pnpm-lock.yaml", "*yarn.lock", "*go.sum",
             "vendor/*", "*/vendor/*", "*.min.js", "*.min.css"]


def test_committed_rules_file_is_a_new_k_version_and_keeps_the_old_k_before_it(tmp_path):
    """The repo's rules.yaml (the deployment's rules) sets only bounty.k
    and bounty.default_ignore. Added to a deployment that ran without it,
    it is version 2 from the poll that reads it; events before that keep
    version 1 and K = 352."""
    raw = read_rules_file(COMMITTED)
    assert set(raw) == {"bounty"} and set(raw["bounty"]) == {"k", "default_ignore"}
    new = build_rules(raw)
    assert new.bounty.k == 484.0 and new.bounty.default_ignore == tuple(GENERATED)
    assert dataclasses.replace(new.bounty, k=352.0, default_ignore=()) == build_rules({}).bounty   # nothing else

    f = tmp_path / "rules.yaml"
    store = {}
    book = RuleBook({}, str(f), store, m(0))                  # no rules file yet
    write(f, COMMITTED.read_text(), 1000)
    assert book.reload(m(30)) is True
    assert store["versions"][1]["changed"] == ["bounty"]
    assert book.rules(book.version_at(m(29))).bounty.k == 352.0
    assert book.rules(book.version_at(m(30))).bounty.k == 484.0


def test_default_ignore_is_a_new_rule_version_and_old_versions_keep_their_effort(tmp_path):
    """The deployment before this change ran with {bounty: {k: 484}}.
    Adding default_ignore to rules.yaml is a new version (changed:
    bounty); version 1 still ignores nothing outside valkey-io/valkey."""
    f = tmp_path / "rules.yaml"
    write(f, "bounty:\n  k: 484\n", 1000)
    store = {}
    book = RuleBook({}, str(f), store, m(0))
    write(f, COMMITTED.read_text(), 2000)
    assert book.reload(m(30)) is True
    assert store["versions"][1]["changed"] == ["bounty"]
    old, new = book.rules(1).bounty, book.rules(2).bounty
    assert old.effort_paths("valkey-io/valkey-bloom")["ignore"] == []
    assert new.effort_paths("valkey-io/valkey-bloom")["ignore"] == GENERATED
    assert old.k == new.k == 484.0


class TestDefaultIgnore:
    BOUNTY = build_rules(read_rules_file(COMMITTED)).bounty

    def test_added_to_every_repo_and_valkey_keeps_its_own_patterns(self):
        valkey = self.BOUNTY.effort_paths("valkey-io/valkey")
        base = build_rules({}).bounty.effort_paths("valkey-io/valkey")
        assert valkey["ignore"] == GENERATED + base["ignore"]
        assert (valkey["half"], valkey["core"]) == (base["half"], base["core"])
        assert self.BOUNTY.effort_paths("o/no-entry") == {"ignore": GENERATED, "half": [], "core": []}

    def test_does_not_change_the_configured_lists(self):
        b = build_rules({"bounty": {"default_ignore": ["*.lock"], "repos": {"o/x": {"ignore": ["a/*"]}}}}).bounty
        assert b.effort_paths("o/x")["ignore"] == ["*.lock", "a/*"]
        assert b.effort_paths("o/x")["ignore"] == ["*.lock", "a/*"]    # repeated call: no growth
        assert dict(b.repos)["o/x"]["ignore"] == ["a/*"]

    @pytest.mark.parametrize("path, ignored", [
        ("Cargo.lock", True), ("crates/x/Cargo.lock", True), ("package-lock.json", True),
        ("web/package-lock.json", True), ("pnpm-lock.yaml", True), ("site/yarn.lock", True),
        ("go.sum", True), ("tools/go.sum", True), ("vendor/x/y.go", True), ("src/vendor/a.c", True),
        ("static/js/app.min.js", True), ("css/site.min.css", True),
        ("README.md", False), ("content/topics/a.md", False), ("third_party/simsimd/c/x.c", False),
        ("src/lock.c", False), ("go.mod", False), ("src/vendored.c", False), ("Cargo.toml", False),
    ])
    def test_patterns_on_root_and_nested_paths(self, path, ignored):
        lines, _ = effective_lines([(path, 100)], self.BOUNTY.effort_paths("valkey-io/valkey-doc"))
        assert (lines == 0) is ignored

    def test_lock_file_pr_effort_drops(self):
        """valkey-bloom#126 'Commit Cargo.lock': 991 of 1021 lines in Cargo.lock."""
        p = {"size": 1022, "files": [[".github/workflows/ci.yml", 22], [".gitignore", 1], ["Cargo.lock", 991],
                                     ["build.sh", 8]]}             # the real file list (2026-12-05 poll)
        before = build_rules({"bounty": {"k": 484}}).bounty
        assert effort(p, before.effort_paths("valkey-io/valkey-bloom"), 0.2) == 1.0
        e = effort(p, self.BOUNTY.effort_paths("valkey-io/valkey-bloom"), 0.2)
        assert e == pytest.approx(0.2457, abs=1e-4)          # (log10(31) - 1) / 2
        assert 1 + e * (1 + 2.0) == pytest.approx(1.737, abs=1e-3)   # at the neglect cap: 4.00 -> 1.74


def test_config_reads_rule_keys_and_rules_file():
    cfg = build_config({"repos": {"primary": "o/core"}, "rules_file": "r.yaml", "bounty": {"k": 99},
                        "bot_comment_accounts": []})
    assert cfg.rules_file == "r.yaml" and cfg.rules_raw == {"bounty": {"k": 99}, "bot_comment_accounts": []}
    assert cfg.rules.bounty.k == 99.0 and cfg.policy.comment_accounts == frozenset()
    with pytest.raises(ValueError, match="bounty"):
        build_config({"repos": {"primary": "o/core"}, "bounty": {"k": -1}})
