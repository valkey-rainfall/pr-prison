# state.json schema (schema_version 3)

One JSON object, written atomically on every poll. Times are ISO 8601
UTC strings ending in "Z". A count that cannot be known yet (a window
that has not started) is null, never 0. No field holds a login, a
display name or a per-person number.

Window names: `room` (the meeting), `global` (the week around it),
`pre_meeting` (from `windows.assignments_sent` to room start; null when
not configured). Windows are half-open: start <= t < end.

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
`courts` of the room window (assigned open PRs),
`turns.assigned_open`, `assignments.*`, the feed flag `assigned`, and
the `room_clear` victory.

```
schema_version        3
generated_at          time this file was written. After a failed poll
                      the last good state is written again with a new
                      generated_at and the error in `errors`
data_as_of            time of the last successful poll (equal to
                      generated_at unless the latest poll failed)
last_full_snapshot    time of the last full open-PR snapshot
title                 config title
primary_repo          "owner/name"

windows.<room|global|pre_meeting>:
  start, end            window bounds
  status                "before" | "during" | "after"
  prs_with_outcome      distinct primary-repo PRs with a counted outcome,
                        any PR, assigned or not (monotonic). by_kind,
                        assigned_*, open_at_start, decisions and courts
                        are primary-repo numbers too
  by_kind               {merged_after_review, review_given,
                         comment_given, closed_with_reason,
                         decision_recorded}: the first counted outcome
                         of each PR (sums to prs_with_outcome). Show
                         closed_with_reason apart from reviews if wanted.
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
  nudges                PRs with a "nudged" event (shown, not counted):
                        a short human comment or reply on an inactive PR
                        (turn needs_nudge, or nothing happened on it for
                        author_stale_days)
  assigned_total        PRs in assignments.yaml
  assigned_open_at_start  assigned PRs open at window start (room denominator)
  assigned_with_outcome   of those, PRs with a counted outcome
  open_at_start         primary-repo PRs open at window start, or null
  decisions             {pending_at_start: PRs labeled
                         major-decision-pending at window start,
                         decided: of those, PRs merged after review,
                         closed with a reason, or given a decision label;
                         a process label counts only with a reason, see
                         README decision_recorded)}
  courts                (room and global only) reviewer-court burn-down
    scope               "assigned open PRs" (room) or "all open PRs in
                        the primary repo" (global)
    now                 {reviewer, author, tsc, merge_ready, draft}
    series              [{t, reviewer, author, tsc, merge_ready, draft,
                          to_author, to_reviewer}]; to_* = PRs that moved
                          reviewer->author / author->reviewer since the
                          previous sample. Room: sampled on change (at
                          most every series.room_seconds when unchanged);
                          global: every series.global_seconds.
  levels                (room and global only). Levels never end: step
                        k costs first_step * ratio^(k-1) points (config
                        levels.<window>; defaults room 10 / 1.5, global
                        30 / 1.5); level n needs the sum of n steps
                        (room: 10, 25, 47.5, 81.25, ...)
    level               highest level reached (int, monotonic)
    points              points in the window from every PR (assigned or
                        not), summed over every
                        configured repo (float; persisted, so it
                        never drops). Per PR: review round k is worth
                        w / 2^(k-1) (rounds are review_given,
                        comment_given, merged_after_review and
                        closed_with_reason events between author
                        responses); the first decision_recorded earns
                        1.0 on its own; total capped at 2.0 * w.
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
    total, by_turn {author, reviewer, tsc, merge_ready, none},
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
  review

feed                  last 20 outcome events of every configured repo,
                      newest first (every event, not only the first of
                      its kind): [{repo, number, title, kind, at,
                      windows, assigned, points, breakdown, score,
                      approved_on_older_head}]
                      kind: a counted kind, or "nudged" (shown, never
                      counted)
                      windows: the windows the event is in
                      assigned: true only for an assigned primary PR
                      score: {window: {points, round, weight}} = what
                      the event earned in that window. round is the
                      review round it opened (1, 2, ...), null when it
                      opened none (it is part of an open round, or it is
                      a decision or a nudge); weight is the size weight
                      (1.0 while size_weight is off; 1.0 for decisions)
                      points, breakdown: the room window's score when
                      the event is in the room window, else the first
                      window's; breakdown = {points, round, weight,
                      window}
                      approved_on_older_head: present (true) only on a
                      merged_after_review event whose approvals were
                      all on an older head commit. Shown, not counted.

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

pool                  up to pool_size pool PRs that are open and not the
                      author's move: [{number, title, age_days, turn,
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
            counts", "weekly history", "mainline CI"
history     cross-session totals from sessions/ logs:
            {sessions, total_prs_with_outcome, burndown [{session, end, open_count}]}
```
