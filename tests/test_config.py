import pytest

from pr_prison.config import load_config


def write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


def test_minimal_config(tmp_path):
    cfg = load_config(write(tmp_path, "repo: a/b\n"))
    assert cfg.repo == "a/b"
    assert cfg.thresholds["approvals_to_ship"] == 2
    assert cfg.poll_seconds == 30


def test_threshold_override_merges_with_defaults(tmp_path):
    cfg = load_config(write(tmp_path, "repo: a/b\nthresholds:\n  stale_days: 60\n"))
    assert cfg.thresholds["stale_days"] == 60
    assert cfg.thresholds["small_loc"] == 100  # default preserved


def test_missing_repo_rejected(tmp_path):
    with pytest.raises(ValueError, match="'repo' is required"):
        load_config(write(tmp_path, "title: X\n"))


def test_unknown_key_rejected(tmp_path):
    with pytest.raises(ValueError, match="unknown config keys: mergrs"):
        load_config(write(tmp_path, "repo: a/b\nmergrs: [x]\n"))
