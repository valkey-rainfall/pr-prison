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
4. **Repo-agnostic.** Everything project-specific lives in `config.yaml`
   and the rules file (`rules.yaml`).

## The clear-next-step rule

A PR gets an outcome in a window (start inclusive, end exclusive) when,
during that window:

| Kind | When |
|------|------|
| merged_after_review | merged, with a review (see review_given) before the merge. A merge whose approvals are all on an older head commit is flagged `approved_on_older_head` in the feed (shown, not counted) |
| review_given | any submitted review by a human who is not the PR author: APPROVED, CHANGES_REQUESTED, DISMISSED, or COMMENTED with a body or a new inline thread. No length test |
| comment_given | a substantial issue comment or review-thread reply (a COMMENTED review with no body whose inline comments are all replies) by a human non-author: at least `substantial_comment_min_chars` (80) characters without quoted (`>`) lines, or a ```` ```suggestion ```` block with at least one non-blank line |
| closed_with_reason | closed unmerged by a human, with a comment or review by the closer or by a non-author human within 24 h before the close, or closed as DUPLICATE |
| blocked_with_reason | a human who is not the PR author adds stalled, needs-doc-pr or client-changes-needed, and a non-author human comments (or reviews with a body) within 24 h of the label event. Counted, 0 points |
| sent_to_tsc | a human who is not the PR author adds major-decision-pending, and a non-author human comments (or reviews with a body) within 24 h of the label event. Counted, 0 points |
| nudged | shown only, never counted: a short (not substantial) human comment or reply on an inactive PR (turn needs_nudge, or nothing happened on it for `author_stale_days`). Short comments on active PRs are ignored |

Whose turn uses a narrower test than review_given: CHANGES_REQUESTED, or
COMMENTED with a body or a new inline thread, hands the PR to the
author; an approval does not. A reply in a human's thread hands it to
the author only after an author response; a reply in a bot's thread
never changes the turn. Whether a review is all replies, and how long
the replies are, is looked up once per review by id (see
`fetch.fetch_review_threads`; reply bodies are reduced to a length),
because reading `replyTo` in the main query costs 14 times more.

**TSC decisions are not tracked** (owner decision, 2026-12-04). The TSC
recording its decision (major-decision-approved or
major-decision-deferred) is no outcome, earns no points and is in no
count. Finding that a PR is blocked or needs a TSC decision, with a
reason, is a clear next step (blocked_with_reason, sent_to_tsc) but
earns no points; the explaining comment scores through the normal
review-round rules when it qualifies. The TSC court in the whose-turn
chart and burn-down is unchanged.

So a PR has a **clear next step** in a window (`prs_with_outcome`,
`assigned_with_outcome`) when it got any of: merged_after_review,
review_given, comment_given, closed_with_reason, blocked_with_reason or
sent_to_tsc. nudged never counts.

"Human" means not a bot: not in the `bots` list, not ending in `[bot]`,
and not a GraphQL actor of type Bot. A PR counts once per window
(`prs_with_outcome`, monotonic).

**Bot comments from a human account.** Issue comments and
thread-reply-only reviews by a login in `bot_comment_accounts` (default
`[rainsupreme]`) that contain a `bot_comment_markers` string (default
`["robo-rain"]`, case-insensitive substring; the owner's automation signs
"Comment by Robo-Rain, for my human") are bot activity: 0 points, not a
`nudged` outcome, no feed entry, not a human review. That account's
other comments and all its submitted reviews stay human. With an empty
marker list, every comment of the account is bot activity. The
collector keeps only a `marker_match` flag per comment, never the text
(the flag is computed when a comment is fetched, so a marker change
applies to comments fetched after it).

**Template comments.** Every issue comment carries a 16-character hash
of its normalized text (quoted lines and marker lines removed, @mentions
and numbers removed, lower case, spaces collapsed); the text is never
kept. A human non-author comment whose hash appears on at least
`template_min_prs` (3) distinct PRs in the data (every window's span
together) is a template: it counts as `nudged`, 0 points, whatever its
length or author. Comments that are already bot activity (bots, signed
Robo-Rain comments) stay bot activity. Copies scored before the third
one appeared are set back to 0 points when it appears: the one exception
to "a scored event never changes" (reached levels still stay).

**Author response** = a commit whose git author is the PR author (not a
"Merge branch ..." merge from the base branch), a force push by the PR
author, or a comment or review by the PR author. Commits by anyone else
are not author responses, but they still make older approvals stale.

**Points and levels.** A review round is one or more review_given,
comment_given, merged_after_review or closed_with_reason events on a PR
with no author response in between. A new round starts after the
author responds. A round that began before the window (such an event
before the window start and no author response since) earns nothing
again inside the window. Round k is worth `first_round` x
`round_ratio`^(k-1) points (1, 0.5, 0.25, ...); blocked_with_reason and
sent_to_tsc earn nothing; the total is capped at `per_pr_cap` (2.0) per PR per window (rules key `points`). With `size_weight: on` (PENDING an owner
decision, default off) rounds and the cap are multiplied by a size
weight from additions + deletions (<50: 1, 50-299: 1.5, 300-999: 2,
1000 and more: 3; `size_weight_bands`). There is no decision point: a
rules file that still sets `points.decision` loads fine and the value
is ignored, with no warning. Each scored round is locked in the cache when it is first
scored, so its points never change, with one exception: copies of a
template comment (see above). Levels never end:
step k costs `first_step * ratio^(k-1)` points (room 10, 15, 22.5, ...
so levels at 10, 25, 47.5, ...; global steps 30, 45, 67.5, ...), and a
reached level is never lost.

**Bounties.** A round's points are multiplied by the PR's bounty at the
moment of the review, and that number is locked into the round:
`multiplier = 1 + effort x (1 + neglect)`.

- `effort` in [0, 1] = clamp((log10(effective_lines) - 1) / 2, 0, 1),
  plus `core_bonus` (0.2) when a changed file is in a core path, clamped
  to 1. In valkey-io/valkey, `*.md`, `deps/` and `src/commands.def` are
  ignored and `tests/` and `src/unit/` count at half; core paths are
  `src/cluster*`, `src/replication.c`, `src/rdb*`, `src/aof*`,
  `src/networking.c`, `src/zmalloc*`, `src/defrag*`, `src/server.c`,
  `src/module*`. Doc and website repos count every file, Markdown
  included (`bounty.repos` in the rules). `bounty.default_ignore`
  (default empty) adds patterns that are ignored in every repo, also
  repos with no `bounty.repos` entry. The committed `rules.yaml` sets it
  to lock, vendored and minified files: `*.lock`, `*package-lock.json`,
  `*pnpm-lock.yaml`, `*yarn.lock`, `*go.sum`, `vendor/*`, `*/vendor/*`,
  `*.min.js`, `*.min.css`. Patterns are fnmatch patterns on the full
  path and `*` also matches `/`: `*.lock` also matches `a/Cargo.lock`,
  but a bare `go.sum` would match only the repo root. `third_party/` is
  not ignored: changes to vendored code there are reviewed. The list is
  in the rules file, not a code default, so a change to it is a new rule
  version and older versions keep their effort.
- `neglect` = min(passed_over / `k`, `neglect_cap`). passed_over is the
  number of OTHER PRs, over every in-scope repo, that got a submitted
  human non-author review since the neglect start: the latest of the
  PR entering the reviewer's court (its creation, or the last author
  response after the last feedback) and the last such review on the PR
  itself. Any human review restarts the clock, even when the turn stays
  with the reviewers. `k` defaults to 352 (`pr-prison measure-k` measures it:
  distinct PRs reviewed in the last 8 weeks / 2); the committed
  `rules.yaml` sets 484, measured on 2026-12-05 over the 7 repos.
  `neglect_cap` is 2, so multipliers stay in 1.0 - 4.0.
- Only PRs in the reviewer's court get a bounty. needs_nudge PRs and PRs
  in any other court get 1.0.
- `bounty_requires_substance` (default false). When true, the bounty applies only to
  a review with at least one inline comment or a body of at least
  `substantial_comment_min_chars`, or to a substantial comment. An empty
  approval or a short "please hold" earns its base point with
  multiplier 1.0. A merge or a close gets a bounty only when a review or
  comment that made it count is substantive.
- `state.json` `bounties` lists the open reviewer's-court PRs whose live
  multiplier is at least `list_min` (1.5), for the shared-pool card.

The defaults were calibrated on the Valkey backlog on 2026-11-30 (345
reviewer's-court PRs: mean multiplier about 1.5, max 4.0).

**Rules file and versions.** The scoring rules (`points`,
`substantial_comment_min_chars`, `size_weight`, `size_weight_bands`,
`levels`, `bounty`, `bounty_requires_substance`, `bots`,
`bot_comment_accounts`, `bot_comment_markers`, `template_min_prs`,
`author_stale_days`) can be set in `config.yaml`
and in `rules.yaml` (`rules_file`; a key there replaces the same
config.yaml key). The collector re-reads the rules file on every poll
when its modification time changed and is at least 2 seconds old (a
newer file is read on the next poll). **Edit a copy, then `mv` it over
`rules.yaml`**, so the collector never reads a half-written file. A
valid change adds a rule version (`state.json` `rules`,
`rules_changed_at`); an invalid file keeps the old rules, adds an error
("rules file"), and shows its error in `rules.file_error` until a valid
file loads. Changes are never
retroactive: every event is scored with the version in force at the
event's time, an event already scored keeps its points, and a new level
rule applies only to levels not reached yet. So an event that happened
before a change but is first seen after it (search lag, a restart)
still uses the old rules.

**Repos.** The secondary repos (`repos.secondary`) earn points by the
same rules, so window points and levels are the sum over every repo
(`by_repo` splits them). Counts, assignments, courts, turns and the
backlog stay primary-repo numbers.

**Scope.** Points, levels and outcome counts include every qualifying
outcome on every PR in the window, by anyone, assigned or not. Only the
assigned-PR numbers (`assigned_*`, `turns.assigned_open` and the
`room_clear` victory) are limited to `assignments.yaml`.

**Room view scope** (`room_scope` in `config.yaml`). With `all` (the
default), the room view's big number, whose-turn chart and reviewer-court
burn-down count every open PR in the primary repo, like the world view.
The assigned PRs stay as one fact: "K of M assigned open PRs still
waiting on a reviewer". The page shows no clear-next-step share and no
target (the owner tracks that milestone privately from
`assigned_with_outcome` in `state.json`). No number on the screen is per
person. With `assigned`, the
room courts count only the assigned open PRs, as before: the big number
reads "Assigned PRs waiting on a reviewer", and without an
`assignments.yaml` it reads "No assignments loaded yet". Points, levels,
bounties, rounds and the feed are the same in both. Each scope keeps its
own burn-down series in the cache, so switching starts a new series.

**Test run** (`windows.test_room` in `config.yaml`, optional). A
room-style window before the meeting, for a dry run with real incoming
data, for example `test_room: {start: "2026-12-08T08:00:00-08:00", end:
"2026-12-09T08:00:00-08:00"}`. While it runs (start <= now < end), the
room view shows it: the page opens on the room view, and its big
number, whose-turn chart, points, levels and feed points are those of
the test run. It is a separate window (`windows.test_room` in
state.json, `room_window` names the one the room view shows), so its
points and levels never reach the meeting's room totals; the global
window counts the same outcomes, as it does for the meeting. It must end
before the room window starts, so the two never overlap. The page shows
only the window times, with no "test" word. Stopping `poll` or `serve`
after the test run has started writes a session log marked `"test":
true`, which the cross-session history leaves out. The `room_clear`
victory belongs to the meeting only.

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

**Nudges restart the author's clock.** A nudge is an issue comment by
anyone but the PR author (a human, a bot, or a `bot_comment_accounts`
login), or a thread-reply-only review by a non-author. A nudge on a PR
in the author's court or needs_nudge puts it back in the author's court
with a fresh `author_stale_days` clock (0 points, as before). When that
clock runs out with no author response, the turn is
`abandoned_candidate` (reason `no_response_after_nudge`): its own court
bucket `possibly_abandoned`, not the reviewer's court. An author
response hands the PR back to the reviewer as usual.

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

# Measure the bounty K from the last 8 weeks of reviews:
pr-prison measure-k
```

Edit `rules.yaml` to change scoring rules while the collector runs;
`rules.example.yaml` lists every key with its default.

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
| bounty: open PRs of each secondary repo (25 per page) | with each full snapshot | about 1 per 25 open PRs per repo: 11 for the 6 repos of `config.example.yaml` (valkey-search has 116 open PRs, 5 pages) |

That is about 60 + 60 + 4 x (25 + 11) = 264 points per hour plus a few
for thread lookups, under the 400 limit (a live run on 2026-12-01
measured 180, with 2 secondary repos).

Polls start 60 s apart (`delta_seconds`), counted from the start of the
previous poll, so a slow poll is followed by the next one after 5 s, not
after a whole interval. When a full snapshot is due, a delta poll runs
and writes state first, then the full poll runs. So a review normally
shows within about 2 minutes, even during the 1-2 minute full snapshot.
Mainline CI uses REST: 1 call per 3 minutes plus 1 compare call per new run.
Every response's `rateLimit` is recorded in `state.json` (`rate_limit`).

The cache file (`cache.json`) keeps PR records, thread lookups, sampled
series, scored rounds, reached levels, victories and CI commit ranges,
so a restart loses nothing. It holds no token and no comment text
(bodies are reduced to a length when parsed).

The poll loop survives any error: it records the error in `errors` and
writes the last good state again with the current `generated_at`, so
the screen can show that `data_as_of` is old.

## Public page

The public page is a static site with three files: `index.html`
(the page), `state.json` and `og.png`, the link-preview card. All are
public GitHub data with no per-person numbers, so the page has no login.
`og.png` (1200x630, drawn with Pillow from `state.json` only) shows the
open PRs waiting for a reviewer, their step chart over the window the
page shows by default, and the review rounds given in it; `build-site`
adds og/twitter meta tags for it to the page head, with absolute URLs
from `site_url` in the config. When the card cannot be drawn, the build
leaves it and its image tags out and adds the error to `errors` in
`state.json`; the page is published as before. `build-site` writes only
those files (an allowlist): never the cache, a rules, config or
assignments file, a session log or a token. It refuses an `--out`
directory that holds any other file, refuses a page with a URL that
starts at the host root (the site must work from a sub-path such as
`https://<owner>.github.io/pr-prison/`), and refuses a file that
contains a token value from the environment or a string shaped like a
GitHub token. The state it writes carries `"stale_after_s"`, the age after
which the page marks the data stale: 1800 (30 minutes) by default, for the
10-minute Action; `--stale-after SECONDS` (60 to 86400) sets another value.
Push publishing (Mode B) uses `--stale-after 900`: it publishes every 6
minutes, so 15 minutes means at least one publish was missed.

```bash
# One snapshot, then write the site:
pr-prison build-site --out _site
# Or from a state.json that `pr-prison poll` keeps current:
pr-prison build-site --from-state state.json --out _site
```

GitHub Pages serves from ONE source per repository. Pick one of the two
modes below at go-live (Settings > Pages > Build and deployment >
Source).

**Mode A: GitHub Action (Source: "GitHub Actions").**
`.github/workflows/publish.yml` runs every 10 minutes and on manual
dispatch: it takes a snapshot with the run's `GITHUB_TOKEN` (or the
secret `PR_PRISON_TOKEN` when set, a read-only fine-grained token),
builds the site, uploads it with `actions/upload-pages-artifact` and
deploys it with `pr_prison/pages_deploy.py` (not `actions/deploy-pages`,
which repeats the commit sha as the build version, so Pages can keep
the old files: actions/deploy-pages#383). Each run creates one commit
object with the same files as the run's commit, on no branch, and uses
its sha as the build version; this is why the deploy job has
`contents: write`. The run fails when the live `state.json`, as the
Pages CDN serves it (the CDN ignores query strings, so this is the copy
readers get, not the origin), does not show the new `generated_at`
within about a minute and a half. Scheduled runs do nothing until the repository
variable `PR_PRISON_PUBLISH` is `true`. The config is `config.yaml`
when committed, else `config.example.yaml`; `rules.yaml` and
`assignments.yaml` are read from the repo when present, so a committed
rules change is a new rule version from the first run after the commit.
The collector cache is kept between runs with `actions/cache` (a new
entry per run, the newest restored). If all entries are evicted (unused
for 7 days, or over the 10 GB repo limit) the next run starts from an
empty cache: it backfills from GitHub (about 125 GraphQL points, 3
minutes), and series, reached levels and locked scores start again from
that run, so levels are monotonic only within one cache. A warm run
costs about 35 points (measured 2026-12-04 with the 6 secondary repos of
`config.example.yaml`); 6 runs an hour is about 210 of the 1000 points
an hour that `GITHUB_TOKEN` gets. A change to the repo list runs the
bounty review backfill and the weekly history once more (about 50
points). GitHub can delay scheduled runs, so
expect the page to be 10 to 25 minutes old.

**Mode B: push to a branch (Source: "Deploy from a branch", `gh-pages`,
`/ (root)`).** For a faster update during the room window, a machine
runs the collector and publishes the site to `gh-pages`. A site served
from a branch has a soft limit of 10 builds per hour
([GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)); each publish is one build, so publish
every 6 minutes, never faster. The limit does not apply to Mode A (a
custom Actions workflow).

```bash
export PR_PRISON_TOKEN=...        # read-only, for GitHub reads
export PR_PRISON_PUSH_TOKEN=...   # contents: write on this repo only
pr-prison poll &                  # keeps state.json current (60 s)
while sleep 360; do pr-prison publish --from-state state.json --stale-after 900; done
```

`publish` (without `--from-state` it takes one snapshot first) commits
only `index.html`, `state.json` and `og.png` to the `gh-pages` branch of
`--remote` (default `origin`), creating it as an orphan branch when it
does not exist. It writes to no other branch (`--pages-branch` accepts
only `gh-pages`), and it refuses a `gh-pages` branch that holds any
other file ("not a pr-prison site"), so it can never empty a branch
with real content. Each call adds one commit, "pr-prison snapshot <generated_at>",
and pushes it as a fast-forward; it never force-pushes. A push that
loses a race is retried on top of the new tip. The push token is passed
to git through `GIT_CONFIG_*` environment variables: it is never on the
command line, in a URL or in a file, and git errors are redacted. Expect
the page to be up to about 8 minutes old (6 minutes between publishes,
plus the poll and the Pages build). A room screen that needs fresher data
shows `pr-prison serve` on 127.0.0.1 instead (about 2 minutes old); see
`docs/runbook.md`.

## Page options

URL parameters of the room screen (they can be combined with `&` or `;`;
a doubled leading `?` is accepted too):

- `?view=room` or `?view=world`: fix the view (default: room during the
  room window and for 3 hours after it ends, world at other times).
- `?final=now`: preview the final results screen. The page treats the time
  of its latest data (`data_as_of`) as the end of the room window and shows
  the final screen from the data it has now, client side only. Only the
  exact value `now` turns it on; a PREVIEW tag shows in the header, nothing
  is stored, and the Room/World links drop it. For tests and as a backup.
- `?window=room` or `?window=test_room`: pick the room window by name
  instead of the collector's `room_window` (which goes back to `room` once a
  test run has ended). Example: `?final=now&window=test_room`.
- `?theme=light`: light colours (default: dark).
- `?theme=prison`: the opt-in prison theme. The same data, numbers and
  layout, with a prison look (yellow sign title, warning tape under the
  header, cell bars, a faint searchlight sweeping behind the panels,
  sign-style headings) and themed labels, for example
  "Visit" (reviewer) in the legend, "Back with the author", "Unlocking
  Block C" for level 3 with one key per level reached and tally marks for
  the next steps, and "Release log" with stamps (RELEASED, VISIT,
  DISMISSED). No themed label carries the plain word in brackets: the
  plain page is one key press (T) away. Chart text stays plain, except a
  level marker: "Level 3", where level 3 starts, reads "Block B", the
  block unlocked there. Data text (PR numbers and titles, repo names, the
  commentary) never changes.
- `?theme=plain`: force the plain labels.
- `?theme=prison,light`: both.
- `?jailbreak=demo`: preview the **Jail Break** celebration sequence shortly
  after the page loads.

When a new counted PR outcome (merge, approval, review, close, substantial
comment, blocked, or sent to TSC; not a nudge) arrives in `state.json`, the
page plays a short (~4 s) **Jail Break** celebration showing the PR number
running across the screen and jumping over a barbed-wire wall with spinning
red sirens and the acting GitHub user's profile picture as the warden (using
only the numeric-ID avatar URL, never a login or display name). That full
jail break is for a merge. Every other kind gets its own moment of the same
length, with the same warden: a review or comment is **Key handed over** (the
warden's key opens the PR's cell), a close is **Case closed** (a stamp on the
PR's case file), blocked or sent to TSC is a notice pinned to a board, and a
kind the page does not know gets a general **Next step** stamp. The kinds
that happen most have more than one style. A review or comment gets its key
thrown over, lowered on a chain, or out of a review note. A close gets a
rubber stamp, or a ribbon and a seal. The style comes from a shuffle bag:
every style plays once, in random order, before any style plays again, and a
new round never starts with the style that just played. Only the way the key
or stamp arrives changes. The length, words and glow stay the same, and the
sirens stay with a merge. `?jbseed=<n>` makes the picks repeatable. When one
update brings several outcomes, each one plays in turn, oldest first, with a
short gap between them (one per PR per update, the strongest outcome). The
outcomes already in the feed when the page loads do not play, and the
final-results screen stops the queue. Press `J` to
preview a Jail Break from the current feed (in demo mode a corner button
triggers it too).

Sound is off by default. Press `S` or click the small speaker button in the
bottom-left corner to turn it on (on a tablet with no keyboard, open the page
with `?sound=on`, or `?sound=off`; `1` and `0` work too, and the choice is
saved; then one tap anywhere starts the audio); the page keeps the choice in this browser
(localStorage). The sounds are short 1-bit square waves made in the browser
(alarm bell, siren, footsteps, a thud on landing), at a low volume, one
celebration at a time and never on the final-results screen. Browsers only
start audio after a click or key press on the page, so a saved "on" shows
as a dashed amber button until then. To share the sound over Zoom, tick
**Share sound** in the screen share dialog.

When the group's level rises while the page is open, an unlock scene plays
for about 7 s: the block sign, five cell doors that open one after another
(with sound on, each slides open with a low rattle, a little different per
door, and clanks when it stops; with reduced motion, one clank), the lights, then **CELL BLOCK X
UNLOCKED** with an **UNLOCKED** stamp in the prison theme, or **LEVEL N
REACHED** with **LEVEL UP** in the plain theme. It is for the group only: no
names and no numbers per person. After it, the level panel shows "Level N
reached" and the stamp for 2.5 s. It plays once per rise, waits until the
Jail Breaks in the queue have played (outcomes that arrive during it wait for
it), pauses while the tab is hidden, holds still with reduced motion, and
never plays on the first load of the page or on the final-results screen.

### Preview every celebration

Open [?jailbreak=tour](https://valkey-rainfall.github.io/pr-prison/?jailbreak=tour)
(add `&theme=prison` for the prison theme, `&sound=on` for sound) to see
every celebration in every style in turn, then the unlock scene and the
level-up stamp, with no keyboard: jail break, key handed over (three styles),
case closed (two styles), on hold, sent to the TSC and the general next step.
It uses made-up sample PRs (#0001 to #0009) and changes no data,
count, level or "already seen" list. The PREVIEW tag shows while it runs, and
a **Replay tour** button in the corner plays it again. With sound on, the
page shows "Tap to start" and starts the tour on that tap, so the sound and
the animation line up. It does nothing on the final-results screen.

After the room window ends, the room view shows its final results: the
window's totals (PRs with a clear next step, each outcome kind, points,
"Level N reached" or prison "Cell Block X unlocked", PRs waiting on a
reviewer from start to end), the two charts over the whole window (points
as a running total, no next-level target) and the times each level was
reached. It shows only what was done: no PR lists, shared pool, CI or
waiting times. Counts at the end are the last whose-turn sample at or
before the end, not the collector's latest counts.

The page shows the level the group is working on, starting at "Level 1"
(prison: "Unlocking Block A"). That is state.json's `levels.level`, which
counts the levels reached, plus one.

On the page, the T key switches plain/prison without a reload and the J key
previews the Jail Break celebration (neither fires while typing in a field).
The browser remembers the theme choice (localStorage `prp-theme`); a
`?theme=prison` or `?theme=plain` in the URL wins over it. The default is
plain.

## state.json

See `docs/state-schema.md`.

## Session logs

At the end of the meeting, stop `pr-prison poll` or `serve` with Ctrl-C,
or with `kill <pid>` (SIGINT or SIGTERM) when it runs in the background or
under a service manager. Either way it writes `sessions/session-N.json`
with room-level totals (only when the room window has started). Commit
them to keep cross-session history. Before the meeting, a stop during or
after a test run (`windows.test_room`) logs the test run instead, marked
`"test": true`; history totals skip it.

## Status

Prototype. Built for the Valkey open-PR backlog, generic on purpose.
