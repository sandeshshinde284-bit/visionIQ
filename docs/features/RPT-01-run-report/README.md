# RPT-01 / RPT-02 — Report what VisionIQ did, from stored facts

> Stories: RPT-01 and RPT-02 on the [Trello board](https://trello.com/b/AaucJawp/defect-intelligence) ·
> Gate G5 · Depends on BRF-06, DEF-06, QA-01 · Master design: not yet (decision D11 is open)
>
> **Status:** proof of concept, 20 November 2026. One command reads the database and writes a
> static HTML page and the same data as JSON. The dev deployment also writes it to the evidence
> bucket (`REPORT_BUCKET`) each time one of a ticket's runs is answered.

*As a judge, I want a report of what VisionIQ found, changed and verified for each ticket, plus
overall accuracy, so that I can see it solved the problem.*

## What is built, against RPT-01

| Acceptance criterion | How it is met | Status |
| --- | --- | --- |
| Every number and pass/fail result comes from stored run data, never from an AI summary. | `report.data.build` is a pure function of rows read from `workflow.*`, `knowledge.*` and `evidence.*`. No model is called. | Met |
| Failed, skipped and unknown checks are shown as such. | Gates keep their stored status (`PASS`, `FAIL`, `NOT_RUN`, `UNAVAILABLE`, `REVIEW_REQUIRED`). A run with no stored result is listed as "no result stored" and counted separately. Zero advice ratings is printed as "none recorded". | Met |
| Each figure can be traced back to its run ID or test result. | Every count carries the run ids it was counted from; every gate names its test execution ids. | Met |

| Task | In this proof of concept |
| --- | --- |
| S14-01 Per-ticket report schema | `contracts/reports/run-report.v1.schema.json`. A JSON schema, **not** a database table. |
| S14-02 Aggregate impact metrics | The scorecard in `report/data.py` (Python and SQL) |
| S14-03 Report data projection (.NET) | **Not as specified:** done in Python, reading the database directly |
| S14-08 Show failed and unknown checks | In the data and in the page; tested |
| S14-10 Record report provenance | Written into the report (when, from which source, rows read, SHA-256 of the data). **Not** stored in a table. |
| S17-10 Final accuracy and impact report | **Partly.** Counts and rates only. No accuracy figure: see below. |

## What is built, against RPT-02

RPT-02 is undefined until D11 is decided. Only the part that needs no decision is here:

- **S14-05 static HTML export:** `report.html`, one self-contained file, no script.
- **S14-09 scorecard example:** the first section of that page (static, not Vue).
- Not built: the viewer (S14-04), authorization (S14-06), publishing links to Azure DevOps
  (S14-07), deployment (S17-04).
- Added as a proof of concept: the report of a ticket written to a bucket when one of its runs
  is answered (see below). It is off unless `REPORT_BUCKET` is set.

The page says of itself that it does not replace the run history, which is the one criterion
RPT-02 already fixes.

## How to run it

From `src/VisionIQ.Intelligence`, with the local database running:

```powershell
python -m app.report.cli --out ..\..\artifacts\report
python -m app.report.cli --out ..\..\artifacts\report --pair 117162=115838 --repo ..\..\artifacts\repos\KIOSK_TVM
```

| Option | Meaning |
| --- | --- |
| `--out` | Folder for `report.html` and `report.json` (default `artifacts/report`, which is git-ignored) |
| `--ticket` | Only this ticket id; repeatable |
| `--pair COPY=ORIGINAL` | Add a timeline comparison; repeatable |
| `--repo` | A local clone, to read the dates of the commits linked to the original ticket |
| `--include-diff` | Include each proposed change. Off by default: the page then carries source code. |
| `--note` | The line about the data shown at the top |

It connects with the Intelligence runtime identity and sets the connection read-only.

## An example to look at

[example/report.html](example/report.html) is the report rendered from invented rows
(`app/report/example.py`): one made-up ticket with a stopped fix run, a verified one, a run
with no stored result, and a timeline comparison. It says "EXAMPLE DATA" at the top. Render it
again, without a database, with:

```powershell
python -m app.report.cli --example --out ..\..\docs\features\RPT-01-run-report\example
```

## Written to a bucket when a run is answered (RPT-02, proof of concept)

Not a schedule. When `REPORT_BUCKET` is set, Intelligence rewrites a ticket's report each time
a brief or a fix of that ticket is answered:

```
gs://<REPORT_BUCKET>/reports/<project>/<ticket>/report.html
gs://<REPORT_BUCKET>/reports/<project>/<ticket>/report.json
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `REPORT_BUCKET` | empty: nothing is written | A private bucket that already exists. A name only, no `gs://`, no path. |
| `REPORT_PREFIX` | `reports` | The folder inside the bucket |
| `REPORT_FOLLOW_UP_SECONDS` | `180` | How long to wait for the comment and pull request to be recorded before writing the report a second time. `0`: no second writing. |

- **Best effort.** A report that cannot be built or uploaded logs `report_publish_failed` with
  the error type and never fails the run. A written one logs `report_published` with its path.
- **Each run replaces the file.** There is one current report per ticket, not one per run.
- **Written twice per run.** The API records the posted comment and the pull request *after*
  Intelligence answers, so the report written at that moment shows those two as not yet
  recorded. Intelligence then watches the ticket's records in `workflow.brief_publications`
  and `workflow.fix_pull_requests` (every 3 seconds, for up to `REPORT_FOLLOW_UP_SECONDS`,
  default 180) and writes the report once more when they have changed and none is pending.
  If nothing is recorded in that time it logs `report_follow_up_nothing_recorded` and the
  first report stands. `REPORT_FOLLOW_UP_SECONDS=0` switches the second writing off.
- **Where that can still miss.** The wait runs in a background thread of the Intelligence
  service. A restart during the wait loses it, and a comment the API posts after more than
  three minutes (a retry) is not picked up. To refresh a report by hand:
  `python -m app.report.cli --ticket 117162 --bucket <bucket>`.
- **`<project>` is the stored project id**, which for Azure DevOps is a GUID, not the name.
- **Opening it.** The object is private. Someone with read access to the bucket opens
  `https://storage.cloud.google.com/<bucket>/reports/<project>/<ticket>/report.html` signed in
  with their Google account. Who gets that access is part of decision D11.
- **In the cloud:** the dev deployment sets `REPORT_BUCKET` to the evidence bucket, so reports
  land under `reports/` there. Reviewers still need read access to open them (D3).
- **Not tested against a real bucket.** The upload is covered with a fake in the tests only.

## The timeline comparison

For a ticket that copies a defect an engineer already fixed, the page shows both recorded
histories side by side.

- **The engineer's side** comes from the evidence store: the original ticket's state changes
  (`evidence.source_revisions`), the pull requests and commits linked to it
  (`evidence.ticket_fix_links`). Commit dates are not stored, so they are read from a clone
  when `--repo` is given, and reported as "date not stored" otherwise.
- **VisionIQ's side** comes from the run tables: the verified fix run, and the brief run that
  shares its trace.

Three measures are shown: work started to a tested candidate fix, work started to the fix
merged, and the wait before analysis.

**It does not show time saved.** The page says so itself, in four notes:

1. The engineer's figure is elapsed time, not effort. No working hours are stored.
2. The deliverables differ: a merged, reviewed change against a candidate that still needs CI
   and review.
3. The verified run was not the first; the earlier runs are counted and listed.
4. The pairing of the two tickets is declared on the command line. It is not a stored fact.

## What VisionIQ proved, and where it looked

Two sections answer the questions a reviewer asks first. Both come from stored rows only.

**Red, then green (per fix run).** From the run's test executions:

1. *Failed on the old code, as predicted:* the reproduction test on the baseline ended
   `FAIL_TARGET_SIGNATURE`.
2. *Passed on the fix:* the same test on the candidate ended `PASS`.
3. *Old tests on the fix:* the replayed regression and suite executions on the candidate.

A run is shown as **proven** only when all three hold and no replayed old test failed. The
scorecard counts these runs (`fixes_proven_red_to_green`). A check that did not run is shown
as "not shown" or "none replayed", never as passed.

**Did it look in the right place? (per ticket).** The files the latest brief named
(`predicted_scope`), beside the files the latest fix changed (a verified fix first), and which
ones both name. With `--pair COPY=ORIGINAL`, the comparison also lists the files the engineer's
merged pull requests changed, read from `evidence.fix_change_sets`. It shows how many of those
VisionIQ's fix changed, how many the brief named, and which it missed. Paths only: the same file
is not proof of the same change.

## Known limits

- **No accuracy figure.** No evaluation results are stored, and two tickets are not a sample.
  The report gives counts (reproduced, verified, stopped and why), not a percentage of correct
  answers.
- **Totals count runs, not defects.** The local database holds many repeated runs of the same
  two tickets by the team. The page states this at the top.
- **No cost.** Token counts are shown; prices are not stored, so no amount is.
- **Computed on demand.** There is no report table, no history of reports and no .NET
  projection, all of which the card asks for.
- **Run once, on one database.** Checked by eye on the local test database on 20 November 2026.
