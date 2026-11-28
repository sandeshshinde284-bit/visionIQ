# AI Bill of Materials (AI BoM)

> **Architectural Notice for Participants:** This document is an architectural guideline and reference specification. You do **not** need to manually edit, calculate, or fill in metrics in this file during the hackathon. All telemetry, token consumption, context caching, and cloud costs are captured automatically in BigQuery via your team's universal attribution. Automated dashboarding, scan reporting, and final BoM certification are managed centrally by the platform (Priority 2).

- **Team ID:** PS04-T11
- **Team Name:** VisionIQ
- **Problem Statement:** PS04 — Defect Intelligence on Fixes & Enhancements
- **Universal Workload Key:** HKT2026:PS04:T11

## 1. Automated Telemetry & FinOps Attribution
- **Collection Mode:** Ambient OpenTelemetry (centralized collection in BigQuery)
- **Metrics Tracked Automatically:** Prompt/Completion Tokens, Context Cache Hit Rate, Model Mix, FinOps Compute Spend
- **Manual Bookkeeping Required:** NONE (Tracked 100% automatically via ambient telemetry)
- **Recorded by the application as well:** every model call is stored in `knowledge.llm_calls` with task, provider, model, prompt version, routing version, status, tokens and time. Prompt and response text are not stored.

### AI Models & Compute Surfaces

| Surface / Tool | Foundation Model / Version | Purpose / Role | Cache Hit % |
| :--- | :--- | :--- | :--- |
| Cloud Run: `visioniq-intelligence` | `gemini-3.5-flash` on Vertex AI (`europe-west3`) | Brief draft, regression test selection | Not used |
| Cloud Run: `visioniq-intelligence`, `visioniq-indexing-job` | `gemini-embedding-001`, 768 dimensions, on Vertex AI | Embeddings for search over redacted text | n/a |
| Cloud Run: `visioniq-intelligence` | `claude-haiku-5-5` on the Claude API | Second opinion on the brief; simple code tasks | Not measured |
| Cloud Run: `visioniq-intelligence` | `claude-sonnet-5-5` on the Claude API | File selection; reproduction test and code fix only when the cloud fixer runs (off in the dev deployment, `DEFECT_LOCAL_BACKUP=false`) | Not measured |
| Development | AI coding assistants, Claude Code among them | Code generation and review during the build | Not measured by the team |
| Developer's machine (phase 2, `DEFECT_FIX_MODE=local`: on in the dev deployment and the only fixer) | Claude Code CLI under the developer's own Claude account; the model is chosen by VisionIQ per task | Reproduction tests and code fix | Not measured |

The phase 2 path is the one exception to "every model call goes through VisionIQ's gateway": the
fix task (ticket text, the brief's advice and evidence) goes to a developer's machine, and Claude
Code sends it to a model there, without the gateway's masking, call ledger or cost record. It is
used only for data classified INTERNAL or below, and a fix made this way is never marked
VERIFIED, since VisionIQ does not run its tests again.

Claude calls cache the stable part of the prompt (the source files) across attempts with a
`cache_control` breakpoint (app/llm/providers/claude.py). The hit rate is not measured yet.

## 2. Deterministic Pre-Processing & AST Distillation
- **Static Analysis Tools Used:** Tree-sitter (C# symbols, imports and references), Python `ast`, `git ls-tree` scans at a pinned commit, PostgreSQL full-text search and pgvector
- **Token Reduction Target:** >=80% prompt token reduction via structural AST distillation
- **Token Reduction Measured:** Not measured. No run without pre-processing exists to compare against.
- **What is done before a model call:** retrieval limits the brief to at most 8 evidence items; a rule-based risk band and predicted scope are computed without a model; the DEFECT pipeline shows the model at most 10 context files chosen by search and scope; text is redacted before indexing.

## 3. Compliance & Data Protection
- **Synthetic / Masked Data Confirmed:** YES. Source text is masked before indexing and before any model call (private keys, tokens, authorisation headers, e-mail addresses, phone and card numbers). The pilot runs on a copy branch of one repository.
- **Zero Secrets / Zero PII Confirmed:** YES (Validated via Gitleaks CI Gate)
- **Zero Hardcoded Secrets Confirmed:** YES. Secrets are read from Secret Manager by name at container start.
- **Workload Attribution:** Bound to `HKT2026:PS04:T11`
- **Human Gate:** every pull request is a draft. The application has no approve, complete or merge call.
