"""Deploy a Pages artifact under a build version that is new for each run.

Used by the deploy job of .github/workflows/publish.yml in place of
actions/deploy-pages. That action always sends pages_build_version =
GITHUB_SHA. The publish workflow deploys the same commit every 10
minutes, and GitHub Pages often keeps serving the old artifact when a
deployment repeats a build version, while every status says success
(https://github.com/actions/deploy-pages/issues/383). The Pages API
accepts only a real commit sha as the build version
(https://github.com/orgs/community/discussions/170184).

So each run:

1. creates one commit object with the tree of GITHUB_SHA and GITHUB_SHA
   as its parent. No branch or tag points to it, so no branch changes.
   This is the only write to the repository and needs contents: write;
2. creates the Pages deployment with that sha, the artifact id and the
   job's OIDC token, as actions/deploy-pages does;
3. polls the deployment until it succeeds or fails;
4. fetches the live state.json and fails unless its generated_at is the
   one the build wrote, retrying for a short time. The GitHub Pages CDN
   ignores the query string (a random query still gets x-cache: HIT,
   seen 2026-12-15), so this reads the CDN copy that readers get, not
   the origin. Pages refreshes the CDN when a deploy finishes, but one
   edge can still serve the old copy for a short time (about 40 s was
   seen). If it serves the old copy for longer than the retries (about
   80 s; max-age is 600 s), the run fails although the deploy is fine.

Standard library only: the deploy job checks out the repository but
does not install the package. Run it as `python3 -m pr_prison.pages_deploy`.

Inputs (environment): GITHUB_TOKEN, GITHUB_REPOSITORY, GITHUB_SHA,
GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, GITHUB_API_URL (optional),
ACTIONS_ID_TOKEN_REQUEST_URL and ACTIONS_ID_TOKEN_REQUEST_TOKEN (set by
the runner with id-token: write), ARTIFACT_ID, EXPECTED_GENERATED_AT.
Output: page_url, written to GITHUB_OUTPUT when it is set.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, Optional

# Terminal failure states of a Pages deployment (the same list as
# actions/deploy-pages). Any other state that is not "succeed" is still
# in progress; "deployment_attempt_error" means Pages retries by itself.
FAILED = {
    "deployment_failed",
    "deployment_perms_error",
    "deployment_content_failed",
    "deployment_cancelled",
    "deployment_lost",
}

Api = Callable[..., Any]


class DeployError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib sends the Authorization header again after a redirect, also
    # to another host. Never follow one with a token: fail instead.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)

# Network errors that a retry loop treats as "try again".
TRANSIENT = (OSError, http.client.HTTPException, ValueError)


def http_json(method: str, url: str, token: str, body: Optional[dict] = None,
              timeout: float = 15) -> Any:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "pr-prison-pages-deploy",
    })
    where = urllib.parse.urlsplit(url).path  # no query string in messages
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            text = resp.read().decode()
    except urllib.error.HTTPError as e:
        # The body of a GitHub error is a short JSON message, no secrets.
        detail = e.read().decode(errors="replace")[:500]
        raise DeployError(f"{method} {where}: HTTP {e.code}: {detail}") from None
    return json.loads(text) if text else None


def github_api(base: str, repo: str, token: str) -> Api:
    def call(method: str, path: str, body: Optional[dict] = None) -> Any:
        return http_json(method, f"{base}/repos/{repo}/{path}", token, body)
    return call


def make_build_commit(api: Api, sha: str, label: str) -> str:
    """Create a commit with the tree of `sha` and `sha` as parent.

    Only the commit object is created; no ref is created or moved.
    """
    tree = api("GET", f"git/commits/{sha}")["tree"]["sha"]
    made = api("POST", "git/commits", {
        "message": f"Pages build {label}\n\nSame files as {sha}. No branch points here.",
        "tree": tree,
        "parents": [sha],
    })
    return made["sha"]


def oidc_token(request_url: str, request_token: str) -> str:
    # Same request as core.getIDToken() with no audience.
    got = http_json("GET", request_url, request_token)
    value = got.get("value") if isinstance(got, dict) else None
    if not value:
        raise DeployError("the OIDC token request returned no token")
    print(f"::add-mask::{value}")  # before anything else can print it
    return value


def deployment_id_of(deployment: dict) -> str:
    # As actions/deploy-pages: the id, else the last part of status_url.
    found = deployment.get("id") or str(deployment.get("status_url") or "").rsplit("/", 1)[-1]
    if not found:
        raise DeployError(f"the Pages API returned no deployment id: {sorted(deployment)}")
    return str(found)


def create_deployment(api: Api, artifact_id: int, version: str, oidc: str) -> dict:
    made = api("POST", "pages/deployments", {
        "artifact_id": artifact_id,
        "pages_build_version": version,
        "oidc_token": oidc,
    })
    if not isinstance(made, dict):
        raise DeployError("the Pages API returned no deployment")
    return made


# Time budget, inside the deploy job's timeout-minutes: 10 (600 s). Worst
# case: 4 API calls x 15 s before the wait, the wait (240 s + one 5 s sleep
# + one 15 s call), then the live check (8 x 10 s fetch + 7 x 10 s sleep):
# about 480 s, plus checkout.
def wait_for_deployment(api: Api, deployment_id: str, *, timeout_s: float = 240,
                        interval_s: float = 5, max_errors: int = 10,
                        sleep: Callable[[float], None] = time.sleep,
                        clock: Callable[[], float] = time.monotonic) -> None:
    deadline = clock() + timeout_s
    errors = 0
    status = "unknown"
    while clock() < deadline:
        sleep(interval_s)
        try:
            status = api("GET", f"pages/deployments/{deployment_id}")["status"]
            errors = 0
        except (DeployError, KeyError, TypeError) + TRANSIENT as e:
            errors += 1
            print(f"status check failed ({errors} in a row): {e}")
            if errors >= max_errors:
                raise DeployError(f"{max_errors} status checks failed in a row") from None
            continue
        if status == "succeed":
            return
        if status in FAILED:
            raise DeployError(f"Pages deployment {deployment_id} ended with {status}")
    raise DeployError(f"Pages deployment {deployment_id} did not finish in "
                      f"{int(timeout_s)} s (last status: {status})")


def fetch_generated_at(url: str, timeout: float = 10) -> Optional[str]:
    req = urllib.request.Request(url, headers={
        "Cache-Control": "no-cache", "User-Agent": "pr-prison-pages-deploy"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        state = json.loads(resp.read().decode())
    return state.get("generated_at") if isinstance(state, dict) else None


# The site is public (a private Pages site would answer 404 here, and the
# check would fail).
def check_live(page_url: str, expected: str, *, tries: int = 8, interval_s: float = 10,
               fetch: Callable[[str], Optional[str]] = fetch_generated_at,
               sleep: Callable[[float], None] = time.sleep) -> None:
    """Fail unless the live state.json carries the generated_at of this build."""
    base = page_url if page_url.endswith("/") else page_url + "/"
    seen: Optional[str] = None
    for n in range(1, tries + 1):
        # The CDN ignores the query string, so this reads the CDN copy, not
        # the origin. The random query is kept only as a cheap guard, in
        # case something on the path caches by the full URL.
        url = f"{base}state.json?deploy-check={uuid.uuid4().hex}"
        try:
            seen = fetch(url)
        except TRANSIENT as e:
            seen = f"error: {e}"
        print(f"live check {n}/{tries}: generated_at {seen}, expected {expected}")
        if seen == expected:
            return
        if n < tries:
            sleep(interval_s)
    raise DeployError(f"the live site still serves generated_at {seen}, "
                      f"not {expected} from this build")


def run(env: Dict[str, str], *, api: Optional[Api] = None,
        get_oidc: Optional[Callable[[], str]] = None,
        live_check: Callable[[str, str], None] = check_live,
        wait: Callable[[Api, str], None] = wait_for_deployment) -> str:
    """Deploy and check; return the page URL."""
    expected = env["EXPECTED_GENERATED_AT"].strip()
    if not expected:
        raise DeployError("EXPECTED_GENERATED_AT is empty: the build wrote no generated_at")
    artifact_id = int(env["ARTIFACT_ID"])
    if api is None:
        api = github_api(env.get("GITHUB_API_URL") or "https://api.github.com",
                         env["GITHUB_REPOSITORY"], env["GITHUB_TOKEN"])
    if get_oidc is None:
        def get_oidc() -> str:
            return oidc_token(env["ACTIONS_ID_TOKEN_REQUEST_URL"],
                              env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"])
    sha = env["GITHUB_SHA"]
    label = f"run {env['GITHUB_RUN_ID']} attempt {env.get('GITHUB_RUN_ATTEMPT', '1')}"
    version = make_build_commit(api, sha, label)
    print(f"build version {version} (tree of {sha}, on no branch)")
    oidc = get_oidc()
    deployment = create_deployment(api, artifact_id, version, oidc)
    deployment_id = deployment_id_of(deployment)
    page_url = deployment["page_url"]
    print(f"created Pages deployment {deployment_id} for artifact {artifact_id}")
    # Written now, so the environment URL is set even when a check fails.
    if env.get("GITHUB_OUTPUT"):
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"page_url={page_url}\n")
    wait(api, deployment_id)
    print("Pages reports the deployment succeeded")
    live_check(page_url, expected)
    print(f"live site serves generated_at {expected}")
    return page_url


def main() -> int:
    try:
        run(dict(os.environ))
    except (DeployError, KeyError, TypeError) + TRANSIENT as e:
        print(f"::error::Pages deploy failed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
