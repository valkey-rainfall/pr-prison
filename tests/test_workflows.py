"""The two Pages workflows: triggers, least-privilege permissions, pinned
actions, the shared concurrency group, and deploy-dispatched's sha checks
and allowlist step (run for real in bash against small git repos)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from pr_prison.site import DISPATCH_EVENT

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def load(name):
    data = yaml.safe_load((WORKFLOWS / name).read_text())
    data["on"] = data.pop(True)   # YAML 1.1 reads the key `on` as True
    return data


DISPATCHED = load("deploy-dispatched.yml")
PUBLISH = load("publish.yml")


def uses(workflow):
    return [s["uses"] for job in workflow["jobs"].values() for s in job["steps"] if "uses" in s]


def step(workflow, job, name):
    return next(s for s in workflow["jobs"][job]["steps"] if s.get("name") == name)


def test_only_these_two_workflows_exist():
    assert sorted(p.name for p in WORKFLOWS.iterdir()) == ["deploy-dispatched.yml", "publish.yml"]


def test_trigger_is_the_deploy_dispatch_only():
    assert DISPATCHED["on"] == {"repository_dispatch": {"types": [DISPATCH_EVENT]}}
    assert set(PUBLISH["on"]) == {"schedule", "workflow_dispatch"}   # no PR triggers anywhere


def test_permissions_are_least_privilege():
    assert DISPATCHED["permissions"] == {}
    assert DISPATCHED["jobs"]["build"]["permissions"] == {"contents": "read"}
    assert DISPATCHED["jobs"]["deploy"]["permissions"] == {"pages": "write", "id-token": "write"}
    assert DISPATCHED["jobs"]["deploy"]["environment"]["name"] == "github-pages"
    assert DISPATCHED["jobs"]["deploy"]["needs"] == "build"


def test_actions_are_pinned_to_the_same_shas_as_publish():
    pins = uses(DISPATCHED)
    assert pins and all(re.fullmatch(r"actions/[\w./-]+@[0-9a-f]{40}", u) for u in pins), pins
    publish = {u.split("@")[0]: u for u in uses(PUBLISH)}
    for u in pins:
        assert publish[u.split("@")[0]] == u


def test_checkout_takes_gh_pages_without_credentials():
    checkout = step(DISPATCHED, "build", "Check out gh-pages")
    assert checkout["with"] == {"ref": "gh-pages", "path": "src", "fetch-depth": 0, "persist-credentials": False}


def test_the_payload_reaches_scripts_only_through_env():
    # ${{ }} inside a run script would be pasted into bash before it runs.
    for s in DISPATCHED["jobs"]["build"]["steps"]:
        assert "${{" not in s.get("run", "")
    for name in ("Validate the sha", "Select the commit"):
        assert step(DISPATCHED, "build", name)["env"] == {"SHA": "${{ github.event.client_payload.sha }}"}


def test_both_workflows_share_one_concurrency_group():
    assert DISPATCHED["concurrency"] == PUBLISH["concurrency"] == {"group": "pr-prison-publish",
                                                                  "cancel-in-progress": False}


def test_upload_takes_only_the_allowlisted_site():
    assert step(DISPATCHED, "build", "Upload site")["with"]["path"] == "_site"


# -- the scripts, run in bash -------------------------------------------------

VALIDATE = step(DISPATCHED, "build", "Validate the sha")["run"]
SELECT = step(DISPATCHED, "build", "Select the commit")["run"]
ALLOWLIST = step(DISPATCHED, "build", "Copy the site files (allowlist)")["run"]

needs_bash = pytest.mark.skipif(shutil.which("bash") is None or os.name != "posix", reason="bash on POSIX")


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(src, files, symlink=None):
    for p in list(src.iterdir()):
        if p.name != ".git":
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text)
    if symlink:
        os.symlink(symlink[1], src / symlink[0])
    git("add", "-A", cwd=src)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "site", cwd=src)
    return git("rev-parse", "HEAD", cwd=src)


def new_repo(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    git("init", "-q", cwd=src)
    return src


def bash(script, cwd, sha=None):
    env = dict(os.environ, SHA=sha) if sha is not None else dict(os.environ)
    return subprocess.run(["bash", "-c", script], cwd=cwd, env=env, capture_output=True, text=True)


SITE = {"index.html": "<html></html>", "state.json": '{"data_as_of": "2026-12-11T19:00:00Z"}'}


@needs_bash
@pytest.mark.parametrize("sha, ok", [
    ("a" * 40, True), ("0123456789abcdef0123456789abcdef01234567", True),
    ("A" * 40, False), ("a" * 39, False), ("a" * 41, False), ("", False),
    ("a" * 40 + "\n", False), ("--upload-pack=x", False), ("$(id)" + "a" * 35, False),
])
def test_validate_accepts_only_a_40_hex_sha(tmp_path, sha, ok):
    p = bash(VALIDATE, tmp_path, sha)
    assert (p.returncode == 0) is ok, p.stdout + p.stderr


@needs_bash
def test_select_takes_the_tip_or_an_ancestor(tmp_path):
    src = new_repo(tmp_path)
    old = commit(src, dict(SITE, **{"state.json": '{"n": 1}'}))
    tip = commit(src, SITE)
    for sha in (tip, old):
        git("checkout", "-q", "--detach", tip, cwd=src)   # HEAD is the gh-pages tip, as after checkout
        p = bash(SELECT, tmp_path, sha)
        assert p.returncode == 0, p.stdout + p.stderr
        assert git("rev-parse", "HEAD", cwd=src) == sha


@needs_bash
def test_select_refuses_a_sha_that_is_not_on_gh_pages(tmp_path):
    src = new_repo(tmp_path)
    commit(src, SITE)
    git("checkout", "-q", "-b", "other", cwd=src)
    side = commit(src, {"index.html": "x", "state.json": "{}"})
    git("checkout", "-q", "-", cwd=src)
    for sha in (side, "b" * 40):
        p = bash(SELECT, tmp_path, sha)
        assert p.returncode != 0 and "not on gh-pages" in p.stdout


@needs_bash
def test_allowlist_copies_exactly_the_two_files(tmp_path):
    commit(new_repo(tmp_path), SITE)
    p = bash(ALLOWLIST, tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert sorted(x.name for x in (tmp_path / "_site").iterdir()) == ["index.html", "state.json"]


@needs_bash
@pytest.mark.parametrize("files", [
    dict(SITE, **{"cache.json": "{}"}),
    dict(SITE, **{"docs/x.md": "x"}),
    {"index.html": "x"},
    {"state.json": "{}"},
])
def test_allowlist_refuses_any_other_tree(tmp_path, files):
    commit(new_repo(tmp_path), files)
    p = bash(ALLOWLIST, tmp_path)
    assert p.returncode != 0 and "must hold exactly" in p.stdout
    assert not (tmp_path / "_site").exists()


@needs_bash
def test_allowlist_refuses_a_symlink(tmp_path):
    commit(new_repo(tmp_path), {"index.html": "x"}, symlink=("state.json", "/proc/self/environ"))
    p = bash(ALLOWLIST, tmp_path)
    assert p.returncode != 0 and "regular files" in p.stdout
    assert not (tmp_path / "_site").exists()


@needs_bash
@pytest.mark.parametrize("state", ["not json", "[1, 2]"])
def test_allowlist_refuses_a_bad_state(tmp_path, state):
    commit(new_repo(tmp_path), dict(SITE, **{"state.json": state}))
    p = bash(ALLOWLIST, tmp_path)
    assert p.returncode != 0
    assert not (tmp_path / "_site").exists()


@needs_bash
def test_allowlist_prints_no_file_names(tmp_path):
    commit(new_repo(tmp_path), dict(SITE, **{"::warning::x": "x"}))
    p = bash(ALLOWLIST, tmp_path)
    assert p.returncode != 0 and "::warning::x" not in p.stdout + p.stderr
