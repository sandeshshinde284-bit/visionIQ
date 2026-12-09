"""DEF-01 to DEF-06: reproduce the defect, propose a bounded fix and prove it.

    pinned workspace -> reproduction test (model) -> RED on the baseline, for the predicted reason
    -> patch (model) -> policy check -> commit on a branch -> the SAME test GREEN on the candidate
    -> past regression tests -> touched suite -> paired performance runs -> gates and draft PR

Code decides every step: which commands run, where a file may go, whether a failure is the
defect's failure, whether a patch may be applied and what the runs add up to. A model only writes
the test and the patch. Every way of falling short has its own state and reason code, and a run
that used up its budget is FAIL or INCONCLUSIVE, never green:

* BLOCKED   - the defect was not reproduced, so nothing was fixed. An engineer is needed.
* PARTIAL   - reproduced, but there is no verified fix (failed, inconclusive or stopped for review).
* PUBLISHED - red on the baseline, green on the candidate, no known regression. It is still only
              a draft PR: native CI and an engineer's approval are separate gates.

Nothing here pushes, approves or merges.
"""

from __future__ import annotations

import contextlib
import difflib
import json
import math
import posixpath
import re
import shutil
import textwrap
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import structlog

from app import progress
from app.brief.history import TicketText
from app.defect import gates as gate_rules
from app.defect import guardrails, report
from app.defect import regression as regression_rules
from app.defect.cloud_runner import SANDBOX_FAILED, SANDBOX_UNAVAILABLE
from app.defect.complexity import Complexity, assess, review_tier, tier_for_attempt
from app.defect.generate import (
    PATCH_EDIT_INVALID,
    REPRODUCTION_UNAVAILABLE,
    TEST_INVALID,
    Declined,
    PatchProposal,
    TestProposal,
    add_to_existing,
    clean,
    context_for,
    propose_patch,
    propose_test,
    select,
)
from app.defect.local_fix import (
    BACKUP_RESERVE_SECONDS,
    HEARTBEAT_PREFIX,
    MACHINE_SILENT_MINUTES,
    MACHINE_STEPS,
    PROGRESS_PREFIX,
    QUALITY_POLICY,
    RESULT_PREFIX,
    RISK_WARNING,
    TASK_PREFIX,
    VERDICT_RESERVE_SECONDS,
    BucketChannel,
    LocalFixResult,
    LocalRun,
    brief_knowledge,
    broken_rules,
    build_task,
    machine_steps,
    parse_result,
    pull_request_url,
    quality_check,
    review_clean,
    wait_for_result,
    work_item_url,
)
from app.defect.performance import compare, measure_pairs
from app.defect.policy import DefectPolicy, RepositoryPolicy, RunnerPolicy, matches, render
from app.defect.results import (
    Case,
    CheckVerdict,
    Observation,
    classify,
    find_cases,
    parse_report,
    run_with_policy,
)
from app.defect.results import signature as case_signature
from app.defect.runner import LAUNCH_FAILED, Runner, RunResult, build_runner, store_log
from app.defect.schema import (
    Attempt,
    CheckEvidence,
    Execution,
    ExecutionManifest,
    ExpectedFailure,
    FileChange,
    FixRequest,
    FixResult,
    FixState,
    GeneratedTest,
    Generation,
    Outcome,
    Patch,
    Performance,
    Regression,
    RegressionTest,
    Reproducibility,
    Reproduction,
    RunnerInfo,
    Timings,
    Verdict,
)
from app.defect.sources import FixSources, HistoricalFix
from app.defect.workspace import (
    OUTPUT_DIR,
    Tree,
    Workspace,
    WorkspaceError,
    is_safe_path,
    prepare,
    sha256_text,
)
from app.knowledge.redaction import redact
from app.knowledge.retrieval import extract_signals
from app.llm.gateway import Budget, RunLedger
from app.llm.gateway import ModelGateway as Gateway
from app.llm.injection import scan
from app.llm.routing import ROUTING_REVISION
from app.llm.types import CodeFile, DataClassification, ModelResult, TaskKind

# Reason codes (analysis.completed carries them).
# Files that use a chosen file by name (see FixPipeline._referrers). A name shorter than this, or a
# common one, says nothing about the defect; nor does a name used by more files than MAX_REFERRERS.
MIN_REFERENCE_NAME = 5
# How much of an error's message a log line carries.
_ERROR_MESSAGE_LIMIT = 200
# An assertion failure (AssertionError, Assert.Equal() Failure, NUnit AssertionException...): a
# result about the code, as opposed to a crash, an import error or a broken setup.
_ASSERTION_FAILURE = re.compile(r"(?i)assert")
MAX_REFERRERS = 12
# Source files a model may ask for (per attempt) when it cannot write the test from the code
# shown, and how many paths of files that are not shown it is given to ask from.
MAX_REQUESTED_FILES = 4
MAX_LISTED_FILES = 400
# Plain search of the repository for the ticket's own words (see ``search_ticket``). A word found
# in more files than MAX_TERM_FILES says nothing about where the defect is. A file counts only
# when it holds a sentence the ticket quotes or a label it names; its words then rank the files.
MAX_SEARCHED_FILES = 3
MAX_SEARCH_TERMS = 30
MAX_SEARCH_PHRASES = 5
MAX_TERM_FILES = 60
MIN_TERM_CHARS = 4
MIN_PHRASE_CHARS = 16
PHRASE_WEIGHT = 3.0
# Text a ticket quotes: what the user saw on the screen, or an error message. Straight double
# quotes and curly quotes; an apostrophe is too common in prose to mark a quotation.
_QUOTED = re.compile('["\u201c\u2018]([^"\u201c\u201d\u2018\u2019\\n]{8,200})["\u201d\u2019]')
# A name written in capitals inside a sentence, three to five words: usually the label of a button
# or a screen ("Click the View Travel Zone button").
_LABEL = re.compile(r"\b[A-Z][A-Za-z0-9]*(?: [A-Z][A-Za-z0-9]*){2,4}\b")
LABEL_WEIGHT = 2.0
# Words of a ticket's form, not of the defect.
_TICKET_WORDS = frozenset(
    {"actual", "area", "changed", "context", "copied", "description", "evidence", "expected"}
    | {"repro", "reproduce", "result", "should", "state", "steps", "task"}
)
GENERIC_NAMES = frozenset(
    {"index", "main", "utils", "helpers", "common", "types", "constants", "config", "program"}
)

REPOSITORY_NOT_CONFIGURED = "repository_not_configured"
RUNNER_NOT_ALLOWED = "runner_not_allowed"
TICKET_NOT_READABLE = "ticket_not_readable"
SCOPE_NOT_RESOLVED = "scope_not_resolved"
_DOCUMENT_SUFFIXES = frozenset({".md", ".txt", ".rst", ".adoc"})
NEEDS_ENGINEER_REVIEW = "fix_needs_engineer_review"
BUDGET_EXHAUSTED = "fix_budget_exhausted"
CANDIDATE_TEST_FAILED = "candidate_test_failed"
CANDIDATE_TEST_INCONCLUSIVE = "candidate_test_inconclusive"
REGRESSION_FAILED = "regression_failed"
REGRESSION_INCONCLUSIVE = "regression_inconclusive"
SUITE_FAILED = "suite_failed"
REPRODUCTION_NOT_RED = "reproduction_not_red"
SUITE_INCONCLUSIVE = "suite_inconclusive"
# The new test asserts an internal step, not the result the ticket reports.
REPRODUCTION_INDIRECT = "reproduction_indirect"
# Phase 2: the tests ran on the VisionIQ fix machine and VisionIQ did not re-run them.
LOCAL_PROOF_UNCHECKED = "local_proof_unchecked"
# Phase 2 with no cloud fixer as backup: no VisionIQ fix machine produced a usable fix.
LOCAL_FIX_UNAVAILABLE = "local_fix_unavailable"
# A machine's fix that VisionIQ could not use: a rule or its own checks refused it.
LOCAL_FIX_REFUSED = "local_fix_refused"
# A machine produced a fix and the fix-quality gate held it for an engineer.
LOCAL_FIX_HELD = "local_fix_held"
_NO_BACKUP = "only the VisionIQ fix machine fixes tickets here, the cloud fixer is off"
# A way to reach the reported fault that the new test does not go through.
REPRODUCTION_PARTIAL = "reproduction_partial"
# An existing test fails with the fix and is stated to expect the reported defect.
EXISTING_TEST_CONTRADICTS = "existing_test_contradicts_ticket"
EXISTING_TEST_UPDATED = "existing_test_updated"
PERFORMANCE_REGRESSION = "performance_regression"
PERFORMANCE_INCONCLUSIVE = "performance_inconclusive"

_REPRODUCIBILITY: dict[str, Reproducibility] = {
    "FAIL_TARGET_SIGNATURE": "REPRODUCED",
    "PASS": "NOT_REPRODUCED",
    "FAIL_DIFFERENT_SIGNATURE": "INCONCLUSIVE",
    "FLAKY": "FLAKY",
    "ENVIRONMENT_ERROR": "ENVIRONMENT_ERROR",
    "NOT_RUN": "ENVIRONMENT_ERROR",
    "TIMEOUT": "INCONCLUSIVE",
}
_REPRODUCTION_REASON = {
    "PASS": "reproduction_not_red",
    "FAIL_DIFFERENT_SIGNATURE": "reproduction_different_failure",
    "FLAKY": "reproduction_flaky",
    "ENVIRONMENT_ERROR": "reproduction_environment_error",
    "NOT_RUN": "reproduction_test_not_run",
    "TIMEOUT": "reproduction_timeout",
}
_WORKSPACE_TEXT = {
    "baseline_not_pinned": "The baseline is not a full commit SHA, so the run could not be pinned.",
    "baseline_not_found": "The baseline commit is not in the repository.",
    "repository_unavailable": "The repository could not be cloned.",
    "git_not_installed": "Git is not installed where the fix pipeline runs.",
    "repository_access_denied": (
        "Access to the repository was denied: check that ADO_READ_PAT is set, has scope "
        "Code: Read and has not expired, and that the repository belongs to the organization "
        "of ADO_ORG_URL (the token is sent nowhere else)."
    ),
    "repository_not_found": (
        "The repository was not found: check its address in the fix policy, and that the read "
        "token may see it."
    ),
    "repository_unreachable": "The repository's server could not be reached.",
    "repository_redirected": (
        "The repository's address redirects elsewhere; redirects are refused when a token is "
        "sent. Use the final address in the fix policy."
    ),
    "repository_timeout": "Cloning the repository took too long.",
}
_FAILED: tuple[Outcome, ...] = ("FAIL_TARGET_SIGNATURE", "FAIL_DIFFERENT_SIGNATURE")
# The test room could not run at all: no test would fare differently.
_ROOM_ERRORS = frozenset({LAUNCH_FAILED, SANDBOX_UNAVAILABLE, SANDBOX_FAILED})

MAX_LIMITATIONS = 12
# Of those, at most this many reasons for a held fix, so the line saying it was held always shows.
_MAX_HOLD_LINES = 8
MAX_DIFF_CHARS = 60_000
MAX_LISTED_TESTS = 20
TOOLCHAIN_TIMEOUT_SECONDS = 60.0
# Less time than this left in the run's budget: an execution is not started any more.
MIN_EXECUTION_SECONDS = 1.0


@dataclass(frozen=True)
class FixSettings:
    """Where a run works and what it may spend. The time budget covers the runner too."""

    work_dir: Path
    artifact_dir: Path
    classification: DataClassification = DataClassification.INTERNAL
    max_calls: int = 6
    max_tokens: int = 1_500_000
    max_seconds: float = 1800.0
    keep_workspace: bool = False
    bot_name: str = "VisionIQ Bot"
    bot_email: str = "visioniq-bot@users.noreply.invalid"
    # Prefix of a log's address in the result, e.g. "gs://bucket/fix-runs/". Empty: relative.
    artifact_base_uri: str = ""
    production: bool = False
    # Read-only token for cloning a private repository, and the hosts it may be sent to.
    repo_access_token: str | None = None
    repo_organization_url: str | None = None
    # A local mirror per repository, so only new commits are downloaded. None: clone every time.
    repo_cache_dir: Path | None = None
    # "full": clone the repository. "commit": download only the pinned commit (falls back to a
    # clone when the server does not hand out single commits).
    repo_fetch: str = "full"
    # "fixed": the code tasks follow the routing table. "by_complexity": see app/defect/complexity.
    model_selection: str = "fixed"
    # Phase 2 (app/defect/local_fix.py): "local" hands the tests and the fix to Claude Code on a
    # VisionIQ fix machine; "cloud" writes them here. The bucket holds the tasks and results.
    fix_mode: str = "cloud"
    # False: no cloud fixer after the machine (DEFECT_LOCAL_BACKUP); the run ends BLOCKED instead.
    local_backup: bool = True
    fix_task_bucket: str | None = None
    local_wait_seconds: float = 2400.0
    local_poll_seconds: float = 10.0
    # The Claude Code model a fix task asks for, by complexity tier, and its turn budget; the
    # values come from the configuration (DEFECT_LOCAL_MODEL_*, DEFECT_LOCAL_MAX_TURNS).
    local_models: dict[str, str] = field(default_factory=dict)
    local_max_turns: int = 120
    # The second-pass review's model by tier (DEFECT_LOCAL_REVIEW_MODEL_*); none: the fixer's.
    local_review_models: dict[str, str] = field(default_factory=dict)
    # The machine's limits (DEFECT_LOCAL_REFEREE_RESERVE_MINUTES, _MAX_REVISIONS,
    # _REVIEW_MAX_TURNS, _BASELINE_REUSE_HOURS).
    # None: 25 minutes for the tests near the change, 45 for the full suite.
    local_referee_reserve_minutes: int | None = None
    local_max_revisions: int = 1
    # DEFECT_LOCAL_MAX_CORRECTIONS.
    local_max_corrections: int = 1
    local_review_max_turns: int | None = None
    local_baseline_reuse_hours: int = 168
    # DEFECT_LOCAL_CHECKS: "label" or "stop" (see app/config.py).
    local_checks: str = "label"
    # DEFECT_LOCAL_TEST_SCOPE: "affected" or "full" (see app/config.py).
    local_test_scope: str = "direct"

    @staticmethod
    def local_runner_refused(app: Any) -> bool:
        """Whether the local runner (generated code run with no isolation) is refused.

        It is allowed only on the VisionIQ fix machine that asked for it: never when APP_ENV is
        production, and not unless DEFECT_ALLOW_LOCAL_RUNNER is true.
        """
        return app.app_env == "production" or not app.defect_allow_local_runner

    @classmethod
    def from_app(
        cls,
        app: Any,
        work_dir: Path,
        artifact_dir: Path | None = None,
        *,
        production: bool | None = None,
        keep_workspace: bool | None = None,
    ) -> FixSettings:
        """The fix settings of the service configuration (``app.config.Settings``).

        The background worker and the command line both build their settings here, so a new
        setting, and the decision whether the local runner is refused, cannot reach one and be
        missed by the other. ``production`` overrides that decision only in tests.
        """
        if production is None:
            production = cls.local_runner_refused(app)
        token = app.ado_read_pat
        return cls(
            work_dir=work_dir / "work",
            artifact_dir=artifact_dir or app.defect_artifact_dir or work_dir / "artifacts",
            classification=DataClassification(app.llm_data_classification),
            max_calls=app.defect_max_calls_per_run,
            max_tokens=app.defect_max_tokens_per_run,
            max_seconds=app.defect_max_seconds_per_run,
            keep_workspace=(
                app.defect_keep_workspaces if keep_workspace is None else keep_workspace
            ),
            bot_name=app.defect_bot_name,
            bot_email=app.defect_bot_email,
            artifact_base_uri=app.defect_artifact_base_uri,
            production=production,
            repo_access_token=token.get_secret_value() if token else None,
            repo_organization_url=app.ado_org_url,
            repo_cache_dir=app.defect_repo_cache_dir,
            repo_fetch=app.defect_repo_fetch,
            model_selection=app.defect_model_selection,
            fix_mode=app.defect_fix_mode,
            local_backup=app.defect_local_backup,
            # Its own bucket, never the evidence bucket (found in review: the VisionIQ fix machine
            # would then need access to all evidence). None: laptop fixing stays off.
            fix_task_bucket=app.defect_fix_task_bucket,
            local_wait_seconds=app.defect_local_wait_seconds,
            local_poll_seconds=app.defect_local_poll_seconds,
            local_models={
                "simple": app.defect_local_model_simple,
                "standard": app.defect_local_model_standard,
                "complex": app.defect_local_model_complex,
            },
            local_max_turns=app.defect_local_max_turns,
            local_review_models={
                "simple": app.defect_local_review_model_simple,
                "standard": app.defect_local_review_model_standard,
                "complex": app.defect_local_review_model_complex,
            },
            local_referee_reserve_minutes=app.defect_local_referee_reserve_minutes,
            local_max_revisions=app.defect_local_max_revisions,
            local_max_corrections=app.defect_local_max_corrections,
            local_review_max_turns=app.defect_local_review_max_turns,
            local_baseline_reuse_hours=app.defect_local_baseline_reuse_hours,
            local_checks=app.defect_local_checks,
            local_test_scope=app.defect_local_test_scope,
        )


class _MachineRunner:
    """The VisionIQ fix machine as the manifests describe it (phase 2). It never runs anything
    here: its referee runs come back recorded in the result."""

    def __init__(self, result: LocalFixResult) -> None:
        self._result = result

    def describe(self) -> RunnerInfo:
        machine = self._result.machine
        return RunnerInfo(
            kind="local", os=machine.os, architecture=machine.architecture, network="unrestricted"
        )

    def environment_names(self) -> list[str]:
        return []

    def run(self, *_: object, **__: object) -> RunResult:
        raise WorkspaceError("machine_runner_runs_nothing")


@dataclass(frozen=True)
class FixOutcome:
    result: FixResult
    ledger: RunLedger


# Local imports of JavaScript, TypeScript and Vue files: `import x from "./a"`, `import "./a"`,
# `require("./a")`, `import("./a")`. Only relative paths and the "@/" source alias are local; any
# other specifier is a package and is never followed.
SCRIPT_SUFFIXES = regression_rules.SCRIPT_SUFFIXES  # one definition of what is JS / TS / Vue
_IMPORT_SPEC = re.compile(
    r"""(?:\bimport\s+(?:type\s+)?(?:[\w*{}\s,$]+?\s+from\s+)?|\brequire\s*\(\s*|\bimport\s*\(\s*)"""
    r"""["']([^"'\n]+)["']"""
)
_IMPORT_NAMES = re.compile(r"""\bimport\s+(?:type\s+)?([\w*{}\s,$]+?)\s+from\s+["'](\.{1,2}/|@/)""")
MAX_TEST_DATA = 2
# Existing tests of the code shown, given to the fix step read only (A), and tests a candidate
# broke, given to the next attempt (C).
MAX_EXISTING_TESTS = 3
# A model's suggestions: files to read beside the rules' choice (from at most MAX_FILE_CHOICES
# listed source files), and which candidate tests relate to a change.
MAX_SUGGESTED_FILES = 4
MAX_FILE_CHOICES = 300
MAX_TEST_NAMES = 8
HOME_TEST_FILE = "existing_tests_of_the_file_the_new_test_was_added_to"
USER_TEST = "test_of_code_that_uses_the_change"
# Test names inside a test file, for a model choosing related tests: it('...') / test('...'),
# def test_x, and [Fact] / [Test] / @Test methods.
_TEST_NAMES = re.compile(
    r"""\b(?:it|test)\s*\(\s*["'`]([^"'`\n]{3,120})"""
    r"""|\bdef\s+(test_\w+)"""
    r"""|(?:\[(?:Fact|Theory|Test|TestMethod)[^\]]*\]|@Test)\s*(?:public\s+)?(?:async\s+)?"""
    r"""(?:Task|void)\s+(\w+)"""
)
MAX_IMPORTED_NAMES = 12


def local_imports(path: str, content: str, files: Collection[str]) -> list[str]:
    """The repository files a JavaScript, TypeScript or Vue file imports, in import order."""
    if not path.endswith(SCRIPT_SUFFIXES):
        return []
    folder = posixpath.dirname(path)
    found: list[str] = []
    for spec in _IMPORT_SPEC.findall(content):
        if spec.startswith(("./", "../")):
            base = posixpath.normpath(posixpath.join(folder, spec))
        elif spec.startswith("@/"):
            # "@/" is the src folder of the nearest package (the folder holding package.json).
            package = folder
            while package and f"{package}/package.json" not in files:
                package = posixpath.dirname(package)
            base = posixpath.join(posixpath.join(package, "src") if package else "src", spec[2:])
        else:
            continue
        candidates = [base]
        candidates += [base + suffix for suffix in SCRIPT_SUFFIXES]
        candidates += [f"{base}/index{suffix}" for suffix in SCRIPT_SUFFIXES]
        hit = next((c for c in candidates if c in files), None)
        if hit and hit != path and hit not in found:
            found.append(hit)
    return found


def imported_names(content: str) -> list[str]:
    """Names a file imports from local modules (``import { a, b as c } from "./x"`` -> a, b)."""
    names: list[str] = []
    for clause, _ in _IMPORT_NAMES.findall(content):
        for part in re.split(r"[{},]", clause):
            name = part.strip().split(" as ", 1)[0].strip().removeprefix("type ").strip()
            valid = re.fullmatch(r"[A-Za-z_$][\w$]*", name) is not None
            if valid and name not in names:
                names.append(name)
    return names


def test_file_too_large(old: str | None, new: str, limit: int) -> bool:
    """A new test file over the limit; an existing one that grows by more than the limit or ends
    over the limit for source files (four times it)."""
    size = len(new.encode("utf-8"))
    if old is None:
        return size > limit
    return size - len(old.encode("utf-8")) > limit or size > limit * 4


def _kind(path: str) -> str:
    """What a file is written in, for choosing example tests of the same kind."""
    return regression_rules.kind(path)


def resolve_paths(
    wanted: Sequence[str], eligible: Sequence[str], limit: int, by_stem: bool = False
) -> list[str]:
    """The permitted files that ``wanted`` names, in order, at most ``limit``.

    A full path, then a path ending, then a file name. With ``by_stem`` a name without an
    extension also matches a file by its name before the first dot ("ModalManager" for
    ModalManager.vue): how a model names a component it has only seen used. A match on the name
    alone can be another file, so it only counts when exactly one permitted file has that name.
    """
    by_lower = {path.lower(): path for path in eligible}
    chosen: list[str] = []
    for raw in wanted:
        if len(chosen) >= limit:
            break
        target = raw.replace("\\", "/").lstrip("/").lower()
        if not target or not is_safe_path(target):
            continue
        if target in by_lower:
            hits = [by_lower[target]]
        else:
            hits = [path for path in eligible if path.lower().endswith("/" + target)]
            name = target.rsplit("/", 1)[-1]
            if not hits:
                hits = [path for path in eligible if path.lower().rsplit("/", 1)[-1] == name]
            if not hits and by_stem and "." not in name:
                hits = [
                    path
                    for path in eligible
                    if path.lower().rsplit("/", 1)[-1].split(".", 1)[0] == name
                ]
        if len(hits) == 1 and hits[0] not in chosen:
            chosen.append(hits[0])
    return chosen


def search_ticket(
    text: str, search: Callable[[str], Sequence[str]], allowed: Collection[str]
) -> list[tuple[str, float, int, int]]:
    """Source files that hold the ticket's own words: (path, score, phrases, words), best first.

    No model and no index: a plain text search of the pinned tree, so it also works when the
    brief has no prediction or its search was down. Seen live: the brief predicted two files of
    a loosely related past fix, while the sentence the ticket quoted from the screen was in the
    repository word for word.

    A file is found by a sentence the ticket quotes or a label it names in capitals ("the View
    Travel Zone button"); a ticket with neither gets nothing here, since single words would be
    a guess. Among the files found, a word counts by how rare it is (a word in 5 files
    says more than one in 50) and not at all above MAX_TERM_FILES. Only ``allowed`` files count.
    """
    total = max(len(allowed), 1)
    score: dict[str, float] = {}
    phrases: dict[str, int] = {}
    words: dict[str, int] = {}

    def count(term: str, weight: float, tally: dict[str, int]) -> None:
        hits = [path for path in dict.fromkeys(search(term)) if path in allowed]
        if not hits or len(hits) > MAX_TERM_FILES:
            return
        for path in hits:
            score[path] = score.get(path, 0.0) + weight * math.log(1 + total / len(hits))
            tally[path] = tally.get(path, 0) + 1

    quoted = (" ".join(m.group(1).split()).strip(" .,;:!?") for m in _QUOTED.finditer(text))
    for phrase in list(dict.fromkeys(q for q in quoted if len(q) >= MIN_PHRASE_CHARS))[
        :MAX_SEARCH_PHRASES
    ]:
        count(phrase, PHRASE_WEIGHT, phrases)
    labels = dict.fromkeys(m.group(0) for m in _LABEL.finditer(text))
    for label in list(labels)[:MAX_SEARCH_PHRASES]:
        count(label, LABEL_WEIGHT, phrases)
    terms = [
        term
        for term in extract_signals(text).terms
        if len(term) >= MIN_TERM_CHARS and term not in _TICKET_WORDS and term not in GENERIC_NAMES
    ]
    # The longest words first when there are too many: they are the most specific.
    for term in sorted(terms, key=lambda term: (-len(term), term))[:MAX_SEARCH_TERMS]:
        count(term, 1.0, words)
    found = [
        (path, round(value, 2), phrases.get(path, 0), words.get(path, 0))
        for path, value in score.items()
        # Words alone never choose a file: seen live, they pointed at unrelated services that
        # happened to share a few of the ticket's words. They only order the files that hold
        # text the ticket quotes or a label it names.
        if phrases.get(path, 0)
    ]
    return sorted(found, key=lambda item: (-item[1], item[0]))


def order_imports(paths: Sequence[str]) -> list[str]:
    """Imported files, what a test must set up or mock first (stores, composables, services,
    helpers), then child components, which a component test usually stubs. Seen live, child
    components took the room and the screen's own composable, whose missing service crashed the
    test, was left out."""
    return [
        *(p for p in paths if not p.endswith(".vue")),
        *(p for p in paths if p.endswith(".vue")),
    ]


def order_tests(code: Sequence[str], tests: Sequence[str]) -> list[str]:
    """Existing tests, the most useful first. ``code`` is ordered from the defect outwards (the
    files in scope, the files that use them, then what they import), and a test of a file earlier
    in it comes first: seen live, ties broken by path put a calendar's test before the screen's
    own. Then the same kind as the code shown (a .spec.ts for a Vue component, a .cs for C#),
    nearest folder first; another kind comes last, its conventions would mislead the model."""
    position: dict[str, int] = {}
    for index, path in enumerate(code):
        position.setdefault(regression_rules.stem(path), index)
    kinds = {_kind(path) for path in code}

    def rank(test: str) -> tuple[int, int, int, str]:
        near = max((_shared_folders(test, path) for path in code), default=0)
        return (
            position.get(regression_rules.stem(test), len(code)),
            0 if _kind(test) in kinds else 1,
            -near,
            test,
        )

    return sorted(tests, key=rank)


def _shared_folders(first: str, second: str) -> int:
    """How many leading folders two repository paths have in common."""
    count = 0
    for a, b in zip(first.split("/")[:-1], second.split("/")[:-1], strict=False):
        if a != b:
            break
        count += 1
    return count


def _case_owner(case: Case, paths: Sequence[str]) -> str | None:
    """The one test file of ``paths`` a reported case comes from, or None when the report does
    not say clearly: a file path (vitest, Jest), a dotted module (pytest) or a class named like
    the file (xUnit, NUnit, JUnit). Never a guess between two files."""
    hints = [hint.replace("\\", "/").strip("/") for hint in (case.source, case.classname) if hint]
    owners: set[str] = set()
    for path in paths:
        bare = path.rsplit(".", 1)[0] if "." in PurePosixPath(path).name else path
        for hint in hints:
            dotted = hint.replace(".", "/")
            last = hint.rsplit(".", 1)[-1]
            if (
                hint == path
                or path.endswith("/" + hint)
                or hint.endswith("/" + path)
                or dotted == bare
                or bare.endswith("/" + dotted)
                or (last and last == PurePosixPath(bare).name)
            ):
                owners.add(path)
    return owners.pop() if len(owners) == 1 else None


def _case_name(case: Case) -> str:
    """A test as a reviewer finds it: its file or class, then its name."""
    where = case.source or case.classname
    return f"{where} > {case.name}" if where else case.name


def _subject(text: str, limit: int = 72) -> str:
    """A commit subject on one line, cut at a word, never mid-word."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 3].rsplit(" ", 1)[0].rstrip(",;:.-")
    return cut + "..."


NO_TARGET_BRANCH = "No pull request was drafted: the run has no target branch."


def resolve_target_branch(request: FixRequest) -> str | None:
    """The branch saved at pickup. Older requests have none: no draft, never a guess."""
    if not request.target_branch:
        _log().warning("target_branch_unknown")
    return request.target_branch or None


def _log() -> structlog.stdlib.BoundLogger:
    """The logger of the current run. Events carry ids, codes, counts and paths only: never
    ticket text, source code, model output or test output."""
    return structlog.get_logger()


def _unique(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _proposal_diff(
    changes: Sequence[guardrails.ProposedChange],
    paths: Collection[str],
    read_baseline: Callable[[str], str | None],
) -> str:
    """A unified diff of a proposal that was not committed (rejected or stopped for review)."""
    lines: list[str] = []
    for change in changes:
        if change.path not in paths:
            continue
        old = read_baseline(change.path)
        lines += difflib.unified_diff(
            (old or "").splitlines(),
            change.content.splitlines(),
            f"a/{change.path}" if old is not None else "/dev/null",
            f"b/{change.path}",
            lineterm="",
        )
    return "\n".join(lines)


class _FixRun:
    """One run and everything it recorded. ``execute`` never raises for a failed fix, only for
    infrastructure failures (database, disk), which the worker retries."""

    def __init__(
        self,
        request: FixRequest,
        sources: FixSources,
        gateway: Gateway,
        policy: DefectPolicy | None,
        settings: FixSettings,
        runner_for: Callable[[RunnerPolicy], Runner],
        clock: Callable[[], float],
        channel: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.request = request
        self.sources = sources
        self.gateway = gateway
        self.policy = policy
        self.settings = settings
        self.runner_for = runner_for
        self.clock = clock
        # Phase 2: where fix tasks and results are exchanged with the VisionIQ fix machine.
        self.channel = channel
        self.sleep = sleep
        self.started = clock()
        self.ledger = RunLedger(
            request.run_id,
            settings.classification,
            Budget(settings.max_calls, settings.max_tokens, settings.max_seconds),
        )
        self.artifacts = settings.artifact_dir / str(request.run_id)
        self.repo: RepositoryPolicy | None = None
        self.workspace: Workspace | None = None
        self.runner: Runner | None = None
        self.title = request.ticket.title
        self.reasons: list[str] = []
        self.limitations: list[str] = []
        self.attempts: list[Attempt] = []
        self.executions: list[Execution] = []
        self.manifests: list[ExecutionManifest] = []
        self.generation: dict[str, str | None] = {}
        self.reproduction = Reproduction(reproducibility="INCONCLUSIVE", detail="Not attempted.")
        self.reproduction_ms = self.fix_ms = 0
        # Learning from outcomes (app/defect/outcomes.py): read once the scope is known.
        self.lessons: tuple[str, ...] = ()
        self._toolchain: dict[str, str] | None = None
        # The export the last execution ran in (see _run).
        self._stage: str | None = None
        # Model selection by complexity: rated once, when the scope is known, and kept for the
        # whole run. It is NOT part of a candidate: clearing a candidate between fix attempts
        # must not lose it, or a retry would not move one tier up.
        self.complexity: Complexity | None = None
        # The files expected to change (ticket, brief, history), without the related files shown
        # beside them: complexity and restricted areas are judged on these.
        self.scope_files: list[str] = []
        self.change_files: list[str] = []
        self.risk_band: str | None = None
        # Source files added because a model asked for them (see _add_requested).
        self.requested_files: set[str] = set()
        # The accepted reproduction test asserts an internal step, not the reported result.
        self.indirect_test = False
        # The tests and the fix came from the VisionIQ fix machine, proven only by what it reported.
        self.local_proof = False
        # (path, the machine's reason, existing lines changed or removed, lines inserted between
        # existing lines) of a test file whose existing tests the machine changed.
        self.changed_test_files: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = []
        self.uncovered_scenarios: tuple[str, ...] = ()
        # (advice id, statement) of the brief's RISK advice sent in the fix task: the behaviours the
        # machine must say it checked still hold.
        self._task_risk_advice: list[tuple[str, str]] = []
        # Whether the fix-quality gate held the machine's fix: the run then ends, backup or not.
        self._local_held = False
        self._local_refused = False
        self._gave_up = False
        # What the pull request must say about those behaviours and the second-pass review.
        self.rule_notes: tuple[str, ...] = ()
        self._scope_ms = 0  # how long reading the brief's predicted files took (start-up, L5)
        # The whole suite on the original code, (its run, its cases): run once per run, not per
        # attempt, since the original code does not change between attempts.
        self._baseline_suite: tuple[str, list[Case]] | None = None
        # Per step (reproduction test, fix): why the planned model did not write the answer that
        # was used, when a fallback model wrote it instead; None when the planned model did.
        self.fallback_answers: dict[str, str | None] = {}
        self._clear_candidate()

    def _clear_candidate(self) -> None:
        """A result describes one proposal: the last. Earlier ones stay in ``attempts``."""
        self.patch: Patch | None = None
        self.candidate_sha: str | None = None
        self.candidate_test: CheckEvidence | None = None
        # (path, the model's reason, failure) of existing tests that contradict the ticket.
        self.contradicted: list[tuple[str, str, str]] = []
        # (path, the model's reason, runs red before the fix, runs green with it) of existing
        # tests updated to the behaviour the ticket asks for.
        self.test_updates: list[tuple[str, str, list[str], list[str]]] = []
        # The related tests on the original code, run once and reused by every attempt: per set
        # of test files run together (the run's id and its cases), and per single test file.
        self._baseline_batches: dict[tuple[str, ...], tuple[str, list[Case]] | None] = {}
        self._baseline_files: dict[str, Observation] = {}
        self.suite: CheckEvidence | None = None
        self.regression = Regression(
            status="NOT_RUN", historical_found=False, detail="No candidate reached this step."
        )
        self.performance = Performance(
            status="NOT_MEASURED", detail="No candidate reached this step."
        )

    def close(self) -> None:
        # A runner may keep something for the whole run (the workspace uploaded once).
        release = getattr(self.runner, "close", None)
        if callable(release):
            with contextlib.suppress(Exception):
                release()
        if self.workspace is not None and not self.settings.keep_workspace:
            self.workspace.cleanup()
            _log().debug("fix_workspace_removed")

    # ---- The run -------------------------------------------------------------------------

    def execute(self) -> FixOutcome:
        request = self.request
        progress.record(
            "fix_started",
            "intelligence",
            ticket_id=request.ticket.id,
            repository_id=request.repository_id,
        )
        _log().info(
            "fix_started",
            project_id=request.ticket.project,
            ticket_id=request.ticket.id,
            ticket_revision=request.ticket.revision,
            repository_id=request.repository_id,
            base_sha=request.base_commit_sha,
            policy_revision=self.policy.revision if self.policy else None,
        )
        repo = self.policy.repository(request.repository_id) if self.policy else None
        if repo is None:
            self.limitations.append(
                "This repository is not in the fix policy, so no code was fetched or run."
            )
            return self._blocked(REPOSITORY_NOT_CONFIGURED)
        self.repo = repo
        ticket = self.sources.load_ticket(request.ticket.project, request.ticket.id)
        if ticket is None:
            self.limitations.append(
                "The ticket is not in the knowledge base under this project's access scope."
            )
            return self._blocked(TICKET_NOT_READABLE)
        self.title = ticket.title
        # A retried run starts its evidence again; manifests are written once and never edited.
        shutil.rmtree(self.artifacts, ignore_errors=True)
        if scan("ticket", f"{ticket.title}\n{ticket.text}"):
            self.limitations.append(
                "The ticket contains instructions addressed to an AI assistant. "
                "They were treated as data and not followed."
            )
        try:
            self.runner = self.runner_for(repo.runner)
        except ValueError:
            self.limitations.append("The configured runner is not allowed in this environment.")
            return self._blocked(RUNNER_NOT_ALLOWED)
        fetching = self.clock()
        try:
            self.workspace = prepare(
                repo.source,
                request.base_commit_sha,
                self.settings.work_dir / str(request.run_id),
                self.settings.bot_name,
                self.settings.bot_email,
                self.settings.repo_access_token,
                self.settings.repo_organization_url,
                self.settings.repo_cache_dir,
                self.settings.repo_fetch,
            )
        except WorkspaceError as error:
            self.limitations.append(
                _WORKSPACE_TEXT.get(error.code, "The workspace could not be prepared.")
            )
            return self._blocked(error.code)
        # Seen in review: about 3 minutes at the start of every run that nothing measured.
        _log().info(
            "fix_workspace_prepared",
            prepare_ms=int((self.clock() - fetching) * 1000),
            fetch=self.settings.repo_fetch,
            cached=self.settings.repo_cache_dir is not None,
        )
        if self.runner.describe().network == "unrestricted":
            self.limitations.append(
                "Commands ran on the local runner, which has no network isolation."
            )
        files = self.workspace.files()
        code = self._context_files(ticket, files)
        self._rate_complexity(code)
        described = self.runner.describe()
        progress.record(
            "workspace_ready",
            "intelligence",
            runner=described.kind,
            baseline_files=len(files),
            context_files=[file.path for file in code],
        )
        _log().info(
            "fix_workspace_ready",
            runner=described.kind,
            runner_image=described.image,
            network=described.network,
            baseline_files=len(files),
            # Paths only: file content and ticket text are never logged.
            context_files=[file.path for file in code],
            truncated_files=sum(1 for file in code if file.truncated),
        )
        if not code and self.settings.fix_mode == "local":
            # Claude Code on the machine searches the repository itself.
            self.limitations.append(
                "VisionIQ predicted no source file for this ticket: Claude Code searched the "
                "repository for the code it describes."
            )
        elif not code:
            self.limitations.append(
                "No source file named by the ticket or its brief was found at the baseline, "
                "so there was nothing to base a test or a fix on."
            )
            return self._blocked(SCOPE_NOT_RESOLVED)

        self.lessons = self._past_outcomes([file.path for file in code])
        if self.settings.fix_mode == "local":
            answered = self._local_fix(ticket, code, files)
            if answered is not None:
                return answered
            # No VisionIQ fix machine answered, or what it sent could not be used: the cloud fixer
            # below is the backup, and the limitations say why. Without the backup, the run ends.
            # A fix held by the fix-quality gate ends the run in both modes (found in review: with
            # the backup on, the cloud fixer, which has no such gate, replaced the held fix).
            if not self.settings.local_backup or self._local_held:
                reason = (
                    LOCAL_FIX_HELD
                    if self._local_held
                    else LOCAL_FIX_REFUSED
                    if self._local_refused
                    else LOCAL_FIX_UNAVAILABLE
                )
                self.reasons.append(reason)
                _log().warning("fix_local_only_ended", reason=reason)
                return self._finish("BLOCKED", "BLOCKED")
        step = self.clock()
        test = self._reproduce(ticket, code, files)
        self.reproduction_ms = int((self.clock() - step) * 1000)
        if test is None:
            return self._finish("BLOCKED", "BLOCKED")
        step = self.clock()
        verdict = self._fix(ticket, code, files, test)
        # Added to the wait for the VisionIQ fix machine, when the cloud fixer ran as its backup.
        self.fix_ms += int((self.clock() - step) * 1000)
        return self._finish("PUBLISHED" if verdict == "VERIFIED" else "PARTIAL", verdict)

    def _heartbeats(self, channel: Any) -> list[tuple[int, dict[str, Any]]]:
        """Every agent's heartbeat: minutes since it was written, and what a recent one says (an
        old one is not read)."""
        now = datetime.now(UTC)
        beats: list[tuple[int, dict[str, Any]]] = []
        for name, seen in channel.list(HEARTBEAT_PREFIX):
            if not name.endswith(".json"):
                continue
            minutes = int((now - seen).total_seconds() // 60)
            beat: Any = {}
            if minutes <= MACHINE_SILENT_MINUTES:
                try:
                    beat = json.loads(channel.get(name) or b"{}")
                except Exception:
                    beat = {}
            beats.append((minutes, beat if isinstance(beat, dict) else {}))
        return beats

    def _machine_state(self, channel: Any) -> tuple[str, int | None]:
        """Whether an agent is listening, across every agent's heartbeat: ("idle", None) when a
        recent one is free, ("busy", None) when every recent one is working, ("silent", minutes
        since the latest checked in) when none is recent, ("never", None), or ("unknown", None)."""
        try:
            beats = self._heartbeats(channel)
        except Exception:
            return "unknown", None
        if not beats:
            return "never", None
        recent = [beat for minutes, beat in beats if minutes <= MACHINE_SILENT_MINUTES]
        if not recent:
            return "silent", min(minutes for minutes, _ in beats)
        # An unreadable heartbeat, or one with another state, says nothing.
        states = {beat.get("state") for beat in recent}
        if "idle" in states:
            return "idle", None
        if "busy" in states:
            return "busy", None
        return "unknown", None

    def _stop_waiting(self, channel: Any, since: float) -> Callable[[], bool]:
        """Ends the wait early once the agents' heartbeat has gone stale for MACHINE_SILENT_MINUTES
        after the task was handed out; checked every few minutes. Not when there is no heartbeat
        at all: an older agent writes none and may still be working on the task."""
        checked = {"at": since}

        def stop() -> bool:
            now = self.clock()
            if now - since < MACHINE_SILENT_MINUTES * 60 or now - checked["at"] < 300:
                return False
            checked["at"] = now
            state, _ = self._machine_state(channel)
            self._gave_up = state == "silent"
            return self._gave_up

        return stop

    def _still_working(self, channel: Any, run_id: str) -> bool:
        """Whether a recent heartbeat says a machine is busy with this very run."""
        try:
            beats = self._heartbeats(channel)
        except Exception:
            return False
        return any(
            minutes <= MACHINE_SILENT_MINUTES
            and beat.get("state") == "busy"
            and beat.get("run_id") == run_id
            for minutes, beat in beats
        )

    def _watch_machine(self, channel: Any, run_id: str) -> Callable[[], None]:
        """Records each new step the VisionIQ fix machine reports, so the run page follows its
        work within one poll instead of only when the result arrives."""
        name = f"{PROGRESS_PREFIX}{run_id}.json"
        # By step and time, not by count: an agent that restarts the task starts a new list.
        shown: set[tuple[str, str | None]] = set()

        def poll() -> None:
            for step in machine_steps(channel.get(name), run_id):
                key = (step["step"], step["at"])
                if key in shown:
                    continue
                shown.add(key)
                progress.record(
                    f"machine_{step['step']}",
                    "developer_machine",
                    MACHINE_STEPS[step["step"]],
                    machine_at=step["at"],
                    **step["facts"],
                )

        return poll

    def _in_base_code(self, fixes: Sequence[HistoricalFix]) -> list[HistoricalFix]:
        """Past fixes in the base commit's history (history is read from every branch). Kept
        when no commit is known or the workspace cannot tell."""
        workspace = self.workspace
        if workspace is None:
            return list(fixes)
        kept: list[HistoricalFix] = []
        for fix in fixes:
            seen = [workspace.contains(commit) for commit in fix.commits]
            if seen and all(found is False for found in seen):
                continue
            kept.append(fix)
        if len(kept) < len(fixes):
            _log().info("fix_past_fixes_not_in_base", left_out=len(fixes) - len(kept))
        return kept

    def _past_outcomes(self, paths: Sequence[str]) -> tuple[str, ...]:
        """What people did with VisionIQ's earlier fixes and advice. A run never fails for it:
        without the record, the fix is simply made without these lessons."""
        ticket = self.request.ticket
        try:
            found = tuple(self.sources.past_outcomes(ticket.project, ticket.id, paths))
        except Exception as error:
            _log().warning("fix_lessons_unavailable", error=type(error).__name__)
            return ()
        _log().info("fix_lessons", count=len(found))
        return found

    def _lesson_facts(self) -> tuple[str, ...]:
        if not self.lessons:
            return ()
        return (
            "What people did with VisionIQ's earlier fixes and advice (their decisions, not proof "
            "of what is right; the tests decide): " + " | ".join(self.lessons),
        )

    def _blocked(self, reason: str) -> FixOutcome:
        self.reasons.append(reason)
        progress.record("fix_not_started", "intelligence", "failed", reason=reason)
        _log().warning("fix_not_started", reason=reason)
        return self._finish("BLOCKED", "BLOCKED")

    # ---- Phase 2: the fix on the VisionIQ fix machine (app/defect/local_fix.py) -------------

    def _local_fix(
        self, ticket: TicketText, code: Sequence[CodeFile], files: Sequence[str]
    ) -> FixOutcome | None:
        """Hand the tests and the fix to Claude Code on the VisionIQ fix machine and judge what
        comes back like any fix: guardrails, the referee's proof, the same verdict and PR.
        None when no machine answered in time or its result could not be used; the cloud fixer
        then runs as the backup."""
        repo, _ = self._ready()
        request = self.request
        bucket = self.settings.fix_task_bucket
        if self.channel is None and not bucket:
            self.limitations.append(f"No bucket is configured for fix tasks, so {self._instead}.")
            _log().warning("fix_task_not_published", reason="no_bucket")
            return None
        if self.settings.classification.level > DataClassification.INTERNAL.level:
            # The task carries the ticket and the brief to the VisionIQ fix machine,
            # where Claude Code sends them to a model outside VisionIQ's gateway (no masking, no
            # classification limit, no cost record). Only data cleared for that leaves.
            self.limitations.append(
                f"The data is classified {self.settings.classification.value}, above what may "
                f"leave VisionIQ for the VisionIQ fix machine, so {self._instead}."
            )
            _log().warning("fix_task_not_published", reason="classification")
            return None
        run_id = str(request.run_id)
        project, item = request.ticket.project, request.ticket.id
        organization = self.settings.repo_organization_url
        scope = list(self.sources.brief_scope(project, item))
        history = self._in_base_code(
            self.sources.historical_fixes(ticket, scope or [file.path for file in code])
        )
        try:
            brief = brief_knowledge(self.sources.brief_document(project, item))
        except Exception as error:  # the task is still useful without the brief's text
            _log().warning("fix_task_brief_unavailable", error_type=type(error).__name__)
            brief = {}
        self._task_risk_advice = [
            (str(advice.get("id") or ""), str(advice.get("statement") or ""))
            for advice in brief.get("advice", [])
            if str(advice.get("kind") or "").upper() == "RISK" and advice.get("id")
        ]
        # The cloud fixer, the backup, keeps enough of the run's time budget to do its work;
        # without it, only checking the machine's result is left.
        reserve = BACKUP_RESERVE_SECONDS if self.settings.local_backup else VERDICT_RESERVE_SECONDS
        wait = min(self.settings.local_wait_seconds, self._seconds_left() - reserve)
        task = build_task(
            run_id=run_id,
            ticket={
                "project": project,
                "id": item,
                "revision": request.ticket.revision,
                "url": work_item_url(organization, project, item),
                "title": ticket.title,
                "text": ticket.text,
                "text_truncated": ticket.truncated,
            },
            repository={"id": repo.repository_id, "source": repo.source},
            base_sha=request.base_commit_sha,
            knowledge={
                "brief_files": scope,
                "brief": brief,
                "chosen_files": [file.path for file in code],
                "risk_band": self.sources.brief_risk_band(project, item),
                "similar_fixes": [
                    {
                        "ticket": fix.ticket_id,
                        "ticket_url": work_item_url(organization, project, fix.ticket_id),
                        "fix": fix.fix_reference,
                        "fix_url": pull_request_url(repo.source, fix.fix_reference),
                        "files": list(fix.paths),
                    }
                    for fix in history[:8]
                ],
                "lessons": list(self.lessons),
            },
            rules={
                "writable_paths": list(repo.writable_paths),
                "new_test_paths": list(repo.new_test_paths),
                "test_file_patterns": list(repo.test_file_patterns),
                "test_data_paths": list(repo.test_data_paths),
                "recipes": {name: list(argv) for name, argv in sorted(repo.recipes.items())},
                "cover_every_scenario": True,
                "never_remove_assertions": True,
                # As for the cloud fixer: in an existing test file, every line stays unchanged and
                # in order; new tests go at the end, new imports at the top.
                "existing_test_files_append_only": True,
                # Whether each test asserts what the ticket reports ("direct" in the result).
                "report_direct": True,
            },
            deadline_epoch=time.time() + wait,
            agent=self._agent(),
        )
        _log().info(
            "fix_task_agent",
            model=task["agent"].get("model"),
            tier=task["agent"]["tier"],
            max_turns=task["agent"]["max_turns"],
        )
        task_name = f"{TASK_PREFIX}{run_id}.json"
        result_name = f"{RESULT_PREFIX}{run_id}/result.json"
        if wait <= 0:
            # Found in review: with the default budget this happened silently.
            self.limitations.append(
                "The run's time budget (DEFECT_MAX_SECONDS_PER_RUN) left no time to wait for a "
                "VisionIQ fix machine after keeping the time it needs afterwards, so "
                f"{self._instead}."
            )
            _log().warning("fix_task_not_published", reason="no_time_left")
            return None
        try:
            # Built only now: without credentials the backup still runs, the run does not end.
            channel = self.channel or BucketChannel(bucket or "")
            # A result left by an earlier try of this same run would be taken as the answer at
            # the first poll (found in review), so it goes before the task is handed out.
            channel.delete(result_name)
            channel.delete(f"{PROGRESS_PREFIX}{run_id}.json")
            channel.put(task_name, task)
        except Exception as error:
            self.limitations.append(
                f"The fix task could not be handed to the VisionIQ fix machine, so {self._instead}."
            )
            # The message names the cause (for example upload_http_403); the type alone did not.
            # Capped and redacted, since an exception message may echo a URL or a header.
            _log().warning(
                "fix_task_not_published",
                reason=type(error).__name__,
                error=redact(str(error)[:_ERROR_MESSAGE_LIMIT]).text,
            )
            return None
        state, minutes = self._machine_state(channel)
        silent = (minutes or 0) if state == "silent" else -1 if state == "never" else None
        progress.record(
            "local_task_published",
            "developer_machine",
            "started",
            wait_seconds=int(wait),
            deadline_epoch=task["deadline_epoch"],
        )
        if silent is not None:
            progress.record(
                "no_machine_listening",
                "developer_machine",
                # No heartbeat at all may be an older agent, so not a failure.
                "failed" if silent >= 0 else "done",
                silent_minutes=silent if silent >= 0 else None,
            )
            _log().warning("fix_no_machine_listening", silent_minutes=silent)
        elif state == "busy":
            progress.record("machine_busy", "developer_machine", "started")
        _log().info(
            "fix_task_published",
            task=task_name,
            wait_seconds=int(wait),
            similar_fixes=len(task["knowledge"]["similar_fixes"]),
            brief_advice=len(brief.get("advice", [])),
            brief_evidence=len(brief.get("evidence", [])),
        )
        waiting = self.clock()
        watch = self._watch_machine(channel, run_id)
        raw = wait_for_result(
            channel,
            result_name,
            wait,
            self.settings.local_poll_seconds,
            self.clock,
            self.sleep,
            self._stop_waiting(channel, waiting),
            watch,
        )
        # The last steps the machine reported before its result.
        with contextlib.suppress(Exception):
            watch()
        self.fix_ms = int((self.clock() - waiting) * 1000)
        # Answered or not, the task is done here: a machine that lists tasks later, or a second
        # machine, must not start it again.
        with contextlib.suppress(Exception):
            channel.delete(task_name)
        if raw is None:
            if self._still_working(channel, run_id):
                # Seen live: the result came 64 seconds after the wait, and the run said that no
                # machine had produced a usable fix.
                self.limitations.append(
                    "The VisionIQ fix machine was still working on this fix when VisionIQ's wait "
                    f"of {int(wait // 60)} minutes ended, so {self._instead}. Its result, if it "
                    f"arrives, is kept in {RESULT_PREFIX}{run_id}/ but not used."
                )
            elif self._gave_up:
                self.limitations.append(
                    f"No VisionIQ fix machine checked in for {MACHINE_SILENT_MINUTES} minutes "
                    "after the task was handed out, so VisionIQ stopped waiting and "
                    f"{self._instead}."
                )
            else:
                self.limitations.append(
                    f"No VisionIQ fix machine took the fix within {int(wait // 60)} minutes, so "
                    f"{self._instead}."
                )
            if silent is not None:
                when = (
                    "had ever checked in"
                    if silent < 0
                    else f"had checked in for {silent} minutes before the task"
                )
                self.limitations.append(
                    f"No VisionIQ fix machine {when}: the agent was probably not running, or its "
                    "gcloud sign-in had expired."
                )
            progress.record(
                "local_fallback_cloud",
                "developer_machine",
                "failed",
                waited_ms=self.fix_ms,
                backup=self.settings.local_backup,
            )
            _log().warning("fix_task_unanswered", waited_ms=self.fix_ms)
            return None
        result, problem = parse_result(raw, run_id, request.base_commit_sha)
        if result is None:
            return self._local_unused(problem)
        progress.record(
            "local_result_received",
            "developer_machine",
            result_status=result.status,
            tests=[test.path for test in result.tests],
            changes=[change.path for change in result.changes],
            agent=result.agent.name,
            waited_ms=self.fix_ms,
        )
        _log().info(
            "fix_local_result_received",
            status=result.status,
            tests=[test.path for test in result.tests],
            changes=[change.path for change in result.changes],
            agent=result.agent.name,
            agent_version=result.agent.version,
            turns=result.agent.turns,
            waited_ms=self.fix_ms,
        )
        if result.status != "fixed":
            said = clean(result.detail) or "No reason was given."
            return self._local_unused(f"The VisionIQ fix machine did not produce a fix: {said}")
        return self._local_verdict(ticket, result, files, bool(history))

    def _local_hold(self, holds: Sequence[str]) -> None:
        """A machine's fix held by the fix-quality gate: no pull request, and the run ends with or
        without the cloud backup. What happened comes first, then the reasons, so the run's
        limitations (cut at MAX_LIMITATIONS) never lose it (found in review)."""
        self._local_held = True
        shown = list(holds[:_MAX_HOLD_LINES])
        hidden = len(holds) - len(shown)
        where = f"{RESULT_PREFIX}{self.request.run_id}/result.json"
        self.limitations.append(
            f"The fix from the VisionIQ fix machine was held for an engineer, with no pull "
            f"request: {len(holds)} problem(s) from the second-pass review or the behaviours it "
            f"had to keep, listed below. The fix itself is in {where} in the fix-task bucket."
        )
        self.limitations.extend(shown)
        if hidden:
            self.limitations.append(f"And {hidden} more problem(s), in the same result file.")
        progress.record("fix_held", "developer_machine", "failed", problems=len(holds))
        _log().warning("fix_local_result_held", problems=len(holds))
        return None

    def _record_machine_proof(self, result: LocalFixResult) -> None:
        """The machine's red and green, as reported, for the run page's proof steps."""
        primary = next((test for test in result.tests if test.change == "added"), None) or next(
            iter(result.tests), None
        )
        if primary is None:
            return
        test_id = primary.test_ids[0] if primary.test_ids else None
        red, green = primary.red.outcome, primary.green.outcome
        progress.record(
            "test_checked",
            "developer_machine",
            "done" if red == "FAIL_TARGET_SIGNATURE" else "failed",
            outcome=red,
            test_path=primary.path,
            test_id=test_id,
            on="developer_machine",
        )
        progress.record(
            "fix_tested",
            "developer_machine",
            "done" if green == "PASS" else "failed",
            outcome=green,
            test_path=primary.path,
            test_id=test_id,
            on="developer_machine",
        )

    def _local_unused(self, problem: str) -> None:
        """A machine's result that cannot be used. The cloud fixer, the backup, gets its turn
        rather than the ticket ending here; the reason stays in the run's limitations."""
        said = problem.strip()
        said += "" if said.endswith((".", "!", "?")) else "."
        # The exact reason comes first: the ticket comment and the run page lead with it.
        if self.settings.local_backup:
            self.limitations.insert(0, f"{said} The cloud fixer ran instead, as the backup.")
        else:
            self.limitations.insert(0, f"{said} No fix was made: {_NO_BACKUP}.")
        progress.record(
            "local_fallback_cloud",
            "developer_machine",
            "failed",
            backup=self.settings.local_backup,
        )
        _log().warning("fix_local_result_refused", reason=problem)

    @property
    def _instead(self) -> str:
        """What follows when no machine's fix can be used, as the end of a sentence."""
        if self.settings.local_backup:
            return "the cloud fixer ran instead"
        return f"no fix was made ({_NO_BACKUP})"

    def _seconds_left(self) -> float:
        return self.settings.max_seconds - (self.clock() - self.started)

    def _local_verdict(
        self, ticket: TicketText, result: LocalFixResult, files: Sequence[str], historical: bool
    ) -> FixOutcome | None:
        """The machine's tests and change through the same rules and gates as a cloud fix.
        None when they break a rule before anything is run: the cloud fixer then runs."""
        repo, workspace = self._ready()
        baseline = set(files)

        def read_baseline(path: str) -> str | None:
            return workspace.read(path)

        def refuse(detail: str) -> None:
            self._local_refused = True
            return self._local_unused(detail)

        self._record_machine_proof(result)
        # label: a failed test always stops; review findings and rules go on the draft PR.
        label = self.settings.local_checks == "label"
        holds, notes = quality_check(result, self._task_risk_advice, clean)
        self.rule_notes = tuple(notes)
        if holds and (not label or result.agent.quality_policy != QUALITY_POLICY):
            return self._local_hold(holds)
        # A rule's test that passed before and fails with the fix is a test fact: it always stops.
        broken = broken_rules(result, clean)
        if broken:
            return refuse(
                f"The fix breaks a behaviour it had to keep: {broken[0]} (its test passed on the "
                "original code and fails with the fix)."
            )
        attention = list(holds)
        correction = result.correction
        # A review made before the correction: only the tests checked the corrected code.
        stale = (
            correction is not None and correction.review != "after" and result.review is not None
        )
        if stale and not label:
            return self._local_hold(
                [
                    "The fix was corrected after its second-pass review, and the corrected code "
                    "was not reviewed."
                ]
            )
        if correction is not None and correction.rounds:
            found = clean("; ".join(correction.found[:3])) or "problems"
            self.limitations.append(
                f"The automatic test check found problems and the fix was sent back to correct "
                f"them ({correction.rounds} time(s)): {found}."
            )
        if correction is not None and correction.before_revision:
            attention.append(
                "The fix as revised after the review failed the automatic test check, so the fix "
                "before that revision is proposed: the review's findings on it are still open."
            )
        if result.candidate_diff:
            self.limitations.append(
                "The last version of the fix is kept for a developer in the task bucket: "
                f"fix-results/{self.request.run_id}/logs/candidate.diff."
            )
        if stale:
            attention.append(
                "The second-pass review was made before the fix was corrected: the corrected "
                "code was checked by the automatic tests only."
            )
        added = [test for test in result.tests if test.change == "added"]
        modified = [test for test in result.tests if test.change == "modified"]
        lowered = {path.lower() for path in baseline}
        for test in result.tests:
            if not matches(test.path, repo.test_file_patterns):
                return refuse(f"{test.path} is not where this repository keeps its tests.")
            old = read_baseline(test.path) if test.change == "modified" else None
            if test_file_too_large(old, test.content, repo.limits.max_file_bytes):
                size = len(test.content.encode("utf-8"))
                added = size - len((old or "").encode("utf-8"))
                limit = repo.limits.max_file_bytes
                return refuse(
                    f"The test file {test.path} is {size:,} bytes"
                    + (f" (the fix adds {added:,})" if old is not None else "")
                    + f": over this repository's limit (max_file_bytes {limit:,}: a new test "
                    f"file up to {limit:,} bytes, an existing one may grow by {limit:,} and "
                    f"reach {4 * limit:,})."
                )
            if matches(test.path, repo.generated_paths):
                return refuse(f"{test.path} is generated output, not a test to change.")
            if guardrails.adds_secret(read_baseline(test.path) or "", test.content):
                return refuse(f"The test file {test.path} adds text that looks like a credential.")
        for test in added:
            # Compared without case: on Windows and macOS the other spelling is the same file.
            if test.path.lower() in lowered or not matches(test.path, repo.new_test_paths):
                return refuse(f"The new test {test.path} is not a new file in a test folder.")
            if any(path.startswith(f"{test.path.lower()}/") for path in lowered):
                return refuse(f"The new test {test.path} is an existing folder.")
        for test in modified:
            if test.path not in baseline:
                return refuse(f"The changed test {test.path} does not exist at the baseline.")
        if any(matches(change.path, repo.test_file_patterns) for change in result.changes):
            return refuse("A test file was sent as a code change instead of as a test.")
        primary = (added or modified)[0]
        # What each test file will hold: as sent, except a new test added to an existing file.
        contents = {test.path: test.content for test in result.tests}
        # For each existing test file the machine changed: its existing lines changed or removed,
        # and new lines inserted between existing ones (see below), if any.
        changed_lines: dict[str, tuple[list[str], list[str]]] = {}
        for test in modified:
            # New tests went into an existing test file. Found in review: a rewritten file that
            # lost or weakened its old tests was still VERIFIED. When only new lines were added,
            # the cloud fixer's rule applies: every existing line stays, unchanged and in order,
            # and new lines are imports or a new test at the end. Every changed test file is
            # judged so (seen live, 117024: a second file with only new tests at its end was
            # refused as too broad an update).
            old = read_baseline(test.path) or ""
            merged, appended = add_to_existing(old, test.content)
            if merged is not None:
                if guardrails.hides_tests(old, merged):
                    return refuse(f"The test file {test.path} skips or focuses a test.")
                contents[test.path] = merged
                continue
            # Seen with a real result (117024): the same file also changed an existing test that
            # asserted the defect, which a correct fix must do. That is an updated existing test,
            # as in a cloud fix: within its limits, and an engineer confirms the changed lines,
            # which the run lists.
            problem, touched, inserted = guardrails.updated_tests_problem(old, test.content)
            if problem:
                return refuse(f"The test file {test.path} was refused: {problem}. ({appended})")
            if touched or inserted:
                changed_lines[test.path] = (touched, inserted)
        # Check the test check's claims before anything is written.
        if primary.red.outcome != "FAIL_TARGET_SIGNATURE":
            said = (
                f"The new test {primary.path} did not fail on the original code because of the "
                "defect (the automatic test check reported "
                f"{primary.red.outcome}), so it does not show the defect reproduced."
            )
            return refuse(said)
        suite = result.suite
        # 0 cases is valid when no test project depends on the change.
        no_cases = suite is not None and suite.cases == 0 and suite.scope != "affected"
        if suite is not None and suite.outcome == "PASS" and (suite.broken or no_cases):
            return refuse(
                "The project's suite was reported as passing with broken tests or with no tests, "
                "which cannot both be true."
            )
        if (
            suite is not None
            and suite.scope == "affected"
            and suite.cases == 0
            and suite.outcome != "PASS"
        ):
            return refuse(
                "The tests near the change did not run with the fix (the automatic test check "
                f"reported {suite.outcome}): they may not build with it."
            )
        # Found in review: a fix whose own tests or suite failed ended the run as FAIL with no
        # backup. Every claim is known now, so such a fix hands over to the cloud fixer instead.
        unproved: list[str] = []
        if primary.green.outcome != "PASS":
            unproved.append(
                f"The new test {primary.path} still fails with the machine's fix "
                f"(the automatic test check reported {primary.green.outcome})."
            )
        for test in added[1:]:
            if test.red.outcome != "FAIL_TARGET_SIGNATURE" or test.green.outcome != "PASS":
                unproved.append(
                    f"The added test {test.path} was not proven to fail before the fix and pass "
                    "with it."
                )
        updates = [test for test in modified if test is not primary]
        for test in updates:
            if test.red.outcome not in _FAILED or test.green.outcome != "PASS":
                unproved.append(
                    f"The updated test {test.path} was not proven to fail before the fix and "
                    "pass with it."
                )
        if unproved:
            return refuse(unproved[0])
        # Failures seen once only were re-run and reported as flaky, so these are real breaks.
        if suite is not None and suite.outcome in _FAILED:
            names = "; ".join(suite.broken[:3]) or "tests of the project's suite"
            return refuse(f"The machine's fix breaks {names}.")
        proposed = [guardrails.ProposedChange(c.path, c.content) for c in result.changes]
        checked = guardrails.check(
            proposed,
            repo,
            read_baseline,
            primary.path,
            {change.path for change in result.changes},
            baseline,
        )
        paths = [file.path for file in checked.files]
        progress.record(
            "fix_checked",
            "intelligence",
            "done" if checked.status == "PASS" else "failed",
            iteration=1,
            policy_status=checked.status,
            files=paths,
        )
        _log().info(
            "fix_patch_checked",
            iteration=1,
            policy_status=checked.status,
            files=paths,
            changed_lines=sum(f.added_lines + f.removed_lines for f in checked.files),
            findings=[
                {"code": f.code, "severity": f.severity, "path": f.path} for f in checked.findings
            ],
        )
        if checked.status == "BLOCKED":
            return refuse(
                f"The change was refused by the repository's policy: {checked.feedback()}"
            )
        if checked.status == "REVIEW_REQUIRED":
            # Found in review: ending here left an engineer nothing to review (no diff, no
            # test). The cloud fixer gets its turn instead.
            return refuse(
                f"The change needs an engineer's review before it may be applied: "
                f"{checked.feedback()}"
            )

        # Text from the machine goes into the commit message and the limitations only cleaned:
        # found in review, a line break in it could add lines to the commit message.
        agent = clean(result.agent.name) or "the local agent"
        machine_os = clean(result.machine.os) or "unknown system"
        self.generation.update(
            fix_provider=agent,
            fix_model_id=clean(result.agent.model) or agent,
            fix_prompt_version=f"local-{agent}@{clean(result.agent.version) or 'unknown'}",
        )
        # The candidate: the baseline, every test the machine wrote or updated, and the change.
        workspace.reset_candidate()
        for path, content in contents.items():
            workspace.write("candidate", path, content)
        for change in result.changes:
            workspace.write("candidate", change.path, change.content)
        summary = clean(result.summary) or "Fix by Claude Code on the VisionIQ fix machine."
        message = "\n".join(
            [
                _subject(f"Fix #{self.request.ticket.id}: {ticket.title or summary}"),
                "",
                *textwrap.wrap(" ".join(summary.split()), 72),
                "",
                "Changed:",
                *(f"- {change.path}" for change in result.changes),
                "",
                "Tests:",
                *(f"- {test.path}" for test in result.tests),
                f"Baseline: {self.request.base_commit_sha}",
                f"Proposed by VisionIQ (run {self.request.run_id}) with {agent} on a "
                "VisionIQ fix machine; not reviewed.",
                "",
            ]
        )
        sha = self.candidate_sha = workspace.commit_candidate(self._branch(), message)
        branch = self._branch()
        bundle = self.artifacts / "candidate.bundle"
        self.artifacts.mkdir(parents=True, exist_ok=True)
        bundle.unlink(missing_ok=True)
        # An existing test file whose existing lines changed is shown in the diff too, so the
        # reviewer sees exactly what changed in it.
        shown_tests = list(changed_lines)
        diff = workspace.diff(sha, [*paths, *shown_tests])
        self.patch = Patch(
            iteration=1,
            candidate_sha=sha,
            tree_sha=workspace.tree_sha(sha),
            branch=branch,
            bundle_sha256=workspace.bundle(bundle, branch),
            bundle_uri=self._uri("candidate.bundle"),
            files=list(checked.files),
            diff=diff[:MAX_DIFF_CHARS],
            diff_truncated=len(diff) > MAX_DIFF_CHARS,
            cause=clean(result.cause) or "Not stated.",
            summary=summary,
            policy_status=checked.status,
            findings=list(checked.findings),
        )
        # Every test file beside the reproduction test is part of the commit too.
        other_tests = [
            guardrails.file_change(path, read_baseline(path), contents[path])
            for path in dict.fromkeys(test.path for test in result.tests)
            if path != primary.path and path not in paths
        ]
        if other_tests:
            self.patch = self.patch.model_copy(
                update={"files": [*self.patch.files, *other_tests]}
            )
        progress.record("fix_committed", "intelligence", iteration=1, files=paths)
        _log().info("fix_candidate_committed", iteration=1, candidate_sha=sha, branch=branch)

        # The referee's runs, recorded as executions of a runner that is the VisionIQ fix machine.
        self.runner = _MachineRunner(result)  # type: ignore[assignment]
        self._toolchain = dict(result.machine.toolchain)
        ids = [test_id for test in result.tests for test_id in test.test_ids]
        red_manifest = self._manifest(None, ids)
        green_manifest = self._manifest(sha, ids)
        base = self.request.base_commit_sha
        red_ids: dict[str, str] = {}
        green_ids: dict[str, str] = {}
        for test in result.tests:
            red_ids[test.path] = self._record(
                "reproduction", "baseline", base, red_manifest, test.red, test.test_ids[0]
            )
            green_ids[test.path] = self._record(
                "candidate", "candidate", sha, green_manifest, test.green, test.test_ids[0]
            )
        red = primary.red  # FAIL_TARGET_SIGNATURE, checked before anything was written
        signature = redact(red.signature).text if red.signature else None
        self.reproduction = Reproduction(
            reproducibility="REPRODUCED",
            test=GeneratedTest(
                path=primary.path,
                test_id=primary.test_ids[0],
                sha256=sha256_text(contents[primary.path]),
                content=contents[primary.path],
                rationale=clean(primary.reason),
                change=primary.change,
            ),
            evidence=CheckEvidence(
                test_path=primary.path,
                test_id=primary.test_ids[0],
                outcome=red.outcome,
                first_outcome=red.outcome,
                execution_ids=[red_ids[primary.path]],
                failure_signature=signature,
            ),
            detail="Failed on the original code on the VisionIQ fix machine (automatic check).",
        )
        green = primary.green
        self.candidate_test = CheckEvidence(
            test_path=primary.path,
            test_id=primary.test_ids[0],
            outcome=green.outcome,
            first_outcome=green.outcome,
            execution_ids=[green_ids[primary.path]],
            failure_signature=redact(green.signature).text if green.signature else None,
        )
        # Every test was checked red before and green with the fix before anything was written.
        for test in modified:
            if test.path in changed_lines:
                # Not "proven red then green": the referee ran the test ids the machine named,
                # and the changed existing tests need not be among them (found in review).
                touched, inserted = changed_lines[test.path]
                self.changed_test_files.append(
                    (test.path, clean(test.reason), tuple(touched), tuple(inserted))
                )
        failed: list[str] = []
        self._local_suite(result, sha, green_manifest, failed)
        if self.suite is None:
            # Found in review: a result without the suite was still VERIFIED. The suite is the
            # machine's only proof that the rest of the project still works (the cloud fixer
            # also runs related and historical tests), so without it the verdict is at most
            # INCONCLUSIVE.
            self.limitations.append(
                "The VisionIQ fix machine did not run the project's suite, so nothing shows that "
                "the fix leaves the rest of the project working."
            )
        self.regression = Regression(
            status="PASS"
            if self.suite is not None and self.suite.outcome == "PASS"
            else "FAIL"
            if self.suite is not None and self.suite.outcome in _FAILED
            else "INCONCLUSIVE",
            historical_found=historical,
            detail=(
                "Covered by the tests of the projects that depend on the changed code, on the "
                "VisionIQ fix machine; this repository's pipeline runs the full suite."
                if result.suite is not None and result.suite.scope == "affected"
                else "Covered by the full suite on the VisionIQ fix machine, compared test by test "
                "with the original code."
                if self.suite is not None
                else "The suite was not run on the VisionIQ fix machine."
            ),
        )
        # A scenario whose text cleaning withholds still counts as not covered (found in review:
        # it was dropped, and the fix could be VERIFIED).
        self.uncovered_scenarios = tuple(
            clean(line) or "a scenario the machine named as not covered (its text was withheld)"
            for line in result.uncovered
            if line.strip()
        )
        # The machine says whether its test asserts what the ticket reports, as the cloud
        # fixer's model does; an internal step proves less (REPRODUCTION_INDIRECT). Not saying
        # counts as not proven (found in review: it counted as direct).
        self.indirect_test = primary.direct is not True
        self.local_proof = True
        benchmark = repo.benchmark
        if benchmark is not None and any(matches(path, benchmark.applies_to) for path in paths):
            # Found in review: the cloud fixer measures performance here, the machine does not.
            self.performance = Performance(
                status="INCONCLUSIVE",
                detail="The change touches code that has a benchmark, and performance was not "
                "measured on the VisionIQ fix machine.",
            )
        self.limitations.append(
            f"The tests and the fix were written by {agent} on the VisionIQ fix machine "
            f"({machine_os}); an automatic test check there, with no AI, proved them, and an "
            "engineer confirms the change before merging. Commands on that machine ran without "
            "the sandbox's network isolation. Its model calls went through that machine's own "
            "Claude account, outside VisionIQ's gateway, so their cost is not in this report."
        )
        # Items to check go first, marked by their prefix.
        self.limitations[0:0] = [f"{report.ATTENTION} {clean(line)}" for line in attention]
        if label and review_clean(result.review) and not stale:
            self.limitations.append(report.REVIEW_CLEAN)
        elif label and (result.review is None or result.review.verdict == "not_reviewed"):
            self.limitations.append(report.REVIEW_NOT_MADE)
        if attention:
            progress.record("fix_flagged", "intelligence", "done", problems=len(attention))
        if failed:
            self.reasons.extend(failed)
            return self._finish("PARTIAL", "FAIL")
        verdict = self._settle()
        return self._finish("PUBLISHED" if verdict == "VERIFIED" else "PARTIAL", verdict)

    def _local_suite(
        self, result: LocalFixResult, sha: str, manifest: str, failed: list[str]
    ) -> None:
        suite = result.suite
        if suite is None:
            return
        run = LocalRun(outcome=suite.outcome, duration_ms=suite.duration_ms, log=suite.log)
        execution = self._record("suite", "candidate", sha, manifest, run, None)
        if suite.already_failing:
            names = ", ".join(suite.already_failing[:5])
            more = (
                f" and {len(suite.already_failing) - 5} more"
                if len(suite.already_failing) > 5
                else ""
            )
            self.limitations.append(
                f"{len(suite.already_failing)} test(s) of the project's suite already failed on "
                f"the code before the fix and still fail; they are not counted against it: "
                f"{clean(names)}{more}."
            )
        if suite.flaky:
            flaky = clean("; ".join(suite.flaky[:5]))
            self.limitations.insert(
                0,
                f"{report.ATTENTION} {len(suite.flaky)} test(s) failed once with the fix and "
                f"passed once (likely flaky), so they are not counted against it: {flaky}. One "
                "passing run does not prove the fix is safe for them.",
            )
        if suite.scope == "affected" and suite.cases > 0 and suite.outcome == "INCONCLUSIVE":
            self.limitations.insert(
                0,
                f"{report.ATTENTION} The tests near the change could not be compared with the same "
                "tests on the original code, so tests the fix newly skips or removes were not "
                "checked.",
            )
        if suite.removed:
            gone = clean("; ".join(suite.removed[:5]))
            self.limitations.insert(
                0,
                f"{report.ATTENTION} Tests that passed on the original code no longer run in a "
                f"test class the fix changed: {gone}. Check they were changed or removed on "
                "purpose.",
            )
        if suite.unmapped:
            files = clean("; ".join(suite.unmapped[:5]))
            self.limitations.insert(
                0,
                f"{report.ATTENTION} No nearby test could be chosen for these changed files: "
                f"{files}. Only the pipeline's full suite covers them.",
            )
        if suite.scope == "affected":
            if suite.cases > 0:
                which = (
                    "that reference the changed code directly"
                    if self.settings.local_test_scope == "direct"
                    else "that depend on the changed code"
                )
                ran = f"{suite.cases} test(s) of the projects {which} ran"
            elif suite.unmapped:
                ran = report.NOT_CHECKED
            else:
                ran = report.NOT_APPLICABLE
            self.limitations.append(
                f"{report.AFFECTED} {ran}; this repository's pipeline runs the full suite."
            )
        broken = "; ".join(suite.broken[:3])
        self.suite = CheckEvidence(
            test_path=None,
            test_id=None,
            outcome=suite.outcome,
            first_outcome=suite.outcome,
            execution_ids=[execution],
            failure_signature=redact(broken).text if broken else None,
        )
        progress.record(
            "suite_checked",
            "developer_machine",
            "done" if suite.outcome == "PASS" else "failed",
            outcome=suite.outcome,
            scope=suite.scope,
            cases=suite.cases,
            broken=len(suite.broken),
            already_failing=len(suite.already_failing),
        )
        _log().info(
            "fix_suite_run",
            outcome=suite.outcome,
            cases=suite.cases,
            broken=len(suite.broken),
            already_failing=len(suite.already_failing),
            execution_ids=[execution],
        )
        if suite.outcome in _FAILED:
            failed.append(SUITE_FAILED)

    def _record(
        self,
        purpose: str,
        code: str,
        commit: str,
        manifest: str,
        run: LocalRun,
        test_id: str | None,
    ) -> str:
        """A referee run on the VisionIQ fix machine, as an execution of the result."""
        execution_id = f"X{len(self.executions) + 1}"
        bucket = self.settings.fix_task_bucket
        self.executions.append(
            Execution(
                execution_id=execution_id,
                manifest_id=manifest,
                purpose=purpose,  # type: ignore[arg-type]
                code=code,  # type: ignore[arg-type]
                commit_sha=commit,
                command=list(run.command),
                started_at=datetime.now(UTC),
                duration_ms=run.duration_ms,
                exit_code=None,
                timed_out=run.outcome == "TIMEOUT",
                outcome=run.outcome,
                test_id=test_id,
                failure_signature=redact(run.signature).text if run.signature else None,
                log_uri=f"gs://{bucket}/{run.log}" if bucket and run.log else "",
                log_sha256=sha256_text(run.model_dump_json()),
            )
        )
        return execution_id

    # ---- Context -------------------------------------------------------------------------

    def _rate_complexity(self, code: Sequence[CodeFile]) -> None:
        """Model selection by complexity: rate the run once, from its scope and its brief."""
        if self.settings.model_selection != "by_complexity":
            return
        self.complexity = self._assess()
        _log().info(
            "fix_model_tier", tier=self.complexity.tier, reasons=list(self.complexity.reasons)
        )

    def _assess(self) -> Complexity:
        """The run's complexity from its scope, its brief's risk band and restricted areas."""
        repo, _ = self._ready()
        ticket = self.request.ticket
        areas = [
            str(area.area)
            for area in repo.restricted_areas
            if any(matches(path, area.patterns) for path in self.scope_files)
        ]
        self.risk_band = self.sources.brief_risk_band(ticket.project, ticket.id)
        return assess(len(self.scope_files), self.risk_band, areas)

    def _assess_local(self) -> Complexity:
        """The local agent's fix tier: from the unique source files the fix is expected to change
        (not tests, documentation, files read for context or files the brief only guessed from
        past fixes); a high risk band raises the review."""
        repo, _ = self._ready()
        ticket = self.request.ticket
        guessed = self._guessed_brief_files()
        changed = [
            path
            for path in dict.fromkeys(self.change_files)
            if not matches(path, repo.test_file_patterns)
            and Path(path).suffix.lower() not in _DOCUMENT_SUFFIXES
            and not any(path == g or path.endswith("/" + g) for g in guessed)
        ]
        areas = [
            str(area.area)
            for area in repo.restricted_areas
            if any(matches(path, area.patterns) for path in changed)
        ]
        self.risk_band = self.sources.brief_risk_band(ticket.project, ticket.id)
        rated = assess(len(changed), self.risk_band, areas, risk_raises_tier=False)
        _log().info(
            "fix_local_tier",
            tier=rated.tier,
            reasons=list(rated.reasons),
            review_tier=review_tier(rated.tier, self.risk_band),
            change_files=len(changed),
            guessed_files=len(guessed),
        )
        return rated

    def _guessed_brief_files(self) -> set[str]:
        """The brief's predicted files with confidence "inferred" (from past fixes only)."""
        ticket = self.request.ticket
        document = self.sources.brief_document(ticket.project, ticket.id) or {}
        scope = document.get("predicted_scope")
        if not isinstance(scope, list):
            return set()
        # Brief paths may start with "/" or use "\": compared as repository paths.
        return {
            str(item["path"]).replace("\\", "/").lstrip("/")
            for item in scope
            if isinstance(item, dict) and item.get("path") and item.get("confidence") == "inferred"
        }

    def _agent(self) -> dict[str, Any]:
        """What a fix task asks of Claude Code: the configured model of the run's complexity tier
        (rated here even when the cloud fixer follows the routing table) and the turn budget.
        A tier with no model configured names none, and the machine uses its own default."""
        complexity = self._assess_local()
        agent: dict[str, Any] = {
            "max_turns": self.settings.local_max_turns,
            "referee_reserve_minutes": self.settings.local_referee_reserve_minutes
            or (45 if self.settings.local_test_scope == "full" else 25),
            "max_revisions": self.settings.local_max_revisions,
            "max_corrections": self.settings.local_max_corrections,
            "review_max_turns": self.settings.local_review_max_turns
            or self.settings.local_max_turns,
            "baseline_reuse_hours": self.settings.local_baseline_reuse_hours,
            # An older agent reads only test_scope: direct reaches it as affected, never full.
            "test_scope": "full" if self.settings.local_test_scope == "full" else "affected",
            "test_reach": "direct" if self.settings.local_test_scope == "direct" else "all",
            "tier": complexity.tier,
            "reasons": list(complexity.reasons),
        }
        if model := self.settings.local_models.get(complexity.tier):
            agent["model"] = model
        reviewer = review_tier(complexity.tier, self.risk_band)
        agent["review_tier"] = reviewer
        if review := self.settings.local_review_models.get(reviewer):
            agent["review_model"] = review
        if strong := self.settings.local_models.get("complex"):
            agent["correction_model"] = strong
        return agent

    def _tier(self, attempt: int) -> str | None:
        """The model tier of the ``attempt``-th try; None when the routing table decides."""
        if self.complexity is None:
            return None
        return tier_for_attempt(self.complexity.tier, attempt)

    def _context_files(self, ticket: TicketText, files: Sequence[str]) -> list[CodeFile]:
        """Resolve ticket/BRIEF paths, falling back to authorized historical fix evidence.

        A historical path is an investigation candidate, not a confirmed fix location.
        Ambiguous basenames are never chosen: the tree at the pinned SHA is the
        authority, not the path in an old PR. Repository path policy applies to both
        primary and fallback candidates.
        """
        repo, _ = self._ready()
        eligible = self._eligible(files)

        def resolved(wanted: Sequence[str]) -> list[str]:
            return resolve_paths(wanted, eligible, repo.limits.max_context_files)

        scoping = self.clock()
        wanted = [
            *self.sources.brief_scope(self.request.ticket.project, self.request.ticket.id),
            *extract_signals(f"{ticket.title}\n{ticket.text}").files,
        ]
        self._scope_ms = int((self.clock() - scoping) * 1000)
        self.change_files = resolved(wanted)
        chosen = self._with_searched(self.change_files, self._searched_files(ticket, eligible))
        if not chosen:
            candidates = self.sources.historical_scope(ticket)
            chosen = resolved(candidates)
            self.change_files = list(chosen)
            if chosen:
                _log().info(
                    "fix_historical_scope_resolved",
                    candidate_count=len(candidates),
                    resolved_paths=chosen,
                )
        self.scope_files = list(chosen)
        # On the fix machine Claude Code searches the repository itself: no model call for this.
        if self.settings.fix_mode != "local":
            chosen = [*chosen, *self._suggested_files(ticket, chosen, eligible)]
        related = self._referrers(chosen, eligible)
        return self._read([*chosen, *related, *self._imports([*chosen, *related], eligible)])

    def _nearby_files(self, chosen: Sequence[str], eligible: Sequence[str]) -> list[str]:
        """The repository's other source files, nearest to ``chosen`` first: the same top folder
        and the same kind of file, no test data. What a model may pick from or ask for."""
        repo, _ = self._ready()
        roots = {path.split("/", 1)[0] for path in chosen if "/" in path}
        kinds = {_kind(path) for path in chosen}
        pool = [
            path
            for path in eligible
            if path not in chosen
            and regression_rules.is_code(path)
            and not (repo.test_data_paths and matches(path, repo.test_data_paths))
            and (not roots or path.split("/", 1)[0] in roots)
            and (not kinds or _kind(path) in kinds)
        ]
        pool.sort(
            key=lambda path: (-max((_shared_folders(path, c) for c in chosen), default=0), path)
        )
        return pool

    def _suggested_files(
        self, ticket: TicketText, chosen: Sequence[str], eligible: Sequence[str]
    ) -> list[str]:
        """Files a model suggests reading, beside the rules' choice: picked from the repository's
        source files near it, so a defect in code no past fix touched can still be found. Only
        listed paths are accepted; without a model the rules alone decide."""
        repo, _ = self._ready()
        room = min(MAX_SUGGESTED_FILES, repo.limits.max_context_files - len(chosen) - 1)
        if room <= 0:
            return []
        pool = self._nearby_files(chosen, eligible)[:MAX_FILE_CHOICES]
        facts = [
            "Files already chosen: " + (", ".join(chosen) if chosen else "none") + ".",
        ]
        context = context_for(ticket.title, ticket.text, facts, (), (), pool)
        # The run's complexity is rated from these files, so it is not known yet: by complexity,
        # the choice is made by the standard tier, never by the cheapest model alone.
        tier = "standard" if self.settings.model_selection == "by_complexity" else None
        picked = select(
            self.gateway, self.ledger, TaskKind.FILE_SELECTION, context, set(pool), room, tier
        )
        if picked is None:
            _log().info("fix_file_suggestions_unavailable")
            return []
        _log().info(
            "fix_files_suggested",
            paths=[path for path, _ in picked],
            reasons=[reason for _, reason in picked],
            choices=len(pool),
        )
        return [path for path, _ in picked]

    def _searched_files(self, ticket: TicketText, eligible: Sequence[str]) -> list[str]:
        """Source files found by a plain search for the ticket's own words (``search_ticket``)."""
        repo, workspace = self._ready()
        allowed = {
            path
            for path in eligible
            if regression_rules.is_code(path)
            and not (repo.test_data_paths and matches(path, repo.test_data_paths))
        }
        searches = 0
        searching = self.clock()

        def search(text: str) -> list[str]:
            nonlocal searches
            searches += 1
            return workspace.search(text)

        found = search_ticket(f"{ticket.title}\n{ticket.text}", search, allowed)
        search_ms = int((self.clock() - searching) * 1000)
        # One file per folder: a folder of word lists (translations, constants) holds many of
        # any ticket's words in every file, and would otherwise take all the places.
        picked: list[tuple[str, float, int, int]] = []
        for item in found:
            if all(posixpath.dirname(item[0]) != posixpath.dirname(p[0]) for p in picked):
                picked.append(item)
            if len(picked) == MAX_SEARCHED_FILES:
                break
        _log().info(
            "fix_ticket_search",
            # Paths and counts only: the ticket's words are never logged.
            paths=[path for path, *_ in picked],
            scores=[value for _, value, *_ in picked],
            quoted_text_matches=[phrases for _, _, phrases, _ in picked],
            word_matches=[words for *_, words in picked],
            candidates=len(found),
            searches=searches,
            search_ms=search_ms,
            brief_scope_ms=self._scope_ms,
        )
        return [path for path, *_ in picked]

    def _with_searched(self, predicted: Sequence[str], searched: Sequence[str]) -> list[str]:
        """One list from the two sources: the brief's prediction (and files the ticket names) and
        the plain search. A file both point at comes first; then they alternate, the search
        first, since it rests on the ticket's own words and a prediction on similar past work.
        Room is kept for the files that use them and what those import."""
        if not searched:
            return list(predicted)
        repo, _ = self._ready()
        both = [path for path in searched if path in predicted]
        rest_searched = [path for path in searched if path not in both]
        rest_predicted = [path for path in predicted if path not in both]
        merged = list(both)
        for index in range(max(len(rest_searched), len(rest_predicted))):
            merged.extend(rest_searched[index : index + 1])
            merged.extend(rest_predicted[index : index + 1])
        merged = merged[: max(1, repo.limits.max_context_files // 2)]
        progress.record(
            "files_chosen",
            "intelligence",
            agreed=len(both),
            searched=len(searched),
            predicted=len(predicted),
            files=merged,
        )
        _log().info(
            "fix_scope_combined",
            agreed=len(both),
            searched=len(searched),
            predicted=len(predicted),
            scope=merged,
        )
        return merged

    def _eligible(self, files: Sequence[str]) -> list[str]:
        """The baseline files a model may be shown: no tests, secrets or generated output."""
        repo, _ = self._ready()
        return [
            path
            for path in files
            if is_safe_path(path)
            and not matches(path, repo.test_file_patterns)
            and not matches(path, repo.secret_paths)
            and not matches(path, repo.generated_paths)
        ]

    def _add_requested(
        self, needed: Sequence[str], code: list[CodeFile], files: Sequence[str]
    ) -> list[str]:
        """Add to ``code`` the source files a model asked for when it could not write the test;
        returns the paths added.

        Seen live: a screen opened a modal through a named event, so neither the imports nor the
        name search reached the component that renders it, and the model could only decline. What
        it names is a lookup key and nothing more: the same path rules apply as for every other
        context file, an ambiguous name is not chosen, and the total stays within
        max_context_files. To make room, files are dropped from the end of ``code`` (the imports
        furthest from the defect), never the files in scope or a file asked for earlier.
        """
        repo, _ = self._ready()
        shown = {file.path for file in code}
        paths = [
            path
            for path in resolve_paths(
                needed, self._eligible(files), MAX_REQUESTED_FILES + len(shown), by_stem=True
            )
            if path not in shown
        ][:MAX_REQUESTED_FILES]
        cap = repo.limits.max_context_files
        kept = set(self.scope_files) | self.requested_files
        fixed = sum(1 for file in code if file.path in kept)
        added = self._read(paths[: max(cap - fixed, 0)])
        if not added:
            return []
        room = max(cap - fixed - len(added), 0)
        others = [file.path for file in code if file.path not in kept]
        dropped = set(others[room:])
        code[:] = [*(file for file in code if file.path not in dropped), *added]
        self.requested_files.update(file.path for file in added)
        # Paths only, and only those found in the tree: what the model wrote is not logged.
        _log().info(
            "fix_requested_files_added",
            resolved_paths=[file.path for file in added],
            dropped_paths=others[room:],
        )
        return [file.path for file in added]

    def _imports(self, shown: Sequence[str], eligible: Sequence[str]) -> list[str]:
        """The local files the shown code imports: the store a screen reads, the service it calls.

        Followed for JavaScript, TypeScript and Vue, where an import names a file; packages are
        never followed. The same path rules apply, within max_context_files.
        """
        repo, workspace = self._ready()
        room = repo.limits.max_context_files - len(shown)
        if room <= 0:
            return []
        allowed = set(eligible)
        found: list[str] = []
        for path in shown:
            content = workspace.read(path, "base", limit=repo.limits.max_file_bytes) or ""
            for target in local_imports(path, content, allowed):
                if target not in shown and target not in found:
                    found.append(target)
        added = order_imports(found)[:room]
        if added:
            _log().info("fix_imported_files_added", resolved_paths=added)
        return added

    def _referrers(self, chosen: Sequence[str], eligible: Sequence[str]) -> list[str]:
        """Files that use a chosen file by name: the screen that renders a component, the class
        that calls a service.

        A ticket describes what is seen on a screen, while the brief and history point at files
        past fixes changed; the code in between is found here by a plain text search of the
        pinned tree, so it works for every language. The same path rules apply (no tests,
        secrets or generated output), and the total stays within max_context_files.
        """
        repo, workspace = self._ready()
        room = repo.limits.max_context_files - len(chosen)
        if room <= 0 or not chosen:
            return []
        allowed = set(eligible)
        added: list[str] = []
        for path in chosen:
            name = PurePosixPath(path).name.split(".", 1)[0]
            if len(name) < MIN_REFERENCE_NAME or name.lower() in GENERIC_NAMES:
                continue
            hits = [
                hit
                for hit in workspace.referrers(name)
                if hit in allowed and hit != path and hit not in chosen and hit not in added
            ]
            if not hits or len(hits) > MAX_REFERRERS:
                continue
            # Nearest first: the files that share the most folders with the chosen one.
            hits.sort(key=lambda hit: (-_shared_folders(hit, path), hit))
            added.extend(hits[: room - len(added)])
            if len(added) >= room:
                break
        if added:
            _log().info("fix_related_files_added", resolved_paths=added, from_paths=list(chosen))
        return added

    def _read(self, paths: Sequence[str]) -> list[CodeFile]:
        repo, workspace = self._ready()
        limit = repo.limits.max_file_bytes
        code = []
        for path in paths:
            content = workspace.read(path, "base", limit=limit)
            if content is not None:
                code.append(
                    CodeFile(path=path, content=content, truncated=workspace.size(path) > limit)
                )
        return code

    def _existing_tests(
        self, code: Sequence[CodeFile], files: Sequence[str], reproduction: str
    ) -> list[CodeFile]:
        """The existing tests of the code shown: tests named after a shown file, of the same
        kind, nearest first. They are what the regression replay will run, shown before the fix
        is written so it can keep them passing."""
        repo, _ = self._ready()
        subjects = {regression_rules.stem(file.path) for file in code} - {""}
        kinds = {_kind(file.path) for file in code}
        tests = [
            path
            for path in files
            if path != reproduction
            and is_safe_path(path)
            and matches(path, repo.test_file_patterns)
            and regression_rules.stem(path) in subjects
            and _kind(path) in kinds
        ]
        ordered = order_tests([file.path for file in code], tests)
        return self._read(ordered[:MAX_EXISTING_TESTS])

    def _tests_of(
        self, sources: Sequence[str], files: Sequence[str], shown: Collection[str]
    ) -> list[CodeFile]:
        """The existing test file of each source file in ``sources`` that is not shown yet: the
        nearest test of the same kind named after it.

        Seen live: the model asked for a component, got it, and wrote its test at the path of
        that component's existing test file, which it had never been shown. The proposal was
        refused for changing an existing file. A test file larger than max_file_bytes cannot be
        returned whole, so it is not offered as a place to add to.
        """
        repo, workspace = self._ready()
        found: list[CodeFile] = []
        taken = set(shown)
        for source in sources:
            name = regression_rules.stem(source)
            if len(name) < MIN_REFERENCE_NAME or name in GENERIC_NAMES:
                continue
            homes = [
                path
                for path in files
                if regression_rules.stem(path) == name
                and _kind(path) == _kind(source)
                and is_safe_path(path)
                and matches(path, repo.test_file_patterns)
            ]
            homes.sort(key=lambda path: (-_shared_folders(path, source), path))
            if not homes or homes[0] in taken:
                continue
            content = workspace.read(homes[0], "base")
            if content is None or len(content.encode("utf-8")) > repo.limits.max_file_bytes:
                continue
            taken.add(homes[0])
            found.append(CodeFile(path=homes[0], content=content))
        return found

    def _home_test_file(
        self, proposal: TestProposal, code: Sequence[CodeFile], files: Sequence[str]
    ) -> CodeFile | None:
        """The existing test file a new test file should have gone into, or None.

        A new test file is refused when the code it exercises already has a test file: the
        nearest test of the same kind named after a file the test imports, preferring the files
        closest to the defect. Imports name files in JavaScript, TypeScript and Vue; for other
        languages only the prompt asks for the existing file.
        """
        repo, workspace = self._ready()
        if proposal.path in files:
            return None  # it is already an existing file
        known = set(files)
        imported = [
            path
            for path in local_imports(proposal.path, proposal.content, known)
            if not matches(path, repo.test_file_patterns)
            and not (repo.test_data_paths and matches(path, repo.test_data_paths))
        ]
        if not imported:
            return None
        position = {file.path: index for index, file in enumerate(code)}
        imported.sort(key=lambda path: position.get(path, len(code)))
        for source in imported:
            name = regression_rules.stem(source)
            if len(name) < MIN_REFERENCE_NAME or name in GENERIC_NAMES:
                continue
            homes = [
                path
                for path in known
                if regression_rules.stem(path) == name
                and _kind(path) == _kind(source)
                and is_safe_path(path)
                and matches(path, repo.test_file_patterns)
                and matches(path, repo.new_test_paths)
            ]
            if not homes:
                continue
            homes.sort(key=lambda path: (-_shared_folders(path, source), path))
            content = workspace.read(homes[0], "base")
            if content is None or len(content.encode("utf-8")) > repo.limits.max_file_bytes:
                return None  # too large to return whole; a new file is the only way
            return CodeFile(path=homes[0], content=content)
        return None

    def _test_examples(self, code: Sequence[CodeFile], tests: Sequence[str]) -> list[CodeFile]:
        """The most useful existing tests: the model sees this project's conventions, and the
        test file of the code under test, which a new test is added to."""
        ordered = order_tests([file.path for file in code], tests)
        kinds = {_kind(file.path) for file in code}
        same_kind = [path for path in ordered if _kind(path) in kinds]
        return self._read((same_kind or ordered)[:MAX_EXISTING_TESTS])

    def _test_data(self, code: Sequence[CodeFile], shown: Collection[str]) -> list[CodeFile]:
        """The project's own mock or test data for what the shown code imports (test_data_paths):
        files that mention an imported name, such as the API call a screen makes."""
        repo, workspace = self._ready()
        if not repo.test_data_paths:
            return []
        names: list[str] = []
        for file in code:
            names += [n for n in imported_names(file.content) if n not in names]

        def nearest(hit: str) -> tuple[int, str]:
            return (-max((_shared_folders(hit, file.path) for file in code), default=0), hit)

        found: list[str] = []
        for name in names[:MAX_IMPORTED_NAMES]:
            if len(name) < MIN_REFERENCE_NAME or name.lower() in GENERIC_NAMES:
                continue
            hits = sorted(
                (
                    hit
                    for hit in workspace.referrers(name)
                    if matches(hit, repo.test_data_paths)
                    and is_safe_path(hit)
                    and not matches(hit, repo.secret_paths)
                    and hit not in shown
                    and hit not in found
                ),
                key=nearest,
            )
            found += hits[: MAX_TEST_DATA - len(found)]
            if len(found) >= MAX_TEST_DATA:
                break
        return self._read(found)

    def _ready(self) -> tuple[RepositoryPolicy, Workspace]:
        assert self.repo is not None and self.workspace is not None
        return self.repo, self.workspace

    # ---- Executions and manifests --------------------------------------------------------

    def _uri(self, name: str) -> str:
        return f"{self.settings.artifact_base_uri}{self.request.run_id}/{name}"

    def _tool_versions(self) -> dict[str, str]:
        if self._toolchain is None:
            repo, workspace = self._ready()
            assert self.runner is not None
            self._toolchain = {}
            if repo.toolchain:
                # Like every command: in an export, never in a tree the host runs git in.
                root = workspace.export(self.request.base_commit_sha, "toolchain", "base")
                for name, argv in sorted(repo.toolchain.items()):
                    log = self.artifacts / f"toolchain-{name}.log"
                    run = self.runner.run(list(argv), root, TOOLCHAIN_TIMEOUT_SECONDS, log)
                    text = log.read_text(encoding="utf-8", errors="replace").strip()
                    first = text.splitlines()[0][:120] if text else ""
                    self._toolchain[name] = first if run.exit_code == 0 and first else "unavailable"
                workspace.discard("toolchain")
        return self._toolchain

    def _hashes(self, entries: Sequence[str]) -> dict[str, str]:
        """The baseline hash of every lock file. An entry is an exact path or a glob, so one
        policy can name the lock files of any repository ("**/package-lock.json"). An exact path
        that is absent is recorded as "missing"; a glob that matches nothing records nothing."""
        _, workspace = self._ready()
        hashes: dict[str, str] = {}
        tracked: list[str] | None = None
        for entry in entries:
            if not any(char in entry for char in "*?["):
                hashes[entry] = workspace.sha256(entry) or "missing"
                continue
            if tracked is None:
                tracked = workspace.files()
            for path in tracked:
                if path not in hashes and matches(path, (entry,)):
                    hashes[path] = workspace.sha256(path) or "missing"
        return dict(sorted(hashes.items()))

    def _manifest(self, candidate_sha: str | None, test_ids: Sequence[str]) -> str:
        """8.6.3: written before the code it describes is run, and never changed."""
        repo, _ = self._ready()
        assert self.runner is not None and self.policy is not None
        runner = repo.runner
        manifest = ExecutionManifest(
            manifest_id=f"M{len(self.manifests) + 1}",
            ticket_id=self.request.ticket.id,
            repository_id=repo.repository_id,
            base_sha=self.request.base_commit_sha,
            candidate_sha=candidate_sha,
            runner=self.runner.describe(),
            toolchain=self._tool_versions(),
            lock_hashes=self._hashes(repo.lock_files),
            fixture_hashes=self._hashes(repo.fixture_paths),
            dependency_restore=repo.dependency_restore,
            environment_names=self.runner.environment_names(),
            timeouts_seconds={
                "test_file": runner.test_timeout_seconds,
                "suite": runner.suite_timeout_seconds,
                "benchmark": runner.benchmark_timeout_seconds,
            },
            commands={name: list(argv) for name, argv in sorted(repo.recipes.items())},
            expected_test_ids=list(test_ids),
            policy_revision=self.policy.revision,
            created_at=datetime.now(UTC),
        )
        text = manifest.model_dump_json(exclude={"sha256"}, indent=2)
        manifest = manifest.model_copy(update={"sha256": sha256_text(text)})
        self.artifacts.mkdir(parents=True, exist_ok=True)
        with (self.artifacts / f"{manifest.manifest_id}.json").open("x", encoding="utf-8") as out:
            out.write(text)
        self.manifests.append(manifest)
        _log().info(
            "fix_manifest_written",
            manifest_id=manifest.manifest_id,
            manifest_sha256=manifest.sha256,
            candidate_sha=candidate_sha,
            expected_test_ids=list(test_ids),
        )
        return manifest.manifest_id

    def _run(
        self,
        purpose: str,
        tree: Tree,
        recipe: str,
        manifest_id: str,
        test_path: str | None = None,
        test_id: str | None = None,
        expected: ExpectedFailure | None = None,
        overlay: Mapping[str, str] | None = None,
        test_paths: Sequence[str] = (),
    ) -> tuple[Observation, Path]:
        """Run one allowlisted recipe on a fresh export of a tree's commit and record what
        happened. ``overlay`` are files that are not in the commit (the uncommitted reproduction
        test on the baseline)."""
        repo, workspace = self._ready()
        assert self.runner is not None
        execution_id = f"X{len(self.executions) + 1}"
        benchmark = recipe == "benchmark"
        relative = f"{OUTPUT_DIR}/{execution_id}.{'json' if benchmark else 'xml'}"
        commit = self.request.base_commit_sha if tree == "base" else self.candidate_sha
        assert commit is not None
        # Exactly this commit and nothing an earlier execution left behind. The previous export
        # is dropped only now, because its caller may still have read the report from it.
        if self._stage is not None:
            workspace.discard(self._stage)
        self._stage = execution_id
        root = workspace.export(commit, execution_id, tree, overlay)
        output = root / relative
        output.parent.mkdir(exist_ok=True)
        argv = render(
            repo.recipes[recipe],
            {
                "test_path": test_path or "",
                "test_paths": ";".join(test_paths),
                "test_name": PurePosixPath(test_path or "").name.split(".", 1)[0],
                "junit": relative,
                "output": relative,
            },
        )
        runner = repo.runner
        timeout = {
            "test_file": runner.test_timeout_seconds,
            "test_files": runner.suite_timeout_seconds,
            "suite": runner.suite_timeout_seconds,
            "benchmark": runner.benchmark_timeout_seconds,
        }[recipe]
        log = self.artifacts / f"{execution_id}.log"
        remaining = self.settings.max_seconds - (self.clock() - self.started)
        if remaining < MIN_EXECUTION_SECONDS:
            # The run's time budget covers the runner too: nothing is started that cannot end
            # inside it, so a run never outlives the worker's lease.
            run = RunResult(
                datetime.now(UTC), 0, None, True, store_log(log, b"run_time_budget_exhausted")
            )
            self.limitations.append(
                "The run's time budget was used up before every check could be run."
            )
            _log().warning("fix_time_budget_exhausted", execution_id=execution_id)
        else:
            progress.record(
                "sandbox_run",
                "sandbox",
                "started",
                execution_id=execution_id,
                purpose=purpose,
                code="baseline" if tree == "base" else "candidate",
                recipe=recipe,
                test_path=test_path,
            )
            run = self.runner.run(argv, root, min(timeout, remaining), log)
        outcome: Outcome
        if not benchmark:
            outcome, signature = classify(run, parse_report(output), test_id, expected)
        elif run.error is not None:
            outcome, signature = "ENVIRONMENT_ERROR", run.error
        elif run.timed_out:
            outcome, signature = "TIMEOUT", None
        else:
            outcome, signature = (
                ("PASS", None) if run.exit_code == 0 else ("ENVIRONMENT_ERROR", None)
            )
        # Test output is untrusted and may quote a credential.
        signature = redact(signature).text if signature else None
        self.executions.append(
            Execution(
                execution_id=execution_id,
                manifest_id=manifest_id,
                purpose=purpose,  # type: ignore[arg-type]
                code="baseline" if tree == "base" else "candidate",
                commit_sha=commit,
                command=argv,
                started_at=run.started_at,
                duration_ms=run.duration_ms,
                exit_code=run.exit_code,
                timed_out=run.timed_out,
                outcome=outcome,
                test_id=test_id,
                failure_signature=signature,
                log_uri=self._uri(f"{execution_id}.log"),
                log_sha256=run.log_sha256,
            )
        )
        # One line per runner execution. A run the environment broke is a warning; an ordinary
        # pass or fail is per-item detail (LOG_LEVEL=DEBUG). The failure text stays in the run's
        # log file: test output is untrusted and is never copied into the service log.
        broken = outcome in ("ENVIRONMENT_ERROR", "TIMEOUT")
        # The failure text was masked above; the run page shows it as the proof of the failure.
        progress.record(
            "sandbox_run",
            "sandbox",
            "failed" if broken else "done",
            execution_id=execution_id,
            purpose=purpose,
            code="baseline" if tree == "base" else "candidate",
            recipe=recipe,
            test_path=test_path,
            outcome=outcome,
            duration_ms=run.duration_ms,
            failure=signature,
        )
        (_log().warning if broken else _log().debug)(
            "fix_execution",
            execution_id=execution_id,
            manifest_id=manifest_id,
            purpose=purpose,
            code="baseline" if tree == "base" else "candidate",
            commit_sha=commit,
            recipe=recipe,
            test_path=test_path,
            outcome=outcome,
            exit_code=run.exit_code,
            timed_out=run.timed_out,
            runner_error=run.error,
            duration_ms=run.duration_ms,
            log_sha256=run.log_sha256,
        )
        return Observation(execution_id, outcome, signature), output

    def _checked(self, execute: Callable[[], Observation], expectation: str) -> CheckVerdict:
        limits = self._ready()[0].limits
        return run_with_policy(
            execute,
            expectation,  # type: ignore[arg-type]
            limits.flaky_reruns,
            limits.red_confirmations,
            limits.environment_retries,
        )

    @staticmethod
    def _evidence(path: str | None, test_id: str | None, verdict: CheckVerdict) -> CheckEvidence:
        return CheckEvidence(
            test_path=path,
            test_id=test_id,
            outcome=verdict.outcome,
            first_outcome=verdict.first_outcome,
            execution_ids=verdict.execution_ids,
            failure_signature=verdict.signature,
        )

    # ---- DEF-01: reproduce ---------------------------------------------------------------

    def _reproduce(
        self, ticket: TicketText, code: list[CodeFile], files: Sequence[str]
    ) -> TestProposal | None:
        """A test that is red on the baseline for the predicted reason, or None with the reason.

        ``code`` gains the source files the model asked for, if any (see ``_add_requested``), so
        the fix step sees them too.
        """
        repo, workspace = self._ready()
        tests = order_tests(
            [file.path for file in code],
            [p for p in files if is_safe_path(p) and matches(p, repo.test_file_patterns)],
        )
        facts = (
            f"Add the new test file under: {', '.join(repo.new_test_paths)}.",
            f"Test files in this repository match: {', '.join(repo.test_file_patterns)}.",
            f"A test file is run with: {' '.join(repo.recipes['test_file'])}",
            "Existing test files: " + (", ".join(tests[:MAX_LISTED_TESTS]) or "none"),
            *self._lesson_facts(),
        )
        examples = self._test_examples(code, tests)
        test_data = self._test_data(code, {file.path for file in [*code, *examples]})
        context_code = [*code, *examples, *test_data]
        _log().info(
            "fix_test_context",
            example_tests=[file.path for file in examples],
            test_data=[file.path for file in test_data],
        )
        feedback: list[str] = []
        last: CheckVerdict | None = None
        baseline = set(files)
        nearby = self._nearby_files([file.path for file in code], self._eligible(files))

        def propose(shown: Sequence[CodeFile], tier: str | None) -> TestProposal | Declined:
            # The paths of source files that are not shown, nearest first: a model that needs one
            # more file can name a real one instead of guessing (seen live: three of four
            # guessed names matched nothing).
            visible = {file.path for file in shown}
            listed = [path for path in nearby if path not in visible][:MAX_LISTED_FILES]
            context = context_for(ticket.title, ticket.text, facts, shown, feedback, listed)
            return propose_test(
                self.gateway,
                self.ledger,
                context,
                repo,
                baseline,
                tier,
                # The complete file at the baseline: a test may be added to an existing test file.
                lambda path: workspace.read(path, "base"),
            )

        attempts = repo.limits.max_test_attempts
        forgiven = False

        def forgive_on_last(attempt: int) -> None:
            # Seen live (ticket 117279): a sound test was refused on the last attempt only for
            # where it was put, and the run ended BLOCKED. A refused test on the last attempt gets
            # one more, once per run: the rules stay, a slip just does not end the run.
            nonlocal attempts, forgiven
            if not forgiven and attempt == attempts:
                attempts += 1
                forgiven = True

        attempt = 0
        while attempt < attempts:
            attempt += 1
            proposal = propose(context_code, self._tier(attempt))
            if (
                isinstance(proposal, Declined)
                and proposal.code == REPRODUCTION_UNAVAILABLE
                and proposal.needed
            ):
                # The model said which source it is missing. If the pinned tree has it, show it
                # and ask again within this attempt: no test was proposed, so none was rejected.
                # Once per attempt, so the calls stay bounded by max_test_attempts (and the run's
                # model budget); a request that adds nothing is not asked again.
                added = self._add_requested(proposal.needed, code, files)
                if added:
                    # The tests of the code just added: a test of it belongs in its test file,
                    # which must be shown in full to be added to.
                    shown_paths = {file.path for file in [*code, *examples]}
                    their_tests = self._tests_of(added, files, shown_paths)
                    examples = [*examples, *their_tests]
                    shown_paths.update(file.path for file in their_tests)
                    context_code = [
                        *code,
                        *examples,
                        *(file for file in test_data if file.path not in shown_paths),
                    ]
                    if their_tests:
                        _log().info(
                            "fix_requested_tests_shown",
                            test_paths=[file.path for file in their_tests],
                        )
                    feedback.append(
                        "You asked for more source code. Added: "
                        + ", ".join([*added, *(file.path for file in their_tests)])
                        + ". A name that is not in the list of other source files cannot be added."
                    )
                    proposal = propose(context_code, self._tier(attempt))
            if isinstance(proposal, Declined):
                # The code only: an "unavailable" reason is model text and is not logged.
                _log().warning(
                    "fix_reproduction_test_declined",
                    attempt=attempt,
                    reason=proposal.code,
                    model_unavailable=proposal.llm,
                    # Why a test was refused, in VisionIQ's own words (never model text).
                    detail=proposal.detail if proposal.code == TEST_INVALID else None,
                    # A count only: how many source files the model said it was missing.
                    requested_files=len(proposal.needed),
                )
                if proposal.llm:
                    self.reasons.append(proposal.code)
                    if last is None:
                        self.reproduction = Reproduction(
                            reproducibility="INCONCLUSIVE", detail=proposal.detail
                        )
                    break
                if proposal.code == REPRODUCTION_UNAVAILABLE and attempt < attempts:
                    # Seen live: the model answered "cannot be reproduced" and the run ended at
                    # once, with attempts unused. It is asked for another scenario first; the
                    # last attempt's answer stands, and a red is still never invented.
                    feedback.append(
                        f"Attempt {attempt} answered that the defect cannot be reproduced. "
                        "Before giving up, try a different scenario: test the smallest unit that "
                        "shows the reported behaviour (one function or component instead of a "
                        "whole screen or flow), start from another state, or call the code path "
                        "directly, with the mocks and test data shown. Say what you assumed in "
                        "limitations. Answer reproducible=false again only if no such test can be "
                        "written from the files shown."
                    )
                    continue
                if proposal.code == REPRODUCTION_UNAVAILABLE:
                    # 8.6.2: say so and escalate; never invent a red.
                    self.reproduction = Reproduction(
                        reproducibility="UNAVAILABLE", detail=proposal.detail
                    )
                    self.reasons.append(REPRODUCTION_UNAVAILABLE)
                    self.limitations.append(
                        "The defect cannot be reproduced in the sandbox and needs an engineer: "
                        + proposal.detail
                    )
                    return None
                self.attempts.append(
                    Attempt(
                        iteration=attempt,
                        stage="reproduction_test",
                        result="test_rejected",
                        detail=proposal.detail,
                    )
                )
                feedback.append(f"Attempt {attempt} was not run: {proposal.detail}")
                unseen = proposal.existing_test
                if unseen and all(file.path != unseen for file in context_code):
                    # The proposal was written at the path of a test file that exists but was
                    # not shown: show it, so the next attempt can add to it line for line.
                    content = workspace.read(unseen, "base")
                    limit = repo.limits.max_file_bytes
                    if content is not None and len(content.encode("utf-8")) <= limit:
                        shown_test = CodeFile(path=unseen, content=content)
                        examples = [*examples, shown_test]
                        context_code = [*context_code, shown_test]
                        _log().info("fix_requested_tests_shown", test_paths=[unseen])
                        feedback.append(
                            f"{unseen} already exists and is now shown in full. Add your test to "
                            "it and return the complete file with every existing line unchanged, "
                            "or choose a path that does not exist."
                        )
                forgive_on_last(attempt)
                continue
            home = self._home_test_file(proposal, code, files)
            if home is not None:
                # A test of code that already has a test file belongs in that file. The file is
                # shown, so the next attempt can add the test to it.
                detail = (
                    f"The code this test exercises already has a test file: {home.path}. Add the "
                    "test to that file (shown in full): return the complete file in "
                    "test_content with every existing line unchanged and your test added at the "
                    "end, and use that path as test_path."
                )
                _log().warning(
                    "fix_reproduction_test_declined",
                    attempt=attempt,
                    reason=TEST_INVALID,
                    model_unavailable=False,
                    detail=detail,
                )
                self.attempts.append(
                    Attempt(
                        iteration=attempt,
                        stage="reproduction_test",
                        result="test_rejected",
                        detail=detail,
                    )
                )
                feedback.append(f"Attempt {attempt} was not run: {detail}")
                context_code = [*(f for f in context_code if f.path != home.path), home]
                forgive_on_last(attempt)
                continue
            self.generation.update(
                test_provider=proposal.result.provider,
                test_prompt_version=proposal.result.prompt_template_version,
            )
            manifest = self._manifest(None, [proposal.test_id])
            # The test is not part of the baseline commit: it is laid over each export of it. The
            # baseline tree itself is never written to.
            last = self._checked(
                lambda p=proposal, m=manifest: self._run(
                    "reproduction",
                    "base",
                    "test_file",
                    m,
                    p.path,
                    p.test_id,
                    p.expected,
                    {p.path: p.content},
                )[0],
                "red",
            )
            outcome = last.outcome
            self.reproduction = Reproduction(
                reproducibility=_REPRODUCIBILITY.get(outcome, "INCONCLUSIVE"),
                test=GeneratedTest(
                    path=proposal.path,
                    test_id=proposal.test_id,
                    sha256=sha256_text(proposal.content),
                    content=proposal.content,
                    rationale=proposal.rationale,
                    change="modified" if proposal.existing else "added",
                ),
                expected_failure=proposal.expected,
                evidence=self._evidence(proposal.path, proposal.test_id, last),
                detail=f"The test ended {outcome} on the unchanged baseline.",
            )
            self.attempts.append(
                Attempt(
                    iteration=attempt,
                    stage="reproduction_test",
                    result=outcome.lower(),
                    detail=last.signature or "",
                )
            )
            self.limitations.extend(proposal.limitations)
            reproduced = outcome == "FAIL_TARGET_SIGNATURE"
            progress.record(
                "test_checked",
                "sandbox",
                "done" if reproduced else "failed",
                attempt=attempt,
                test_path=proposal.path,
                test_id=proposal.test_id,
                outcome=outcome,
                execution_ids=list(last.execution_ids),
            )
            (_log().info if reproduced else _log().warning)(
                "fix_reproduction_attempt",
                attempt=attempt,
                test_path=proposal.path,
                test_id=proposal.test_id,
                uncovered_scenarios=len(proposal.uncovered),
                outcome=outcome,
                first_outcome=last.first_outcome,
                reproducibility=self.reproduction.reproducibility,
                execution_ids=last.execution_ids,
            )
            if outcome == "FAIL_TARGET_SIGNATURE":
                self.indirect_test = not proposal.direct
                self.uncovered_scenarios = proposal.uncovered
                self.fallback_answers["reproduction test"] = self._fallback(proposal.result)
                return proposal
            if outcome in ("FLAKY", "TIMEOUT"):
                break  # another test would not make this one trustworthy
            if outcome == "ENVIRONMENT_ERROR" and last.signature in _ROOM_ERRORS:
                # The test room itself could not run (the runner already retried the launch):
                # another test from the model would meet the same room, at the cost of a call.
                break
            stable = len(last.execution_ids) > 1 and last.first_outcome == outcome
            if (
                outcome == "FAIL_DIFFERENT_SIGNATURE"
                and stable
                and last.signature
                and _ASSERTION_FAILURE.search(last.signature)
            ):
                # Seen live: a test showed the defect (an assertion, the same on every run) but its
                # predicted wording differed, and the model, told only to match its prediction,
                # wrote another test. It may keep the test: the corrected prediction is then
                # checked against a fresh run like any other, so nothing is accepted unrun.
                # The test is given back to the model (each attempt starts without the earlier
                # one, so it could not return unchanged what it no longer saw), and the feedback
                # names the predicted texts that were not in the failure.
                context_code = [
                    *(file for file in context_code if file.path != proposal.path),
                    CodeFile(path=proposal.path, content=proposal.content),
                ]
                absent = [
                    text
                    for text in proposal.expected.message_contains
                    if text.lower() not in last.signature.lower()
                ]
                feedback.append(
                    f"Attempt {attempt} ran on the current code and failed the same way on every "
                    f"run: {last.signature}. "
                    + (
                        "These predicted texts were not in that failure: "
                        + ", ".join(f'"{text}"' for text in absent)
                        + ". "
                        if absent
                        else ""
                    )
                    + "If this failure IS the defect the ticket reports, return that test "
                    f"unchanged: it is shown as file:{proposal.path} (test_id: "
                    f"{proposal.test_id}). Copy its test_path, test_id and test_content exactly, "
                    "and in expected_failure use only text that appears in the failure above; it "
                    "will be run again. If it is not the reported defect, write a different test."
                )
            else:
                feedback.append(
                    f"Attempt {attempt} ran on the current code and ended {outcome}"
                    + (f": {last.signature}" if last.signature else "")
                    + ". The test must fail with the failure you predict."
                )
        if last is not None:
            self.reasons.append(_REPRODUCTION_REASON.get(last.outcome, "reproduction_inconclusive"))
        elif not self.reasons:
            self.reasons.append(TEST_INVALID)
        progress.record(
            "not_reproduced",
            "intelligence",
            "failed",
            reproducibility=self.reproduction.reproducibility,
            reason_codes=list(self.reasons),
        )
        _log().warning(
            "fix_not_reproduced",
            reproducibility=self.reproduction.reproducibility,
            reason_codes=self.reasons,
        )
        self.limitations.append(
            "The defect was not reproduced, so no fix was attempted. It needs an engineer."
        )
        return None

    # ---- DEF-02 to DEF-04: fix and verify ------------------------------------------------

    def _fix(
        self,
        ticket: TicketText,
        code: Sequence[CodeFile],
        files: Sequence[str],
        test: TestProposal,
    ) -> Verdict:
        repo, workspace = self._ready()
        limits = repo.limits
        baseline = set(files)
        shown = {file.path for file in code if not file.truncated}
        facts = (
            f"The failing test is {test.test_id} in {test.path}. It must pass unchanged.",
            f"Only files under these paths may be changed: {', '.join(repo.writable_paths)}.",
            "A file marked [file truncated] is shown for context only and may not be edited.",
            *self._lesson_facts(),
        )
        # A: the existing tests of this code, read only, before any fix is written. Seen live: a
        # fix broke the screen's own test three times over, because the model never saw it.
        existing = self._existing_tests(code, files, test.path)
        if existing:
            facts = (
                *facts,
                "These existing tests of this code are shown read only: "
                + ", ".join(file.path for file in existing)
                + ". Keep them passing, unless one expects the behaviour the ticket reports as a "
                "defect: then fix the defect and list that test in conflicting_tests.",
            )
            _log().info("fix_existing_tests_shown", paths=[file.path for file in existing])
        context_code = [*code, CodeFile(path=test.path, content=test.content), *existing]
        red = self.reproduction.evidence.failure_signature if self.reproduction.evidence else None
        feedback = [f"On the current code the test fails with: {red}"] if red else []
        tested = False
        challenged: set[str] = set()

        def read_baseline(path: str) -> str | None:
            return workspace.read(path, "base")

        def read_start(path: str) -> str | None:
            # The file as the fix starts from it: the new test is already in its own file.
            return test.content if path == test.path else read_baseline(path)

        for iteration in range(1, limits.max_fix_iterations + 1):
            proposal = propose_patch(
                self.gateway,
                self.ledger,
                context_for(ticket.title, ticket.text, facts, context_code, feedback),
                self._tier(iteration),
                read_start,
            )
            if isinstance(proposal, Declined) and proposal.code == PATCH_EDIT_INVALID:
                # The model's own slip, not the run's: it is told which edit did not match.
                _log().warning("fix_patch_declined", iteration=iteration, reason=proposal.code)
                self._attempt(iteration, PATCH_EDIT_INVALID, proposal.detail)
                feedback.append(f"Attempt {iteration} could not be applied: {proposal.detail}.")
                continue
            if isinstance(proposal, Declined):
                _log().warning("fix_patch_declined", iteration=iteration, reason=proposal.code)
                self.reasons.append(proposal.code)
                self.limitations.append(
                    "No model could be asked for a fix (or the model budget was used up), so "
                    "the run stopped. The result is not green."
                )
                return "FAIL" if tested else "INCONCLUSIVE"
            self.generation.update(
                fix_provider=proposal.result.provider,
                fix_model_id=proposal.result.model_version or proposal.result.model_id,
                fix_prompt_version=proposal.result.prompt_template_version,
            )
            self.fallback_answers["fix"] = self._fallback(proposal.result)
            checked = guardrails.check(
                proposal.changes, repo, read_baseline, test.path, shown, baseline
            )
            paths = [file.path for file in checked.files]
            self._clear_candidate()
            self.patch = Patch(
                iteration=iteration,
                files=list(checked.files),
                diff=_proposal_diff(proposal.changes, paths, read_baseline)[:MAX_DIFF_CHARS],
                cause=proposal.cause,
                summary=proposal.summary,
                policy_status=checked.status,
                findings=list(checked.findings),
            )
            # S11-06: which rules the proposal hit. Rule codes and paths; never the change itself.
            progress.record(
                "fix_checked",
                "intelligence",
                "done" if checked.status == "PASS" else "failed",
                iteration=iteration,
                policy_status=checked.status,
                files=paths,
            )
            (_log().info if checked.status == "PASS" else _log().warning)(
                "fix_patch_checked",
                iteration=iteration,
                policy_status=checked.status,
                files=paths,
                changed_lines=sum(f.added_lines + f.removed_lines for f in checked.files),
                findings=[
                    {"code": f.code, "severity": f.severity, "path": f.path}
                    for f in checked.findings
                ],
            )
            if checked.status == "BLOCKED":
                self._attempt(iteration, "patch_rejected", checked.feedback())
                feedback.append(
                    f"Attempt {iteration} was rejected by the repository's policy and not run: "
                    f"{checked.feedback()}"
                )
                continue
            only_size = all(f.code == "patch_too_broad" for f in checked.findings)
            if (
                checked.status == "REVIEW_REQUIRED"
                and only_size
                and iteration < limits.max_fix_iterations
            ):
                # Seen live (ticket 117278): a few changed lines came back as a whole file
                # rewritten, 1,292 lines, and the run stopped. Size alone is asked again, smaller;
                # a sensitive area or a secret still stops the run at once.
                self._attempt(iteration, "patch_too_broad", checked.feedback())
                feedback.append(
                    f"Attempt {iteration} was not run: {checked.feedback()}. Change only the lines "
                    "the fix needs, keep every other line and the file's formatting exactly as it "
                    "is, and leave out anything the ticket does not report."
                )
                continue
            if checked.status == "REVIEW_REQUIRED":
                # 8.6.4: stopped for an engineer whatever the size of the change. Not run.
                self._attempt(iteration, "needs_engineer_review", checked.feedback())
                self.reasons.append(NEEDS_ENGINEER_REVIEW)
                self.limitations.append(
                    "The proposed change needs an engineer's review before it may be applied "
                    f"or run: {checked.feedback()}."
                )
                return "NEEDS_REVIEW"

            accepted = self._accepted_updates(proposal, test, challenged, context_code)
            if isinstance(accepted, str):
                self._attempt(iteration, "test_update_rejected", accepted)
                feedback.append(
                    f"Attempt {iteration}: the updated tests were rejected and not run "
                    f"({accepted}). Change only the assertions that expect the reported defect, "
                    "and keep the new failing test unchanged."
                )
                continue
            if accepted:
                self.patch = self.patch.model_copy(update={"files": [*self.patch.files, *accepted]})

            try:
                sha = self._commit(
                    ticket,
                    test,
                    [
                        *proposal.changes,
                        *(guardrails.ProposedChange(f.path, f.content) for f in accepted),
                    ],
                    proposal.summary,
                )
            except (OSError, WorkspaceError) as error:
                if isinstance(error, WorkspaceError) and error.code == "git_unavailable":
                    raise  # infrastructure: the worker retries the run
                # The proposal itself cannot be applied (a path under a file, nothing to commit).
                # That is the proposal's fault, not the run's: the model may try again.
                self._attempt(iteration, "patch_not_applicable", "The change could not be applied.")
                feedback.append(
                    f"Attempt {iteration} could not be applied to the repository and was not run."
                )
                continue
            diff = workspace.diff(sha, [*paths, *(f.path for f in accepted if f.path not in paths)])
            branch = self._branch()
            bundle = self.artifacts / "candidate.bundle"
            bundle.unlink(missing_ok=True)
            self.patch = self.patch.model_copy(
                update={
                    "candidate_sha": sha,
                    "tree_sha": workspace.tree_sha(sha),
                    "branch": branch,
                    "bundle_sha256": workspace.bundle(bundle, branch),
                    "bundle_uri": self._uri("candidate.bundle"),
                    "diff": diff[:MAX_DIFF_CHARS],
                    "diff_truncated": len(diff) > MAX_DIFF_CHARS,
                }
            )
            progress.record("fix_committed", "intelligence", iteration=iteration, files=paths)
            _log().info(
                "fix_candidate_committed",
                iteration=iteration,
                candidate_sha=sha,
                tree_sha=self.patch.tree_sha,
                branch=branch,
                bundle_sha256=self.patch.bundle_sha256,
            )
            manifest = self._manifest(sha, [test.test_id])
            verdict = self._checked(
                lambda m=manifest: self._run(
                    "candidate", "candidate", "test_file", m, test.path, test.test_id, test.expected
                )[0],
                "green",
            )
            self.candidate_test = self._evidence(test.path, test.test_id, verdict)
            progress.record(
                "fix_tested",
                "sandbox",
                "done" if verdict.outcome == "PASS" else "failed",
                iteration=iteration,
                test_id=test.test_id,
                outcome=verdict.outcome,
                execution_ids=list(verdict.execution_ids),
            )
            (_log().info if verdict.outcome == "PASS" else _log().warning)(
                "fix_candidate_tested",
                iteration=iteration,
                candidate_sha=sha,
                test_id=test.test_id,
                outcome=verdict.outcome,
                first_outcome=verdict.first_outcome,
                execution_ids=verdict.execution_ids,
            )
            if verdict.outcome != "PASS":
                self._attempt(
                    iteration, f"candidate_test_{verdict.outcome.lower()}", verdict.signature or ""
                )
                if verdict.outcome in _FAILED:
                    tested = True
                    feedback.append(
                        f"Attempt {iteration} ({proposal.summary or 'no summary'}) did not make "
                        f"the test pass: {verdict.signature}"
                    )
                    continue
                self.reasons.append(CANDIDATE_TEST_INCONCLUSIVE)
                self.limitations.append(
                    f"The test ended {verdict.outcome} on the candidate, so the fix is unproven."
                )
                return "INCONCLUSIVE"

            self.test_updates = []
            unproven = self._prove_updates(accepted, test, manifest, proposal) if accepted else None
            if unproven:
                tested = True
                self._attempt(iteration, "test_update_not_proven", unproven)
                feedback.append(
                    f"Attempt {iteration}: {unproven} An updated assertion must state what the "
                    "ticket asks for, so it fails on the current code and passes with the fix."
                )
                continue

            # DEF-04: a fix that passes the new test but breaks an old one stops here.
            self.regression = self._replay(ticket, paths, baseline, test.path, manifest)
            replayed = self.regression.tests
            progress.record(
                "regression_checked",
                "sandbox",
                "done" if self.regression.status in ("PASS", "NOT_FOUND") else "failed",
                iteration=iteration,
                outcome=self.regression.status,
                tests=len(replayed),
            )
            (_log().info if self.regression.status in ("PASS", "NOT_FOUND") else _log().warning)(
                "fix_regression_replayed",
                iteration=iteration,
                status=self.regression.status,
                historical_found=self.regression.historical_found,
                tests=len(replayed),
                unavailable=sum(1 for item in replayed if item.availability == "UNAVAILABLE"),
                not_passing=[item.test_path for item in replayed if item.outcome != "PASS"],
            )
            self.contradicted = self._contradicted(proposal)
            unchecked = [item for item in self.contradicted if item[0] not in challenged]
            if unchecked and iteration < limits.max_fix_iterations:
                # Seen live: the model named an existing test as expecting the defect, but the test
                # checked another case and the fix was simply too broad. A claim is checked once:
                # the test is shown, the model reconsiders, and a narrower fix must still pass the
                # new test, so a fix bent around the defect cannot pass. Named again, it is kept.
                challenged.update(path for path, _, _ in unchecked)
                details = "; ".join(f"{path}: {failure}" for path, _, failure in unchecked)
                self._attempt(iteration, "existing_tests_challenged", details)
                feedback.append(
                    f"Attempt {iteration} made the new test pass, but these existing tests now "
                    f"fail: {details}. You listed them as expecting the reported defect. Read what "
                    "each one asserts. If it checks a case the ticket does not report as wrong, "
                    "the change is too broad: narrow it so these tests keep passing and the new "
                    "test still passes. Only a test that asserts exactly the reported defect may "
                    "be listed in conflicting_tests again; then also return its file in "
                    "test_updates, with only the assertions that expect the defect changed to what "
                    "the ticket asks for."
                )
                shown_paths = {file.path for file in context_code}
                context_code.extend(
                    self._read([path for path, _, _ in unchecked if path not in shown_paths])
                )
                self.contradicted = []
                continue
            if self.contradicted:
                # Not a regression to repair: the tests that fail were named with the fix, before
                # anything ran, as expecting the defect. It is reported, never called green.
                paths = ", ".join(path for path, _, _ in self.contradicted)
                self.regression = self.regression.model_copy(
                    update={
                        "status": "INCONCLUSIVE",
                        "detail": f"{len(self.contradicted)} existing test(s) fail with the fix "
                        f"and are stated to expect the reported defect: {paths}.",
                    }
                )
                _log().warning("fix_existing_test_contradicts_ticket", tests=paths)
            if self.regression.status == "FAIL":
                tested = True
                self._attempt(iteration, REGRESSION_FAILED, self.regression.detail)
                broken = [
                    f"{item.test_path}: {item.failure_signature}"
                    for item in self.regression.tests
                    if item.outcome in _FAILED and item.baseline_outcome == "PASS"
                ]
                feedback.append(
                    f"Attempt {iteration} made the test pass but broke tests that passed "
                    f"before: {'; '.join(broken[:3])}"
                )
                # C: show the broken tests themselves (read only), not just their names.
                shown_paths = {file.path for file in context_code}
                missing = [
                    item.test_path
                    for item in self.regression.tests
                    if item.outcome in _FAILED
                    and item.baseline_outcome == "PASS"
                    and item.test_path not in shown_paths
                ]
                context_code.extend(self._read(missing[:MAX_EXISTING_TESTS]))
                continue
            suite_status = self._suite(manifest)
            if suite_status == "FAIL" and self.contradicted and self.suite is not None:
                # The suite holds the tests named as expecting the defect, so it fails with them.
                # That is no reason for a repair round; what else fails in it was not separated.
                suite_status = "INCONCLUSIVE"
                self.suite = self.suite.model_copy(update={"outcome": "INCONCLUSIVE"})
                self.limitations.append(
                    "The project's suite fails with this fix. It contains the existing test(s) "
                    "named as expecting the defect; whether anything else in it fails was not "
                    "separated."
                )
            if suite_status == "FAIL":
                tested = True
                signature = self.suite.failure_signature if self.suite else None
                self._attempt(iteration, SUITE_FAILED, signature or "")
                feedback.append(
                    f"Attempt {iteration} made the test pass but broke the project's suite: "
                    f"{signature}"
                )
                continue
            self.performance = self._measure(paths, manifest)
            measured = self.performance
            (
                _log().info
                if measured.status in ("NO_REGRESSION_DEMONSTRATED", "NOT_MEASURED")
                else _log().warning
            )(
                "fix_performance_measured",
                status=measured.status,
                pairs=measured.pairs,
                metric=measured.metric,
                change_percent=measured.change_percent,
                noise_percent=measured.noise_percent,
                threshold_percent=measured.threshold_percent,
            )
            self._attempt(iteration, "candidate_accepted", "")
            return self._settle()

        _log().warning("fix_budget_exhausted", iterations=limits.max_fix_iterations)
        self.reasons.append(BUDGET_EXHAUSTED)
        if self.regression.status == "FAIL":
            self.reasons.append(REGRESSION_FAILED)
        elif self.suite is not None and self.suite.outcome in _FAILED:
            self.reasons.append(SUITE_FAILED)
        elif self.candidate_test is not None and self.candidate_test.outcome in _FAILED:
            self.reasons.append(CANDIDATE_TEST_FAILED)
        self.limitations.append(
            f"No candidate passed every check within {limits.max_fix_iterations} iteration(s). "
            "The result is not green."
        )
        return "FAIL" if tested else "INCONCLUSIVE"

    def _attempt(self, iteration: int, result: str, detail: str) -> None:
        self.attempts.append(
            Attempt(
                iteration=iteration,
                stage="patch",
                candidate_sha=self.candidate_sha,
                result=result,
                detail=detail[:600],
            )
        )
        accepted = result == "candidate_accepted"
        (_log().info if accepted else _log().warning)(
            "fix_iteration_ended",
            iteration=iteration,
            result=result,
            candidate_sha=self.candidate_sha,
        )

    def _branch(self) -> str:
        ticket = re.sub(r"[^A-Za-z0-9_-]", "-", self.request.ticket.id)[:40]
        return f"visioniq/fix/{ticket}-{self.request.run_id.hex[:8]}"

    def _commit(
        self,
        ticket: TicketText,
        test: TestProposal,
        changes: Sequence[guardrails.ProposedChange],
        summary: str,
    ) -> str:
        """Baseline + the reproduction test + the change, as one commit on the run's branch."""
        _, workspace = self._ready()
        workspace.reset_candidate()
        workspace.write("candidate", test.path, test.content)
        for change in changes:
            workspace.write("candidate", change.path, change.content)
        message = "\n".join(
            [
                _subject(f"Fix #{self.request.ticket.id}: {ticket.title or summary}"),
                "",
                *textwrap.wrap(" ".join(summary.split()), 72),
                "",
                "Changed:",
                *(f"- {change.path}" for change in changes),
                "",
                f"Reproduction test: {test.path}",
                f"  {test.test_id}",
                f"Baseline: {self.request.base_commit_sha}",
                f"Proposed by VisionIQ (run {self.request.run_id}); not reviewed.",
                "",
            ]
        )
        self.candidate_sha = workspace.commit_candidate(self._branch(), message)
        return self.candidate_sha

    def _replay(
        self,
        ticket: TicketText,
        changed: Sequence[str],
        baseline: Collection[str],
        reproduction_test: str,
        manifest: str,
    ) -> Regression:
        """S11-08 / S11-09: run the area's old tests on the candidate."""
        repo, _ = self._ready()
        # Full paths, not file names: a fix elsewhere that touched a file of the same name is
        # not history of this area.
        fixes = self.sources.historical_fixes(ticket, list(changed))
        found = regression_rules.discover(
            fixes, baseline, changed, repo, exclude={reproduction_test}, limit=False
        )
        if reproduction_test in baseline:
            # The new test was added to an existing test file: the tests that were already in
            # that file are replayed first, whatever else is found. On the baseline that file
            # is the original one, so a test of it that the change broke shows as broken.
            found.insert(
                0,
                regression_rules.RegressionCandidate(
                    test_path=reproduction_test,
                    tier="explicit",
                    discovery_method=HOME_TEST_FILE,
                    ticket_id=None,
                    fix_reference=None,
                    available=True,
                ),
            )
        found += self._tests_of_users(found, changed, baseline, reproduction_test)
        candidates = self._related_tests(ticket, found, changed)
        tests: list[RegressionTest] = []
        batch, attributed = self._batch(candidates, manifest)
        for candidate in candidates:
            common = {
                "test_path": candidate.test_path,
                "tier": candidate.tier,
                "discovery_method": candidate.discovery_method,
                "ticket_id": candidate.ticket_id,
                "fix_reference": candidate.fix_reference,
            }
            if not candidate.available or not is_safe_path(candidate.test_path):
                tests.append(
                    RegressionTest(availability="UNAVAILABLE", outcome="UNAVAILABLE", **common)
                )
                continue
            if batch is not None:
                # Every test of the batch passed in that one run: it stands for each of them.
                tests.append(
                    RegressionTest(
                        availability="AVAILABLE",
                        outcome="PASS",
                        execution_ids=[batch],
                        **common,
                    )
                )
                continue
            if attributed is not None and candidate.test_path in attributed:
                # Told apart case by case from the run of all of them, on the fix and on the
                # original code: no run of its own.
                tests.append(
                    RegressionTest(
                        availability="AVAILABLE", **attributed[candidate.test_path], **common
                    )
                )
                continue
            verdict = self._checked(
                lambda c=candidate: self._run(
                    "regression", "candidate", "test_file", manifest, c.test_path
                )[0],
                "green",
            )
            ids = verdict.execution_ids
            baseline_outcome: Outcome | None = None
            if verdict.outcome in _FAILED:
                # Was it already failing before the change? Then the change did not break it.
                before = self._baseline_file(candidate.test_path, manifest)
                baseline_outcome = before.outcome
                ids.append(before.execution_id)
            tests.append(
                RegressionTest(
                    availability="AVAILABLE",
                    outcome=verdict.outcome,
                    baseline_outcome=baseline_outcome,
                    execution_ids=ids,
                    failure_signature=verdict.signature,
                    **common,
                )
            )
        return regression_rules.summarize(tests)

    def _tests_of_users(
        self,
        found: Sequence[regression_rules.RegressionCandidate],
        changed: Sequence[str],
        baseline: Collection[str],
        reproduction_test: str,
    ) -> list[regression_rules.RegressionCandidate]:
        """Tests of the code that uses the changed files: the screen that renders a changed
        component, the class that calls a changed service. They exercise the change through
        its users, whatever the history says."""
        repo, workspace = self._ready()
        known = {candidate.test_path for candidate in found} | {reproduction_test}
        tests = [path for path in baseline if matches(path, repo.test_file_patterns)]
        added: list[regression_rules.RegressionCandidate] = []
        for path in changed:
            name = regression_rules.stem(path)
            if len(name) < MIN_REFERENCE_NAME or name in GENERIC_NAMES:
                continue
            users = [
                user
                for user in workspace.referrers(PurePosixPath(path).name.split(".", 1)[0])
                if user != path
                and regression_rules.is_code(user)
                and not matches(user, repo.test_file_patterns)
            ]
            if len(users) > MAX_REFERRERS:
                continue  # a name that many files use says little about this change
            for user in users:
                subject = regression_rules.stem(user)
                for test in tests:
                    if (
                        test not in known
                        and regression_rules.stem(test) == subject
                        and _kind(test) == _kind(user)
                        and is_safe_path(test)
                    ):
                        known.add(test)
                        added.append(
                            regression_rules.RegressionCandidate(
                                test_path=test,
                                tier="inferred",
                                discovery_method=USER_TEST,
                                ticket_id=None,
                                fix_reference=None,
                                available=True,
                            )
                        )
        return added

    def _related_tests(
        self,
        ticket: TicketText,
        found: Sequence[regression_rules.RegressionCandidate],
        changed: Sequence[str],
    ) -> list[regression_rules.RegressionCandidate]:
        """The candidates to run: always the tests of the changed files and the file the new
        test joined; of the rest, the ones a model judges related to this change. A test only
        changed together with these files in a past fix may test something else entirely.
        Without a model, the rules' order and the limit decide, as before."""
        repo, workspace = self._ready()
        limit = repo.limits.max_regression_tests
        subjects = {regression_rules.stem(path) for path in changed}
        must = [
            c
            for c in found
            if c.discovery_method == HOME_TEST_FILE
            or regression_rules.stem(c.test_path) in subjects
        ]
        rest = [c for c in found if c not in must]
        optional = [c for c in rest if c.available]  # a model only chooses among runnable ones
        room = limit - len(must)
        picked = None
        if room > 0 and optional:
            choices = []
            for candidate in optional:
                content = workspace.read(
                    candidate.test_path, "base", limit=repo.limits.max_file_bytes
                )
                names = [
                    next(group for group in match.groups() if group)
                    for match in _TEST_NAMES.finditer(content or "")
                ][:MAX_TEST_NAMES]
                found_by = candidate.discovery_method.replace("_", " ")
                choices.append(
                    f"{candidate.test_path} | found as: {found_by} | tests: "
                    + ("; ".join(names) if names else "(names not read)")
                )
            patch = self.patch
            facts = [
                "Changed files: " + ", ".join(changed) + ".",
                *([f"Cause of the defect: {patch.cause}"] if patch and patch.cause else []),
                *([f"The change: {patch.summary}"] if patch and patch.summary else []),
            ]
            context = context_for(ticket.title, ticket.text, facts, (), (), choices)
            picked = select(
                self.gateway,
                self.ledger,
                TaskKind.TEST_SELECTION,
                context,
                {candidate.test_path for candidate in optional},
                room,
            )
        if picked is None:
            chosen = [*must, *rest][:limit]
            left = len(must) + len(rest) - len(chosen)
            if left > 0:
                self.limitations.append(
                    f"{left} more regression test(s) of this area were found but not run (the "
                    f"limit is {limit})."
                )
            return chosen
        order = [path for path, _ in picked]
        related = sorted(
            (c for c in optional if c.test_path in order), key=lambda c: order.index(c.test_path)
        )
        _log().info(
            "fix_related_tests_selected",
            kept=[c.test_path for c in must],
            picked=order,
            reasons=[reason for _, reason in picked],
            not_related=len(optional) - len(related),
        )
        if len(optional) > len(related):
            self.limitations.append(
                f"{len(optional) - len(related)} other candidate test(s) were judged unrelated to "
                "this change by a model and not run."
            )
        return [*must, *related][:limit]

    def _batch(
        self, candidates: Sequence[regression_rules.RegressionCandidate], manifest: str
    ) -> tuple[str | None, dict[str, dict[str, Any]] | None]:
        """One run of all the candidate tests, when the policy has a test_files recipe. Returns
        the run's id when every test in it passed; else, when its report tells which file each
        failing case is in, each file's result (compared with the same run on the original code);
        else (None, None) and each test is run alone, as before.

        Seen live: one attempt took about six sandbox runs, each failing file re-run alone on the
        fix (with reruns) and on the original code. Case by case it takes one, plus one run on the
        original code per run of the pipeline, plus one rerun when something looks broken."""
        repo, _ = self._ready()
        paths = [c.test_path for c in candidates if c.available and is_safe_path(c.test_path)]
        if "test_files" not in repo.recipes or len(paths) < 2:
            return None, None
        observed, report = self._run(
            "regression", "candidate", "test_files", manifest, test_paths=paths
        )
        cases = parse_report(report) or []  # read now: the next run removes this export
        passed = observed.outcome == "PASS"
        (_log().info if passed else _log().warning)(
            "fix_regression_batch_run",
            execution_id=observed.execution_id,
            tests=len(paths),
            outcome=observed.outcome,
        )
        if passed:
            return observed.execution_id, None
        if observed.outcome not in _FAILED or not cases:
            return None, None
        return None, self._attribute(paths, cases, observed.execution_id, manifest)

    def _attribute(
        self, paths: Sequence[str], cases: Sequence[Case], run_id: str, manifest: str
    ) -> dict[str, dict[str, Any]] | None:
        """Each test file's result from one run of all of them on the fix: a file whose failing
        cases passed on the original code is broken by the fix (confirmed by one rerun, so a flaky
        case is not called broken); one whose cases failed there too was failing already. None
        when a failing case cannot be tied to exactly one file."""

        def key(case: Case) -> tuple[str, str]:
            return case.classname, case.name

        failing: dict[str, list[Case]] = {}
        for case in cases:
            if case.status not in ("failed", "error"):
                continue
            owner = _case_owner(case, paths)
            if owner is None:
                _log().info("fix_regression_cases_unattributed", tests=len(paths))
                return None
            failing.setdefault(owner, []).append(case)
        before = self._baseline_batch(paths, manifest)
        if before is None:
            return None
        before_id, before_cases = before
        was_failing = {key(case) for case in before_cases if case.status in ("failed", "error")}
        broken = {
            path: [case for case in found if key(case) not in was_failing]
            for path, found in failing.items()
        }
        still: set[tuple[str, str]] | None = None
        again_id: str | None = None
        if any(broken.values()):
            again, report = self._run(
                "regression", "candidate", "test_files", manifest, test_paths=list(paths)
            )
            again_id = again.execution_id
            still = {
                key(case)
                for case in parse_report(report) or []
                if case.status in ("failed", "error")
            }
        results: dict[str, dict[str, Any]] = {}
        for path in paths:
            found = failing.get(path, [])
            if not found:
                results[path] = {"outcome": "PASS", "execution_ids": [run_id]}
                continue
            confirmed = [c for c in broken.get(path, []) if still is None or key(c) in still]
            flaky = bool(broken.get(path)) and not confirmed and len(found) == len(broken[path])
            ids = [run_id, before_id, *([again_id] if again_id and broken.get(path) else [])]
            first = (confirmed or found)[0]
            results[path] = {
                "outcome": "FLAKY" if flaky else "FAIL_DIFFERENT_SIGNATURE",
                "baseline_outcome": "PASS" if confirmed else "FAIL_DIFFERENT_SIGNATURE",
                "execution_ids": ids,
                "failure_signature": redact(case_signature(first)).text,
            }
        _log().info(
            "fix_regression_cases_compared",
            broken=sorted(
                path for path, result in results.items() if result.get("baseline_outcome") == "PASS"
            ),
            runs=2 if again_id else 1,
        )
        return results

    def _baseline_batch(self, paths: Sequence[str], manifest: str) -> tuple[str, list[Case]] | None:
        """The same tests run together on the original code, once per set of files."""
        key = tuple(sorted(paths))
        if key not in self._baseline_batches:
            observed, report = self._run(
                "regression", "base", "test_files", manifest, test_paths=list(paths)
            )
            cases = parse_report(report)
            self._baseline_batches[key] = (
                (observed.execution_id, cases)
                if cases and observed.outcome in ("PASS", *_FAILED)
                else None
            )
        return self._baseline_batches[key]

    def _baseline_file(self, test_path: str, manifest: str) -> Observation:
        """One test file on the original code, run once per pipeline run and reused."""
        if test_path not in self._baseline_files:
            observed, _ = self._run("regression", "base", "test_file", manifest, test_path)
            self._baseline_files[test_path] = observed
        return self._baseline_files[test_path]

    def _suite(self, manifest: str) -> str | None:
        """S11-10 in the sandbox: the project's whole suite on the candidate, the way an engineer
        runs every test before raising a PR. Compared test by test with the original code: only
        a test that passed there and fails with the fix, again on a rerun, is broken by it. Tests
        that were failing already are listed, not held against the fix."""
        repo, _ = self._ready()
        if "suite" not in repo.recipes:
            return None
        observed, report = self._run("suite", "candidate", "suite", manifest)
        cases = parse_report(report) or []
        ids = [observed.execution_id]
        outcome: Outcome = observed.outcome
        signature = observed.signature
        broken: list[Case] = []
        already: list[Case] = []
        if outcome in _FAILED and cases:
            outcome, signature, broken, already = self._suite_cases(cases, ids, manifest)
        elif outcome in _FAILED:
            before, _ = self._run("suite", "base", "suite", manifest)
            ids.append(before.execution_id)
            if before.outcome != "PASS":
                outcome = "INCONCLUSIVE"  # the suite was not passing before the change either
        if already:
            names = ", ".join(_case_name(case) for case in already[:5])
            more = f" and {len(already) - 5} more" if len(already) > 5 else ""
            line = (
                f"{len(already)} test(s) of the project's suite already failed on the code before "
                f"the fix and still fail; they are not counted against it: {names}{more}."
            )
            if line not in self.limitations:
                self.limitations.append(line)
        self.suite = CheckEvidence(
            test_path=None,
            test_id=None,
            outcome=outcome,
            first_outcome=observed.outcome,
            execution_ids=ids,
            failure_signature=signature,
        )
        progress.record(
            "suite_checked",
            "sandbox",
            "done" if outcome == "PASS" else "failed",
            outcome=outcome,
            cases=len(cases),
            broken=len(broken),
            already_failing=len(already),
        )
        (_log().info if outcome == "PASS" else _log().warning)(
            "fix_suite_run",
            outcome=outcome,
            first_outcome=observed.outcome,
            execution_ids=ids,
            cases=len(cases),
            broken=len(broken),
            already_failing=len(already),
        )
        return "FAIL" if outcome in _FAILED else outcome

    def _suite_cases(
        self, cases: Sequence[Case], ids: list[str], manifest: str
    ) -> tuple[Outcome, str | None, list[Case], list[Case]]:
        """The suite's failing cases on the fix against the same suite on the original code (run
        once per pipeline run): (outcome, signature, broken by the fix, failing already)."""

        def key(case: Case) -> tuple[str, str]:
            return case.classname, case.name

        failing = [case for case in cases if case.status in ("failed", "error")]
        cached = self._baseline_suite
        if cached is None:
            before, report = self._run("suite", "base", "suite", manifest)
            ran = (parse_report(report) or []) if before.outcome in ("PASS", *_FAILED) else []
            cached = (before.execution_id, ran)
            # Kept only when it gave results: a run that timed out or could not start is tried
            # again at the next attempt instead of leaving every attempt INCONCLUSIVE.
            if ran:
                self._baseline_suite = cached
        before_id, before_cases = cached
        ids.append(before_id)
        if not before_cases:
            return "INCONCLUSIVE", None, [], []
        was_failing = {key(case) for case in before_cases if case.status in ("failed", "error")}
        already = [case for case in failing if key(case) in was_failing]
        new = [case for case in failing if key(case) not in was_failing]
        if not new:
            return "PASS", None, [], already
        again, report = self._run("suite", "candidate", "suite", manifest)
        ids.append(again.execution_id)
        rerun = parse_report(report)
        still = (
            {key(case) for case in rerun if case.status in ("failed", "error")}
            if rerun
            else {key(case) for case in new}
        )
        broken = [case for case in new if key(case) in still]
        if not broken:
            return "FLAKY", None, [], already
        names = "; ".join(_case_name(case) for case in broken[:3])
        detail = redact(f"{names}: {case_signature(broken[0])}").text
        return "FAIL_DIFFERENT_SIGNATURE", detail, broken, already

    def _measure(self, changed: Sequence[str], manifest: str) -> Performance:
        """S11-11: paired benchmark runs, when the change touches a path that has a workload."""
        repo, _ = self._ready()
        benchmark = repo.benchmark
        if benchmark is None:
            return Performance(
                status="NOT_MEASURED",
                detail="No benchmark is configured for this repository; performance was not "
                "measured.",
            )
        if not any(matches(path, benchmark.applies_to) for path in changed):
            return Performance(
                status="NOT_MEASURED",
                detail="The change does not touch a path that has a benchmark; performance was "
                "not measured.",
            )
        ids: list[str] = []
        described: dict[str, str] = {}

        def measure(tree: str) -> float | None:
            observation, output = self._run(
                "benchmark", "base" if tree == "baseline" else "candidate", "benchmark", manifest
            )
            ids.append(observation.execution_id)
            if observation.outcome != "PASS":
                return None
            try:
                data = json.loads(output.read_text(encoding="utf-8"))
                value = float(data["value"])
            except (OSError, ValueError, KeyError, TypeError):
                return None
            if not math.isfinite(value) or value < 0:
                return None
            described.setdefault("metric", str(data.get("metric", "value"))[:60])
            described.setdefault("unit", str(data.get("unit", ""))[:20])
            return value

        base, candidate = measure_pairs(measure, benchmark.pairs, benchmark.warmup_pairs)
        result = compare(
            base, candidate, benchmark.max_regression_percent, benchmark.max_noise_percent
        )
        return result.model_copy(
            update={
                "metric": described.get("metric"),
                "unit": described.get("unit"),
                "execution_ids": ids,
            }
        )

    def _contradicted(self, proposal: PatchProposal) -> list[tuple[str, str, str]]:
        """The existing tests this candidate broke, when every one of them was named with the fix
        as expecting the defect the ticket reports; else nothing, and they are regressions.

        A test is not proof: it can expect the very behaviour a ticket calls a defect. Seen live,
        a fix was bent to keep such a test passing and left the defect in place.
        """
        broke = [
            item
            for item in self.regression.tests
            if item.outcome in _FAILED and item.baseline_outcome == "PASS"
        ]
        stated = dict(proposal.conflicts)
        if not broke or any(item.test_path not in stated for item in broke):
            return []
        return [
            (item.test_path, stated[item.test_path], item.failure_signature or "") for item in broke
        ]

    def _accepted_updates(
        self,
        proposal: PatchProposal,
        test: TestProposal,
        challenged: Collection[str],
        shown: Sequence[CodeFile],
    ) -> list[FileChange] | str:
        """The existing tests the proposal may change, or why it may not. Only a test named as
        expecting the defect and challenged once; offered for any other test, it is ignored.
        In the new test's own file, the new test stays exactly as it was run."""
        repo, workspace = self._ready()
        offered = [change for change, _ in proposal.test_updates if change.path in challenged]
        if not offered:
            return []

        def before(path: str) -> str | None:
            return test.content if path == test.path else workspace.read(path, "base")

        checked = guardrails.check_test_updates(
            offered,
            repo,
            before,
            challenged,
            {file.path for file in shown if not file.truncated} | {test.path},
        )
        if checked.status != "PASS":
            return checked.feedback()
        baseline = (workspace.read(test.path, "base") or "").splitlines()
        added = [
            line[1:].strip()
            for line in difflib.unified_diff(baseline, test.content.splitlines(), lineterm="", n=0)
            if line.startswith("+") and not line.startswith("+++") and line[1:].strip()
        ]
        for change in offered:
            if change.path == test.path:
                kept = [line.strip() for line in change.content.splitlines()]
                if any(kept.count(line) < added.count(line) for line in set(added)):
                    return f"reproduction_test_changed ({test.path})"
        return list(checked.files)

    def _prove_updates(
        self,
        updates: Sequence[FileChange],
        test: TestProposal,
        manifest: str,
        proposal: PatchProposal,
    ) -> str | None:
        """An updated test file must fail on the code before the fix in a test other than the
        new one, and pass in full with the fix: the changed assertions then state what the fix
        changes, and were not simply loosened. Returns why one is not proven, or None."""
        reasons = {change.path: reason for change, reason in proposal.test_updates}
        for update in updates:
            red, report = self._run(
                "regression",
                "base",
                "test_file",
                manifest,
                update.path,
                overlay={update.path: update.content},
            )
            cases = parse_report(report) or []
            others = [
                case
                for case in cases
                if case not in find_cases(cases, test.test_id)
                and case.status in ("failed", "error")
            ]
            if not others:
                said = "could not be run" if red.outcome not in (*_FAILED, "PASS") else "passes"
                return (
                    f"The updated test {update.path} {said} on the current code, apart from the "
                    "new test, so the changed assertions do not show the reported defect."
                )
            green, _ = self._run("regression", "candidate", "test_file", manifest, update.path)
            if green.outcome != "PASS":
                return f"The updated test {update.path} does not pass with the fix."
            self.test_updates.append(
                (
                    update.path,
                    reasons.get(update.path, ""),
                    [red.execution_id],
                    [green.execution_id],
                )
            )
        _log().info("fix_test_updates_proven", tests=[path for path, *_ in self.test_updates])
        return None

    def _settle(self) -> Verdict:
        """The verdict for a candidate that is green on the new test and broke nothing known."""
        unclear: list[str] = []
        if self.test_updates:
            # Proven both ways, but VisionIQ changed a check it is judged by: a person confirms.
            unclear.append(EXISTING_TEST_UPDATED)
            for path, reason, red, green in self.test_updates:
                self.limitations.append(
                    f"The existing test {path} {report.TEST_UPDATED}: "
                    f"{reason} It fails on the code before the fix (run {', '.join(red)}) and "
                    f"passes with it (run {', '.join(green)}). Confirm the updated assertions."
                )
        if self.contradicted:
            unclear.append(EXISTING_TEST_CONTRADICTS)
            for path, reason, _ in self.contradicted:
                self.limitations.append(
                    f"The existing test {path} {report.TEST_CONTRADICTS} the behaviour the ticket "
                    f"reports as a defect: {reason} An engineer "
                    "decides whether that test needs updating; until then the fix is not verified."
                )
        elif self.regression.status == "INCONCLUSIVE":
            unclear.append(REGRESSION_INCONCLUSIVE)
        for path, reason, changed, inserted in self.changed_test_files:
            if EXISTING_TEST_UPDATED not in unclear:
                unclear.append(EXISTING_TEST_UPDATED)

            def listed(lines: tuple[str, ...]) -> str:
                # Every changed line, up to the most an update may touch (found in review: only six
                # were listed, and the one that mattered could be among "and N more").
                kept = [clean(line)[:160] for line in lines if clean(line)]
                kept = kept[: guardrails.MAX_TEST_UPDATE_LINES]
                more = f" and {len(lines) - len(kept)} more" if len(lines) > len(kept) else ""
                return "; ".join(kept) + more

            parts = [f"The test file {path} also changed existing tests"]
            if reason:
                parts.append(f" (the machine's reason: {reason.rstrip('.')})")
            parts.append(".")
            if changed:
                parts.append(f" Existing lines changed or removed: {listed(changed)}.")
            if inserted:
                parts.append(f" Lines inserted between existing lines: {listed(inserted)}.")
            parts.append(
                " Nothing here shows that those existing tests still check what they did: "
                "confirm them in the diff."
            )
            self.limitations.append("".join(parts))
        if self.local_proof:
            # Found in review: a laptop's result could be VERIFIED on proof it reported about
            # itself; VisionIQ ran nothing. Until VisionIQ re-runs the tests on a machine of its
            # own, such a fix is at most INCONCLUSIVE (a draft PR is still raised where the
            # repository allows one for an incomplete fix).
            unclear.append(LOCAL_PROOF_UNCHECKED)
        if self.indirect_test:
            unclear.append(REPRODUCTION_INDIRECT)
            self.limitations.append(
                f"{report.INDIRECT}, not the result the ticket reports. It shows that step "
                "changed; it does not prove that what the ticket describes is fixed."
            )
        if self.uncovered_scenarios:
            unclear.append(REPRODUCTION_PARTIAL)
            self.limitations.extend(
                f"{report.UNCOVERED}: {scenario}" for scenario in self.uncovered_scenarios
            )
        # The behaviours the fix had to keep, and the second-pass review, for the reviewer.
        # A risk the fix set aside goes first, where the reviewer reads before anything else.
        warnings = [note for note in self.rule_notes if note.startswith(RISK_WARNING)]
        self.limitations[0:0] = warnings
        self.limitations.extend(note for note in self.rule_notes if note not in warnings)
        if not self.regression.historical_found:
            self.limitations.append(
                f"{regression_rules.NOT_FOUND}: no runnable regression test linked to a past "
                "fix of this area was found, so old bugs were not re-checked."
            )
        if self.suite is not None and self.suite.outcome != "PASS":
            unclear.append(SUITE_INCONCLUSIVE)
        if self.performance.status == "REGRESSION":
            self.reasons.extend([*unclear, PERFORMANCE_REGRESSION])
            self.limitations.append(self.performance.detail)
            return "FAIL"
        if self.performance.status == "INCONCLUSIVE":
            unclear.append(PERFORMANCE_INCONCLUSIVE)
        if self.performance.status == "NOT_MEASURED":
            self.limitations.append(self.performance.detail)
        self.reasons.extend(unclear)
        return "INCONCLUSIVE" if unclear else "VERIFIED"

    # ---- Result --------------------------------------------------------------------------

    def _fallback(self, result: ModelResult) -> str | None:
        """The model that wrote ``result``, if it was a fallback after the planned model failed."""
        call = next(
            (c for c in self.ledger.calls if c.result.invocation_id == result.invocation_id), None
        )
        if call is None or call.role != "fallback":
            return None
        return result.model_version or result.model_id

    def _finish(self, state: FixState, verdict: Verdict) -> FixOutcome:
        for step, model in self.fallback_answers.items():
            if model is None:
                continue
            # Seen in review: a Sonnet error retried on the default model (Haiku in the cloud)
            # and nothing said so. A reviewer weighs the answer knowing which model wrote it.
            line = (
                f"The {step} {report.FALLBACK} {model}, because the planned "
                "model returned an error."
            )
            if line not in self.limitations:
                self.limitations.append(line)
            _log().warning("fix_fallback_model_used", step=step, model=model)
        request = self.request
        repo = self.repo
        head = self.candidate_sha
        gates = gate_rules.build(
            self.reproduction,
            self.patch,
            self.candidate_test,
            self.regression,
            self.suite,
            repo is not None and "suite" in repo.recipes,
            self.performance,
            head,
        )
        draft = verdict == "VERIFIED" or (
            repo is not None
            and repo.draft_pr_on_incomplete
            and verdict in ("FAIL", "INCONCLUSIVE")
            and self.patch is not None
            and self.patch.policy_status == "PASS"
        )
        target_branch = resolve_target_branch(request) if draft else None
        if draft and target_branch is None:
            # First, so the cut to MAX_LIMITATIONS keeps it.
            self.limitations.insert(0, NO_TARGET_BRANCH)
        calls = self.ledger.calls
        result = FixResult(
            fix_id=uuid.uuid4(),
            run_id=request.run_id,
            ticket=request.ticket.model_copy(update={"title": self.title}),
            repository_id=request.repository_id,
            base_sha=request.base_commit_sha,
            candidate_sha=head,
            state=state,
            verdict=verdict,
            reason_codes=_unique(self.reasons),
            reproduction=self.reproduction,
            patch=self.patch,
            attempts=self.attempts,
            candidate_test=self.candidate_test,
            regression=self.regression,
            suite=self.suite,
            performance=self.performance,
            gates=gates,
            gate_summary=gate_rules.summarize(gates, head),
            manifests=self.manifests,
            executions=self.executions,
            limitations=_unique(self.limitations)[:MAX_LIMITATIONS],
            generation=Generation(
                routing_revision=ROUTING_REVISION,
                calls=len(calls),
                input_tokens=sum(call.result.input_tokens for call in calls),
                output_tokens=sum(call.result.output_tokens for call in calls),
                **self.generation,
            ),
            policy_revision=self.policy.revision if self.policy else None,
            timings=Timings(
                reproduction_ms=self.reproduction_ms,
                fix_ms=self.fix_ms,
                total_ms=int((self.clock() - self.started) * 1000),
            ),
        )
        if draft and target_branch is not None:
            result = result.model_copy(
                update={"pull_request": report.pull_request(result, target_branch)}
            )
        progress.record(
            "fix_finished",
            "intelligence",
            state=state,
            verdict=verdict,
            reason_codes=list(result.reason_codes),
            draft_pr=result.pull_request is not None,
            duration_ms=result.timings.total_ms,
        )
        structlog.get_logger().info(
            "fix_built",
            state=state,
            verdict=verdict,
            reason_codes=result.reason_codes,
            reproducibility=self.reproduction.reproducibility,
            iterations=sum(1 for attempt in self.attempts if attempt.stage == "patch"),
            executions=len(self.executions),
            gates=result.gate_summary.overall,
            draft_pr=result.pull_request is not None,
            total_ms=result.timings.total_ms,
        )
        return FixOutcome(result, self.ledger)


def run_fix(
    request: FixRequest,
    sources: FixSources,
    gateway: Gateway,
    policy: DefectPolicy | None,
    settings: FixSettings,
    runner_for: Callable[[RunnerPolicy], Runner] | None = None,
    clock: Callable[[], float] = time.perf_counter,
    channel: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> FixOutcome:
    """Run the pipeline for one accepted request. Raises only on infrastructure failures, as
    FixRunFailed with the original error as its cause. ``channel`` exchanges fix tasks with a
    VisionIQ fix machine (phase 2); by default the settings' bucket."""
    started = clock()
    run = _FixRun(
        request,
        sources,
        gateway,
        policy,
        settings,
        runner_for or (lambda runner: build_runner(runner, settings.production)),
        clock,
        channel,
        sleep,
    )
    # Every line of the run carries its id, also when it is started from the command line.
    with structlog.contextvars.bound_contextvars(run_id=str(request.run_id)):
        try:
            return run.execute()
        except Exception as error:
            raise FixRunFailed(run.ledger, int((clock() - started) * 1000)) from error
        finally:
            run.close()


class FixRunFailed(Exception):
    """A run stopped by an infrastructure failure, with what it had spent until then: seen in
    review, a failed run stored no cause, no time and no tokens, so its cost was never counted."""

    def __init__(self, ledger: RunLedger, elapsed_ms: int) -> None:
        super().__init__("fix_run_failed")
        self.ledger = ledger
        self.elapsed_ms = elapsed_ms
