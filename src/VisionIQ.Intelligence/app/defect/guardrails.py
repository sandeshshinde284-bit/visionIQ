"""S11-06: layer and restriction checks on a proposed patch (master design 8.6.4).

These are executable rules, not a sentence in a prompt. A ``block`` finding rejects the
proposal (the model may try again inside its budget). A ``review`` finding stops the run for an
engineer whatever the size of the change: security, payment, identity, schema migration and
hardware-control areas, secrets, dependency versions, and a change broader than the repository's
budget. There is no universal "five files is safe" number; the budget is the repository's own.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Literal

from app.defect.policy import RepositoryPolicy, matches
from app.defect.schema import FileChange, PolicyFinding
from app.defect.workspace import is_safe_path, sha256_text
from app.knowledge.redaction import redact

_SECRET_KINDS = ("private_key", "token", "secret", "auth_header")

PolicyStatus = Literal["PASS", "REVIEW_REQUIRED", "BLOCKED"]


@dataclass(frozen=True)
class ProposedChange:
    path: str
    content: str


@dataclass(frozen=True)
class PolicyResult:
    status: PolicyStatus
    findings: tuple[PolicyFinding, ...]
    files: tuple[FileChange, ...]

    def feedback(self) -> str:
        """What the model is told about a rejected proposal: rule codes and paths only."""
        return "; ".join(
            f"{finding.code}{f' ({finding.path})' if finding.path else ''}"
            for finding in self.findings
        )


def _line_changes(old: str, new: str) -> tuple[int, int]:
    added = removed = 0
    for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def file_change(path: str, old: str | None, content: str) -> FileChange:
    """One file of a candidate with its complete content; ``old`` is None for a new file."""
    added, removed = _line_changes(old or "", content)
    return FileChange(
        path=path,
        change="added" if old is None else "modified",
        sha256=sha256_text(content),
        added_lines=added,
        removed_lines=removed,
        content=content,
    )


def _secret_count(text: str) -> int:
    counts = redact(text).counts
    return sum(counts.get(kind, 0) for kind in _SECRET_KINDS)


def adds_secret(old: str, new: str) -> bool:
    """Whether ``new`` has credential-like text that ``old`` did not have.

    Judged line by line, so replacing one key with another counts: the number of secrets stays
    the same, but the line that carries the new one is new.
    """
    if _secret_count(new) == 0:
        return False
    before = {line.strip() for line in old.splitlines()}
    return any(
        line.strip() not in before and _secret_count(line) > 0 for line in new.splitlines()
    ) or _secret_count(new) > _secret_count(old)


def check(
    changes: Sequence[ProposedChange],
    policy: RepositoryPolicy,
    read_baseline: Callable[[str], str | None],
    reproduction_test: str,
    shown: Collection[str],
    baseline_files: Collection[str] = (),
    allow_new_tests: bool = False,
) -> PolicyResult:
    """Judge a proposal against the repository's policy before anything is written or run.

    ``shown`` are the files the model was given in full. A patch replaces whole files, so an
    existing file the model did not see (or saw cut short) may not be changed: the rest of it
    would be lost. ``baseline_files`` are the files of the baseline commit: whether a path
    exists is decided from that list, not from whether the file could be read as text.

    ``allow_new_tests`` (ENH-02, a starter scaffold) lets a proposal ADD a test file where the
    repository keeps its tests. An existing test may still never be edited, and a fix never
    sets it: a fix that could add tests could add one that hides the defect.
    """
    existing = set(baseline_files)
    folded = {name.lower(): name for name in existing}
    directories = {
        name[:index].lower() for name in existing for index, char in enumerate(name) if char == "/"
    }
    findings: list[PolicyFinding] = []
    files: list[FileChange] = []

    def block(code: str, path: str | None, detail: str) -> None:
        findings.append(PolicyFinding(code=code, severity="block", path=path, detail=detail))

    def review(code: str, path: str | None, detail: str) -> None:
        findings.append(PolicyFinding(code=code, severity="review", path=path, detail=detail))

    if not changes:
        block("no_change", None, "The proposal changes no file.")
    seen: set[str] = set()
    for change in changes:
        path = change.path
        if not is_safe_path(path):
            # The path is model text: it is not echoed back.
            block("unsafe_path", None, "A path is absolute, leaves the repository or is malformed.")
            continue
        if path in seen:
            block("duplicate_path", path, "The same file is changed twice.")
            continue
        seen.add(path)
        if len(change.content.encode("utf-8")) > policy.limits.max_file_bytes * 4:
            block("file_too_large", path, "The new file content is larger than the limit.")
            continue
        lowered = path.lower()
        parents = [lowered[:index] for index, char in enumerate(lowered) if char == "/"]
        if lowered in directories or any(parent in folded for parent in parents):
            block("path_not_a_file", path, "The path is a directory, or lies under a file.")
            continue
        if lowered in folded and folded[lowered] != path:
            # On a case-insensitive file system this would overwrite the existing file.
            block("path_case_conflict", path, "The path differs from an existing file by case.")
            continue
        old = read_baseline(path)
        if old is None and path in existing:
            # Binary or not UTF-8: it cannot have been shown, so replacing it would destroy it.
            block("file_not_text", path, "The existing file is not text and may not be replaced.")
            continue
        if old is not None and old == change.content:
            block("unchanged_file", path, "The proposed content equals the baseline.")
            continue
        new_test = False
        if path == reproduction_test or matches(path, policy.test_file_patterns):
            new_test = (
                allow_new_tests
                and path != reproduction_test
                and old is None
                and path not in existing
                and matches(path, policy.new_test_paths)
            )
            if not new_test:
                block("test_changed", path, "A fix may not add, edit or weaken tests.")
                continue
        if old is not None and path not in shown:
            block("file_not_shown", path, "Only files that were provided in full may be edited.")
            continue
        if matches(path, policy.generated_paths):
            block("generated_artifact", path, "Generated or binary output is not source.")
            continue
        if matches(path, policy.secret_paths):
            review("secret_change", path, "The path holds secrets or credentials.")
        elif not new_test and not matches(path, policy.writable_paths):
            block("path_not_writable", path, "The path is outside the writable paths.")
            continue
        if matches(path, policy.dependency_files):
            review("dependency_change", path, "Dependency versions need an owner's approval.")
        for area in policy.restricted_areas:
            if matches(path, area.patterns):
                review(
                    f"restricted_area_{area.area}",
                    path,
                    f"The path is in the {area.area} area, which needs an engineer's review.",
                )
        if adds_secret(old or "", change.content):
            review("secret_content", path, "The change adds text that looks like a credential.")
        added, removed = _line_changes(old or "", change.content)
        files.append(
            FileChange(
                path=path,
                change="added" if old is None else "modified",
                sha256=sha256_text(change.content),
                added_lines=added,
                removed_lines=removed,
                content=change.content,
            )
        )

    limits = policy.limits
    lines = sum(file.added_lines + file.removed_lines for file in files)
    if len(files) > limits.max_changed_files or lines > limits.max_changed_lines:
        review(
            "patch_too_broad",
            None,
            f"{len(files)} file(s) and {lines} changed line(s); this repository's budget is "
            f"{limits.max_changed_files} file(s) and {limits.max_changed_lines} line(s).",
        )

    if any(finding.severity == "block" for finding in findings):
        status: PolicyStatus = "BLOCKED"
    elif findings:
        status = "REVIEW_REQUIRED"
    else:
        status = "PASS"
    return PolicyResult(status, tuple(findings), tuple(files))


# Where a test is declared, in the frameworks the runners support: a count that drops means a
# test was removed. Skips and focus markers would hide a test without removing it.
_TEST_DECLARATION = re.compile(
    r"(?m)(?:^|[^\w.])x?(?:it|test)(?:\.\w+)?\s*\(|@Test\b|"
    r"\[(?:Fact|Theory|Test|TestMethod|TestCase)\b|\bdef\s+test_\w*\s*\(|\bfunc\s+Test\w*\s*\("
)
_TEST_HIDING = re.compile(
    r"(?:\b(?:it|test|describe)\.(?:skip|only|todo)\b|\bx(?:it|describe|test)\s*\(|@Ignore\b|"
    r"@Disabled\b|\[Ignore\b|Skip\s*=|pytest\.mark\.skip|\bt\.Skip\(|unittest\.skip)"
)
# An assertion in the frameworks the runners support: a count that drops means a check was
# deleted instead of changed (seen live: `expect(...).toContain("inactive")` removed, not flipped).
_ASSERTION = re.compile(
    r"\bexpect\s*\(|\bassert\s+|\bassert\w*\s*\(|\bAssert\.\w+\s*\(|\bverify\s*\(|\.should\b|"
    r"\bt\.(?:Error|Fatal|Fail)\w*\s*\("
)
MAX_TEST_UPDATE_LINES = 24
# A line that only closes blocks: what follows the last test in a JavaScript or C# test file.
_CLOSING = re.compile(r"[\s)\]};,]*")
# An assertion that can never fail: the same value on both sides, or a constant checked to be true.
# Found in review: `expect(w.price()).toBe(12)` changed to `expect(true).toBe(true)` was accepted.
_ALWAYS_TRUE = re.compile(
    r"\bexpect\(\s*([^\n]+?)\s*\)\s*\.(?:toBe|toEqual|toStrictEqual)\(\s*\1\s*\)"
    r"|\bexpect\(\s*(?:true|!0|!false)\s*\)\s*\.toBe(?:Truthy\(\s*|\(\s*true\s*)\)"
    r"|\bexpect\(\s*(?:false|0|null|undefined)\s*\)\s*\.toBe(?:Falsy\(\s*|\(\s*(?:false|null|undefined)\s*)\)"
    r"|\bassert\s+(?:True|1|not\s+False|not\s+None)\s*(?:#.*)?$"
    r"|\bassert\s+(\w+(?:\.\w+)*)\s*==\s*\2\s*(?:#.*)?$"
    r"|\bAssert\.(?:True|IsTrue)\(\s*true\s*\)|\bAssert\.(?:False|IsFalse)\(\s*false\s*\)"
    r"|\bAssert\.(?:Equal|AreEqual|Same|AreSame)\(\s*([^,()]+?)\s*,\s*\3\s*\)",
    re.MULTILINE,
)


def hides_tests(old: str, new: str) -> bool:
    """Whether ``new`` skips or focuses more tests than ``old``: an added ``.only`` or skip
    marker hides tests that are still in the file."""
    return len(_TEST_HIDING.findall(new)) > len(_TEST_HIDING.findall(old))


def updated_tests_problem(old: str, new: str) -> tuple[str | None, list[str], list[str]]:
    """An existing test file that gained new tests and also changed some of its existing lines
    (an existing test that asserted the defect, changed to the behaviour the ticket asks for):
    (why it is refused, or None; the existing lines that were changed or removed; the new lines
    inserted between existing lines rather than added at the end).

    The same limits as an updated test in a cloud fix: no fewer tests or assertions than before,
    nothing skipped or focused, no credential, and at most MAX_TEST_UPDATE_LINES existing lines
    touched. New lines anywhere are not counted against the limit, but those inserted between
    existing lines are listed: inside an existing test, a line such as `return` changes it too
    (found in review)."""
    old_lines, new_lines = old.splitlines(), new.splitlines()
    touched: list[str] = []
    inserted: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines).get_opcodes():
        if tag in ("replace", "delete"):
            touched.extend(line.strip() for line in old_lines[i1:i2] if line.strip())
        # Before the file's closing brackets (`});`) is still the end, where new tests belong.
        if tag == "insert" and any(not _CLOSING.fullmatch(line) for line in old_lines[i1:]):
            inserted.extend(line.strip() for line in new_lines[j1:j2] if line.strip())
    if len(_TEST_DECLARATION.findall(new)) < len(_TEST_DECLARATION.findall(old)):
        return "an existing test was removed", touched, inserted
    if hides_tests(old, new):
        return "a test was skipped or focused", touched, inserted
    if len(_ASSERTION.findall(new)) < len(_ASSERTION.findall(old)):
        return (
            "there are fewer assertions than before: change an assertion, never drop it",
            touched,
            inserted,
        )
    if len(_ALWAYS_TRUE.findall(new)) > len(_ALWAYS_TRUE.findall(old)):
        return "an assertion was made one that can never fail", touched, inserted
    if adds_secret(old, new):
        return "it adds text that looks like a credential", touched, inserted
    if len(touched) > MAX_TEST_UPDATE_LINES:
        return (
            f"{len(touched)} existing lines changed, more than the {MAX_TEST_UPDATE_LINES} allowed",
            touched,
            inserted,
        )
    return None, touched, inserted


def check_test_updates(
    updates: Sequence[ProposedChange],
    policy: RepositoryPolicy,
    read_baseline: Callable[[str], str | None],
    allowed: Collection[str],
    shown: Collection[str],
) -> PolicyResult:
    """Existing test files a fix may change: only tests named as expecting the defect and
    challenged once (``allowed``), shown in full, with no test removed, skipped or focused, and
    a small change. Whether the change asserts the ticket's behaviour is then run, not trusted."""
    findings: list[PolicyFinding] = []
    files: list[FileChange] = []

    def block(code: str, path: str | None, detail: str) -> None:
        findings.append(PolicyFinding(code=code, severity="block", path=path, detail=detail))

    seen: set[str] = set()
    for update in updates:
        path = update.path
        if not is_safe_path(path) or path in seen:
            block("unsafe_path", None, "A test path is malformed or repeated.")
            continue
        seen.add(path)
        if path not in allowed or not matches(path, policy.test_file_patterns):
            block("test_update_not_allowed", path, "Only a challenged conflicting test may change.")
            continue
        old = read_baseline(path)
        if old is None or path not in shown:
            block("file_not_shown", path, "Only test files that were provided in full may change.")
            continue
        if old == update.content:
            block("unchanged_file", path, "The proposed content equals the baseline.")
            continue
        if len(_TEST_DECLARATION.findall(update.content)) < len(_TEST_DECLARATION.findall(old)):
            block("test_removed", path, "An updated test file may not lose a test.")
            continue
        if len(_TEST_HIDING.findall(update.content)) > len(_TEST_HIDING.findall(old)):
            block("test_hidden", path, "An updated test file may not skip or focus tests.")
            continue
        if len(_ASSERTION.findall(update.content)) < len(_ASSERTION.findall(old)):
            block(
                "assertion_removed",
                path,
                "Change an assertion that expects the defect; never drop it.",
            )
            continue
        if adds_secret(old, update.content):
            block("secret_content", path, "The change adds text that looks like a credential.")
            continue
        added, removed = _line_changes(old, update.content)
        if added + removed > MAX_TEST_UPDATE_LINES:
            block("test_update_too_broad", path, "Only the assertions expecting the defect change.")
            continue
        files.append(
            FileChange(
                path=path,
                change="modified",
                sha256=sha256_text(update.content),
                added_lines=added,
                removed_lines=removed,
                content=update.content,
            )
        )
    status: PolicyStatus = "BLOCKED" if findings else "PASS"
    return PolicyResult(status, tuple(findings), tuple(files))
