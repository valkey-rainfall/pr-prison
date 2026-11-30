"""Room screen page (pr_prison/web/index.html) and its demo state."""

import json
import re
import urllib.request
from pathlib import Path

import pytest

from pr_prison.server import BIND_HOST, start_server
from pr_prison.web.demo import NOW, build_demo_state

WEB = Path(__file__).resolve().parent.parent / "pr_prison" / "web"
PAGE = (WEB / "index.html").read_text()
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "demo_state.json"


def test_sources_are_ascii():
    for name in ("index.html", "demo.py"):
        data = (WEB / name).read_bytes()
        bad = [i for i, b in enumerate(data) if b > 0x7E or (b < 0x20 and b not in (9, 10))]
        assert not bad, f"{name}: non-ASCII byte at {bad[:5]}"


def test_no_html_injection_sinks():
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in PAGE, sink


def test_no_external_resources():
    # The only URLs: the SVG namespace and one plain text link (not loaded).
    urls = set(re.findall(r"https?://[^\s\"'<>)]+", PAGE))
    assert urls == {"http://www.w3.org/2000/svg",
                    "https://rainsupreme.github.io/valkey-daily-dashboard/#heatmap"}
    assert "<link" not in PAGE and "@import" not in PAGE and "<img" not in PAGE
    assert "url(" not in PAGE
    assert re.findall(r"fetch\(([^,)]*)", PAGE) == ['"state.json"']
    assert 'target="_blank" rel="noopener noreferrer"' in PAGE


def _hex(c):
    c = c.lstrip("#")
    return [int(c[i:i + 2], 16) / 255 for i in (0, 2, 4)]


def _lum(c):
    r, g, b = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in _hex(c)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def theme_vars():
    dark = re.search(r":root\{(.*?)\}", PAGE, re.S).group(1)
    light = re.search(r':root\[data-theme="light"\]\{(.*?)\}', PAGE, re.S).group(1)
    parse = lambda block: dict(re.findall(r"--([\w-]+):(#[0-9a-fA-F]{6})", block))
    return {"dark": parse(dark), "light": parse(light)}


# (foreground, background, minimum). 4.5 = WCAG AA text, 3 = AA non-text.
TEXT_PAIRS = [
    ("text", "bg"), ("text", "panel"), ("muted", "bg"), ("muted", "panel"),
    ("c-rev", "panel"), ("lvl", "panel"), ("pass", "panel"), ("fail", "panel"),
    ("link", "panel"), ("stale-text", "stale-bg"), ("bg", "pass"), ("bg", "fail"),
    ("bg", "lvl"), ("text", "win-bg"), ("muted", "win-bg"), ("text", "panel2"),
]
GRAPHIC_PAIRS = [
    ("c-rev", "panel"), ("c-auth", "panel"), ("c-tsc", "panel"), ("c-merge", "panel"),
    ("c-draft", "panel"), ("lvl", "panel"), ("lvl", "lvl-area"), ("line", "panel"),
    ("win-line", "win-bg"), ("run", "panel"), ("c-rev", "band"),
]


def contrast_table():
    rows = []
    for theme, v in theme_vars().items():
        for fg, bg in TEXT_PAIRS:
            rows.append((theme, fg, bg, contrast(v[fg], v[bg]), 4.5))
        for fg, bg in GRAPHIC_PAIRS:
            rows.append((theme, fg, bg, contrast(v[fg], v[bg]), 3.0))
    return rows


def test_contrast_wcag_aa():
    low = [r for r in contrast_table() if r[3] < r[4]]
    assert not low, low


@pytest.mark.parametrize("phase", sorted(NOW))
def test_demo_state_shape(phase):
    s = build_demo_state(phase, victories=True)
    assert s["schema_version"] == 2 and s["demo"] is True
    for w in ("room", "global"):
        lv = s["windows"][w]["levels"]
        assert {"level", "points", "previous_threshold", "next_threshold", "reached"} <= set(lv)
        assert "thresholds" not in lv   # the page must not need a fixed list
        assert set(s["windows"][w]["courts"]["now"]) == {"reviewer", "author", "tsc", "merge_ready", "draft"}
    assert {v["id"] for v in s["victories"]} == {"room_clear", "inbox_zero", "year_old_cleared"}
    text = json.dumps(s)
    for key in ('"login"', '"author_login"', '"reviewer_login"', '"attendee"', '"name"'):
        assert key not in text
    assert s["windows"]["room"]["status"] == phase


@pytest.mark.parametrize("phase", ["during", "after"])
def test_demo_levels_series(phase):
    s = build_demo_state(phase, levels_series=True)
    for w in ("room", "global"):
        win, lv = s["windows"][w], s["windows"][w]["levels"]
        series = lv["series"]
        assert all(set(p) == {"t", "points"} for p in series)
        times = [p["t"] for p in series]
        assert times == sorted(times) and times[0] == win["start"]
        pts = [p["points"] for p in series]
        assert pts == sorted(pts) and pts[-1] == lv["points"]
        # every level-up anchor is a measured sample at its threshold
        for r in lv["reached"]:
            assert {"t": r["at"], "points": float(r["threshold"])} in series
    assert "series" not in build_demo_state(phase)["windows"]["room"]["levels"]


def test_fixture_matches_generator():
    assert json.loads(FIXTURE.read_text()) == build_demo_state("during")


def test_demo_served_on_loopback(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps(build_demo_state("during")))
    server, url = start_server(path, 0)
    try:
        assert url.startswith(f"http://{BIND_HOST}:") and BIND_HOST == "127.0.0.1"
        page = urllib.request.urlopen(url + "?demo=1&view=world").read().decode()
        assert "PR PRISON" in page and "state.json" in page
        state = json.loads(urllib.request.urlopen(url + "state.json").read())
        assert state["demo"] is True
    finally:
        server.shutdown()
        server.server_close()
