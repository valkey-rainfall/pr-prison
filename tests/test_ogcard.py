"""Link-preview card (pr_prison/ogcard.py) and its place in build-site."""

import io
import json
import random
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pr_prison import ogcard
from pr_prison.config import build_config
from pr_prison.ogcard import card_view, drop_spikes, nice_step, pick_window, tight_axis, x_ticks
from pr_prison.site import CARD_FILE, SITE_FILES, build_site, page_html, publish_pages, root_relative_urls

Image = pytest.importorskip("PIL.Image")

FIXTURE = Path(__file__).parent / "fixtures" / "demo_state.json"
URL = "https://valkey-rainfall.github.io/pr-prison/"


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def iso(t):
    return t.isoformat().replace("+00:00", "Z")


def demo(**extra):
    s = json.loads(FIXTURE.read_text())
    s.update(extra)
    return s


def png_size(data):
    return Image.open(io.BytesIO(data)).size


# --- numbers -----------------------------------------------------------------

class TestAxis:
    @pytest.mark.parametrize("raw,step", [(0.3, 0.5), (1, 1), (1.5, 2), (3, 5), (7, 10), (10.75, 20), (43, 50)])
    def test_nice_step(self, raw, step):
        assert nice_step(raw) == pytest.approx(step)

    def test_live_room_range(self):
        assert tight_axis([241, 234, 267, 235]) == (220, 280, 20)    # mockup round 2, test_room

    def test_flat_series_gets_at_least_5_each_side(self):
        assert tight_axis([240, 240]) == (235, 245, 5)

    def test_never_below_zero(self):
        lo, hi, step = tight_axis([0, 2])
        assert lo == 0 and hi > 2


def samples(*pairs):
    """Court samples from (reviewer, author) pairs, 10 minutes apart."""
    t0 = utc(2026, 12, 8)
    return [{"t": iso(t0 + timedelta(minutes=10 * i)), "reviewer": r, "author": a} for i, (r, a) in enumerate(pairs)]


def kept(series):
    return [(p["reviewer"], p["author"]) for p in drop_spikes(series)]


class TestSpikes:
    def test_one_sample_round_trip_is_dropped(self):
        # Dec 7 06:08Z: 28 PRs author -> reviewer and back at the next poll
        assert kept(samples((241, 117), (270, 89), (237, 118))) == [(241, 117), (237, 118)]
        assert kept(samples((240, 100), (228, 112), (241, 101))) == [(240, 100), (241, 101)]   # the other way

    def test_reviewer_alone_moving_is_not_a_spike(self):
        assert kept(samples((240, 100), (260, 100), (240, 100))) == [(240, 100), (260, 100), (240, 100)]

    def test_courts_moving_the_same_way_is_not_a_spike(self):
        assert kept(samples((240, 100), (260, 120), (240, 100))) == [(240, 100), (260, 120), (240, 100)]

    def test_below_the_threshold_stays(self):
        assert len(kept(samples((240, 100), (249, 91), (240, 100)))) == 3

    def test_at_the_threshold_is_dropped(self):
        m = ogcard.SPIKE_MIN
        assert m == 10    # the page's SPIKE_MIN
        assert len(kept(samples((240, 100), (240 + m, 100 - m), (240, 100)))) == 2

    def test_neighbours_as_far_apart_as_the_excursion_stay(self):
        assert len(kept(samples((240, 100), (260, 80), (250, 90)))) == 3      # gap 10 = excursion 10
        assert len(kept(samples((240, 100), (265, 75), (250, 90)))) == 2      # gap 10 < excursion 15

    def test_of_two_adjacent_spikes_only_a_strictly_larger_one_goes(self):
        # Dec 8 19:09Z / 19:19Z: 250 then 267 between 239 and 236
        two = samples((239, 120), (250, 109), (267, 92), (236, 123), (236, 123))
        # 250 is no spike (between 239 and 267); 267 sticks out 17 with a neighbour gap of 14
        assert kept(two) == [(239, 120), (250, 109), (236, 123), (236, 123)]
        even = samples((240, 100), (260, 80), (240, 100), (260, 80), (240, 100))
        assert len(kept(even)) == 5     # three spike shapes of 20 in a row: none is strictly larger
        tie = samples((240, 100), (260, 80), (280, 60), (240, 100))
        assert len(kept(tie)) == 4

    def test_first_and_last_sample_stay(self):
        assert len(kept(samples((270, 80), (240, 110), (240, 110), (270, 80)))) == 4
        assert drop_spikes([]) == [] and len(kept(samples((5, 5)))) == 1

    @pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
    def test_same_samples_as_the_page(self, tmp_path):
        """drop_spikes keeps exactly the samples dropSpikes() in index.html
        keeps, on random walks with round-trip spikes put in."""
        html = page_html()
        js = [re.search(r"^function num\(.*$", html, re.M).group(0),
              re.search(r"^var SPIKE_MIN = .*$", html, re.M).group(0),
              re.search(r"^function dropSpikes\(series\) \{.*?^\}$", html, re.M | re.S).group(0)]
        rng = random.Random(7)
        cases = []
        for _ in range(300):
            r, a, s = 240, 110, []
            for _ in range(rng.randint(0, 12)):
                r, a = r + rng.randint(-3, 3), a + rng.randint(-3, 3)
                k = rng.choice([0, 0, 0, 8, 10, 12, 20, 28])
                s.append((r + k, a - k) if rng.random() < 0.5 else (r - k, a + k))
            cases.append(samples(*s))
        (tmp_path / "cases.json").write_text(json.dumps(cases))
        (tmp_path / "run.js").write_text("\n".join(js) + """
var cases = JSON.parse(require("fs").readFileSync(process.argv[2], "utf8"));
console.log(JSON.stringify(cases.map(function (s) { return dropSpikes(s).map(function (p) { return p.t; }); })));
""")
        out = subprocess.run(["node", str(tmp_path / "run.js"), str(tmp_path / "cases.json")], check=True,
                             capture_output=True, text=True).stdout
        page = json.loads(out)
        mine = [[p["t"] for p in drop_spikes(s)] for s in cases]
        assert mine == page
        assert sum(len(s) for s in cases) > sum(len(k) for k in mine)    # some spikes were dropped

    def test_missing_author_reads_as_zero(self):
        s = samples((241, 117), (270, 89), (237, 118))
        del s[1]["author"]
        assert len(drop_spikes(s)) == 2     # 0 authors sticks out: the page drops it too


class TestWindowChoice:
    def state(self, now, room_window="room"):
        return {"data_as_of": iso(now), "room_window": room_window, "windows": {
            "room": {"start": "2026-12-11T19:00:00Z", "end": "2026-12-11T23:00:00Z"},
            "test_room": {"start": "2026-12-08T16:00:00Z", "end": "2026-12-09T16:00:00Z"},
            "global": {"start": "2026-12-06T10:00:00Z", "end": "2026-12-14T12:00:00Z"}}}

    @pytest.mark.parametrize("now,room_window,key", [
        (utc(2026, 12, 11, 18, 59), "room", "global"),
        (utc(2026, 12, 11, 19, 0), "room", "room"),
        (utc(2026, 12, 12, 1, 59), "room", "room"),       # 3 h hold after the end, as the page
        (utc(2026, 12, 12, 2, 0), "room", "global"),
        (utc(2026, 12, 8, 20, 0), "test_room", "test_room"),
        (utc(2026, 12, 8, 20, 0), None, "global"),
    ])
    def test_auto_view(self, now, room_window, key):
        s = self.state(now, room_window)
        assert pick_window(s, now)[0] == key


class TestXTicks:
    def test_four_hour_room_ticks_every_hour(self):
        ticks = x_ticks(utc(2026, 12, 11, 19), utc(2026, 12, 11, 23))
        assert [label for _, label in ticks] == ["11am", "12pm", "1pm", "2pm", "3pm"]

    def test_test_window_every_6_hours(self):
        ticks = x_ticks(utc(2026, 12, 8, 16), utc(2026, 12, 9, 16))
        assert [label for _, label in ticks] == ["8am", "2pm", "8pm", "2am", "8am"]

    def test_world_week_midnights_pt_every_other_label(self):
        ticks = x_ticks(utc(2026, 12, 6, 10), utc(2026, 12, 14, 12))
        assert [label for _, label in ticks][:4] == ["Mon 7", "", "Wed 9", ""]
        assert all(t.astimezone(ogcard.PT).hour == 0 for t, _ in ticks)


class TestView:
    def test_room_view_from_the_demo(self):
        v = card_view(demo(review_rounds=None))
        assert v["window"] == "room" and v["status"] == "Room live" and v["as_of"] == "as of 13:05 PT"
        assert v["big"] == demo()["windows"]["room"]["courts"]["now"]["reviewer"]

    def test_reviews_line_words(self):
        s = demo()
        s["windows"]["room"]["review_rounds"] = 24
        assert card_view(s)["reviews_line"] == "24 reviews given in the room"
        s["windows"]["room"]["review_rounds"] = 1
        assert card_view(s)["reviews_line"] == "1 review given in the room"
        s["windows"]["test_room"] = dict(s["windows"]["room"], review_rounds=3)
        s["room_window"] = "test_room"
        assert card_view(s)["reviews_line"] == "3 reviews given in this test run"
        s["data_as_of"] = "2026-12-12T09:00:00Z"
        v = card_view(s)
        assert v["window"] == "global" and v["reviews_line"] is None     # the demo world has no review_rounds
        s["windows"]["global"]["review_rounds"] = 96
        assert card_view(s)["reviews_line"] == "96 reviews given this week"
        assert card_view(s)["status"] == "World week, Dec 7 to 13"

    def test_missing_review_rounds_hides_the_line(self):
        v = card_view(demo())
        assert "review_rounds" not in demo()["windows"]["room"] and v["reviews_line"] is None

    def test_after_the_room_shows_the_count_at_the_end(self):
        s = demo(data_as_of="2026-12-12T00:00:00Z")
        w = s["windows"]["room"]
        w["courts"]["series"].append(dict(w["courts"]["series"][-1], t=w["end"], reviewer=111))
        w["courts"]["series"].append(dict(w["courts"]["series"][-1], t="2026-12-11T23:30:00Z", reviewer=5))
        v = card_view(s)
        assert v["phase"] == "after" and v["status"] == "Room final" and v["big"] == 111


# --- drawing: never crashes --------------------------------------------------

def strip_window(s, key, **fields):
    s["windows"][key] = {k: v for k, v in s["windows"][key].items() if k in ("start", "end")} | fields
    return s


@pytest.mark.parametrize("make", [
    lambda: demo(),
    lambda: strip_window(demo(), "room", courts={"now": {"reviewer": 5}}),                    # no series
    lambda: strip_window(demo(), "room"),                                                      # no courts, no levels
    lambda: strip_window(demo(data_as_of="2026-12-05T00:00:00Z"), "global"),                  # world before
    lambda: demo(data_as_of="2026-12-20T00:00:00Z"),                                           # world after
    lambda: demo(data_as_of="2026-12-12T00:00:00Z"),                                           # room final
])
def test_card_is_1200x630_for_odd_states(make):
    assert png_size(ogcard.render_png(card_view(make()))) == (1200, 630)


def test_card_with_four_digit_count_and_reviews_line():
    s = demo()
    s["windows"]["room"]["courts"]["now"]["reviewer"] = 12345
    s["windows"]["room"]["review_rounds"] = 1234
    assert png_size(ogcard.render_png(card_view(s))) == (1200, 630)


def test_missing_font_falls_back_and_says_so(monkeypatch):
    monkeypatch.setattr(ogcard, "FONT_FILES", {False: ("/nope.ttf",), True: ("/nope-bold.ttf",)})
    assert png_size(ogcard.render_png(card_view(demo()))) == (1200, 630)
    assert "fallback" in ogcard.font_source()


def test_font_source_names_the_file():
    found = [p for p in ogcard.FONT_FILES[False] if Path(p).is_file()]
    if not found:
        pytest.skip("no DejaVu Sans file on this host")
    assert ogcard._load_font(34, False, ("/nope.ttf", found[0]))[1] == found[0]
    assert found[0] in ogcard.font_source()


def draw():
    from PIL import ImageDraw
    return ImageDraw.Draw(Image.new("RGB", (10, 10)))


@pytest.mark.parametrize("status", [
    "World week ended, Dec 7 to 13", "World week from Dec 14 to 20", "World week ended, Dec 30 to Jan 3",
    "World week, Dec 7 to 13", "Test run final", "Room live"])
def test_status_box_ends_before_as_of(status):
    view = dict(card_view(demo()), status=status, as_of="as of 23:59 PT")
    size, box_end, asof_x = ogcard.header_layout(draw(), view)
    assert box_end + ogcard.AS_OF_GAP <= asof_x
    assert size == 34 or status.startswith("World week ")    # short labels keep their size
    assert png_size(ogcard.render_png(view)) == (1200, 630)


def test_sub_line_fits_the_left_column_with_4_digit_numbers():
    s = demo()
    w = s["windows"]["room"]
    w["courts"]["now"] = dict(w["courts"]["now"], reviewer=1904, author=1656)
    w["courts"]["series"][0] = dict(w["courts"]["series"][0], t=w["start"], reviewer=1904)
    view = card_view(s)
    assert "of " in view["sub"] and "1904 at" in view["sub"]
    d = draw()
    size = ogcard.fit_size(d, view["sub"], 34, 430)
    assert size < 34 and ogcard._width(d, view["sub"], ogcard._font(size)) <= 430
    assert png_size(ogcard.render_png(view)) == (1200, 630)


def test_build_logs_the_font_it_used(tmp_path, capsys):
    build(tmp_path, demo())
    assert "pr-prison: og card font: " in capsys.readouterr().err


def test_tag_errors_are_caught_too(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("tags broke")

    monkeypatch.setattr(ogcard, "head_tags", boom)
    out, html, state = build(tmp_path, demo())
    assert html == page_html() and not (out / CARD_FILE).exists()
    assert "tags broke" in state["errors"][-1]["error"]


def test_card_view_refuses_a_state_without_times():
    with pytest.raises(ValueError):
        card_view({"windows": {}})


# --- head tags and build-site --------------------------------------------------

def build(tmp_path, state, **kw):
    out = tmp_path / "site"
    build_site(out, json.dumps(state), environ={}, **kw)
    return out, (out / "index.html").read_text(), json.loads((out / "state.json").read_text())


def test_build_writes_the_card_and_absolute_tags(tmp_path):
    out, html, state = build(tmp_path, demo(), site_url=URL)
    assert sorted(p.name for p in out.iterdir()) == sorted(SITE_FILES)
    assert png_size((out / CARD_FILE).read_bytes()) == (1200, 630)
    head = html[:html.index("</head>")]
    for tag in ('property="og:title"', 'property="og:description"', 'property="og:type" content="website"',
                f'property="og:url" content="{URL}"',
                f'property="og:image" content="{URL}og.png?v=20261211T210500Z"',
                'property="og:image:width" content="1200"', 'property="og:image:height" content="630"',
                'property="og:image:alt"', 'name="twitter:card" content="summary_large_image"'):
        assert tag in head, tag
    assert root_relative_urls(html) == [] and state["errors"] == demo()["errors"]
    assert html.replace("".join(line + "\n" for line in html.split("\n") if line.startswith("<meta property=\"og:")
                                or line.startswith("<meta name=\"twitter:")), "") == page_html()


def test_tag_text_is_escaped(tmp_path):
    _, html, _ = build(tmp_path, demo(primary_repo='o/"x"<b>&'))
    assert '"x"<b>' not in html and "&quot;x&quot;&lt;b&gt;&amp;" in html


def test_draw_error_skips_the_image_and_logs_it(tmp_path):
    out = tmp_path / "site"
    build_site(out, json.dumps(demo()), environ={})
    assert (out / CARD_FILE).exists()

    def broken(view):
        raise RuntimeError("no freetype")

    _, html, state = build(tmp_path, demo(), render=broken)
    assert not (out / CARD_FILE).exists()                       # no stale card from the last build
    assert 'property="og:image"' not in html and 'content="summary"' in html and 'property="og:title"' in html
    assert state["errors"][-1]["what"] == "og card" and "no freetype" in state["errors"][-1]["error"]


def test_bad_numbers_skip_card_and_tags_but_publish_the_page(tmp_path):
    s = demo()
    s["data_as_of"], s["generated_at"] = "not a time", None
    out, html, state = build(tmp_path, s)
    assert html == page_html() and not (out / CARD_FILE).exists()
    assert state["errors"][-1]["what"] == "og card"


def test_publish_without_a_card(tmp_path):
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    s = demo()
    s["data_as_of"], s["generated_at"] = "not a time", None
    out, _, _ = build(tmp_path, s)
    publish_pages(out, str(bare), environ={})
    files = subprocess.run(["git", "ls-tree", "--name-only", "gh-pages"], cwd=bare, check=True,
                           capture_output=True, text=True).stdout.split()
    assert sorted(files) == ["index.html", "state.json"]


def test_site_url_config():
    base = {"repos": {"primary": "o/core"}}
    assert build_config(base).site_url == URL
    assert build_config(dict(base, site_url="https://x.example/p")).site_url == "https://x.example/p/"
    for bad in ("http://x.example/", "https://x.example/\" onload=", "/pr-prison/"):
        with pytest.raises(ValueError, match="site_url"):
            build_config(dict(base, site_url=bad))
