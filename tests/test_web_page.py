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
    ("c-rev", "panel"), ("c-merge", "panel"), ("c-auth", "panel"), ("c-tsc", "panel"), ("c-draft", "panel"),
    ("lvl", "panel"), ("lvl", "lvl-area"), ("line", "panel"),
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


def test_court_layers_order_and_colors():
    # Stack (and legend) order bottom to top, with the two focus layers first.
    rows = re.findall(r'\["(\w+)", "[^"]+", "--([\w-]+)", (true|false)\]', PAGE)
    assert [r[0] for r in rows] == ["merge_ready", "reviewer", "author", "tsc", "draft"]
    assert [r[2] for r in rows] == ["true", "true", "false", "false", "false"]
    soft = float(re.search(r"var SOFT = ([0-9.]+);", PAGE).group(1))
    assert 0 < soft < 1
    for theme, v in theme_vars().items():
        panel = _hex(v["panel"])
        # the color each layer is drawn with: full strength, or SOFT blended over the panel
        drawn = [[c if focus == "true" else soft * c + (1 - soft) * p for c, p in zip(_hex(v[var]), panel)]
                 for _, var, focus in rows]
        for i in range(len(drawn)):
            for j in range(i + 1, len(drawn)):
                dist = sum((a - b) ** 2 for a, b in zip(drawn[i], drawn[j])) ** 0.5 * 255
                assert dist >= 60, (theme, rows[i][0], rows[j][0], round(dist))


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


def _script():
    return re.search(r"<script>(.*)</script>", PAGE, re.S).group(1)


def test_assigned_total_has_one_source():
    # "N assigned" in the main panel, the level panel and the world view summary
    # all come from assignedTotal(); no other code reads the two fields it uses.
    js = re.sub(r"^\s*//.*$", "", _script(), flags=re.M)   # whole-line comments may name the fields
    helper = re.search(r"function assignedTotal\(s\) \{.*?\n\}", js, re.S).group(0)
    rest = js.replace(helper, "")
    for field in ("assigned_open_at_start", "assigned_open_now", "assigned_total"):
        assert field not in rest, field
    assert "assigned_open_at_start" in helper and "assigned_open_now" in helper
    assert rest.count("assignedTotal(") >= 3   # main panel, level panel, world summary


def _fixture():
    return json.loads(FIXTURE.read_text())


# The small hand-written fixture, and the generated demo state in every phase.
STATES = [pytest.param(_fixture, "during", id="fixture")] + [
    pytest.param(lambda p=p: build_demo_state(p, victories=True, levels_series=True), p, id="generated-" + p)
    for p in sorted(NOW)]


@pytest.mark.parametrize("make, phase", STATES)
def test_demo_assigned_numbers_agree(make, phase):
    s = make()
    room = s["windows"]["room"]
    open_now = sum(room["courts"]["now"].values())
    assert s["assignments"]["assigned_open_now"] == open_now == s["turns"]["assigned_open"]["total"]
    if phase == "before":
        assert room["assigned_open_at_start"] is None
    else:
        # the first sample is taken at the room start: it holds exactly the assigned PRs open then
        first = room["courts"]["series"][0]
        assert first["t"] == room["start"]
        assert sum(first[k] for k in room["courts"]["now"]) == room["assigned_open_at_start"]
        assert open_now <= room["assigned_open_at_start"] <= s["assignments"]["assigned_total"]
    # world side: all open PRs agree between courts, backlog and turns
    g = s["windows"]["global"]
    g_open = sum(g["courts"]["now"].values())
    assert s["backlog"]["open"] == g_open == s["turns"]["all_open"]["total"]
    assert g["open_at_start"] == s["backlog"]["open_at_global_start"] == sum(
        g["courts"]["series"][0][k] for k in g["courts"]["now"])
    assert s["backlog"]["delta_since_global_start"] == g_open - g["open_at_start"]


def _shape(x):
    """Key structure only: dicts by key, lists by their first element, scalars ignored."""
    if isinstance(x, dict):
        return {k: _shape(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_shape(x[0])] if x and isinstance(x[0], (dict, list)) else []
    return None


def _diff(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        out = [path + "/" + k for k in sorted(set(a) ^ set(b))]
        for k in set(a) & set(b):
            out += _diff(a[k], b[k], path + "/" + k)
        return out
    if isinstance(a, list) and isinstance(b, list) and a and b:
        return _diff(a[0], b[0], path + "[0]")
    return []


def test_fixture_has_the_generated_shape():
    # The hand-written fixture and the generator describe the same state.json shape.
    assert _diff(_shape(_fixture()), _shape(build_demo_state("during", victories=True, levels_series=True))) == []


def test_fixture_is_small_and_generator_deterministic():
    # Long series live in the generator (fixed seeds), not in a checked-in file.
    assert len(FIXTURE.read_text().splitlines()) < 300
    for phase in sorted(NOW):
        a = build_demo_state(phase, victories=True, levels_series=True)
        assert a == build_demo_state(phase, victories=True, levels_series=True)
    g = build_demo_state("during", levels_series=True)["windows"]["global"]
    assert len(g["courts"]["series"]) > 400 and len(g["levels"]["series"]) > 50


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
