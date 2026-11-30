# PR Prison

A dashboard collector for **group PR-review sessions**. Get the team in a
room, put the dashboard on the big screen, and work the open-PR backlog
down together.

The collector polls GitHub (GraphQL, read-only), and writes one file,
`state.json`, that a screen renders. This branch (collector v2) is the
collector only; `web/index.html` is the old page with a small adapter so
it keeps rendering until the new screen replaces it.

## Design rules

1. **Nothing rewards lowering the review bar.** There is no raw merge
   count as a score, no approvals per person, no speed or pace metric,
   and no per-person number anywhere in `state.json`. Logins from
   `assignments.yaml` are used only to count attendees.
2. **Count clear next steps, not clicks.** A PR earns an outcome when
   real review moves it forward (see below). Approvals alone count for
   nothing. A careful "changes requested" counts the same as a merge.
3. **Show whose turn it is.** Every open PR is in the author's,
   reviewer's or TSC's court, merge-ready, or a draft. The headline
   number is how many PRs are in the reviewer's court.
4. **Repo-agnostic.** Everything project-specific lives in `config.yaml`.

## The clear-next-step rule

A PR gets an outcome in a window (start inclusive, end exclusive) when,
during that window:

| Kind | When |
|------|------|
| merged_after_review | merged, with a review (see review_given) before the merge. A merge whose approvals are all on an older head commit is flagged `approved_on_older_head` in the feed (shown, not counted) |
| review_given | any submitted review by a human who is not the PR author: APPROVED, CHANGES_REQUESTED, DISMISSED, or COMMENTED with a body or a new inline thread. No length test |
| comment_given | a substantial issue comment or review-thread reply (a COMMENTED review with no body whose inline comments are all replies) by a human non-author: at least `substantial_comment_min_chars` (80) characters without quoted (`>`) lines, or a ```` ```suggestion ```` block with at least one non-blank line |
| closed_with_reason | closed unmerged by a human, with a comment or review by the closer or by a non-author human within 24 h before the close, or closed as DUPLICATE |
| decision_recorded | a human adds major-decision-approved or major-decision-deferred; or adds major-decision-pending with a non-author human comment within 24 h of the label event; or a human who is not the PR author adds stalled, needs-doc-pr or client-changes-needed with a non-author human comment within 24 h of the label event |
| nudged | shown only, never counted: a short (not substantial) human comment or reply on an inactive PR (turn needs_nudge, or nothing happened on it for `author_stale_days`). Short comments on active PRs are ignored |

Whose turn uses a narrower test than review_given: CHANGES_REQUESTED, or
COMMENTED with a body or a new inline thread, hands the PR to the
author; an approval does not. A reply in a human's thread hands it to
the author only after an author response; a reply in a bot's thread
never changes the turn. Whether a review is all replies, and how long
the replies are, is looked up once per review by id (see
`fetch.fetch_review_threads`; reply bodies are reduced to a length),
because reading `replyTo` in the main query costs 14 times more.

"Human" means not a bot: not in the `bots` list, not ending in `[bot]`,
and not a GraphQL actor of type Bot. A PR counts once per window
(`prs_with_outcome`, monotonic).

**Author response** = a commit whose git author is the PR author (not a
"Merge branch ..." merge from the base branch), a force push by the PR
author, or a comment or review by the PR author. Commits by anyone else
are not author responses, but they still make older approvals stale.

**Points and levels.** A review round is one or more review_given,
comment_given, merged_after_review or closed_with_reason events on a PR
with no author response in between. A new round starts after the
author responds. A round that began before the window (such an event
before the window start and no author response since) earns nothing
again inside the window. Round k is worth 1/2^(k-1) points; the first
decision_recorded on a PR earns 1.0 on its own; the total is capped at
2.0 per PR per window. With `size_weight: on` (PENDING an owner
decision, default off) rounds and the cap are multiplied by a size
weight from additions + deletions (<50: 1, 50-299: 1.5, 300-999: 2,
1000 and more: 3; `size_weight_bands`); the decision point is not
weighted. Scored rounds are kept in the cache, so points
never go down. Levels never end: step k costs `first_step *
ratio^(k-1)` points (room 10, 15, 22.5, ... so levels at 10, 25, 47.5, ...; global steps 30, 45, 67.5, ...),
and a reached level is never lost.

**Repos.** The secondary repos (`repos.secondary`) earn points by the
same rules, so window points and levels are the sum over every repo
(`by_repo` splits them). Counts, assignments, courts, turns and the
backlog stay primary-repo numbers.

**Scope.** Points, levels and outcome counts include every qualifying
outcome on every PR in the window, by anyone, assigned or not. Only the
assigned-PR numbers (`assigned_*`, the room courts, `turns.assigned_open`
and the `room_clear` victory) are limited to `assignments.yaml`.

**Victories** are room-wide milestones, reached once and kept:
`room_clear` (during the room window, no assigned PR waits on a
reviewer), `inbox_zero` (during the global window, no open PR waits on a
reviewer) and `year_old_cleared` (during the global window, no PR older
than 365 days waits on a reviewer).

## Whose turn

`rules.classify_turn` decides, in this order: draft -> `none`; TSC labels
(major-decision-pending, -deferred, -pending-auto-approve) -> `tsc`;
human feedback (or a reviewer's reply in a human thread after an author
response) with no author response since -> `author`; merge conflict
or red CI -> `author`; author response after feedback with no review
since -> `reviewer` (rereview); current-head approval with
reviewDecision APPROVED -> `merge_ready`; otherwise `reviewer`. A PR in
the author's court with no author activity for more than
`author_stale_days` (14) is `reviewer` with reason `needs_nudge`.

The ideas behind this classifier (feedback hands the PR to the author,
an author response hands it back, approvals go stale on a new push, TSC
labels own the PR) come from the event-sourced reviewer state machine in
[valkey-io/valkey-maintainer-view](https://github.com/valkey-io/valkey-maintainer-view)
(`scripts/pr_state.py`, `docs/pr-classifier-state-machine-plan.md`).
That repository has no license file, so no code was copied: this is a
smaller, independent implementation.

## Quickstart

```bash
pip install -e '.[dev]'
python3 -m pytest -q --cov=pr_prison --cov-report=term-missing
cp config.example.yaml config.yaml      # edit repos, windows, levels
export PR_PRISON_TOKEN=$(gh auth token) # read-only access is enough

# One full poll, write state.json, exit (for a scheduled GitHub Action):
pr-prison snapshot --out state.json

# Rehearsal with other dates:
pr-prison snapshot --out state.json --room-start now-4h --room-end now \
    --global-start now-7d --global-end now+1d

# Keep state.json current, and serve the page on 127.0.0.1:
pr-prison serve
```

`serve` binds to 127.0.0.1 only. There is no authentication, which is
acceptable only because of the loopback bind; do not change it without
adding auth.

Optional `assignments.yaml` (path in config):

```yaml
assignments:
  5583: some-login
  5596: other-login
pool: [5600, 5601]
```

A PR listed twice is rejected. A missing file is fine.

## Polling and cost

| Step | Interval | GraphQL points |
|------|----------|----------------|
| delta (`updated:>=` search, 25 per page) | 60 s | about 1 |
| full snapshot of open PRs (25 per page) + secondary counts + 30 min repair delta | 15 min | about 23-25 for 518 PRs |
| weekly history of secondary repos (search counts, 20 per query) | once a day before the global window, then frozen | about 1 per repo |
| first run (backfill since the earliest window start) | once | one page per 25 updated PRs |
| thread lookup for new COMMENTED reviews with no body and inline comments (`nodes(ids:)`, cached by review id) | after each fetch, only new reviews | about 1 per 100 reviews |
| secondary repos: one `updated:>=` search over all of them (`repo:` qualifiers ORed) | every poll (60 s); 30 minute repair pass every 30 min | about 1 |

That is about 60 + 60 + 4 x 25 = 220 points per hour plus a few for
thread lookups, under the 400 limit.
Mainline CI uses REST: 1 call per 3 minutes plus 1 compare call per new run.
Every response's `rateLimit` is recorded in `state.json` (`rate_limit`).

The cache file (`cache.json`) keeps PR records, thread lookups, sampled
series, scored rounds, reached levels, victories and CI commit ranges,
so a restart loses nothing. It holds no token and no comment text
(bodies are reduced to a length when parsed).

The poll loop survives any error: it records the error in `errors` and
writes the last good state again with the current `generated_at`, so
the screen can show that `data_as_of` is old.

## state.json

See `docs/state-schema.md`.

## Session logs

At the end of the meeting, Ctrl-C writes `sessions/session-N.json` with
room-level totals. Commit them to keep cross-session history.

## Status

Prototype. Built for the Valkey open-PR backlog, generic on purpose.
