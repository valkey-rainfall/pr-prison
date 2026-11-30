"""Minimal GitHub REST client (used for Actions runs and compare only;
PR data comes from GraphQL, see gql.py).

Token comes from PR_PRISON_TOKEN (preferred) or GITHUB_TOKEN. Unauthenticated
use works for development against small repos, at 60 requests/hour.
"""

from __future__ import annotations

import os
import time

import requests

API = "https://api.github.com"
TOKEN_ENV_VARS = ("PR_PRISON_TOKEN", "GITHUB_TOKEN")


class GitHubError(RuntimeError):
    pass


def token_from_env():
    """Return (token, env_var_name) or (None, None)."""
    for var in TOKEN_ENV_VARS:
        value = os.environ.get(var)
        if value:
            return value, var
    return None, None


class GitHub:
    def __init__(self, token=None, session=None):
        self.token_source = None
        if token is None:
            token, self.token_source = token_from_env()
        self.token = token
        self.calls = 0
        self.http = session or requests.Session()
        self.http.headers["Accept"] = "application/vnd.github+json"
        self.http.headers["X-GitHub-Api-Version"] = "2022-11-28"
        if self.token:
            self.http.headers["Authorization"] = f"Bearer {self.token}"

    def get(self, path, params=None):
        url = path if path.startswith("http") else f"{API}{path}"
        self.calls += 1
        resp = self.http.get(url, params=params, timeout=30)
        if resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0":
            reset = int(resp.headers.get("X-RateLimit-Reset", "0"))
            wait = max(0, reset - int(time.time()))
            hint = "" if self.token else " (set PR_PRISON_TOKEN to raise the limit to 5000/hr)"
            raise GitHubError(f"rate limited; resets in {wait}s{hint}")
        if resp.status_code >= 400:
            raise GitHubError(f"GET {url} -> {resp.status_code}: {resp.text[:200]}")
        return resp

    def get_json(self, path, params=None):
        return self.get(path, params).json()

    def paginate(self, path, params=None, max_pages=30):
        """Follow Link headers, return the concatenated list."""
        params = dict(params or {})
        params.setdefault("per_page", 100)
        url, results = path, []
        for _ in range(max_pages):
            resp = self.get(url, params)
            params = None  # the 'next' URL carries the query string
            results.extend(resp.json())
            url = resp.links.get("next", {}).get("url")
            if not url:
                break
        return results
