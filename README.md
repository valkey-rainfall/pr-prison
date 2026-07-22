# PR Prison 🔒

A mission-control dashboard for **group PR-review sessions**. Get your team
in a room, order food, put PR Prison on the big screen, and burn the open-PR
backlog down together.

Point it at any GitHub repository, feed it a meeting start time, and it
tracks everything that happens from that moment: PRs merged and closed,
review comments left, lines of open diff retired -- live, as the room works.

## What's on the screen

- **The backlog** -- open PR count, with deltas for this session and across
  all sessions, plus a burn-down sparkline. This is the hero metric, and it
  belongs to the whole room.
- **Freed this session** -- PRs merged or closed since the meeting started.
- **Diff cleared (team)** -- total changed lines of the PRs the room closed
  out. Team-wide by design: it makes the big, dense, otherwise-unloved PRs
  the most valuable targets on the board.
- **Celebration ticker** -- the latest merge, with everyone who piled on.
- **Merge queue (maintainers)** -- PRs closest to done: required approvals
  met with CI green, or one approval away. The scarce resource in the room
  is maintainer attention; this queue points it at the highest-leverage
  clicks.
- **Pick up next (reviewers)** -- PRs genuinely waiting on review (not on
  the author), badged: `SMALL+STALE` quick wins, `DENSE` bounties,
  `0 REVIEWS YET` orphans.
- **Crew wall** -- per-person cards (avatar, comments, PRs touched, threads
  resolved / merges). **Deliberately unranked.** Depth over speed: the
  dashboard never orders people, and there is no leaderboard.

## Design principles

1. **The score belongs to the room.** Individual stats are visible but
   never ranked. The number that goes down is the backlog; the number that
   goes up is the team's cleared diff.
2. **Reward the unattractive PRs.** Team-wide LOC-cleared makes the gnarly
   2,000-line review the biggest prize on the board instead of the thing
   everyone avoids.
3. **Only show actionable PRs.** The reviewer queue filters out PRs waiting
   on their author, using review states and last-activity heuristics.
4. **Repo-agnostic.** Everything project-specific lives in `config.yaml`.

## Quickstart

```bash
pip install -e .
cp config.example.yaml config.yaml   # edit: repo, mergers, thresholds
export PR_PRISON_TOKEN=<fine-grained read-only token>   # optional but recommended

# Start a session (meeting begins now):
pr-prison serve --start now

# Or a session that started at a specific time:
pr-prison serve --start "2026-07-24 12:00 -0700"
```

Then open the printed URL (binds to 127.0.0.1) on the meeting-room machine.

`pr-prison serve` runs the poller and a tiny static file server in one
process: the poller snapshots the repo at the session start time, polls
GitHub on an interval, and writes `state.json`; the page rerenders from
`state.json` every few seconds.

At the end of the meeting, `Ctrl-C` (or `pr-prison end`) writes a session
log to `sessions/`. Commit those logs -- they are the cross-session history
that powers the burn-down chart and the "all sessions" totals.

## Token

Works unauthenticated for small repos / quick tests (60 requests/hour).
For live sessions set `PR_PRISON_TOKEN` (falls back to `GITHUB_TOKEN`) to a
fine-grained personal access token with **read-only public-repo access** --
no write scopes. The token only raises the rate limit to 5,000/hour.

## Status

Prototype. Built for the Valkey open-PR backlog, generic on purpose.
