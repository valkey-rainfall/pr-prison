"""The two Pages workflows: triggers, least-privilege permissions, pinned
actions, the deploy concurrency layout, and deploy-dispatched's scripts
(run for real in bash against small git repos)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from pr_prison.site import DISPATCH_EVENT

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
DEPLOY_GROUP = {"group": "pr-prison-pages-deploy", "cancel-in-progress": False}


def load(name):
    data = yaml.safe_load((WORKFLOWS / name).read_text())
    data["on"] = data.pop(True)   # YAML 1.1 reads the key `on` as True
    return data


DISPATCHED = load("deploy-dispatched.yml")
PUBLISH = load("publish.yml")
JOB = DISPATCHED["jobs"]["deploy"]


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
    assert list(DISPATCHED["jobs"]) == ["deploy"]
    assert JOB["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    assert JOB["environment"]["name"] == "github-pages"


def test_actions_are_pinned_to_the_same_shas_as_publish():
    pins = uses(DISPATCHED)
    assert pins and all(re.fullmatch(r"actions/[\w./-]+@[0-9a-f]{40}", u) for u in pins), pins
    publish = {u.split("@")[0]: u for u in uses(PUBLISH)}
    for u in pins:
        assert publish[u.split("@")[0]] == u


def test_it_deploys_the_gh_pages_tip_not_the_payload_sha():
    # Fix 1: run order is not guaranteed, so the payload must not choose the commit.
    checkout = step(DISPATCHED, "deploy", "Check out the gh-pages tip")
    assert checkout["with"] == {"ref": "gh-pages", "path": "src", "persist-credentials": False}
    main = step(DISPATCHED, "deploy", "Check out the default branch")
    assert main["with"] == {"path": "main", "fetch-depth": 0, "persist-credentials": False}
    payload_users = [s["name"] for s in JOB["steps"] if "client_payload" in str(s)]
    assert payload_users == ["Log the trigger"]
    for s in JOB["steps"]:
        assert "${{" not in s.get("run", "")   # nothing is pasted into bash


def test_deploys_share_one_job_level_group():
    # Fix 2: job level, so a publish.yml run whose jobs are skipped never
    # takes the waiting slot; both deploy jobs share it, so they never overlap.
    assert "concurrency" not in DISPATCHED
    assert JOB["concurrency"] == DEPLOY_GROUP
    assert PUBLISH["jobs"]["deploy"]["concurrency"] == DEPLOY_GROUP
    assert "concurrency" not in PUBLISH["jobs"]["build"]
    assert PUBLISH["concurrency"]["group"] != DEPLOY_GROUP["group"]   # publish.yml's own snapshot group


def test_the_tip_is_read_inside_the_group():
    # The tip is checked out in the same job that holds the group and
    # deploys, so a later run never deploys older data.
    names = [s["name"] for s in JOB["steps"]]
    assert names.index("Check out the gh-pages tip") < names.index("Deploy to GitHub Pages")
    assert names[-1] == "Deploy to GitHub Pages"


def test_upload_takes_only_the_allowlisted_site():
    assert step(DISPATCHED, "deploy", "Upload site")["with"]["path"] == "_site"


# -- the scripts, run in bash -------------------------------------------------

LOG = step(DISPATCHED, "deploy", "Log the trigger")["run"]
ALLOWLIST = step(DISPATCHED, "deploy", "Copy the site files (allowlist)")["run"]
FROM_MAIN = step(DISPATCHED, "deploy", "Check index.html came from the default branch")["run"]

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


def new_repo(tmp_path, name="src"):
    src = tmp_path / name
    src.mkdir()
    git("init", "-q", cwd=src)
    return src


def bash(script, cwd, sha=None):
    env = dict(os.environ, SHA=sha) if sha is not None else dict(os.environ)
    return subprocess.run(["bash", "-c", script], cwd=cwd, env=env, capture_output=True, text=True)


SITE = {"index.html": "<html></html>", "state.json": '{"data_as_of": "2026-12-11T19:00:00Z"}'}


@needs_bash
@pytest.mark.parametrize("sha, shown", [
    ("0123456789abcdef0123456789abcdef01234567", True),
    ("A" * 40, False), ("a" * 40 + "\n", False), ("::warning::x" + "a" * 28, False),
])
def test_log_prints_the_payload_only_when_it_is_a_commit_id(tmp_path, sha, shown):
    p = bash(LOG, tmp_path, sha)
    assert p.returncode == 0 and "deploying the gh-pages tip" in p.stdout
    assert (sha in p.stdout) is shown
    assert "::warning::" not in p.stdout


@needs_bash
def test_log_without_a_payload(tmp_path):
    p = bash(LOG, tmp_path, "")
    assert p.returncode == 0 and "not a commit id" in p.stdout


V1, V2 = "<html>v1</html>\n", "<html>v2</html>\n"


def main_repo(tmp_path):
    """A default-branch repo whose pr_prison/web/index.html was V1, then V2."""
    main = new_repo(tmp_path, "main")
    (main / "README.md").write_text("<html>other</html>\n")
    for text in (V1, V2):
        (main / "pr_prison" / "web").mkdir(parents=True, exist_ok=True)
        (main / "pr_prison" / "web" / "index.html").write_text(text)
        git("add", "-A", cwd=main)
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "page", cwd=main)
    return main


@needs_bash
@pytest.mark.parametrize("page, ok", [
    (V2, True),                          # the current page on main
    (V1, True),                          # an older page main has had
    ("<html>other</html>\n", False),     # bytes main has, but not at that path
    ("<html>v2</html>", False),          # one byte different
    ("<script>x()</script>", False),
])
def test_index_html_must_be_a_version_from_main(tmp_path, page, ok):
    # Fix 3: a leaked push token cannot deploy other HTML through this path.
    main_repo(tmp_path)
    commit(new_repo(tmp_path), dict(SITE, **{"index.html": page}))
    p = bash(FROM_MAIN, tmp_path)
    assert (p.returncode == 0) is ok, p.stdout + p.stderr
    if not ok:
        assert "is not a version of pr_prison/web/index.html" in p.stdout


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
