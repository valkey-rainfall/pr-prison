"""Room screen page (pr_prison/web/index.html) and its demo state."""

import json
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path

import pytest

from pr_prison.server import BIND_HOST, start_server
from pr_prison.levels import threshold
from pr_prison.web.demo import GLOBAL_LEVELS, NOW, ROOM_LEVELS, build_demo_state

WEB = Path(__file__).resolve().parent.parent / "pr_prison" / "web"
PAGE = (WEB / "index.html").read_text()
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "demo_state.json"


def _fixture():
    return json.loads(FIXTURE.read_text())


# The small hand-written fixture, and the generated demo state in every phase.
STATES = [pytest.param(_fixture, "during", id="fixture")] + [
    pytest.param(lambda p=p: build_demo_state(p, victories=True), p, id="generated-" + p)
    for p in sorted(NOW)]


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
    ("c-rev", "panel"), ("c-merge", "panel"), ("c-auth", "panel"), ("c-tsc", "panel"), ("c-aban", "panel"),
    ("c-draft", "panel"),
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
    assert [r[0] for r in rows] == ["merge_ready", "reviewer", "author", "tsc", "possibly_abandoned", "draft"]
    assert [r[2] for r in rows] == ["true", "true", "false", "false", "false", "false"]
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


def test_page_has_words_for_every_feed_kind():
    # Every outcome kind in the collector's schema doc (by_kind) and "nudged" has a word on the page.
    schema = (Path(__file__).resolve().parent.parent / "docs" / "state-schema.md").read_text()
    block = re.search(r"by_kind\s+\{([^}]*)\}", schema).group(1)
    kinds = set(re.findall(r"[a-z_]+", block)) | {"nudged"}
    words = dict(re.findall(r"^\s+(\w+): \"([^\"]+)\"", re.search(r"var KIND = \{(.*?)\};", PAGE, re.S).group(1), re.M))
    assert kinds <= set(words), kinds - set(words)
    for kind in ("merged_after_review", "review_given", "comment_given", "closed_with_reason",
                 "blocked_with_reason", "sent_to_tsc"):
        assert set(build_demo_state("during")["windows"]["room"]["by_kind"]) >= {kind}
    assert "decision_recorded" not in words and "decision_recorded" not in kinds
    assert words["blocked_with_reason"] == "blocked with a reason"
    assert words["sent_to_tsc"] == "sent to TSC with a reason"


@pytest.mark.parametrize("phase", sorted(NOW))
def test_demo_state_shape(phase):
    s = build_demo_state(phase, victories=True)
    assert s["schema_version"] == 4 and s["demo"] is True and s["data_as_of"]
    for w in ("room", "global"):
        lv = s["windows"][w]["levels"]
        assert {"level", "points", "prev_threshold", "next_threshold", "points_in_level", "level_size",
                "reached", "series"} <= set(lv)
        assert "thresholds" not in lv and "previous_threshold" not in lv
        assert all(set(r) == {"level", "at", "threshold"} for r in lv["reached"])
        assert set(s["windows"][w]["courts"]["now"]) == {"reviewer", "author", "tsc", "merge_ready", "draft", "possibly_abandoned"}
    assert [v["id"] for v in s["victories"]] == ["room_clear", "inbox_zero", "year_old_cleared"]
    assert [v["window"] for v in s["victories"]] == ["room", "global", "global"]
    assert all(v["reached_at"] is None for v in build_demo_state(phase)["victories"])
    text = json.dumps(s)
    for key in ('"login"', '"author_login"', '"reviewer_login"', '"attendee"', '"name"'):
        assert key not in text
    assert s["windows"]["room"]["status"] == phase


@pytest.mark.parametrize("phase", ["during", "after"])
def test_demo_levels_series(phase):
    s = build_demo_state(phase)
    for w, spec in (("room", ROOM_LEVELS), ("global", GLOBAL_LEVELS)):
        win, lv = s["windows"][w], s["windows"][w]["levels"]
        series = lv["series"]
        assert all(set(p) == {"t", "points"} for p in series)
        times = [p["t"] for p in series]
        assert times == sorted(times) and times[0] == win["start"]
        pts = [p["points"] for p in series]
        assert pts == sorted(pts) and pts[-1] == lv["points"]
        # every level-up is a measured sample at its threshold
        for r in lv["reached"]:
            assert {"t": r["at"], "points": round(threshold(r["level"], *spec), 4)} in series
        assert lv["prev_threshold"] == round(threshold(lv["level"], *spec), 4)
        assert lv["next_threshold"] == round(threshold(lv["level"] + 1, *spec), 4)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_feed_points_text(tmp_path):
    # The outcomes feed shows what each event earned in the shown window. Run the page's own functions.
    js = _script()
    one_line = [re.search(r"^function %s\(.*$" % name, js, re.M).group(0) for name in ("num", "trimNum", "bountyTag")]
    fns = "\n".join(one_line + [re.search(r"^function eventPoints\(.*?\n\}", js, re.S | re.M).group(0)])
    sc = lambda p, r, w=1.0: {"points": p, "round": r, "weight": w}
    cases = [
        ({"kind": "review_given", "score": {"room": sc(1.5, 1, 1.5)}}, "room", "+1.5 (size x1.5)"),
        ({"kind": "review_given", "score": {"room": sc(1.0, 1)}}, "room", "+1.0"),
        ({"kind": "comment_given", "score": {"room": sc(0.5, 2)}}, "room", "+0.5 (round 2)"),
        ({"kind": "closed_with_reason", "score": {"global": sc(0.25, 3)}}, "global", "+0.25 (round 3)"),
        ({"kind": "blocked_with_reason", "score": {"room": sc(0.0, None)}}, "room", ""),
        ({"kind": "sent_to_tsc", "score": {"room": sc(0.0, None)}}, "room", ""),
        ({"kind": "review_given", "score": {"room": sc(0.0, None)}}, "room", "+0 (same round)"),
        ({"kind": "nudged", "score": {"room": sc(0.0, None)}}, "room", ""),
        # falls back to breakdown when the shown window has no score, and to nothing without data
        ({"kind": "review_given", "score": {}, "breakdown": dict(sc(1.0, 1), window="global")}, "room", "+1.0"),
        ({"kind": "review_given"}, "room", ""),
        # schema 4: the bounty locked into the round, shown when it is not 1.0
        ({"kind": "review_given", "score": {"room": dict(sc(2.4, 1), base=1.0, bounty=2.4)}}, "room",
         "+2.4 (bounty x2.4)"),
        ({"kind": "review_given", "score": {"room": dict(sc(3.6, 1, 1.5), base=1.5, bounty=2.4)}}, "room",
         "+3.6 (bounty x2.4, size x1.5)"),
        ({"kind": "review_given", "score": {"room": dict(sc(1.0, 1), base=1.0, bounty=1.0)}}, "room", "+1.0"),
        # round 2 and later still say so, after the bounty, so an ellipsis cuts the round first
        ({"kind": "review_given", "score": {"room": dict(sc(2.4, 2), base=1.0, bounty=2.4)}}, "room",
         "+2.4 (bounty x2.4, round 2)"),
    ]
    script = tmp_path / "pts.js"
    script.write_text(fns + "\nvar cases = " + json.dumps([[c[0], c[1]] for c in cases]) + ";\n"
                      "console.log(JSON.stringify(cases.map(function (c) { return eventPoints(c[0], c[1]); })));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    assert json.loads(out.stdout) == [c[2] for c in cases]
    assert 'nudged: "nudged, not counted"' in PAGE


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_points_word_is_singular_only_for_one(tmp_path):
    # "1 point", never "1 points"; every "N points" text goes through pointsWord.
    fn = re.search(r"^function pointsWord\(.*$", _script(), re.M).group(0)
    script = tmp_path / "pw.js"
    script.write_text(fn + "\nconsole.log(JSON.stringify([1, 0, 2, 0.5, 1.5, null].map(pointsWord)));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    assert json.loads(out.stdout) == ["point", "points", "points", "points", "points", "points"]
    assert '" points"' not in PAGE and '" point"' not in PAGE


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_fit_cards_keeps_rereview_rows_first(tmp_path):
    # Owner decision: in the re-review / shared pool card, re-reviews come
    # first. The pool goes down to its data-keep floor of 2, then re-review
    # down to 3; any room above the floors goes to re-review first. A short
    # re-review list leaves its room to the pool. Below the floors each list
    # goes down to 1 row, the pool first; then the loop stops (the card's
    # overflow is hidden, so nothing spills).
    fn = re.search(r"^function fitCards\(\) \{.*?\n\}", _script(), re.S | re.M).group(0)
    assert 'id="rereview" data-keep="3"' in PAGE
    assert 'id="pool" data-keep="2"' in PAGE
    fake = """
function list(n, keep) {
  var ul = {children: [], dataset: {keep: String(keep)},
    removeChild: function (c) { this.children.splice(this.children.indexOf(c), 1); }};
  for (var i = 0; i < n; i++) ul.children.push({classList: {contains: function () { return false; }}});
  Object.defineProperty(ul, "lastElementChild", {get: function () { return this.children[this.children.length - 1]; }});
  return ul;
}
function run(nrr, rows) {
  var rr = list(nrr, 3), pool = list(5, 2);
  var card = {clientHeight: rows * 10, querySelector: function () { return null; },
    querySelectorAll: function () { return [rr, pool]; }};
  Object.defineProperty(card, "scrollHeight", {get: function () { return (rr.children.length + pool.children.length) * 10; }});   // rows of 10px
  global.document = {querySelectorAll: function () { return [card]; }};
  fitCards();
  return [rr.children.length, pool.children.length];
}
console.log(JSON.stringify([10, 8, 7, 6, 5, 4, 3, 2, 1].map(function (r) { return run(5, r); })
  .concat([run(2, 5), run(1, 5), run(0, 5)])));
"""
    script = tmp_path / "fit.js"
    script.write_text(fn + "\n" + fake)
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    assert json.loads(out.stdout) == [[5, 5], [5, 3], [5, 2], [4, 2], [3, 2], [3, 1], [2, 1], [1, 1], [1, 1],
                                      [2, 3], [1, 4], [0, 5]]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_big_subtitle_drops_an_unknown_start_count(tmp_path):
    # A collector started mid-week has no court sample near the week start:
    # the subtitle then ends after the total instead of reading ", - waiting".
    fn = re.search(r"^function bigSubText\(.*?\n\}", _script(), re.S | re.M).group(0)
    cases = [[517, "open", 322, "at the start of the week"],
             [517, "open", None, "at the start of the week"],
             [118, "assigned", 0, "at 11:00"]]
    script = tmp_path / "sub.js"
    script.write_text(fn + "\nconsole.log(JSON.stringify(" + json.dumps(cases)
                      + ".map(function (c) { return bigSubText.apply(null, c); })));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    assert json.loads(out.stdout) == ["of 517 open, 322 waiting at the start of the week",
                                      "of 517 open",
                                      "of 118 assigned, 0 waiting at 11:00"]
    assert '", " + show(atStart)' not in PAGE
    # The count is known only from a court sample within 30 min of the window
    # start; the "N at start" in the bottom card uses the same rule.
    js = _script()
    fns = "\n".join([re.search(r"^function %s\(.*$" % n, js, re.M).group(0) for n in ("t", "num")]
                    + [re.search(r"^function reviewerAtStart\(.*?\n\}", js, re.S | re.M).group(0)])
    w = {"start": "2026-12-07T08:00:00Z"}
    cases = [[[{"t": "2026-12-07T08:10:00Z", "reviewer": 322}], w],
             [[{"t": "2026-11-30T23:08:00Z", "reviewer": 244}], {"start": "2026-11-25T23:08:00Z"}],
             [[], w], [None, w]]
    script = tmp_path / "start.js"
    script.write_text(fns + "\nconsole.log(JSON.stringify(" + json.dumps(cases)
                      + ".map(function (c) { return reviewerAtStart(c[0], c[1]); })));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    assert json.loads(out.stdout) == [322, None, None, None]
    # definition, big subtitle, bottom card, final banner
    assert js.count("reviewerAtStart(") == 4 and "gs.reviewer" not in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_room_band_label_stays_inside_the_plot(tmp_path):
    # The world chart's room-band label was cut at the right edge when the room
    # was near the end of the week. It goes right of the band, else left of it
    # (not over the chart title), else it ends at the plot's right edge.
    fn = re.search(r"^function bandLabelAt\(.*?\n\}", _script(), re.S | re.M).group(0)
    # [bx0, bx1, width, left, right, gap]
    cases = [[300, 320, 200, 150, 1000, 5],   # room fits on the right
             [700, 720, 400, 150, 1000, 5],   # cut on the right, fits on the left
             [550, 570, 600, 150, 1000, 5],   # fits on neither side
             [60, 80, 300, 150, 1000, 5],     # band at the far left: right of the title, not over it
             [40, 140, 300, 150, 1000, 5]]    # band crosses the title end
    script = tmp_path / "band.js"
    script.write_text(fn + "\nconsole.log(JSON.stringify(" + json.dumps(cases)
                      + ".map(function (c) { return bandLabelAt.apply(null, c); })));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    got = json.loads(out.stdout)
    assert got == [{"x": 325, "anchor": "start"}, {"x": 695, "anchor": "end"}, {"x": 1000, "anchor": "end"},
                   {"x": 155, "anchor": "start"}, {"x": 155, "anchor": "start"}]
    for (bx0, bx1, width, left, right, gap), at in zip(cases, got):   # always inside [left, right]
        x0 = at["x"] if at["anchor"] == "start" else at["x"] - width
        assert x0 + width <= right and (x0 >= left or at["x"] == right)
        assert at["anchor"] == "end" or x0 >= left   # a start-anchored label never covers the title


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_room_band_only_when_it_overlaps_the_week(tmp_path):
    # A rehearsal room outside the week was clamped to the chart edge and its
    # label covered the chart title. The band is drawn only on overlap.
    js = _script()
    fns = "\n".join([re.search(r"^function t\(.*$", js, re.M).group(0),
                     re.search(r"^function bandInWindow\(.*?\n\}", js, re.S | re.M).group(0)])
    week = ["2026-12-07T08:00:00Z", "2026-12-14T08:00:00Z"]
    rooms = [["2026-12-11T19:00:00Z", "2026-12-11T23:00:00Z"],   # inside
             ["2026-12-02T11:00:00Z", "2026-12-02T15:00:00Z"],   # before the week
             ["2026-12-14T09:00:00Z", "2026-12-14T13:00:00Z"],   # after the week
             ["2026-12-07T06:00:00Z", "2026-12-07T10:00:00Z"],   # crosses the start
             [None, "2026-12-11T23:00:00Z"]]
    script = tmp_path / "band.js"
    script.write_text(fns + "\nvar s = Date.parse(%s), e = Date.parse(%s);\n" % (json.dumps(week[0]), json.dumps(week[1]))
                      + "console.log(JSON.stringify(" + json.dumps(rooms)
                      + ".map(function (r) { return bandInWindow({start: r[0], end: r[1]}, s, e); })));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    assert json.loads(out.stdout) == [True, False, False, True, False]
    assert "vm.band && bandInWindow(vm.band, start, end)" in js


def test_page_reads_only_schema_3_or_4():
    # The collector writes schema 4 (schema 3 plus optional keys, so a schema 3
    # state still renders); the page keeps no schema 2 or pre-2ea6dfd fallback.
    js = _script()
    assert "s.schema_version !== 3 && s.schema_version !== 4" in js and "unexpected state.json" in js
    for gone in ("previous_threshold", "geometricThresholds", "recordPoints", "prp-pts-",
                 "feedback_given", "thread_reply", "page samples only"):
        assert gone not in PAGE, gone


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_ci_strip_words_fit_their_box(tmp_path):
    # A strip box holds about 4 characters; a long conclusion such as "cancelled"
    # used to overlap its neighbours on real data.
    fn = re.search(r"^function runWord\(r\) \{.*?\n\}", _script(), re.S | re.M).group(0)
    runs = [{"status": "in_progress", "conclusion": None}] + [
        {"status": "completed", "conclusion": c}
        for c in ("success", "failure", "timed_out", "cancelled", "skipped", "neutral", "action_required", None)]
    script = tmp_path / "ci.js"
    script.write_text(fn + "\nconsole.log(JSON.stringify(" + json.dumps(runs) + ".map(runWord)));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    words = json.loads(out.stdout)
    assert [w[1] for w in words] == ["running", "pass", "FAIL", "FAIL", "skip", "skip", "skip", "skip", "skip"]
    assert all(len(w[1]) <= 4 for w in words[1:])   # "running" sits in the double-width box
    assert words[4][2] == "cancelled"                # the long word stays for the latest-run line
    assert "text-overflow:clip" in PAGE
    # the demo covers it, so the screenshots show cancelled and skipped runs
    conclusions = {r["conclusion"] for r in build_demo_state("during")["ci"]["runs"]}
    assert {"cancelled", "skipped"} <= conclusions


def test_main_panel_charts_left_legend_right():
    # Wide screen: the title line on top, both charts in the left column, the
    # court legend as one column on the right. The subtitle (with the total)
    # sits on the title line. A narrow or portrait screen stacks them again.
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    main = re.search(r"\n\.main\{([^}]*)\}", css).group(1)
    assert "grid-template-columns:minmax(0,1fr) auto" in main
    assert 'grid-template-areas:"top top" "cc leg" "ch leg" "bc leg"' in main
    for sel, area in (("#clegend", "leg"), ("#cchart", "cc"), ("#chead", "ch"), ("#chart", "bc")):
        assert re.search(r"\.main > %s\{grid-area:%s[;}]" % (sel, area), css), sel
    leg = re.search(r"\.main > #clegend\{([^}]*)\}", css).group(1)
    assert "flex-direction:column" in leg and "width:max-content" in leg and re.search(r"max-width:[0-9.]+rem", leg)
    stack = re.search(r"@media \(max-width:1000px\), \(orientation:portrait\)\{(.*?)\n\}", css, re.S).group(1)
    assert 'grid-template-areas:"top" "leg" "cc" "ch" "bc"' in stack
    assert re.search(r"\.main > #clegend\{flex-direction:row;flex-wrap:wrap;width:auto", stack)
    line = re.search(r'<div class="bigline">(.*?)</div>', PAGE, re.S).group(1)
    assert all('id="%s"' % i in line for i in ("big", "biglabel", "bigsub"))
    assert PAGE.count('id="bigsub"') == 1 and 'totalWord: "open"' in PAGE


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_axis_labels_do_not_touch_on_a_narrow_chart(tmp_path):
    # In the left column a chart can be narrow (1280x720): a day label that
    # would touch the one before it is left out; the kept ones stay in order.
    s = _fixture()
    g = s["windows"]["global"]
    days = pt_midnight_days(g["start"], g["end"])
    harness = tmp_path / "narrow_harness.js"
    text = HARNESS.read_text()
    assert "this.clientWidth = 1200;" in text
    harness.write_text(text.replace("this.clientWidth = 1200;", "this.clientWidth = 330;"))
    page_js, state_json = tmp_path / "page.js", tmp_path / "state.json"
    page_js.write_text(_script())
    state_json.write_text(json.dumps(s))
    out = subprocess.run(["node", str(harness), str(page_js), str(state_json), "now=2026-12-11T21:05:00Z&view=world"],
                         capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert out.returncode == 0, out.stderr
    shown = [x for x in json.loads(out.stdout)["xLabels"] if re.match(r"^\d+ [A-Z][a-z]{2}$", x)]
    assert shown and len(shown) < len(days)
    assert shown == [d for d in days if d in shown] and shown[0] == days[0]


def test_header_stays_on_one_line():
    # The stale mark must not push the clock and the view links to a second row on a TV.
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    wide = css.split("@media (max-width:1000px)")[0]
    assert re.search(r"\.hdr\{[^}]*flex-wrap:nowrap", wide)
    assert re.search(r"\.hdr \.win\{[^}]*flex-shrink:1[^}]*text-overflow:ellipsis", wide)
    # The window label, the stale mark and the rules note share .hmid. The room
    # view stays one line (the label shrinks). The world view (long week label)
    # always has a fixed two-line header: label on top, marks under it, so
    # nothing below moves when a mark appears or goes away (review of PR #8).
    assert re.search(r"\.hdr \.hmid\{[^}]*flex-shrink:1", wide)
    mid = re.search(r'<span class="hmid">(.*?)\n    </span>', PAGE, re.S).group(1)
    marks = re.search(r'<span class="marks" id="marks">(.*?)\n      </span>', mid, re.S).group(1)
    assert 'id="win"' in mid and all('id="%s"' % i in marks for i in ("stale", "rulesnote"))
    assert re.search(r'html\[data-view="world"\] \.hdr\{height:[0-9.]+rem\}', wide)
    assert re.search(r'html\[data-view="world"\] \.hdr \.hmid\{[^}]*flex-direction:column', wide)
    assert re.search(r'html\[data-view="world"\] \.hdr \.marks\{min-height:', wide)
    # With no mark the label is centred with the title; the header height stays fixed.
    assert re.search(r'html\[data-view="world"\] \.hdr \.marks\.empty\{display:none\}', wide)
    assert re.search(r'html\[data-view="world"\] \.hdr \.marks \.rulesnote\{[^}]*flex-shrink:1', wide)
    assert not re.search(r"\.stale\{[^}]*flex-shrink:1", css)   # STALE is never cut
    narrow = css.split("@media (max-width:1000px)")[1]
    assert re.search(r'html\[data-view="world"\] \.hdr\{height:auto\}', narrow)
    assert 'document.documentElement.setAttribute("data-view", view)' in _script()
    # A feed row's points text gets an ellipsis instead of pushing the time to a third line.
    assert re.search(r"\.two \.pts\{[^}]*flex:1 1 0[^}]*max-width:max-content[^}]*text-overflow:ellipsis", wide)
    js = _script()
    stale = re.findall(r'msg = "(STALE[^"]*)"', js)
    assert stale and all(len(m) <= 20 for m in stale), stale


def test_ci_state_line_stays_on_one_line():
    # A wrapped CI state line made fitCards drop the "Most recent failure" block
    # in plain but not in prison (review of PR #21, finding 2).
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    assert re.search(r"\.ci-state\{[^}]*flex-wrap:nowrap[^}]*white-space:nowrap", css)
    assert re.search(r"\.ci-state a\{[^}]*min-width:0[^}]*text-overflow:ellipsis", css)
    link = re.search(r'<div class="ci-state"><span id="cistate"></span>\s*<a ([^>]*)>([^<]*)</a></div>', PAGE)
    assert link, "the flaky-test link sits on the CI state line"
    assert 'href="https://rainsupreme.github.io/valkey-daily-dashboard/#heatmap"' in link.group(1)
    assert len(link.group(2)) <= 15, link.group(2)


@pytest.mark.parametrize("make, phase", STATES)
def test_demo_points_per_repo_and_feed(make, phase):
    s = make()
    for name in ("room", "global"):
        w = s["windows"][name]
        repos = [r["repo"] for r in w["by_repo"]]
        assert repos[0] == s["primary_repo"] and set(repos) == set(s["backlog"]["open_by_repo"])
        assert sum(r["points"] for r in w["by_repo"]) == pytest.approx(w["levels"]["points"])
        for r in w["levels"]["reached"]:   # schema 3 again carries the threshold of each level
            assert r["threshold"] <= w["levels"]["points"]
    for sec in s["secondary"]:
        assert s["backlog"]["open_by_repo"][sec["repo"]] == sec["open_now"]
    for e in s["feed"]:
        assert e["repo"] in s["backlog"]["open_by_repo"]
        assert set(e["score"]) == set(e["windows"])
        assert e["breakdown"]["window"] in e["windows"] and e["points"] == e["breakdown"]["points"]
        assert e["assigned"] is False or e["repo"] == s["primary_repo"]
        if e["kind"] == "nudged":
            assert all(v["points"] == 0 for v in e["score"].values())


def _script():
    return re.search(r"<script>(.*)</script>", PAGE, re.S).group(1)


HARNESS = Path(__file__).resolve().parent / "page_harness.js"


def render(tmp_path, state, query, store=None, keys=None, audio=None, state2=None, session=None, clock=None, clock2=None, motion=False):
    """Run the page's own script in node (stub DOM) on one state; return what it showed.
    store: localStorage at load; keys: keys pressed after the first render, [{key, tag}];
    audio: None (no AudioContext), "run" or "blocked" (a stub AudioContext)."""
    import os
    page_js, state_json = tmp_path / "page.js", tmp_path / "state.json"
    page_js.write_text(_script())
    state_json.write_text(json.dumps(state))
    env = dict(os.environ, PAGE_STORE=json.dumps(store or {}), PAGE_KEYS=json.dumps(keys or []))
    for k in ("PAGE_AUDIO", "PAGE_STATE2", "PAGE_SESSION", "PAGE_CLOCK", "PAGE_CLOCK2", "PAGE_MOTION"):
        env.pop(k, None)
    if motion:   # turn reduced motion off in the harness
        env["PAGE_MOTION"] = "1"
    if clock2 is not None:   # and on to this time after the state2 poll
        env["PAGE_CLOCK2"] = str(clock2)
    if clock is not None:   # run timers on a fake clock up to this many ms
        env["PAGE_CLOCK"] = str(clock)
    if audio:
        env["PAGE_AUDIO"] = audio
    if state2 is not None:   # the next poll returns this state (after the keys)
        second = tmp_path / "state2.json"
        second.write_text(json.dumps(state2))
        env["PAGE_STATE2"] = str(second)
    if session:
        env["PAGE_SESSION"] = json.dumps(session)
    out = subprocess.run(["node", str(HARNESS), str(page_js), str(state_json), query],
                         capture_output=True, text=True, timeout=60, cwd=tmp_path, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def collector_state(tmp_path, assignments=True, room_scope=None):
    """A state.json built by the collector's own code path: the poller test harness
    (fake GitHub, real Collector.poll and metrics), so page and collector cannot drift apart."""
    import test_poller as tp
    clock = tp.Clock(tp.m(60))
    gql, _, collector = tp.make(tmp_path, clock, tp.ASSIGN if assignments else None,
                                extra={"room_scope": room_scope} if room_scope else None)
    tp.seed(gql)
    return collector.poll(force_full=True), tp.iso(tp.m(60))


def pt_midnight_days(start, end):
    """Expected world-axis labels: every midnight Pacific time in [start, end], as '7 Mon'."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Los_Angeles")
    a = datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(tz)
    b = datetime.fromisoformat(end.replace("Z", "+00:00")).astimezone(tz)
    d = a.replace(hour=0, minute=0, second=0, microsecond=0)
    if d < a:
        d += timedelta(days=1)
    out = []
    while d <= b:
        out.append(str(d.day) + d.strftime(" %a"))
        d = (d + timedelta(days=1, hours=2)).replace(hour=0)   # next midnight, DST-proof
    return out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_renders_a_state_built_by_the_collector(tmp_path):
    state, now = collector_state(tmp_path)
    assert state["schema_version"] == 4
    room = render(tmp_path, state, "now=" + now)
    assert room["pageError"] is None and room["loadError"] is None and room["fetched"] == ["state.json"]
    courts = state["windows"]["room"]["courts"]["now"]
    assert room["big"] == str(courts["reviewer"]) and not room["bigNote"]
    # room_scope all (default): the room view counts every open PR, like the world view
    assert courts == state["windows"]["global"]["courts"]["now"]
    assert room["biglabel"] == "Open PRs waiting on a reviewer"
    assert re.match(r"of %d open(,|$)" % sum(courts.values()), room["bigsub"])
    assert room["courtsTitle"] == "Whose turn, all open PRs"
    # the assigned PRs stay as one waiting line; no clear-next-step share or
    # target on the page (the owner tracks that milestone privately)
    a = state["turns"]["assigned_open"]
    assert "clear next step" not in room["facts"] and "35%" not in room["facts"] and "target" not in room["facts"]
    assert "TSC decision" not in room["facts"]
    assert "%dof %d assigned open PRs still waiting on a reviewer" % (a["by_turn"]["reviewer"], a["total"]) in room["facts"]
    assert room["lvl"] == "Level %d" % (state["windows"]["room"]["levels"]["level"] + 1)
    for label in ("ready to merge", "reviewer", "author", "TSC", "possibly abandoned", "draft"):
        assert label in room["legend"]
    room_events = [e for e in state["feed"] if "room" in e["windows"]]
    assert room_events and len(room["feed"]) == len(room_events)
    for row, e in zip(room["feed"], room_events):
        assert row.startswith("#%d" % e["number"])
        if e["kind"] == "nudged":
            assert "not counted" in row
        elif e["kind"] in ("blocked_with_reason", "sent_to_tsc"):
            assert "+" not in row   # counted as a clear next step, never points
        else:
            assert "+" in row
    assert len(room["cistrip"]) == min(10, len(state["ci"]["runs"]))
    assert room["stale"] is None and room["clock"].endswith("left")
    assert room["courtsSvg"] > 0 and room["burnSvg"] > 0

    world = render(tmp_path, state, "now=" + now + "&view=world")
    assert world["pageError"] is None
    assert world["big"] == str(state["windows"]["global"]["courts"]["now"]["reviewer"])
    days = [x for x in world["xLabels"] if re.match(r"^\d+ [A-Z][a-z]{2}$", x)]
    g = state["windows"]["global"]
    assert days and days == pt_midnight_days(g["start"], g["end"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_possibly_abandoned_court_counts_in_the_totals(tmp_path):
    # Schema 4 court possibly_abandoned: its own layer and legend entry, and part
    # of the total, so the world total matches the open PR count.
    s = _fixture()
    world = render(tmp_path, s, "now=2026-12-11T21:05:00Z&view=world")
    assert world["pageError"] is None
    g_now = s["windows"]["global"]["courts"]["now"]
    assert g_now["possibly_abandoned"] == 17
    assert sum(g_now.values()) == s["backlog"]["open"] == s["turns"]["all_open"]["total"]
    assert re.match(r"of %d open(,|$)" % s["backlog"]["open"], world["bigsub"])
    assert "possibly abandoned17" in world["legend"]
    room = render(tmp_path, s, "now=2026-12-11T21:05:00Z")
    assert "possibly abandoned1" in room["legend"]
    # the same on a state the collector itself built
    state, now = collector_state(tmp_path)
    w = render(tmp_path, state, "now=" + now + "&view=world")
    total = sum(state["windows"]["global"]["courts"]["now"].values())
    assert "possibly abandoned" in w["legend"] and re.match(r"of %d open(,|$)" % total, w["bigsub"])
    assert total == state["backlog"]["open"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_pool_shows_bounty_tags_sorted(tmp_path):
    s = _fixture()
    room = render(tmp_path, s, "now=2026-12-11T21:05:00Z")
    assert room["pageError"] is None
    # pool PRs with a bounty first, highest multiplier first; the rest keep their order
    assert room["bountyTags"] == ["x2.4", "x1.8", None]
    assert [r.split()[0] for r in room["pool"]] == ["#4932x2.4Cluster", "#4810x1.8Add", "#4871Expose"]
    assert room["bountyNote"] == "Bounty: hard PRs that have waited long"
    text = " ".join(room["pool"])
    assert "x1.7" not in text          # a secondary-repo bounty is not a pool PR
    for b in s["bounties"]:            # bounties carry no names, and the page shows none
        assert set(b) == {"number", "repo", "title", "multiplier"}
    s["bounties"] = []
    plain = render(tmp_path, s, "now=2026-12-11T21:05:00Z")
    assert plain["bountyTags"] == [None, None, None] and plain["bountyNote"] is None


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_rules_note_in_the_header(tmp_path):
    s = _fixture()   # rule version 2 took effect at 21:01 UTC = 13:01 PT
    soon = render(tmp_path, s, "now=2026-12-11T21:05:00Z")
    assert soon["rulesNote"] == "Rules updated 13:01" and not soon["rulesWarn"]
    late = render(tmp_path, s, "now=2026-12-11T21:12:00Z")   # 11 minutes later: gone
    assert late["rulesNote"] is None
    s["rules"]["file_error"] = "rules.yaml line 3: unknown key bounty.k2"
    err = render(tmp_path, s, "now=2026-12-11T21:12:00Z")
    assert err["rulesNote"] == "Rules file error, using previous rules" and err["rulesWarn"]
    assert "bounty.k2" not in json.dumps(err)   # no error text on the public screen
    s["rules"]["file_error"] = None
    s["rules_changed_at"] = None
    none = render(tmp_path, s, "now=2026-12-11T21:05:00Z")
    assert none["rulesNote"] is None


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_feed_shows_bounty_and_template_nudges(tmp_path):
    s = _fixture()
    room = render(tmp_path, s, "now=2026-12-11T21:05:00Z")
    assert room["feed"][0].startswith("#5650review given+2.4 (bounty x2.4)")
    assert any("nudged, not counted" in r for r in room["feed"])
    # a template nudge says so when the event marks it
    nudge = next(e for e in s["feed"] if e["kind"] == "nudged")
    nudge["template"] = True
    marked = render(tmp_path, s, "now=2026-12-11T21:05:00Z")
    assert any("nudged (template), not counted" in r for r in marked["feed"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_room_without_assignments_shows_no_big_zero(tmp_path):
    # room_scope assigned: without assignments the room numbers mean nothing yet
    state, now = collector_state(tmp_path, assignments=False, room_scope="assigned")
    assert state["assignments"]["loaded"] is False
    room = render(tmp_path, state, "now=" + now)
    assert room["pageError"] is None
    assert room["big"] == "No assignments loaded yet" and room["bigNote"] and room["biglabelHidden"]
    assert "clear next step" not in room["facts"] and "35%" not in room["facts"]
    assert "of 0 assigned" not in room["facts"] + room["bigsub"]
    # room_scope all: the big number counts every open PR, assignments or not
    (tmp_path / "all").mkdir()
    state, now = collector_state(tmp_path / "all", assignments=False)
    room = render(tmp_path, state, "now=" + now)
    assert room["big"] == str(state["windows"]["room"]["courts"]["now"]["reviewer"]) and not room["bigNote"]
    assert room["biglabel"] == "Open PRs waiting on a reviewer"
    assert "clear next step" not in room["facts"] and "still waiting" not in room["facts"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_room_scope_assigned_page_counts_assigned_prs(tmp_path):
    state, now = collector_state(tmp_path, room_scope="assigned")
    courts = state["windows"]["room"]["courts"]["now"]
    assert state["windows"]["room"]["courts"]["scope_id"] == "assigned"
    room = render(tmp_path, state, "now=" + now)
    assert room["pageError"] is None
    assert room["big"] == str(courts["reviewer"])
    assert room["biglabel"] == "Assigned PRs waiting on a reviewer"
    assert room["bigsub"].startswith("of %d assigned" % state["windows"]["room"]["assigned_open_at_start"])
    assert room["courtsTitle"] == "Whose turn, assigned open PRs"
    assert "still waiting" not in room["facts"]   # the main panel already shows them
    # a state from an older collector (no scope_id) counted the assigned PRs
    del state["windows"]["room"]["courts"]["scope_id"]
    assert render(tmp_path, state, "now=" + now)["biglabel"] == "Assigned PRs waiting on a reviewer"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_world_axis_days_match_the_header(tmp_path):
    # The worldwide week is "Mon Dec 7 to Sun Dec 13"; the axis ticks are Pacific midnights,
    # so its first labeled day is Mon 7 too (the window itself starts Sun Dec 6, 02:00 PT).
    s = _fixture()
    world = render(tmp_path, s, "now=2026-12-11T21:05:00Z&view=world")
    assert world["pageError"] is None
    assert world["win"] == "Worldwide, Mon Dec 7 to Sun Dec 13"
    days = [x for x in world["xLabels"] if re.match(r"^\d+ [A-Z][a-z]{2}$", x)]
    assert days[0] == "7 Mon" and days == pt_midnight_days(s["windows"]["global"]["start"], s["windows"]["global"]["end"])


def test_page_shows_no_tsc_decisions_and_no_target_share():
    # Owner decisions 2026-12-04: TSC decisions are not tracked, and the
    # page shows no clear-next-step share or 35% target anywhere.
    for text in ("35%", "35 %", "target 35", "target 25", "decision_recorded", ".decisions", "decided",
                 "TSC decision", "assigned_with_outcome"):
        assert text not in PAGE, text


def test_assigned_total_has_one_source():
    # "N assigned" in the main panel and the level panel comes from
    # assignedTotal(); no other code reads the two fields it uses. The world
    # view shows no assignments at all.
    js = re.sub(r"^\s*//.*$", "", _script(), flags=re.M)   # whole-line comments may name the fields
    helper = re.search(r"function assignedTotal\(s\) \{.*?\n\}", js, re.S).group(0)
    # hasAssignments() only asks whether assignments.yaml names any PR; it shows no number
    loaded = re.search(r"function hasAssignments\(s\) \{.*?\n\}", js, re.S).group(0)
    rest = js.replace(helper, "").replace(loaded, "")
    for field in ("assigned_open_at_start", "assigned_open_now", "assigned_total"):
        assert field not in rest, field
    assert "assigned_open_at_start" in helper and "assigned_open_now" in helper
    assert "assigned_total" in loaded and "assigned_open" not in loaded
    assert rest.count("assignedTotal(") >= 1   # main panel (the level panel shows no assigned total)


@pytest.mark.parametrize("make, phase", STATES)
def test_demo_assigned_numbers_agree(make, phase):
    s = make()
    room = s["windows"]["room"]
    open_now = s["turns"]["assigned_open"]["total"]
    assert s["assignments"]["assigned_open_now"] == open_now
    if room["courts"]["scope_id"] == "assigned":
        assert sum(room["courts"]["now"].values()) == open_now
    else:   # room_scope all: the room courts are the world courts
        assert room["courts"]["now"] == s["windows"]["global"]["courts"]["now"]
    if phase == "before":
        assert room["assigned_open_at_start"] is None
    else:
        first = room["courts"]["series"][0]
        assert first["t"] == room["start"]
        if room["courts"]["scope_id"] == "assigned":
            # the first sample is taken at the room start: it holds exactly the assigned PRs open then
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
    assert _diff(_shape(_fixture()), _shape(build_demo_state("during", victories=True))) == []


def test_fixture_is_small_and_generator_deterministic():
    # Long series live in the generator (fixed seeds), not in a checked-in file.
    assert len(FIXTURE.read_text().splitlines()) < 300
    for phase in sorted(NOW):
        a = build_demo_state(phase, victories=True)
        assert a == build_demo_state(phase, victories=True)
    g = build_demo_state("during")["windows"]["global"]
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


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("threshold, now, stale", [
    (None, "2026-12-11T21:09:30Z", False),    # room default: 5 minutes (a cold start takes over 3)
    (None, "2026-12-11T21:10:30Z", True),
    (1800, "2026-12-11T21:15:00Z", False),    # public build: 30 minutes
    (1800, "2026-12-11T21:36:00Z", True),
    (300, "2026-12-11T21:09:30Z", False),     # push publishing in the room window: 5 minutes
    (300, "2026-12-11T21:10:30Z", True),
    ("x", "2026-12-11T21:15:00Z", True),      # not a number: the default
])
def test_stale_threshold_comes_from_the_state(tmp_path, threshold, now, stale):
    s = _fixture()   # data_as_of 21:05
    if threshold is not None:
        s["stale_after_s"] = threshold
    page = render(tmp_path, s, "now=" + now)
    assert page["pageError"] is None
    assert (page["stale"] is not None and page["stale"].startswith("STALE: ")) == stale, page["stale"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("now, rules_error, empty", [
    ("2026-12-11T21:06:00Z", None, True),             # fresh data, no note: label centred
    ("2026-12-11T21:20:00Z", None, False),            # STALE shows
    ("2026-12-11T21:06:00Z", "bad yaml", False),      # rules note shows
])
def test_world_marks_row_is_empty_only_without_marks(tmp_path, now, rules_error, empty):
    s = _fixture()   # data_as_of 21:05
    s["rules_changed_at"] = None   # no "Rules updated" note
    s["rules"]["file_error"] = rules_error
    page = render(tmp_path, s, "now=" + now + "&view=world")
    assert page["pageError"] is None
    assert page["marksEmpty"] is empty
    assert (page["stale"] is None and page["rulesNote"] is None) is empty


# ---------- lower-right card ("other"): the other window's facts ----------

def _demo_during():
    return build_demo_state("during", victories=True)   # now 21:05Z Fri Dec 11, in room and week


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_room_card_shows_week_next_steps_not_the_big_number(tmp_path):
    s = _demo_during()
    g = s["windows"]["global"]
    page = render(tmp_path, s, "now=2026-12-11T21:05:00Z&view=room")
    assert page["pageError"] is None
    assert page["otherh"] == "Worldwide, Mon Dec 7 to Sun Dec 13"
    assert page["other"].startswith("Level %d " % (g["levels"]["level"] + 1))
    assert "%d PRs with a clear next step this week" % g["prs_with_outcome"] in page["other"]
    # room_scope all: the big number already is this count, so the card does not repeat it
    assert page["big"] == str(s["windows"]["room"]["courts"]["now"]["reviewer"])
    assert "waiting on a reviewer" not in page["other"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_room_card_keeps_the_world_reviewer_count_with_assigned_scope(tmp_path):
    s = _demo_during()
    s["windows"]["room"]["courts"]["scope_id"] = "assigned"
    g = s["windows"]["global"]
    page = render(tmp_path, s, "now=2026-12-11T21:05:00Z&view=room")
    assert page["pageError"] is None
    assert "%d open PRs waiting on a reviewer" % g["courts"]["now"]["reviewer"] in page["other"]
    assert "clear next step this week" not in page["other"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("scope", ["all", "assigned"])
def test_room_card_before_the_week_says_when_it_starts(tmp_path, scope):
    # a test run on Fri Dec 4: the worldwide week starts Sun Dec 6, 10:00Z
    s = _demo_during()
    s["windows"]["room"]["courts"]["scope_id"] = scope
    page = render(tmp_path, s, "now=2026-12-04T20:00:00Z&view=room")
    assert page["pageError"] is None
    assert page["other"] == "Starts in 38 h 0 min"
    assert "Level" not in page["other"] and "points" not in page["other"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("loaded", [True, False])   # the public site has no assignments file
@pytest.mark.parametrize("now, starts", [
    ("2026-12-11T21:05:00Z", False),   # during the room
    ("2026-12-11T23:20:00Z", False),   # after the room
    ("2026-12-11T18:20:00Z", True),    # before the room
])
def test_world_card_shows_room_facts_and_never_assignments(tmp_path, now, starts, loaded):
    # The world view has no assignments: all PRs are fair game there.
    s = _demo_during()
    s["assignments"]["loaded"] = loaded
    page = render(tmp_path, s, "now=" + now + "&view=world")
    assert page["pageError"] is None
    assert page["otherh"] == "PR Prison room, Fri Dec 11 11:00-15:00 PT"
    assert "assign" not in page["other"].lower() and "loaded yet" not in page["other"]
    if starts:
        assert page["other"] == "Starts in 40 min"
    else:
        room = s["windows"]["room"]
        assert page["other"].startswith("Live now" if now < "2026-12-11T23" else "Finished")
        assert "Level %d " % (room["levels"]["level"] + 1) in page["other"]
        assert "%d PRs with a clear next step in the room" % room["prs_with_outcome"] in page["other"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_world_card_follows_the_active_test_room(tmp_path):
    s = _demo_during()
    test = json.loads(json.dumps(s["windows"]["room"]))
    test.update(start="2026-12-04T19:00:00Z", end="2026-12-05T19:00:00Z", prs_with_outcome=2)
    s["windows"]["test_room"] = test
    s["room_window"] = "test_room"
    page = render(tmp_path, s, "now=2026-12-04T20:00:00Z&view=world")
    assert page["pageError"] is None
    assert page["otherh"] == "PR Prison room, Fri Dec 4 11:00-Sat 11:00 PT"
    assert "test" not in (page["otherh"] + page["other"]).lower()
    assert page["other"].startswith("Live now")
    assert "2 PRs with a clear next step in the room" in page["other"]


# ---------- prison theme (opt-in) ----------

node_only = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
PRISON_LEGEND = ["Release", "Visit", "Back with the author", "Parole board", "Gone quiet", "Booking"]
NOW_DURING = "now=2026-12-11T21:06:00Z"
# card headings in the prison theme: no bracketed plain word
HEADINGS = {
    "Room level": "Room cell block",
    "Worldwide level": "Worldwide cell block",
    "Ready for re-review (author replied)": "Back from the author",
    "Finished your batch? Shared pool": "Finished your batch? Open cells",
    "Recent outcomes": "Release log",
    "Mainline CI on ": "Perimeter check on ",
}


def _skin_words():
    block = re.search(r"var SKIN_WORDS = \{(.*?)\n\};", PAGE, re.S).group(1)
    return dict(re.findall(r'^\s+"([^"]+)": "([^"]+)"', block, re.M))


def test_prison_labels_exist_for_every_court_state():
    words = _skin_words()
    courts = re.findall(r'\["(\w+)", "([^"]+)", "--[\w-]+", (?:true|false)\]', PAGE)
    assert [c[0] for c in courts] == ["merge_ready", "reviewer", "author", "tsc", "possibly_abandoned", "draft"]
    assert [words.get(c[1]) for c in courts] == PRISON_LEGEND
    # every counted outcome kind in the feed has a themed stamp word (nudges stay plain)
    kinds = dict(re.findall(r'^\s+(\w+): "([^"]+)"', re.search(r"var KIND = \{(.*?)\};", PAGE, re.S).group(1), re.M))
    assert {w for k, w in kinds.items() if k != "nudged"} <= set(words), kinds
    skin_rules = PAGE.split("var SKIN_RULES")[1].split("];")[0]
    assert "decision recorded(" not in skin_rules and "TSC decision" not in skin_rules
    # the court states in the collector's state are exactly these
    assert set(build_demo_state("during")["windows"]["room"]["courts"]["now"]) == {c[0] for c in courts}


def test_prison_wording_is_kind_to_people():
    block = re.search(r"// ---------- prison theme.*?var shownView", PAGE, re.S).group(0)
    low = block.lower()
    for bad in ("bail", "gone missing", "inmate", "guard", "solitary", "punish", "shame", "wanted"):
        assert bad not in low, bad
    # the legend words stay short, so the legend keeps to one line
    courts = ("reviewer", "author", "TSC", "possibly abandoned", "draft", "ready to merge")
    for plain, themed in _skin_words().items():
        if plain in courts:
            assert len(themed) <= len("Back with the author"), themed
    # the stamps name only the counted kinds: a merge after review, a close with a reason
    words = _skin_words()
    assert words["merged after review"] == "Released" and words["closed with reason"] == "Dismissed"
    assert "merged" not in words and "closed" not in words


def test_prison_labels_have_no_bracketed_plain_words():
    # The plain page is one key press away, so no themed label explains itself
    # in brackets (legend, feed, headings, titles, rules).
    rules = PAGE.split("var SKIN_RULES")[1].split("];")[0]
    themed = list(_skin_words().values()) + re.findall(r'/, "([^"]*)"', rules)
    assert themed and not [w for w in themed if "(" in w or ")" in w], themed


@node_only
@pytest.mark.parametrize("query, store, prison", [
    ("", None, False),                                   # default: plain
    ("theme=prison", None, True),                        # URL turns it on
    ("theme=prison&view=world", None, True),             # with the world view
    ("theme=plain", {"prp-theme": "prison"}, False),     # URL wins over the stored choice
    ("theme=prison", {"prp-theme": "plain"}, True),
    ("", {"prp-theme": "prison"}, True),                 # stored choice
    ("", {"prp-theme": "junk"}, False),
    ("theme=light", {"prp-theme": "prison"}, True),      # light colours keep the stored labels
    ("theme=prison,light", None, True),
])
def test_prison_theme_param_and_stored_choice(tmp_path, query, store, prison):
    q = "&".join(x for x in (NOW_DURING, query) if x)
    page = render(tmp_path, _fixture(), q, store=store)
    assert page["pageError"] is None
    assert page["prison"] is prison
    assert page["light"] is ("light" in query)
    legend = page["legend"]
    for word in PRISON_LEGEND:
        assert (word in legend) is prison, (word, legend)
    if not prison:
        assert "Cell Block" not in page["allText"] and "Lights out" not in page["allText"]
    assert page["store"] == (store or {})   # loading never writes the choice


@node_only
def test_prison_big_title_is_not_longer_than_the_plain_one(tmp_path):
    # A longer themed title wraps the subtitle to its own line, and then the
    # charts lose height. The plain titles share one slot, so the longest plain
    # one is the limit, in characters x font size: the prison CSS may set a
    # smaller title font (the harness has no layout; checked in headless
    # Chromium at 1920x1080 and 1280x720).
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    plain_fs = float(re.search(r"^\.biglabel\{font-size:([0-9.]+)rem", css, re.M).group(1))
    m = re.search(r"^html\.prison \.biglabel\{font-size:([0-9.]+)rem\}", css, re.M)
    prison_fs = float(m.group(1)) if m else plain_fs
    assert prison_fs >= 1.1   # still a title, not body text
    plain_max = max(len(t) for t in _skin_words() if t.endswith("PRs waiting on a reviewer")) * plain_fs
    for view in ("room", "world"):
        themed = render(tmp_path, _fixture(), NOW_DURING + "&theme=prison&view=" + view)
        plain = render(tmp_path, _fixture(), NOW_DURING + "&view=" + view)
        assert themed["pageError"] is None and themed["prison"]
        assert themed["biglabel"] != plain["biglabel"], view   # the theme did change it
        assert len(themed["biglabel"]) * prison_fs <= plain_max, (view, themed["biglabel"])


def test_prison_ci_state_words_are_not_longer_than_the_plain_ones():
    # A longer themed CI state wraps the state line (state, time and the flaky
    # history link) to two lines, and then the CI card shows one run block
    # instead of two. Checked in headless Chromium at 1920x1080 and 1280x720.
    words = _skin_words()
    for plain in ("PASSING", "FAILING"):
        assert plain in words and len(words[plain]) <= len(plain), (plain, words.get(plain))


@node_only
def test_prison_theme_room_and_world_labels(tmp_path):
    room = render(tmp_path, _fixture(), NOW_DURING + "&theme=prison&view=room")
    plain = render(tmp_path, _fixture(), NOW_DURING + "&view=room")
    assert room["pageError"] is None
    assert room["clock"] == "Lights out in " + plain["clock"][:-len(" left")]
    # level 2: the sign looks forward, to the block being unlocked; the text beside it says the rest
    assert plain["lvl"] == "Level 3" and room["lvl"] == "C" and room["biglabel"] == "Assigned PRs waiting for a visit"
    assert room["pblock"] == "Unlocking Block Clevel 3, 34 points"
    # the bar: where it starts, and the goal at its right end
    assert plain["lfrom"].startswith("Level 3 at ") and room["lfrom"] == "from " + plain["lfrom"][len("Level 3 at "):]
    assert plain["lto"].startswith("Level 4 at ") and room["lto"] == "Block C at " + plain["lto"][len("Level 4 at "):]
    assert room["keys"] == ["key", "key", "next"]
    assert room["ptally"] == "31 next steps on the wall" and room["tallyMarks"] == 31
    assert room["big"] == plain["big"]   # same numbers
    assert room["win"] == plain["win"]   # the date line stays plain, so the header keeps its width
    # release log: each counted kind on a stamp; the nudge stays plain
    assert room["stamps"] == ["stamp k-review_given:Visit", "stamp k-review_given:Visit",
                              "stamp k-merged_after_review:Released", "stamp k-comment_given:Letter",
                              "stamp k-sent_to_tsc:Parole board"][:len(room["stamps"])] and room["stamps"]
    assert any("Released, approval on an older commit" in f for f in room["feed"]), room["feed"]
    # no plain word in brackets after the stamp, and none in the points text
    for old in ("(review)", "(comment)", "(merged", "(with reason)", "(blocked)", "(sent to TSC)", "(approval"):
        assert old not in "".join(room["feed"]), old
    assert [re.sub(r"\D", "", f) for f in room["feed"]] == [re.sub(r"\D", "", f) for f in plain["feed"]]
    world = render(tmp_path, _fixture(), NOW_DURING + "&theme=prison&view=world")
    assert world["pageError"] is None and world["prison"]
    plain_world = render(tmp_path, _fixture(), NOW_DURING + "&view=world")
    assert world["otherh"].startswith("Visiting hours, ")
    # card headings, the legend and the outcome feed carry no bracketed plain word
    # (the harness has no static HTML, so the static headings are checked in the word table)
    words = _skin_words()
    assert {p: words[p] for p in HEADINGS} == HEADINGS
    for text in (room["allText"], world["allText"]):
        assert "Other facilities, " in text and "(repos)" not in text
    assert "Parole board" in world["legend"] and "(TSC)" not in world["legend"]


def _bracketed(page):
    return [t for t in page["labelText"] if "(" in t or ")" in t]


@node_only
@pytest.mark.parametrize("now", [NOW_DURING, "now=2026-12-11T17:30:00Z", "now=2026-12-11T23:30:00Z"])
@pytest.mark.parametrize("view", ["room", "world"])
def test_prison_page_text_has_no_brackets(tmp_path, now, view):
    # The whole rendered prison page, data (data-raw) left out: no bracket at
    # all, so no plain word explains a themed one. The plain page keeps its own.
    s = _fixture()
    next(e for e in s["feed"] if e["kind"] == "nudged")["template"] = True
    q = now + "&view=" + view
    plain, prison = render(tmp_path, s, q), render(tmp_path, s, q + "&theme=prison")
    assert prison["pageError"] is None and prison["prison"]
    assert _bracketed(prison) == [], _bracketed(prison)
    assert _bracketed(plain)   # the check has something to find on the plain page
    assert [re.sub(r"\D", "", f) for f in prison["feed"]] == [re.sub(r"\D", "", f) for f in plain["feed"]]


@node_only
def test_prison_facts_and_points_text(tmp_path):
    s = _fixture()
    next(e for e in s["feed"] if e["kind"] == "nudged")["template"] = True
    plain = render(tmp_path, s, NOW_DURING)
    room = render(tmp_path, s, NOW_DURING + "&theme=prison")
    world = render(tmp_path, s, NOW_DURING + "&theme=prison&view=world")
    plain_world = render(tmp_path, s, NOW_DURING + "&view=world")
    assert "PRs moved before 11:00 (not counted)" in plain["facts"]
    assert "PRs moved before 11:00, not counted" in room["facts"]
    assert "PRs nudged (not counted)" in plain_world["facts"] and "PRs nudged, not counted" in world["facts"]
    assert room["feed"][0].startswith("#5650Visit+2.4 bounty x2.4") and plain["feed"][0].startswith("#5650review given+2.4 (bounty x2.4)")
    assert any("template nudge, not counted" in f for f in room["feed"])
    before = render(tmp_path, s, "now=2026-12-11T17:30:00Z&theme=prison&view=room")
    assert before["clock"] == "Visiting hours start at 11:00, in 1 h 30 min", before["clock"]
    assert world["pblock"] == "Unlocking Block Clevel 3, 131 points"
    # the worldwide card in the room view looks forward too
    assert s["windows"]["global"]["levels"]["next_threshold"] == 142.5
    assert room["other"].startswith("Unlocking Block C, 131 points, at 142.5"), room["other"]
    assert "Cell Block" not in room["other"] and "next cell block" not in room["other"]
    assert world["ptally"] == "114 next steps on the wall" and world["tallyMarks"] == 40   # capped
    assert len(world["otherh"]) == len(plain_world["otherh"])   # same width, so the heading does not wrap
    # chart text keeps its plain width: only "Level N" -> "Block X" there
    assert all(not x.startswith("Level ") for x in world["xLabels"])


@node_only
def test_every_repo_line_has_its_five_cells(tmp_path):
    # .repo1 is display:contents in one shared grid: a repo with no points
    # still adds an empty points cell, or every later cell shifts a column.
    s = _fixture()
    for name in ("room", "global"):
        s["windows"][name]["by_repo"] = [r for r in s["windows"][name]["by_repo"]
                                         if r["repo"] != "valkey-io/libvalkey"]
    out = render(tmp_path, s, NOW_DURING)
    assert out["pageError"] is None
    assert out["repoCells"] == [5] * 6
    assert "valkey-perf-benchmark" in out["repos"] and "libvalkey11was 9" in out["repos"]


@node_only
@pytest.mark.parametrize("view", ["room", "world"])
def test_prison_theme_leaves_data_text_alone(tmp_path, view):
    s = _fixture()
    s["turns"]["ready_for_rereview"][0]["title"] = "Level 3"
    s["pool"][0]["title"] = "Shift the cursor left"
    s["secondary"][0]["repo"] = "valkey-io/Level 2"
    s["commentary"] = "x left"
    q = NOW_DURING + "&view=" + view
    plain, prison = render(tmp_path, s, q), render(tmp_path, s, q + "&theme=prison")
    assert prison["pageError"] is None and prison["prison"]
    assert prison["commentary"] == plain["commentary"] == "x left"
    assert prison["rereview"] == plain["rereview"] and "Level 3" in prison["rereview"][0]
    assert prison["pool"] == plain["pool"] and "Shift the cursor left" in prison["pool"][0]
    assert "Level 2" in prison["repos"] and "Block B" not in prison["repos"]
    # the room clock is still themed: the clock rules apply to #clock only
    if view == "room":
        assert prison["clock"].startswith("Lights out in ")


@node_only
def test_prison_theme_toggle_with_t(tmp_path):
    page = render(tmp_path, _fixture(), NOW_DURING, keys=[{"key": "t"}])
    assert page["prison"] and page["store"] == {"prp-theme": "prison"}
    assert "Back with the author" in page["legend"]
    page = render(tmp_path, _fixture(), NOW_DURING, keys=[{"key": "T"}, {"key": "t"}])
    assert not page["prison"] and page["store"] == {"prp-theme": "plain"}
    assert "Back with the author" not in page["legend"] and "Cell Block" not in page["allText"]
    # no toggle while typing, with a modifier, or on another key
    page = render(tmp_path, _fixture(), NOW_DURING, keys=[{"key": "t", "tag": "input"}, {"key": "t", "tag": "textarea"},
                                                          {"key": "t", "ctrl": True}, {"key": "x"}, {"key": "Enter"}])
    assert not page["prison"] and page["store"] == {}
    # URL param, then T: switches off for this view and remembers plain
    page = render(tmp_path, _fixture(), NOW_DURING + "&theme=prison", keys=[{"key": "t"}])
    assert not page["prison"] and page["store"] == {"prp-theme": "plain"}


def test_prison_css_is_scoped_to_the_root_class():
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    themed = [r for r in re.findall(r"^([^{}\n]*prison[^{}\n]*)\{", css, re.M)]
    assert themed and all(re.match(r"html\.prison(\[data-theme=\"light\"\])?[ {]", r.strip() + "{") for r in themed), themed


@node_only
@pytest.mark.parametrize("query, prison, light, view", [
    ("?theme=prison;view=world", True, False, "world"),    # doubled "?" and ";" (the owner's typo)
    ("?theme=prison,light;view=room", True, True, "room"),
    ("theme=prison;view=world", True, False, "world"),
    ("view=world&theme=prison", True, False, "world"),     # the plain form still works
    ("view=world;theme=plain", False, False, "world"),
])
def test_query_accepts_doubled_question_mark_and_semicolons(tmp_path, query, prison, light, view):
    # the harness puts one "?" in front of the query
    page = render(tmp_path, _fixture(), query + ";" + NOW_DURING)
    assert page["pageError"] is None
    assert page["prison"] is prison and page["light"] is light
    assert page["otherh"].startswith("Worldwide" if view == "room" else ("Visiting hours" if prison else "PR Prison room"))
    # the view links are clean "&" queries
    for v in ("room", "world"):
        href = page["viewHref"][v]
        assert href.startswith("?") and not href.startswith("??") and ";" not in href and "view=" + v in href, href
        assert ("theme=prison" in href) is prison


@node_only
@pytest.mark.parametrize("view", ["room", "world"])
def test_plain_page_has_no_prison_parts(tmp_path, view):
    page = render(tmp_path, _fixture(), NOW_DURING + "&view=" + view)
    assert page["pageError"] is None and not page["prison"]
    assert page["pblock"] == page["ptally"] == "" and page["keys"] == [] and page["stamps"] == []
    assert page["lvl"] == "Level 3"
    # switching to prison with T and back leaves the plain parts as they were
    back = render(tmp_path, _fixture(), NOW_DURING + "&view=" + view, keys=[{"key": "t"}, {"key": "t"}])
    for k in ("pblock", "ptally", "keys", "stamps", "feed", "lvl", "legend", "allText"):
        assert back[k] == page[k], k


def _prison_vars():
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    parse = lambda block: dict(re.findall(r"--([\w-]+):(#[0-9a-fA-F]{6})", block))
    dark = parse(re.search(r"^html\.prison\{(.*?)\}", css, re.S | re.M).group(1))
    light = parse(re.search(r'^html\.prison\[data-theme="light"\]\{(.*?)\}', css, re.S | re.M).group(1))
    base = theme_vars()
    return {"dark": {**base["dark"], **dark}, "light": {**base["light"], **dark, **light}}


def test_prison_contrast_wcag_aa():
    # Text on every themed surface: the sign, headings and stamps on panels, the demo tag on the page.
    pairs = [("sign-ink", "sign"), ("head", "panel"), ("head", "bg"), ("text", "panel"), ("muted", "panel"),
             ("c-merge", "panel"), ("c-rev", "panel"), ("c-draft", "panel"), ("c-tsc", "panel"), ("lvl", "panel")]
    for theme, v in _prison_vars().items():
        for fg, bg in pairs:
            assert contrast(v[fg], v[bg]) >= 4.5, (theme, fg, bg, round(contrast(v[fg], v[bg]), 2))
        # the tape: yellow against black, as a graphic
        assert contrast(v["tape-a"], v["tape-b"]) >= 3, theme


def test_last_card_list_has_no_bottom_margin():
    # A bottom margin on a card's last list pushes the card's scrollHeight past
    # its height (world view, 1280x720: 199 > 193 px), so the next render's
    # fitCards drops a row. Base CSS, both themes; checked in headless Chromium.
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    assert re.search(r"^\.card ul\.list:last-child\{margin-bottom:0\}$", css, re.M)


def test_cards_are_fitted_after_the_header():
    # renderHeader sets html[data-view], and the world header is two lines, so
    # a fit before it leaves the first world render 9 px too tall (CI card
    # 301 > 292 px at 1920x1080, checked in headless Chromium). render() fits
    # the cards after the header, and the ResizeObserver fits them again
    # after a box change (during a window resize, before the delayed render).
    fn = re.search(r"^function render\(\) \{.*?\n\}", _script(), re.S | re.M).group(0)
    assert fn.count("fitCards()") == 1
    assert fn.index("renderHeader();") < fn.index("fitCards()")
    ro = re.search(r"new ResizeObserver\(function \(\) \{(.*?)\n  \}\);", _script(), re.S).group(1)
    assert re.search(r"drawCourtsChart\(vm, ph\); drawLevelChart\(vm, ph\); skinPage\(\); fitCards\(\);", ro)


# Room levels by index (state.json levels.level): the page shows the level
# being worked on, index + 1, and the prison page the block being unlocked.
_LEVELS = {
    0: dict(level=0, points=4, prev_threshold=0, next_threshold=10, reached=[]),
    1: dict(level=1, points=12, prev_threshold=10, next_threshold=25,
            reached=[{"level": 1, "at": "2026-12-11T19:35:00Z", "threshold": 10.0}]),
    2: None,   # the fixture as it is: 34.5 points, 25 to 47.5, two levels reached
}


def _room_at(index):
    s = _fixture()
    lv = s["windows"]["room"]["levels"]
    if _LEVELS[index]:
        lv.update(_LEVELS[index])
        lv["series"] = [p for p in lv["series"] if p["points"] <= lv["points"]]
    return s


@node_only
@pytest.mark.parametrize("index,plain_want,prison_want", [
    (0, dict(lvl="Level 1", lfrom="Level 1", lto="Level 2 at 10", lvlnext="next level at 10 points",
             chead="4 of 10 toward level 2", marks=[]),
        dict(lvl="A", pblock="Unlocking Block Alevel 1, 4 points", lfrom="from 0", lto="Block A at 10",
             chead="4 of 10 toward Block A", marks=[])),
    (1, dict(lvl="Level 2", lfrom="Level 2 at 10", lto="Level 3 at 25", lvlnext="next level at 25 points",
             chead="2 of 15 toward level 3", marks=["Level 2"]),
        dict(lvl="B", pblock="Unlocking Block Blevel 2, 12 points", lfrom="from 10", lto="Block B at 25",
             chead="2 of 15 toward Block B", marks=["Block A"])),
    (2, dict(lvl="Level 3", lfrom="Level 3 at 25", lto="Level 4 at 47.5", lvlnext="next level at 47.5 points",
             chead="9 of 22.5 toward level 4", marks=["Level 2", "Level 3"]),
        dict(lvl="C", pblock="Unlocking Block Clevel 3, 34 points", lfrom="from 25", lto="Block C at 47.5",
             chead="9 of 22.5 toward Block C", marks=["Block A", "Block B"])),
])
def test_level_shown_by_index_in_both_themes(tmp_path, index, plain_want, prison_want):
    # index 0 is "Level 1" / "Unlocking Block A"; a chart marker sits where a
    # level was reached: plain names the level that starts there, prison the
    # block unlocked there (history)
    s = _room_at(index)
    for theme, want in (("", plain_want), ("&theme=prison", prison_want)):
        page = render(tmp_path, s, NOW_DURING + "&view=room" + theme)
        assert page["pageError"] is None
        for k in ("lvl", "pblock", "lfrom", "lto", "lvlnext"):
            if k in want:
                assert page[k] == want[k], (theme, k, page[k])
        assert want["chead"] in page["chead"], (theme, page["chead"])
        assert page["burnMarks"] == want["marks"], (theme, page["burnMarks"])
    assert page["keys"] == ["key"] * index + ["next"]


@node_only
@pytest.mark.parametrize("index", [0, 1, 2])
def test_other_card_level_by_index(tmp_path, index):
    # the worldwide card (room view) and the room card (world view)
    s = _room_at(index)
    g = s["windows"]["global"]["levels"]
    g.update(level=index, points=131.625, prev_threshold=75.0, next_threshold=142.5)
    room_plain = render(tmp_path, s, NOW_DURING + "&view=room")
    room_prison = render(tmp_path, s, NOW_DURING + "&view=room&theme=prison")
    letter = "ABC"[index]
    assert room_plain["other"].startswith("Level %d 131 points, next level at 142.5" % (index + 1)), room_plain["other"]
    assert room_prison["other"].startswith("Unlocking Block %s, 131 points, at 142.5" % letter), room_prison["other"]
    world_plain = render(tmp_path, s, NOW_DURING + "&view=world")
    world_prison = render(tmp_path, s, NOW_DURING + "&view=world&theme=prison")
    assert "Level %d %d points" % (index + 1, int(s["windows"]["room"]["levels"]["points"])) in world_plain["other"]
    assert "Unlocking Block %s, %d points" % (letter, int(s["windows"]["room"]["levels"]["points"])) in world_prison["other"]


@node_only
@pytest.mark.parametrize("index,sign,pblock", [
    (25, "Z", "Unlocking Block Zlevel 26, "),    # the last block with a letter
    (26, "Level 27", "Level 27level 27, "),      # past Z: the plain level
])
def test_prison_top_levels(tmp_path, index, sign, pblock):
    s = _fixture()
    s["windows"]["room"]["levels"].update(level=index, points=9000, prev_threshold=8900, next_threshold=9100)
    page = render(tmp_path, s, NOW_DURING + "&theme=prison&view=room")
    assert page["pageError"] is None
    assert page["lvl"] == sign and page["pblock"].startswith(pblock), page["pblock"]
    assert page["lfrom"] == "from 8900"
    assert page["lto"] == ("Block Z at 9100" if index == 25 else "Level 28 at 9100")


# ---------- final results (after the room window) ----------

ROOM_END = "2026-12-11T23:00:00Z"


def _after(data_as_of="2026-12-11T23:10:00Z"):
    """The fixture after the room: the latest poll is past the end, and the
    collector's courts.now has moved on from the end-of-window counts."""
    s = _fixture()
    s["data_as_of"] = s["generated_at"] = data_as_of
    s["windows"]["room"]["status"] = "after"
    s["windows"]["room"]["courts"]["now"] = dict(s["windows"]["room"]["courts"]["now"], reviewer=99)
    return s


def _with_test_room(s, start="2026-12-04T19:00:00Z", end="2026-12-05T19:00:00Z"):
    test = json.loads(json.dumps(s["windows"]["room"]))
    test.update(start=start, end=end)
    s["windows"]["test_room"] = test
    return s


@node_only
def test_final_screen_after_the_room_end(tmp_path):
    # No ?view: the room view stays up after the end and shows the final screen.
    page = render(tmp_path, _after(), "now=2026-12-11T23:20:00Z")
    assert page["pageError"] is None
    assert page["final"] and not page["finalHidden"] and not page["preview"]
    assert page["clock"] == "Ended at 15:00" and page["stale"] is None
    assert page["fwin"] == "Fri Dec 11, 11:00-15:00 PT"
    assert page["ftitle"] == "Final results" and page["fthanks"] == "Thank you, reviewers."
    assert page["fprs"] == "31"
    assert page["fkinds"] == ("6merged after review13review given4comment given3closed with reason"
                              "2blocked with a reason3sent to TSC with a reason")
    assert page["fpts"] == "34 review points" and page["flvl"] == "Level 3 reached"
    # waiting on a reviewer: the first sample (11:00) to the last one at or before the end
    assert page["fwait"] == "92 -> 49" and page["fwaitl"] == "PRs waiting on a reviewer, start to end (-43)"
    # end-of-window counts, not courts.now (99), for the big number and the legend
    assert page["big"] == "49" and "99" not in page["legend"] and "reviewer49" in page["legend"]
    assert page["biglabel"] == "Assigned PRs waiting on a reviewer at the end"
    assert page["levelh"] == "Room level, final" and page["lvl"] == "Level 3 reached"
    assert "11:35Level 2 reached" in page["facts"] and "12:28Level 3 reached" in page["facts"]
    assert "7hand-offs to authors, feedback given" in page["facts"]
    assert "2hand-offs back to reviewers, author replied" in page["facts"]
    assert page["burnTitle"] == "Review points over the room window"
    assert page["burnMarks"] == ["Level 2", "Level 3"]
    assert page["chead"] == "34 review points in this room window"


@node_only
@pytest.mark.parametrize("theme", ["", "&theme=prison"])
@pytest.mark.parametrize("query", ["now=2026-12-11T23:20:00Z", "now=2026-12-11T21:06:00Z&final=now"])
def test_final_screen_has_nothing_left_to_do(tmp_path, theme, query):
    # A line in the sand: totals, charts and levels reached, no PR lists, pool,
    # CI, waiting times, next-level target or "to go".
    s = _after() if "final" not in query else _fixture()
    page = render(tmp_path, s, query + theme)
    assert page["pageError"] is None and page["final"]
    assert page["rereview"] == [] and page["pool"] == [] and page["feed"] == []
    assert page["cistrip"] == [] and page["bountyNote"] is None
    text = page["allText"]
    for bad in ("next level", "next cell block", "to go", "toward", "Unlocking", "Pool", "pool",
                "Lights out in", " left", "PASSING", "CLEAR", "Shared", "Open cells"):
        assert bad not in text, bad
    assert not re.search(r"waiting \d", text), text
    assert page["lvlnext"] == "" and page["lfrom"] == "" and page["lto"] == ""
    assert "next level" not in page["other"] and ", at " not in page["other"]
    assert re.match(r"^(Level 3 reached|Cell Block B unlocked) with 131 points", page["other"]), page["other"]


def test_final_screen_css_hides_the_cards_and_live_parts():
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    assert "html.final .cards{display:none}" in css
    assert re.search(r"html\.final #levelp \.lvlnext, html\.final #levelp \.lbar, html\.final #levelp \.lends\{display:none\}", css)
    # the banner never takes the class name the root gets
    assert not re.search(r"^\.final\{", css, re.M)


@node_only
def test_final_screen_prison_wording(tmp_path):
    page = render(tmp_path, _after(), "now=2026-12-11T23:20:00Z&theme=prison")
    assert page["pageError"] is None and page["prison"] and page["final"]
    assert page["ftitle"] == "Lights out - final count" and page["fthanks"] == "Thank you, visitors."
    assert page["clock"] == "Lights out at 15:00"
    assert page["flvl"] == "Cell Block B unlocked" and page["lvl"] == "B"
    assert page["pblock"].startswith("Cell Block B unlocked") and page["keys"] == ["key", "key"]
    assert page["fwaitl"] == "PRs in holding, start to lights out, -43"
    assert page["biglabel"] == "Assigned PRs in holding at lights out"
    assert page["levelh"] == "Room cell block, final count"
    assert "11:35Cell Block A unlocked" in page["facts"] and "12:28Cell Block B unlocked" in page["facts"]
    assert page["burnMarks"] == ["Block A", "Block B"]
    assert _bracketed(page) == [], _bracketed(page)


@node_only
def test_final_screen_with_no_level_reached(tmp_path):
    s = _after()
    s["windows"]["room"]["levels"].update(level=0, points=4, prev_threshold=0, next_threshold=10, reached=[])
    s["windows"]["room"]["levels"]["series"] = [{"t": "2026-12-11T20:00:00Z", "points": 4.0}]
    plain = render(tmp_path, s, "now=2026-12-11T23:20:00Z")
    prison = render(tmp_path, s, "now=2026-12-11T23:20:00Z&theme=prison")
    assert plain["flvl"] == "No level reached" and plain["lvl"] == "No level reached"
    assert prison["flvl"] == "No cell block unlocked" and prison["lvl"] == "No cell block unlocked"
    assert "Cell Block" not in prison["pblock"] and prison["keys"] == []
    assert plain["burnMarks"] == []


@node_only
@pytest.mark.parametrize("now, view, final", [
    ("2026-12-11T21:06:00Z", "room", False),    # during: the live room screen
    ("2026-12-11T23:00:00Z", "room", True),     # the end
    ("2026-12-12T01:59:00Z", "room", True),     # end + 2 h 59 min: still the final screen
    ("2026-12-12T02:00:00Z", "world", False),   # end + 3 h: the world view
    ("2026-12-11T18:20:00Z", "world", False),   # before the room
])
def test_room_view_is_held_for_three_hours_after_the_end(tmp_path, now, view, final):
    page = render(tmp_path, _after() if final or view == "world" else _fixture(), "now=" + now)
    assert page["pageError"] is None
    assert page["final"] is final and page["finalHidden"] is (not final)
    want = "Assigned PRs waiting on a reviewer" if view == "room" else "Open PRs waiting on a reviewer"
    assert page["biglabel"].startswith(want), page["biglabel"]
    assert page["viewHref"]["room"].endswith("view=room")


@node_only
def test_final_now_preview_from_the_latest_data(tmp_path):
    # ?final=now: the window ends at data_as_of (13:05), client side only.
    page = render(tmp_path, _fixture(), "now=2026-12-11T21:06:00Z&final=now&window=room&theme=plain")
    assert page["pageError"] is None and page["final"] and page["preview"]
    assert page["fwin"] == "Fri Dec 11, 11:00-13:05 PT" and page["clock"] == "Ended at 13:05"
    assert page["big"] == "49" and page["fwait"] == "92 -> 49" and page["stale"] is None
    assert page["store"] == {}   # never stored
    assert page["viewHref"] == {"room": "?now=2026-12-11T21%3A06%3A00Z&theme=plain&view=room",
                                "world": "?now=2026-12-11T21%3A06%3A00Z&theme=plain&view=world"}


@node_only
@pytest.mark.parametrize("query", ["final=NOW", "final=1", "final=now2", "final="])
def test_final_needs_the_exact_value(tmp_path, query):
    page = render(tmp_path, _fixture(), NOW_DURING + "&" + query)
    assert page["pageError"] is None
    assert not page["final"] and not page["preview"] and page["clock"].endswith(" left")


@node_only
def test_final_now_outside_the_window_changes_nothing(tmp_path):
    # data before the room start: the room is "before", not final; the tag still says preview
    s = _fixture()
    s["data_as_of"] = "2026-12-11T18:10:00Z"
    page = render(tmp_path, s, "now=2026-12-11T18:20:00Z&final=now")
    assert page["pageError"] is None and not page["final"] and page["preview"]
    assert page["clock"].startswith("Starts at 11:00")


@node_only
def test_window_param_shows_an_ended_test_run(tmp_path):
    # The collector names room_window "room" again once the test run ended;
    # &window=test_room still shows the test run's final screen.
    s = _with_test_room(_fixture())
    s["room_window"] = "room"
    s["data_as_of"] = "2026-12-05T19:05:00Z"
    q = "now=2026-12-05T20:00:00Z"
    plain = render(tmp_path, s, q)
    assert not plain["final"] and plain["biglabel"].startswith("Open PRs")   # the room is "before": world view
    test = render(tmp_path, s, q + "&window=test_room")
    assert test["pageError"] is None and test["final"]
    assert test["fwin"] == "Fri Dec 4, 11:00-Sat 11:00 PT" and test["clock"] == "Ended at 11:00"


@node_only
def test_final_now_on_a_running_test_room(tmp_path):
    s = _with_test_room(_fixture(), start="2026-12-11T16:00:00Z", end="2026-12-12T16:00:00Z")
    s["windows"]["room"].update(start="2026-12-14T19:00:00Z", end="2026-12-14T23:00:00Z")
    s["room_window"] = "test_room"
    page = render(tmp_path, s, NOW_DURING + "&final=now&window=test_room")
    assert page["pageError"] is None and page["final"] and page["preview"]
    assert page["fwin"] == "Fri Dec 11, 08:00-13:05 PT"


@node_only
@pytest.mark.parametrize("theme", ["", "&theme=prison"])
def test_live_window_shows_no_final_parts(tmp_path, theme):
    page = render(tmp_path, _fixture(), NOW_DURING + "&view=room" + theme)
    assert page["pageError"] is None
    assert not page["final"] and page["finalHidden"] and not page["preview"]
    assert page["rereview"] and page["pool"] and page["feed"] and page["cistrip"]
    assert "reached" not in page["lvl"] and page["lvlnext"]


@node_only
def test_final_without_court_samples_shows_no_live_count(tmp_path):
    # No whose-turn sample in the window: no end count, so "-", never the
    # collector's latest courts.now (99 here) as if it were the end.
    s = _after()
    s["windows"]["room"]["courts"]["series"] = []
    page = render(tmp_path, s, "now=2026-12-11T23:20:00Z")
    assert page["pageError"] is None and page["final"]
    assert page["big"] == "-" and page["fwait"] == "- -> -"
    assert "99" not in page["legend"] and "42" not in page["legend"]
    assert page["fwaitl"] == "PRs waiting on a reviewer, start to end"


@node_only
@pytest.mark.parametrize("query, data_as_of, stale", [
    # ?final=now: the usual rule, the data is old at the page clock
    ("now=2026-12-11T21:06:00Z&final=now", "2026-12-11T21:05:00Z", False),
    ("now=2026-12-11T22:30:00Z&final=now", "2026-12-11T21:05:00Z", True),
    # the real end: stale only when the last poll was old at the end
    ("now=2026-12-12T01:00:00Z", "2026-12-11T22:58:00Z", False),
    ("now=2026-12-12T01:00:00Z", "2026-12-11T21:05:00Z", True),
])
def test_final_screen_staleness(tmp_path, query, data_as_of, stale):
    s = _after(data_as_of)
    if "final=now" in query:
        s["windows"]["room"]["status"] = "during"
    page = render(tmp_path, s, query)
    assert page["pageError"] is None and page["final"]
    assert (page["stale"] is not None) is stale, page["stale"]


def test_final_banner_wraps_on_narrow_screens():
    css = re.search(r"<style>(.*)</style>", PAGE, re.S).group(1)
    blocks = [m.group(1) for m in re.finditer(r"@media \(max-width:1000px\)\{(.*?)\n\}", css, re.S)]
    narrow = next(b for b in blocks if ".fbanner" in b)
    assert ".fbanner{grid-template-columns:1fr 1fr;white-space:normal}" in narrow
    assert ".fkinds{grid-template-columns:auto 1fr}" in narrow and ".fhead{grid-column:1/-1}" in narrow
    # after the wide rules, so it wins
    assert css.index(narrow) > css.index(".fbanner{display:grid")


# Whose-turn spikes: one poll where GitHub answered mergeable UNKNOWN moved every
# merge-conflict PR author -> reviewer and back (fixed in the collector by PR #35).
# The page hides such a sample; state.json keeps it. Each shape is the live
# global series around a spike: [reviewer, author, to_reviewer, to_author] for
# the sample before, the spike, and the sample after.
REAL_SPIKES = [
    [[241, 122, 0, 0], [270, 94, 28, 1], [237, 122, 0, 28]],  # 2026-12-07T06:08:56Z
    [[231, 121, 1, 0], [248, 103, 19, 3], [228, 123, 0, 19]],  # 2026-12-07T21:39:10Z
    [[233, 123, 1, 0], [264, 96, 27, 1], [233, 120, 1, 25]],  # 2026-12-07T23:38:57Z
    [[232, 121, 0, 1], [246, 106, 14, 1], [230, 119, 1, 14]],  # 2026-12-08T00:39:11Z
    [[239, 125, 0, 0], [267, 98, 22, 0], [236, 121, 0, 24]],  # 2026-12-08T19:19:00Z
    [[250, 119, 6, 0], [267, 98, 16, 0], [236, 121, 0, 24]],  # test_room 2026-12-08T19:19:00Z
]


def _samples(rows, start=0):
    return [{"t": "2026-12-07T%02d:%02d:00Z" % divmod(start + 20 * i, 60), "reviewer": r, "author": a,
             "tsc": 100, "to_reviewer": tr, "to_author": ta} for i, (r, a, tr, ta) in enumerate(rows)]


def _drop_spikes(tmp_path, cases):
    js = _script()
    fns = "\n".join([re.search(r"^function num\(.*$", js, re.M).group(0),
                     re.search(r"^var SPIKE_MIN = .*$", js, re.M).group(0),
                     re.search(r"^function dropSpikes\(.*?\n\}", js, re.S | re.M).group(0)])
    script = tmp_path / "spikes.js"
    script.write_text(fns + "\nvar cases = " + json.dumps(cases) + ";\n"
                      "var before = JSON.stringify(cases);\n"
                      "var out = cases.map(dropSpikes);\n"
                      "if (JSON.stringify(cases) !== before) throw new Error('input changed');\n"
                      "console.log(JSON.stringify(out));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    return json.loads(out.stdout)


def _rows(series):
    return [[p["reviewer"], p["author"], p["to_reviewer"], p["to_author"]] for p in series]


@node_only
def test_drop_spikes_removes_the_real_spike_shapes(tmp_path):
    # with a quiet sample before and after, so the spike is not next to an end
    cases = [_samples([[s[0][0], s[0][1], 0, 0]] + s + [[s[2][0], s[2][1], 0, 0]]) for s in REAL_SPIKES]
    for case, out in zip(cases, _drop_spikes(tmp_path, cases)):
        assert [p["t"] for p in out] == [p["t"] for p in case[:2] + case[3:]]
        # the next sample takes the dropped one's hand-offs minus the round trip
        (_, _, tr0, ta0), (_, _, tr1, ta1) = _rows(case[2:4])
        trip = min(tr0, ta1)
        assert _rows(out)[2] == [case[3]["reviewer"], case[3]["author"], tr0 + tr1 - trip, ta0 + ta1 - trip]
        assert out[0] == case[0] and out[1] == case[1] and out[3] == case[4]
    # the reverse spike (reviewer down, author up) goes too
    down = _samples([[240, 120, 0, 0], [215, 145, 0, 25], [238, 122, 23, 0], [238, 122, 0, 0]])
    # a real move of 22 next to a spike of 22-34 looks like a smaller spike
    # itself; only the larger one goes (never two neighbours)
    near = _samples([[92, 9, 0, 0], [70, 29, 1, 3], [92, 7, 22, 0], [58, 37, 0, 24], [49, 42, 1, 2]])
    out_down, out_near = _drop_spikes(tmp_path, [down, near])
    assert _rows(out_down) == [[240, 120, 0, 0], [238, 122, 0, 2], [238, 122, 0, 0]]
    assert _rows(out_near) == [[92, 9, 0, 0], [70, 29, 1, 3], [58, 37, 0, 2], [49, 42, 1, 2]]


@node_only
def test_drop_spikes_keeps_real_moves_and_the_ends(tmp_path):
    cases = [
        # the largest real moves in the live series are 7 PRs per sample
        _samples([[240, 120, 0, 0], [233, 127, 0, 7], [226, 134, 0, 7], [226, 134, 0, 0]]),   # 2-step move
        _samples([[240, 120, 0, 0], [247, 113, 7, 0], [240, 120, 0, 7], [240, 120, 0, 0]]),   # out and back, 7
        _samples([[240, 120, 0, 0], [249, 111, 9, 0], [240, 120, 0, 9], [240, 120, 0, 0]]),   # out and back, 9
        _samples([[241, 122, 0, 0], [270, 94, 28, 0], [265, 99, 0, 5], [265, 99, 0, 0]]),     # a jump that stays
        _samples([[241, 122, 0, 0], [270, 122, 28, 0], [237, 122, 0, 28], [237, 122, 0, 0]]),  # author court flat
        _samples([[241, 122, 0, 0], [270, 150, 28, 0], [237, 122, 0, 28], [237, 122, 0, 0]]),  # same direction
        # two spike-shaped neighbours of the same size: neither is dropped
        _samples([[240, 120, 0, 0], [220, 140, 0, 20], [240, 120, 20, 0], [220, 140, 0, 20], [220, 140, 0, 0]]),
        # a spike shape on the first or the last (live) sample is kept
        _samples([[270, 94, 28, 1], [237, 122, 0, 28], [237, 122, 0, 0]]),
        _samples([[241, 122, 0, 0], [241, 122, 0, 0], [270, 94, 28, 1]]),
        # shorter than 3: unchanged
        [], _samples([[270, 94, 28, 1]]), _samples([[241, 122, 0, 0], [270, 94, 28, 1]]),
    ]
    assert _drop_spikes(tmp_path, cases) == cases


@node_only
def test_spike_is_hidden_on_the_charts_and_hand_offs(tmp_path):
    # The rendered world chart with a spike sample equals the one without it.
    spike = {"t": "2026-12-08T10:00:00Z", "reviewer": 350, "author": 6, "tsc": 101, "merge_ready": 3,
             "possibly_abandoned": 17, "draft": 33, "to_author": 0, "to_reviewer": 28}
    clean, spiky = _fixture(), _fixture()
    series = spiky["windows"]["global"]["courts"]["series"]
    series.insert(1, spike)
    series[2] = dict(series[2], to_author=28)
    q = "now=2026-12-11T21:05:00Z&view=world"
    a, b = render(tmp_path, clean, q), render(tmp_path, spiky, q)
    assert a["pageError"] is None and a["courtsPaths"] and a["courtsPaths"] == b["courtsPaths"]
    # and the room's final hand-off totals do not count the round trip (7 and 2, as without it)
    s = _after()
    rs = s["windows"]["room"]["courts"]["series"]
    rs.insert(2, {"t": "2026-12-11T20:20:00Z", "reviewer": 92, "author": 7, "tsc": 14, "merge_ready": 2,
                  "possibly_abandoned": 1, "draft": 2, "to_author": 0, "to_reviewer": 22})
    rs[3] = dict(rs[3], to_author=rs[3]["to_author"] + 22)
    page = render(tmp_path, s, "now=2026-12-11T23:20:00Z")
    assert "7hand-offs to authors, feedback given" in page["facts"]
    assert "2hand-offs back to reviewers, author replied" in page["facts"]
    clean_page = render(tmp_path, _after(), "now=2026-12-11T23:20:00Z")
    assert page["courtsPaths"] == clean_page["courtsPaths"]


# ---------- jail break celebration ----------

@node_only
def test_jailbreak_safe_avatar_url_allows_only_github_avatars(tmp_path):
    fn = re.search(r"^function safeAvatarUrl\(.*?\n\}", _script(), re.S | re.M).group(0)
    cases = [
        ("https://avatars.githubusercontent.com/u/22739141?s=160&v=4",
         "https://avatars.githubusercontent.com/u/22739141?s=160&v=4"),
        ("http://avatars.githubusercontent.com/u/22739141?v=4", ""),
        ("https://avatars.githubusercontent.com@evil.example/x.png", ""),
        ("https://evil.example/avatars.githubusercontent.com/u/1", ""),
        ("javascript:alert(1)", ""),
        ("", ""),
        (None, ""),
    ]
    script = tmp_path / "av.js"
    script.write_text(fn + "\nconsole.log(JSON.stringify(" + json.dumps([c[0] for c in cases])
                      + ".map(safeAvatarUrl)));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    assert json.loads(out.stdout) == [c[1] for c in cases]


@node_only
def test_jailbreak_stays_hidden_on_initial_load_and_triggers_on_j(tmp_path):
    s = _fixture()
    idle = render(tmp_path, s, NOW_DURING)
    assert idle["pageError"] is None
    assert idle["jbHidden"] is True and idle["jbText"] == ""
    assert idle["jbDemoHidden"] is False   # demo state shows the preview trigger button

    # Pressing J launches the Jail Break celebration for the newest eligible PR (#5650)
    active = render(tmp_path, s, NOW_DURING, keys=[{"key": "j"}])
    assert active["pageError"] is None
    assert active["jbHidden"] is False
    # #5650 is an approval: the review gets its own "key handed over" moment.
    assert active["jbVariant"] == "key" and active["jbTitle"] == "KEY HANDED OVER"
    assert "THE WARDEN" in active["jbText"]
    assert active["jbRunner"] == "#5650"
    assert active["jbBadge"] == "APPROVED"
    assert active["jbSirens"] == 0   # sirens are the jail break's own
    assert active["jbWardenImg"] == {
        "src": "https://avatars.githubusercontent.com/u/22739141?s=160&v=4",
        "referrerpolicy": "no-referrer",
        "alt": "Warden",
    }

    # Pressing J three times cycles through the eligible feed items (#5650 -> #412 -> #5613 MERGED)
    third = render(tmp_path, s, NOW_DURING, keys=[{"key": "j"}, {"key": "j"}, {"key": "j"}])
    assert third["jbRunner"] == "#5613" and third["jbBadge"] == "MERGED"
    assert third["jbVariant"] == "break" and third["jbTitle"] == "JAIL BREAK!"
    assert third["jbSirens"] == 8   # 4 corners + 2 top mid + wall + watchtower
    assert third["jbWardenImg"]["src"] == "https://avatars.githubusercontent.com/u/34459052?s=160&v=4"

    # Does not trigger while typing in a field, with Ctrl, or on the final screen
    blocked = render(tmp_path, s, NOW_DURING, keys=[{"key": "j", "tag": "input"}, {"key": "j", "ctrl": True}])
    assert blocked["jbHidden"] is True
    final_page = render(tmp_path, _after(), "now=2026-12-11T23:20:00Z", keys=[{"key": "j"}])
    assert final_page["jbHidden"] is True and final_page["jbDemoHidden"] is True


@node_only
def test_jailbreak_falls_back_to_svg_when_avatar_missing_or_untrusted(tmp_path):
    s = _fixture()
    s["feed"][0]["warden_avatar"] = "https://evil.example/pic.png"
    page = render(tmp_path, s, NOW_DURING, keys=[{"key": "j"}])
    assert page["pageError"] is None and page["jbHidden"] is False
    assert page["jbWardenImg"] is None and "THE WARDEN" in page["jbText"]
    del s["feed"][0]["warden_avatar"]
    page2 = render(tmp_path, s, NOW_DURING, keys=[{"key": "j"}])
    assert page2["jbWardenImg"] is None and page2["jbRunner"] == "#5650"


@node_only
def test_jailbreak_detects_new_completions_and_ignores_nudges(tmp_path):
    # Test the live-poll detection logic: first poll seeds seen events without firing;
    # a second poll with a new nudge does not fire; a new merge/approval fires and
    # deduplicates simultaneous events on the same PR keeping the strongest outcome.
    js = _script()
    parts = [
        'var JB_SEEN_KEY = "prp-jb-seen", JB_DURATION_MS = 3900, JB_REDUCED_MS = 2600;',
        re.search(r"^var JB_RANK = .*?;$", js, re.S | re.M).group(0),
        "var jbSeen = null, jbInitialized = false, jbQueue = [], jbPlaying = false, jbTimer = null, jbAutoPending = false, jbTour = false, tourRunning = false, tourStamp = false, lvlScene = null;",
        "var store = {}, shown = [];",
        "function ss(k, v) { if (v === undefined) return store[k] || null; store[k] = v; }",
        "function roomName() { return 'room'; } function phaseOf() { return 'during'; }",
        "function showJailbreak(e) { shown.push([e.number, e.kind, e.review_state || null]); }",
        re.search(r"^function jailbreakEligible\(.*$", js, re.M).group(0),
        re.search(r"^function jailbreakKey\(.*$", js, re.M).group(0),
        re.search(r"^function jailbreakRank\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function loadJbSeen\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function saveJbSeen\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function pumpJailbreak\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function checkJailbreaks\(.*?\n\}", js, re.S | re.M).group(0),
    ]
    driver = """
var vm = {key: "room", w: {}, final: false};
var e0 = {repo: "o/r", number: 100, kind: "merged_after_review", at: "2026-12-11T20:00:00Z", windows: ["room"]};
var eNudge = {repo: "o/r", number: 101, kind: "nudged", at: "2026-12-11T20:05:00Z", windows: ["room"]};
var eRev = {repo: "o/r", number: 102, kind: "review_given", review_state: "APPROVED", at: "2026-12-11T20:06:00Z", windows: ["room"]};
var eMerge = {repo: "o/r", number: 102, kind: "merged_after_review", at: "2026-12-11T20:07:00Z", windows: ["room"]};
var eClose = {repo: "o/r", number: 103, kind: "closed_with_reason", at: "2026-12-11T20:08:00Z", windows: ["room"]};
checkJailbreaks({primary_repo: "o/r", feed: [e0]}, vm);
var afterInit = shown.slice();
checkJailbreaks({primary_repo: "o/r", feed: [eNudge, e0]}, vm);
var afterNudge = shown.slice();
checkJailbreaks({primary_repo: "o/r", feed: [eClose, eMerge, eRev, eNudge, e0]}, vm);
while (jbQueue.length) { jbPlaying = false; pumpJailbreak(); }
console.log(JSON.stringify({afterInit: afterInit, afterNudge: afterNudge, final: shown}));
"""
    script = tmp_path / "jb.js"
    script.write_text("\n".join(parts) + "\n" + driver)
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    res = json.loads(out.stdout)
    assert res["afterInit"] == []
    assert res["afterNudge"] == []
    assert res["final"] == [[102, "merged_after_review", None], [103, "closed_with_reason", None]]


@node_only
def test_jailbreak_queue_plays_all_in_order_with_gaps_and_appends(tmp_path):
    # One poll with four new outcomes plays all four, oldest first, one at a
    # time with a gap; a poll that lands mid-sequence appends to the queue;
    # the final-results screen drops what is left. A fake clock runs timers.
    js = _script()
    parts = [
        'var JB_SEEN_KEY = "prp-jb-seen", JB_DURATION_MS = 3900, JB_REDUCED_MS = 2600;',
        re.search(r"^var JB_GAP_MS = .*;$", js, re.M).group(0),
        re.search(r"^var JB_RANK = .*?;$", js, re.S | re.M).group(0),
        "var jbSeen = null, jbInitialized = false, jbQueue = [], jbPlaying = false, jbTimer = null, jbAutoPending = false, jbTour = false, tourRunning = false, tourStamp = false, lvlScene = null;",
        "var store = {}, shown = [], now = 0, timers = [], tid = 0;",
        "function setTimeout(f, ms) { timers.push({id: ++tid, at: now + ms, f: f}); return tid; }",
        "function clearTimeout(id) { timers = timers.filter(function (t) { return t.id !== id; }); }",
        "function advance(ms) { var end = now + ms; for (;;) {"
        " timers.sort(function (a, b) { return a.at - b.at || a.id - b.id; });"
        " if (!timers.length || timers[0].at > end) break; var t = timers.shift(); now = t.at; t.f(); } now = end; }",
        "var host = {hidden: true, classList: {add: function () { host.hidden = true; },"
        " remove: function () { host.hidden = false; }, contains: function () { return host.hidden; }}};",
        "function $(id) { return host; } function clear() {} function stopSound() {} function showLevelUp() {}",
        "function ss(k, v) { if (v === undefined) return store[k] || null; store[k] = v; }",
        "function roomName() { return 'room'; } function phaseOf() { return 'during'; }",
        # Same timer shape as the page's showJailbreak, without the DOM.
        "function showJailbreak(e) { shown.push([now, e.number, host.hidden]); host.hidden = false;"
        " jbPlaying = true; clearTimeout(jbTimer); jbTimer = setTimeout(endJailbreak, JB_DURATION_MS); }",
        re.search(r"^function jailbreakEligible\(.*$", js, re.M).group(0),
        re.search(r"^function jailbreakKey\(.*$", js, re.M).group(0),
        re.search(r"^function jailbreakRank\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function loadJbSeen\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function saveJbSeen\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function endJailbreak\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function pumpJailbreak\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function stopJailbreaks\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function checkJailbreaks\(.*?\n\}", js, re.S | re.M).group(0),
    ]
    driver = """
var vm = {key: "room", w: {}, final: false};
function ev(n, kind, at, extra) { var e = {repo: "o/r", number: n, kind: kind, at: "2026-12-11T20:" + at + ":00Z", windows: ["room"]};
  for (var k in (extra || {})) e[k] = extra[k]; return e; }
var e0 = ev(100, "merged_after_review", "00");
var eA = ev(104, "review_given", "05", {review_state: "COMMENTED"});
var eR = ev(102, "review_given", "06", {review_state: "APPROVED"});
var eM = ev(102, "merged_after_review", "07");
var eB = ev(106, "blocked_with_reason", "07");
var eC = ev(103, "closed_with_reason", "08");
var eN = ev(105, "comment_given", "09");
var eL = ev(107, "merged_after_review", "10");
checkJailbreaks({primary_repo: "o/r", feed: [e0]}, vm);
var afterInit = shown.length;
var feed2 = [eC, eB, eM, eR, eA, e0];
checkJailbreaks({primary_repo: "o/r", feed: feed2}, vm);
advance(2000);
checkJailbreaks({primary_repo: "o/r", feed: [eN].concat(feed2)}, vm);   // mid-sequence poll
advance(2100);   // t=4100: first one ended, in the gap
var inGap = {shown: shown.length, hidden: host.hidden, playing: jbPlaying};
advance(30000);
var idle = {hidden: host.hidden, playing: jbPlaying, queue: jbQueue.length};
checkJailbreaks({primary_repo: "o/r", feed: [ev(109, "sent_to_tsc", "12"), ev(108, "merged_after_review", "11"), eN].concat(feed2)}, vm);
advance(1000);
vm.final = true;
checkJailbreaks({primary_repo: "o/r", feed: [eL]}, vm);
var atFinal = {hidden: host.hidden, playing: jbPlaying, queue: jbQueue.length};
advance(30000);
console.log(JSON.stringify({afterInit: afterInit, shown: shown, inGap: inGap, idle: idle, atFinal: atFinal}));
"""
    script = tmp_path / "jbq.js"
    script.write_text("\n".join(parts) + "\n" + driver)
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    res = json.loads(out.stdout)
    assert res["afterInit"] == 0   # first load replays nothing
    # 4 outcomes from one poll (102 deduped to its merge), oldest first, then
    # the mid-sequence poll's 105 appended. Each starts on an empty screen,
    # one duration plus one 700 ms gap after the last.
    assert res["shown"][:5] == [[0, 104, True], [4600, 102, True], [9200, 106, True],
                                [13800, 103, True], [18400, 105, True]]
    assert res["inGap"] == {"shown": 1, "hidden": True, "playing": True}
    assert res["idle"] == {"hidden": True, "playing": False, "queue": 0}
    # A later poll starts at once; the final screen stops the rest (109 never plays).
    assert [r[1] for r in res["shown"][5:]] == [108]
    assert res["atFinal"] == {"hidden": True, "playing": False, "queue": 0}


@node_only
@pytest.mark.parametrize("kind,extra,variant,title,mark,sound", [
    ("merged_after_review", {}, "break", "JAIL BREAK!", "FREED!", 1500),
    ("review_given", {"review_state": "CHANGES_REQUESTED"}, "key", "KEY HANDED OVER", "MOVED!", 1760),
    ("comment_given", {}, "key", "KEY HANDED OVER", "MOVED!", 1760),
    ("closed_with_reason", {}, "closed", "CASE CLOSED", "CASE CLOSED!", 1047),
    ("blocked_with_reason", {}, "hold", "ON HOLD", "TAGGED!", 880),
    ("sent_to_tsc", {}, "hold", "SENT TO THE TSC", "ESCALATED!", 880),
    ("some_new_kind", {}, "general", "NEXT STEP", "FREED!", 1047),
])
def test_jailbreak_variant_per_outcome_kind(tmp_path, kind, extra, variant, title, mark, sound):
    # Each outcome kind gets its own moment, all of the same length, with the
    # PR number, the warden's avatar and its own sound.
    s = _fixture()
    s["feed"][0].pop("review_state", None)
    s["feed"][0].update(dict(extra, kind=kind))
    page = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}, {"key": "j"}], audio="run")
    assert page["pageError"] is None and page["jbHidden"] is False
    assert page["jbVariant"] == variant and page["jbTitle"] == title and page["jbStamp"] == mark
    assert page["jbRunner"] == "#5650" and "THE WARDEN" in page["jbText"]
    assert page["jbWardenImg"]["src"].startswith("https://avatars.githubusercontent.com/")
    assert page["jbSirens"] == (8 if variant == "break" else 0)
    freqs = [f for o in page["audio"]["osc"] for f in o["freqs"]]
    assert sound in freqs and all(o["type"] == "square" for o in page["audio"]["osc"])
    if variant != "break":
        assert 1500 not in freqs   # the alarm bell is the jail break's own


@node_only
def test_jailbreak_variants_share_one_duration():
    # A merge does not get a longer show than a review: one duration for all.
    js = _script()
    assert re.search(r"jbTimer = setTimeout\(endJailbreak, reduced\(\) \? JB_REDUCED_MS : JB_DURATION_MS\);", js)
    assert js.count("JB_DURATION_MS") == 2   # declared once, used once
    for anim in ("jb-key-fly", "jb-door-open", "jb-tag-out", "jb-file-stamp", "jb-file-shake", "jb-notice-pin", "jb-run-x"):
        assert re.search(r"animation:" + anim + r" 3\.45s linear forwards", PAGE), anim


# ---------- celebration styles ----------

def _style_picker(tmp_path, seed, calls):
    js = _script()
    parts = [
        "var params = new URLSearchParams(" + json.dumps("jbseed=" + str(seed) if seed is not None else "") + ");",
        re.search(r"^var JB_VARIANT = .*?;$", js, re.S | re.M).group(0),
        re.search(r"^var JB_STYLES = .*;$", js, re.M).group(0),
        re.search(r"^function jailbreakVariant\(.*$", js, re.M).group(0),
        re.search(r"^function seededRng\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^var jbRng = .*;$", js, re.M).group(0),
        re.search(r"^var jbBag = .*;$", js, re.M).group(0),
        re.search(r"^function jbRngInt\(.*$", js, re.M).group(0),
        re.search(r"^function jailbreakStyle\(.*?\n\}", js, re.S | re.M).group(0),
        re.search(r"^function bagPick\(.*?\n\}", js, re.S | re.M).group(0),
        "var out = " + json.dumps(calls) + ".map(function (k) { var e = {kind: k}; return jailbreakStyle(e, jailbreakVariant(e)); });",
        "console.log(JSON.stringify(out));",
    ]
    script = tmp_path / "sty.js"
    script.write_text("\n".join(parts))
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path, check=True)
    return json.loads(out.stdout)


@node_only
def test_style_choice_is_a_seedable_shuffle_bag(tmp_path):
    calls = ["review_given"] * 30 + ["comment_given"] * 12 + ["closed_with_reason"] * 10 + ["merged_after_review"] * 3
    a, b = _style_picker(tmp_path, 7, calls), _style_picker(tmp_path, 7, calls)
    assert a == b                                    # same seed, same picks
    assert _style_picker(tmp_path, 8, calls) != a    # another seed, other picks
    keys, closes = a[:42], a[42:52]                  # reviews and comments share the "key" bag
    for seq, styles in ((keys, {"fly", "drop", "note"}), (closes, {"stamp", "seal"})):
        n = len(styles)
        cycles = [seq[i:i + n] for i in range(0, len(seq), n)]
        assert all(set(c) == styles for c in cycles)                  # each style once per cycle
        assert all(x != y for x, y in zip(seq, seq[1:]))              # never back to back, also across a refill
    assert a[52:] == ["main"] * 3                    # a merge has one style
    # many seeds: the refill rule holds, and the order is really random
    orders = set()
    for seed in range(40):
        seq = _style_picker(tmp_path, seed, ["review_given"] * 30)
        assert all(x != y for x, y in zip(seq, seq[1:])), seed
        assert all(set(seq[i:i + 3]) == {"fly", "drop", "note"} for i in range(0, 30, 3)), seed
        orders.add(tuple(seq[:3]))
    assert len(orders) == 6   # every order of three styles comes up
    # unseeded: Math.random, still one of the styles
    assert set(_style_picker(tmp_path, None, ["review_given"] * 5)) <= {"fly", "drop", "note"}


@node_only
@pytest.mark.parametrize("kind,styles", [("review_given", ["fly", "drop", "note"]), ("comment_given", ["fly", "drop", "note"]),
                                         ("closed_with_reason", ["stamp", "seal"])])
def test_every_style_plays_with_the_same_banner_stamp_and_no_sirens(tmp_path, kind, styles):
    seen = []
    for seed in range(12):
        s = _fixture()
        s["feed"][0].update(kind=kind)
        page = render(tmp_path, s, NOW_DURING + "&jbseed=" + str(seed), keys=[{"key": "j"}], clock=500)
        r = page["jbLog"][0]
        assert r[5] == 0   # sirens are the merge's only
        seen.append((r[4], page["jbTitle"], page["jbStamp"], page["jbBadge"]))
    assert {x[0] for x in seen} == set(styles)
    assert len({x[1:] for x in seen}) == 1   # title, stamp and badge never depend on the style


def _frames(anim):
    """{percent: declarations} of one @keyframes block (a "0%,8%" stop counts for each)."""
    body = re.search(r"@keyframes " + anim + r"\{(.*?)\n\}", PAGE, re.S).group(1)
    out = {}
    for m in re.finditer(r"([\d%,]+)\{([^}]*)\}", body):
        for p in m.group(1).split(","):
            out[int(p.strip().rstrip("%"))] = m.group(2)
    return out


def _rot(decl):
    m = re.search(r"rotate\((-?\d+)deg\)", decl)
    return int(m.group(1)) if m else None


def test_chain_is_beside_the_key_and_gone_before_the_key_turns():
    # not inside the turning key: no pseudo-element on .jb-key, its own element
    assert ".jb-key::before" not in PAGE and ".jb-key::after" not in PAGE
    assert re.search(r'if \(sty === "drop"\) stage\.appendChild\(el\("div", "jb-chain"\)\)', PAGE)
    assert not re.search(r"\.jb-chain\{[^}]*rotate", PAGE)
    key, chain = _frames("jb-key-drop"), _frames("jb-chain-drop")
    assert all("rotate" not in d for d in chain.values())   # the chain never turns
    stops = sorted(p for p in key if _rot(key[p]) is not None)
    start = _rot(key[stops[0]])
    turn = next(p for p in stops if _rot(key[p]) != start)   # first stop with another angle
    hold = max(p for p in stops if p < turn)                 # the last upright stop: the turn starts here
    zero = re.compile(r"opacity:0(?![.\d])")
    gone = min(p for p, d in chain.items() if p > 14 and zero.search(d))
    assert gone < hold < turn
    # and it stays gone: every chain stop from there on is opacity 0, scaled away
    assert all(zero.search(chain[p]) and "scaleY(0)" in chain[p] for p in chain if p >= gone)
    # the quarter turn into the lock takes about 200-250 ms of the 3.45 s
    assert 200 <= (turn - hold) / 100 * 3450 <= 260, (hold, turn)
    assert _rot(key[turn]) == -360 and 54 in key and _rot(key[54]) == -270   # same lock turn as the other styles
    assert 100 in chain
    # reduced motion: no chain at all
    red = PAGE[PAGE.index("@media (prefers-reduced-motion:reduce){"):]
    assert ".jb-chain{display:none}" in red


@node_only
def test_chain_element_only_in_the_drop_style(tmp_path):
    for seed in range(8):
        s = _fixture()
        s["feed"][0].update(kind="review_given")
        page = render(tmp_path, s, NOW_DURING + "&jbseed=" + str(seed), keys=[{"key": "j"}], clock=500)
        style = page["jbLog"][0][4]
        assert ("jb-chain" in page["jbClasses"]) == (style == "drop"), style


@node_only
def test_unlock_scene_slides_and_clanks_each_door_only_with_sound_on(tmp_path):
    s = _fixture()
    on = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}], audio="run", state2=_level_up(s), motion=True)
    slides = [x for x in on["soundLog"] if x[0] == "slide"]
    clanks = [x for x in on["soundLog"] if x[0] == "clank"]
    assert len(slides) == 5 and len(clanks) == 5
    assert len({x[1] for x in slides}) == 5   # each door a little different
    assert on["soundLog"][:2] == [["slide", slides[0][1]], ["clank"]]   # slide, then the clank as it stops
    off = render(tmp_path, s, NOW_DURING, audio="run", state2=_level_up(s), motion=True)
    assert off["sceneShown"] is True and off["soundLog"] == []
    # reduced motion: the doors are already open, one clank only
    red = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}], audio="run", state2=_level_up(s))
    assert red["soundLog"] == [["clank"]]
    # the slide fits the door's CSS slide, and the scene stays 7 s
    assert re.search(r"LVL_SLIDE_S = 0\.4", PAGE) and re.search(r"LVL_SCENE_MS = 7000", PAGE)


def test_door_slide_sound_has_no_short_loop_and_a_smooth_wobble():
    js = _script()
    noise = re.search(r"^function sndNoise\(.*?\n\}", js, re.S | re.M).group(0)
    assert "SND_NOISE_S" in noise and re.search(r"var SND_NOISE_S = 1;", js)
    slide = re.search(r"^function sndDoorSlide\(.*?\n\}", js, re.S | re.M).group(0)
    assert "sndNoise()" in slide and "sndSteps" not in slide   # the shared helper, not a side effect
    assert ".loop" not in slide                                  # the 1 s noise outlasts the 0.4 s slide: no loop buzz
    assert "setValueAtTime(" in slide and "for (" not in slide   # no stepped cutoff
    assert slide.count("sndWobble(") == 2                         # filter and rumble wobble, both smooth sines
    wob = re.search(r"^function sndWobble\(.*?\n\}", js, re.S | re.M).group(0)
    assert 'lfo.type = "sine"' in wob and "sndNodes.push(lfo)" in wob and "lfo.stop(t1)" in wob


@node_only
def test_door_slide_wobbles_are_scheduled_and_stopped(tmp_path):
    s = _fixture()
    on = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}], audio="run", state2=_level_up(s), motion=True)
    oscs = on["audio"]["osc"]
    sines = [o for o in oscs if o["type"] == "sine"]
    assert len(sines) == 10 and sorted({o["freqs"][0] for o in sines}) == [5, 7]   # two wobbles per door
    assert all(o["type"] in ("square", "sine") for o in oscs)


def test_styles_keep_one_length_and_the_same_end_frame():
    # every style animation runs over the same 3.45 s action, in the one overlay
    for anim in ("jb-key-drop", "jb-key-note", "jb-note-slide", "jb-ribbon"):
        assert re.search(r"@keyframes " + anim + r"\{", PAGE), anim
    assert ".jb-overlay[data-style=\"drop\"] .jb-key{animation-name:jb-key-drop}" in PAGE
    assert ".jb-overlay[data-style=\"note\"] .jb-key{animation-name:jb-key-note}" in PAGE
    assert re.search(r"\.jb-note\{[^}]*animation:jb-note-slide 3\.45s linear forwards", PAGE)
    assert re.search(r"\.jb-file-ribbon\{[^}]*animation:jb-ribbon 3\.45s linear forwards", PAGE)
    # the lock turns, the door opens and the key fades at the same percents in every key style
    for anim in ("jb-key-fly", "jb-key-drop", "jb-key-note"):
        frames = re.search(r"@keyframes " + anim + r"\{(.*?)\n\}", PAGE, re.S).group(1)
        assert "54%,62%{left:calc(14% + 7.4rem);bottom:calc(17% + 6.1rem);transform:rotate(-270deg)" in frames, anim
        assert "72%,100%" in frames, anim
    # reduced motion: the new pieces hold their last frame
    red = PAGE[PAGE.index("@media (prefers-reduced-motion:reduce){"):]
    assert ".jb-note{display:none}" in red and ".jb-file-ribbon{transform:scaleY(1)}" in red
    assert ".lvl-door{transform:translateY(-100%)}" in red and ".lvl-bigstamp{opacity:1" in red


# ---------- level-up stamp ----------

def _level_up(s):
    """The same state one poll later, with the room one level higher."""
    up = json.loads(json.dumps(s))
    lv = up["windows"]["room"]["levels"]
    lv.update(level=lv["level"] + 1, points=lv["next_threshold"] + 1, points_floor=int(lv["next_threshold"]) + 1,
              prev_threshold=lv["next_threshold"], next_threshold=lv["next_threshold"] + 25)
    return up


@node_only
@pytest.mark.parametrize("theme,title,stamp", [("plain", "LEVEL 4 REACHED", "LEVEL UP"),
                                               ("prison", "CELL BLOCK C UNLOCKED", "UNLOCKED")])
def test_level_up_plays_the_unlock_scene_then_the_stamp_once_per_rise(tmp_path, theme, title, stamp):
    s = _fixture()
    q = NOW_DURING + "&theme=" + theme
    page = render(tmp_path, s, q, state2=_level_up(s))
    assert page["pageError"] is None and page["sceneShown"] is True and page["sceneLog"] == [[0, title, stamp]]
    assert "Unlocked together" in page["sceneText"] or "Reached together" in page["sceneText"]
    assert page["lvlStamp"] is None   # the stamp comes after the scene
    # The scene lasts 5 s with reduced motion (the harness), 7 s otherwise;
    # then the stamp shows once, and the scene is gone.
    done = render(tmp_path, s, q, state2=_level_up(s), clock=0, clock2=20000)
    assert done["sceneLog"] == [[0, title, stamp]] and done["lvlLog"] == [[5000, stamp]] and done["sceneShown"] is False
    # A hidden tab pauses it: hidden at 1 s, shown again at 30 s, so it ends 4 s later.
    paused = render(tmp_path, s, q, state2=_level_up(s), clock=0, clock2=40000,
                    keys=[{"event": "visibilitychange", "hidden": True, "after2": True, "at": 1000},
                          {"event": "visibilitychange", "hidden": False, "after2": True, "at": 30000}])
    assert paused["lvlLog"] == [[34000, stamp]] and paused["slPaused"] is False
    # Same level on the next poll: nothing.
    same = render(tmp_path, s, q, state2=s, clock=0, clock2=20000)
    assert same["sceneLog"] == [] and same["lvlLog"] == []
    assert re.search(r"LVL_SCENE_MS = 7000, LVL_SCENE_REDUCED_MS = 5000", PAGE)


@node_only
def test_unlock_scene_never_sticks_mid_scene(tmp_path):
    # The final-results screen arrives while the scene plays: it is gone at
    # once, no stamp follows, and nothing is left waiting.
    # (the harness has no third poll, so the final branch is checked in the code)
    s = _fixture()
    js = _script()
    final_branch = re.search(r"if \(vm\.final\) \{ stopJailbreaks\(\); lvlPending = null; hideLevelUp\(\); \}", js)
    assert final_branch
    hide = re.search(r"^function hideLevelUp\(.*?\n\}", js, re.S | re.M).group(0)
    assert "stopLevelScene()" in hide
    # A further level reached during the scene plays right after it, not at the next poll.
    tick = re.search(r"^function lvlSceneTick\(.*?\n\}", js, re.S | re.M).group(0)
    assert tick.index("pumpJailbreak()") < tick.index("showLevelUp()")
    # Run it: a further level arrives 1 s into the first scene (as a poll's
    # renderLevel would set it). The second scene starts when the first ends
    # and runs its full 5 s (reduced motion); its stamp follows.
    page = render(tmp_path, s, NOW_DURING, state2=_level_up(s), clock=0, clock2=30000,
                  keys=[{"js": "lvlPending = 4;", "after2": True, "at": 1000}])
    assert [r[0] for r in page["sceneLog"]] == [0, 5000]
    assert page["lvlLog"] == [[5000, "LEVEL UP"], [10000, "LEVEL UP"]] and page["sceneShown"] is False


@node_only
def test_unlock_scene_is_group_only_and_has_no_sirens():
    js = _script()
    body = re.search(r"^function showLevelScene\(.*?\n\}", js, re.S | re.M).group(0)
    assert "buildSiren" not in body and "warden" not in body.lower() and "avatar" not in body
    words = re.search(r"^function lvlSceneWords\(.*?\n\}", js, re.S | re.M).group(0)
    assert "login" not in words and "name" not in words


@node_only
def test_level_up_waits_for_the_jail_break_queue(tmp_path):
    # The update that raises the level also brings the outcome: the Jail
    # Break plays first, and the scene waits until the queue is empty.
    s = _fixture()
    up = _level_up(s)
    up["feed"].insert(0, dict(s["feed"][0], number=5700, at="2026-12-11T21:05:30Z", windows=["room", "global"]))
    page = render(tmp_path, s, NOW_DURING, state2=up)
    assert page["pageError"] is None and page["jbHidden"] is False and page["jbRunner"] == "#5700"
    assert page["sceneLog"] == [] and page["lvlStamp"] is None
    # with time: the Jail Break (2.6 s reduced) ends, then the scene starts
    later = render(tmp_path, s, NOW_DURING, state2=up, clock=0, clock2=20000)
    assert [r[1] for r in later["jbLog"]] == ["5700"] and later["sceneLog"][0][0] == 2600
    assert later["lvlLog"] == [[7600, "LEVEL UP"]]


@node_only
def test_unlock_scene_holds_outcomes_and_the_stamp_follows_t(tmp_path):
    # An outcome that arrives during the scene waits for the scene to end.
    js = _script()
    pump = re.search(r"^function pumpJailbreak\(.*?\n\}", js, re.S | re.M).group(0)
    assert "lvlScene" in pump
    gate = re.search(r"^function showLevelUp\(.*?\n\}", js, re.S | re.M).group(0)
    assert "jbPlaying" in gate and "jbQueue.length" in gate and "lvlScene" in gate
    # T while the scene is up: its words switch at once (the known stamp note)
    s = _fixture()
    plain = render(tmp_path, s, NOW_DURING + "&theme=plain", state2=_level_up(s))
    assert "LEVEL 4 REACHED" in plain["sceneText"]
    toggled = render(tmp_path, s, NOW_DURING + "&theme=plain", state2=_level_up(s), keys=[{"key": "t", "after2": True}])
    assert toggled["prison"] is True and "CELL BLOCK C UNLOCKED" in toggled["sceneText"]
    assert "UNLOCKED" in toggled["sceneText"] and "LEVEL UP" not in toggled["sceneText"]
    # and the panel stamp, when T comes while it shows
    st = render(tmp_path, s, NOW_DURING + "&theme=plain", state2=_level_up(s), clock=0, clock2=6000,
                keys=[{"key": "t", "after2": True, "at": 5500}])
    assert st["lvlStamp"] == "UNLOCKED"
    words = re.search(r"^function onSkinKey\(.*?\n\}", js, re.S | re.M).group(0)
    assert "refreshLevelWords()" in words


@node_only
def test_level_up_never_fires_on_first_load(tmp_path):
    # The tab saw a lower level before a reload: the first render stays quiet.
    s = _fixture()
    lv = s["windows"]["room"]["levels"]
    key = "prp-level-room-" + s["windows"]["room"]["start"]
    page = render(tmp_path, s, NOW_DURING, session={key: str(lv["level"] - 1)})
    assert page["pageError"] is None and page["lvlStamp"] is None and page["lvlUp"] is None


@node_only
def test_level_up_clanks_only_with_sound_on_and_not_on_the_final_screen(tmp_path):
    s = _fixture()
    loud = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}], audio="run", state2=_level_up(s))
    freqs = [f for o in loud["audio"]["osc"] for f in o["freqs"]]
    assert loud["sceneShown"] is True and 220 in freqs and 110 in freqs and 330 in freqs
    assert freqs.count(220) == 1 and 1568 in freqs   # reduced motion (the harness): one clank, then the chime
    quiet = render(tmp_path, s, NOW_DURING, audio="run", state2=_level_up(s))
    assert quiet["sceneShown"] is True and quiet["audio"]["created"] == 0
    fin = _after()
    fin_page = render(tmp_path, fin, "now=2026-12-11T23:20:00Z", keys=[{"key": "x"}], state2=_level_up(fin))
    assert fin_page["final"] is True and fin_page["lvlStamp"] is None and fin_page["sceneLog"] == []


# ---------- ?jailbreak=tour ----------

# [number, kind, variant, style, sirens]: every style of every variant once
TOUR_ORDER = [["0001", "merged_after_review", "break", "main", 8],
              ["0002", "review_given", "key", "fly", 0], ["0003", "review_given", "key", "drop", 0],
              ["0004", "review_given", "key", "note", 0],
              ["0005", "closed_with_reason", "closed", "stamp", 0], ["0006", "closed_with_reason", "closed", "seal", 0],
              ["0007", "blocked_with_reason", "hold", "main", 0], ["0008", "sent_to_tsc", "hold", "main", 0],
              ["0009", "sample_unknown_kind", "general", "main", 0]]
TOUR_END = 450 + 9 * 3300 - 700   # the last celebration ends (reduced motion: 2.6 s + 0.7 s gap)


@node_only
@pytest.mark.parametrize("theme,stamp", [("plain", "LEVEL UP"), ("prison", "UNLOCKED")])
def test_tour_plays_every_celebration_then_the_level_stamp(tmp_path, theme, stamp):
    q = NOW_DURING + "&jailbreak=tour&theme=" + theme
    page = render(tmp_path, _fixture(), q, clock=60000)
    assert page["pageError"] is None
    # every style of every celebration in order; the comment sample plays
    # the same "key handed over" as the review, so it is left out
    assert [r[1:] for r in page["jbLog"]] == TOUR_ORDER
    times = [r[0] for r in page["jbLog"]]
    assert times[0] == 450 and all(b - a == 2600 + 700 for a, b in zip(times, times[1:]))   # reduced motion in the harness
    # then the unlock scene (5 s still, reduced motion), then the stamp
    assert [r[0] for r in page["sceneLog"]] == [TOUR_END] and page["sceneLog"][0][2] == stamp
    assert page["lvlLog"] == [[TOUR_END + 5000, stamp]]
    assert page["previewShown"] is False and page["tourReplay"] is True   # the tour has ended
    mid = render(tmp_path, _fixture(), q, clock=1000)
    assert mid["previewShown"] is True and mid["jbRunner"] == "#0001" and mid["jbWardenImg"] is None
    assert "jb-pts-pill" not in json.dumps(mid["jbText"]) and mid["jbVariant"] == "break"


@node_only
def test_tour_changes_no_state_store_or_level(tmp_path):
    s = _fixture()
    plain = render(tmp_path, s, NOW_DURING, clock=60000)
    tour = render(tmp_path, s, NOW_DURING + "&jailbreak=tour", clock=60000)
    assert tour["sceneLog"] and tour["lvlLog"]   # the scene and stamp ran, and still wrote nothing
    assert tour["jbLog"] and not plain["jbLog"]
    assert tour["session"] == plain["session"]   # prp-jb-seen and the level last-seen keys
    assert tour["store"] == plain["store"]
    assert tour["stateHash"] == plain["stateHash"]
    assert tour["lvl"] == plain["lvl"] and tour["facts"] == plain["facts"] and tour["feed"] == plain["feed"]
    assert "0001" not in tour["session"].get("prp-jb-seen", "")


@node_only
def test_tour_replay_button_plays_it_again_but_not_while_it_runs(tmp_path):
    q = NOW_DURING + "&jailbreak=tour"
    again = render(tmp_path, _fixture(), q, clock=100000, keys=[{"event": "click", "id": "tourreplay", "at": 40000}])
    assert len(again["jbLog"]) == 18 and again["jbLog"][9][0] == 40000 and len(again["lvlLog"]) == 2
    assert len(again["sceneLog"]) == 2
    busy = render(tmp_path, _fixture(), q, clock=100000, keys=[{"event": "click", "id": "tourreplay", "at": 5000}])
    assert len(busy["jbLog"]) == 9
    css = re.search(r"\.tour-btn\{[^}]*\}", PAGE).group(0)
    assert "min-width:44px" in css and "min-height:44px" in css
    assert render(tmp_path, _fixture(), NOW_DURING, clock=1000)["tourReplay"] is False   # tour mode only


@node_only
def test_tour_does_nothing_on_the_final_results_screen(tmp_path):
    page = render(tmp_path, _after(), "now=2026-12-11T23:20:00Z&jailbreak=tour&sound=on", clock=40000,
                  keys=[{"event": "click", "at": 1000}, {"event": "click", "id": "tourreplay", "at": 2000}], audio="run")
    assert page["pageError"] is None and page["final"] is True
    assert page["jbLog"] == [] and page["lvlLog"] == [] and page["sceneLog"] == [] and page["jbHidden"] is True
    assert page["tourHint"] is False and page["tourReplay"] is False and page["audio"]["created"] == 0


@node_only
def test_tour_with_sound_blocked_waits_for_one_tap(tmp_path):
    q = NOW_DURING + "&jailbreak=tour&sound=on"
    wait = render(tmp_path, _fixture(), q, clock=20000, audio="run")
    assert wait["jbLog"] == [] and wait["tourHint"] is True and wait["audio"]["created"] == 0
    tap = render(tmp_path, _fixture(), q, clock=3100, audio="run", keys=[{"event": "click", "at": 3000}])
    assert tap["tourHint"] is False and tap["jbLog"][0][:2] == [3000, "0001"]
    freqs = [f for o in tap["audio"]["osc"] for f in o["freqs"]]
    assert tap["audio"]["created"] == 1 and 1500 in freqs   # the jail break bell, in time with it
    # sound off: the tour starts by itself, with no hint
    off = render(tmp_path, _fixture(), NOW_DURING + "&jailbreak=tour&sound=off", clock=1000, audio="run")
    assert off["tourHint"] is False and off["jbLog"][0][:2] == [450, "0001"]


@node_only
def test_tour_ends_without_a_level_and_needs_no_tap_without_web_audio(tmp_path):
    s = _fixture()
    for w in s["windows"].values():
        if isinstance(w, dict) and "levels" in w:
            w["levels"] = {}
    page = render(tmp_path, s, NOW_DURING + "&jailbreak=tour", clock=80000,
                  keys=[{"event": "click", "id": "tourreplay", "at": 35000}])
    assert page["pageError"] is None and page["lvlLog"] == [] and page["sceneLog"] == []
    assert len(page["jbLog"]) == 18 and page["jbLog"][9][0] == 35000   # it ended, so Replay works
    done = render(tmp_path, s, NOW_DURING + "&jailbreak=tour", clock=TOUR_END + 100)
    assert done["previewShown"] is False
    # sound on, but this browser has no Web Audio: no hint, it starts by itself
    none = render(tmp_path, _fixture(), NOW_DURING + "&jailbreak=tour&sound=on", clock=1000)
    assert none["tourHint"] is False and none["jbLog"][0][:2] == [450, "0001"]
    # Shift alone is not a tap; S is (it starts the audio, then the tour)
    shift = render(tmp_path, _fixture(), NOW_DURING + "&jailbreak=tour&sound=on", clock=2000, audio="run",
                   keys=[{"key": "Shift", "at": 1000}])
    assert shift["jbLog"] == [] and shift["tourHint"] is True
    skey = render(tmp_path, _fixture(), NOW_DURING + "&jailbreak=tour&sound=on", clock=2000, audio="run",
                  keys=[{"key": "s", "at": 1000}])
    assert skey["jbLog"] and skey["jbLog"][0][0] == 1000 and skey["sndState"] == "on"


@node_only
def test_tour_works_in_the_world_view_and_demo_still_works(tmp_path):
    world = render(tmp_path, _fixture(), NOW_DURING + "&jailbreak=tour&view=world", clock=60000)
    assert world["pageError"] is None and [r[1:] for r in world["jbLog"]] == TOUR_ORDER and len(world["lvlLog"]) == 1
    assert len(world["sceneLog"]) == 1
    demo = render(tmp_path, _fixture(), NOW_DURING + "&jailbreak=demo", clock=2000)
    assert len(demo["jbLog"]) == 1 and demo["jbLog"][0][1] == "5650" and demo["tourReplay"] is False


# ---------- unlock crowd (preview: ?jailbreak=tour&crowd=on) ----------

def _crowd_fn(tmp_path, calls):
    """Run the page's crowd model (no DOM: from the crowd marker to the drawing
    marker) in node and return what `calls` gives."""
    js = _script()
    model = js[js.index("// ---- unlock crowd (preview) ----"):js.index("// ---- drawing (canvas) ----")]
    parts = [
        "var skin = 'plain', params = new URLSearchParams('');",
        re.search(r"^var LVL_SCENE_MS = .*?;$", js, re.M).group(0),
        re.search(r"^function seededRng\(.*?\n\}", js, re.S | re.M).group(0),
        model,
        "console.log(JSON.stringify(" + calls + "));",
    ]
    script = tmp_path / "crowd.js"
    script.write_text("\n".join(parts))
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=120, cwd=tmp_path, check=True)
    return json.loads(out.stdout)


# The stage as Chrome lays it out at 1280x720 (rem 14.688, the five doors)
# and at 768x1024 (rem 15); 108 and 110 px: the widest "#0123" label; 367
# and 461 px: the top of the strip, under the plate with the words.
_STAGES = {
    "1280": "crowdStage(1280, 720, 14.688, [370, 505, 640, 775, 910].map(function (x) "
            "{ return {x: x, top: 138, bottom: 262, w: 118}; }), 108, LEVEL, 367)",
    "768": "crowdStage(753, 1024, 15, [99, 237, 376, 514, 652].map(function (x) "
           "{ return {x: x, top: 155, bottom: 283, w: 120}; }), 110, LEVEL, 461)",
}


@node_only
def test_crowd_shows_every_pr_with_no_cap(tmp_path):
    res = _crowd_fn(tmp_path, """[0, 1, 60, 61, 250, 600].map(function (n) {
      var m = []; for (var i = 0; i < n; i++) m.push([1000 + i, "2026-12-11T19:" + (10 + (i % 50)) + ":00Z"]);
      var c = crowdFromMoved(m, null); return [c.total, c.prs.length, Object.keys(c).sort()];
    }).concat([crowdFromMoved(null, null).total])""")
    assert res[:-1] == [[n, n, ["prs", "total"]] for n in (0, 1, 60, 61, 250, 600)] and res[-1] == 0
    assert "+N more" not in PAGE and "crowd-more" not in PAGE and "CROWD_CAP" not in PAGE


@node_only
def test_crowd_puts_prs_since_the_last_unlock_first_and_schedules_every_pr(tmp_path):
    res = _crowd_fn(tmp_path, """(function () {
      var m = [[11, "2026-12-11T19:10:00Z", "merged_after_review"], [12, "2026-12-11T19:20:00Z", "review_given"],
               [13, "2026-12-11T19:30:00Z", "closed_with_reason"], [14, "2026-12-11T19:40:00Z", "blocked_with_reason"]];
      var c = crowdFromMoved(m, "2026-12-11T19:20:00Z"), rate = crowdShape(3).rate;
      return {order: c.prs.map(function (p) { return p.n; }), fresh: c.prs.map(function (p) { return p.fresh; }),
              keys: Object.keys(c.prs[0]).sort(), rate: rate,
              departs: Array.from({length: 250}, function (_, i) { return crowdDepart(i, rate); })};
    })()""")
    assert res["order"] == [13, 14, 12, 11] and res["fresh"] == [True, True, False, False]
    assert res["keys"] == ["fresh", "n"]   # no kind is carried, so every outcome is the same figure
    d, step = res["departs"], 1 / res["rate"]
    # every PR has a release time: from 3.0 s (the last door is open), at a steady rate
    assert len(d) == 250 and d[0] == 3 and all(abs(b - a - step) < 1e-9 for a, b in zip(d, d[1:]))


@node_only
def test_crowd_grows_wider_and_deeper_with_each_level(tmp_path):
    res = _crowd_fn(tmp_path, "{shapes: [0,1,2,3,4,5,6,7,8,9,10].map(crowdShape), rows: [0,1,2,3,4,5,6,7,8].map(function (LEVEL) { return "
                    + _STAGES["1280"] + ".rows; }), k: [0,1,2,3,4,5,6,7,8].map(function (LEVEL) { return "
                    + _STAGES["1280"] + ".k; })}")
    rates, rows = [s["rate"] for s in res["shapes"]], [s["rows"] for s in res["shapes"]]
    assert rates == [6, 7, 8, 9, 10, 11, 12, 12, 12, 12, 12]   # more PRs a second each level (wider), up to 12
    assert rows == [2, 3, 4, 5, 6, 7, 7, 7, 7, 7, 7]           # more rows each level (deeper), up to 7
    stage = res["rows"]
    assert stage == sorted(stage) and stage[0] < stage[-1] and max(stage) <= 7   # and so on the 1280x720 screen
    # the strip under the words is short: a deep crowd packs closer (smaller), down to half the runner's size
    ks = res["k"]
    assert ks[0] == 1 and ks == sorted(ks, reverse=True) and ks[-1] < 1 and min(ks) >= 0.5, ks


@node_only
def test_crowd_duration_is_the_limit_or_count_over_rate(tmp_path):
    ns, levels = [1, 15, 100, 150, 250, 1000], [0, 3, 6]
    res = _crowd_fn(tmp_path, "[" + ",".join("crowdPlan(%d, %d)" % (n, l) for l in levels for n in ns) + "]")
    plans = iter(res)
    for l in levels:
        rate = min(12, 6 + l)
        for n in ns:
            p = next(plans)
            walk = (n - 1) / rate + 5   # the last one is released at (n-1)/rate s and runs 5 s
            assert p["rate"] == rate and abs(p["crowdS"] - min(25, walk)) < 1e-9 and p["cut"] == (walk > 25), (l, n)
            assert abs(p["lineAt"] - (3 + min(25, walk))) < 1e-9
            ms = (p["lineAt"] + (0.8 if p["cut"] else 0) + 2) * 1000   # the line shows 2 s, after 0.8 s to black when cut
            assert ms <= p["sceneMs"] < ms + 250 and p["sceneMs"] % 250 == 0 and p["sceneMs"] >= 7000
    assert max(p["sceneMs"] for p in res) == 31000   # however many PRs, the scene is at most 31 s


_FLOCK_RUN = """(function () {
  var g = STAGE, prs = []; for (var i = 0; i < __N__; i++) prs.push({n: 101 + i});
  var sim = crowdSim(prs, LEVEL, STYLE, g), plan = crowdPlan(__N__, LEVEL), worst = 0, bad = 0, out = 0, seen = 0, dropped = 0;
  var top = g.back - 0.25 * g.gap - 1e-6, low = crowdRowY(g, g.rows - 1) + 0.25 * g.gap + 1e-6, atLine = null;
  for (var t = CROWD_START_S, k = 0; t < plan.lineAt + 0.5; k++) {
    var d = 1 / 60, was = sim.live.slice(); t += d; crowdStep(sim, t, d);
    was.forEach(function (b) { if (sim.live.indexOf(b) < 0 && b.x < g.exitX) dropped++; });   // gone before the exit
    if (atLine === null && t >= plan.lineAt) atLine = sim.live.filter(function (b) { return b.x < g.w + g.fw / 2; }).length;
    if (k % 6) continue;
    // on screen: in the flock, or still coming out with its box already in the strip
    var L = sim.live.filter(function (b) { return (!b.inIntro || b.y - g.fh >= g.top) && b.x > g.fw / 2 && b.x < g.w - g.fw / 2; });
    L.forEach(function (b) { seen++; if (!b.inIntro && (b.y < top || b.y > low || b.y - g.fh < g.top)) out++; });
    for (var a = 0; a < L.length; a++) for (var c = a + 1; c < L.length; c++) {
      var ox = g.fw - Math.abs(L[a].x - L[c].x), oy = g.bh - Math.abs(L[a].y - L[c].y);
      if (ox > 0 && oy > 0) { var f = Math.min(ox / g.fw, oy / g.bh); worst = Math.max(worst, f); if (f > 0.1) bad++; }
    }
  }
  return {released: sim.next, dropped: dropped, worst: worst, bad: bad, out: out, seen: seen, atLine: atLine, cut: plan.cut,
          k: g.k, rows: g.rows, top: g.top, doorBottom: g.doors[0].bottom, last: sim.live.slice(0, 3).map(function (b) { return [b.x, b.y]; })};
})()"""


def _flock(style, n, level, size="1280"):
    return (_FLOCK_RUN.replace("STAGE", _STAGES[size]).replace("STYLE", json.dumps(style))
            .replace("LEVEL", str(level)).replace("__N__", str(n)))


@node_only
@pytest.mark.parametrize("style", ["rush", "searchlight", "tunnel", "ladder"])
def test_flock_keeps_the_number_boxes_apart_in_the_strip_under_the_doors_and_words(tmp_path, style):
    big, small, again, narrow = _crowd_fn(tmp_path, "[" + ",".join(
        [_flock(style, 250, 4), _flock(style, 15, 3), _flock(style, 250, 4), _flock(style, 250, 4, "768")]) + "]")
    for r in (big, narrow):
        assert r["released"] == 250 and r["seen"] > 1000
        # boxes may brush, but no two overlap by more than about a third, and for under 1% of the runners seen
        assert r["worst"] < 0.35 and r["bad"] <= 0.01 * r["seen"], r
        assert r["dropped"] == 0   # no runner vanishes on the way: each one runs out at the exit
        # every runner stays in the strip, under the doors and the plate with the words
        assert r["out"] == 0 and r["top"] > r["doorBottom"]
    assert big["cut"] is True
    # a small crowd is out of the screen when its line shows: the normal end
    assert small["released"] == 15 and small["cut"] is False and small["atLine"] == 0
    assert again["last"] == big["last"]   # a fixed seed: the same flock every time


@node_only
def test_crowd_still_frame_fits_every_figure(tmp_path):
    calls = []
    for size in ("1280", "768"):
        for n in (15, 60, 250, 400):
            calls.append('(function () { var g = %s; return {L: crowdStillLayout(%d, g.w - g.fw * 0.6, g), w: g.w, h: g.h, rem: g.rem, '
                         'fw: g.fw, back: g.back, gap: g.gap, rows: g.rows}; })()' % (_STAGES[size].replace("LEVEL", "4"), n))
    res = _crowd_fn(tmp_path, "[" + ",".join(calls) + "]")
    for r, n in zip(res, (15, 60, 250, 400) * 2):
        L = r["L"]
        assert L["fits"] is True and L["rows"] * L["cols"] >= n, (n, r)
        cols = -(-n // L["rows"])
        # centred: the outer columns' boxes are on screen, the front row inside the scene
        assert (r["w"] - (cols - 1) * L["col"]) / 2 - r["fw"] * L["k"] / 2 >= 0, (n, r)
        assert r["back"] + (L["rows"] - 1) * r["gap"] * L["k"] <= r["h"] - 5.5 * r["rem"] + 1e-6, (n, r)   # clear of the line
    assert res[0]["L"]["k"] == 1   # a small crowd stands at the runner's own size


def test_crowd_stamp_slams_in_without_growing_past_the_plate():
    # with a crowd the stamp sits in the plate under the doors; the normal
    # slam (from scale 2.4) would cover the doors, the words and the crowd
    rule = re.search(r"\.lvl-scene\.with-crowd \.lvl-bigstamp\{([^}]*)\}", PAGE).group(1)
    assert "animation-name:crowd-slam" in rule and "margin:0.7rem 0" in rule
    frames = re.search(r"@keyframes crowd-slam\{(.*?)\}\}", PAGE, re.S).group(1)
    scales = [float(x) for x in re.findall(r"scale\(([\d.]+)\)", frames)]
    tilts = [abs(float(x)) for x in re.findall(r"rotate\((-?[\d.]+)deg\)", frames)]
    assert len(scales) == 3 and max(scales) <= 1 and max(tilts) <= 3, (scales, tilts)


@node_only
def test_crowd_words_never_say_escaped_and_the_crowd_has_no_sirens(tmp_path):
    res = _crowd_fn(tmp_path, "[1, 250].map(function (n) { skin = 'plain'; var a = crowdWords(n); skin = 'prison'; return [a, crowdWords(n)]; })")
    assert res == [["1 PR moved forward", "1 PR broke out"], ["250 PRs moved forward", "250 PRs broke out"]]
    js = _script()
    crowd = js[js.index("// ---- unlock crowd (preview) ----"):js.index("function showLevelScene(")]
    assert "buildSiren" not in crowd and "jb-siren" not in crowd and "sndSiren" not in crowd


@node_only
def test_crowd_styles_come_from_a_no_repeat_shuffle_bag(tmp_path):
    q = NOW_DURING + "&jailbreak=tour&crowd=on&jbseed=11"
    page = render(tmp_path, _fixture(), q, keys=[{"js": "Array.from({length: 16}, function () { return crowdStyle(); })", "probe": True}])
    picks = page["probes"][0][1]
    for i in range(0, 16, 4):   # every style once per round of four
        assert sorted(picks[i:i + 4]) == ["ladder", "rush", "searchlight", "tunnel"], picks
    assert all(a != b for a, b in zip(picks, picks[1:])), picks   # never the same one twice in a row
    forced = render(tmp_path, _fixture(), q + "&crowdstyle=tunnel", keys=[{"js": "[crowdStyle(), crowdStyle()]", "probe": True}])
    assert forced["probes"][0][1] == ["tunnel", "tunnel"]   # screenshots can ask for one style
    # the tour's two crowds use two different styles
    tour = _tour_crowds(tmp_path)
    assert tour["crowdLog"][0]["style"] != tour["crowdLog"][1]["style"]
    assert {c["style"] for c in tour["crowdLog"]} <= {"ladder", "rush", "searchlight", "tunnel"}


def _tour_crowds(tmp_path, keys_at=None, motion=True, theme="plain"):
    """The crowd tour on the fake clock; keys_at(start_small, start_big) gives keys at those times."""
    q = NOW_DURING + "&jailbreak=tour&crowd=on&theme=" + theme
    page = render(tmp_path, _fixture(), q, clock=150000, motion=motion)
    if keys_at:
        starts = [r[0] for r in page["sceneLog"]]
        page = render(tmp_path, _fixture(), q, keys=keys_at(*starts), clock=150000, motion=motion)
    assert page["pageError"] is None
    return page


_CROWD_STATE = ('({cut: $("lvlscene").classList.contains("crowd-cut"), done: $("lvlscene").classList.contains("crowd-done"),'
                ' left: lvlScene && lvlScene.left, n: lvlScene && lvlScene.crowd && lvlScene.crowd.total})')


@node_only
@pytest.mark.parametrize("theme,line", [("plain", "moved forward"), ("prison", "broke out")])
def test_tour_crowd_plays_a_small_then_a_big_crowd(tmp_path, theme, line):
    page = _tour_crowds(tmp_path, theme=theme)
    assert len(page["sceneLog"]) == 2 and page["crowdLog"][0] and page["crowdLog"][1]
    small, big = page["crowdLog"]
    assert len(small["prs"]) == 15 and small["line"] == "15 PRs " + line
    assert len(big["prs"]) == 250 and big["line"] == "250 PRs " + line
    assert small["prs"][:6] == ["0110", "0111", "0112", "0113", "0114", "0115"]   # the 6 new ones first
    # the 235 new ones walk first: #0116 up (0101-0115 were in the first crowd)
    assert big["prs"][:3] == ["0116", "0117", "0118"] and len(set(big["prs"])) == 250
    assert small["keys"] == big["keys"] == ["fresh", "n"]
    # one canvas draws them all: no DOM node per figure
    assert small["canvases"] == big["canvases"] == 1 and small["nodes"] == big["nodes"] < 40
    assert small["plan"]["cut"] is False and big["plan"]["cut"] is True
    # the second level is one higher: a faster release (and more rows on screen)
    assert big["plan"]["rate"] == small["plan"]["rate"] + 1
    starts = [r[0] for r in page["sceneLog"]]
    assert starts[1] - starts[0] == small["plan"]["sceneMs"] < 15000
    assert page["lvlLog"][-1][0] - starts[1] == big["plan"]["sceneMs"] == 31000
    assert page["previewShown"] is False and page["tourReplay"] is True   # the tour ended after both
    # and nothing is written: the tour samples never reach the stores
    assert "0101" not in json.dumps(page["session"]) and "0101" not in json.dumps(page["store"])


@node_only
def test_small_crowd_ends_with_the_line_and_big_crowd_fades_to_black_at_the_limit(tmp_path):
    line = _tour_crowds(tmp_path)["crowdLog"][0]["plan"]["lineAt"] * 1000
    at = -(-line // 250) * 250   # the first timer tick at or after lineAt

    def keys(s0, s1):
        return [{"js": _CROWD_STATE, "probe": True, "at": t} for t in
                (s0 + at - 250, s0 + at, s1 + 27750, s1 + 28000, s1 + 30500)]
    pr = [p[1] for p in _tour_crowds(tmp_path, keys)["probes"]]
    assert pr[0]["done"] is False and pr[1]["done"] is True and pr[1]["cut"] is False   # at lineAt: the line
    assert pr[2]["cut"] is False and pr[3]["cut"] is True and pr[3]["n"] == 250         # at 25 s of walking: to black
    assert pr[4]["cut"] is True and pr[4]["left"] == 500                                 # the line on black, then the end


@node_only
@pytest.mark.parametrize("skip", [{"key": "Escape"}, {"event": "click", "id": "lvlscene"}])
def test_tap_or_esc_skips_the_crowd_to_the_fade_and_line(tmp_path, skip):
    def keys(s0, s1):
        return [dict(skip, at=s1 + 6000), {"js": _CROWD_STATE, "probe": True, "at": s1 + 6000}]
    page = _tour_crowds(tmp_path, keys)
    pr = page["probes"][0][1]
    assert pr["cut"] is True and pr["n"] == 250 and pr["left"] == 3000
    starts = [r[0] for r in page["sceneLog"]]
    assert page["lvlLog"][-1][0] - starts[1] == 6000 + 3000   # skipped: 0.8 s to black, 2 s of the line (whole ticks)
    # the scene takes taps only while there is something to skip
    assert ".lvl-scene.crowd-done,.lvl-scene.crowd-cut{pointer-events:none}" in PAGE


@node_only
def test_outcomes_that_arrive_during_the_crowd_wait_and_play_in_order(tmp_path):
    def keys(s0, s1):
        return [{"js": "jbQueue.push.apply(jbQueue, tourEvents(state).slice(0, 2)); pumpJailbreak();", "at": s1 + 5000}]
    page = _tour_crowds(tmp_path, keys)
    starts = [r[0] for r in page["sceneLog"]]
    end = starts[1] + 31000
    late = [r for r in page["jbLog"] if r[0] > starts[1]]
    assert [r[1] for r in late] == ["0001", "0002"] and late[0][0] >= end


@node_only
def test_crowd_pauses_while_the_tab_is_hidden(tmp_path):
    def keys(s0, s1):
        return [{"event": "visibilitychange", "hidden": True, "at": s0 + 1000},
                {"event": "visibilitychange", "hidden": False, "at": s0 + 41000}]
    page = _tour_crowds(tmp_path, keys)
    starts = [r[0] for r in page["sceneLog"]]
    assert starts[1] - starts[0] == page["crowdLog"][0]["plan"]["sceneMs"] + 40000   # the scene clock stood still for the 40 s hidden
    js = _script()
    frame = re.search(r"^function crowdFrame\(.*?\n\}", js, re.S | re.M).group(0)
    assert "!document.hidden" in frame and "Math.min(100," in frame   # and so does the crowd clock


@node_only
def test_crowd_reduced_motion_is_one_still_frame_with_the_line(tmp_path):
    def keys(s0, s1):
        return [{"js": _CROWD_STATE, "probe": True, "at": s0}, {"key": "Escape", "at": s0 + 1000},
                {"js": _CROWD_STATE, "probe": True, "at": s0 + 1000}]
    page = _tour_crowds(tmp_path, keys, motion=False)
    pr = [p[1] for p in page["probes"]]
    assert pr[0]["done"] is True and pr[0]["left"] == 5000   # the line at once, the short scene
    assert pr[1]["cut"] is False                             # nothing to skip in a still frame
    red = PAGE[PAGE.index("@media (prefers-reduced-motion:reduce){"):]
    assert "  .crowd-line{opacity:1}" in red
    assert re.search(r"html\.sl-paused \.lvl-scene,html\.sl-paused \.lvl-scene \*\{animation-play-state:paused\}", PAGE)
    js = _script()
    start = re.search(r"^function startCrowd\(.*?\n\}", js, re.S | re.M).group(0)
    assert "if (reduced()) { crowdStill(s); return; }" in start   # drawn once, no frames


@node_only
def test_crowd_switch_is_off_by_default_and_only_in_the_tour(tmp_path):
    tour = render(tmp_path, _fixture(), NOW_DURING + "&jailbreak=tour", clock=80000)
    assert len(tour["sceneLog"]) == 1 and tour["crowdLog"] == [None]
    s = _fixture()
    live = render(tmp_path, s, NOW_DURING + "&crowd=on", state2=_level_up(s), clock=0, clock2=20000)
    assert len(live["sceneLog"]) == 1 and live["crowdLog"] == [None]   # the live screen ignores ?crowd=on
    js = _script()
    assert re.search(r'function crowdPreviewOn\(\) \{ return !!jbTour && params\.get\("crowd"\) === "on"; \}', js)
    # the live level-up path never sets a crowd
    level = re.search(r"^function renderLevel\(.*?\n\}", js, re.S | re.M).group(0)
    assert "lvlPendingCrowd" not in level


def test_state_schema_documents_moved_prs():
    doc = (Path(__file__).resolve().parents[1] / "docs" / "state-schema.md").read_text()
    assert "moved_prs" in doc and "No kind and no login" in doc


# ---------- searchlight ----------

def test_searchlight_is_prison_only_background_decoration():
    css = {m.group(1): m.group(2) for m in re.finditer(r"^([^{}\n]*\.searchlight[^{}\n]*)\{([^}]*)\}", PAGE, re.M)}
    assert css[".searchlight"] == "display:none"   # plain theme: none
    lit = css["html.prison .searchlight"]
    assert "z-index:-1" in lit and "pointer-events:none" in lit and "position:fixed" in lit
    assert "animation:sl-sweep 26s ease-in-out infinite alternate" in lit
    # off in the light theme and on the final-results screen, paused while hidden
    assert css["html.prison[data-theme=\"light\"] .searchlight,html.final .searchlight"] == "display:none"
    assert css["html.sl-paused .searchlight"] == "animation-play-state:paused"
    # the sweep animates transform only (no layout or paint per frame)
    frames = re.search(r"@keyframes sl-sweep\{(.*?)\}\n", PAGE).group(1)
    assert set(re.findall(r"([a-z-]+):", frames)) == {"transform"}
    # reduced motion stops every animation, the sweep included
    assert re.search(r"@media \(prefers-reduced-motion:reduce\)\{\s*\*\{transition:none !important;animation:none !important\}", PAGE)
    assert '<div class="searchlight" aria-hidden="true"></div>' in PAGE


@node_only
def test_searchlight_pauses_while_the_tab_is_hidden(tmp_path):
    s = _fixture()
    q = NOW_DURING + "&theme=prison"
    hidden = render(tmp_path, s, q, keys=[{"event": "visibilitychange", "hidden": True}])
    assert hidden["pageError"] is None and hidden["slPaused"] is True
    back = render(tmp_path, s, q, keys=[{"event": "visibilitychange", "hidden": True},
                                       {"event": "visibilitychange", "hidden": False}])
    assert back["slPaused"] is False


# ---------- sound ----------

@node_only
def test_sound_is_off_by_default_and_makes_no_audio_context_before_a_gesture(tmp_path):
    s = _fixture()
    page = render(tmp_path, s, NOW_DURING, audio="run")
    assert page["pageError"] is None
    assert page["sndState"] == "off" and page["audio"]["created"] == 0
    # A saved "on" still waits for a gesture, and the button says it is blocked.
    saved = render(tmp_path, s, NOW_DURING, store={"prp-sound": "1"}, audio="run")
    assert saved["sndState"] == "blocked" and saved["audio"]["created"] == 0
    # With sound off a Jail Break makes no sound and no context.
    quiet = render(tmp_path, s, NOW_DURING, keys=[{"key": "j"}], audio="run")
    assert quiet["jbHidden"] is False and quiet["audio"]["created"] == 0


@node_only
def test_sound_s_key_turns_it_on_and_jailbreak_plays_square_waves(tmp_path):
    s = _fixture()
    s["feed"][0]["kind"] = "merged_after_review"   # the full jail break sound
    page = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}, {"key": "j"}], audio="run")
    assert page["pageError"] is None and page["jbHidden"] is False
    assert page["store"]["prp-sound"] == "1" and page["sndState"] == "on"
    a = page["audio"]
    assert a["created"] == 1 and a["volume"] == 0.05
    assert a["osc"] and all(o["type"] == "square" for o in a["osc"])
    freqs = [f for o in a["osc"] for f in o["freqs"]]
    assert 1500 in freqs                    # alarm bell
    assert 600 in freqs and 1200 in freqs   # siren sweep
    assert 140 in freqs and 55 in freqs     # landing thud
    assert a["noise"] > 0                   # footsteps
    # S again turns it off, stops what plays and remembers the choice.
    off = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}, {"key": "j"}, {"key": "s"}], audio="run")
    assert off["store"]["prp-sound"] == "0" and off["sndState"] == "off" and off["audio"]["stopped"] > 0
    # A saved "on" that is blocked: S lets the audio start, it does not turn it off.
    unblock = render(tmp_path, s, NOW_DURING, store={"prp-sound": "1"}, keys=[{"key": "s"}], audio="run")
    assert unblock["sndState"] == "on" and unblock["store"]["prp-sound"] == "1" and unblock["audio"]["created"] == 1
    # Any other key also lets a saved "on" start.
    other = render(tmp_path, s, NOW_DURING, store={"prp-sound": "1"}, keys=[{"key": "x"}], audio="run")
    assert other["sndState"] == "on" and other["audio"]["created"] == 1
    # Not while typing, and not with a modifier.
    typing = render(tmp_path, s, NOW_DURING, keys=[{"key": "s", "tag": "input"}, {"key": "s", "ctrl": True}], audio="run")
    assert typing["sndState"] == "off" and typing["audio"]["created"] == 0


@node_only
def test_sound_shows_blocked_when_the_browser_keeps_audio_suspended(tmp_path):
    s = _fixture()
    page = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}, {"key": "j"}], audio="blocked")
    assert page["pageError"] is None
    assert page["sndState"] == "blocked" and page["audio"]["resumed"] >= 1
    assert page["audio"]["osc"] == []   # nothing is scheduled on a suspended context
    # Still blocked: the next S turns it off, so it can never get stuck on.
    again = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}, {"key": "s"}], audio="blocked")
    assert again["sndState"] == "off" and again["store"]["prp-sound"] == "0"
    # A saved "on": the first S tries to start it, the second turns it off.
    saved = render(tmp_path, s, NOW_DURING, store={"prp-sound": "1"}, keys=[{"key": "s"}], audio="blocked")
    assert saved["sndState"] == "blocked" and saved["store"]["prp-sound"] == "1"
    saved2 = render(tmp_path, s, NOW_DURING, store={"prp-sound": "1"}, keys=[{"key": "s"}, {"key": "s"}], audio="blocked")
    assert saved2["sndState"] == "off" and saved2["store"]["prp-sound"] == "0"
    # No Web Audio at all: no error, the button says so, and S still turns it off.
    none = render(tmp_path, s, NOW_DURING, keys=[{"key": "s"}, {"key": "j"}])
    assert none["pageError"] is None and none["sndState"] == "unsupported"
    none_off = render(tmp_path, s, NOW_DURING, store={"prp-sound": "1"}, keys=[{"key": "x"}, {"key": "s"}])
    assert none_off["sndState"] == "off" and none_off["store"]["prp-sound"] == "0"


@node_only
@pytest.mark.parametrize("value,saved,expect", [
    ("on", None, "1"), ("1", "0", "1"), ("ON", None, "1"),
    ("off", "1", "0"), ("0", "1", "0"),
    ("maybe", "1", "1"), ("toString", None, None), ("", "1", "1"),
])
def test_sound_url_switch_sets_and_saves_without_starting_audio(tmp_path, value, saved, expect):
    # ?sound=on|1|off|0 is the S key for a tablet: it sets and saves the choice,
    # never makes an AudioContext; other values leave the saved choice alone.
    store = {"prp-sound": saved} if saved is not None else {}
    page = render(tmp_path, _fixture(), NOW_DURING + "&sound=" + value, store=store, audio="run")
    assert page["pageError"] is None and page["audio"]["created"] == 0
    assert page["store"].get("prp-sound") == expect
    assert page["sndState"] == ("blocked" if expect == "1" else "off")


@node_only
def test_sound_a_tap_anywhere_starts_the_audio(tmp_path):
    q = NOW_DURING + "&sound=on"
    for event in ("pointerdown", "touchend", "click"):
        page = render(tmp_path, _fixture(), q, keys=[{"event": event}], audio="run")
        assert page["audio"]["created"] == 1 and page["sndState"] == "on", event
    # A suspended context (iOS): the tap resumes it and plays a 1-sample silent buffer.
    ios = render(tmp_path, _fixture(), q, keys=[{"event": "touchend"}], audio="blocked")
    assert ios["audio"]["created"] == 1 and ios["audio"]["resumed"] >= 1 and ios["audio"]["silent"] >= 1
    # A tap on the speaker button is left to the button (it must not unlock, then toggle off).
    btn = render(tmp_path, _fixture(), q, keys=[{"event": "pointerdown", "tag": "sndbtn"}], audio="run")
    assert btn["audio"]["created"] == 0 and btn["sndState"] == "blocked"
    # Sound off: a tap makes no context.
    off = render(tmp_path, _fixture(), NOW_DURING, keys=[{"event": "touchend"}], audio="run")
    assert off["audio"]["created"] == 0 and off["sndState"] == "off"
    # The final-results screen: no context from a tap either.
    fin = render(tmp_path, _after(), "now=2026-12-11T23:20:00Z&sound=on", keys=[{"event": "touchend"}], audio="run")
    assert fin["final"] is True and fin["audio"]["created"] == 0


def test_sound_button_is_a_44px_tap_target():
    css = re.search(r"\.sndbtn\{[^}]*\}", PAGE).group(0)
    assert "width:44px" in css and "height:44px" in css


@node_only
def test_sound_never_plays_on_the_final_results_screen(tmp_path):
    page = render(tmp_path, _after(), "now=2026-12-11T23:20:00Z", store={"prp-sound": "1"},
                  keys=[{"key": "x"}, {"key": "j"}, {"key": "s"}], audio="run")
    assert page["pageError"] is None and page["final"] is True and page["jbHidden"] is True
    # No context there, and S does nothing (its button is hidden).
    assert page["audio"]["created"] == 0 and page["sndState"] == "blocked" and page["store"]["prp-sound"] == "1"


def test_demo_live_event_appends_valid_jailbreak_without_logins():
    from datetime import datetime, timezone
    from pr_prison.web.demo import _append_live_event
    s = build_demo_state("during")
    before_pts = s["windows"]["room"]["levels"]["points"]
    _append_live_event(s, 0, datetime(2026, 12, 11, 21, 6, tzinfo=timezone.utc))
    top = s["feed"][0]
    assert top["number"] == 5661 and top["kind"] == "merged_after_review"
    assert top["warden_avatar"].startswith("https://avatars.githubusercontent.com/u/")
    assert s["windows"]["room"]["levels"]["points"] > before_pts
    text = json.dumps(s)
    for key in ('"login"', '"author_login"', '"reviewer_login"', '"attendee"', '"name"'):
        assert key not in text
