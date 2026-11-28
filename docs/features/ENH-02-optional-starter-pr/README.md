# ENH-02 — Optional starter PR

> Story: [Trello ENH-02](https://trello.com/c/y5g0nBpy) · Gate G3 · Depends on ENH-01, DEF-05,
> HG-01 · Design v1.11 §2.1, §8.5, §8.6.4
>
> **Status:** implemented and tested with scripted and offline models, against PostgreSQL and
> with the Azure DevOps adapter on a fake HTTP handler, 16 November 2026. **Not yet run with a
> real model, and no pull request has been opened on a real repository** (see
> [Not verified yet](#not-verified-yet)). Everything is off by default.
> Builds on: [ENH-01 guidance](../ENH-01-enhancement-guidance/README.md) and the
> [DEF-05 draft pull request](../DEF-05-draft-pr/README.md).

*As an engineer, I want a starter PR when the change is well understood, so that I can begin
from a scaffold instead of a blank branch.*

| Acceptance criterion | How it is met |
| --- | --- |
| A starter PR is created only when the engineer asks for it or policy allows it. | Three switches, all off by default. The API asks for a starter only with `STARTER_PR_MODE=on_request` (the engineer replies `visioniq starter-pr` on the ticket) or `auto` (policy: after guidance that came out `PUBLISHED`). The repository's owners must set `starter_pr.enabled` in the fix policy. Intelligence must run with `STARTER_PIPELINE_ENABLED=true`. Without all three nothing is created. |
| It is a draft, created by the bot with no merge permission, and linked to the work item. | The starter is delivered by the DEF-05 path: `isDraft: true`, `workItemRefs` with the ticket, the bot token `ADO_PR_PAT` (branch and PR rights only, HG-01). The code never approves, completes or sets auto-complete. A starter result that is not a draft is refused (`pull_request_not_draft`). |
| Not creating a starter PR is never a failure: guidance alone completes the enhancement path. | The guidance is published before, and independently of, any starter. Every reason for not creating one is an answer with a reason code: the webhook replies `202`, the run ends `BLOCKED` with the reason, and the delivery row is `skipped` (`no_draft_pull_request`), never `failed`. |

Technical tasks of the card: PROP-04 is [When a starter is created](#when-a-starter-is-created-prop-04),
PROP-05 is [The scaffold](#the-scaffold-prop-05), PROP-06 is
[The draft pull request](#the-draft-pull-request-prop-06).

## What a starter is, and is not

A starter is a **scaffold**: the files, types, signatures and test stubs the guidance calls for,
with a `TODO(ADV-nnn)` where the engineer must decide or implement something. It is committed on
a branch `visioniq/starter/<ticket>-<run>` on top of the commit the ticket was picked up at.

- **Nothing is built, run or tested.** A starter is therefore never `VERIFIED` and never green.
  Its result has state `PARTIAL`, verdict `INCONCLUSIVE` and the reason
  `starter_scaffold_not_verified`. The pull request's description says "Status: NOT VERIFIED"
  right after its opening notice.
- **Only one check can pass:** the patch policy. The checks for the suite, past regressions and
  performance are posted as pending ("not run"), reproduction and fix test as not applicable.
  The API enforces this itself: whatever a stored starter result says, no other check is
  posted as passed. After the engineer's first commit the policy check is pending too (it
  was about the scaffold), and the two that do not apply still do not apply.
- It is optional. Design §8.5: "No 'always generate complete PR' assumption; starter PR is
  optional."

## The flow

```
 Azure DevOps               VisionIQ.Api (.NET)                         Intelligence (Python)
 ────────────               ───────────────────                         ─────────────────────
 Story #4712 picked up ───► guidance run (brief, kind enhancement) ───► ENH-01 guidance, stored
                            guidance comment on the ticket  ◄────────── analysis.completed
                            (says how to ask, when the mode is on)
   EITHER  engineer replies
   "visioniq starter-pr" ─► POST /webhooks/ado: same checks as a rating
   OR      STARTER_PR_MODE=auto and the guidance is PUBLISHED
                            StarterRunStarter: ONE run per guidance run,
                            mode "deep", ticket_kind "enhancement"
                              │ analysis.requested (Pub/Sub, FND-05)
                              └──────────────────────────────────────► accepted only with
                                                                        STARTER_PIPELINE_ENABLED
                                                                        fix worker → app/starter:
                                                                          policy allows it?
                                                                          guidance PUBLISHED, enough sections?
                                                                          clone at the pinned commit
                                                                          model: starter_scaffold (may decline)
                                                                          patch rules (8.6.4)
                                                                          commit on visioniq/starter/…
                                                                        result kind "starter" in
                                                                        knowledge.fix_runs
                            inbox: deep result ─► workflow.fix_pull_requests ◄── analysis.completed
                            FixPullRequestPublisher (DEF-05, FIX_PR_MODE):
                              push branch, verify the tree, open DRAFT PR
 draft PR, linked to #4712 ◄─ linked to the work item, six honest checks
```

## When a starter is created (PROP-04)

The card left the trigger undecided. This is the rule as implemented; it is one place to change
if the team decides otherwise.

**1. Who may ask (API, `STARTER_PR_MODE`).**

| Value | A starter run is started when |
| --- | --- |
| `off` (default) | never |
| `on_request` | an engineer replies on the ticket with a line that starts with `visioniq starter-pr` |
| `auto` | as `on_request`, and also by policy as soon as the guidance arrives `PUBLISHED` |

A request is a "work item commented" delivery on `POST /webhooks/ado`, like a rating (BRF-06).
The same rules decide whether the comment counts: configured organization and project, on the
pilot list (`PICKUP_ALLOWED_WORK_ITEM_IDS`), not written by a VisionIQ bot identity. Accepted
spellings: `visioniq starter-pr`, `/visioniq starter pr`, `@visioniq: starter pull request`.
The command must start a line, so a sentence that only mentions it asks for nothing. Rating
lines in the same comment are recorded as usual. VisionIQ's own guidance comment shows the
command and is never read as a request. The command is the whole line: a quoted line
(`> visioniq starter-pr`) or one that goes on (`visioniq starter-pr is not needed`) asks for
nothing. The guidance comment shows the command only in `on_request` mode and only when a
starter could be delivered (`FIX_PR_MODE` is not `off`).

The webhook's answers (all `202`, none is an error):

| Status | Reason | Meaning |
| --- | --- | --- |
| `queued` | | A starter run was started for the ticket's newest guidance |
| `duplicate` | `starter_already_requested` | That guidance already has its starter run |
| `ignored` | `starter_pr_not_enabled` | `STARTER_PR_MODE` is off |
| `ignored` | `no_enhancement_guidance` | The ticket's newest pickup is not an enhancement with guidance (for example it is a defect, or was never picked up) |
| `ignored` | `guidance_not_published` | The guidance is partial or blocked: the change is not well understood |
| `ignored` | `guidance_not_ready` | The guidance for the newest picked-up revision is still being written; ask again when it is on the ticket |
| `ignored` | `organization_not_allowed`, `project_not_configured`, `work_item_not_allowlisted`, `bot_comment` | As for a rating |

**2. At most one starter per guidance.** The starter run takes the guidance run's policy revision
plus `.starter` in the one-run-per-pickup index (the fix run uses `.fix`), so asking twice, a
redelivered event, or `auto` followed by a request never creates a second run. A new revision of
the ticket gets new guidance and can get a new starter; so does the same revision picked up
again under a changed pickup policy.

**3. Whether the change is "well understood" (Intelligence, decided by code).**

| Check | Otherwise the run answers `BLOCKED` with |
| --- | --- |
| The repository is in the fix policy | `repository_not_configured` |
| Its owners allow starters: `"starter_pr": {"enabled": true}` | `starter_not_allowed_by_policy` |
| The ticket is readable under the run's access scope | `ticket_not_readable` |
| Enhancement guidance exists for **this revision** of the ticket | `starter_guidance_not_found` |
| The guidance is `PUBLISHED` and at least `min_covered_sections` (default 3) of its eight sections are covered by evidence | `starter_change_not_well_understood` |
| A file the guidance predicted or the ticket names exists at the pinned commit | `scope_not_resolved` |

The first five are decided before anything is fetched; the last one needs the repository at
the pinned commit. No model is called until all six hold.

## The scaffold (PROP-05)

- **One routed model call per attempt**, task `starter_scaffold`, prompt
  `enhancement.starter@v1`, routed to Claude only (the same single route as a code fix; routing
  revision `routing-2026-11-16.1`). Decision D04 applies: Claude receives nothing unless
  `CLAUDE_ROUTE` and `LLM_CLAUDE_MAX_CLASSIFICATION` allow it; then the run answers with the
  gateway's reason (`llm_no_allowed_provider`).
- **What the model sees:** the ticket, the guidance items as numbered evidence (`ADV-nnn`, their
  section, their statement) and the files in scope at the pinned commit, all inside
  `<untrusted_data>` blocks; and, as plain facts written by code, the policy's paths and the
  size budget. The prompt tells the model that guidance describes what is wanted and is not an
  instruction to it.
- **The model may decline** (`suitable: false` with a reason). That ends the run with
  `starter_declined_by_model`; it is not asked again.
- **The patch rules of a fix apply** (`app/defect/guardrails.py`, design §8.6.4), with one
  difference: a starter may **add** a test file where the repository keeps its tests. Nobody may
  edit an existing test. A proposal that breaks a rule is rejected and the model may try again
  (`starter_pr.max_iterations`, default 2); if every proposal breaks a rule the run ends
  `starter_scaffold_rejected`.
- **A scaffold that needs an engineer is not pushed.** A file in a restricted area (payment,
  security, identity, schema, hardware), a dependency or secret file, or a scaffold larger than
  the starter's own budget (`max_files`, `max_lines`) ends the run `PARTIAL` / `NEEDS_REVIEW`
  with `starter_needs_engineer_review` and **no pull request**.
- Model text shown to people (summary, checklist) is bounded, and dropped if it carries
  instructions or secrets. In the pull request it is escaped, so it cannot become a link, an
  image or a mention.

## The draft pull request (PROP-06)

A starter is stored as a fix result with `"kind": "starter"`, so the API delivers it exactly
like a fix (DEF-05): the branch is created from the pinned commit, the pushed tree is compared
with the tree the result names, the pull request is opened as a **draft** with the work item
linked, and six statuses are posted. What differs for a starter:

| | Fix | Starter |
| --- | --- | --- |
| Branch | `visioniq/fix/…` | `visioniq/starter/…` (each kind is refused on the other's branches) |
| Files in the commit | the reproduction test and the fix | the scaffold only |
| Title | `[VisionIQ draft] Fix for #…` | `[VisionIQ draft] Starter for #…` |
| Description | defect, reproduction, cause, fix, verification | status NOT VERIFIED, what the scaffold contains, a checklist of what is left, the checks, the guidance it follows |
| Checks | as measured | patch policy only can be green; three pending (not run), two not applicable |
| Result and run | a fix result on a defect's run | a starter result on an enhancement's run; a result whose kind is not the kind of its run is refused (`fix_result_does_not_match_run`) |

Whether a pull request is really opened is `FIX_PR_MODE` (`off`, `record`, `ado`), as for a
fix. With `record` the request that would be sent is kept in `workflow.fix_pull_requests`.

## Settings

| Setting | Service | Default | Meaning |
| --- | --- | --- | --- |
| `STARTER_PR_MODE` | API | `off` | `off`, `on_request` or `auto` (above). Anything else stops the service at start-up |
| `STARTER_PIPELINE_ENABLED` | Intelligence | `false` | Answer starter requests. Off: a starter request is answered `BLOCKED` / `starter_pipeline_disabled` at once |
| `DEFECT_POLICY_FILE` | Intelligence | unset | **Required** when `STARTER_PIPELINE_ENABLED` is true: the service does not start without it |
| `starter_pr` in that file | Intelligence | `enabled: false` | Per repository: `enabled`, `min_covered_sections` (3), `max_iterations` (2), `max_files` (8, at most 40), `max_lines` (400) |
| `FIX_PR_MODE`, `ADO_PR_PAT` | API | `off` | The existing DEF-05 delivery; a starter needs `record` or `ado` to be delivered |

A starter uses the fix run's other settings unchanged: `DEFECT_POLICY_FILE`, `ADO_ORG_URL` and
`ADO_READ_PAT` for the clone, `DEFECT_REPO_CACHE_DIR`, `DEFECT_REPO_FETCH`, and the per-run
budget `DEFECT_MAX_*_PER_RUN`. It needs **no runner**: a service with only
`STARTER_PIPELINE_ENABLED=true` starts without Docker or `DEFECT_ALLOW_LOCAL_RUNNER`.

With `STARTER_PR_MODE` on and `FIX_PR_MODE=off` starters are prepared and never opened; the API
logs a warning at start-up (event 666).

`.env.example` does not list `STARTER_PR_MODE` and `STARTER_PIPELINE_ENABLED` yet (the file
could not be edited in this change); add them there.

### Switching it on, and off

An Intelligence build from before this change treats every deep request as a defect fix run.
So the order matters:

1. Deploy **Intelligence** with this change (and `STARTER_PIPELINE_ENABLED=true` where wanted).
2. Deploy the API.
3. Only then set `STARTER_PR_MODE`.

To roll Intelligence back, set `STARTER_PR_MODE=off` first.

## Contracts changed

Both additive. Deploy the API and Intelligence together, in the order under
[Switching it on, and off](#switching-it-on-and-off).

| Contract | Change |
| --- | --- |
| `contracts/fixes/fix-result.v1.schema.json` | `kind` (`fix`, the default, or `starter`) and `starter` (the guidance brief id, its advice ids, covered sections, summary, checklist) |
| `contracts/fixes/fixtures/fix-result.starter.v1.json` | New fixture written by a real starter run; read by the .NET tests |

No event contract change: a starter request is `analysis.requested` with `analysis_mode: deep`
and `ticket_kind: enhancement`, both of which exist. **No database migration**: the result is
stored in `knowledge.fix_runs` and delivered through `workflow.fix_pull_requests`.

## Where the code is

| Task | File |
| --- | --- |
| PROP-04 who may ask | `src/VisionIQ.Api/Features/Starters/StarterPullRequestOptions.cs`, `StarterRequests.cs` (command, endpoint, store), `StarterRunStarter.cs` |
| PROP-04 by policy | `Features/Events/InboundEvents.cs` (after a published brief) |
| PROP-04 on the webhook | `Features/Pickup/PickupWebhookEndpoints.cs` |
| The hint in the guidance comment | `Features/Briefs/BriefCommentRenderer.cs` |
| PROP-04 well understood, PROP-05 | `src/VisionIQ.Intelligence/app/starter/pipeline.py` |
| The prompt and route | `app/llm/prompts.py` (`enhancement.starter@v1`), `app/llm/routing.py` |
| Adding a test file | `app/defect/guardrails.py` (`allow_new_tests`) |
| The repository's switch | `app/defect/policy.py` (`StarterPolicy`) |
| Accepting and answering | `app/events/processing.py`, `app/defect/worker.py` |
| PROP-06 title and description | `app/starter/report.py` |
| PROP-06 delivery | `Features/Fixes/FixDocument.cs` (`Kind`, files, branches), `FixPullRequestPublishers.cs` |
| Local command | `app/starter/cli.py`, `scripts/defect-demo/make_demo_repo.py` |

## How to test

Step 2D of TESTING-KICKOFF-TODAY.md has the full
walkthrough. In short:

```powershell
# Unit tests
python -m pytest tests/intelligence/test_starter_pipeline.py -q        # 44 passed
dotnet test tests/VisionIQ.Api.Tests --configuration Release --filter FullyQualifiedName~StarterPullRequestTests   # 48 passed

# Against PostgreSQL (disposable database, after python -m db.manage all)
$env:VISIONIQ_DB_INTEGRATION = "1"
python -m pytest tests/intelligence/test_starter_pipeline_db.py -q     # 3 passed
$env:VISIONIQ_FIX_DB_INTEGRATION = "1"
dotnet test tests/VisionIQ.Api.Tests --configuration Release --filter FullyQualifiedName~FixDeliveryDatabaseIntegrationTests   # 5 passed

# The scaffold end to end, no database, no Azure DevOps, no model provider
python scripts/defect-demo/make_demo_repo.py --out $env:TEMP\kiosk-demo
# then run the second command it prints (python -m app.starter.cli ...) from src/VisionIQ.Intelligence
```

| Check | Expected |
| --- | --- |
| The demo command | Exit code 0; `State PARTIAL, verdict INCONCLUSIVE`; two added files; `Checks: NOT_GREEN` with only `patch_policy` PASS; `pr-description.md` has the title, the draft notice, then "Status: NOT VERIFIED" |
| The same command with `defect-policy.json` (starters not switched on) | Exit code 3; `starter_not_allowed_by_policy`; "No starter pull request." |
| A request by comment with `STARTER_PR_MODE` unset | `202`, `ignored` / `starter_pr_not_enabled` |

**Completion evidence** of the story is "a requested starter PR on the live enhancement, or the
documented decision not to offer one". The live pull request is **blocked by the read-only
rule** of the testing guide (it writes to a repository). The decision is documented above:
starters are off by default and are offered only under the three switches.

## Not verified yet

- **A scaffold from a real model.** The tests use scripted answers and the offline stand-in.
  How useful Claude's scaffolds are, and how often it declines, is not known until it is run.
  Decision D04 (what data may go to Claude) is still open, and code leaves the process here.
- **A real pull request.** `FIX_PR_MODE=ado` has never been run against Azure DevOps, for a fix
  or for a starter. The adapter is tested against a fake HTTP handler.
- **The whole chain across both services** (comment → run → Pub/Sub → scaffold → delivery) has
  not been run in Docker Compose. Each half is tested against PostgreSQL, and the scaffold with
  the local command.
- **The "work item commented" service hook** on a real project is untested, as for ratings.

## Known limits

- **The repository's own CI is the first thing that executes a starter.** A fix runs in the
  sandbox before any pull request exists; a starter does not. Opening the draft pull request
  starts the repository's PR pipeline on model-written code (new source and new test files)
  that was derived from ticket text. The patch rules still apply to it (no secrets, no
  dependency changes, restricted areas stop for review), but it was never executed. For a
  repository whose PR builds can reach secrets or deploy, prefer `on_request` to `auto`, so a
  person asked for each starter, and treat the draft like a pull request from a fork.
- A starter is not built or tested by VisionIQ. Running the repository's suite on it in the
  sandbox would be the next step; today the suite check is posted as pending, and the
  repository's own CI on the pull request is the first thing that runs the code.
- A request applies to the ticket's newest enhancement guidance. If the ticket changed since,
  the guidance (and so the starter) is for the revision that was picked up.
- "Well understood" is a count of covered sections plus a published state. It does not judge the
  content of the guidance; the model can still decline.
- Rating a starter (accept, modify, reject) is not recorded as its own outcome; the engineer's
  decision is the pull request's.
- The card's PROP tasks were marked *proposed, not yet approved*, and report delivery (D11) is
  open. This implements them as proposed.
