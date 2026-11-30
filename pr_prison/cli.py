"""PR Prison CLI."""

from __future__ import annotations

import argparse
import sys
import time

from .bounty import measure_k
from .config import load_config
from .gh import GitHub, GitHubError, TOKEN_ENV_VARS
from .gql import GraphQL, GraphQLError
from .poller import Collector, write_state_atomic
from .server import start_server
from .sessions import combine_history, load_history, make_session_log, next_session_number, write_session_log


def _status_line(state):
    room, glob, b = state["windows"]["room"], state["windows"]["global"], state["backlog"]
    rate = state["rate_limit"]
    return (f"pr-prison: open={b['open']} room={room['status']} {room['prs_with_outcome']} outcomes "
            f"(assigned {room['assigned_with_outcome']}/{room['assigned_open_at_start']}) "
            f"global={glob['prs_with_outcome']} points/h={rate['points_last_hour']} "
            f"remaining={rate['remaining']}")


def poll_once(collector, past, state_file, last_state):
    """One poll that never raises (S3). On any error the last good state
    is written again with the error and the current generated_at.
    Returns the new last good state."""
    try:
        state = collector.poll()
        state["history"] = combine_history(past, state)
        write_state_atomic(state, state_file)
        print(_status_line(state), file=sys.stderr)
        return state
    except Exception as e:  # noqa: BLE001 - the loop must survive anything during the meeting
        print(f"pr-prison: poll failed: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        stale = collector.stale_state(last_state, e)
        if stale is not None:
            try:
                write_state_atomic(stale, state_file)
            except OSError as w:
                print(f"pr-prison: cannot write {state_file}: {w}", file=sys.stderr)
        return last_state


def _poll_loop(collector, cfg, state_file):
    past = load_history(cfg.session_log_dir)
    last_state = None
    try:
        while True:
            last_state = poll_once(collector, past, state_file, last_state)
            time.sleep(cfg.poll["delta_seconds"])
    except KeyboardInterrupt:
        if last_state is not None and last_state["windows"]["room"]["status"] != "before":
            number = next_session_number(cfg.session_log_dir)
            path = write_session_log(make_session_log(last_state, number), cfg.session_log_dir)
            print(f"\npr-prison: session #{number} logged to {path} - commit it to keep history.", file=sys.stderr)
        else:
            print("\npr-prison: stopped (room window not started, no session log written).", file=sys.stderr)
        return 0


K_WEEKS = 8


def measure_k_command(collector):
    """Print K = distinct PRs reviewed in the last 8 weeks / 2, from the
    review backfill (fetched now if the cache has none). Writes nothing
    but the cache."""
    now = collector.clock()
    if int(collector.cfg.poll["review_backfill_days"]) < K_WEEKS * 7:
        print(f"pr-prison: poll.review_backfill_days must be at least {K_WEEKS * 7} for measure-k", file=sys.stderr)
        return 2
    collector.backfill_reviews(now)
    count, k = measure_k(collector.review_index(), now, K_WEEKS)
    collector.save_cache()
    print(f"distinct PRs reviewed in the last {K_WEEKS} weeks: {count}")
    print(f"K = {k}   (set bounty: {{k: {k}}} in the rules file)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pr-prison", description="Mission control for group PR-review sessions.")
    ap.add_argument("command", choices=["poll", "serve", "snapshot", "measure-k"],
                    help="poll: keep state.json current; serve: poll + dashboard on 127.0.0.1; "
                         "snapshot: one full poll, write state, exit; "
                         "measure-k: print the bounty K from the last 8 weeks of reviews")
    ap.add_argument("--config", default="config.yaml", help="path to config.yaml")
    ap.add_argument("--state-file", "--out", dest="state_file", default="state.json",
                    help="where to write dashboard state")
    ap.add_argument("--cache", default=None, help="cache file (default: config cache_file)")
    ap.add_argument("--port", type=int, default=8321, help="dashboard port (serve mode, loopback only)")
    for name in ("room-start", "room-end", "global-start", "global-end", "assignments-sent"):
        ap.add_argument(f"--{name}", default=None,
                        help=f"override windows {name} (ISO time with offset, or now-4h style)")
    args = ap.parse_args(argv)

    overrides = {k: getattr(args, k) for k in
                 ("room_start", "room_end", "global_start", "global_end", "assignments_sent")}
    cfg = load_config(args.config, overrides=overrides)
    try:
        gql = GraphQL()
    except GraphQLError as e:
        print(f"pr-prison: {e}", file=sys.stderr)
        return 2
    rest = GitHub()
    vars_hint = " or ".join(f"${v}" for v in TOKEN_ENV_VARS)
    print(f"pr-prison: authenticated via ${gql.token_source} (one of {vars_hint})", file=sys.stderr)
    collector = Collector(cfg, gql, rest, cache_path=args.cache)

    if args.command == "measure-k":
        try:
            return measure_k_command(collector)
        except (GraphQLError, GitHubError) as e:
            print(f"pr-prison: measure-k failed: {e}", file=sys.stderr)
            return 1

    if args.command == "snapshot":
        try:
            state = collector.poll(force_full=True)
        except (GraphQLError, GitHubError) as e:
            print(f"pr-prison: snapshot failed: {e}", file=sys.stderr)
            return 1
        state["history"] = combine_history(load_history(cfg.session_log_dir), state)
        write_state_atomic(state, args.state_file)
        print(_status_line(state) + f" -> {args.state_file}", file=sys.stderr)
        return 0

    if args.command == "serve":
        _, url = start_server(args.state_file, args.port)
        print(f"pr-prison: dashboard at {url}  (Ctrl-C to end the session and write the log)", file=sys.stderr)

    return _poll_loop(collector, cfg, args.state_file)


if __name__ == "__main__":
    sys.exit(main())
