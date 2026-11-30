from pr_prison.assignments import load_assignments, parse_assignments


def test_missing_file_is_fine(tmp_path):
    a = load_assignments(tmp_path / "nope.yaml")
    assert a == {"loaded": False, "assigned": {}, "pool": [], "warnings": []}


def test_parse_mapping_and_pool():
    a = parse_assignments("assignments:\n  1234: alice\n  '#1240': bob\npool: [1301, 1302, 1301]\n")
    assert a["assigned"] == {1234: "alice", 1240: "bob"}
    assert a["pool"] == [1301, 1302]


def test_duplicate_pr_rejected(tmp_path):
    p = tmp_path / "assignments.yaml"
    p.write_text("assignments:\n  1234: alice\n  1234: bob\n")
    a = load_assignments(p)
    assert not a["loaded"] and "more than once" in a["warnings"][0]


def test_bad_yaml_warning_does_not_echo_content(tmp_path):
    p = tmp_path / "assignments.yaml"
    p.write_text("assignments:\n  1234: secretlogin\n   bad: [\n")
    a = load_assignments(p)
    assert not a["loaded"] and "secretlogin" not in a["warnings"][0]


def test_pool_overlap_warns():
    a = parse_assignments("assignments:\n  1: a\npool: [1, 2]\n")
    assert a["warnings"] == ["1 pool PRs are also assigned"]


def test_wrong_shapes_are_rejected(tmp_path):
    p = tmp_path / "assignments.yaml"
    for text, words in (("- 1\n- 2\n", "must be a mapping"), ("assignments: [1, 2]\n", "'assignments'"),
                        ("pool: 7\n", "'pool'"), ("pool: [abc]\n", "bad pool PR number")):
        p.write_text(text)
        a = load_assignments(p)
        assert not a["loaded"] and words in a["warnings"][0], text
