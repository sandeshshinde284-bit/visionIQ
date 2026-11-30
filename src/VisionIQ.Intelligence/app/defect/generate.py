"""S11-04 / S11-05: ask a model for the reproduction test and for the patch, and check the answer.

The model proposes; code decides whether the proposal may be used. A test must be one new file
in an allowed place with a prediction that can be wrong. A patch is only a list of whole files;
what it may touch is decided in :mod:`app.defect.guardrails`. Text the model wrote for people
(cause, summary, reasons) is bounded and dropped if it carries instructions or secrets.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from app.defect.guardrails import ProposedChange, adds_secret
from app.defect.policy import RepositoryPolicy, matches
from app.defect.results import is_specific
from app.defect.schema import ExpectedFailure
from app.defect.workspace import is_safe_path
from app.knowledge.redaction import redact
from app.llm.gateway import ModelGateway, RunLedger
from app.llm.injection import looks_like_instruction
from app.llm.types import CodeFile, EvidenceContext, ModelResult, TaskKind

REPRODUCTION_UNAVAILABLE = "reproduction_unavailable"
TEST_INVALID = "reproduction_test_invalid"
MAX_TEXT_CHARS = 600
MAX_CHANGES = 40
MAX_EDITS = 60
# A fix whose edits do not apply to the file as it stands (a find text missing or repeated).
PATCH_EDIT_INVALID = "patch_edit_invalid"
# What a model may ask to see when it cannot write the test from the code shown.
MAX_NEEDED_FILES = 4
MAX_NEEDED_CHARS = 200
# A test is named as its runner reports it: a method, "Class.Method" or "test_name[param]" (xUnit,
# NUnit, pytest), or the title given to it() / test() (vitest, Jest), describe titles joined by
# " > ". A title is any printable text without leading or trailing space.
_TEST_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\[\]-]{0,199}$")
_TEST_TITLE = re.compile(r"^(?=\S)[^\x00-\x1f\x7f]{1,200}(?<=\S)$")


@dataclass(frozen=True)
class Declined:
    """There is no usable proposal. ``code`` is a reason code; ``llm`` marks a gateway failure."""

    code: str
    detail: str
    llm: bool = False
    # Source files the model said it needs to write the test (paths or names, as it gave them).
    # They are only ever looked up in the pinned tree; they are not shown or logged.
    needed: tuple[str, ...] = ()
    # The existing test file a refused proposal tried to change (a repository path), so the
    # caller can show it in full before the next attempt.
    existing_test: str = ""


@dataclass(frozen=True)
class TestProposal:
    __test__ = False  # not a pytest class

    path: str
    test_id: str
    content: str
    expected: ExpectedFailure
    rationale: str
    limitations: tuple[str, ...]
    result: ModelResult
    # Whether the model states that the test asserts the result the ticket reports. False when
    # it asserts an internal step, or does not say: such a test cannot prove the defect is fixed.
    direct: bool = False
    # True when the test was added to a test file the baseline already has: ``content`` is then
    # that whole file with the new test in it.
    existing: bool = False
    # Ways to reach the reported fault that the model states the test does not go through.
    uncovered: tuple[str, ...] = ()


@dataclass(frozen=True)
class PatchProposal:
    changes: tuple[ProposedChange, ...]
    cause: str
    summary: str
    limitations: tuple[str, ...]
    result: ModelResult
    # Existing tests the model states expect the behaviour the ticket reports as a defect:
    # (path, why). Stated with the fix, before anything is run.
    conflicts: tuple[tuple[str, str], ...] = ()
    # Existing test files with only the assertions that expect the defect changed: the change,
    # and why. Applied only to a test whose conflict was already challenged once.
    test_updates: tuple[tuple[ProposedChange, str], ...] = ()


def clean(text: object, limit: int = MAX_TEXT_CHARS) -> str:
    """Model text for a person: one line, bounded, and empty if it is not safe to show. Text over
    the limit ends at its last full sentence, or with "...", never in the middle of a word."""
    line = " ".join(str(text or "").split())
    if len(line) > limit:
        cut = line[:limit]
        stop = cut.rfind(". ")
        line = cut[: stop + 1] if stop > limit // 3 else cut[: limit - 3].rsplit(" ", 1)[0] + "..."
    if not line or looks_like_instruction(line) or redact(line).counts:
        return ""
    return line


def _limitations(output: dict) -> tuple[str, ...]:
    return tuple(
        line for line in (clean(text, 240) for text in output.get("limitations", [])[:3]) if line
    )


def context_for(
    ticket_title: str,
    ticket_text: str,
    facts: Sequence[str],
    code: Sequence[CodeFile],
    feedback: Sequence[str] = (),
    choices: Sequence[str] = (),
) -> EvidenceContext:
    return EvidenceContext(
        snapshot_id=None,
        ticket_title=ticket_title,
        ticket_text=ticket_text,
        evidence=(),
        facts=tuple(facts),
        code=tuple(code),
        feedback=tuple(feedback),
        choices=tuple(choices),
    )


# Adding a test to an existing test file. Existing lines may not change, so the tests already
# there cannot be edited or removed; new lines may go in two places only, so they cannot be
# slipped into the body of an existing test (a `return` there would switch it off): import lines
# anywhere, and a block at the end of the file, where only closing brackets may follow it.
_CLOSERS = re.compile(r"[\s})\];,]*")
_IMPORT_STATEMENT = re.compile(
    r"""\s*(?:"""
    r"""import\s+(?:type\s+)?(?:[\w*{}\s,$]+?\s+from\s+)?["'][^"']+["']\s*;?"""  # JS / TS
    r"""|import\s+(?:static\s+)?[\w.*]+(?:\s+as\s+\w+)?\s*;?"""  # Python, Java, Kotlin
    r"""|from\s+[\w.]+\s+import\s+[\w*,\s()]+"""  # Python
    r"""|(?:global\s+)?using\s+(?:static\s+)?[\w.]+(?:\s*=\s*[\w.<>,\s]+)?\s*;"""  # C#
    r""")\s*"""
)


def _only_imports(lines: Sequence[str]) -> bool:
    written = [line for line in lines if line.strip()]
    if all(_IMPORT_STATEMENT.fullmatch(line) for line in written):
        return True
    # One import written over several lines: judge the statements, not the lines.
    joined = " ".join(line.strip() for line in written)
    statements = [part for part in re.split(r"(?<=;)\s*", joined) if part]
    return bool(statements) and all(_IMPORT_STATEMENT.fullmatch(part) for part in statements)


def add_to_existing(before: str, after: str) -> tuple[str | None, str | None]:
    """``after`` as an addition to the test file ``before``: (the file to write, None), or
    (None, why it is refused).

    The file written keeps every existing line byte for byte (and the file's line endings), so
    the pull request shows only the lines that were added.
    """
    mark = "\ufeff" if before.startswith("\ufeff") else ""
    newline = "\r\n" if "\r\n" in before else "\n"
    old = before.removeprefix("\ufeff").splitlines()
    merged: list[str] = []
    added: list[tuple[int, list[str]]] = []  # (existing lines before it, the lines added)
    kept = 0
    for line in after.removeprefix("\ufeff").splitlines():
        if kept < len(old) and line.rstrip() == old[kept].rstrip():
            merged.append(old[kept])
            kept += 1
            continue
        if added and added[-1][0] == kept:
            added[-1][1].append(line)
        else:
            added.append((kept, [line]))
        merged.append(line.rstrip())
    if kept < len(old):
        return None, (
            "An existing test file may only be added to: every existing line must stay, "
            f"unchanged and in order (line {kept + 1} of the existing file is missing or changed)."
        )
    if not any(line.strip() for _, lines in added for line in lines):
        return None, "The existing test file was returned unchanged: no test was added."
    for position, lines in added:
        at_the_end = all(_CLOSERS.fullmatch(rest) for rest in old[position:])
        if not at_the_end and not _only_imports(lines):
            return None, (
                "New lines may be added to an existing test file only as import lines, or as a "
                "new test at the end of the file (before its closing brackets); nothing may be "
                "inserted between or inside the existing tests."
            )
    return mark + newline.join(merged) + newline, None


def propose_test(
    gateway: ModelGateway,
    ledger: RunLedger,
    context: EvidenceContext,
    policy: RepositoryPolicy,
    baseline_files: Collection[str],
    tier: str | None = None,
    read_existing: Callable[[str], str | None] | None = None,
) -> TestProposal | Declined:
    """A reproduction test: a new test file, or a test added to an existing test file.

    ``read_existing`` returns a file at the baseline; without it only a new file is accepted.
    """
    outcome = gateway.generate(TaskKind.REPRODUCTION_TEST, context, ledger, tier)
    if outcome.result is None:
        return Declined(outcome.reason or "llm_unavailable", "No model produced a test.", llm=True)
    output = outcome.result.output
    if not output.get("reproducible", False):
        reason = clean(output.get("unavailable_reason")) or "The model gave no reason."
        needed = output.get("needed_files")
        return Declined(
            REPRODUCTION_UNAVAILABLE,
            reason,
            needed=tuple(
                str(item).strip()[:MAX_NEEDED_CHARS]
                for item in (needed if isinstance(needed, list) else [])[:MAX_NEEDED_FILES]
                if isinstance(item, str) and item.strip()
            ),
        )

    path = str(output.get("test_path", ""))
    test_id = str(output.get("test_id", ""))
    content = str(output.get("test_content", ""))
    expected_raw = output.get("expected_failure")

    def invalid(detail: str) -> Declined:
        return Declined(TEST_INVALID, detail)

    if not is_safe_path(path):
        return invalid("The test path is not a plain path inside the repository.")
    if not matches(path, policy.new_test_paths) or not matches(path, policy.test_file_patterns):
        return invalid("The test file is not in a place where this repository keeps its tests.")
    lowered = path.lower()
    # Compared without case: on Windows and macOS the other spelling is the same file.
    existing_file = next((known for known in baseline_files if known.lower() == lowered), None)
    before = ""
    if existing_file is not None:
        # The path already passed the test-file rules above, so this is an existing test file.
        previous = read_existing(existing_file) if read_existing and existing_file == path else None
        if previous is None:
            return invalid(
                "The test must be a new file, or an existing test file with the test added to it."
            )
        merged, problem = add_to_existing(previous, content)
        if merged is None:
            return Declined(
                TEST_INVALID,
                problem or "The existing test file could not be added to.",
                existing_test=existing_file,
            )
        before, content = previous, merged
    if any(existing.lower().startswith(f"{lowered}/") for existing in baseline_files):
        return invalid("The test path is an existing directory.")
    titled = not _TEST_ID.match(test_id)
    if titled and not _TEST_TITLE.match(test_id):
        return invalid("The test id is not a test name.")
    if not content.strip() or len(content.encode("utf-8")) > policy.limits.max_file_bytes:
        return invalid("The test file is empty or larger than the limit.")
    named = test_id.split(" > ")[-1] if titled else test_id.rsplit(".", 1)[-1].split("[", 1)[0]
    if named not in content:
        return invalid("The test file does not define the test it names.")
    if adds_secret(before, content):
        # The test is committed with the fix and shown on the pull request.
        return invalid("The test file contains text that looks like a credential.")
    if not isinstance(expected_raw, dict):
        return invalid("The expected failure on the current code was not stated.")
    expected = ExpectedFailure(
        exception=str(expected_raw["exception"])[:120] if expected_raw.get("exception") else None,
        message_contains=[str(fragment)[:200] for fragment in expected_raw["message_contains"]],
    )
    if not is_specific(expected):
        return invalid("The expected failure is too generic to tell this defect from any failure.")
    return TestProposal(
        path,
        test_id,
        content,
        expected,
        clean(output.get("rationale")),
        _limitations(output),
        outcome.result,
        direct=output.get("checks") == "reported_behaviour",
        existing=existing_file is not None,
        uncovered=_uncovered(output.get("scenarios")),
    )


def _uncovered(scenarios: object) -> tuple[str, ...]:
    """The stated scenarios the test does not cover; one the model could not describe safely is
    still counted, so it cannot be hidden by its wording."""
    if not isinstance(scenarios, list):
        return ()
    return tuple(
        clean(item.get("description"), 240) or "A scenario the model did not describe safely"
        for item in scenarios[:6]
        if isinstance(item, dict) and item.get("covered") is False
    )


def select(
    gateway: ModelGateway,
    ledger: RunLedger,
    kind: TaskKind,
    context: EvidenceContext,
    allowed: Collection[str],
    limit: int,
    tier: str | None = None,
) -> list[tuple[str, str]] | None:
    """A model's pick among listed paths, as (path, reason); None when no model answered.

    Only listed paths are kept, each once, at most ``limit``: a model can suggest, never add.
    """
    if limit <= 0 or not allowed:
        return []
    outcome = gateway.generate(kind, context, ledger, tier)
    if outcome.result is None:
        return None
    key = "files" if kind is TaskKind.FILE_SELECTION else "tests"
    picked: list[tuple[str, str]] = []
    for item in outcome.result.output.get(key) or []:
        path = str(item.get("path", "")).strip() if isinstance(item, dict) else ""
        if path in allowed and path not in (p for p, _ in picked):
            picked.append((path, clean(item.get("reason"), 200)))
        if len(picked) >= limit:
            break
    return picked


class EditError(ValueError):
    """An edit that cannot be applied: VisionIQ's own words, safe to show and to log."""


def apply_edits(path: str, edits: object, read: Callable[[str], str | None]) -> str:
    """The new content of ``path``: each ``find`` must occur exactly once in the file as it
    stands after the edits before it, and is replaced by its ``replace``. Only the lines an edit
    names change, so a fix can never re-type (and drift) the rest of a file."""
    original = read(path)
    if original is None:
        raise EditError(f"{path} does not exist: a new file is given whole, in content")
    if not isinstance(edits, list) or not edits:
        raise EditError(f"{path}: no edits were given")
    # A file with Windows line endings throughout (common in .NET repositories) is matched on
    # its lines and written back with its own endings: a model writes plain line breaks, and
    # an edit must neither miss for that nor change the endings of the lines it names.
    crlf = _uses_crlf(original)
    current = original.replace("\r\n", "\n") if crlf else original
    for number, edit in enumerate(edits[:MAX_EDITS], start=1):
        find = edit.get("find") if isinstance(edit, dict) else None
        replace = edit.get("replace") if isinstance(edit, dict) else None
        if not isinstance(find, str) or not find or not isinstance(replace, str):
            raise EditError(f"{path}, edit {number}: find and replace are both required")
        if crlf:
            find, replace = find.replace("\r\n", "\n"), replace.replace("\r\n", "\n")
        count = current.count(find)
        if count != 1:
            where = "does not occur" if count == 0 else f"occurs {count} times"
            raise EditError(
                f"{path}, edit {number}: its find text {where} in the file; copy it exactly, "
                "with enough lines to be unique"
            )
        current = current.replace(find, replace, 1)
    return current.replace("\n", "\r\n") if crlf else current


def _uses_crlf(text: str) -> bool:
    """Every line break is a Windows one (a file that mixes the two is matched as it is)."""
    breaks = text.count("\n")
    return breaks > 0 and text.count("\r\n") == breaks


def _with_endings_of(existing: str | None, content: str) -> str:
    """A whole new content in the line endings of the file it replaces, so a file given whole
    does not change every line only because a model writes plain line breaks."""
    if existing is not None and _uses_crlf(existing) and "\r\n" not in content:
        return content.replace("\n", "\r\n")
    return content


def _changed_file(item: object, read: Callable[[str], str | None] | None) -> ProposedChange:
    if not isinstance(item, dict) or not item.get("path"):
        raise EditError("a change without a path was given")
    path = str(item["path"])
    if item.get("edits") is not None:
        if read is None:
            raise EditError(f"{path}: edits cannot be applied here")
        return ProposedChange(path, apply_edits(path, item["edits"], read))
    if isinstance(item.get("content"), str):
        existing = read(path) if read is not None else None
        return ProposedChange(path, _with_endings_of(existing, item["content"]))
    raise EditError(f"{path}: give edits for an existing file, or content for a new file")


def propose_patch(
    gateway: ModelGateway,
    ledger: RunLedger,
    context: EvidenceContext,
    tier: str | None = None,
    read: Callable[[str], str | None] | None = None,
) -> PatchProposal | Declined:
    """``read``: a file as the fix starts from it (the baseline, with the new test in it), so
    edits can be applied. Without it only whole-file changes are accepted."""
    outcome = gateway.generate(TaskKind.CODE_FIX, context, ledger, tier)
    if outcome.result is None:
        return Declined(outcome.reason or "llm_unavailable", "No model produced a patch.", llm=True)
    output = outcome.result.output
    try:
        changes = tuple(_changed_file(change, read) for change in output["changes"][:MAX_CHANGES])
        test_updates = tuple(
            (_changed_file(item, read), clean(item.get("reason")))
            for item in (output.get("test_updates") or [])[:MAX_CHANGES]
            if isinstance(item, dict)
        )
    except EditError as error:
        return Declined(PATCH_EDIT_INVALID, str(error))
    conflicts = tuple(
        (str(item["path"]), clean(item.get("reason")))
        for item in (output.get("conflicting_tests") or [])[:MAX_CHANGES]
        if isinstance(item, dict) and item.get("path")
    )
    return PatchProposal(
        changes,
        clean(output.get("cause")),
        clean(output.get("summary")),
        _limitations(output),
        outcome.result,
        conflicts,
        test_updates,
    )
