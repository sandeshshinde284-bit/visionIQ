# Baseline-aware engineering intelligence — draft for review

Status: implementation draft; historical execution disabled by default. Do not merge or deploy
until the independent review and integration acceptance tests pass.

## Semantics

- Normal runs retain current authorized knowledge and the normal local-agent configuration.
- Historical runs are opt-in per pickup-policy project (`historical_isolation: true`).
- The cutoff comes from the exact pinned Git commit's UTC committer timestamp, not branch creation
  time. A benchmark branch that has advanced must be reset or explicitly pinned to the original
  baseline before pickup. The timestamp is not itself proof of ancestry.
- Migration 0032 persists cutoff and parent BRIEF run ID; optional event fields preserve older
  producer compatibility. FIX verifies the exact parent tenant, project, ticket revision,
  repository, SHA, branch, security scope and cutoff. Missing parent fails closed.
- LEARN ingestion and normal indexing continue. Historical retrieval filters the exact archived
  revision and content hash before keyword/vector limits and again during hydration/direct fetch.
  Current and historical ACLs must permit the read. Git evidence is bound to the configured
  repository URL and a commit ancestry set obtained by fetching the exact SHA, without tags or
  shared objects. The bounded in-process cache contains only immutable ancestor IDs.
- Historical work-item discussion, system info, current graph and dependency scans are excluded.
  Benchmark ticket fields are read only from the exact picked-up native revision and indexed
  content hash. **The benchmark operator must first sanitize the title, description, reproduction
  steps and acceptance criteria.** This is not automatic semantic removal of a human answer.
- A historical completed PR needs actual merge SHA ancestry, a completion timestamp within the
  cutoff, and the exact archived pre-cutoff revision. The metadata normalizer now retains validated
  completed merge SHA/date; previously archived revisions may lack those fields. Historical links
  and changed paths additionally require observed pre-cutoff provenance, readable source evidence,
  and no known later review or ambiguous revert. No guessing from a PR name or creation date.
- BRIEF/FIX share these rules. Missing aggregate provenance is reported as unknown rather than
  zero or low risk. Latest lessons, hotspots and graph facts are intentionally omitted for
  historical runs until they can be reconstructed with verified per-baseline provenance.
  Previous VisionIQ outcomes and feedback are not used in historical FIX.

## Historical execution (disabled until deployment acceptance)

1. Apply migration 0032, deploy compatible Intelligence before API, and upgrade the historical
   agent. Existing normal agents and normal task/result format remain v1.
2. Use a **dedicated task bucket** that the normal agents cannot read, with a separate restricted
   execution identity. Do not use the normal task, evidence, or reporting bucket. No bucket,
   IAM or network policy is provisioned by this PR.
3. Configure the historical runner as a disposable, isolated environment, with a clean Claude
   home and no access to other developer checkouts, previous run artifacts, general ADO credentials,
   other buckets or unrestricted network during model/test execution. Only a trusted acquisition
   stage may fetch the exact baseline; allow approved model/dependency services as necessary.
   Tool deny lists and Git checks are defence in depth, **not an OS/network sandbox**. The external
   filesystem, credential and egress boundary must be implemented and verified before enablement.
4. Historical mode is supported for defects with the local FIX path only. Once isolated execution
   is independently accepted, configure `HISTORICAL_FIX_TASK_BUCKET` and
   `HISTORICAL_EXECUTION_ENABLED=true` in Intelligence, and set `historical_isolation: true`
   only for the benchmark pickup policy. Default is false. Keep normal execution unchanged.
5. On the isolated runner, launch the agent manually, for example:

   ```powershell
   .\visioniq-local-agent.ps1 -Bucket <dedicated-bucket> -Historical -Once -WorkRoot C:\viq-iso-unique
   ```

   The work root must be new or empty, and one task runs per process. The historical queue uses
   `historical-fix-tasks/`, task version 2, and a fresh Git object database. The agent rejects
   extra objects and shallow history, disables the live ADO MCP server for both fixer and reviewer,
   and denies obvious network/Git fetch operations. Result v2 must report the restricted context.
   The agent is still not a sandbox by itself. Retire the runner after uploading the result.
6. Cloud FIX uses an exact-SHA workspace, no shared repository cache and no full-clone or
   unrestricted cloud-fixer fallback. If historical task handover fails, it holds the run.
   Quality, test and PR gates are unchanged.

## Acceptance checks

- Old and new event contracts, migration/rollback, normal pickup, normal BRIEF/FIX and ENH.
- Keyword, vector, hydration and direct source reads exclude future ticket text, old-date
  nonancestor commits, newer PR completion/reviews and unverified metadata. Include retained
  eligible evidence in the positive tests; enforce live ACL revocation.
- Exact parent BRIEF selection rejects wrong tenant, revision, scope, SHA, branch and cutoff.
- Git old-SHA fetch, main-then-old execution and extra-object detection; no newer history visible.
- Old agents cannot consume historical queue, wrong result version rejected, live MCP absent,
  unauthorized Git/ADO/filesystem/bucket access refused in the actual runner.
- Run historical defect without human solution, compare only after generation, and separately
  prove production regression suite/A9/PR gates unchanged. Measure real wall-clock overhead.

## Verification and limitations

Source changes were made using the GitHub connector; no full checkout was available here.
Added focused Python, PowerShell, pickup/contract and PostgreSQL retrieval tests. A local Git
command-level smoke test verified exact old-SHA fetch (no newer commit or tags) and detected
an intentionally contaminated object store. Full Python, .NET, PowerShell, PostgreSQL and live
ADO E2E suites have NOT run.

Historical recall depends on retained revisions: earlier PR metadata may need a reviewed
backfill from immutable archives. The live snapshot may lack old versions, and pre-cutoff link
observations may not exist for retrospective benchmarks; omit unavailable evidence rather than
substitute newer evidence. Full historical lesson/hotspot/graph reconstruction and automatic
ticket sanitization are not implemented. A new isolated task bucket and a verified execution
boundary are prerequisites; they were not provisioned by this PR. Historical execution stays
disabled until review and acceptance. This draft is not proof of complete non-leakage.
