# PR Prison operator runbook

For the meeting week: worldwide window Mon Dec 7 to Sun Dec 13
(2026-12-06T10:00Z to 2026-12-14T12:00Z), room window Fri Dec 11,
11:00-15:00 PT. All times below are Pacific time (PT) unless they end in Z.

Public page: https://valkey-rainfall.github.io/pr-prison/
Repo: https://github.com/valkey-rainfall/pr-prison

How the parts work is in the README; this file only says what to do.
Background: [Public page](../README.md#public-page) (Mode A and Mode B),
[Polling and cost](../README.md#polling-and-cost),
[Session logs](../README.md#session-logs),
[Quickstart](../README.md#quickstart).

Rules for every step:

- Never put a token in a file, a commit, a chat or a screen share. Type it
  with `read -rs` (shown below), so it is not in your shell history.
- Never serve the page on anything but 127.0.0.1. `pr-prison serve` binds
  to 127.0.0.1 only and has no option to change that. Do not add port
  forwarding, a tunnel, or `python3 -m http.server` without
  `--bind 127.0.0.1`.
- Do not create GitHub activity (reviews, comments, labels) to test the
  dashboard. Use real work only.
- Only one GitHub Pages source is active at a time: "GitHub Actions"
  (Mode A) or "Deploy from a branch" (Mode B). The other mode's output is
  not shown.

## 1. Go-live with Mode A (GitHub Action)

Mode A: a workflow runs every 10 minutes, takes a snapshot and deploys the
page. Data on the page is 10-25 minutes old. Deadline: Sat Dec 5, 2:00.

1. Open https://github.com/valkey-rainfall/pr-prison/settings/pages.
   Under "Build and deployment", set Source to **GitHub Actions**.
   Good: the page says the site is built by GitHub Actions. There is no
   site yet; that is expected.
2. Open the Actions tab, click the **publish** workflow, click
   **Run workflow** (branch `main`), then **Run workflow** again.
   Or, in a terminal: `gh workflow run publish.yml --repo valkey-rainfall/pr-prison`.
   Good: the run has two green jobs, `build` and `deploy`, after about
   3-5 minutes (the first run has no cache, so its snapshot takes about
   3.5 minutes). The `deploy` job shows the page URL.
   If it fails: open the red step and read the log.
   - Pages error in `deploy`: step 1 was not saved; do it again.
   - GraphQL or permission errors in `build`: add the token fallback
     (step 5), then run it again.
3. Check the published data:

   ```bash
   curl -s "https://valkey-rainfall.github.io/pr-prison/state.json?t=$(date +%s)" \
     | python3 -c 'import json,sys; s=json.load(sys.stdin); print(s["data_as_of"], s["backlog"]["open"], "errors:", s["errors"], "rules error:", s["rules"]["file_error"])'
   ```

   Good: `data_as_of` is a few minutes old, open is about 500-520,
   `errors: []`, `rules error: None`.
   If `errors` is not empty: read the `what` and `error` fields. A
   GraphQL or "rate limit" error means the run's token cannot do the job:
   add the token fallback (step 5) and run the workflow again.
4. Turn on the 10-minute schedule: Settings > Secrets and variables >
   Actions > **Variables** tab > **New repository variable**.
   Name `PR_PRISON_PUBLISH`, value `true`.
   Or: `gh variable set PR_PRISON_PUBLISH --body true --repo valkey-rainfall/pr-prison`.
   Good: within about 10-20 minutes a scheduled **publish** run appears
   and is green; `data_as_of` from step 3 moves forward.
5. Optional token fallback, only if step 2 or 3 showed token errors.
   Create a fine-grained personal access token at
   https://github.com/settings/personal-access-tokens/new:
   repository access **Public repositories (read-only)**, no other
   permissions, expiry about 14 days. Add it as an Actions secret:
   Settings > Secrets and variables > Actions > **Secrets** tab >
   **New repository secret**, name `PR_PRISON_TOKEN`.
   Or: `gh secret set PR_PRISON_TOKEN --repo valkey-rainfall/pr-prison`
   (it asks for the value). The workflow uses it instead of the run's
   own token.
6. Open the public page in a browser. Good: the world view shows live
   numbers and no yellow STALE mark.

To turn Mode A off:

- Stop updates, keep the last page online: set the variable
  `PR_PRISON_PUBLISH` to `false` (or delete it). Scheduled runs are
  then skipped. A manual run still works.
- Take the site offline: Settings > Pages and unpublish the site, or
  `gh api -X DELETE repos/valkey-rainfall/pr-prison/pages`. Do this only
  when the week is over.

## 2. Switch to Mode B for the room window (Dec 11), and back

Mode B: a laptop runs the collector and pushes the page to the
`gh-pages` branch every 6 minutes. A switch takes about 5 minutes. Do it
by 10:30 on Dec 11.

Pages limit: a site served from a branch has a soft limit of **10 builds
per hour** ([GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)). Each publish is one build, so
Mode B publishes every 6 minutes, never faster. More builds can be queued
or skipped, and the page then falls behind. The limit does not apply to
Mode A (a custom Actions workflow). So in Mode B the public page is up to
about 8 minutes old (6 minutes between publishes, plus the poll and the
Pages build). For the room screen, see 2c.

You need, once (do it before the Dec 9 rehearsal):

- A read token for GitHub data. First choice: a fine-grained token at
  https://github.com/settings/personal-access-tokens/new with repository
  access **Public repositories (read-only)** and no other permissions,
  expiry 7-14 days. Second choice: `gh auth token` (your own gh login).
  It works, but it is usually a full token with write scopes, and the
  poller only needs to read.
- A push token: fine-grained token at
  https://github.com/settings/personal-access-tokens/new, resource owner
  `valkey-rainfall`, **Only select repositories: pr-prison**, repository
  permission **Contents: Read and write** (Metadata read-only is added by
  itself), expiry 7-14 days. Nothing else.
- A laptop with Python 3.9+, git 2.31+, and a clone of the repo with the
  package installed. Use the same directory for the rehearsal and the
  meeting, so its `cache.json` is reused:

  ```bash
  git clone https://github.com/valkey-rainfall/pr-prison.git
  cd pr-prison
  python3 -m venv .venv && . .venv/bin/activate && pip install .
  [ -f config.yaml ] || cp config.example.yaml config.yaml
  ```

### 2a. Mode A to Mode B (no gap)

Keep this order: the old page stays online until the new source serves.

1. Terminal 1, in the clone (`. .venv/bin/activate` first):

   ```bash
   git pull                      # current rules.yaml and assignments.yaml
   pip install .                 # publish uses the installed page, so reinstall after a pull
   read -rs PR_PRISON_TOKEN && export PR_PRISON_TOKEN   # paste the read-only token, press Enter
   pr-prison serve
   ```

   Without a read-only token, use `export PR_PRISON_TOKEN=$(gh auth token)`
   instead of the `read -rs` line (second choice, see "You need, once").
   Good: `dashboard at http://127.0.0.1:8321/`, then a status line
   `pr-prison: open=... room=...` within about 4 minutes (cold) or 1
   minute (warm cache). The local page works at
   http://127.0.0.1:8321/?view=room.
2. Terminal 2, same directory:

   ```bash
   . .venv/bin/activate
   read -rs PR_PRISON_PUSH_TOKEN && export PR_PRISON_PUSH_TOKEN   # paste the push token, press Enter
   while sleep 360; do pr-prison publish --from-state state.json --stale-after 900 \
       --remote https://github.com/valkey-rainfall/pr-prison.git; done
   ```

   `sleep 360` keeps Mode B at 10 builds per hour (the Pages limit above).
   `--stale-after 900` makes the public page show STALE when its data is
   over 15 minutes old, which means at least one publish was missed (the
   Action's default is 30 minutes, because it runs only every 10 minutes).
   Good: every 6 minutes `pr-prison: published <time> to gh-pages (<sha>)`.
   The first line comes after 6 minutes; to publish at once, run the
   `pr-prison publish ...` line once by hand before the loop.
   The first run creates the `gh-pages` branch. The public page does not
   change yet.
   If it fails: see "Pages not updating" in section 7.
3. Settings > Pages > Source: **Deploy from a branch**, Branch
   **gh-pages**, folder **/ (root)**, **Save**.
   Good: in the Actions tab a **pages build and deployment** run starts
   and turns green in about 1 minute.
4. Check with the `curl` command from section 1 step 3. Good: `data_as_of`
   is at most about 8 minutes old and moves every 6 minutes.
5. Stop Mode A: set the variable `PR_PRISON_PUBLISH` to `false`.
   A scheduled **publish** run that started before this may fail in its
   `deploy` job; that is harmless.

### 2b. Mode B back to Mode A (after the meeting)

1. Stop terminal 1 first, after 15:00 (section 6). Then stop the loop in
   terminal 2 with Ctrl-C and publish the final state once more with the
   default 30-minute limit, so the page does not show STALE while you
   switch back:

   ```bash
   pr-prison publish --from-state state.json \
     --remote https://github.com/valkey-rainfall/pr-prison.git
   ```

   Good: one more "published" line.
2. Settings > Pages > Source: **GitHub Actions**.
3. Actions > **publish** > **Run workflow**. Good: green in 3-5 minutes,
   and the `curl` check shows fresh `data_as_of`. Until then the last
   Mode B page stays online.
4. Set `PR_PRISON_PUBLISH` to `true`.
5. Revoke the tokens that were only for the meeting, at
   https://github.com/settings/personal-access-tokens: delete the push
   token, and the read-only token if you made one for the laptop. If the
   `PR_PRISON_TOKEN` Actions secret was only for this week, delete it
   after the week ends (Settings > Secrets and variables > Actions, or
   `gh secret delete PR_PRISON_TOKEN --repo valkey-rainfall/pr-prison`).
   Good: the tokens are no longer in the list.

The world view's points and levels come from each mode's own cache. They
can differ a little after a switch. That is expected.

### 2c. Room screen on Dec 11: four choices

The repo owner picks one before the rehearsal. All four keep every
server on 127.0.0.1; none binds to 0.0.0.0 or opens a port to the network.

| Choice | What drives the room screen | Data age on the room screen | Depends on |
|---|---|---|---|
| (a) Pi shows the public page | Pi kiosk at the Pages URL (section 4) | up to about 8 minutes in Mode B | Pages, the venue network, the laptop's publish loop |
| (b) Laptop | The Mode B laptop runs `pr-prison serve`; its browser shows http://127.0.0.1:8321/?view=room, to the room screen by HDMI or by Zoom share (section 3) | about 2 minutes | the laptop and its network, not Pages |
| (c) Pi runs the collector | The Pi runs `pr-prison serve` with a read-only token; its kiosk shows http://127.0.0.1:8321/?view=room | about 2 minutes | the Pi and its network, not Pages |
| (d) Pi shows the public page, fast push over Actions (2d) | Pi kiosk at the Pages URL (section 4); the laptop pushes every 60 s with `--dispatch` and the `deploy-dispatched` workflow deploys each push | about 1.5-3 minutes | Pages, Actions, the venue network, the laptop's publish loop |

For (c), set the Pi up like the laptop (clone, `pip install .`,
`config.yaml`, section 2 "You need, once"), with the fine-grained
read-only token only, never the push token. Start it at least 10 minutes
before use, so its first poll is done. The public page for remote
viewers then still comes from Mode A or Mode B. Two collectors with two
tokens is fine; do not run two on the same token.

### 2d. Fast push over Actions (choice d)

Instead of the 2a/2b switch, the Pages source stays **GitHub Actions** all
day. The laptop pushes to `gh-pages` every 60 seconds with
`pr-prison publish --dispatch`. After each push, publish sends a
`repository_dispatch` event (`pr-prison-deploy`), and the
**deploy-dispatched** workflow (`.github/workflows/deploy-dispatched.yml`,
on `main`) deploys the current `gh-pages` tip with `actions/deploy-pages`.
A late or repeated run therefore deploys the newest data, never older data.
The workflow deploys only when `index.html` on `gh-pages` is exactly a
version of `pr_prison/web/index.html` from `main`, so install the laptop's
`pr-prison` from an up-to-date `main` (2a step 1: `git pull` and
`pip install .`). The 10 builds per hour limit is only for sites
built from a branch, so it does not apply. The public page is about 1.5-3
minutes old (poll, publish loop, workflow queue and deploy). Mode B from a
branch (2a, 2b) still works as before; do not use both on the same day.

Once, before the rehearsal (owner):

1. Settings > Pages: Source is **GitHub Actions** (as after section 1).
   Do not switch it to a branch for this choice.
2. Settings > Environments > **github-pages** > "Deployment branches and
   tags": check that `main` is allowed (GitHub adds this rule when the
   Pages source is GitHub Actions). Nothing to add: a `repository_dispatch`
   run uses the default branch as its ref, so the `main` rule covers it.
3. Tokens as in section 2 "You need, once". The push token (this repo
   only, Contents read and write) is also enough to send the dispatch
   event; no other permission is needed.

Switch on (by 10:30 on Dec 11):

1. Set the variable `PR_PRISON_PUBLISH` to `false`, so the 10-minute
   **publish** workflow does not deploy older data between the pushes.
2. Terminal 1: `pr-prison serve` as in 2a step 1.
3. Terminal 2, after the first status line in terminal 1:

   ```bash
   . .venv/bin/activate
   read -rs PR_PRISON_PUSH_TOKEN && export PR_PRISON_PUSH_TOKEN   # paste the push token, press Enter
   while sleep 60; do pr-prison publish --from-state state.json --stale-after 300 --dispatch \
       --remote https://github.com/valkey-rainfall/pr-prison.git; done
   ```

   `--stale-after 300` makes the page show STALE after 5 minutes, like the
   local room screen.
   Good: every minute "published ..." and "deploy requested for ...";
   in the Actions tab a green **deploy-dispatched** run for each push; the
   `curl` check from section 1 step 3 shows `data_as_of` at most about 3
   minutes old.
   If it fails:
   - "push to gh-pages succeeded (...), but the deploy dispatch failed":
     the data is on the branch but not deployed. HTTP 401 or 403 means the
     push token is wrong or expired (make a new one, section 2); the next
     loop run sends a new dispatch.
   - A **deploy-dispatched** run fails in "Copy the site files
     (allowlist)": the branch holds a file other than `index.html` and
     `state.json`; ask the owner.
   - It fails in "Check index.html came from the default branch": the
     laptop's page is not a version from `main` (an old or changed
     install). In the clone: `git switch main`, `git pull`, `pip install .`;
     the next loop run publishes the right page.
   - It fails in `deploy` with an environment protection error: check
     step 2 above.
   - A run shows "cancelled": a newer dispatch replaced it while it
     waited. Nothing is lost: the newer run deploys the newest tip.

Switch off (after 15:00):

1. Stop terminal 1 with Ctrl-C (session log, section 6). Stop the loop in
   terminal 2 with Ctrl-C, then publish once with the default 30-minute
   limit, still with `--dispatch`, so it is deployed:
   `pr-prison publish --from-state state.json --dispatch --remote
   https://github.com/valkey-rainfall/pr-prison.git`.
2. Set `PR_PRISON_PUBLISH` to `true`. Mode A takes over from its next run;
   to update at once, use **Run workflow** on **publish**.
3. Revoke the meeting tokens (2b step 5).

## 3. Laptop room screen (choice b) and fallback

Use this for choice (b) in 2c, or as the fallback when the public page
or the venue network fails, or when Mode B publishing does not work.

1. On the laptop, in the clone: `pr-prison serve` (section 2a step 1).
   If Mode B already runs, it is the same process: do not start a second
   one.
2. Open http://127.0.0.1:8321/?view=room in a browser on the laptop and
   press F11 for full screen.
3. Room screen: connect the room display to the laptop by HDMI, instead of
   the Pi. Remote attendees: share that browser window in Zoom.
4. Good: the clock moves, "updated HH:MM" is at most 2 minutes old, no
   STALE mark. The local page marks data STALE after 5 minutes.

Never bind the server to 0.0.0.0 or share it over the network. If
someone else needs the page, use the public page or Zoom screen sharing.
Keep the laptop on power and turn off sleep while it runs.

## 4. Raspberry Pi as a display only

In choices (a) and (d) of 2c the Pi only shows the public page: it runs no
collector and holds no token. In choice (c) it also runs `pr-prison serve`
and shows http://127.0.0.1:8321/?view=room instead of the Pages URL.
These steps are for Raspberry Pi OS (Bookworm, desktop); names can differ
on other images.

1. Time: run `timedatectl`. Good: "System clock synchronized: yes". The
   page's clock and STALE mark use the Pi's clock, so a wrong clock shows
   wrong countdowns and false STALE marks.
2. Screen blanking off: `sudo raspi-config` > Display Options > Screen
   Blanking > **No** (or Preferences > Raspberry Pi Configuration >
   Display). Reboot if it asks.
3. Resolution: Preferences > Screen Configuration, right-click the HDMI
   output > Resolution > **1920x1080** > Apply.
4. Start the kiosk browser (the command is `chromium` on newer images):

   ```bash
   chromium-browser --kiosk --noerrdialogs --disable-infobars \
     "https://valkey-rainfall.github.io/pr-prison/?view=room"
   ```

   Use `?view=world` before the meeting day. Alt+F4 closes the kiosk.
5. What to check on the screen:
   - the countdown or time in the header changes every minute;
   - "updated HH:MM" in the header: at most about 8 minutes old for the
     Pages URL in Mode B, about 3 minutes with fast push (choice d), about
     25 minutes in Mode A, about 2 minutes on http://127.0.0.1:8321
     (choice c);
   - no yellow STALE mark and no "PAGE ERROR".
   The page shows STALE after 15 minutes for the Pages URL in Mode B
   (`--stale-after 900`), 30 minutes in Mode A, and 5 minutes on
   127.0.0.1. The "updated" time is a second check.

## 5. Rehearsal checklist (Dec 9, 30 minutes, live data, over Zoom)

Goal: the whole Mode B setup works with live data, the room-screen
choice from 2c works, and a real review shows on the room screen within 2
minutes. Use the real config (no window overrides). The worldwide window
is open from Dec 6, so reviews show in the world view's Recent outcomes.

Remember the Pages limit: 10 builds per hour for a branch source
([GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)). Do not publish faster than every 6
minutes, also not by hand while the loop runs.

Before (10 minutes):

1. Mode A is live (section 1). Laptop clone ready, both tokens ready.
   Know which room-screen choice (2c) you test, and set it up.
2. Ask one volunteer maintainer to submit one real review during the
   rehearsal, on a PR they planned to review anyway, and to say the minute
   in the Zoom chat. Do not create test activity.
3. Room screen on the world view (`?view=world`), Zoom call started.

During (30 minutes):

1. Switch to Mode B (section 2a), or for choice (d) switch on fast push
   (2d). Write down the start time and the time the public `data_as_of`
   first comes from the laptop.
2. Time the Pages delay for 3 publishes (about 18 minutes). In a third
   terminal:

   ```bash
   while true; do
     printf '%s query=' "$(date -u +%H:%M:%S)"
     curl -s "https://valkey-rainfall.github.io/pr-prison/state.json?t=$(date +%s)" | python3 -c 'import json,sys; print(json.load(sys.stdin)["data_as_of"])'
     printf '         plain='
     curl -s "https://valkey-rainfall.github.io/pr-prison/state.json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["data_as_of"])'
     sleep 10
   done
   ```

   For each publish, compare the time terminal 2 printed "published" with
   the first line where `data_as_of` changed. The "plain" line is what the
   page itself gets; if it lags the "query" line, the CDN cache adds delay.
3. When the volunteer posts the review, write down:
   - the review time on GitHub (hover over the time on the PR page);
   - when it first shows in Recent outcomes at
     http://127.0.0.1:8321/?view=world (laptop);
   - when it first shows on the room screen (the 2c choice);
   - when it first shows on the public page.
4. Share the room screen's browser (or a camera view of it) in Zoom and
   ask a remote person whether the numbers are readable.
5. Count the Pages builds of the rehearsal:

   ```bash
   gh run list --repo valkey-rainfall/pr-prison --limit 40 \
     --json workflowName,status,conclusion,createdAt \
     --jq '.[] | select(.workflowName=="pages build and deployment") | [.createdAt,.status,.conclusion] | @tsv'
   ```

   Or Actions tab, the **pages build and deployment** runs. Good: one run
   per publish, all "completed success", none "queued" or "cancelled".
6. Switch back to Mode A (section 2b). Stopping `serve` prints "stopped
   (room window not started, no session log written)": that is expected
   before Dec 11.

Pass/fail targets:

| Check | Pass |
|---|---|
| Review on the room screen, choice (b) or (c) | within 2 minutes of the GitHub review time |
| Review on the room screen, choice (a) | within about 8 minutes (Mode B publishes every 6 minutes) |
| Review on the room screen, choice (d) | within about 3 minutes; one green **deploy-dispatched** run per push |
| Review on the public page | within about 8 minutes |
| Pages delay (publish to public `data_as_of`) | under 60 seconds |
| Pages builds | one per publish, at most 10 in any hour, none queued or cancelled |
| Switch A to B | under 10 minutes, no time without a page |
| Pi | clock synchronized, no STALE, readable from the back of the room |
| Zoom share | readable at 1280x720 |
| Errors | `errors: []` in state.json, no "poll failed" lines in terminal 1 |

Write down: the 2c choice you tested, each time above, the three Pages
delays, the review timeline, the Pages build list, the `points/h=` value
from the last status line in terminal 1, any error text, and pass or fail
per row. The owner uses these numbers to pick the 2c choice for Dec 11.

## 6. Meeting day (Fri Dec 11)

| Time (PT) | Step | Good |
|---|---|---|
| 10:00 | Laptop on power, sleep off. In the rehearsal directory: `git pull` and `pip install .`, check `assignments.yaml` is there. Start terminal 1 (`pr-prison serve`). | Status line within 1-4 minutes |
| 10:10 | Start terminal 2 (publish loop). | "published" every 6 minutes |
| 10:15 | Switch Pages to `gh-pages`, then set `PR_PRISON_PUBLISH=false` (section 2a). | `curl` check fresh |
| 10:30 | Room screen as chosen in 2c, on `?view=room`; Zoom share. | Section 4 checks pass |
| 10:45 | Final check of the room view: assigned PR counts show (not "No assignments loaded yet"), no STALE. | |
| 11:00-15:00 | Meeting. Every 30 minutes: "updated" time on the screen, terminal 1 has no "poll failed" lines, terminal 2 still prints "published". | |
| 15:05 | Ctrl-C in terminal 1. With choice (c), stop the Pi's `serve` too; commit the laptop's session log, not the Pi's. | `session #N logged to sessions/session-N.json` |
| 15:06 | Ctrl-C in terminal 2, publish the final state once, switch back to Mode A (section 2b). | Mode A run green |
| 15:30 | Commit the session log in a pull request (below). Revoke the meeting tokens (section 2b step 5). | Tokens gone from the list |

The session log is written only when the poller stops after the room
window has started. If the laptop crashed, start `pr-prison serve` again
in the same directory (the cache keeps everything) and stop it with
Ctrl-C after 15:00.

Commit the session log:

```bash
git switch -c session-log-dec11
git add sessions/session-*.json
git commit -m "Session log: PR Prison Dec 11"
git push origin session-log-dec11
gh pr create --repo valkey-rainfall/pr-prison --base main --fill
```

### Dec 25: quality check

Goal: no PR merged during the meeting was reverted or needed a follow-up
fix within 14 days.

1. PRs merged during the room window (19:00Z-23:00Z):

   ```bash
   gh pr list --repo valkey-io/valkey --state merged \
     --search "merged:2026-12-11T19:00:00Z..2026-12-11T23:00:00Z" \
     --limit 200 --json number,title,url
   ```

2. Reverts since then:

   ```bash
   gh pr list --repo valkey-io/valkey --state all \
     --search "revert in:title created:>=2026-12-11" --json number,title,url
   ```

3. For each merged PR, look for later PRs or issues that name it:
   `gh search prs "<number>" --repo valkey-io/valkey --created ">=2026-12-11"`
   and `gh search issues "<number>" --repo valkey-io/valkey --created ">=2026-12-11"`.
   Read each hit: does it revert or fix the merged PR?
4. Write down the count of merged PRs and the count that were reverted or
   needed a fix (target 0), with links.

## 7. Troubleshooting

| What you see | Likely cause | What to do |
|---|---|---|
| Yellow "STALE: HH:MM, N min ago" | The data is older than the page's limit: 5 minutes on the laptop page and in Mode B, 30 minutes in Mode A. | Look at terminal 1: "poll failed" lines name the error. Check the laptop's network. If the process is gone, see "Poller stopped". In Mode A, check the latest **publish** run in Actions. |
| "STALE: no new data" | The browser cannot load `state.json` (network or Pages down). | Open the public URL on a phone. If it fails, use the laptop fallback (section 3). On the Pi, check Wi-Fi. |
| `errors` mentions "rate limit", or terminal 1 prints "GraphQL rate limit exhausted" / "secondary rate limit" | The token used up its GraphQL points, or two pollers share one token. | Run only one poller per token. Mode A: add the `PR_PRISON_TOKEN` secret (section 1 step 5). Laptop: use another token with `export PR_PRISON_TOKEN=...` and restart `serve` in the same directory. `rate_limit.reset_at` in state.json says when the points come back. |
| Public page not updating, Mode A | Variable not `true`, a failed run, or GitHub delays scheduled runs. | Actions > **publish**: skipped runs mean `PR_PRISON_PUBLISH` is not `true`; a red run has the error in its log; no run for 20+ minutes: start one with **Run workflow**. |
| Public page not updating, Mode B | Pages source is not `gh-pages`, the publish loop stopped, or the push token is wrong or expired. | Terminal 2 shows "publish failed: ..." with the reason. A 403 or "set $PR_PRISON_PUSH_TOKEN" means a new push token is needed (section 2). "gh-pages ... is not a pr-prison site" means someone put other files on that branch: do not delete them, ask the repo owner. Also check Settings > Pages and the **pages build and deployment** runs: "queued" or "cancelled" runs mean more than 10 builds in an hour, so publish no faster than every 6 minutes (`while sleep 360`) and do not run extra publishes by hand. |
| Header says "Rules file error, using previous rules" | `rules.yaml` is invalid. The old rules stay in force; `rules.file_error` in state.json has the reason. | Fix the file. Check it first: `python3 -c "from pr_prison.rulebook import read_rules_file, build_rules; build_rules(read_rules_file('rules.yaml')); print('rules ok')"`. Mode A: commit the fixed file. Laptop: edit a copy and `mv` it over `rules.yaml` (see the [README](../README.md#the-clear-next-step-rule), "Rules file and versions"). |
| Poller stopped (terminal 1 is back at the prompt, or the laptop slept) | Closed terminal, sleep, crash, or Ctrl-C. | Start `pr-prison serve` again in the same directory. The cache keeps series, levels and scores, so nothing is lost. Turn off laptop sleep. To stop it on purpose, use Ctrl-C or `kill <pid>`: both write the session log after 11:00. |
| "Address already in use" when starting `serve` | Another `serve` is still running. | Find it (`pgrep -f "pr-prison serve"`) and use that one, or stop it with `kill <pid>`. Do not run two. |
| Room view says "No assignments loaded yet" | `assignments.yaml` is missing in the laptop directory (or in the repo for Mode A). | `git pull` in the clone; check the file is there; the next poll picks it up. |
