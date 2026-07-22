"""PR Prison CLI."""

from __future__ import annotations

import argparse
import sys
import time

from .config import load_config
from .gh import GitHub, GitHubError, TOKEN_ENV_VARS
from .poller import Poller, parse_time, write_state_atomic


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pr-prison", description="Mission control for group PR-review sessions.")
    ap.add_argument("command", choices=["poll"], help="poll: run the session poller, writing state.json")
    ap.add_argument("--config", default="config.yaml", help="path to config.yaml")
    ap.add_argument("--start", default="now", help="meeting start: 'now' or '2026-07-24 12:00 -0700'")
    ap.add_argument("--state-file", default="state.json", help="where to write dashboard state")
    ap.add_argument("--once", action="store_true", help="poll a single time and exit")
    ap.add_argument("--limit", type=int, default=None, help="cap PRs fetched (dev / unauthenticated testing)")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    gh = GitHub()
    if gh.token:
        print(f"pr-prison: authenticated via ${gh.token_source}", file=sys.stderr)
    else:
        vars_hint = " or ".join(f"${v}" for v in TOKEN_ENV_VARS)
        print(f"pr-prison: UNAUTHENTICATED (60 req/hr) — set {vars_hint} for live sessions", file=sys.stderr)

    start = parse_time(args.start)
    poller = Poller(gh, cfg, start, limit=args.limit)

    while True:
        try:
            state, _ = poller.poll_once()
        except GitHubError as e:
            print(f"pr-prison: poll failed: {e}", file=sys.stderr)
            if args.once:
                return 1
            time.sleep(cfg.poll_seconds)
            continue
        write_state_atomic(state, args.state_file)
        backlog = state["backlog"]
        print(
            f"pr-prison: open={backlog['open_count']} (Δ{backlog['session_delta']:+d}) "
            f"freed={state['freed']['merged']}m/{state['freed']['closed']}c "
            f"comments={state['comments']['count']} -> {args.state_file}",
            file=sys.stderr,
        )
        if args.once:
            return 0
        time.sleep(cfg.poll_seconds)


if __name__ == "__main__":
    sys.exit(main())
