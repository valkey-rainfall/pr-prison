from datetime import datetime, timedelta, timezone

import pytest

from pr_prison.config import build_config, load_config, parse_time

NOW = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)
BASE = {"repos": {"primary": "a/b"}}


def test_defaults_are_the_meeting():
    cfg = build_config(BASE)
    assert cfg.room_start == datetime(2026, 12, 11, 19, 0, tzinfo=timezone.utc)
    assert cfg.room_end == datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
    assert cfg.global_start == datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    assert cfg.assignments_sent is None
    assert cfg.poll["page_size"] == 25 and cfg.poll["delta_seconds"] == 60
    assert cfg.levels["room"] == {"first_step": 10, "ratio": 1.5}
    assert cfg.levels["global"] == {"first_step": 30, "ratio": 1.5}
    assert cfg.policy.summary_rule == "min_chars" and cfg.policy.summary_min_chars == 80
    assert "coderabbitai" in cfg.bot_set
    assert cfg.author_stale_days == 14


def test_relative_times_and_overrides():
    cfg = build_config(BASE, now=NOW, overrides={"room_start": "now-4h", "room_end": "now"})
    assert cfg.room_start == NOW - timedelta(hours=4) and cfg.room_end == NOW
    assert parse_time("now+30m", NOW) == NOW + timedelta(minutes=30)
    assert parse_time("now-7d", NOW) == NOW - timedelta(days=7)


def test_time_without_offset_rejected():
    with pytest.raises(ValueError, match="offset"):
        parse_time("2026-12-11T11:00:00")


def test_window_order_checked():
    with pytest.raises(ValueError, match="room window"):
        build_config(BASE, overrides={"room_start": "2026-12-11T15:00:00Z", "room_end": "2026-12-11T11:00:00Z"})


def test_missing_primary_rejected():
    with pytest.raises(ValueError, match="repos.primary"):
        build_config({"title": "x"})


def test_unknown_keys_rejected(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("repos:\n  primary: a/b\nmergers: [x]\n")
    with pytest.raises(ValueError, match="unknown config keys: mergers"):
        load_config(p)
    with pytest.raises(ValueError, match="unknown poll keys"):
        build_config({**BASE, "poll": {"delta_secs": 5}})


def test_levels_validated():
    cfg = build_config({**BASE, "levels": {"room": {"first_step": 5}}})
    assert cfg.levels["room"] == {"first_step": 5, "ratio": 1.5}
    for bad in ({"first_step": 0}, {"ratio": 0.9}):
        with pytest.raises(ValueError, match="levels.room"):
            build_config({**BASE, "levels": {"room": bad}})
    with pytest.raises(ValueError, match="unknown levels.room"):
        build_config({**BASE, "levels": {"room": {"steps": 3}}})


def test_summary_review_rule_validated():
    cfg = build_config({**BASE, "summary_review_rule": "count", "summary_review_min_chars": 40})
    assert cfg.policy.summary_rule == "count" and cfg.policy.summary_min_chars == 40
    with pytest.raises(ValueError, match="summary_review_rule"):
        build_config({**BASE, "summary_review_rule": "judge"})
    with pytest.raises(ValueError, match="summary_review_min_chars"):
        build_config({**BASE, "summary_review_min_chars": 0})


def test_example_config_loads():
    cfg = load_config("config.example.yaml")
    assert cfg.primary_repo == "valkey-io/valkey" and cfg.secondary_repos
