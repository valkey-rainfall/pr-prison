"""The two Pages workflows: triggers, least-privilege permissions, pinned
actions, the shared concurrency group, and deploy-pushed's allowlist step
(run for real against small git repos)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def load(name):
    data = yaml.safe_load((WORKFLOWS / name).read_text())
    data["on"] = data.pop(True)   # YAML 1.1 reads the key `on` as True
    return data


PUSHED = load("deploy-pushed.yml")
PUBLISH = load("publish.yml")


def uses(workflow):
    return [s["uses"] for job in workflow["jobs"].values() for s in job["steps"] if "uses" in s]


def step(workflow, job, name):
    return next(s for s in workflow["jobs"][job]["steps"] if s.get("name") == name)


def test_trigger_is_a_push_to_gh_pages_only():
    assert PUSHED["on"] == {"push": {"branches": ["gh-pages"]}}
    assert set(PUBLISH["on"]) == {"schedule", "workflow_dispatch"}   # no PR triggers anywhere


def test_permissions_are_least_privilege():
    assert PUSHED["permissions"] == {}
    assert PUSHED["jobs"]["build"]["permissions"] == {"contents": "read"}
    assert PUSHED["jobs"]["deploy"]["permissions"] == {"pages": "write", "id-token": "write"}
    assert PUSHED["jobs"]["deploy"]["environment"]["name"] == "github-pages"
    assert PUSHED["jobs"]["deploy"]["needs"] == "build"


def test_actions_are_pinned_to_the_same_shas_as_publish():
    pins = uses(PUSHED)
    assert pins and all(re.fullmatch(r"actions/[\w./-]+@[0-9a-f]{40}", u) for u in pins), pins
    publish = {u.split("@")[0]: u for u in uses(PUBLISH)}
    for u in pins:
        assert publish[u.split("@")[0]] == u


def test_checkout_takes_the_pushed_commit_without_credentials():
    checkout = step(PUSHED, "build", "Check out the pushed commit")
    assert checkout["with"] == {"ref": "${{ github.sha }}", "path": "src", "persist-credentials": False}


def test_both_workflows_share_one_concurrency_group():
    assert PUSHED["concurrency"] == PUBLISH["concurrency"] == {"group": "pr-prison-publish",
                                                              "cancel-in-progress": False}


def test_upload_takes_only_the_allowlisted_site():
    assert step(PUSHED, "build", "Upload site")["with"]["path"] == "_site"


# -- the allowlist step, run in bash ------------------------------------------

ALLOWLIST = step(PUSHED, "build", "Copy the site files (allowlist)")["run"]


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def run_allowlist(tmp_path, files, symlink=None):
    src = tmp_path / "src"
    src.mkdir()
    git("init", "-q", cwd=src)
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text)
    if symlink:
        os.symlink(symlink[1], src / symlink[0])
    git("add", "-A", cwd=src)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "site", cwd=src)
    return subprocess.run(["bash", "-c", ALLOWLIST], cwd=tmp_path, capture_output=True, text=True)


SITE = {"index.html": "<html></html>", "state.json": '{"data_as_of": "2026-12-11T19:00:00Z"}'}

needs_bash = pytest.mark.skipif(shutil.which("bash") is None or os.name != "posix", reason="bash on POSIX")


@needs_bash
def test_allowlist_copies_exactly_the_two_files(tmp_path):
    p = run_allowlist(tmp_path, SITE)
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
    p = run_allowlist(tmp_path, files)
    assert p.returncode != 0 and "must hold exactly" in p.stdout
    assert not (tmp_path / "_site").exists()


@needs_bash
def test_allowlist_refuses_a_symlink(tmp_path):
    p = run_allowlist(tmp_path, {"index.html": "x"}, symlink=("state.json", "/proc/self/environ"))
    assert p.returncode != 0 and "regular files" in p.stdout
    assert not (tmp_path / "_site").exists()


@needs_bash
@pytest.mark.parametrize("state", ["not json", "[1, 2]"])
def test_allowlist_refuses_a_bad_state(tmp_path, state):
    p = run_allowlist(tmp_path, dict(SITE, **{"state.json": state}))
    assert p.returncode != 0
    assert not (tmp_path / "_site").exists()


@needs_bash
def test_allowlist_prints_no_file_names(tmp_path):
    p = run_allowlist(tmp_path, dict(SITE, **{"::warning::x": "x"}))
    assert p.returncode != 0 and "::warning::x" not in p.stdout + p.stderr
