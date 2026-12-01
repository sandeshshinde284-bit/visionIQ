# VisionIQ local agent (phase 2)

The fix step of a DEFECT run on a developer's Windows machine: Claude Code explores the repository,
writes failing tests for every scenario of the ticket, fixes the code and runs the tests; then a
referee step with no AI checks the result before it goes back to VisionIQ. VisionIQ keeps
everything else in the cloud: pickup, the brief, the guardrails, the verdict and the draft pull
request.

```
cloud: ticket Active -> brief -> fix task (gs://<fix-task bucket>/fix-tasks/<run>.json)
laptop: this script claims the task -> Claude Code fixes and tests -> referee (red, green, suite)
        -> gs://<fix-task bucket>/fix-results/<run>/result.json
cloud: guardrails -> verdict -> the bot pushes the branch -> draft pull request
```

The machine starts every connection; the cloud never calls it. Nothing is pushed from the machine.

A fix made this way is **never marked VERIFIED**: VisionIQ does not run its tests again, so it is
at most INCONCLUSIVE ("the tests ran on a developer's machine"). Where the repository allows a draft
pull request for an incomplete fix (`draft_pr_on_incomplete`, as KIOSK_TVM does), it still gets one.

## One-time setup (about 30 to 60 minutes)

1. Use a Windows account for the agent with **no credentials beyond what a build needs**: no SSH
   keys, no personal Git or cloud tokens other than below. Claude Code and the tests it writes run
   as this account.
2. Install Claude Code CLI and log in with the Claude Team account:
   `npm install -g @anthropic-ai/claude-code`, then `claude` once.
3. No checkout is needed: for each task the agent fetches the task's base commit and its history
   (nothing newer) into its own folder (`C:\viq\repo-<repository id>`). Tasks for any repository
   are taken, so the machine must be able to build the repositories it gets. The first task takes about
   a minute; later ones fetch only what is new. Git must be signed in to Azure DevOps for
   this user (a normal `git clone` of the repository works), and the machine must restore the
   repository's NuGet and npm packages (private feeds included). Keep these scripts in a path
   without spaces.
4. Sign in to Google Cloud once: `gcloud auth login`. The account needs read and write access to
   the fix-task bucket (`DEFECT_FIX_TASK_BUCKET`). Prefer a bucket for fix tasks only; the dev
   deployment shares the evidence bucket, which only suits accounts that can already write to it.
5. Set the hackathon workid so the AI usage counts on the team scorecard:
   `OTEL_RESOURCE_ATTRIBUTES=workid=HKT2026:PS04:T11` (see the hackathon guide).
6. Optional, recommended: let Claude Code read the whole ticket. Run `.\set-ado-token.ps1` and
   paste an Azure DevOps token with **Work Items: Read** and **Code: Read** only (nothing that
   writes). It is saved encrypted for this Windows user, not as an environment variable. See
   "Reading the whole ticket" below. Without it the agent works as before, from the ticket text in
   the task.
7. Start the agent at every Windows sign-in. In laptop-only mode there is no cloud backup, so
   an agent that is not running means a ticket waits an hour and ends with no fix:

```powershell
.\install-autostart.ps1 -Bucket <fix-task bucket> -StartNow
```

## Keeping the agent running

`install-autostart.ps1` registers a scheduled task, **VisionIQ-Agent** (Task Scheduler, not Services), for the current
Windows user. No administrator rights are needed.

- It runs `start-agent.ps1` at sign-in, while the user is signed in, as the user, so it uses the
  user's Claude Code and gcloud sign-ins. On battery too, with no time limit.
- `start-agent.ps1` starts the agent and starts it again when it stops: after a minute, backing
  off to 10 minutes if it keeps crashing. The task itself is restarted every minute if it fails.
- One agent per work folder (`C:\viq`): the agent holds `C:\viq\agent.lock` open while it runs, so
  a second agent ends at once (exit code 2), also one in another Windows session or of another user
  sharing the folder; Windows frees the lock when the agent ends, even when it is killed. In the
  same session, an agent already running when the task starts is waited for, not doubled; when the
  folder is in use from another session, the supervisor tries again every 10 minutes.
- The agent ends at its next poll when its supervisor has stopped (for example
  `Stop-ScheduledTask`), so no agent keeps running unwatched. A task in progress is finished first.
- It runs as the signed-in user and stops at sign-out: this is not yet an unattended service. It
  depends on that user's Claude Code and gcloud sign-ins (a VM would run it as a service).
- Environment variables the agent needs (step 5's `OTEL_RESOURCE_ATTRIBUTES`) must be **user**
  environment variables (System Properties, or `setx`): the task does not see variables set only
  in a terminal.
- Logs go to `C:\viq\logs`: `supervisor.log` (the supervisor's own start and stop, and each agent start; over 1 MB it moves to
  `supervisor.old.log`) and one `agent-<date>-<time>.log` and `.err` per start. Agent logs older
  than 14 days are removed.
- When the agent cannot read the bucket it says so in its log every 10 minutes, for example
  `WARNING: cannot read gs://<bucket> (signed_out): run gcloud auth login as this Windows user`.
  gcloud's sign-in expires; until it is renewed, no task is picked up.
- While it can read the bucket, the agent writes its own heartbeat every 5 minutes
  (`fix-agents/<agent id>.json`, so several agents never hide each other), saying `idle`, or
  `busy` while it works on a task
  (a background job keeps it going then). When a task is handed out and no agent has checked in for
  15 minutes, the run page says so at once and the ticket comment says why. When the heartbeat has
  gone stale, the cloud also stops waiting 15 minutes after the task instead of the full wait; with
  no heartbeat at all (an older agent writes none) it keeps the full wait. A busy agent is shown as busy. The
  cloud lists `fix-agents/` to read every agent's heartbeat, so its service account needs
  `storage.objects.list` on the bucket; without it the run page shows the agents as "unknown".
  Roll out the cloud first, then the agents: an older cloud reads only `fix-agents/heartbeat.json`,
  which a newer agent no longer writes.
- To see why Windows stopped the task, turn on Task Scheduler's history once (administrator):
  `wevtutil set-log Microsoft-Windows-TaskScheduler/Operational /enabled:true`.
- A laptop that sleeps pauses the agent. Keep it awake while tickets may come in, or move the agent
  to a cloud VM.

| To | Run |
| --- | --- |
| See whether it is running | `Get-ScheduledTask -TaskName 'VisionIQ-Agent' \| Get-ScheduledTaskInfo` |
| Read what it is doing | `Get-Content (Get-ChildItem C:\viq\logs\agent-*.log \| Sort-Object LastWriteTime \| Select-Object -Last 1) -Wait` |
| Check the setup without changing anything | `.\install-autostart.ps1 -Bucket ... -WhatIf` |
| Stop it and remove the task | `.\install-autostart.ps1 -Uninstall` |
| Run it by hand instead (one session) | `.\visioniq-local-agent.ps1 -Bucket <fix-task bucket>` |

## Switching VisionIQ to local fixes

In the Intelligence service:

| Setting | Value |
| --- | --- |
| `DEFECT_FIX_MODE` | `local` (default `cloud`) |
| `DEFECT_LOCAL_BACKUP` | `false`: no cloud fixer, a developer's machine is the only fixer (the dev deployment). Default `true` |
| `DEFECT_FIX_TASK_BUCKET` | where tasks and results go (`fix-tasks/`, `fix-claims/`, `fix-results/`); preferably a bucket for fix tasks only. Empty: local fixing stays off |
| `DEFECT_LOCAL_WAIT_SECONDS` | how long to wait for a machine (default 2400; 5400 for KIOSK_TVM, where a fix with one review round took 61 minutes) |
| `DEFECT_MAX_SECONDS_PER_RUN` | the run's whole budget; with the backup, the wait leaves the cloud fixer 30 minutes, so raise it (7200 with a 3600 wait; with the default 1800, no task is handed out). Without it, 5 minutes are kept to check the result |

Laptop fixing is used only for data classified INTERNAL or lower. When no machine answers in time,
or its result cannot be used, the task is withdrawn and the cloud fixer runs as the backup; the
pull request says why. With `DEFECT_LOCAL_BACKUP=false` the run ends there instead: no fix, no pull
request, and the comment on the ticket says why.

VisionIQ also decides how Claude Code works on each task, and the agent follows it: the model by the
run's complexity tier, the same rating that picks the cloud fixer's model
(`DEFECT_LOCAL_MODEL_SIMPLE`, `DEFECT_LOCAL_MODEL_STANDARD`, `DEFECT_LOCAL_MODEL_COMPLEX`, default
`sonnet`, `sonnet`, `opus`), and the turn budget (`DEFECT_LOCAL_MAX_TURNS`, default 120). The
agent's `-Model`, `-HighRiskModel` and `-MaxTurns` are used only for a task that names none.
The tier follows the files the fix is expected to change (named by the brief or the ticket), not
the files read for context: complex from 6 such files, or a restricted area. A brief that rates
the area's risk HIGH makes the review complex, not the fix. A correction after the test check
uses the complex tier's model.
The second-pass review has its own model by the same tier (`DEFECT_LOCAL_REVIEW_MODEL_SIMPLE`,
`DEFECT_LOCAL_REVIEW_MODEL_STANDARD`, `DEFECT_LOCAL_REVIEW_MODEL_COMPLEX`, default `sonnet`,
`sonnet`, `opus`); a task that names none reviews with the fixer's.

The machine's limits come with each task, from the service's configuration; the agent's
parameters are used only for a task that names none:

| Service setting | Agent fallback | Default | What it limits |
|---|---|---|---|
| `DEFECT_LOCAL_REFEREE_RESERVE_MINUTES` | `-RefereeReserveMinutes` | 25 (affected), 45 (full) | Minutes kept for the test check after Claude Code |
| `DEFECT_LOCAL_MAX_CORRECTIONS` | `-MaxCorrections` (1) | 1 | Times the fix goes back to Claude Code with what the automatic test check found, then is checked again; 0: never |
| `DEFECT_LOCAL_MAX_REVISIONS` | `-MaxRevisions` (2) | 1 | Rounds that send the fix back when the review finds a blocking problem; 0: one review only |
| `DEFECT_LOCAL_TEST_SCOPE` | full | direct | `direct`: the test projects that reference the changed projects; `affected`: every test project that depends on them, directly or not; `full`: the whole suite. A frontend's tests run only when its files changed |
| `DEFECT_LOCAL_REVIEW_MAX_TURNS` | the fix's turn budget | the fix's turn budget | A cap on each review's turns; time is its real limit |
| `DEFECT_LOCAL_BASELINE_REUSE_HOURS` | `-BaselineReuseHours` | 168 | Hours a kept suite result is reused (0: never) |

With `DEFECT_LOCAL_TEST_SCOPE=affected` (the default) the referee runs only the tests that can
see the change, with the fix: `run-tests.ps1 -Mode affected` finds each changed file's projects
(every `.csproj` in the nearest folder that has one, and any project that links the file from
outside its folder) and every test project that references it, directly or through other
projects, from the repository's own `<ProjectReference>` lines, and a frontend's tests only when
one of its files changed. It never runs the whole suite, and ignores `VISIONIQ_DOTNET_TARGET`: a changed file in no
project, a build file (`.props`, `.targets`, `.sln`) or a frontend file whose package has no tests
gets no nearby test, and the pull request lists it under "Please check before merging" (only the
pipeline's full suite covers it); documentation runs none.
They run whatever the review says, and always on the original code too: a kept result for the
same commit and the same tests (`-BaselineReuseHours`), or a run beside the one with the fix
(`-SequentialTests` runs it after, for a machine short of CPU). Compared test by test, a test that
passed before and fails, is skipped or is gone with the fix is broken; one that already failed is
not counted. A failed test runs once more, on its own project only: it is flaky only when that
exact test ran again and passed; a rerun that skips it, misses it or does not end well leaves it
broken. Flaky tests are listed under "Please check before merging". When only documentation
changed, the pull request shows the tests near the change as "Not applicable"; when changed files
could not be mapped to a test project, "Not checked here", with the files listed. If no test ran
although some were chosen (they do not build with the fix), the fix stops; if the original code's results are
missing, the comparison is listed for the engineer to check.
The repository's pipeline runs the whole suite on the pull request.

With `full`, the suite on the original code starts beside Claude Code as soon as the code is fetched, and its
result is kept in `<WorkRoot>\suite-cache`. It is reused only for the same repository, commit,
test runner (`run-tests.ps1`), toolchain (`dotnet`, `node` versions) and the runner's `VISIONIQ_*`
settings (`VISIONIQ_DOTNET_TARGET`, `VISIONIQ_NODE_DIR`, `VISIONIQ_NODE_SCRIPT` and any other,
which decide what runs), within the reuse limit, and only when the kept report reads back with the
number of cases recorded for it. Results of an older format (`$SuiteCacheFormat`) are never reused. A result the
runner could not produce is not kept; a kept result is written whole or not at all. Delete the
folder to run it again. The comparison is the same as before: every case of the suite, with the
fix against the original code.

Every test run (red, green and both suites) is a process of its own that stops, with everything it
started, at the task's deadline minus `-UploadMarginMinutes` (default 2), so the result still
arrives in time. Red or green cut short means nothing is proven: the result is a failure. When the
suite with the fix cannot finish by then (it is not started when the original code's run, by its
own duration, shows it would not), the fix is sent without the suite, with the reason among its
gaps: VisionIQ rates it at most INCONCLUSIVE, never VERIFIED, and the run page shows the suite as
not completed.

Each part's actual duration goes with the progress step that ends it: `fix_done` (`fix_ms`, and
`investigate_ms` until Claude Code's first file edit), `review_done` (`review_ms`, `revise_ms`),
`red_green_done` (`red_ms`, `green_ms`), `suite_done` or `suite_skipped` (`base_ms`, 0 when reused,
`base_reused`, `fix_suite_ms`) and `result_sent` (`upload_ms`).

Size the wait to the repository: the referee runs red, green and the suite with the fix after
Claude Code; on a suite of several thousand tests that is about 15 minutes.

## Reading the whole ticket

The fix task carries the ticket's text, VisionIQ's brief, similar past fixes and the rules.

- The machine holds only the task's base commit and its own history: work done after the base, on
  any branch, is never fetched, so Claude Code and the reviewer's git commands (`git log`,
  `git show`) cannot reach it.
- Similar past fixes: each fix is listed once, with the change itself for the first few. A fix is
  listed only when the base's history has it ("Merged PR n:" for a pull request, the commit for a
  commit): for a defect, a fix made after the base would be the answer.
- The brief inside the task and the Azure DevOps lookups are not yet limited to the base: a later
  fix can still reach Claude Code there when the base is behind the branch that has the fix (a copy
  of an older commit, used for tests). Limiting history to the base is the next change.
- Comments VisionIQ itself posted on the ticket carry the `visioniq-brief` marker and are not
  evidence. `ado-mcp-filter.js` runs the server and removes them before Claude Code sees the answer;
  in any other field holding the marker (such as a work item's `System.History`) only that field
  is blanked, so the work item stays. Claude Code is also told so.
- VisionIQ's own fix commits are recognised by VisionIQ's record of the commits it pushed, not by
  their title, in search and in fix history alike.

With
a token saved by `set-ado-token.ps1`, Claude Code can also read, through Microsoft's Azure DevOps MCP server
(`@azure-devops/mcp@2.11.1`, fetched by `npx` on first use): the work item's fields and acceptance
criteria, its comments, attachments and screenshots, its revisions and linked work items, and the
past pull requests' descriptions and review threads. The agent gives the server 2 minutes to start
(`MCP_TIMEOUT`): the first download takes longer than Claude Code's default 30 seconds, and the
server then stays unused for the whole task (seen in the first live test).

Checked live on 28 November: Claude Code read a real work item (title, state, type, its 3
comments) through the server in 22 seconds, and the result's `context` recorded it.

- Read only, twice over: the token can only read, and Claude Code may call only
  `wit_work_item`, `wit_work_item_attachment`, `repo_pull_request` and `repo_pull_request_thread`;
  the server's writing tools are refused by name. No other MCP server is loaded
  (`--strict-mcp-config`).
- The token is kept in `%LOCALAPPDATA%\VisionIQ\ado-read-token.dpapi`, encrypted with Windows
  DPAPI for this user; `.\set-ado-token.ps1 -Remove` deletes it. An `ADO_READ_PAT` environment
  variable still works, with a warning in the log, because every program the user starts can read
  it: move it to the file and remove the variable.
- The token never goes into the task, the bucket, the logs, the prompt, the MCP configuration file
  or Claude Code's environment. The agent takes `ADO_READ_PAT` out of its own environment when it
  starts. Before each Claude Code call it writes the token to `C:\viq\<run>\ado-token.dpapi`,
  encrypted with Windows DPAPI for this user (another user or machine cannot decrypt it). Claude
  Code starts the server through `ado-mcp.cmd`; its helper `ado-mcp-token.ps1` reads the file,
  **deletes it at once**, and the token is set for the server process only. The server starts with
  the call, before any test runs, so the tests Claude Code writes do not find the file.
- What is left, and why it is acceptable for now: the tests run as the same Windows user, and
  DPAPI does not protect against code of the same user. While the server runs, its process holds
  the token, and same-user code could in principle read another process's memory. So: give the
  agent its **own Windows account** (step 1) and a **short-lived, read-only** PAT; on a VM,
  run the tests under an account that never holds the token.
- As a further guard, `run-tests.ps1` removes any token variable before tests run.
- Whether the ticket was really read is recorded from the tool calls Claude Code made and how they
  ended (its stream, `logs/claude.json`), not from what it says. The result's `context` is `used`
  (at least one call succeeded), `not_used` (none did) or `unavailable`, with the calls that
  succeeded and failed per tool, and the work items and pull requests that successful calls asked
  for (ids only). The pull request says which; failed calls never count as reading the ticket.
- What Claude Code read through the server is in its stream, `logs/claude.json`, which stays on
  the machine: only the agent's own log (`*.log`), `task.json` and `result.json` are uploaded.
- Attachments the server saved in the worktree (images, PDFs, office files and archives that are
  new files) are left out of the fix, unless Claude Code named one as a test file.
- The server is fetched by `npx` at the pinned version, but its own dependencies are resolved at
  install time; check `npm view @azure-devops/mcp@2.11.1 dependencies` before raising the version.
- The task still decides the commit, the brief and the rules; the referee and the cloud checks do
  not change. On a VM the token comes from the VM's own secret instead.

## How Claude Code works on a task

Found on a real ticket: Claude Code found the right cause, but wrote a condition that is
always true, and set aside the brief's warning that a case had to stay blocked, calling it
"another defect". So the agent now asks for, in order:

1. the whole ticket (when available);
2. the root cause, with file and line, before any change;
3. the behaviours the change must keep (`rules`): each RISK advice and each nearby behaviour is
   checked against the code, its tests and its history, not taken as true and not dismissed. A
   real one gets a test that proves it still holds; one that is not a rule today gets a reason;
4. the impact, from the code, before any change (`impact`): the callers of the code it will change,
   the other cases that reach that code (other product, fare or user types, options, flows) and
   whether each is affected. Found on a real ticket: a fix for two single tickets also changed how
   a Return fare behaves, which the ticket never mentions;
5. the smallest change that is correct and complete for the ticket's cases; shared code keeps its
   behaviour for the others. An always-true condition, or one that only satisfies the tests, is not
   a fix;
6. the tests, rule tests included.

Then a second-pass review: another Claude Code call, which may not edit anything, reviews the
diff as a strict reviewer: always-true conditions, cases the ticket does not mention, rules
without a real test, a narrower change. It gets the fix's tests and rules, but not the fixer's own
explanation, so it judges the code rather than the argument; it does get the fix's impact analysis,
and checks it against the code itself. It may read the code and its history (`git show`, `git log`,
`git blame`) and run the fix's tests with the project's runner, so a test it calls unable to fail
is one it ran. The fixer is told to read the original code at the task's base commit
(`git show <base>:<path>`, `git blame <base> -- <path>`). This is not a boundary: Claude Code runs
read-only git commands (`git log`, `git show`, `git blame` at any commit) without asking, whatever
the allowed tools say (tested). History stays out of reach only because the task's repository
holds no commit newer than what tasks fetched into it.

Each finding has an id (`F1`, `F2`, ...), a severity and a kind. Blocking: correctness,
regression, `behaviour_change` (what an existing case does changes, even outside the ticket),
security and incomplete. Advisory: only style, maintainability, test_quality and scope (code
beyond the ticket that changes no existing behaviour). A missing or unknown severity or kind
blocks, and so does advice of a blocking kind. Found on a real ticket: three reviews in a row each
found "3 problems", a later one asking to undo what an earlier one asked for, and a fix the
reviewers called correct was held.

After the automatic test check, a failure Claude Code can correct (red or green not proven, a test
that passed before and fails with the fix, a build error with the fix) goes back to the fix's own
session with the test results, at most `DEFECT_LOCAL_MAX_CORRECTIONS` times, when at least 8
minutes are left beyond the test check's reserve. It must never skip, delete or weaken a test; red,
green and the tests near the change then run again from the start. When time allows, the review
looks at the corrected code; otherwise the pull request says the review saw the code before the
correction. An environment problem, or a flaky test, is never sent back.

While a blocking finding is open, the fix goes back to the same session with the open findings, at
most `DEFECT_LOCAL_MAX_REVISIONS` times (default 2). The revision checks each against the ticket and
the code and answers it in `responses`: `accepted` (what it changed) or `disputed` (the evidence,
file and line). It never widens the change to other cases to satisfy a review, and never answers
a finding with an always-true condition, a deleted check or a test that cannot fail. The next
review gets the earlier findings with those answers, keeps their ids and marks each `resolved`,
`withdrawn` (the dispute's evidence is right) or `open`. A finding a later review does not mention
stays as it was, and a blocking one never becomes advice, so a review that forgets or contradicts
an earlier one cannot clear it; a disputed finding stays open until a reviewer accepts the
evidence. Open advice goes on the pull request as notes. When a blocking finding is still open the
whole suite is not run: the fix is held anyway, and the referee's time is saved. Nor is it run when red and green already rule the fix out by the
service's own rules (the main test and every added test fail a check on the original code, every
other changed test fails there, every test passes with the fix): the service refuses such a fix
whatever the suite says. A fix that may be taken always gets the whole suite.

For each confirmed rule the referee (no AI) records how its test ran on the original code and with
the fix: `PASS`, `FAIL`, `SKIPPED`, `NOT_RUN`, or `ERROR` (it passed, but the test run exited with
an error). A behaviour that held and still holds passes both; skipped never counts as passed.

A fix task that asks for the `fix-quality-v2` policy gets these checks, and the agent says in its
result that it followed it; a task that does not ask gets none of them, and no new result fields.
`fix-quality-v2` (findings with ids and severity, the fix's answers, the impact analysis) replaced
`fix-quality-v1`, and neither side accepts the other: **deploy the cloud and restart every agent
from the same main together.** Until both are updated, every fix is held, with a note to update the
agent; none is taken without the new checks.

With `DEFECT_LOCAL_CHECKS=label` (the default), failed checks are split in two:

- **Test results stop the fix** (no pull request): the new test does not fail on the original
  code, it still fails with the fix, or a nearby test that passed before fails with the fix on
  two runs. A failure seen once only is reported as flaky instead.
- **Judgements label it**: the problems below (review findings, rules, impact analysis) and changed
  files no nearby test covers. The draft pull request opens (where the repository allows drafts of
  incomplete fixes) with them at the top of its description: the heading says how many, and each
  is listed in bold under "Please check before merging", for the engineer to judge. The title stays
  `[VisionIQ draft] #<ticket> <title>`.

An agent without the policy, and the safety rules (paths, secrets, tests kept, size), still stop.

With `DEFECT_LOCAL_CHECKS=stop`, the cloud **holds** the fix for an engineer, with no pull request
(in laptop-only mode the run ends and the ticket comment lists why), when:

- the result does not say it followed `fix-quality-v2` (an agent without these checks);
- the review is missing or could not be made (no readable answer, out of time), or a blocking
  finding is still open, judged from the findings and not from the agent's verdict (a disputed one
  stays open until a reviewer accepts the evidence);
- the fix gave no impact analysis (no callers and no other cases named);
- a RISK advice of the brief was neither shown to still hold nor shown not to apply (its id must
  appear in a rule's `source`);
- a behaviour said to hold has no test among the fix's tests, or its test did not pass both on the
  original code and with the fix.

A held fix ends the run, also with the cloud backup on: the cloud fixer is not run in its place.
Its reason is `local_fix_held`, so the ticket comment says a machine made a fix and the review held
it. The comment starts with how many problems there were, lists the first 8 in full (a finding may
be up to 1,500 characters), and says where the fix is (`fix-results/<run>/result.json` in the
fix-task bucket). The run page shows the hold and the referee's red and green from the machine.

Roll out the longer findings **cloud first**: a cloud that is not updated refuses a finding over 600
characters, so update the cloud before the agents.

A rule found not to hold today is a note on the pull request, with its reason. When that rule is a
RISK advice of the brief, the note is a **warning at the top** of the pull request: the reviewer
must check it was right to set the risk aside.

Whether a test really checks the protected case (for example that an option which must stay blocked stays
disabled, not only that None works) is not something a script can prove: the prompt asks for it and
the reviewer checks it.

The referee's time is protected with a hard limit: every Claude Code call runs in its own process
(`invoke-claude.ps1`) and is stopped, with everything it started, when it reaches the task's
deadline minus the referee's reserve (`DEFECT_LOCAL_REFEREE_RESERVE_MINUTES`, default 25 for the tests near the change, 45 for the full suite). A fix stopped that way is not taken; a review
stopped that way counts as not made, and the fix is held. A review or revision is not started at
all when less than the reserve is left. The review adds one or two shorter Claude Code calls (up to
`DEFECT_LOCAL_REVIEW_MAX_TURNS` turns each, by default the fix's own budget) to a task. The review
is told its turns and minutes and must answer before its last turns; whatever it could not check
by then is a blocking finding. Found live: a review with a cap of 30 used every turn checking the
impact analysis and gave no answer. When a review gives none, the reason (out of turns, out of time,
no answer, unreadable) goes to the agent's log, the run page and the ticket. A task given with `-TaskFile` (a dry run, or a quality benchmark) needs a
`deadline_epoch` far enough ahead, or no Claude Code call starts.

## What the referee checks (no AI)

| Check | How |
| --- | --- |
| Red | The original code with only the test files applied: every test id Claude Code named, except those it declared guard tests, must fail a check (an assertion; a crash, missing method or timeout does not count as the defect). Guard tests may pass here; a test meant to fail that passed is flagged on the PR, not refused |
| Green | The same tests with the fix: every named test id must pass |
| Suite | The whole suite on the original code and with the fix, compared test by test: a test that newly fails, that passed before and no longer runs (a project that stopped building), or that passed before and is skipped with the fix, is broken; tests that were already failing are listed, not counted; a test skipped in both runs changes nothing |

The suite is compared case by case first: a case that ran in both runs is judged on its own, so
one failing case of a parameterized test is broken even when another case of it passes. Only a
case whose name is new with the fix (generated arguments, as AutoFixture makes, differ on every
run) is matched by its test method: it is broken when it fails and the method had no failing case
before. A method whose passing cases no longer run with the fix, more of them than new ones
appeared, is broken too. Found on a replay of a real ticket: 84 tests looked broken only because of
new random names. The .NET runs set
`NuGetAudit=false`: the package vulnerability lookup is not part of the tests, and where its data
cannot be reached it failed every project's restore (NU1900), so no .NET test had been running.

A skipped test is never a pass: a skipped named test makes red or green INCONCLUSIVE. A test
run that exits with an error although no case failed proves nothing: its passes are not trusted,
and red, green or the suite is then at best INCONCLUSIVE.

Tests are judged by the test ids Claude Code names ("Class > test name", as the test report names
them; for .NET the namespace may be left out), resolved to the exact tests that ran, not by file
name. Whether a file was added or modified comes from git, with git's spelling of the path.

VisionIQ then applies its own guardrails to what comes back: allowed paths only, sizes and
secrets, and for an existing test file the cloud fixer's rules: new tests are added at the end;
changing an existing test is allowed only within the limits of an updated test (no fewer tests
or assertions, nothing skipped), and the pull request lists the changed lines for an engineer
to confirm.

## Safety

- A task is checked before anything runs: its run id and commit id must be real ids (a crafted
  task cannot pass options to git), and the agent claims it (`fix-claims/<run>.json`, created only
  if none exists), so no two machines work on the same task.
- Claude Code may read and edit files in the worktree, run `git status` and `git diff`, and run the
  tests through run-tests.ps1; nothing else (no other commands, no web tools, no commit or push).
  The tests it writes are code, run as the agent's account: hence step 1 of the setup.
- The ticket and VisionIQ's knowledge reach Claude Code as escaped data, marked as not instructions.
- Every path Claude Code names must be a plain path inside the worktree; anything else fails the
  task before a file is read.
- Logs are uploaded with credentials in URLs, tokens and passwords masked, and cut at 5 MB.

## Dry run

`-TaskFile <task.json>` works on a local task file and writes the result next to it, without the
bucket. `-Claude <path>` runs another command in place of `claude`. The helpers' checks run with
`powershell -File tests/test-local-agent.ps1`.

## Limits

- Builds run as on a CI server (`CI=true`, `TF_BUILD=true`), so steps meant for a desktop build are
  skipped.
- A result over VisionIQ's limits (more than 4 test files or 40 changed files, or over 8 MB) is sent
  as failed with the reason, instead of being refused as a whole.
- Deleted or renamed files are not proposed; a fix that needs one goes to an engineer.
- Tasks are processed one at a time, in the order they are listed; while the service waits for a
  machine, its one fix worker waits too.
- A machine that goes to sleep pauses the task; past `DEFECT_LOCAL_WAIT_SECONDS` the run moves on
  (to the cloud fixer, or ends with no fix when it is off) and the late result is not used. Keep the machine awake while the agent runs.
- Claim objects are not deleted; a bucket lifecycle rule can remove those older than a week. A
  claim that could not be made (a passing gcloud error) is tried again at the next poll; a result
  that could not be sent stays on the machine and is sent again at the next poll.
- New files in folders git ignores are not seen as part of the fix.
