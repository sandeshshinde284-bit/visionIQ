# DEF-01 — Reproduce the defect before fixing it

> Story: DEF-01 on the [Trello board](https://trello.com/b/AaucJawp/defect-intelligence) ·
> Gate G3 · Depends on BRF-03, FND-04 · Design v1.11 §8.6.2 · Decision D03
>
> **Status:** implemented and tested with the local runner on a synthetic repository. The Docker
> runner was started once by hand against a local image; no real repository has run in it.
> 11 November 2026. Overall flow: [DEFECT-ARCHITECTURE.md](../DEFECT-ARCHITECTURE.md).

*As an engineer, I want VisionIQ to show a test failing on the current code for the reported
reason, so that I know the fix targets the real bug.*

| Acceptance criterion | How it is met | Status |
| --- | --- | --- |
| The baseline commit and runner image are pinned before any test runs. | `workspace.prepare` accepts only a full commit SHA that exists in the repository. A Docker runner needs an image by digest. The execution manifest (`M1.json`) is written before the first run. | Met |
| The runner has no secrets and restricted network access. | Commands get an environment built from an allowlist. The Docker runner uses `--network none` and drops all capabilities. Every command runs in an export of one commit with no Git directory. The local runner has no network isolation, says so in the result and must be allowed with `DEFECT_ALLOW_LOCAL_RUNNER=true`. | Met for Docker; the local runner is for a developer machine only |
| The test fails with the target failure signature; anything else is reported as UNAVAILABLE, FLAKY or ENVIRONMENT_ERROR and escalated. | The model predicts the failure before the test runs. `results.classify` reads the JUnit report. Only the predicted failure, seen twice, is `REPRODUCED`. The match is on the failure's headline, not on the traceback. Where the test runner cut a value short (`…` or `...`), a predicted fragment also counts when at least 8 of its characters are shown right before the cut and all of them agree; what lies beyond the cut is never taken from elsewhere in the report. Everything else ends the run `BLOCKED` with a reason code. | Met |

## Where the code is

| Task | File (under `src/VisionIQ.Intelligence/app/defect/`) |
| --- | --- |
| S11-01 Fix request and response contracts | `schema.py`, `contracts/fixes/*.schema.json` |
| S11-02 Safe workspace preparation | `workspace.py`, `runner.py`, `policy.py` |
| S11-03 Defect reproduction check | `results.py` |
| S11-04 Generate baseline failing test | `generate.py` (`propose_test`), prompt `defect.reproduction@v10` |

## When the model is missing source code

The model sees the files in scope, the files that use them and what they import, up to
`max_context_files`. Code reached another way (for example a modal opened through a named event)
is not among them.

- **It is told what else exists.** The prompt lists the paths of up to 400 other source files,
  nearest to the code shown first (paths only, no content), so a request can name a real file.
- **It can ask.** If it cannot write the test, it answers `reproducible: false` and lists up to 4
  files in `needed_files`. `pipeline._add_requested` looks them up in the pinned commit and asks
  again within the same attempt, once per attempt.
- **The same rules apply.** No tests, secrets or generated files; a name that matches more than
  one file is not chosen; the total stays within `max_context_files`. Files furthest from the
  defect make room, never the files in scope or a file asked for earlier.
- **Its tests come with it.** When a requested source file has a test file of its own (the
  nearest test of the same kind named after it), that test file is shown in full as well, because
  a test of that code must be added to it. If a proposal is still written at the path of an
  existing test file that was not shown, the file is shown before the next attempt. Logged as
  `fix_requested_tests_shown`.
- **It still ends honestly.** If nothing is found, or the model declines on the last attempt, the
  run ends `reproduction_unavailable` as before.

The log records how many files were requested and which paths were added, never the names the
model wrote. Added 18 and 19 November 2026 (prompt `defect.reproduction@v6`). Seen live on ticket
117162 before the listing existed: the model asked for four files by guessed names and one
existed. The listing and the per-attempt request are tested with a scripted model only.

## Where the starting files come from

Two sources are combined (`pipeline._context_files`):

1. **The brief's prediction** and any file the ticket names. This rests on similar past work, found
   by the knowledge search.
2. **A plain search of the pinned commit for the ticket's own words** (`pipeline.search_ticket`).
   No model and no index, so it also works when the brief predicted nothing or its search was
   down. A file is found by a sentence the ticket quotes or a label it names in capitals ("the
   View Travel Zone button"). Single words never choose a file (that would be a guess); they only
   rank the files found, by how rare they are, and a word in more than 60 files is ignored. At
   most 3 files are taken, one per folder, source code only, under the same path rules. A ticket
   that quotes nothing and names no label gets nothing from this search.

A file both sources point at comes first; then they alternate, the search first. Together they may
fill half of `max_context_files`; the rest is for the files that use them and what those import.
Only if both are empty does the run fall back to past-fix history, and then end
`scope_not_resolved`. Added 19 November 2026. Checked without a model against the real repository
and ticket 117162 (it ranks the file holding the quoted message and the screen with the named
button first); not yet run end to end with a real model. Logged as `fix_ticket_search` and
`fix_scope_combined`, paths and counts only.

## Reason codes

`reproduction_unavailable`, `reproduction_not_red`, `reproduction_different_failure`,
`reproduction_flaky`, `reproduction_environment_error`, `reproduction_test_not_run`,
`reproduction_timeout`, `reproduction_test_invalid`, `baseline_not_pinned`, `baseline_not_found`,
`repository_not_configured`, `repository_unavailable`, `runner_not_allowed`,
`ticket_not_readable`, `scope_not_resolved`. All end the run `BLOCKED`; no fix is attempted.

## How to test

```powershell
python -m pytest tests/intelligence/test_defect_sandbox.py tests/intelligence/test_defect_results.py tests/intelligence/test_defect_worker.py tests/intelligence/test_defect_hardening.py
```

End to end, with the demo repository (see TESTING-KICKOFF-TODAY.md, step 2C.3):

| Check | Expected |
| --- | --- |
| `Reproduction` line | `REPRODUCED`, failure `AssertionError: captured payment was retried` |
| `M1.json` in the evidence folder | Baseline SHA, runner, tool versions, commands; older than `X1.log` |
| `X1.log`, `X2.log` | The red run and its confirmation, both on the baseline commit |
| `--base-sha main` | `BLOCKED` / `baseline_not_pinned` |
| A wrong `message_contains` in the prepared answer | `BLOCKED` / `reproduction_different_failure` |

**Completion evidence** (the execution manifest and a red test log on the live defect): available
for the demo defect only. A live defect needs decision D03 and a real repository.

## Known limits

The review of PR #19 found a sandbox escape through the mounted `.git` directory, unbounded
output, a timeout that left the container running, a failure match on the whole traceback, a
local runner that was refused only in production, and requests left pending when the pipeline is
switched off. All of these are fixed; see
[DEFECT-ARCHITECTURE.md](../DEFECT-ARCHITECTURE.md#review-of-pr-19-fixed-and-still-open).

Still open:

- A test can write its own report. The exit code must agree with it, but a test that forges the
  report and exits with 0 in its own process is not detected.
- The Docker runner has no automated test with a real container, and no real repository's suite
  has run in it.
- A live defect needs decision D03 and a real repository.
