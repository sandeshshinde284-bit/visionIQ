# Team PS04-T11: VisionIQ

- **Problem Statement:** PS-04: Defect Intelligence, on every fix and enhancement
- **Team ID:** `PS04-T11` | **Workload ID:** `HKT2026:PS04:T11`
- **Team Lead:** Sandesh Shinde (`W114216`)
- **Team Members:** Bibhuti Singh (`W194114`), Tejas Palwe (`W136412`)
- **GitLab Subgroup:** `m3sacpc/hackathon-2026/ps04-t11-visioniq`
- **Official Submission Page:** [Confluence Team Page](https://confluence.worldline-solutions.com/spaces/M2CMETS1/pages/3210822835/m3s-ps04-t11-visioniq)

---

## 1. Project Overview & Architecture

VisionIQ reads the history of a product (tickets, pull requests, commits, code and design pages)
and uses it on every new ticket. When an engineer picks up a ticket, VisionIQ posts a brief on the
ticket with the risk areas, what to do, what to avoid and the best approach, each point backed by a
source. For a defect it then writes a failing test, proposes a small fix, proves the fix in a
sandbox and opens a **draft** pull request. An engineer reviews and decides. VisionIQ has no code
that approves or merges.

| Phase | What it does |
| :--- | :--- |
| **LEARN** | Builds the knowledge base from Azure DevOps, Confluence and the code. Every record is versioned and hashed. |
| **BRIEF** | On pickup, posts one comment with a risk band and numbered advice (`ADV-001` ...), each with its evidence. Unsupported advice is removed. |
| **DEFECT** | Failing test, bounded fix, proof that the test now passes, rerun of tests from earlier related fixes, draft pull request. |
| **ENHANCEMENT** | Guidance in eight fixed sections, with an optional starter pull request. |

### Services

| Service | Technology | Role |
| :--- | :--- | :--- |
| `src/VisionIQ.Api` | .NET 10, port 5100 | Ticket pickup, events, brief comment, ratings, draft pull request |
| `src/VisionIQ.Intelligence` | Python 3.12, FastAPI, port 8000 | Search, brief, DEFECT, guidance, model gateway |
| `src/VisionIQ.Ingestor`, `src/VisionIQ.Ingestor.Cli` | .NET 10, port 8080 for hooks | Connectors, sync, webhook host |
| Database | PostgreSQL with pgvector | Schemas `evidence`, `workflow`, `knowledge`, one writing role each |
| Event bus | Google Pub/Sub | `analysis.requested` and `analysis.completed`, with dead-letter topics |

The API and Intelligence never call each other over HTTP. Every hand-over is an event, stored in
the same database transaction as the work it reports (outbox and inbox on both sides).

### Key Highlights

- **Workflow driven by code.** The pipeline is an explicit program, not a free-running agent. A
  model is called for one narrow task at a time, must answer in a fixed JSON structure and has no
  tools. Loops have fixed limits set in the repository's policy, and each round
  receives the measured result of the previous one.
- **Deterministic pre-processing.** Before any model call: retrieval over a published search
  snapshot (keyword, vector and code-path lanes), a rule-based risk band, symbols from Tree-sitter
  (C#) and Python `ast`, and redaction of secrets and personal identifiers. After the call: every
  advice is checked against the exact text of its sources.
- **Proof before claims.** A fix is "verified" only when the same test failed on the unchanged code
  for the reported reason and passed on the changed code. Eight gates are stored with every fix.
- **Cloud Run deployment** in `gbr-mts-wgh-hkt-dev`, region `europe-west3`: three services
  (`visioniq-api`, `visioniq-intelligence`, `visioniq-ingestor-webhooks`) and jobs for migration,
  ingestion, indexing, code scan and the DEFECT test sandbox. `.gitlab-ci.yml` builds, migrates
  and deploys on every push to `main`.

Design documents: [BRIEF architecture](docs/features/BRIEF-ARCHITECTURE.md),
[DEFECT architecture](docs/features/DEFECT-ARCHITECTURE.md),
[LEARN handbook](docs/LEARN-PHASE-COMPLETE/LEARN-HANDBOOK.md), and one folder per story under
[docs/features](docs/features).

---

## 2. Measurable Results ("WIN =" Delta vs. Baseline)

VisionIQ measures itself. At the end of every run it writes a run report (HTML and JSON) to
Cloud Storage under `reports/<project>/<ticket>/`. The report is computed from database rows by
code, with no model involved, and holds:

- the time from ticket pickup to the brief on the ticket,
- the brief's state and risk band, and the advice kept and removed by the evidence check,
- every model call with its task, model, tokens and time,
- every test execution in the sandbox with its outcome,
- the eight gates of the fix and the status of the comment and the draft pull request.

A check that failed or was not run keeps that status in the report. The same report can be
produced locally with `python -m app.report.cli` from `src/VisionIQ.Intelligence`.

---

## 3. Quick Start (Local Development)

Needs Docker, the .NET 10 SDK and Python 3.12. Copy `.env.example` to `.env` and fill in your own
values. Never commit `.env`.

```bash
# Clone the repository
git clone https://gitlab.kazan.myworldline.com/m3sacpc/hackathon-2026/ps04-t11-visioniq/core.git
cd core

# Start PostgreSQL, the Pub/Sub emulator, the API and Intelligence
docker compose up --build -d

# Run the tests
dotnet test ./VisionIQ.sln --configuration Release
python -m pytest tests/intelligence
```

A full run on a real ticket is started with `scripts/run-visioniq-e2e.ps1`. It checks every
prerequisite in numbered steps and saves all logs under `artifacts/e2e-run/`. With
`BRIEF_PUBLISH_MODE=ado` and `FIX_PR_MODE=ado` it posts a real comment and may open a real draft
pull request, so use `record` for both unless you mean to write to Azure DevOps.

---

## 4. Reference Architecture & Starter Templates
> All architectural standards, 12-factor cloud guidelines, FinOps slides, and starter code are maintained in your team's companion repository:
> **[reference-and-templates](../reference-and-templates)**
> - `WORKSPACE.md.template` (Local telemetry attribution)
> - `GUIDELINES_CLOUD_HOSTING_AND_12FACTOR.md` (Cloud Run vs. GKE, ADC auth)
> - `GUIDELINES_FINOPS_AND_SCALED_ROADMAP.md` (FinOps & judging slide blueprint)
> - `INFRASTRUCTURE_DEPLOYMENT_POLICY.md` (M2C Squad governance gate)
> - `ENTERPRISE_CI_AND_DEPLOYMENT_GUIDE.md` (Harbor, GAR & Cloud Run deploy)
> - `sample-service/` (Turn-key Python FastAPI microservice)
