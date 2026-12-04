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
    assert cfg.policy.comment_min_chars == 80 and cfg.policy.size_weight is False
    assert cfg.policy.size_bands == ((50, 1.0), (300, 1.5), (1000, 2.0), (None, 3.0))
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


def test_comment_and_size_weight_settings():
    cfg = build_config({**BASE, "substantial_comment_min_chars": 40, "size_weight": "on",
                        "size_weight_bands": [[100, 1], [None, 2.5]]})
    p = cfg.policy
    assert p.comment_min_chars == 40 and p.size_weight is True and p.size_bands == ((100, 1.0), (None, 2.5))
    assert build_config({**BASE, "size_weight": False}).policy.size_weight is False  # YAML off
    assert build_config({**BASE, "size_weight": True}).policy.size_weight is True    # YAML on


@pytest.mark.parametrize("raw,match", [
    ({"substantial_comment_min_chars": 0}, "substantial_comment_min_chars"),
    ({"size_weight": "maybe"}, "size_weight must be on or off"),
    ({"size_weight_bands": [[100, 1]]}, "size_weight_bands"),
    ({"size_weight_bands": [[300, 1], [100, 2], [None, 3]]}, "size_weight_bands"),
    ({"size_weight_bands": [[100, 0], [None, 3]]}, "size_weight_bands"),
    ({"size_weight_bands": [[None, 1], [None, 3]]}, "size_weight_bands"),
    ({"size_weight_bands": [7]}, "size_weight_bands items"),
    ({"summary_review_rule": "count"}, "unknown config keys"),
])
def test_comment_and_size_weight_validation(raw, match):
    with pytest.raises(ValueError, match=match):
        build_config({**BASE, **raw})


def test_example_config_loads():
    cfg = load_config("config.example.yaml")
    assert cfg.primary_repo == "valkey-io/valkey" and cfg.secondary_repos


def test_room_scope_defaults_to_all_and_is_validated():
    assert build_config(BASE).room_scope == "all"
    assert build_config(dict(BASE, room_scope="assigned")).room_scope == "assigned"
    with pytest.raises(ValueError, match="room_scope"):
        build_config(dict(BASE, room_scope="mine"))
