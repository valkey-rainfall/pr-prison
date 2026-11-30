"""Minimal GitHub GraphQL client with retry and rate-limit bookkeeping.

The token comes from PR_PRISON_TOKEN (preferred) or GITHUB_TOKEN at runtime.
It is only ever put in the Authorization header: never logged, never
written to state.json or the cache.

Every query should select `rateLimit { cost remaining limit resetAt }` so
the client can record what each call cost. The client keeps a short ledger
of (time, cost) so the state can show points used in the last hour.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import requests

from .gh import TOKEN_ENV_VARS, token_from_env

GRAPHQL_URL = "https://api.github.com/graphql"
RATE_FIELDS = "rateLimit { cost remaining limit resetAt }"

# HTTP codes worth a retry. GitHub returns 502/504 when a query is too
# heavy to finish in time (for example 50 PRs per page with files).
RETRY_STATUS = {500, 502, 503, 504}


class GraphQLError(RuntimeError):
    pass


def _utcnow():
    return datetime.now(timezone.utc)


class GraphQL:
    def __init__(self, token=None, session=None, retries=4, backoff=2.0, sleep=time.sleep, clock=_utcnow):
        self.token_source = None
        if token is None:
            token, self.token_source = token_from_env()
        if not token:
            vars_hint = " or ".join(f"${v}" for v in TOKEN_ENV_VARS)
            raise GraphQLError(f"GraphQL needs a token: set {vars_hint} (read-only is enough)")
        self.http = session or requests.Session()
        self.http.headers["Authorization"] = f"Bearer {token}"
        self.http.headers["User-Agent"] = "pr-prison-collector"
        self.retries = retries
        self.backoff = backoff
        self.sleep = sleep
        self.clock = clock
        self.calls = 0
        self.points_total = 0
        self.ledger = []          # [(datetime, cost)], pruned to the last hour
        self.last_rate = None     # last rateLimit object GitHub returned
        self.partial_errors = []  # S4: messages of errors that came with data; the caller drains it

    def execute(self, query, variables=None):
        """Run one query. Returns the `data` object. Retries transient errors."""
        payload = {"query": query, "variables": variables or {}}
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = self.http.post(GRAPHQL_URL, json=payload, timeout=60)
            except requests.RequestException as e:
                resp, error = None, f"network error: {type(e).__name__}"
            if resp is not None:
                data, error = self._handle(resp)
                if error is None:
                    return data
            if attempt > self.retries:
                raise GraphQLError(f"giving up after {attempt} attempts: {error}")
            self.sleep(self.backoff * (2 ** (attempt - 1)))

    def _handle(self, resp):
        """(data, None) on success, (None, retryable error text) to retry.
        Raises GraphQLError for errors a retry cannot fix."""
        if resp.status_code in RETRY_STATUS:
            return None, f"HTTP {resp.status_code}"
        if resp.status_code in (403, 429) and _is_secondary_limit(resp):
            wait = int(resp.headers.get("Retry-After", "0") or 0)
            if wait:
                self.sleep(min(wait, 120))
            return None, f"HTTP {resp.status_code} secondary rate limit"
        if resp.status_code >= 400:
            raise GraphQLError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return None, "response body is not a JSON object"
        errors = body.get("errors")
        if errors and not body.get("data"):
            if "RATE_LIMITED" in {e.get("type") for e in errors}:
                raise GraphQLError("GraphQL rate limit exhausted")
            raise GraphQLError(f"GraphQL errors: {errors[0].get('message', '')[:200]}")
        data = body.get("data") or {}
        if errors:
            self.partial_errors.append(
                f"GraphQL partial errors ({len(errors)}): {errors[0].get('message', '')}"[:200])
        self._record(data.get("rateLimit"))
        return data, None

    def _record(self, rate):
        self.calls += 1
        if not rate:
            return
        self.last_rate = rate
        cost = int(rate.get("cost") or 0)
        self.points_total += cost
        now = self.clock()
        self.ledger.append((now, cost))
        cutoff = now - timedelta(hours=1)
        self.ledger = [(t, c) for t, c in self.ledger if t >= cutoff]

    def rate_info(self):
        now = self.clock()
        cutoff = now - timedelta(hours=1)
        rate = self.last_rate or {}
        return {
            "remaining": rate.get("remaining"),
            "limit": rate.get("limit"),
            "reset_at": rate.get("resetAt"),
            "points_last_hour": sum(c for t, c in self.ledger if t >= cutoff),
            "points_since_start": self.points_total,
            "calls_since_start": self.calls,
        }


def _is_secondary_limit(resp):
    if resp.headers.get("Retry-After"):
        return True
    return "secondary rate limit" in resp.text.lower()
