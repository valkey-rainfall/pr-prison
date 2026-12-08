"""Link-preview card: og.png (1200x630) and the og/twitter head tags.

Built from state.json only (never config or env), so it shows what the
page shows. Group numbers only: no names, no logins, no assignments.

The card shows the window the page's automatic view shows: the room
window (test_room during a test run) while it runs and for FINAL_HOLD
after it ends, else the world week (windows.global). On it: the number
of open PRs waiting for a reviewer, "of N open, M at start", a step
chart of that number over the window, and one line with the review
rounds given in the window (windows.<w>.review_rounds; the line is
hidden when a state has no such field).

card_view() is pure and does the numbers; render_png() draws with
Pillow, imported only there, so a missing Pillow costs the image, not
the site.
"""

from __future__ import annotations

import functools
import io
import math
import re
from datetime import datetime, timedelta, timezone

WIDTH, HEIGHT = 1200, 630
FINAL_HOLD = timedelta(hours=3)   # the page keeps the room view this long after the room ends
START_SLACK = timedelta(minutes=30)   # a first sample this close to the start is the "at start" count

# One-sample whose-turn spikes (reports/court-spikes.md), the same rule as
# dropSpikes() in web/index.html: sample i (never the first or last) is
# hidden when, against both neighbours, the reviewer court sticks out by
# at least SPIKE_MIN one way and the author court by at least SPIKE_MIN
# the other way, and the neighbours differ from each other (the larger of
# the reviewer and author gaps) by less than that excursion. Of two
# adjacent spike-shaped samples only a strictly larger one is hidden.
# Keep SPIKE_MIN equal to the page's.
SPIKE_MIN = 10

try:
    from zoneinfo import ZoneInfo
    PT = ZoneInfo("America/Los_Angeles")
except Exception:   # no tz database: December is PST
    PT = timezone(timedelta(hours=-8))

COURT_KEYS = ("reviewer", "author", "tsc", "merge_ready", "possibly_abandoned", "draft")


def _ts(text):
    if not isinstance(text, str):
        return None
    try:
        t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _pt(t):
    return t.astimezone(PT)


def hm(t):
    return _pt(t).strftime("%H:%M")


def h12(t):
    p = _pt(t)
    return f"{p.hour % 12 or 12}{'am' if p.hour < 12 else 'pm'}"


def week_short(start, end):
    """The page's week label, shortened: first day at UTC+14, last day at
    UTC-12 ("Dec 7 to 13", "Dec 30 to Jan 3")."""
    a = (start + timedelta(hours=14)).astimezone(timezone.utc)
    b = (end - timedelta(hours=12, microseconds=1)).astimezone(timezone.utc)
    left = f"{a:%b} {a.day}"
    return f"{left} to {b.day}" if (a.year, a.month) == (b.year, b.month) else f"{left} to {b:%b} {b.day}"


def drop_spikes(series):
    """Court samples ({reviewer, author, ...}) without one-sample spikes
    (see SPIKE_MIN). A missing count reads as 0, as on the page."""
    def c(p, k):
        return _num(p.get(k)) or 0

    def out(a, p, b, k):   # how far p sticks out above (+) or below (-) both neighbours
        d1, d2 = c(p, k) - c(a, k), c(p, k) - c(b, k)
        return (1 if d1 > 0 else -1) * min(abs(d1), abs(d2)) if d1 * d2 > 0 else 0

    size = [0] * len(series)
    for i in range(1, len(series) - 1):
        a, p, b = series[i - 1], series[i], series[i + 1]
        r, u = out(a, p, b, "reviewer"), out(a, p, b, "author")
        ex = min(abs(r), abs(u))
        gap = max(abs(c(b, "reviewer") - c(a, "reviewer")), abs(c(b, "author") - c(a, "author")))
        if r * u < 0 and ex >= SPIKE_MIN and gap < ex:
            size[i] = ex

    def drop(i):
        return 0 < i < len(series) - 1 and size[i] > 0 and size[i - 1] < size[i] and size[i + 1] < size[i]

    return [p for i, p in enumerate(series) if not drop(i)]


def nice_step(raw):
    """1, 2 or 5 times a power of ten, at least raw (raw > 0)."""
    p = 10 ** math.floor(math.log10(raw))
    f = raw / p
    return (1 if f <= 1 else 2 if f <= 2 else 5 if f <= 5 else 10) * p


def tight_axis(values):
    """(lo, hi, step): a nice range around min..max with 15% padding (at
    least 5) on each side, about 4 steps, never below 0."""
    lo, hi = min(values), max(values)
    pad = max((hi - lo) * 0.15, 5)
    step = nice_step((hi - lo + 2 * pad) / 4)
    return max(0, math.floor((lo - pad) / step) * step), math.ceil((hi + pad) / step) * step, step


def x_ticks(start, end):
    """[(t, label)]: every hour for a window up to 8 h, every 6 h up to 2
    days, else each midnight PT with a label every other day."""
    span = end - start
    out = []
    if span <= timedelta(days=2):
        step = timedelta(hours=1 if span <= timedelta(hours=8) else 6)
        t = start
        while t <= end:
            out.append((t, h12(t)))
            t += step
        return out
    day = _pt(start).date()
    while True:
        midnight = datetime(day.year, day.month, day.day, tzinfo=PT)
        if midnight > end:
            return out
        if midnight >= start:
            out.append((midnight, f"{midnight:%a} {day.day}" if len(out) % 2 == 0 else ""))
        day += timedelta(days=1)


def pick_window(state, now):
    """(window key, block, kind): kind "room", "test" or "world"."""
    windows = state.get("windows") or {}
    name = "test_room" if state.get("room_window") == "test_room" and windows.get("test_room") else "room"
    room = windows.get(name) or {}
    rs, re_ = _ts(room.get("start")), _ts(room.get("end"))
    if rs and re_ and rs <= now < re_ + FINAL_HOLD:
        return name, room, "test" if name == "test_room" else "room"
    return "global", windows.get("global") or {}, "world"


def card_view(state):
    """Everything the card and the head tags show, from state only."""
    now = _ts(state.get("data_as_of")) or _ts(state.get("generated_at"))
    if now is None:
        raise ValueError("state has no data_as_of or generated_at")
    key, w, kind = pick_window(state, now)
    start, end = _ts(w.get("start")), _ts(w.get("end"))
    if start is None or end is None or end <= start:
        raise ValueError(f"window {key} has no valid start and end")
    phase = "before" if now < start else "after" if now >= end else "during"
    courts = w.get("courts") or {}
    samples = sorted((p for p in courts.get("series") or [] if isinstance(p, dict) and _ts(p.get("t"))
                      and _num(p.get("reviewer")) is not None), key=lambda p: _ts(p["t"]))
    series = [(_ts(p["t"]), int(p["reviewer"])) for p in samples]
    counts = courts.get("now") or {}
    if phase == "after":
        # courts.now keeps moving after the end; the count at the end is the last sample
        ended = [p for p in courts.get("series") or [] if isinstance(p, dict) and (_ts(p.get("t")) or now) <= end]
        if ended:
            counts = ended[-1]
    big = _num(counts.get("reviewer"))
    total = sum(_num(counts.get(k)) or 0 for k in COURT_KEYS) if big is not None else None
    first = series[0][1] if series and series[0][0] - start < START_SLACK else None
    sub = "" if total is None else f"of {total} open"
    if first is not None:
        sub += f", {first} at {hm(start)}" if kind != "world" else f", {first} at start"

    test = kind == "test"
    if kind == "world":
        status = {"before": "World week from ", "after": "World week ended, "}.get(phase, "World week, ")
        status += week_short(start, end)
        rev_word = "this week"
    else:
        status = ("Test run " if test else "Room ") + {"before": "soon", "during": "live", "after": "final"}[phase]
        rev_word = "in this test run" if test else "in the room"
    rounds = _num(w.get("review_rounds"))
    assigned = courts.get("scope_id") == "assigned"
    shown = [(_ts(p["t"]), int(p["reviewer"])) for p in drop_spikes(samples)]
    return {
        "window": key, "kind": kind, "phase": phase, "now": now, "start": start, "end": end,
        "status": status, "as_of": f"as of {hm(now)} PT",
        "big": big, "big_label": ("assigned open PRs" if assigned else "open PRs") + " waiting for a reviewer",
        "sub": sub, "series": shown, "axis": tight_axis([v for _, v in shown]) if shown else None,
        "review_rounds": None if rounds is None else int(rounds),
        "reviews_line": None if rounds is None else
        f"{int(rounds)} review{'' if rounds == 1 else 's'} given {rev_word}",
        "repo": state.get("primary_repo") or "",
    }


# --- head tags ----------------------------------------------------------------

def version_tag(state):
    """Compact data_as_of ("20261208T204903Z") for the image URL, so a
    preview cache fetches the new card after each build."""
    return re.sub(r"[^0-9A-Za-z]", "", str(state.get("data_as_of") or state.get("generated_at") or ""))


def describe(view):
    """(title, description, image alt) as plain text."""
    big = "-" if view["big"] is None else str(view["big"])
    title = f"PR Prison: {big} {view['big_label']}"
    where = f" in {view['repo']}" if view["repo"] else ""
    desc = f"{big} {view['big_label']}{where}" + (f" ({view['sub']})" if view["sub"] else "") + f", {view['as_of']}."
    desc += f" {view['status']}" + (f": {view['reviews_line']}." if view["reviews_line"] else ".")
    alt = f"PR Prison card: {big} {view['big_label']}, with a chart of that number over the window. {view['status']}."
    return title, desc, alt


def head_tags(view, page_url, image_url=None):
    """The og/twitter meta tags; image tags only when the image exists."""
    from html import escape
    title, desc, alt = describe(view)
    tags = [("property", "og:type", "website"), ("property", "og:title", title),
            ("property", "og:description", desc), ("property", "og:url", page_url)]
    if image_url:
        tags += [("property", "og:image", image_url), ("property", "og:image:width", str(WIDTH)),
                 ("property", "og:image:height", str(HEIGHT)), ("property", "og:image:alt", alt),
                 ("name", "twitter:card", "summary_large_image")]
    else:
        tags.append(("name", "twitter:card", "summary"))
    return "".join(f'<meta {a}="{escape(k)}" content="{escape(v)}">\n' for a, k, v in tags)


# --- drawing --------------------------------------------------------------------

BG, PANEL, PANEL2, LINE, GRID = "#0b0f17", "#151c28", "#1e2737", "#66738a", "#2c3647"
TEXT, MUTED, REV = "#f2f5f9", "#c3cdda", "#f5b942"
FONT_FILES = {
    False: ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
            "DejaVuSans.ttf"),
    True: ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
           "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf"),
}
S = 2   # drawn at 2x and scaled down, for smooth lines and text


def _font(size, bold=False):
    """DejaVu Sans (on ubuntu-latest), else Pillow's own font. Never raises
    for a missing font file."""
    return _load_font(size, bold, FONT_FILES[bold])[0]


@functools.lru_cache(maxsize=64)
def _load_font(size, bold, paths):
    """(font, where it came from) for the first path that loads."""
    from PIL import ImageFont
    for path in paths:
        try:
            font = ImageFont.truetype(path, int(size * S))
        except OSError:
            continue
        return font, getattr(font, "path", None) or path
    try:
        return ImageFont.load_default(int(size * S)), "Pillow built-in font (fallback)"
    except TypeError:   # Pillow < 10.1
        return ImageFont.load_default(), "Pillow built-in bitmap font (fallback)"


def font_source():
    """Which font files the card uses, for the build log."""
    return f"{_load_font(34, False, FONT_FILES[False])[1]}; bold {_load_font(34, True, FONT_FILES[True])[1]}"


def fit_size(draw, text, size, width, bold=False, smallest=10):
    """The largest size up to `size`, in steps of 2, at which text fits in width."""
    while size > smallest and _width(draw, text, _font(size, bold)) > width:
        size -= 2
    return size


AS_OF_GAP = 20   # at least this much between the status box and "as of"


def header_layout(draw, view):
    """(status font size, status box right edge, "as of" left edge). The
    status text shrinks from 34 so its box ends AS_OF_GAP before "as of"."""
    left, right = 40, WIDTH - 40
    bx = left + _width(draw, "PR PRISON", _font(46, True)) + 26
    asof_x = right - _width(draw, view["as_of"], _font(34))
    size = fit_size(draw, view["status"], 34, asof_x - AS_OF_GAP - bx - 32, bold=True)
    return size, bx + _width(draw, view["status"], _font(size, True)) + 32, asof_x


def _width(draw, text, font):
    return draw.textlength(text, font=font) / S


def _wrap(draw, text, font, width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and _width(draw, trial, font) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + ([line] if line else [])


def render_png(view):
    """The card as PNG bytes, WIDTH x HEIGHT."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (WIDTH * S, HEIGHT * S), BG)
    d = ImageDraw.Draw(img)

    def px(*v):
        return [round(x * S) for x in v]

    def text(x, y, s, size, fill=TEXT, bold=False, anchor="ls"):
        d.text(px(x, y), s, font=_font(size, bold), fill=fill, anchor=anchor)

    # header: PR PRISON, status box, "as of HH:MM PT"
    left, right, top = 40, WIDTH - 40, 30
    text(left, top + 48, "PR PRISON", 46, bold=True)
    bx = left + _width(d, "PR PRISON", _font(46, True)) + 26
    ssize, box_end, _ = header_layout(d, view)
    d.rounded_rectangle(px(bx, top + 6, box_end, top + 58), radius=8 * S, outline=TEXT, width=3 * S)
    text(bx + 16, top + 44 - (34 - ssize) * 0.36, view["status"], ssize, bold=True)
    text(right, top + 44, view["as_of"], 34, fill=MUTED, anchor="rs")

    strip = view["reviews_line"] is not None
    body_top, body_bottom = 116, HEIGHT - 34 - (82 if strip else 0)

    # left column: big number, its label, "of N open, M at start"
    col = 430
    big = "-" if view["big"] is None else str(view["big"])
    size = 200 if strip else 230
    while size > 60 and _width(d, big, _font(size, True)) > col:
        size -= 10
    label = _wrap(d, view["big_label"], _font(40, True), col)
    block = size * 0.73 + 16 + 46 * len(label) + (16 + 39 if view["sub"] else 0)
    y = body_top + (body_bottom - body_top - block) / 2 + size * 0.73
    text(left, y, big, size, fill=REV, bold=True)
    y += 16
    for line in label:
        y += 46
        text(left, y - 8, line, 40, bold=True)
    if view["sub"]:
        text(left, y + 16 + 30, view["sub"], fit_size(d, view["sub"], 34, col), fill=MUTED)

    # chart panel
    x0, x1 = left + col + 40, right
    d.rounded_rectangle(px(x0, body_top, x1, body_bottom), radius=14 * S, fill=PANEL, outline=PANEL2, width=3 * S)
    _chart(d, img, view, x0 + 22, body_top + 16, x1 - 22, body_bottom - 12, px, text)

    if strip:
        n, words = view["reviews_line"].split(" ", 1)
        y = HEIGHT - 34 - 14
        text(left, y, n, 52, bold=True)
        text(left + _width(d, n, _font(52, True)) + 28, y, words, 40, bold=True)

    out = io.BytesIO()
    img.resize((WIDTH, HEIGHT), Image.LANCZOS).save(out, "PNG", optimize=True)
    return out.getvalue()


def _chart(d, img, view, cx0, cy0, cx1, cy1, px, text):
    from PIL import Image, ImageDraw
    fs = 30
    W, H = cx1 - cx0, cy1 - cy0
    pad_l, pad_r, pad_t, pad_b = fs * 2.0, 10, fs * 1.45, fs * 1.35
    text(cx0 + pad_l, cy0 + fs * 0.95, "Waiting for a reviewer", fs, fill=MUTED)
    start, end, now = view["start"], view["end"], view["now"]
    span = (end - start).total_seconds()

    def X(t):
        return cx0 + pad_l + (W - pad_l - pad_r) * (t - start).total_seconds() / span

    for t, label in x_ticks(start, end):
        x = X(t)
        d.line(px(x, cy1 - pad_b, x, cy1 - pad_b + 8), fill=LINE, width=2 * S)
        if label:
            day = not label.endswith(("am", "pm"))
            anchor = "ms" if day or t != start else "ls"
            if not day and x > cx1 - pad_r - fs * 2:
                anchor = "rs"
            text(x, cy1 - 4, label, fs, fill=MUTED, anchor=anchor)

    if view["axis"] is None:
        text(cx0 + W / 2, cy0 + H / 2, "No samples yet", fs, fill=MUTED, anchor="mm")
        return
    lo, hi, step = view["axis"]
    if hi <= lo:
        hi = lo + step

    def Y(v):
        return cy0 + pad_t + (H - pad_t - pad_b) * (1 - (v - lo) / (hi - lo))

    v = lo
    while v <= hi + 1e-9:
        y = Y(v)
        d.line(px(cx0 + pad_l, y, cx1 - pad_r, y), fill=LINE if v == 0 else GRID, width=(3 if v == 0 else 2) * S)
        text(cx0 + pad_l - 8, y + fs * 0.35, str(round(v)), fs, fill=MUTED, anchor="rs")
        v += step

    last_t = min(now, end)
    pts = [(t, val) for t, val in view["series"] if start <= t <= last_t]
    if pts:
        line = []
        for k, (t, val) in enumerate(pts):
            line.append((X(t), Y(val)))
            line.append((X(pts[k + 1][0] if k + 1 < len(pts) else last_t), Y(val)))
        yb = Y(lo)
        fill = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(fill).polygon([tuple(px(*q)) for q in line + [(line[-1][0], yb), (line[0][0], yb)]],
                                     fill=(0xf5, 0xb9, 0x42, 77))
        img.paste(Image.alpha_composite(img.convert("RGBA"), fill).convert("RGB"))
        d.line([tuple(px(*q)) for q in line], fill=REV, width=5 * S, joint="curve")
    if view["phase"] == "during":
        x, y, y_end = X(now), cy0 + pad_t, cy1 - pad_b
        while y < y_end:
            d.line(px(x, y, x, min(y + 8, y_end)), fill=MUTED, width=3 * S)
            y += 14
