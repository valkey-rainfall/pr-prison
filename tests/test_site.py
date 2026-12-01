"""build-site and publish: allowlisted contents, relative URLs, no
secrets, and the git steps of publish against a local bare repo."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from pr_prison import cli
from pr_prison.site import (DISPATCH_EVENT, PUSH_TOKEN_ENV, SITE_FILES, STALE_AFTER_S, SiteError, _basic,
                            _git_env, _redact, build_site, check_stale_after, dispatch_deploy, find_secrets,
                            github_repo, page_html, publish_pages, root_relative_urls)

FIXTURE = Path(__file__).parent / "fixtures" / "demo_state.json"
FAKE_PAT = "ghp_" + "A1b2C3d4" * 5          # shaped like a token, built in pieces
FAKE_FINE = "github_pat_" + "x9Y8z7W6" * 6


def state_text(**extra):
    state = json.loads(FIXTURE.read_text())
    state.update(extra)
    return json.dumps(state)


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


# --- build-site -------------------------------------------------------------

def test_build_site_writes_exactly_the_allowlist(tmp_path):
    out = tmp_path / "site"
    build_site(out, state_text(), environ={})
    assert sorted(p.name for p in out.iterdir()) == sorted(SITE_FILES)
    assert (out / "index.html").read_text() == page_html()
    assert json.loads((out / "state.json").read_text()) == dict(json.loads(state_text()), stale_after_s=1800)


def test_build_site_sets_the_stale_threshold(tmp_path):
    assert STALE_AFTER_S == 1800
    build_site(tmp_path / "a", state_text(stale_after_s=60), environ={})
    assert json.loads((tmp_path / "a" / "state.json").read_text())["stale_after_s"] == 1800
    build_site(tmp_path / "b", state_text(), environ={}, stale_after_s=900)
    assert json.loads((tmp_path / "b" / "state.json").read_text())["stale_after_s"] == 900


@pytest.mark.parametrize("value, expected", [(60, 60), (300, 300), (86400, 86400), ("300", 300), (" 900 ", 900)])
def test_check_stale_after_accepts_whole_seconds_in_range(value, expected):
    assert check_stale_after(value) == expected


@pytest.mark.parametrize("value", [59, 86401, 0, -300, "-300", "abc", "3.5", "", "\u00b2", True, 300.0, None])
def test_check_stale_after_rejects_other_values(value):
    with pytest.raises(ValueError, match="stale threshold"):
        check_stale_after(value)


@pytest.mark.parametrize("value", [59, 86401, "x", True])
def test_build_site_refuses_a_bad_stale_threshold(tmp_path, value):
    with pytest.raises(SiteError, match="stale threshold"):
        build_site(tmp_path / "site", state_text(), environ={}, stale_after_s=value)
    assert not (tmp_path / "site").exists()


def test_cli_build_site_stale_after(tmp_path):
    assert cli.main(["build-site", "--from-state", str(FIXTURE), "--out", str(tmp_path / "a")]) == 0
    assert json.loads((tmp_path / "a" / "state.json").read_text())["stale_after_s"] == 1800
    assert cli.main(["build-site", "--from-state", str(FIXTURE), "--out", str(tmp_path / "b"),
                     "--stale-after", "300"]) == 0
    assert json.loads((tmp_path / "b" / "state.json").read_text())["stale_after_s"] == 300


@pytest.mark.parametrize("value", ["30", "100000", "5m", "-1"])
def test_cli_refuses_a_bad_stale_after(tmp_path, value, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["build-site", "--from-state", str(FIXTURE), "--out", str(tmp_path / "s"), "--stale-after", value])
    assert e.value.code == 2 and "stale threshold" in capsys.readouterr().err
    assert not (tmp_path / "s").exists()


def test_page_reads_the_stale_threshold():
    html = page_html()
    assert "s.stale_after_s" in html and "> staleMs(s)" in html
    assert "STALE_MS = 5 * 60 * 1000" in html


def test_build_site_overwrites_an_earlier_build(tmp_path):
    out = tmp_path / "site"
    build_site(out, state_text(generated_at="2026-12-11T19:00:00Z"), environ={})
    build_site(out, state_text(generated_at="2026-12-11T19:10:00Z"), environ={})
    assert json.loads((out / "state.json").read_text())["generated_at"] == "2026-12-11T19:10:00Z"
    assert sorted(p.name for p in out.iterdir()) == sorted(SITE_FILES)


@pytest.mark.parametrize("stray", ["cache.json", "rules.yaml", "config.yaml", ".env"])
def test_build_site_refuses_a_directory_with_other_files(tmp_path, stray):
    out = tmp_path / "site"
    out.mkdir()
    (out / stray).write_text("x")
    with pytest.raises(SiteError, match=stray):
        build_site(out, state_text(), environ={})
    assert not (out / "index.html").exists()


def test_build_site_refuses_a_file_as_out(tmp_path):
    (tmp_path / "f").write_text("x")
    with pytest.raises(SiteError, match="not a directory"):
        build_site(tmp_path / "f", state_text(), environ={})


@pytest.mark.parametrize("text", ["not json", "[1, 2]"])
def test_build_site_needs_a_json_object(tmp_path, text):
    with pytest.raises(SiteError):
        build_site(tmp_path / "site", text, environ={})
    assert not (tmp_path / "site").exists()


def test_shipped_page_uses_relative_urls_only():
    html = page_html()
    assert root_relative_urls(html) == []
    assert 'fetch("state.json"' in html


@pytest.mark.parametrize("snippet", ['<script src="/app.js">', "fetch('/state.json')", '<a href="//evil/x">',
                                     "background: url(/bg.png)", "<link href=/x.css>"])
def test_root_relative_urls_are_refused(tmp_path, snippet):
    html = "<html>\n" + snippet + "\n</html>"
    assert root_relative_urls(html) == [2]
    with pytest.raises(SiteError, match="root-relative"):
        build_site(tmp_path / "site", state_text(), html=html, environ={})


@pytest.mark.parametrize("snippet", ['<a href="?view=room">', '<a href="https://example.com/x">',
                                     'fetch("state.json")', '<img src="data:image/png;base64,AA">'])
def test_relative_and_absolute_https_urls_are_fine(snippet):
    assert root_relative_urls(snippet) == []


@pytest.mark.parametrize("var", ["PR_PRISON_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", PUSH_TOKEN_ENV])
def test_state_holding_an_env_token_is_refused(tmp_path, var):
    secret = "s3cret-value-1234"
    with pytest.raises(SiteError) as e:
        build_site(tmp_path / "site", state_text(errors=[f"auth {secret} failed"]), environ={var: secret})
    assert var in str(e.value) and secret not in str(e.value)
    assert not (tmp_path / "site").exists()


@pytest.mark.parametrize("token", [FAKE_PAT, FAKE_FINE])
def test_token_shaped_strings_are_refused(tmp_path, token):
    with pytest.raises(SiteError, match="token pattern"):
        build_site(tmp_path / "site", state_text(errors=[token]), environ={})
    with pytest.raises(SiteError, match="index.html"):
        build_site(tmp_path / "site", state_text(), html=f"<p>{token}</p>", environ={})


def test_short_or_empty_env_values_are_not_secrets():
    assert find_secrets("abc", {"GITHUB_TOKEN": "", "GH_TOKEN": "a"}) == []


def test_real_page_and_fixture_have_no_secrets():
    assert find_secrets(page_html(), {}) == []
    assert find_secrets(FIXTURE.read_text(), {}) == []


def test_cli_build_site_from_state(tmp_path):
    out = tmp_path / "site"
    assert cli.main(["build-site", "--from-state", str(FIXTURE), "--out", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == sorted(SITE_FILES)


def test_cli_build_site_needs_out(tmp_path, capsys):
    assert cli.main(["build-site", "--from-state", str(FIXTURE)]) == 2
    assert "--out" in capsys.readouterr().err


def test_cli_build_site_missing_state_file(tmp_path, capsys):
    assert cli.main(["build-site", "--from-state", str(tmp_path / "nope.json"), "--out", str(tmp_path / "s")]) == 1
    assert "failed" in capsys.readouterr().err


# --- publish ----------------------------------------------------------------

@pytest.fixture
def bare(tmp_path):
    path = tmp_path / "remote.git"
    git("init", "-q", "--bare", str(path), cwd=tmp_path)
    return path


@pytest.fixture
def site(tmp_path):
    out = tmp_path / "site"
    build_site(out, state_text(generated_at="2026-12-11T19:00:00Z"), environ={})
    return out


def branch_files(bare, branch="gh-pages"):
    return sorted(git("ls-tree", "--name-only", branch, cwd=bare).splitlines())


def test_publish_creates_an_orphan_branch(bare, site):
    sha = publish_pages(site, str(bare), environ={}, message="pr-prison snapshot T1")
    assert git("rev-parse", "gh-pages", cwd=bare) == sha
    assert branch_files(bare) == sorted(SITE_FILES)
    assert git("rev-list", "--count", "gh-pages", cwd=bare) == "1"
    assert git("log", "-1", "--format=%s", "gh-pages", cwd=bare) == "pr-prison snapshot T1"


def test_publish_adds_one_fast_forward_commit_per_run(bare, site, tmp_path):
    first = publish_pages(site, str(bare), environ={})
    build_site(site, state_text(generated_at="2026-12-11T19:10:00Z"), environ={})
    second = publish_pages(site, str(bare), environ={})
    assert git("rev-parse", "gh-pages~1", cwd=bare) == first
    assert git("rev-parse", "gh-pages", cwd=bare) == second
    shown = json.loads(git("show", "gh-pages:state.json", cwd=bare))
    assert shown["generated_at"] == "2026-12-11T19:10:00Z"


def push_branch(bare, tmp_path, branch, files):
    """Push a branch holding `files` (name -> text) to the bare repo."""
    clone = tmp_path / ("clone-" + branch)
    git("init", "-q", str(clone), cwd=tmp_path)
    git("checkout", "-q", "--orphan", branch, cwd=clone)
    for name, text in files.items():
        (clone / name).parent.mkdir(parents=True, exist_ok=True)
        (clone / name).write_text(text)
    git("add", ".", cwd=clone)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "old", cwd=clone)
    git("push", "-q", str(bare), branch, cwd=clone)
    return git("rev-parse", branch, cwd=bare)


@pytest.mark.parametrize("files", [{"app.py": "x"}, {"index.html": "x", "state.json": "{}", "cache.json": "{}"},
                                   {"index.html": "x", "docs/state.json": "{}"}])
def test_publish_refuses_a_branch_that_is_not_a_site(bare, site, tmp_path, files):
    old = push_branch(bare, tmp_path, "gh-pages", files)
    with pytest.raises(SiteError, match="not a pr-prison site") as e:
        publish_pages(site, str(bare), environ={})
    assert "nothing was pushed" in str(e.value)
    assert git("rev-parse", "gh-pages", cwd=bare) == old
    assert branch_files(bare) == sorted(f.split("/")[0] for f in files)


def test_publish_updates_an_existing_site_branch(bare, site, tmp_path):
    old = push_branch(bare, tmp_path, "gh-pages", {"index.html": "old", "state.json": "{}"})
    publish_pages(site, str(bare), environ={})
    assert branch_files(bare) == sorted(SITE_FILES)
    assert git("rev-parse", "gh-pages~1", cwd=bare) == old   # fast-forward, history kept


def test_publish_leaves_other_branches_alone(bare, site, tmp_path):
    clone = tmp_path / "clone"
    git("init", "-q", "-b", "main", str(clone), cwd=tmp_path)
    (clone / "README.md").write_text("hi")
    git("add", ".", cwd=clone)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "main", cwd=clone)
    git("push", "-q", str(bare), "main", cwd=clone)
    main_sha = git("rev-parse", "main", cwd=bare)
    publish_pages(site, str(bare), environ={})
    assert git("rev-parse", "main", cwd=bare) == main_sha
    assert git("rev-list", "--count", "gh-pages", cwd=bare) == "1"   # orphan: no main history


def test_publish_retries_after_losing_a_race(bare, site, monkeypatch):
    """Another publisher pushes between our fetch and our push: the push
    is rejected, and the retry commits on top of the new tip."""
    import pr_prison.site as site_mod
    publish_pages(site, str(bare), environ={})
    real_git = site_mod._git
    raced = {"done": False}

    def racing_git(args, cwd, env, check=True):
        if args[0] == "push" and not raced["done"]:
            raced["done"] = True
            other = Path(bare).parent / "other"
            subprocess.run(["git", "clone", "-q", "-b", "gh-pages", str(bare), str(other)], check=True)
            (other / "state.json").write_text("{}")
            subprocess.run(["git", "-c", "user.name=o", "-c", "user.email=o@o", "commit", "-q", "-am", "other"],
                           cwd=other, check=True)
            subprocess.run(["git", "push", "-q", "origin", "gh-pages"], cwd=other, check=True)
        return real_git(args, cwd, env, check)

    monkeypatch.setattr(site_mod, "_git", racing_git)
    publish_pages(site, str(bare), environ={})
    log = git("log", "--format=%s", "gh-pages", cwd=bare).splitlines()
    assert log[:2] == ["pr-prison snapshot", "other"]
    assert git("rev-list", "--count", "gh-pages", cwd=bare) == "3"


def test_publish_never_force_pushes(bare, site, monkeypatch):
    import pr_prison.site as site_mod
    seen = []
    real_git = site_mod._git
    monkeypatch.setattr(site_mod, "_git", lambda a, c, e, check=True: (seen.append(a), real_git(a, c, e, check))[1])
    publish_pages(site, str(bare), environ={})
    pushes = [a for a in seen if a[0] == "push"]
    assert pushes and all(not any(x.startswith(("-f", "--force", "+")) for x in a[1:]) for a in pushes)


def test_publish_needs_a_built_site(bare, tmp_path):
    with pytest.raises(SiteError, match="build-site"):
        publish_pages(tmp_path, str(bare), environ={})


def test_publish_writes_only_gh_pages(bare, site, tmp_path):
    main_sha = push_branch(bare, tmp_path, "main", {"app.py": "x"})
    publish_pages(site, str(bare), environ={})
    assert git("for-each-ref", "--format=%(refname)", cwd=bare).split() == ["refs/heads/gh-pages", "refs/heads/main"]
    assert git("rev-parse", "main", cwd=bare) == main_sha


@pytest.mark.parametrize("branch", ["main", "master", "trunk", "site"])
def test_cli_publish_refuses_any_other_branch(bare, branch, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["publish", "--from-state", str(FIXTURE), "--remote", str(bare), "--pages-branch", branch])
    assert e.value.code == 2 and "invalid choice" in capsys.readouterr().err
    assert git("for-each-ref", cwd=bare) == ""


def test_https_remote_needs_a_push_token(site):
    with pytest.raises(SiteError, match=PUSH_TOKEN_ENV):
        publish_pages(site, "https://github.com/o/r.git", environ={})


def test_remote_url_with_credentials_is_refused(site):
    with pytest.raises(SiteError, match="credentials"):
        publish_pages(site, "https://user:pw@github.com/o/r.git", environ={PUSH_TOKEN_ENV: "t" * 20})


def test_push_token_goes_to_env_config_not_argv_or_url():
    env = _git_env("https://github.com/o/r.git", {PUSH_TOKEN_ENV: "tok-123456789", "GIT_CONFIG_KEY_5": "x"})
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_CONFIG_VALUE_0"].startswith("AUTHORIZATION: basic ")
    assert "GIT_CONFIG_KEY_5" not in env and env["GIT_TERMINAL_PROMPT"] == "0"


def test_git_env_drops_trace_variables(monkeypatch):
    for var in ("GIT_TRACE", "GIT_TRACE_CURL", "GIT_TRACE_PACKET", "GIT_TRACE_REDACT", "GIT_CURL_VERBOSE"):
        monkeypatch.setenv(var, "1")
    env = _git_env("https://github.com/o/r.git", {PUSH_TOKEN_ENV: "tok-123456789", "GIT_TRACE_CURL": "1"})
    assert not [k for k in env if k.startswith("GIT_TRACE") or k == "GIT_CURL_VERBOSE"]
    assert env["GIT_CONFIG_COUNT"] == "1"


def test_redact_removes_the_token_and_its_basic_auth_form():
    token = "push-secret-987654"
    header = "AUTHORIZATION: basic " + _basic(token)
    out = _redact(f"=> Send header: {header}\nfailed for {token}", {PUSH_TOKEN_ENV: token})
    assert token not in out and _basic(token) not in out and out.count("***") == 2


def test_git_errors_are_redacted(site, tmp_path):
    secret = "push-secret-987654"
    with pytest.raises(SiteError) as e:
        publish_pages(site, str(tmp_path / f"missing-{secret}"), environ={PUSH_TOKEN_ENV: secret})
    assert secret not in str(e.value) and "***" in str(e.value)


def test_cli_publish_from_state(bare, tmp_path, capsys):
    rc = cli.main(["publish", "--from-state", str(FIXTURE), "--remote", str(bare), "--pages-branch", "gh-pages"])
    assert rc == 0
    assert branch_files(bare) == sorted(SITE_FILES)
    generated = json.loads(FIXTURE.read_text())["generated_at"]
    assert git("log", "-1", "--format=%s", "gh-pages", cwd=bare) == f"pr-prison snapshot {generated}"
    assert json.loads(git("show", "gh-pages:state.json", cwd=bare))["stale_after_s"] == 1800
    assert "published" in capsys.readouterr().err


def test_cli_publish_stale_after_for_the_room_window(bare):
    assert cli.main(["publish", "--from-state", str(FIXTURE), "--remote", str(bare), "--stale-after", "300"]) == 0
    assert json.loads(git("show", "gh-pages:state.json", cwd=bare))["stale_after_s"] == 300


def test_cli_publish_unknown_remote_name(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    git("init", "-q", cwd=tmp_path)
    assert cli.main(["publish", "--from-state", str(FIXTURE), "--remote", "nosuch"]) == 1
    assert "no git remote" in capsys.readouterr().err


def test_cli_publish_resolves_a_remote_name(bare, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git("init", "-q", cwd=tmp_path)
    git("remote", "add", "origin", str(bare), cwd=tmp_path)
    assert cli.main(["publish", "--from-state", str(FIXTURE)]) == 0
    assert branch_files(bare) == sorted(SITE_FILES)


class FakeCollector:
    def __init__(self, cfg, gql, rest, cache_path=None):
        pass

    def poll(self, force_full=False):
        assert force_full
        return json.loads(FIXTURE.read_text())


@pytest.fixture
def fake_snapshot(monkeypatch):
    written = {}
    monkeypatch.setattr(cli, "load_config", lambda path, overrides=None: type("C", (), {"session_log_dir": "x"})())
    monkeypatch.setattr(cli, "GraphQL", lambda: type("G", (), {"token_source": "GITHUB_TOKEN"})())
    monkeypatch.setattr(cli, "GitHub", lambda: None)
    monkeypatch.setattr(cli, "Collector", FakeCollector)
    monkeypatch.setattr(cli, "load_history", lambda d: [])
    monkeypatch.setattr(cli, "combine_history", lambda past, state: [])
    monkeypatch.setattr(cli, "write_state_atomic", lambda state, path: written.setdefault("path", path))
    return written


def test_out_still_means_state_file_for_snapshot(fake_snapshot, tmp_path):
    assert cli.main(["snapshot", "--out", str(tmp_path / "s.json")]) == 0
    assert fake_snapshot["path"] == str(tmp_path / "s.json")


def test_cli_build_site_takes_a_snapshot(fake_snapshot, tmp_path):
    out = tmp_path / "site"
    assert cli.main(["build-site", "--out", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == sorted(SITE_FILES)
    assert json.loads((out / "state.json").read_text())["history"] == []
    assert "path" not in fake_snapshot   # build-site writes only into --out


def test_env_is_not_mutated(site, bare):
    before = dict(os.environ)
    publish_pages(site, str(bare), environ={PUSH_TOKEN_ENV: "x" * 20})
    assert dict(os.environ) == before


# --- publish --dispatch -----------------------------------------------------

SHA40 = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize("url, repo", [
    ("https://github.com/valkey-rainfall/pr-prison.git", "valkey-rainfall/pr-prison"),
    ("https://github.com/valkey-rainfall/pr-prison", "valkey-rainfall/pr-prison"),
    ("https://github.com/o/r.x/", "o/r.x"),
    ("git@github.com:o/r.git", None), ("/tmp/remote.git", None), ("https://gitlab.com/o/r", None),
    ("https://github.com/o/r/extra", None), ("https://user@github.com/o/r", None), ("", None),
])
def test_github_repo_from_remote(url, repo):
    assert github_repo(url) == repo


class FakeResp:
    def __init__(self, status, text=""):
        self.status_code, self.text = status, text


class FakeSession:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp or FakeResp(204), exc, []

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        if self.exc:
            raise self.exc
        return self.resp


def test_dispatch_sends_only_the_sha():
    s = FakeSession()
    dispatch_deploy("o/r", SHA40, environ={PUSH_TOKEN_ENV: "tok-123456789"}, session=s)
    [call] = s.calls
    assert call["url"] == "https://api.github.com/repos/o/r/dispatches"
    assert call["json"] == {"event_type": DISPATCH_EVENT, "client_payload": {"sha": SHA40}}
    assert call["headers"]["Authorization"] == "Bearer tok-123456789"
    assert call["headers"]["Accept"] == "application/vnd.github+json" and call["timeout"] == 30


@pytest.mark.parametrize("status", [401, 403, 404, 422, 500, 200])
def test_dispatch_fails_unless_204_and_redacts(status):
    token = "tok-secret-987654"
    s = FakeSession(FakeResp(status, f"bad credentials {token}"))
    with pytest.raises(SiteError) as e:
        dispatch_deploy("o/r", SHA40, environ={PUSH_TOKEN_ENV: token}, session=s)
    assert f"HTTP {status}" in str(e.value) and token not in str(e.value) and "***" in str(e.value)


def test_dispatch_transport_error_is_redacted():
    token = "tok-secret-987654"
    s = FakeSession(exc=ConnectionError(f"proxy said {token}"))
    with pytest.raises(SiteError) as e:
        dispatch_deploy("o/r", SHA40, environ={PUSH_TOKEN_ENV: token}, session=s)
    assert "ConnectionError" in str(e.value) and token not in str(e.value)


def test_dispatch_needs_a_token_and_a_sha():
    with pytest.raises(SiteError, match=PUSH_TOKEN_ENV):
        dispatch_deploy("o/r", SHA40, environ={}, session=FakeSession())
    for bad in ("abc", SHA40.upper(), SHA40 + "0", None):
        with pytest.raises(SiteError, match="not a commit sha"):
            dispatch_deploy("o/r", bad, environ={PUSH_TOKEN_ENV: "t" * 20}, session=FakeSession())


@pytest.fixture
def fake_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "github_repo", lambda remote: "o/r")
    monkeypatch.setattr(cli, "dispatch_deploy", lambda repo, sha: calls.append((repo, sha)))
    return calls


def test_cli_publish_dispatch_sends_the_new_tip(bare, fake_dispatch, capsys):
    assert cli.main(["publish", "--from-state", str(FIXTURE), "--remote", str(bare), "--dispatch"]) == 0
    assert fake_dispatch == [("o/r", git("rev-parse", "gh-pages", cwd=bare))]
    err = capsys.readouterr().err
    assert "published" in err and "deploy requested" in err


def test_cli_publish_dispatch_failure_says_the_push_worked(bare, monkeypatch, capsys):
    def failing(repo, sha):
        raise SiteError("HTTP 403: Resource not accessible")

    monkeypatch.setattr(cli, "github_repo", lambda remote: "o/r")
    monkeypatch.setattr(cli, "dispatch_deploy", failing)
    assert cli.main(["publish", "--from-state", str(FIXTURE), "--remote", str(bare), "--dispatch"]) == 1
    tip = git("rev-parse", "gh-pages", cwd=bare)
    err = capsys.readouterr().err
    assert f"push to gh-pages succeeded ({tip[:12]})" in err and "dispatch failed: HTTP 403" in err


def test_cli_publish_without_dispatch_sends_nothing(bare, fake_dispatch):
    assert cli.main(["publish", "--from-state", str(FIXTURE), "--remote", str(bare)]) == 0
    assert fake_dispatch == []


def test_cli_dispatch_needs_a_github_remote_and_pushes_nothing(bare, capsys):
    assert cli.main(["publish", "--from-state", str(FIXTURE), "--remote", str(bare), "--dispatch"]) == 1
    assert "needs an https://github.com" in capsys.readouterr().err
    assert git("for-each-ref", cwd=bare) == ""


def test_cli_dispatch_only_with_publish(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["build-site", "--from-state", str(FIXTURE), "--out", str(tmp_path / "s"), "--dispatch"])
    assert e.value.code == 2 and "only with publish" in capsys.readouterr().err
