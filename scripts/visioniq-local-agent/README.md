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
3. Keep a checkout of the repository the tasks are for (for example `C:\KIOSK_REPO\KIOSK_TVM`),
   able to fetch from its remote and to restore its NuGet and npm packages (private feeds included).
   Keep these scripts in a path without spaces.
4. Sign in to Google Cloud once: `gcloud auth login`. The account needs read and write access to
   the fix-task bucket (`DEFECT_FIX_TASK_BUCKET`). Prefer a bucket for fix tasks only; the dev
   deployment shares the evidence bucket, which only suits accounts that can already write to it.
5. Set the hackathon workid so the AI usage counts on the team scorecard:
   `OTEL_RESOURCE_ATTRIBUTES=workid=HKT2026:PS04:T11` (see the hackathon guide).
6. Start the agent (keep it running, for example at Windows sign-in):

```powershell
.\visioniq-local-agent.ps1 -Bucket <fix-task bucket> -RepoPath C:\KIOSK_REPO\KIOSK_TVM -RepositoryId KIOSK_TVM
```

## Switching VisionIQ to local fixes

In the Intelligence service:

| Setting | Value |
| --- | --- |
| `DEFECT_FIX_MODE` | `local` (default `cloud`) |
| `DEFECT_LOCAL_BACKUP` | `false`: no cloud fixer, a developer's machine is the only fixer (the dev deployment). Default `true` |
| `DEFECT_FIX_TASK_BUCKET` | where tasks and results go (`fix-tasks/`, `fix-claims/`, `fix-results/`); preferably a bucket for fix tasks only. Empty: local fixing stays off |
| `DEFECT_LOCAL_WAIT_SECONDS` | how long to wait for a machine (default 2400; 3600 for KIOSK_TVM) |
| `DEFECT_MAX_SECONDS_PER_RUN` | the run's whole budget; with the backup, the wait leaves the cloud fixer 30 minutes, so raise it (7200 with a 3600 wait; with the default 1800, no task is handed out). Without it, 5 minutes are kept to check the result |

Laptop fixing is used only for data classified INTERNAL or lower. When no machine answers in time,
or its result cannot be used, the task is withdrawn and the cloud fixer runs as the backup; the
pull request says why. With `DEFECT_LOCAL_BACKUP=false` the run ends there instead: no fix, no pull
request, and the comment on the ticket says why.

VisionIQ also decides how Claude Code works on each task, and the agent follows it: the model by the
run's complexity tier, the same rating that picks the cloud fixer's model
(`DEFECT_LOCAL_MODEL_SIMPLE`, `DEFECT_LOCAL_MODEL_STANDARD`, `DEFECT_LOCAL_MODEL_COMPLEX`, default
`sonnet`, `sonnet`, `opus`), and the turn budget (`DEFECT_LOCAL_MAX_TURNS`, default 80). The
agent's `-Model`, `-HighRiskModel` and `-MaxTurns` are used only for a task that names none.

Size the wait to the repository: the referee alone runs the whole suite twice. On KIOSK_TVM
(7,071 tests) red, green and the two suite runs took about 22 minutes, before Claude Code's own
time.

## What the referee checks (no AI)

| Check | How |
| --- | --- |
| Red | The original code with only the test files applied: every test id Claude Code named must fail a check (an assertion; a crash, missing method or timeout does not count as the defect) |
| Green | The same tests with the fix: every named test id must pass |
| Suite | The whole suite on the original code and with the fix, compared test by test: a test that newly fails, or that passed before and no longer runs (a project that stopped building), is broken; tests that were already failing are listed, not counted |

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
