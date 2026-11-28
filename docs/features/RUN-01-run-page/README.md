# RUN-01 — Show a run while it is running

> No Trello story yet. Related: J1, J2 and L5 in "VisionIQ DEFECT issues and plan", RPT-01/RPT-02
> (the report after a run), BRF-05 (the brief comment).
>
> **Status:** built and unit-tested locally, 27 November 2026. Not deployed. Everything is off
> until its settings are set. Not run against a real database, Azure DevOps or a real run yet;
> see "Not verified" below.

*As someone watching a ticket, I want to see what VisionIQ is doing between pickup and its
result, and which part of the system is doing it, so that I can tell it is working and trust the
result.*

## Why

A ticket moved to Active showed nothing until the brief comment (about 30 seconds) and nothing
again until the pull request (about 27 minutes). Intelligence stores a run's result once, at the
end, and the only page about a run needs a Google sign-in. The hackathon judges saw a state change
and a result, and nothing in between.

## What is built

Three parts, each with its own switch.

| Part | What it does | Switch |
| --- | --- | --- |
| Run progress | Intelligence writes each stage of a run, as it is reached, to `knowledge.run_progress`: the stage, the part of the system that did the work, and a few facts. | `RUN_PROGRESS_ENABLED=true` (Intelligence) |
| Run page | `GET /runs/{runId}/{token}` on the API: one page per picked-up ticket that fills in as the run goes. No sign-in; the token in the link is the key. | `RUN_PAGE_BASE_URL` and `RUN_PAGE_SECRET` (API) |
| Status comment | One VisionIQ comment per ticket, posted at pickup and rewritten in place when the stage changes, with the link to the run page. | `STATUS_COMMENT_ENABLED=true` (API) |

### Run progress

- `app/progress/sink.py`. A run calls `progress.record(stage, component, status, **facts)`;
  the worker binds the run with `progress_scope`. Outside a run (command line, tests) it does
  nothing.
- One short transaction per stage on a connection of its own (2 second statement timeout).
  A failed write is swallowed and logged once per run (`progress_not_recorded`), and nothing is
  written for the next 60 seconds, so a database that is down costs a run one failed connection a
  minute at most. Progress can never fail a run. On a healthy database each stage costs one short
  connection (about 10 for a brief, over 100 for a fix run).
- Recorded: every stage of the brief and fix pipelines, every sandbox run (announced before it
  starts, reported when it ends) and every model call (task, model, tokens, duration).
- Not recorded: source code, diffs, model text, ticket text. Strings are masked with `redact`
  and cut to 500 characters; a payload over 6 KB is replaced by a note; the table refuses a row
  over 8 KB. The masked failure text of a test run is recorded: it is the proof on the page.
- `component` is one of `api`, `pubsub`, `intelligence`, `database`, `model`, `sandbox`,
  `developer_machine`.
- `attempt` is the worker's attempt at the run; a retried run keeps the rows of its earlier
  attempts.

### Run page

- A ticket's journey is two runs: the brief run a pickup creates, and the fix run that follows
  it (`FixRunStarter`). The page is keyed on the brief run and finds the fix run through the run
  table (same ticket revision, the brief's policy revision plus `.fix`).
- `PostgresRunPageReader` puts the journey together from what is already stored. The API's own
  tables give pickup, the request and result crossing Pub/Sub, the brief comment and the pull
  request; `knowledge.run_progress` gives what Intelligence did in between.
- At the top, a status bar across the page says what the run is doing now, or how it ended.
- On the left, the steps in order with their real times and the date; while the run is going
  the list follows the newest step. On the right, top to bottom: six phases (pickup, brief,
  reproduce, fix, verify, pull request) with elapsed time, AI calls, tokens, test runs and
  files changed; a diagram of the system with the working part lit and a dot moving along the
  path in use; and the proof in four tiles (the test fails on the current code with its failure
  text, passes with the change, the other tests, the pull request). On a narrow screen the
  steps come last.
- The parts carry plain names on the page: VisionIQ service (the API), event queue (Pub/Sub),
  analysis engine (Intelligence), knowledge base (the database), AI model, test sandbox,
  developer machine.
- `?replay=1` on a finished run plays the same stored steps back faster, under a permanent
  "Replay of a finished run" banner. Times shown are the real ones.

A finished run (light) and a run in progress (dark), with sample data from ticket 117024:

![The run page for a finished run](images/run-page-finished.png)

![The run page while a run is going](images/run-page-running.png)
- It shows stages, counts, file names, model names, token counts and test results. It never
  shows source code or the change.

Access:

- The token is HMAC-SHA256 over `run-page.v1|tenant|run id` with `RUN_PAGE_SECRET`, 192 bits,
  compared in constant time. It is not stored.
- A link stops working `RUN_PAGE_DAYS` (default 14) days after the run was requested.
- An unknown run, a wrong token and an expired link all answer the same empty 404.
- Changing `RUN_PAGE_SECRET` makes every link issued so far stop working. That is the only way
  to withdraw links.
- Responses carry `Cache-Control: no-store`, `X-Robots-Tag: noindex, nofollow`,
  `Referrer-Policy: no-referrer` and a nonce-based content security policy. The page loads
  nothing from outside itself and writes every value with `textContent`.
- The request log records the route pattern, not the address, so tokens do not reach the log.

### Status comment

- Stages: started, brief posted, working on a fix, defect reproduced, draft pull request opened,
  finished without a pull request (or the brief or pull request could not be delivered). A run
  that is answered with nothing more to deliver (`FIX_PR_MODE=off`, or the pipeline switched
  off) is shown as finished.
- A worker takes a comment only for the stage it read. If another API instance wrote a newer
  stage in between, the older reading is dropped, so two instances cannot move a comment back.
- Nothing is queued. `StatusCommentReconciler` reads the stage from the workflow tables (and,
  for "defect reproduced", from `knowledge.run_progress`), compares it with what the comment
  shows (`workflow.status_comments.published_stage`) and rewrites the comment only when they
  differ. A run causes about five updates.
- Marker: `visioniq-brief status={project}/{ticket}`. It carries the brief prefix, so VisionIQ
  never reads its own comment back as a rating, a starter request or history; it is not the
  marker of any brief, so the brief publisher never takes it for one.
- One comment per ticket: a later run of the same ticket finds the comment by its marker and
  rewrites it.
- Delivered the way the brief is (`BRIEF_PUBLISH_MODE`: `record` keeps the text in the table and
  calls nothing; `ado` uses `ADO_COMMENT_PAT`). A failure is retried with backoff, then left for
  six hours; it never touches the run, the brief or the pull request.
- Runs older than 24 hours are left as they are.

## Settings

| Variable | Service | Default | Meaning |
| --- | --- | --- | --- |
| `RUN_PROGRESS_ENABLED` | Intelligence | `false` | Write run progress. |
| `RUN_PAGE_BASE_URL` | API | unset | Public https address of the API. Set together with the secret. |
| `RUN_PAGE_SECRET` | API | unset | At least 32 characters. Keep it in Secret Manager. |
| `RUN_PAGE_DAYS` | API | `14` | Days a link works (1 to 90). |
| `STATUS_COMMENT_ENABLED` | API | `false` | Post and update the status comment. Needs `BRIEF_PUBLISH_MODE` on. |

These are not in `.env.example` or `.gitlab-ci.yml` yet.

## To switch it on in the cloud

1. Apply the migrations (`20261127_0029_status_comments`, `20261127_0030_run_progress`). They
   go together: the status comment reads `knowledge.run_progress`.
2. Create the secret `visioniq-run-page-secret` and add the variables above to the two deploy
   jobs in `.gitlab-ci.yml`.
3. Allow `GET /runs/*` to the API on the load balancer and in Cloud Armor (cloud lead).
4. Confirm the pickup policy lists the bot identity. A comment edit does not match a pickup
   transition either way (`PickupPolicy.Evaluate`), but each edit may add a webhook delivery.

The first time `STATUS_COMMENT_ENABLED` is on, tickets picked up in the last 24 hours each get a
status comment showing how they ended.

## Tests

| Where | What |
| --- | --- |
| `tests/intelligence/test_progress_sink.py` | Scope and numbering; a failing sink never fails a run and gives the same result; payload masking and size; a full fix run records its stages in order, with no code or diff in any payload. |
| `tests/VisionIQ.Api.Tests/StatusCommentTests.cs` | Stage from the workflow tables; comment text and marker; update in place in Azure DevOps (fake HTTP); worker retries and leases; run page settings and token. |
| `tests/VisionIQ.Api.Tests/RunPageEndpointTests.cs` | The link opens the page and its data; wrong, unknown and expired links are an empty 404 and read nothing; headers and nonce; route not mapped when off. |
| `tests/VisionIQ.Api.Tests/StatusCommentDatabaseIntegrationTests.cs` | The stage query and the lease on PostgreSQL (`VISIONIQ_BRIEF_DB_INTEGRATION=1`). |

## Not verified

- The two SQL readers (`PostgresStatusCommentStore`, `PostgresRunPageReader`) and both
  migrations have not been run against PostgreSQL: no database was available locally. They were
  read against the table definitions and grants in an independent review, which found no defect.
  Database tests exist for the status comment store (skipped without their flag);
  `PostgresRunPageReader` has no test of its own yet.
- No real run has written progress, and the page has only been viewed with sample data.
- Nothing was posted to Azure DevOps; the comment was exercised with a fake HTTP handler.
- The load balancer rule and the behaviour of Azure DevOps service hooks on comment edits.

## Known limits

- Two runs of one ticket (a new revision picked up while an older fix run is still going) share
  one comment; it shows whichever run wrote last.
- An address under `/runs/` that matches no route (a longer path, or any link while the page is
  off) is logged with its full path by the request log, token included. The load balancer's own
  request log records full addresses in any case. Treat a link as you would the page it opens.
- Every request for a run page costs one database lookup before the token can be checked (the
  tenant is part of what is signed), and there is no rate limit. Each uncached read also scans
  `workflow.event_outbox` twice by run id, which has no index for it.

## Not built

- Rows in `knowledge.run_progress` are never deleted.
- No progress while a developer machine works on a fix task; the page shows the wait and its
  deadline.
- No ticket title on the page (it is not in the API's tables, and ticket text is left out on
  purpose).
