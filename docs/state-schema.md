# state.json schema (schema_version 2)

One JSON object, written atomically on every poll. Times are ISO 8601
UTC strings ending in "Z". A count that cannot be known yet (a window
that has not started) is null, never 0. No field holds a login, a
display name or a per-person number.

Window names: `room` (the meeting), `global` (the week around it),
`pre_meeting` (from `windows.assignments_sent` to room start; null when
not configured). Windows are half-open: start <= t < end.

```
schema_version        2
generated_at          time of this poll
last_full_snapshot    time of the last full open-PR snapshot
title                 config title
primary_repo          "owner/name"

windows.<room|global|pre_meeting>:
  start, end            window bounds
  status                "before" | "during" | "after"
  prs_with_outcome      distinct PRs with a counted outcome (monotonic)
  by_kind               {merged_after_review, feedback_given,
                         closed_with_reason, decision_recorded}: the
                         first counted outcome of each PR (sums to
                         prs_with_outcome)
  rereviews             review rounds after the first, summed over PRs
  nudges                PRs with a "nudged" event (shown, not counted)
  assigned_total        PRs in assignments.yaml
  assigned_open_at_start  assigned PRs open at window start (room denominator)
  assigned_with_outcome   of those, PRs with a counted outcome
  open_at_start         primary-repo PRs open at window start, or null
  decisions             {pending_at_start: PRs labeled
                         major-decision-pending at window start,
                         decided: of those, PRs merged after review,
                         closed with a reason, or given a decision label}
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
  levels                (room and global only)
    level, max_level    levels reached so far (monotonic)
    points              review-round points in the window (float; can
                        drop if an outcome is undone, the level does not)
    points_floor        floor(points), for display
    previous_threshold  threshold of the current level (0 at level 0)
    next_threshold      next threshold, or null at the top
    thresholds          configured thresholds
    reached             [{level, threshold, at}]

assignments:
  loaded, assigned_total, assigned_open_now, attendees (count only),
  pool_total, warnings [text]

backlog (primary repo, now):
  repo, open, draft, ready, ready_no_human_review, major_decision_pending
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

  turn reasons: draft, major_decision, feedback_given, merge_conflict,
  ci_failing, needs_nudge, rereview_after_author_response, approved,
  approval_stale_head, needs_more_approvals, first_review, review

feed                  last 20 outcome events, newest first:
                      [{number, title, kind, at, windows, assigned}];
                      kind includes "nudged"; windows lists the windows
                      in which this is the PR's first event of that kind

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
errors      [{at, what, error}] last 10 partial failures (the poll went on)
history     cross-session totals from sessions/ logs:
            {sessions, total_prs_with_outcome, burndown [{session, end, open_count}]}
```
