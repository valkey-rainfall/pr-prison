"""PR Prison CLI."""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .bounty import measure_k
from .config import DEFAULT_SITE_URL, load_config
from .gh import GitHub, GitHubError, TOKEN_ENV_VARS
from .gql import GraphQL, GraphQLError
from .poller import Collector, write_state_atomic
from .server import start_server
from .site import PAGES_BRANCH, STALE_AFTER_S, SiteError, build_site, check_stale_after, publish_pages
from .sessions import combine_history, load_history, make_session_log, next_session_number, write_session_log


def _status_line(state):
    room, glob, b = state["windows"]["room"], state["windows"]["global"], state["backlog"]
    rate = state["rate_limit"]
    return (f"pr-prison: open={b['open']} room={room['status']} {room['prs_with_outcome']} outcomes "
            f"(assigned {room['assigned_with_outcome']}/{room['assigned_open_at_start']}) "
            f"global={glob['prs_with_outcome']} points/h={rate['points_last_hour']} "
            f"remaining={rate['remaining']}")


def poll_once(collector, past, state_file, last_state, defer_full=False):
    """One poll that never raises (S3). On any error the last good state
    is written again with the error and the current generated_at.
    Returns the new last good state."""
    try:
        state = collector.poll(defer_full=defer_full)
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


STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)
MIN_SLEEP_S = 5


def _stop_polling(signum, frame):
    """SIGINT and SIGTERM end the poll loop like Ctrl-C. A shell starts a
    background job with SIGINT ignored, and a service manager stops a
    process with SIGTERM, so both get this handler."""
    raise KeyboardInterrupt


def next_sleep(started, now, interval):
    """Seconds to wait so polls start `interval` apart. A slow poll (a full
    snapshot) is followed by the next one after MIN_SLEEP_S, not by a whole
    interval, so a review never waits for a slow poll plus a full interval."""
    return max(MIN_SLEEP_S, interval - (now - started))


def _poll_cycle(collector, past, state_file, last_state):
    """One loop step. When a full snapshot is due (and the first one is
    done), a delta poll runs and writes state first, so the slow full
    pass does not delay reviews that landed since the last poll."""
    if collector.open_prs is not None and collector.snapshot_due(collector.clock()):
        last_state = poll_once(collector, past, state_file, last_state, defer_full=True)
    return poll_once(collector, past, state_file, last_state)


def session_window(state):
    """Which window a stop logs: the meeting room once it has started, else
    a test run that has started, else None (nothing to log)."""
    if state is None:
        return None
    windows = state["windows"]
    if windows["room"]["status"] != "before":
        return "room"
    if (windows.get("test_room") or {}).get("status") not in (None, "before"):
        return "test_room"
    return None


def _poll_loop(collector, cfg, state_file, clock=time.monotonic, sleep=time.sleep):
    past = load_history(cfg.session_log_dir)
    last_state = None
    previous = {sig: signal.signal(sig, _stop_polling) for sig in STOP_SIGNALS}
    try:
        while True:
            started = clock()
            last_state = _poll_cycle(collector, past, state_file, last_state)
            sleep(next_sleep(started, clock(), cfg.poll["delta_seconds"]))
    except KeyboardInterrupt:
        for sig in STOP_SIGNALS:   # a second signal must not cut the log write short
            signal.signal(sig, signal.SIG_IGN)
        window = session_window(last_state)
        if window:
            number = next_session_number(cfg.session_log_dir)
            path = write_session_log(make_session_log(last_state, number, window), cfg.session_log_dir)
            kind = "test-run session" if window == "test_room" else "session"
            print(f"\npr-prison: {kind} #{number} logged to {path} - commit it to keep history.", file=sys.stderr)
        else:
            print("\npr-prison: stopped (room window not started, no session log written).", file=sys.stderr)
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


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


def site_command(args, take_snapshot, site_url=None):
    """build-site and publish. The state comes from --from-state, or
    from one snapshot (take_snapshot() returns the state dict). site_url:
    the config's (None: read it from --config when that file exists)."""
    if site_url is None:
        site_url = _site_url(args.config)
    try:
        if args.from_state:
            state_text = Path(args.from_state).read_text(encoding="utf-8")
        else:
            state = take_snapshot()
            if state is None:
                return 1
            state_text = json.dumps(state, indent=1)
        if args.command == "build-site":
            if not args.out:
                print("pr-prison: build-site needs --out DIR", file=sys.stderr)
                return 2
            build_site(args.out, state_text, stale_after_s=args.stale_after, site_url=site_url)
            print(f"pr-prison: site written to {args.out}", file=sys.stderr)
            return 0
        when = (json.loads(state_text) or {}).get("generated_at") or "unknown time"
        remote = resolve_remote(args.remote)
        with tempfile.TemporaryDirectory(prefix="pr-prison-site-") as site:
            build_site(site, state_text, stale_after_s=args.stale_after, site_url=site_url)
            sha = publish_pages(site, remote, f"pr-prison snapshot {when}")
        print(f"pr-prison: published {when} to {PAGES_BRANCH} ({sha[:12]})", file=sys.stderr)
        return 0
    except (OSError, SiteError) as e:
        print(f"pr-prison: {args.command} failed: {e}", file=sys.stderr)
        return 1


def _site_url(path):
    """site_url of the config file at path; the default when the file is
    missing or cannot be read (a --from-state build needs no config)."""
    if not Path(path).is_file():
        return DEFAULT_SITE_URL
    try:
        return load_config(path).site_url
    except (OSError, ValueError) as e:
        print(f"pr-prison: {path}: {e}; using site_url {DEFAULT_SITE_URL}", file=sys.stderr)
        return DEFAULT_SITE_URL


def resolve_remote(remote):
    """A git remote name of the current repo -> its URL; a URL or path as is."""
    if "/" in remote or ":" in remote:
        return remote
    p = subprocess.run(["git", "remote", "get-url", remote], capture_output=True, text=True)
    if p.returncode != 0:
        raise SiteError(f"no git remote named {remote!r} here; pass --remote URL")
    return p.stdout.strip()


def _stale_after(text):
    try:
        return check_stale_after(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pr-prison", description="Mission control for group PR-review sessions.")
    ap.add_argument("command", choices=["poll", "serve", "snapshot", "measure-k", "build-site", "publish"],
                    help="poll: keep state.json current; serve: poll + dashboard on 127.0.0.1; "
                         "snapshot: one full poll, write state, exit; "
                         "measure-k: print the bounty K from the last 8 weeks of reviews; "
                         "build-site: write the public site (index.html + state.json) to --out DIR; "
                         "publish: commit the site to gh-pages and push (needs $PR_PRISON_PUSH_TOKEN)")
    ap.add_argument("--config", default="config.yaml", help="path to config.yaml")
    ap.add_argument("--state-file", default="state.json", help="where to write dashboard state")
    ap.add_argument("--out", default=None,
                    help="snapshot/poll/serve: same as --state-file; build-site: the site directory")
    ap.add_argument("--from-state", default=None,
                    help="build-site/publish: use this state.json instead of taking a snapshot")
    ap.add_argument("--pages-branch", default=PAGES_BRANCH, choices=[PAGES_BRANCH],
                    help="publish: the branch to commit the site to; only gh-pages is allowed")
    ap.add_argument("--remote", default="origin", help="publish: git remote name, URL or path")
    ap.add_argument("--stale-after", type=_stale_after, default=STALE_AFTER_S, metavar="SECONDS",
                    help=f"build-site/publish: the page marks data stale after this many seconds "
                         f"(60 to 86400, default {STALE_AFTER_S}; 900 for push publishing every 6 minutes)")
    ap.add_argument("--cache", default=None, help="cache file (default: config cache_file)")
    ap.add_argument("--port", type=int, default=8321, help="dashboard port (serve mode, loopback only)")
    for name in ("room-start", "room-end", "global-start", "global-end", "assignments-sent"):
        ap.add_argument(f"--{name}", default=None,
                        help=f"override windows {name} (ISO time with offset, or now-4h style)")
    args = ap.parse_args(argv)
    site_mode = args.command in ("build-site", "publish")
    if args.out and not site_mode:
        args.state_file = args.out
    if site_mode and args.from_state:
        return site_command(args, None)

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

    def take_snapshot():
        try:
            state = collector.poll(force_full=True)
        except (GraphQLError, GitHubError) as e:
            print(f"pr-prison: snapshot failed: {e}", file=sys.stderr)
            return None
        state["history"] = combine_history(load_history(cfg.session_log_dir), state)
        return state

    if site_mode:
        return site_command(args, take_snapshot, cfg.site_url)

    if args.command == "snapshot":
        state = take_snapshot()
        if state is None:
            return 1
        write_state_atomic(state, args.state_file)
        print(_status_line(state) + f" -> {args.state_file}", file=sys.stderr)
        return 0

    if args.command == "serve":
        _, url = start_server(args.state_file, args.port)
        print(f"pr-prison: dashboard at {url}  (Ctrl-C to end the session and write the log)", file=sys.stderr)

    return _poll_loop(collector, cfg, args.state_file)


if __name__ == "__main__":
    sys.exit(main())
