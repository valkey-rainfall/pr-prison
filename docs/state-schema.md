# state.json schema (schema_version 4)

One JSON object, written atomically on every poll. Times are ISO 8601
UTC strings ending in "Z". A count that cannot be known yet (a window
that has not started) is null, never 0. No field holds a login, a
display name or a per-person number.

Window names: `room` (the meeting), `global` (the week around it),
`pre_meeting` (from `windows.assignments_sent` to room start; null when
not configured), and `test_room` (only when `windows.test_room` is
configured: a test run before the meeting, with the same fields as
`room`). Windows are half-open: start <= t < end.

Changes within version 4 (2026-12-04, owner decision: TSC decisions are
not tracked): outcome kind `decision_recorded` and the window block
`decisions` are gone, and there is no decision point (rules key
`points.decision` is ignored if set). New counted kinds
`blocked_with_reason` and `sent_to_tsc` (see by_kind), which earn no
points. The schema version stays 4: a reader that looks for `decisions`
finds it missing, which an older state could already be, and unknown
kinds keep their raw name. The TSC court (`tsc` in courts and turns)
and `backlog.major_decision_pending` are unchanged.

Changes from version 3: top-level `rules`, `rules_changed_at` and
`bounties`; feed `score` / `breakdown` gain `base`, `bounty`, `effort`,
`neglect` and `version`; new turn `abandoned_candidate` (reason
`no_response_after_nudge`) with its court bucket `possibly_abandoned`
in `courts.now` and `courts.series`; `turns.*.by_turn` has an
`abandoned_candidate` key; errors "rules file", "review backfill", "PR
file lookup", "secondary open PRs". Points are now locked per scored
round (see "Rule versions" below). Comments and thread replies by
`bot_comment_accounts` that contain a `bot_comment_markers` string
(default "robo-rain", case-insensitive) are bot activity. New window
field `template_comments`.

Changes from version 2: `data_as_of`, `victories`, `backlog.truncated_prs`,
outcome kinds `review_given` (replaces `feedback_given`) and
`comment_given`, feed flag `approved_on_older_head`, turn reason
`reviewer_replied`, and new `levels` fields (geometric levels, points
series). `levels.max_level`, `levels.thresholds` and
`levels.previous_threshold` are gone (`prev_threshold` replaces the last);
`levels.reached[]` items are `{level, at, threshold}`.
Points include the secondary repos (`by_repo`), and feed events carry
`repo`, `score`, `points` and `breakdown`.

Scope (owner decision): every window counts EVERY qualifying outcome on
every configured repo (primary and secondary) inside the window, by any
human reviewer, on any PR. Points, levels, `levels.series`, `by_repo`,
`prs_with_outcome`, `by_kind`, `rereviews`, `nudges`, the feed and the
victories `inbox_zero` and `year_old_cleared` are NOT limited to
assigned or pool PRs. Only the assigned-PR numbers are:
`assigned_total`, `assigned_open_at_start`, `assigned_with_outcome`,
`courts` of the room window only with `room_scope: assigned` (the
default `all` counts all open PRs),
`turns.assigned_open`, `assignments.*`, the feed flag `assigned`, and
the `room_clear` victory.

Rule versions (non-retroactive). The scoring rules come from config.yaml
and the rules file (`rules_file`, re-read on each poll when its mtime
changed). A valid change appends a version effective at that poll; an
invalid file keeps the current version and adds an error ("rules
file"). Edge cases:

- Every scored round uses the version in force at the
  event's own time. Version 1 covers everything before version 2,
  including events older than the first poll.
- An event that happened before a change but is first seen after it
  (search lag, a restart) is scored with the OLD version.
- A scored entry is locked: its points, bounty, effort and neglect never
  change, even if the rules, the bot lists or the PR data change later.
  The one exception: a comment_given entry whose text becomes a template
  (a third copy appears) is set to 0 points. Reached levels stay.
- The rules file is read only when its mtime is at least 2 s old; a newer
  file waits for the next poll. Edit a copy, then mv it over rules.yaml.
  A late event with an earlier time than locked entries gets what is
  left of the per-PR cap.
- Levels: a reached level keeps its threshold. Level n+1 needs level n's
  threshold plus step n+1 of the level rule in force when the running
  total crosses it, so a change applies only to levels not reached yet.
- The rules file changing while the collector is stopped becomes a new
  version at the next start.
- `bot_comment_markers` are matched when a comment is fetched (only the
  flag is kept), so a marker change applies to comments fetched after it.

Bounty multiplier: `1 + effort x (1 + neglect)`, taken at the time of
each round-opening event and locked into it; 1.0 for needs_nudge PRs,
PRs not in the reviewer's court, and when `bounty.enabled`
is off. With `bounty_requires_substance` (default false; when true) only a
substantive event gets a bounty: a review with an inline comment or a
body of at least substantial_comment_min_chars, a substantial comment,
or a merge or close made to count by one; others use 1.0. effort = clamp((log10(effective_lines) - 1) / 2, 0, 1) +
core_bonus (0.2) if a changed file is in a core path, clamp 1; neglect =
min(passed_over / k, neglect_cap) with k 352 (default; the committed
rules.yaml sets 484) and cap 2. passed_over =
other PRs (all in-scope repos) with a submitted human non-author review
since the neglect start: the latest of the PR entering the reviewer's
court (its creation, or the last author response after the last
feedback) and the last submitted human non-author review on the PR
itself (any review restarts the clock, even an approval that leaves the
turn with the reviewers). Changed files are the
current head's files when the event is first scored (a PR with no file
list counts its whole size, no core bonus).

```
schema_version        4
generated_at          time this file was written. After a failed poll
                      the last good state is written again with a new
                      generated_at and the error in `errors`
data_as_of            time of the last successful poll (equal to
                      generated_at unless the latest poll failed)
stale_after_s         only in a site built by `pr-prison build-site`
                      (1800): the page marks the data stale when
                      data_as_of is older than this. Absent: 5 minutes
last_full_snapshot    time of the last full open-PR snapshot
title                 config title
primary_repo          "owner/name"
room_window           "test_room" while a test run is on (start <= now
                      < end), else "room": the window the room view
                      shows. A state without it: "room"

windows.<room|test_room|global|pre_meeting>:
  start, end            window bounds
  status                "before" | "during" | "after"
  prs_with_outcome      distinct primary-repo PRs with a counted outcome,
                        any PR, assigned or not (monotonic). by_kind,
                        assigned_*, open_at_start and courts
                        are primary-repo numbers too
  moved_prs             [[number, at], ...]: the primary-repo PRs counted in
                        prs_with_outcome, each with the time of its first
                        counted outcome, oldest first (ties by number).
                        No kind and no login, on purpose (the unlock
                        crowd preview shows every PR the same way)
  by_kind               {merged_after_review, review_given,
                         comment_given, closed_with_reason,
                         blocked_with_reason, sent_to_tsc}: the first
                         counted outcome of each PR (sums to
                         prs_with_outcome). Show closed_with_reason
                         apart from reviews if wanted.
                         blocked_with_reason = a human who is not the
                         author adds stalled, needs-doc-pr or
                         client-changes-needed, and a human non-author
                         comments within 24 h of the label event.
                         sent_to_tsc = the same for
                         major-decision-pending. Both earn no points.
                         major-decision-approved / -deferred (the TSC
                         recording its decision) are not an outcome.
                         review_given = any submitted review by a human
                         who is not the author (approve, request changes,
                         or a comment with a body or a new inline
                         thread). comment_given = a substantial issue
                         comment or review-thread reply (at least
                         substantial_comment_min_chars = 80 characters
                         without quoted lines, or a suggestion block
                         with at least one non-blank line).
  by_repo               [{repo, prs_with_outcome, points}] for every
                        configured repo, primary first: secondary repos
                        (repos.secondary) earn points by the same rules
                        (owner decision); levels.points is the sum
  rereviews             primary-repo review rounds after the first
  review_rounds         review rounds given in the window, all repos
                        (the same scope as points): the scored round
                        entries that are not zeroed. Several reviews or
                        comments before an author response are 1 round,
                        each new round after an author response is +1,
                        a template comment is 0, a round that began
                        before the window is not counted. It drops only
                        when a scored comment later becomes a template
                        copy (zeroed, as its points are).
                        Absent in a state written before 2026-12-08
  template_comments     distinct template texts in the window: a human
                        non-author issue comment (any length) whose
                        normalized text hash (quoted and marker lines,
                        @mentions and numbers removed, lower case) is on
                        at least template_min_prs (3) distinct PRs
                        anywhere in the data (all windows' span). Each
                        copy is a "nudged" event, 0 points. A copy scored
                        before the third copy appeared is set back to 0
                        when it appears (the feed then shows it as
                        nudged)
  nudges                PRs with a "nudged" event (shown, not counted):
                        a short human comment or reply on an inactive PR
                        (turn needs_nudge, or nothing happened on it for
                        author_stale_days)
  assigned_total        PRs in assignments.yaml
  assigned_open_at_start  assigned PRs open at window start (room denominator)
  assigned_with_outcome   of those, PRs with a counted outcome
  open_at_start         primary-repo PRs open at window start, or null
  courts                (room and global only) reviewer-court burn-down
    scope               "all open PRs in the primary repo", or
                        "assigned open PRs" (room window with
                        room_scope: assigned)
    scope_id            "all" or "assigned" (same meaning, for the
                        page). A state without it is from an older
                        collector, whose room courts were "assigned".
    now                 {reviewer, author, tsc, merge_ready,
                         possibly_abandoned, draft}; possibly_abandoned =
                         turn abandoned_candidate (not in reviewer)
    series              [{t, reviewer, author, tsc, merge_ready,
                          possibly_abandoned, draft, to_author,
                          to_reviewer}]; to_* = PRs that moved
                          reviewer->author / author->reviewer since the
                          previous sample. Room: sampled on change (at
                          most every series.room_seconds when unchanged);
                          global: every series.global_seconds.
  levels                (room and global only). Levels never end: step
                        k costs first_step * ratio^(k-1) points (config
                        levels.<window>; defaults room 10 / 1.5, global
                        30 / 1.5); level n needs the sum of n steps
                        (room: 10, 25, 47.5, 81.25, ...)
    level               highest level reached (int, monotonic); 0 at
                        the start. The page shows level + 1, the level
                        being worked on ("Level 1" at 0)
    points              points in the window from every PR (assigned or
                        not), summed over every
                        configured repo (float; persisted, so it
                        never drops). Per PR: review round k is worth
                        w / 2^(k-1) (rounds are review_given,
                        comment_given, merged_after_review and
                        closed_with_reason events between author
                        responses); blocked_with_reason and
                        sent_to_tsc earn nothing; total capped at
                        2.0 * w (rules key points: first_round,
                        round_ratio, per_pr_cap). Each round is then
                        multiplied by its locked bounty.
                        w = 1 unless size_weight is on (then by
                        additions + deletions: <50 -> 1, <300 -> 1.5,
                        <1000 -> 2, else 3; size_weight_bands).
    points_floor        floor(points), for display
    prev_threshold      points needed for the current level (0 at level 0)
    next_threshold      points needed for the next level
    points_in_level     points - prev_threshold (>= 0)
    level_size          next_threshold - prev_threshold
    reached             [{level, at, threshold}] every level reached,
                        lowest first; at = when the running total
                        crossed it; threshold = points that level needed
                        (computed from the config at this poll, so the
                        page need not rebuild it from the level rule)
    series              [{t, points}] points over time: a seed {start, 0},
                        then at most one sample per bucket of
                        series.room_points_seconds (60) or
                        series.global_points_seconds (600) counted from
                        the window start (a later poll in the same
                        bucket replaces that bucket's sample); a last
                        sample at the window end. Persisted across
                        restarts.

assignments:
  loaded, assigned_total, assigned_open_now, attendees (count only),
  pool_total, warnings [text]

backlog (primary repo, now):
  repo, open, draft, ready, ready_no_human_review, major_decision_pending
  open_by_repo          {repo: open PR count} for every configured repo
                        (secondary counts refresh with each full snapshot;
                        null until read)
  truncated_prs         open PRs with more than 50 reviews or more than
                        100 timeline items; old events can be missing
                        for them, so their turn can be wrong
  age_buckets           {all, ready}: {lt_30d, d30_90, d90_365, gt_365d}
                        by creation date
  open_at_room_start, open_at_global_start   (null before the start)
  delta_since_room_start, delta_since_global_start
  series                [{t, open}] sampled during the global window

turns (whose turn, now):
  all_open, assigned_open:
    total, by_turn {author, reviewer, tsc, merge_ready,
    abandoned_candidate, none},
    by_reason {reason: count}, needs_nudge,
    back_to_reviewer_in_room, back_to_reviewer_in_global
  ready_for_rereview    up to 10 PRs handed back to the reviewer (author
                        responded) during the room window, longest
                        waiting first: [{number, title, waiting_since,
                        assigned}]

  turn reasons: draft, major_decision, feedback_given, reviewer_replied
  (a reviewer's reply in a human thread after an author response),
  merge_conflict, ci_failing, needs_nudge, rereview_after_author_response,
  approved, approval_stale_head, needs_more_approvals, first_review,
  review, no_response_after_nudge

  Nudges: an issue comment by anyone but the PR author (human, bot or
  bot_comment_accounts) or a thread-reply-only review by a non-author,
  on a PR in the author's court or needs_nudge, puts it back in the
  author's court with a fresh author_stale_days clock (`since` = the
  last nudge). When that clock runs out with no author response, the
  turn is abandoned_candidate, reason no_response_after_nudge, since =
  the last nudge. It is not in the reviewer's court, the pool or the
  bounties.

feed                  last 20 outcome events of every configured repo,
                      newest first (every event, not only the first of
                      its kind): [{repo, number, title, kind, at,
                      windows, assigned, points, breakdown, score,
                      approved_on_older_head, template, review_state,
                      warden_avatar}]
                      kind: a counted kind, or "nudged" (shown, never
                      counted)
                      windows: the windows the event is in
                      assigned: true only for an assigned primary PR
                      score: {window: {points, round, weight, base,
                      bounty, effort, neglect, version}} = what the
                      event earned in that window (locked when first
                      scored). base = round points after the per-PR
                      cap; points = base x bounty; bounty = the
                      multiplier at the event time (1.0 for a 0-point
                      event); effort, neglect = its parts;
                      version = the rule version used (null when the
                      event earned no entry). round is the
                      review round it opened (1, 2, ...), null when it
                      opened none (it is part of an open round, or it is
                      a blocked_with_reason, sent_to_tsc or nudged
                      event); weight is the size weight (1.0 while
                      size_weight is off)
                      points, breakdown: the room window's score when
                      the event is in the room window, else the first
                      window's; breakdown = that score plus window
                      approved_on_older_head: present (true) only on a
                      merged_after_review event whose approvals were
                      all on an older head commit. Shown, not counted.
                      template: present (true) only on a "nudged" event
                      caused by a template comment (template_comments);
                      absent on a nudge for a short comment on an
                      inactive PR.
                      review_state: present on review_given events
                      ("APPROVED", "CHANGES_REQUESTED", "COMMENTED",
                      "DISMISSED").
                      warden_avatar: optional GitHub avatar URL
                      (https://avatars.githubusercontent.com/u/...,
                      numeric user ID only, never a login) of the human
                      who merged, closed, reviewed, commented or labeled
                      the PR; absent on nudged events or when unknown.

victories             [{id, title, window, reached_at}]: always all three,
                      in this order; reached_at is null until reached,
                      then never changes (persisted):
  room_clear          "Room clear: every assigned PR has a next step";
                      window room: at least one PR is assigned and no
                      assigned open PR is in the reviewer's court
  inbox_zero          "Inbox zero: no PR waiting on a reviewer"; window
                      global: no open non-draft PR of the primary repo
                      is in the reviewer's court
  year_old_cleared    "No year-old PR waiting on a reviewer"; window
                      global: no reviewer's-court PR was created more
                      than 365 days ago
                      A victory is reached at the first poll where its
                      condition holds while its window is "during".

rules                 {current_version, file_error, versions: [{version,
                      effective_at, changed}]}; changed = the top-level
                      rule keys that differ from the previous version
                      ([] for version 1); file_error = the error text of
                      an invalid rules file (old rules stay in force),
                      or null; it stays until a valid file loads
rules_changed_at      effective_at of the newest version when there is
                      more than one, else null (for a short "rules
                      changed" note on the page)

bounties              open PRs of every configured repo in the reviewer's
                      court (not needs_nudge) whose live multiplier is at
                      least bounty.list_min (1.5), highest first:
                      [{number, repo, title, multiplier}]; [] when the
                      bounty is off. Live = computed this poll; the
                      points a review earns use the multiplier at the
                      review time

pool                  up to pool_size pool PRs that are open and not the
                      author's move (author's court, abandoned_candidate
                      or draft): [{number, title, age_days, turn,
                      reason, labels}]

secondary             [{repo, open_now, history: [{t, open, source}]}];
                      source "weekly" (rebuilt from search counts) or
                      "live" (sampled during the global window)

ci (primary repo, push-triggered workflow on the configured branch):
  workflow, branch
  status    {state: passing|failing|unknown, latest_at, failure_began_at,
             failure_began_exact, failure_after_room_start,
             failure_after_global_start}; cancelled/skipped runs ignored
  runs      newest first: last `ci.runs` completed runs plus any in
            progress: [{id, status, conclusion, started_at, finished_at,
            head_sha, html_url, base_sha, commits [{sha, title, pr}],
            total_commits, truncated, range_known, absorbed_runs [run
            ids], covers_multiple_commits, superseded_by_later_run}]
            commits = commits since the previous run that tested
            something (cancelled/skipped runs cover nothing; the next
            run absorbs them), capped at ci.commits_per_run

rate_limit  {remaining, limit, reset_at, points_last_hour,
             points_since_start, calls_since_start, rest_calls_since_start}
errors      [{at, what, error}] last 10 problems, oldest first. what:
            "poll" (the whole poll failed; data_as_of is old),
            "GraphQL" (partial errors: some nodes may be missing),
            "open PR snapshot" (fewer open PRs read than GitHub reports),
            "updated PR search" (more than 1000 results; some updates
            are missing), "review thread lookup", "secondary repos"
            (the secondary delta failed; their points wait),
            "updated PR search (secondary)", "secondary open
            counts", "weekly history", "mainline CI", "rules file"
            (invalid rules file; the old version stays), "review
            backfill" (neglect counts only reviews in fetched PR
            records until it works), "PR file lookup" (effort uses
            the PR size), "secondary open PRs"
history     cross-session totals from sessions/ logs:
            {sessions, total_prs_with_outcome, burndown [{session, end, open_count}]}
```
