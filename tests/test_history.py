import re
from datetime import datetime, timedelta, timezone

from pr_prison.history import history_anchor, open_at, open_at_queries, rebuild_weekly, weekly_points
from pr_prison.rules import ts

D = lambda *a: datetime(*a, tzinfo=timezone.utc)  # noqa: E731

# Synthetic PRs: (created, closed or None)
PRS = [
    (D(2026, 9, 1), None),
    (D(2026, 9, 1), D(2026, 10, 1)),
    (D(2026, 10, 5), D(2026, 11, 20)),
    (D(2026, 11, 1), None),
    (D(2026, 11, 25), D(2026, 11, 26)),
    (D(2026, 11, 28), None),
]


def fake_search(queries):
    """Evaluate exactly the two query forms history.py builds."""
    out = {}
    for q in queries:
        created = ts(re.search(r"created:<=(\S+)", q).group(1))
        if "is:open" in q:
            out[q] = sum(1 for c, x in PRS if c <= created and x is None)
        else:
            after = ts(re.search(r"closed:>(\S+)", q).group(1))
            out[q] = sum(1 for c, x in PRS if c <= created and x is not None and x > after)
    return out


def truth(t):
    return sum(1 for c, x in PRS if c <= t and (x is None or x > t))


def test_open_at_formula_matches_brute_force():
    for t in [D(2026, 8, 1), D(2026, 9, 15), D(2026, 10, 1), D(2026, 10, 10), D(2026, 11, 25, 12), D(2026, 12, 1)]:
        counts = fake_search(open_at_queries("o/r", t))
        assert open_at(counts, "o/r", t) == truth(t), t


def test_weekly_points_spacing():
    pts = weekly_points(D(2026, 12, 6, 10), 8)
    assert len(pts) == 8 and pts[-1] == D(2026, 12, 6, 10) and pts[0] == D(2026, 10, 18, 10)
    assert all(b - a == timedelta(days=7) for a, b in zip(pts, pts[1:]))


def test_anchor_floors_to_day_before_window_and_freezes_after():
    gs = D(2026, 12, 6, 10)
    assert history_anchor(D(2026, 11, 30, 18, 5), gs) == D(2026, 11, 30)
    assert history_anchor(D(2026, 12, 8), gs) == gs


def test_rebuild_weekly_uses_one_batch_of_queries():
    calls = []

    def count_fn(qs):
        calls.append(len(qs))
        return fake_search(qs)

    data = rebuild_weekly(count_fn, ["o/r"], D(2026, 12, 1), 8)
    assert calls == [16]
    assert [p["open"] for p in data["o/r"]] == [truth(ts(p["t"])) for p in data["o/r"]]
