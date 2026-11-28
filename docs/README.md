# VisionIQ documentation

The design documents behind VisionIQ, one place per phase.

## Architecture

- [BRIEF architecture](features/BRIEF-ARCHITECTURE.md): ticket pickup, the brief on the ticket, advice ratings, hotspots.
- [DEFECT architecture](features/DEFECT-ARCHITECTURE.md): reproduce the defect with a failing test, propose a bounded fix, prove it, open a draft pull request.
- [LEARN handbook](LEARN-PHASE-COMPLETE/LEARN-HANDBOOK.md): how history (tickets, pull requests, commits, Confluence) becomes searchable evidence. Diagrams in [ARCHITECTURE-DIAGRAMS.md](LEARN-PHASE-COMPLETE/ARCHITECTURE-DIAGRAMS.md).

## Diagrams

The system and each phase as diagrams, in [Functional/](Functional/):

- [System architecture](Functional/01_System_Architecture.svg) and the [four-phase workflow](Functional/02_Four_Phase_Workflow.svg)
- [LEARN knowledge base pipeline](Functional/03_LEARN_Knowledge_Base_Pipeline.svg), [BRIEF fast path](Functional/04_BRIEF_Fast_Path.svg), [DEFECT red-green path](Functional/05_DEFECT_Red_Green_Path.svg), [ENHANCEMENT guided build](Functional/06_ENHANCEMENT_Guided_Build.svg)
- [Human gate and outcome learning](Functional/07_HUMAN_GATE_Outcome_Learning.svg), [PR-driven learning](Functional/09_PR_Driven_Learning.svg), [model routing](Functional/10_Model_Routing_and_ADK.svg)
- All diagrams in one file: [VisionIQ_Diagrams_All.pdf](Functional/VisionIQ_Diagrams_All.pdf)

## One page per feature

In [features/](features/), one folder per story:

- BRIEF: `BRF-01` ticket pickup to `BRF-08` hotspot sweep
- DEFECT: `DEF-01` reproduce the defect to `DEF-06` honest checks
- ENHANCEMENT: `ENH-01` enhancement guidance, `ENH-02` optional starter pull request
- `FND-05` reliable events, `RPT-01` run report, `RUN-01` run page
