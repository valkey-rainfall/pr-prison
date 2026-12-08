"""windows.<w>.review_rounds: review rounds given in a window, all repos."""

from test_poller import ASSIGN, Clock, comment, m, make, raw_pr, seed

from pr_prison.metrics import review_round_count

TEMPLATE = "Friendly reminder from the review rota: please rebase and answer the open questions on this PR."


def template_copy(n, minute):
    return raw_pr(n, timeline=[{"__typename": "IssueComment", "createdAt": m(minute).isoformat().replace("+00:00", "Z"),
                                "body": TEMPLATE, "author": {"__typename": "User", "login": "rota-helper"}}])


def test_rounds_follow_author_responses_templates_and_window_start(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)    # PR 1: one review in the room; PR 2: closed with a reason in the room
    # PR 6: two reviewers before the author answers = 1 round, a review after the answer = round 2
    gql.open[6] = gql.updated[6] = raw_pr(6, reviews=[("rev-a", "COMMENTED", 10), ("rev-b", "COMMENTED", 15),
                                                      ("rev-a", "APPROVED", 30)],
                                          timeline=[comment("writer1", 20)])
    # PRs 9-11: one template comment each = 0 rounds
    for n in (9, 10, 11):
        gql.open[n] = gql.updated[n] = template_copy(n, 20 + n)
    # PR 12: a round that began before the room window, no author response since = 0 in the room
    gql.open[12] = gql.updated[12] = raw_pr(12, reviews=[("rev-a", "COMMENTED", -10), ("rev-b", "COMMENTED", 5)])
    # a secondary-repo PR with one review counts too (same scope as points)
    gql.updated_secondary[8] = raw_pr(8, repo="o/docs", reviews=[("rev-c", "COMMENTED", 25)])
    state = c.poll(force_full=True)
    room, world = state["windows"]["room"], state["windows"]["global"]
    assert room["template_comments"] == 1
    assert room["review_rounds"] == 2 + 2 + 1          # seed, PR 6, o/docs
    assert world["review_rounds"] == 2 + 2 + 1 + 1     # PR 12's round starts inside the world week
    assert room["rereviews"] == 1                       # unchanged meaning: primary repo only


def test_round_count_never_drops_and_a_second_review_in_a_round_adds_nothing(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    assert c.poll(force_full=True)["windows"]["room"]["review_rounds"] == 2
    gql.open[1] = gql.updated[1] = raw_pr(1, reviews=[("reviewer-x", "COMMENTED", 30), ("rev-b", "APPROVED", 61)])
    clock.t = m(62)
    assert c.poll()["windows"]["room"]["review_rounds"] == 2   # same round: no author response between
    gql.updated.pop(1)                                         # PR 1 not in this poll's data
    clock.t = m(64)
    assert c.poll()["windows"]["room"]["review_rounds"] == 2


def test_scored_comment_that_becomes_a_template_copy_is_taken_back(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    for n, minute in ((6, 26), (7, 27)):
        gql.open[n] = gql.updated[n] = template_copy(n, minute)
    room = c.poll(force_full=True)["windows"]["room"]
    assert (room["template_comments"], room["review_rounds"]) == (0, 2 + 2)   # two copies: not a template yet
    gql.open[8] = gql.updated[8] = template_copy(8, 61)
    clock.t = m(62)
    room = c.poll()["windows"]["room"]
    assert (room["template_comments"], room["review_rounds"]) == (1, 2)       # all copies zeroed, as their points
    assert room["levels"]["points"] == 2.0


def test_window_before_start_has_zero_rounds(tmp_path):
    clock = Clock(m(-30))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    room = c.poll(force_full=True)["windows"]["room"]
    assert room["status"] == "before" and room["review_rounds"] == 0


def test_review_round_count_reads_old_and_odd_caches():
    scored = {
        "1": [{"kind": "round", "points": 1.0}, {"kind": "round", "points": 0.0}],   # capped to 0: still a round
        "2": [{"kind": "round", "points": 0.0, "zeroed": "template"}],
        "o/docs#3": [{"kind": "round"}],
        "4": [{"kind": "decision"}, {"points": 1.0}],                                  # old or unknown entries
    }
    assert review_round_count(scored) == 3
    assert review_round_count({}) == 0
