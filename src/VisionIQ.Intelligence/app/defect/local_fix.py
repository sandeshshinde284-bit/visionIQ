"""Phase 2: the fix step done by Claude Code on a developer's machine.

The service keeps everything around the fix: pickup, the brief, the knowledge a fix task carries,
the guardrails, the verdict and the draft pull request. Only writing the tests and the change moves
to a developer's machine, where Claude Code explores the whole repository, builds and runs the
tests, and a script (no AI) referees the result before it is sent back.

The two sides never call each other. A task is a JSON object the service writes to the evidence
bucket (``fix-tasks/<run id>.json``); a helper on the machine reads it, does the work and writes
``fix-results/<run id>/result.json``. The machine starts every connection, so nothing has to reach
into a company network.

What comes back is untrusted: its paths, sizes and claims are checked here and by the guardrails,
and the service, not the machine, pushes the branch.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.defect.schema import Outcome
from app.defect.workspace import is_safe_path

TASK_PREFIX = "fix-tasks/"
RESULT_PREFIX = "fix-results/"
# The steps an agent has done on a task so far (the agent's Send-Progress), for the run page.
PROGRESS_PREFIX = "fix-progress/"
# Each step an agent may report, and the status the run page shows for it.
MACHINE_STEPS: dict[str, Literal["started", "done", "failed"]] = {
    "claimed": "done",
    "code_fetched": "done",
    "fix_started": "started",
    "fix_done": "done",
    "review_started": "started",
    "review_done": "done",
    "revise_started": "started",
    "referee_started": "started",
    "red_green_done": "done",
    "suite_started": "started",
    "suite_done": "done",
    "suite_skipped": "done",
    "correct_started": "started",
    "correct_done": "done",
    "ended": "failed",
    "result_sent": "done",
}
_FACT_NAME = re.compile(r"[a-z_]{1,30}")
_FACT_TEXT = re.compile(r"[A-Za-z0-9._ -]{1,60}")
_RESERVED_FACTS = {"stage", "component", "status"}
MAX_PROGRESS_BYTES = 64 * 1024
# Each agent's heartbeat: <prefix><agent id>.json (the agent's $HeartbeatPrefix).
HEARTBEAT_PREFIX = "fix-agents/"
# Heartbeats read at most (the most recent), and listing pages read at most.
MAX_HEARTBEATS = 50
MAX_LIST_PAGES = 10
# An agent beats every 5 minutes; silent for longer than this, it is not listening.
MACHINE_SILENT_MINUTES = 15
TASK_VERSION = 1
# The fix-quality policy every task asks for; the agent says in its result that it followed it.
QUALITY_POLICY = "fix-quality-v2"
# Starts a note the pull request shows first: a RISK of the brief that the fix set aside.
RISK_WARNING = "Warning:"
MAX_RESULT_BYTES = 8 * 1024 * 1024
MAX_FILES = 40
MAX_TESTS = 4
STORAGE_API = "https://storage.googleapis.com"
# Of the run's time budget, what the wait for a machine leaves to the cloud fixer, the backup:
# a cloud fix takes about 25 minutes.
BACKUP_RESERVE_SECONDS = 1800
# With no backup (DEFECT_LOCAL_BACKUP false): what is kept to check the machine's result.
VERDICT_RESERVE_SECONDS = 300
MAX_BRIEF_ITEMS = 12


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# Every list item from the machine has a size limit: found in review, some had none.
_Name = Annotated[str, StringConstraints(max_length=300)]
_Line = Annotated[str, StringConstraints(max_length=600)]
_Short = Annotated[str, StringConstraints(max_length=100)]
# Longest review finding accepted (the agent's $MaxFindingChars).
MAX_FINDING_CHARS = 1500
_Finding = Annotated[str, StringConstraints(max_length=MAX_FINDING_CHARS)]
# Findings kept across the review rounds of one fix, closed ones included (the agent's
# $MaxReviewFindings).
MAX_REVIEW_FINDINGS = 12
# The only kinds of finding that may be advice; anything else (correctness, a regression, a change
# to existing behaviour, security, an incomplete fix, or a kind not named) blocks, whatever
# severity the reviewer gave it.
ADVISORY_CATEGORIES = frozenset({"style", "maintainability", "test_quality", "scope"})
# A finding the reviewer saw fixed ("resolved"), or whose dispute it accepted ("withdrawn").
CLOSED_FINDINGS = frozenset({"resolved", "withdrawn"})
# Shortest evidence a reviewer gives to close a finding, and shortest check of the fix's impact
# analysis (the agent's $MinResolutionChars and $MinImpactCheckChars).
MIN_RESOLUTION_CHARS = 15
MIN_IMPACT_CHECK_CHARS = 20
# A caller named with its file and line ("TVMScreenController.cs:221").
_FILE_LINE = re.compile(r"\S+\.\w+:\d+")


class LocalRun(_Model):
    """One referee run on the machine."""

    outcome: Outcome
    signature: str | None = Field(default=None, max_length=2000)
    duration_ms: int = Field(default=0, ge=0)
    command: list[_Line] = Field(default_factory=list, max_length=40)
    # Object name in the bucket, under this run's fix-results/<run id>/ (checked by parse_result).
    log: str | None = Field(default=None, max_length=300)


class LocalTest(_Model):
    """A test file the fix adds or changes, with its referee runs: red on the original code with
    only the tests applied, green with the fix."""

    path: str = Field(max_length=300)
    test_ids: list[_Name] = Field(min_length=1, max_length=20)
    content: str
    change: Literal["added", "modified"]
    reason: str = Field(default="", max_length=600)
    # Whether the test asserts the result the ticket reports (True), or only an internal step on
    # the way (False); None when the machine did not say.
    direct: bool | None = None
    red: LocalRun
    green: LocalRun


class LocalSuite(_Model):
    """The whole suite on the original code and with the fix, compared test by test."""

    outcome: Outcome
    cases: int = Field(default=0, ge=0)
    broken: list[_Name] = Field(default_factory=list, max_length=200)
    already_failing: list[_Name] = Field(default_factory=list, max_length=500)
    duration_ms: int = Field(default=0, ge=0)
    log: str | None = Field(default=None, max_length=300)
    # affected: only the test projects that depend on the change ran (0 cases when none does).
    scope: Literal["full", "affected"] = "full"
    # Failed once with the fix and passed when run again: not counted against it.
    flaky: list[_Name] = Field(default_factory=list, max_length=50)
    # Changed files in no project: no nearby test could be chosen for them.
    unmapped: list[_Name] = Field(default_factory=list, max_length=50)
    # Passed on the original code, gone with the fix, in a test class the fix changed.
    removed: list[_Name] = Field(default_factory=list, max_length=50)


class LocalChange(_Model):
    path: str = Field(max_length=300)
    content: str


class LocalMachine(_Model):
    os: str = Field(max_length=80)
    architecture: str = Field(max_length=40)
    toolchain: dict[_Short, _Short] = Field(default_factory=dict, max_length=20)


class LocalAgent(_Model):
    name: str = Field(max_length=60)
    version: str = Field(default="", max_length=60)
    model: str = Field(default="", max_length=80)
    turns: int = Field(default=0, ge=0)
    # The quality policy the agent followed (QUALITY_POLICY); empty for an older agent.
    quality_policy: _Short = ""


# How a test case ran on the machine: passed, failed, skipped, not found in the run, or passed in a
# test run that exited with an error (not trusted).
_CaseOutcome = Literal["PASS", "FAIL", "SKIPPED", "NOT_RUN", "ERROR"]


class LocalRule(_Model):
    """A behaviour the fix must leave as it is, and how the machine checked it. The brief's
    RISK advice is unverified, so it is checked against the code, not taken as a requirement:
    "confirmed" names the test that proves it still holds; "not_confirmed" says why not.
    ``before`` and ``after`` are the referee's (no AI) runs of that test on the original code and
    with the fix: a behaviour that holds today and still holds passes both."""

    rule: _Line
    # Where it comes from: an advice id ("ADV-002"), "ticket", "code" or "history".
    source: _Short = ""
    holds: Literal["confirmed", "not_confirmed"]
    test_id: _Name | None = None
    reason: _Line = ""
    before: _CaseOutcome | None = None
    after: _CaseOutcome | None = None


class LocalFinding(_Model):
    """One finding of the second-pass review, kept by its id across the review rounds. Severity,
    category and status are taken as sent and judged by ``quality_check``: an unknown value
    blocks, it does not refuse the whole result."""

    id: str = Field(pattern=r"^F\d{1,3}$")
    severity: _Short = ""
    category: _Short = ""
    status: _Short = "open"
    text: _Finding
    # The fix's answer: "accepted" (changed) or "disputed", and what changed or the code evidence.
    response: _Short = ""
    evidence: _Finding = ""
    # The reviewer's evidence for closing it.
    resolution: _Finding = ""


def blocks(finding: LocalFinding) -> bool:
    """Whether an open finding holds the fix: all do but advice of an advisory kind."""
    return not (finding.severity == "advisory" and finding.category in ADVISORY_CATEGORIES)


def closed(finding: LocalFinding) -> bool:
    """Whether a finding is closed: "resolved", or "withdrawn" after the fix disputed it, each with
    the reviewer's evidence. Any other is open, whatever its status says."""
    return (
        finding.status in CLOSED_FINDINGS
        and len(finding.resolution.strip()) >= MIN_RESOLUTION_CHARS
        and (finding.status == "resolved" or finding.response == "disputed")
    )


class LocalCorrection(_Model):
    """The fix went back to Claude Code with what the automatic test check found, then everything
    was checked again. ``review``: whether the second-pass review saw the code that is sent.
    ``before_revision``: the revised fix failed, and the fix before the revision is sent."""

    rounds: int = Field(ge=0, le=3)
    found: list[_Line] = Field(default_factory=list, max_length=6)
    review: Literal["after", "before", "none"] = "none"
    before_revision: bool = False


class LocalReview(_Model):
    """A second Claude Code call that reviewed the diff as a strict reviewer before the result was
    written, and again after each revision with the earlier findings and the fix's answers.
    "concerns": blocking findings still open; "not_reviewed": no review was made (no readable
    answer, or no time left), with the reason."""

    verdict: Literal["ok", "concerns", "not_reviewed"]
    findings: list[LocalFinding] = Field(default_factory=list, max_length=MAX_REVIEW_FINDINGS)
    reason: _Line = ""
    revised: bool = False
    # The reviewer's own check of the fix's impact analysis against the code.
    impact_check: _Line = ""


class LocalImpact(_Model):
    """What the fix found before changing code: the callers and shared code it checked, the other
    cases that reach that code (product or user types, flows) and whether each is affected, and
    the behaviour it changes."""

    callers: list[_Line] = Field(default_factory=list, max_length=12)
    cases: list[_Line] = Field(default_factory=list, max_length=12)
    changed: _Line = ""


_Count = Annotated[int, Field(ge=0)]
_AdoItem = Annotated[str, StringConstraints(pattern=r"^(work_item|pull_request):\d{1,10}$")]


class LocalContext(_Model):
    """Whether Claude Code read the ticket from Azure DevOps, from the tool calls it made and
    how they ended, not from what it says: "unavailable" (no access on the machine), "not_used"
    (no call succeeded) or "used" (at least one did)."""

    ado: Literal["used", "not_used", "unavailable"]
    # Azure DevOps tool name -> how many calls succeeded, and how many failed.
    calls: dict[_Short, _Count] = Field(default_factory=dict, max_length=20)
    failed: dict[_Short, _Count] = Field(default_factory=dict, max_length=20)
    # The work items and pull requests successful calls asked for ("work_item:4711"): ids only.
    items: list[_AdoItem] = Field(default_factory=list, max_length=30)


class LocalFixResult(_Model):
    """What the helper on the machine sends back for one task."""

    task_version: Literal[1] = TASK_VERSION
    run_id: str
    base_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    status: Literal["fixed", "not_reproduced", "failed"]
    detail: str = Field(default="", max_length=2000)
    cause: str = Field(default="", max_length=2000)
    summary: str = Field(default="", max_length=2000)
    tests: list[LocalTest] = Field(default_factory=list, max_length=MAX_TESTS)
    changes: list[LocalChange] = Field(default_factory=list, max_length=MAX_FILES)
    scenarios: list[_Line] = Field(default_factory=list, max_length=6)
    uncovered: list[_Line] = Field(default_factory=list, max_length=6)
    # Absent from the results of older agents, so all are optional.
    rules: list[LocalRule] = Field(default_factory=list, max_length=12)
    review: LocalReview | None = None
    correction: LocalCorrection | None = None
    # Nothing passed: the last version is kept next to the logs as candidate.diff.
    candidate_diff: bool = False
    impact: LocalImpact | None = None
    context: LocalContext | None = None
    suite: LocalSuite | None = None
    machine: LocalMachine
    agent: LocalAgent


def broken_rules(result: LocalFixResult, clean: Callable[..., str]) -> list[str]:
    """Rules the fix breaks: a test the fix named passed on the original code and fails with it."""
    named = {test_id for test in result.tests for test_id in test.test_ids}
    return [
        clean(rule.rule) or "a rule (its text was withheld)"
        for rule in result.rules
        if rule.holds == "confirmed"
        and rule.test_id in named
        and rule.before == "PASS"
        and rule.after in ("FAIL", "ERROR")
    ]


def review_clean(review: LocalReview | None) -> bool:
    """Whether the second-pass review ran, checked the impact and left no blocking finding open."""
    if review is None or review.verdict in ("not_reviewed", "concerns"):
        return False
    if len(review.impact_check.strip()) < MIN_IMPACT_CHECK_CHARS:
        return False
    return not any(blocks(finding) for finding in review.findings if not closed(finding))


def quality_check(
    result: LocalFixResult, risk_advice: Sequence[tuple[str, str]], clean: Callable[..., str]
) -> tuple[list[str], list[str]]:
    """The fix-quality gate on a fixed result: (reasons to hold it, notes for the pull request).

    Held, the result gets no pull request; the reasons stay on the run and the ticket. It is held
    when the second-pass review is missing or not made; when a blocking finding is still open
    (judged here from the findings, not from the agent's verdict; a finding the fix disputed stays
    open until a reviewer accepts the evidence); when the fix gave no impact analysis; when a RISK
    advice of the brief was not checked; and when a behaviour said to hold has no test of the fix
    that the referee saw pass on the original code and with the fix. Notes: open advice of the
    review, the impact analysis, a rule found not to hold today and why, and whether the ticket was
    read from Azure DevOps.

    Every task asks for ``QUALITY_POLICY``; a result from an agent that does not say it follows that
    policy (an older agent) is held, not taken as before (found in review: a result shaped like
    an old agent's skipped the gate).

    Found in a live test: the brief warned that a case had to stay blocked;
    Claude Code called that "another defect", and its always-true condition broke it. Every line
    from the machine is cleaned: it reaches the ticket and the pull request.
    """
    if result.status != "fixed":
        return [], []
    notes = _context_notes(result.context)
    if result.agent.quality_policy != QUALITY_POLICY:
        return [
            f"The fix comes from a local agent that does not follow the {QUALITY_POLICY} policy "
            "(no check of the behaviours it keeps, no second-pass review): update the "
            "agent from main."
        ], notes
    holds: list[str] = []
    review = result.review
    if review is None:
        holds.append("The change had no second-pass review.")
    elif review.verdict == "not_reviewed":
        holds.append(f"The change was not reviewed ({clean(review.reason) or 'no reason'}).")
    else:
        after = "after the fix was revised" if review.revised else "and the fix was not revised"
        open_ = [finding for finding in review.findings if not closed(finding)]
        blockers = [finding for finding in open_ if blocks(finding)]
        for finding in blockers:
            text = clean(finding.text, MAX_FINDING_CHARS) or "a finding (withheld)"
            kind = clean(finding.category) or "kind not given"
            line = f"Second-pass review, still open {after} ({finding.id}, {kind}): {text}"
            if finding.response == "disputed":
                evidence = clean(finding.evidence, MAX_FINDING_CHARS) or "no evidence given"
                line += f" The fix disputed it, and no reviewer accepted that: {evidence}"
            holds.append(line)
        if review.verdict == "concerns" and not blockers:
            # The agent's verdict and its findings disagree: not a clean review.
            holds.append("Second-pass review: its verdict names concerns its findings do not show.")
        if len(review.impact_check.strip()) < MIN_IMPACT_CHECK_CHARS:
            holds.append("Second-pass review: it did not check the fix's impact analysis.")
        notes.extend(
            f"Review advice ({finding.id}, {clean(finding.category)}): "
            f"{clean(finding.text, MAX_FINDING_CHARS) or 'withheld'}"
            for finding in open_
            if not blocks(finding)
        )
    impact = result.impact
    if impact is None:
        holds.append(
            "The fix gave no impact analysis: the callers of the changed code and the other cases "
            "that reach it were not named."
        )
    else:
        missing = [
            what
            for what, present in (
                (
                    "a caller with its file and line",
                    any(_FILE_LINE.search(c) for c in impact.callers),
                ),
                (
                    "the other cases that reach the changed code",
                    any(c.strip() for c in impact.cases),
                ),
                ("the behaviour the fix changes", bool(impact.changed.strip())),
            )
            if not present
        ]
        if missing:
            holds.append(
                "The fix's impact analysis is incomplete: it does not name "
                + "; ".join(missing)
                + "."
            )
        cases = "; ".join(clean(case) for case in impact.cases[:4] if clean(case))
        notes.append(
            f"Impact: {(clean(impact.changed) or 'not stated').rstrip('.')}."
            + (f" Other cases checked: {cases}." if cases else "")
        )
    sources = " ".join(rule.source for rule in result.rules)
    for advice_id, statement in risk_advice:
        # Anywhere in a source ("ADV-002", "ADV-002 (brief)", "ADV-002, code"), not only as the
        # whole text: found in review, a correct fix was otherwise held for the way it was written.
        mentioned = re.search(rf"(?<![\w-]){re.escape(advice_id.strip())}(?![\w-])", sources, re.I)
        if advice_id.strip() and not mentioned:
            holds.append(
                f"Not checked: the brief's risk {advice_id} ({clean(statement) or 'withheld'}) "
                "was not said to still hold, nor shown not to apply."
            )
    named = {test_id for test in result.tests for test_id in test.test_ids}
    risk_ids = [advice_id.strip() for advice_id, _ in risk_advice if advice_id.strip()]
    for rule in result.rules:
        text = clean(rule.rule) or "a rule (its text was withheld)"
        if rule.holds == "not_confirmed":
            why = clean(rule.reason) or "no reason given"
            dismissed = [
                advice_id
                for advice_id in risk_ids
                if re.search(rf"(?<![\w-]){re.escape(advice_id)}(?![\w-])", rule.source, re.I)
            ]
            if dismissed:
                # A script cannot judge the reason, so the reviewer is told first (found in review:
                # a risk dismissed in one sentence was one limitation among many).
                notes.insert(
                    0,
                    f"{RISK_WARNING} the brief's risk {', '.join(dismissed)} ({text}) was set "
                    f"aside as not applying: {why}. Check this before merging.",
                )
            else:
                notes.append(f"Not taken as a rule: {text} ({why}).")
        elif not rule.test_id or rule.test_id not in named:
            holds.append(
                f"Not proven: {text} was said to still hold, but no test of the fix checks it."
            )
        elif rule.before != "PASS" or rule.after != "PASS":
            holds.append(
                f"Not proven: {text}: its test must pass on the original code and with the fix "
                f"(before: {rule.before or 'not run'}, after: {rule.after or 'not run'})."
            )
    return holds, notes


def _context_notes(context: LocalContext | None) -> list[str]:
    if context is None:
        return []
    if context.ado == "unavailable":
        return ["Claude Code fixed from the ticket text in the task: no Azure DevOps access."]
    failed = sum(context.failed.values())
    if context.ado == "not_used" or not context.calls:
        if failed:
            return [
                f"Claude Code tried to read the ticket from Azure DevOps, but all {failed} call(s) "
                "failed: it fixed from the ticket text in the task."
            ]
        return ["Claude Code had read-only Azure DevOps access but did not read the ticket there."]
    calls = ", ".join(f"{name} x{count}" for name, count in sorted(context.calls.items()))
    read = ", ".join(item.replace("_", " ").replace(":", " ") for item in context.items)
    line = f"Claude Code read from Azure DevOps: {read or 'no item ids recorded'} ({calls})."
    if failed:
        line += f" {failed} call(s) failed."
    return [line]


def parse_result(raw: bytes, run_id: str, base_sha: str) -> tuple[LocalFixResult | None, str]:
    """The machine's result, or None with the reason it cannot be used. Never trusted as sent:
    it must be about this run and this commit, its paths plain and inside the repository."""
    try:
        result = LocalFixResult.model_validate(json.loads(raw))
    except (ValueError, ValidationError):
        return None, "The result from the developer's machine could not be read."
    if result.run_id != run_id or result.base_sha != base_sha:
        return None, "The result from the developer's machine is for another run or commit."
    paths = [item.path for item in [*result.tests, *result.changes]]
    if any(not is_safe_path(path) for path in paths) or len(set(paths)) != len(paths):
        return None, "The result from the developer's machine names an unsafe or repeated path."
    if result.status == "fixed" and (not result.tests or not result.changes):
        return None, "The result from the developer's machine has no test or no change."
    # Found in review: a log name was used as sent, so it could point at any object in the
    # bucket. A log must be this run's own, under fix-results/<run id>/.
    logs = [run.log for test in result.tests for run in (test.red, test.green)]
    logs.append(result.suite.log if result.suite else None)
    own = f"{RESULT_PREFIX}{run_id}/"
    if any(log and (not log.startswith(own) or not is_safe_path(log)) for log in logs):
        return None, "The result from the developer's machine names a log outside its own run."
    return result, ""


def brief_knowledge(document: dict[str, Any] | None) -> dict[str, Any]:
    """What the ticket's brief concluded, for the fixer: its advice, the risk and why, the
    predicted files and the basis for each, the evidence it cites, and what it could not
    establish. The file names alone leave out most of what the brief knows."""
    if not isinstance(document, dict):
        return {}

    def items(key: str) -> list[dict[str, Any]]:
        value = document.get(key)
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    risk = document.get("risk") if isinstance(document.get("risk"), dict) else {}
    return {
        "advice": [
            {
                "id": item.get("advice_id"),
                "kind": item.get("kind"),
                "statement": item.get("statement"),
                "evidence_ids": item.get("evidence_ids", []),
                "evidence_state": item.get("evidence_state"),
            }
            for item in items("advice")[:MAX_BRIEF_ITEMS]
        ],
        "risk": {"band": risk.get("band"), "explanation": risk.get("explanation")},
        "predicted_files": [
            {
                "path": item.get("path"),
                "basis": item.get("basis"),
                "confidence": item.get("confidence"),
            }
            for item in items("predicted_scope")[:MAX_BRIEF_ITEMS]
        ],
        "evidence": [
            {
                "id": item.get("id"),
                "kind": item.get("kind"),
                "title": item.get("title"),
                "url": item.get("url"),
                "snippet": item.get("snippet"),
            }
            for item in items("evidence")[:MAX_BRIEF_ITEMS]
        ],
        "limitations": [
            line for line in document.get("limitations") or [] if isinstance(line, str)
        ][:MAX_BRIEF_ITEMS],
    }


def work_item_url(organization_url: str | None, project: str, item: str) -> str | None:
    """The Azure DevOps address of a work item, when the organization is known."""
    if not organization_url or not project or not item:
        return None
    return f"{organization_url.rstrip('/')}/{quote(project)}/_workitems/edit/{quote(item)}"


def pull_request_url(repository_source: str, reference: str) -> str | None:
    """The address of a past fix's pull request ("PR 123") in an Azure DevOps repository."""
    number = reference.removeprefix("PR ").strip()
    if not reference.startswith("PR ") or not number.isdigit():
        return None
    if not repository_source.startswith("https://") or "/_git/" not in repository_source:
        return None
    return f"{repository_source.rstrip('/')}/pullrequest/{number}"


def build_task(
    *,
    run_id: str,
    ticket: dict[str, Any],
    repository: dict[str, Any],
    base_sha: str,
    knowledge: dict[str, Any],
    rules: dict[str, Any],
    deadline_epoch: float,
    agent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The fix task: the ticket, VisionIQ's knowledge of it, and the rules the result must keep.

    ``knowledge`` is what makes this more than a coding assistant: the brief's predicted files,
    the files VisionIQ chose, similar past fixes and the files they changed, the risk band.
    ``agent`` is the service's choice for Claude Code (model, turn budget): the machine follows it.
    """
    return {
        "task_version": TASK_VERSION,
        "run_id": run_id,
        "ticket": ticket,
        "repository": repository,
        "base_sha": base_sha,
        "knowledge": knowledge,
        "rules": rules,
        "agent": agent or {},
        "quality_policy": QUALITY_POLICY,
        "result_object": f"{RESULT_PREFIX}{run_id}/result.json",
        "deadline_epoch": int(deadline_epoch),
    }


class BucketChannel:
    """Fix tasks and results as objects in one bucket, through the Cloud Storage JSON API."""

    def __init__(self, bucket: str, session: Any = None) -> None:
        self._bucket = bucket
        if session is None:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession

            credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/devstorage.read_write"]
            )
            session = AuthorizedSession(credentials)
        self._session = session

    def put(self, name: str, value: dict[str, Any]) -> None:
        response = self._session.post(
            f"{STORAGE_API}/upload/storage/v1/b/{self._bucket}/o",
            params={"uploadType": "media", "name": name},
            data=json.dumps(value, sort_keys=True).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            timeout=60,
        )
        if response.status_code != 200:
            raise RuntimeError(f"upload_http_{response.status_code}")

    def get(self, name: str, limit: int = MAX_RESULT_BYTES) -> bytes | None:

        response = self._session.get(
            f"{STORAGE_API}/storage/v1/b/{self._bucket}/o/{quote(name, safe='')}",
            params={"alt": "media"},
            headers={"Range": f"bytes=0-{limit - 1}"},
            timeout=60,
        )
        if response.status_code == 404:
            return None
        if response.status_code not in (200, 206):
            raise RuntimeError(f"download_http_{response.status_code}")
        return bytes(response.content)[:limit]

    def delete(self, name: str) -> None:

        self._session.delete(
            f"{STORAGE_API}/storage/v1/b/{self._bucket}/o/{quote(name, safe='')}", timeout=30
        )

    def list(self, prefix: str, limit: int = MAX_HEARTBEATS) -> list[tuple[str, datetime]]:
        """The ``limit`` most recently written objects under ``prefix``: name and when last
        written (storage's clock). Every page is read, so an old object cannot hide a new one."""
        found: list[tuple[str, datetime]] = []
        token: str | None = None
        for _ in range(MAX_LIST_PAGES):
            params: dict[str, Any] = {
                "prefix": prefix,
                "fields": "items(name,updated),nextPageToken",
                "maxResults": 1000,
            }
            if token:
                params["pageToken"] = token
            response = self._session.get(
                f"{STORAGE_API}/storage/v1/b/{self._bucket}/o", params=params, timeout=30
            )
            if response.status_code != 200:
                raise RuntimeError(f"list_http_{response.status_code}")
            body = response.json()
            found.extend(
                (
                    str(item["name"]),
                    datetime.fromisoformat(str(item["updated"]).replace("Z", "+00:00")),
                )
                for item in body.get("items", [])
            )
            token = body.get("nextPageToken")
            if not token:
                break
        found.sort(key=lambda item: item[1], reverse=True)
        return found[:limit]


def machine_steps(raw: bytes | None, run_id: str) -> list[dict[str, Any]]:
    """The steps of an agent's progress file that may be shown: known step names with numbers,
    booleans and short codes. The file comes from a developer's machine, so anything else in it
    is left out."""
    if not raw or len(raw) > MAX_PROGRESS_BYTES:
        return []
    try:
        document = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return []
    if not isinstance(document, dict) or document.get("run_id") != run_id:
        return []
    steps: list[dict[str, Any]] = []
    for item in document.get("steps") or []:
        if not isinstance(item, dict) or item.get("step") not in MACHINE_STEPS:
            continue
        facts = item.get("facts") if isinstance(item.get("facts"), dict) else {}
        kept = {
            key: value
            for key, value in facts.items()
            if isinstance(key, str)
            and _FACT_NAME.fullmatch(key)
            and key not in _RESERVED_FACTS
            and (
                isinstance(value, bool | int)
                or (isinstance(value, str) and _FACT_TEXT.fullmatch(value))
            )
        }
        at = item.get("at")
        steps.append(
            {
                "step": item["step"],
                "at": at if isinstance(at, str) and len(at) <= 40 else None,
                "facts": kept,
            }
        )
    return steps[:50]


def wait_for_result(
    channel: BucketChannel,
    name: str,
    seconds: float,
    poll_seconds: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    stop: Callable[[], bool] | None = None,
    on_poll: Callable[[], None] | None = None,
) -> bytes | None:
    """The result object once it exists, or None when ``seconds`` pass without one. A failed
    read is retried at the next poll: a passing storage fault never ends the wait. Found in
    review: only RuntimeError was caught, so a dropped connection ended the whole run.
    ``on_poll`` runs at every poll (the machine's progress); its errors never end the wait."""
    deadline = clock() + seconds
    while True:
        if on_poll is not None:
            with contextlib.suppress(Exception):  # progress is for the run page only
                on_poll()
        try:
            found = channel.get(name)
        except Exception:  # network, credentials or storage: all retried at the next poll
            found = None
        if found is not None:
            return found
        if clock() + poll_seconds > deadline or (stop is not None and stop()):
            return None
        sleep(poll_seconds)


def run_names(tests: Sequence[LocalTest]) -> list[str]:
    """Every test id of the fix's tests, in order."""
    return [test_id for test in tests for test_id in test.test_ids]
