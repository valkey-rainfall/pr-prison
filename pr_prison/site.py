"""Static public site: the page plus state.json, and nothing else.

build_site() writes exactly SITE_FILES into a directory. The list is an
allowlist: no cache, no rules or config file, no session logs, no token.
Both files are checked before they are written:

- state.json must be a JSON object, and neither file may contain a
  GitHub token (the values of the token environment variables, or any
  string shaped like a GitHub token).
- index.html must use relative URLs only, so the site works from a
  sub-path such as https://<owner>.github.io/<repo>/.

build_site() adds "stale_after_s" to the state (default 1800): the Action
publishes every 10 minutes, so the page must not mark it stale after the
room screen's 5 minutes. Push publishing (every 6 minutes, inside the
Pages limit of 10 builds per hour) uses --stale-after 900.

publish_pages() commits the built site to the gh-pages branch of a git
remote, one fast-forward commit per call, never a force push. It writes
to no other branch, and refuses a gh-pages branch that holds any file
not in SITE_FILES, so it can never empty a branch with real content.

With publish --dispatch, dispatch_deploy() then asks the deploy-dispatched
workflow (on the default branch) to deploy the gh-pages tip, so the Pages
source can stay "GitHub Actions".
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit

from .gh import TOKEN_ENV_VARS

SITE_FILES = ("index.html", "state.json")
PAGES_BRANCH = "gh-pages"
STALE_AFTER_S = 1800   # page marks the public data stale after 30 minutes
STALE_AFTER_RANGE = (60, 86400)   # allowed stale_after_s: 1 minute to 1 day

PUSH_TOKEN_ENV = "PR_PRISON_PUSH_TOKEN"
SECRET_ENV_VARS = tuple(TOKEN_ENV_VARS) + ("GH_TOKEN", PUSH_TOKEN_ENV)

# Classic, fine-grained, OAuth, user-to-server, server-to-server and
# refresh tokens (https://github.blog/2021-04-05-behind-githubs-new-authentication-token-formats/).
TOKEN_PATTERN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")

# A URL that starts at the host root ("/x", "//host/x") breaks under a
# sub-path. Absolute https:// links to other sites are fine.
ROOT_URL_PATTERNS = (
    re.compile(r"""\b(?:src|href|action|poster|data)\s*=\s*["']?/""", re.I),
    re.compile(r"""\bfetch\(\s*["'`]/"""),
    re.compile(r"""\burl\(\s*["']?/""", re.I),
    re.compile(r"""\b(?:import|importScripts)\(\s*["'`]/"""),
)


class SiteError(Exception):
    """The site cannot be built or published safely."""


def page_html():
    return (resources.files("pr_prison") / "web" / "index.html").read_text(encoding="utf-8")


def find_secrets(text, environ=None):
    """Names of the secrets found in text (never the secret itself)."""
    environ = os.environ if environ is None else environ
    found = [var for var in SECRET_ENV_VARS if len(environ.get(var) or "") >= 8 and environ[var] in text]
    if TOKEN_PATTERN.search(text):
        found.append("a GitHub token pattern")
    return found


def root_relative_urls(html):
    """Lines (1-based) of index.html with a URL that starts at the host root."""
    return sorted({html.count("\n", 0, m.start()) + 1 for p in ROOT_URL_PATTERNS for m in p.finditer(html)})


def _check(name, text, environ):
    secrets = find_secrets(text, environ)
    if secrets:
        raise SiteError(f"{name} contains {', '.join(secrets)}; nothing was written")


def check_stale_after(value):
    """The stale threshold in seconds as an int in STALE_AFTER_RANGE.
    Accepts an int or a decimal string; raises ValueError otherwise."""
    low, high = STALE_AFTER_RANGE
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"stale threshold must be whole seconds, got {value!r}")
    if isinstance(value, str):
        if not (value.strip().isascii() and value.strip().isdigit()):
            raise ValueError(f"stale threshold must be whole seconds, got {value!r}")
        value = int(value)
    if not low <= value <= high:
        raise ValueError(f"stale threshold must be {low} to {high} seconds, got {value}")
    return value


def build_site(out_dir, state_text, html=None, environ=None, stale_after_s=STALE_AFTER_S):
    """Write SITE_FILES into out_dir. out_dir must be missing, empty, or
    hold only SITE_FILES (an earlier build); anything else is refused so
    a wrong --out never mixes private files into the site. The state is
    written with "stale_after_s" set. Returns the written paths."""
    html = page_html() if html is None else html
    try:
        state = json.loads(state_text)
    except ValueError as e:
        raise SiteError(f"state.json is not valid JSON: {e}") from None
    if not isinstance(state, dict):
        raise SiteError("state.json must hold a JSON object")
    try:
        state["stale_after_s"] = check_stale_after(stale_after_s)
    except ValueError as e:
        raise SiteError(str(e)) from None
    state_text = json.dumps(state, indent=1)
    bad = root_relative_urls(html)
    if bad:
        raise SiteError(f"index.html has root-relative URLs (lines {bad}); the site must work from a sub-path")
    _check("index.html", html, environ)
    _check("state.json", state_text, environ)

    out = Path(out_dir)
    if out.exists():
        if not out.is_dir():
            raise SiteError(f"{out} exists and is not a directory")
        extra = sorted(p.name for p in out.iterdir() if p.name not in SITE_FILES)
        if extra:
            raise SiteError(f"{out} holds files that are not part of the site: {', '.join(extra)}")
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in (("index.html", html), ("state.json", state_text)):
        path = out / name
        tmp = out / f".{name}.tmp"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        written.append(path)
    return written


# --- push-based publishing --------------------------------------------------

def _git_env(remote_url, environ):
    """Environment for git. For an https remote the push token goes in
    an http.extraHeader set through GIT_CONFIG_* variables (git >= 2.31):
    never on the command line, never in a config file, never in the URL."""
    # GIT_TRACE_CURL and friends can print the auth header (GIT_TRACE_REDACT=0).
    env = {k: v for k, v in {**os.environ, **environ}.items()
           if not k.startswith(("GIT_CONFIG_", "GIT_TRACE")) and k != "GIT_CURL_VERBOSE"}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_AUTHOR_NAME="pr-prison", GIT_AUTHOR_EMAIL="pr-prison@users.noreply.github.com",
               GIT_COMMITTER_NAME="pr-prison", GIT_COMMITTER_EMAIL="pr-prison@users.noreply.github.com")
    if remote_url.startswith("https://"):
        token = environ.get(PUSH_TOKEN_ENV)
        if not token:
            raise SiteError(f"set ${PUSH_TOKEN_ENV} (contents: write on this repo) to push to {remote_url}")
        basic = _basic(token)
        host = remote_url.split("/", 3)[2]
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"http.https://{host}/.extraheader",
                   GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}")
    return env


def _basic(token):
    """The basic-auth credential git sends for the push token."""
    return base64.b64encode(f"x-access-token:{token}".encode()).decode()


def _redact(text, environ):
    """Remove every secret env value, and the push token's basic-auth form."""
    secrets = [environ.get(var) for var in SECRET_ENV_VARS]
    if environ.get(PUSH_TOKEN_ENV):
        secrets.append(_basic(environ[PUSH_TOKEN_ENV]))
    for value in secrets:
        if value and len(value) >= 8:
            text = text.replace(value, "***")
    return TOKEN_PATTERN.sub("***", text)


def _git(args, cwd, env, check=True):
    p = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if check and p.returncode != 0:
        msg = _redact((p.stderr or p.stdout).strip(), env)
        raise SiteError(f"git {args[0]} failed: {msg[:400]}")
    return p


def publish_pages(site_dir, remote_url, message="pr-prison snapshot", environ=None, retries=2):
    """Commit SITE_FILES from site_dir onto the gh-pages branch of
    `remote_url` and push it as a fast-forward. The branch is created as
    an orphan when it does not exist; an existing branch whose tip holds
    any other file is refused. A rejected push (another publisher won
    the race) is retried on top of the new tip, at most `retries` more
    times. Returns the new commit sha."""
    environ = dict(os.environ if environ is None else environ)
    if "@" in urlsplit(remote_url).netloc:
        raise SiteError("the remote URL must not hold credentials; use $" + PUSH_TOKEN_ENV)
    env = _git_env(remote_url, environ)
    branch = PAGES_BRANCH
    for name in SITE_FILES:
        if not (Path(site_dir) / name).is_file():
            raise SiteError(f"{site_dir} has no {name}; run build-site first")
    ref = f"refs/heads/{branch}"
    with tempfile.TemporaryDirectory(prefix="pr-prison-pages-") as work:
        _git(["init", "-q"], work, env)
        _git(["remote", "add", "origin", remote_url], work, env)
        for attempt in range(retries + 1):
            remote_has = _git(["ls-remote", "--heads", "origin", ref], work, env).stdout.strip() != ""
            if remote_has:
                _git(["fetch", "-q", "--depth", "1", "origin", f"+{ref}:refs/remotes/origin/{branch}"], work, env)
                tip = f"refs/remotes/origin/{branch}"
                files = _git(["ls-tree", "-r", "--name-only", tip], work, env).stdout.split("\n")
                other = sorted(f for f in files if f and f not in SITE_FILES)
                if other:
                    raise SiteError(f"{branch} on {remote_url} is not a pr-prison site: it holds "
                                    f"{', '.join(other[:5])}{' ...' if len(other) > 5 else ''}; nothing was pushed")
                _git(["checkout", "-q", "-B", branch, tip], work, env)
            else:   # a new orphan branch: no parent commit
                _git(["symbolic-ref", "HEAD", ref], work, env)
                _git(["update-ref", "-d", ref], work, env)
            # Only the allowlisted files are ever in the tree.
            _git(["rm", "-q", "-r", "--cached", "--ignore-unmatch", "."], work, env)
            for p in Path(work).iterdir():
                if p.name != ".git":
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
            for name in SITE_FILES:
                shutil.copyfile(Path(site_dir) / name, Path(work) / name)
            _git(["add", "--", *SITE_FILES], work, env)
            _git(["commit", "-q", "--allow-empty", "-m", message], work, env)
            push = _git(["push", "-q", "origin", f"HEAD:{ref}"], work, env, check=False)
            if push.returncode == 0:
                return _git(["rev-parse", "HEAD"], work, env).stdout.strip()
            err = _redact((push.stderr or push.stdout).strip(), env)
            if attempt == retries or not re.search(r"rejected|fetch first|non-fast-forward", err):
                raise SiteError(f"git push failed: {err[:400]}")
    raise SiteError("git push failed")   # not reached


# --- deploy dispatch (fast push over Actions) -------------------------------

DISPATCH_EVENT = "pr-prison-deploy"
API_URL = "https://api.github.com"
_GITHUB_REMOTE = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
_SHA = re.compile(r"^[0-9a-f]{40}$")


def github_repo(remote_url):
    """'owner/name' of an https://github.com/owner/name(.git) remote, else None."""
    m = _GITHUB_REMOTE.match(remote_url or "")
    return f"{m.group(1)}/{m.group(2)}" if m else None


def dispatch_deploy(repo, sha, environ=None, session=None):
    """Send a repository_dispatch event (DISPATCH_EVENT) whose payload holds
    only the pushed gh-pages commit `sha` (logged by the workflow; it
    deploys the gh-pages tip, whatever the payload says). Uses the push token (fine-grained Contents
    write is enough for POST /repos/{owner}/{repo}/dispatches). Raises
    SiteError, with secrets redacted, unless GitHub answers 204."""
    environ = dict(os.environ if environ is None else environ)
    token = environ.get(PUSH_TOKEN_ENV)
    if not token:
        raise SiteError(f"set ${PUSH_TOKEN_ENV} to send the deploy dispatch")
    if not _SHA.match(sha or ""):
        raise SiteError(f"not a commit sha: {sha!r}")
    if session is None:
        import requests   # installed dependency; imported here so build-site needs no network stack
        session = requests.Session()
    url = f"{API_URL}/repos/{repo}/dispatches"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    body = {"event_type": DISPATCH_EVENT, "client_payload": {"sha": sha}}
    try:
        resp = session.post(url, headers=headers, json=body, timeout=30)
    except Exception as e:  # noqa: BLE001 - any transport error is a failed dispatch
        raise SiteError(_redact(f"{type(e).__name__}: {e}", environ)[:300]) from None
    if resp.status_code != 204:
        raise SiteError(_redact(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}", environ))
