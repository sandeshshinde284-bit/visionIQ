# Baseline-aware engineering intelligence — draft foundation

Status: incomplete; not approved for deployment or historical benchmarking.

## In this draft

- Optional per-project `historical_isolation` (default false).
- Resolve committer timestamp for the exact captured SHA using ADO; missing date fails closed.
- Persist nullable cutoff and parent brief run identity in workflow.analysis_runs; propagate in the request event and deep-run starters.
- Historical requests are deliberately answered BLOCKED with historical_isolation_not_ready until all access paths are implemented. Normal events omit the new nullable fields.
- No production policy change. No changes to ingestion, A9 or fix generation.

The timestamp is a conservative historical boundary, not proof of Git ancestry or historical availability. Do not use branch creation time. For copied branches that have subsequently advanced, explicitly pin the original historical baseline SHA and establish a clean benchmark input.

## Remaining implementation (required before enabling)

1. Capture immutable authorized benchmark ticket input (description/reproduction/expected behaviour, no solution, later comments, relations or previous AI output). Select exact ticket revision and verify live access.
2. Implement historical evidence selection before retrieval ranking, tied to exact indexed revisions and provider availability/completion times, with current ACL enforcement. Unknown provenance fails closed. Use ancestry for same-repository code evidence and actual merged PR metadata. Do not infer historical availability from ingestion time or current work-item timestamps.
3. Apply eligibility to every retrieval lane, hydration, direct source fetch, scope prediction, historical risk windows, graph and dependent queries, lessons and hotspots. Omit derived facts unless all input provenance is eligible; avoid per-run full indexing. Current snapshots may lack historical revisions; report missing evidence rather than substitute newer ones.
4. Bind FIX to exact parent BRIEF run (tenant, ticket revision, repo, SHA and cutoff must agree). Restrict historical fallback scope, prior outcomes, feedback, risk, model prompts and regression-selection evidence. Preserve current normal-mode queries.
5. Propagate isolation to fix task and agent using a negotiated capability/version; never let old agents consume historical tasks. Fresh isolated Git object store (no shared objects, refs, alternates, newer caches), exact SHA fetch, no subsequent arbitrary network/Git access, controlled MCP operations. Disable unrestricted MCP for historical execution until safe structured historical access is implemented. Tool deny lists alone are not a sandbox; verify filesystem and network boundaries for fixer and reviewer.
6. Preserve production behavior and existing quality gates. Add proof of excluded future evidence, mixed main-to-old cache runs, direct MCP lookup, stale brief, missing timestamps, cross-repo evidence and previous benchmark-run contamination. Record limitations; no claim of complete isolation without an end-to-end test.
7. Test database migration and both old/new event contracts; deploy migration, Intelligence, API, compatible agents in that order. Keep historical setting false until independently reviewed. Remove the temporary BLOCKED gate only after all acceptance criteria pass.

## Verification

Static edits via GitHub connector only. No full checkout or .NET/PowerShell/PostgreSQL integration test execution was available in the authoring environment. Review and test before merging. This draft is a foundation, not a completed feature.
