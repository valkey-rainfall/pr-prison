"""pr_prison.pages_deploy and the deploy job that runs it.

Test names avoid the word that `pytest -k 'not ...'` filters out, so
these run in the quick suite.
"""

import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
import yaml

from pr_prison import pages_deploy as pd

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "publish.yml"
BASE = "2fd7a459f41235e147feb9670247fa6ce758e0ab"
NEW = "b" * 40


class FakeApi:
    def __init__(self, statuses=("deployment_queued", "succeed")):
        self.calls = []
        self.statuses = list(statuses)

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if (method, path) == ("GET", f"git/commits/{BASE}"):
            return {"sha": BASE, "tree": {"sha": "t" * 40}}
        if (method, path) == ("POST", "git/commits"):
            return {"sha": NEW}
        if (method, path) == ("POST", "pages/deployments"):
            return {"id": NEW, "page_url": "https://o.github.io/r/"}
        if method == "GET" and path.startswith("pages/deployments/"):
            s = self.statuses.pop(0)
            if isinstance(s, Exception):
                raise s
            return {"status": s}
        raise AssertionError(f"unexpected call {method} {path}")


ENV = {
    "GITHUB_SHA": BASE,
    "GITHUB_RUN_ID": "123",
    "GITHUB_RUN_ATTEMPT": "2",
    "ARTIFACT_ID": "16700211016",
    "EXPECTED_GENERATED_AT": "2026-12-13T22:09:11Z",
}


def no_sleep(_):
    pass


def test_build_commit_has_the_same_tree_and_the_run_sha_as_parent():
    api = FakeApi()
    assert pd.make_build_commit(api, BASE, "run 1 attempt 1") == NEW
    method, path, body = api.calls[1]
    assert (method, path) == ("POST", "git/commits")
    assert body["tree"] == "t" * 40
    assert body["parents"] == [BASE]
    assert "run 1 attempt 1" in body["message"]
    # Only the commit object: no call touches refs.
    assert not any("refs" in c[1] for c in api.calls)


def test_run_deploys_the_new_commit_and_checks_the_live_site(tmp_path):
    api = FakeApi()
    out = tmp_path / "out"
    checked = []
    url = pd.run(dict(ENV, GITHUB_OUTPUT=str(out)), api=api, get_oidc=lambda: "oidc",
                 wait=lambda a, i: pd.wait_for_deployment(a, i, sleep=no_sleep),
                 live_check=lambda u, e: checked.append((u, e)))
    assert url == "https://o.github.io/r/"
    deploy = [c for c in api.calls if c[:2] == ("POST", "pages/deployments")]
    assert deploy == [("POST", "pages/deployments", {
        "artifact_id": 16700211016, "pages_build_version": NEW, "oidc_token": "oidc"})]
    assert checked == [("https://o.github.io/r/", "2026-12-13T22:09:11Z")]
    assert out.read_text() == "page_url=https://o.github.io/r/\n"
    commit = [c for c in api.calls if c[:2] == ("POST", "git/commits")][0]
    assert "run 123 attempt 2" in commit[2]["message"]


def test_run_refuses_an_empty_expected_value():
    with pytest.raises(pd.DeployError, match="EXPECTED_GENERATED_AT"):
        pd.run(dict(ENV, EXPECTED_GENERATED_AT=" "), api=FakeApi(), get_oidc=lambda: "x")


def test_page_url_is_written_even_when_the_live_check_fails(tmp_path):
    out = tmp_path / "out"

    def stale(u, e):
        raise pd.DeployError("stale")

    with pytest.raises(pd.DeployError):
        pd.run(dict(ENV, GITHUB_OUTPUT=str(out)), api=FakeApi(), get_oidc=lambda: "x",
               wait=lambda a, i: None, live_check=stale)
    assert out.read_text() == "page_url=https://o.github.io/r/\n"


@pytest.mark.parametrize("status", sorted(pd.FAILED))
def test_wait_fails_on_a_failed_state(status):
    with pytest.raises(pd.DeployError, match=status):
        pd.wait_for_deployment(FakeApi(["syncing_files", status]), NEW, sleep=no_sleep)


def test_wait_rides_out_a_few_status_errors():
    api = FakeApi([pd.DeployError("502"), OSError("reset"), "deployment_attempt_error", "succeed"])
    pd.wait_for_deployment(api, NEW, sleep=no_sleep)


def test_wait_gives_up_after_too_many_errors_in_a_row():
    api = FakeApi([OSError("x")] * 3)
    with pytest.raises(pd.DeployError, match="3 status checks failed"):
        pd.wait_for_deployment(api, NEW, max_errors=3, sleep=no_sleep)


def test_wait_times_out():
    now = [0.0]

    def sleep(s):
        now[0] += s

    api = FakeApi(["deployment_queued"] * 100)
    with pytest.raises(pd.DeployError, match="did not finish in 20 s"):
        pd.wait_for_deployment(api, NEW, timeout_s=20, interval_s=5, sleep=sleep,
                               clock=lambda: now[0])


def test_live_check_retries_until_the_new_file_is_served():
    seen = iter(["2026-12-13T21:59:15Z", None, "2026-12-13T22:09:11Z"])
    urls = []

    def fetch(url):
        urls.append(url)
        return next(seen)

    pd.check_live("https://o.github.io/r", "2026-12-13T22:09:11Z", fetch=fetch, sleep=no_sleep)
    assert len(urls) == 3
    assert all(urlparse(u).path == "/r/state.json" for u in urls)
    # Every request has its own query string, so none is a cache hit.
    assert len({urlparse(u).query for u in urls}) == 3


def test_live_check_fails_when_the_old_file_stays():
    def fetch(url):
        return "2026-12-13T21:59:15Z"

    with pytest.raises(pd.DeployError, match="21:59:15Z"):
        pd.check_live("https://o.github.io/r/", "2026-12-13T22:09:11Z", tries=3,
                      fetch=fetch, sleep=no_sleep)


def test_live_check_treats_fetch_errors_as_not_yet():
    seen = iter([OSError("timeout"), ValueError("bad json"), "x"])

    def fetch(url):
        v = next(seen)
        if isinstance(v, Exception):
            raise v
        return v

    pd.check_live("https://o.github.io/r/", "x", fetch=fetch, sleep=no_sleep)


def test_deployment_id_falls_back_to_the_status_url():
    assert pd.deployment_id_of({"id": 7}) == "7"
    assert pd.deployment_id_of({"status_url": "https://api/x/pages/deployments/abc"}) == "abc"
    with pytest.raises(pd.DeployError, match="no deployment id"):
        pd.deployment_id_of({"page_url": "u"})


def test_oidc_token_is_masked_and_must_be_present(monkeypatch, capsys):
    monkeypatch.setattr(pd, "http_json", lambda m, u, t: {"value": "secret-oidc"})
    assert pd.oidc_token("https://id?api-version=2.0", "req") == "secret-oidc"
    assert capsys.readouterr().out == "::add-mask::secret-oidc\n"
    monkeypatch.setattr(pd, "http_json", lambda m, u, t: {})
    with pytest.raises(pd.DeployError, match="no token"):
        pd.oidc_token("https://id", "req")


def test_redirects_are_never_followed_with_a_token():
    handler = pd._NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://evil/") is None


def test_http_error_message_has_no_query_string(monkeypatch):
    import io
    import urllib.error

    def boom(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b'{"message":"Not Found"}'))

    monkeypatch.setattr(pd._OPENER, "open", boom)
    with pytest.raises(pd.DeployError) as e:
        pd.http_json("GET", "https://h/a/b?sig=xyz", "tok")
    assert "/a/b: HTTP 404" in str(e.value)
    assert "sig=xyz" not in str(e.value) and "tok" not in str(e.value)


def test_main_reports_a_missing_input(monkeypatch, capsys):
    for k in ("ARTIFACT_ID", "EXPECTED_GENERATED_AT"):
        monkeypatch.delenv(k, raising=False)
    assert pd.main() == 1
    assert "::error::" in capsys.readouterr().out


# --- the workflow -------------------------------------------------------

@pytest.fixture(scope="module")
def jobs():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def test_workflow_build_job_keeps_read_only_contents(jobs):
    assert jobs["build"]["permissions"] == {"contents": "read"}


def test_workflow_only_the_deploy_job_can_write(jobs):
    assert jobs["deploy"]["permissions"] == {
        "contents": "write", "pages": "write", "id-token": "write"}


def test_workflow_deploy_job_runs_the_script_with_build_outputs(jobs):
    build_out = jobs["build"]["outputs"]
    assert build_out["artifact_id"] == "${{ steps.upload.outputs.artifact_id }}"
    assert build_out["generated_at"] == "${{ steps.built.outputs.generated_at }}"
    step = [s for s in jobs["deploy"]["steps"] if s.get("id") == "deployment"][0]
    assert step["run"] == "python3 -m pr_prison.pages_deploy"
    assert step["env"]["ARTIFACT_ID"] == "${{ needs.build.outputs.artifact_id }}"
    assert step["env"]["EXPECTED_GENERATED_AT"] == "${{ needs.build.outputs.generated_at }}"
    assert not any("deploy-pages" in s.get("uses", "") for s in jobs["deploy"]["steps"])


def test_workflow_checkouts_keep_no_credentials(jobs):
    for job in jobs.values():
        for s in job["steps"]:
            if s.get("uses", "").startswith("actions/checkout@"):
                assert s["with"]["persist-credentials"] is False


def test_workflow_actions_are_pinned_by_full_sha(jobs):
    for job in jobs.values():
        for s in job["steps"]:
            if "uses" in s:
                assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", s["uses"]), s["uses"]


def test_workflow_text_is_ascii():
    WORKFLOW.read_bytes().decode("ascii")
    (ROOT / "pr_prison" / "pages_deploy.py").read_bytes().decode("ascii")
