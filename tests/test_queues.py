from datetime import datetime, timedelta, timezone

from pr_prison.queues import build_queues, ci_state, classify, summarize_reviews

NOW = datetime.now(timezone.utc)
TH = {"small_loc": 100, "stale_days": 30, "dense_loc": 1000, "approvals_to_ship": 2}


def review(user, state):
    return {"user": {"login": user}, "state": state}


def pr(number, loc=50, days=5, title="t", draft=False):
    return {"number": number, "title": title, "author": "auth", "loc": loc,
            "draft": draft, "created_at": (NOW - timedelta(days=days)).isoformat()}


def summary(approvals=(), changes_requested=(), has_any=True):
    return {"approvals": list(approvals), "changes_requested": list(changes_requested),
            "has_any_review": has_any}


class TestSummarizeReviews:
    def test_later_review_supersedes(self):
        s = summarize_reviews([review("a", "APPROVED"), review("a", "CHANGES_REQUESTED")], "auth")
        assert s["changes_requested"] == ["a"] and s["approvals"] == []

    def test_dismissed_clears_state(self):
        s = summarize_reviews([review("a", "CHANGES_REQUESTED"), review("a", "DISMISSED"),
                               review("b", "APPROVED")], "auth")
        assert s["approvals"] == ["b"] and s["changes_requested"] == []

    def test_author_and_comments_ignored_for_state(self):
        s = summarize_reviews([review("auth", "APPROVED"), review("bot", "COMMENTED")], "auth")
        assert s["approvals"] == [] and s["has_any_review"]


class TestCiState:
    def run(self, name, status, conclusion):
        return {"name": name, "status": status, "conclusion": conclusion}

    def test_all_success_is_green(self):
        assert ci_state([self.run("a", "completed", "success"),
                         self.run("b", "completed", "skipped")], []) == "green"

    def test_failure_is_red(self):
        assert ci_state([self.run("a", "completed", "failure")], []) == "red"

    def test_in_progress_is_pending(self):
        assert ci_state([self.run("a", "in_progress", None)], []) == "pending"

    def test_no_runs_is_unknown(self):
        assert ci_state([], []) == "unknown"

    def test_required_checks_filter_ignores_flaky(self):
        runs = [self.run("a", "completed", "success"), self.run("flaky", "completed", "failure")]
        assert ci_state(runs, ["a"]) == "green"

    def test_unreported_required_check_is_pending(self):
        assert ci_state([self.run("a", "completed", "success")], ["a", "b"]) == "pending"


class TestClassify:
    def test_ship_tier(self):
        e = classify(pr(1), summary(approvals=["a", "b"]), "green", NOW, TH)
        assert e["queue"] == "merge" and e["tier"] == "ship"

    def test_near_tier(self):
        e = classify(pr(2), summary(approvals=["a"]), "green", NOW, TH)
        assert e["tier"] == "near" and e["badge"] == "1✓ · CI GREEN"

    def test_approved_but_red_ci_goes_to_review_queue(self):
        e = classify(pr(3), summary(approvals=["a"]), "red", NOW, TH)
        assert e["queue"] == "review"

    def test_changes_requested_excluded(self):
        assert classify(pr(4), summary(changes_requested=["a"]), "unknown", NOW, TH) is None

    def test_draft_excluded(self):
        assert classify(pr(5, draft=True), summary(has_any=False), "unknown", NOW, TH) is None

    def test_wip_title_excluded(self):
        assert classify(pr(6, title="WIP: thing"), summary(), "unknown", NOW, TH) is None

    def test_small_stale_badge(self):
        e = classify(pr(7, loc=20, days=90), summary(), "unknown", NOW, TH)
        assert e["tier"] == "small_stale"

    def test_zero_reviews_badge(self):
        e = classify(pr(8, loc=500, days=10), summary(has_any=False), "unknown", NOW, TH)
        assert e["tier"] == "zero_reviews"

    def test_dense_badge(self):
        e = classify(pr(9, loc=2000, days=10), summary(), "unknown", NOW, TH)
        assert e["tier"] == "dense" and e["badge"] == "DENSE +2,000"


class TestBuildQueues:
    def test_ordering_and_split(self):
        entries = [
            classify(pr(1), summary(approvals=["a"]), "green", NOW, TH),        # near
            classify(pr(2), summary(approvals=["a", "b"]), "green", NOW, TH),   # ship
            classify(pr(3, loc=2000, days=10), summary(), "unknown", NOW, TH),  # dense
            classify(pr(4, loc=20, days=90), summary(), "unknown", NOW, TH),    # small_stale
            None,  # excluded PR
        ]
        q = build_queues(entries)
        assert [e["number"] for e in q["merge"]] == [2, 1]  # ship first
        assert [e["number"] for e in q["review"]] == [4, 3]  # small_stale first

    def test_cap(self):
        entries = [classify(pr(n, loc=2000, days=n), summary(), "unknown", NOW, TH)
                   for n in range(20)]
        q = build_queues(entries, max_each=8)
        assert len(q["review"]) == 8
        # oldest first within the tier
        assert q["review"][0]["age_days"] >= q["review"][-1]["age_days"]
