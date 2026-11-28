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

import json
import time
from collections.abc import Callable, Sequence
from typing import Annotated, Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.defect.schema import Outcome
from app.defect.workspace import is_safe_path

TASK_PREFIX = "fix-tasks/"
RESULT_PREFIX = "fix-results/"
TASK_VERSION = 1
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


class LocalRule(_Model):
    """A behaviour the fix must leave as it is (A9), and how the machine checked it. The brief's
    RISK advice is unverified, so it is checked against the code, not taken as a requirement:
    "confirmed" names the test that proves it still holds; "not_confirmed" says why not."""

    rule: _Line
    # Where it comes from: an advice id ("ADV-002"), "ticket", "code" or "history".
    source: _Short = ""
    holds: Literal["confirmed", "not_confirmed"]
    test_id: _Name | None = None
    reason: _Line = ""


class LocalReview(_Model):
    """A second Claude Code call that reviewed the diff as a strict reviewer before the result was
    written (A9): "concerns" lists what it found; "revised" says the fix went back once."""

    verdict: Literal["ok", "concerns"]
    findings: list[_Line] = Field(default_factory=list, max_length=6)
    revised: bool = False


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
    # A9: absent from results of agents before A9, so both are optional.
    rules: list[LocalRule] = Field(default_factory=list, max_length=12)
    review: LocalReview | None = None
    suite: LocalSuite | None = None
    machine: LocalMachine
    agent: LocalAgent


def rule_findings(
    result: LocalFixResult, risk_advice: Sequence[tuple[str, str]], clean: Callable[[str], str]
) -> list[str]:
    """What the reviewer of the pull request must know about the behaviours the fix had to keep
    (A9): a RISK advice the machine did not say it checked, a rule said to be tested by a test the
    fix does not have, a rule found not to hold and why, and the independent review's findings.
    Every line from the machine is cleaned (it goes on the pull request).

    Found on 117024 (run 0b1a20f3): the brief warned that ineligible railcards must stay
    disabled; Claude Code called that "another defect", and its always-true condition broke it.
    """
    if result.status != "fixed":
        return []
    lines: list[str] = []
    named = {test_id for test in result.tests for test_id in test.test_ids}
    checked = {rule.source.strip().upper() for rule in result.rules}
    for advice_id, statement in risk_advice:
        if advice_id and advice_id.strip().upper() not in checked:
            lines.append(
                f"Not checked: the brief's risk {advice_id} ({clean(statement) or 'withheld'}) "
                "was not said to still hold after the fix."
            )
    for rule in result.rules:
        text = clean(rule.rule) or "a rule (its text was withheld)"
        if rule.holds == "confirmed" and (not rule.test_id or rule.test_id not in named):
            lines.append(
                f"Not proven: {text} was said to still hold, but no test of the fix checks it."
            )
        elif rule.holds == "not_confirmed":
            lines.append(
                f"Not taken as a rule: {text} ({clean(rule.reason) or 'no reason given'})."
            )
    if result.review is not None and result.review.verdict == "concerns":
        lines.extend(
            f"Independent review: {clean(finding) or 'a finding (its text was withheld)'}"
            for finding in result.review.findings
            if finding.strip()
        )
    return lines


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


def wait_for_result(
    channel: BucketChannel,
    name: str,
    seconds: float,
    poll_seconds: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes | None:
    """The result object once it exists, or None when ``seconds`` pass without one. A failed
    read is retried at the next poll: a passing storage fault never ends the wait. Found in
    review: only RuntimeError was caught, so a dropped connection ended the whole run."""
    deadline = clock() + seconds
    while True:
        try:
            found = channel.get(name)
        except Exception:  # network, credentials or storage: all retried at the next poll
            found = None
        if found is not None:
            return found
        if clock() + poll_seconds > deadline:
            return None
        sleep(poll_seconds)


def run_names(tests: Sequence[LocalTest]) -> list[str]:
    """Every test id of the fix's tests, in order."""
    return [test_id for test in tests for test_id in test.test_ids]
