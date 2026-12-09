"""S11-14: the draft pull request's evidence trail (master design 8.6.1, 8.6.2).

Defect -> reproduction -> cause -> fix -> verification, with the commit SHAs, test ids, runner
and logs each statement rests on. The text is built from the stored result only: a gate that
did not pass is written as it is. Azure DevOps limits a PR description to 4000 characters, so
the longest part (the execution list) is cut first and the reader is pointed to the stored
result for the rest.
"""

from __future__ import annotations

import re

from app.defect import gates as gate_rules
from app.defect.schema import (
    Execution,
    FixResult,
    Gate,
    PullRequestDraft,
)

# Azure DevOps allows 4000; the API adds the run page link and a line naming the commit it pushed.
MAX_DESCRIPTION_CHARS = 3500
MAX_TITLE_CHARS = 200
# Characters that start Markdown, a link, an image, HTML, a mention or a work-item / PR reference.
_MARKUP = re.compile(r"([\\`*_{}\[\]()<>#!|@~])")


def _plain(text: str) -> str:
    """Text from a ticket or a model as plain words in Markdown.

    The pull request is written by the bot, so nothing a ticket author or a model wrote may
    become a link, an image (which a browser would fetch), a mention that notifies someone or a
    reference to another work item.
    """
    return _MARKUP.sub(r"\\\1", " ".join(text.split()))


# Used by the starter pull request (app/starter/report.py) as well.
plain = _plain

_MARK = {
    "PASS": "PASS",
    "FAIL": "FAIL",
    "NOT_RUN": "NOT RUN",
    "INCONCLUSIVE": "INCONCLUSIVE",
    "UNAVAILABLE": "UNAVAILABLE",
    "REVIEW_REQUIRED": "REVIEW REQUIRED",
    "NOT_APPLICABLE": "not applicable",
}
_GATE_LABEL = {
    "reproduction": "Defect reproduced on the baseline",
    "candidate_test": "Same test passes on the fix",
    "historical_regression": "Past regression tests",
    "touched_suite": "Touched project's suite (sandbox)",
    "performance": "Performance of the touched path",
    "patch_policy": "Patch policy",
    "native_ci": "Native CI on this PR",
    "human_review": "Engineer review",
}


def _short(sha: str | None) -> str:
    return sha[:12] if sha else "none"


def _cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def _runs(ids: list[str]) -> str:
    """Every run, with consecutive ones as a range: X3, X4, X17-X26."""
    numbered = [(int(i[1:]), i) for i in ids if i[:1] == "X" and i[1:].isdigit()]
    if len(numbered) != len(ids):
        return ", ".join(ids) or "-"
    parts: list[str] = []
    start = end = None
    for number, _ in sorted(numbered):
        if end is not None and number == end + 1:
            end = number
            continue
        if start is not None:
            parts.append(f"X{start}" if start == end else f"X{start}-X{end}")
        start = end = number
    if start is not None:
        parts.append(f"X{start}" if start == end else f"X{start}-X{end}")
    return ", ".join(parts) or "-"


def _sentences(text: str, limit: int = 320) -> str:
    """Whole sentences only: text cut off mid-sentence ends at its last full stop, or with '...'."""
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit]
    if text and text[-1] not in ".!?":
        stop = max(text.rfind(". "), text.rfind("! "), text.rfind("? "))
        text = text[: stop + 1] if stop > 0 else text.rstrip(",;: ") + "..."
    return text


def _distinct(lines: list[str]) -> list[str]:
    """Lines that do not repeat an earlier one (models restate the same limit each attempt)."""
    kept: list[str] = []
    seen: list[str] = []
    for line in lines:
        key = " ".join(re.sub(r"[^a-z0-9 ]", " ", line.lower()).split())[:80]
        if key and not any(key in other or other in key for other in seen):
            kept.append(line)
            seen.append(key)
    return kept


LOCAL_PROOF = "local_proof_unchecked"
# Why a result is not verified, in words a reviewer reads.
_REASON = {
    "local_proof_unchecked": "tested by the automatic test check on the VisionIQ fix machine; an "
    "engineer confirms the change before merging",
    "local_fix_unavailable": "no VisionIQ fix machine produced a usable fix, and the cloud fixer "
    "is off",
    "local_fix_held": "the VisionIQ fix machine produced a fix, and VisionIQ's second-pass review "
    "held it for an engineer",
    "local_fix_refused": "the VisionIQ fix machine produced a fix, but VisionIQ could not use it "
    "(the reason is listed first)",
    "reproduction_indirect": "the new test checks an internal step, not the result the ticket "
    "describes",
    "reproduction_partial": "the new test does not go through every way the ticket's fault can "
    "be reached",
    "existing_test_contradicts_ticket": "an existing test fails with this change and is stated "
    "to expect the behaviour the ticket reports as a defect",
    "existing_test_updated": "an existing test was updated to the behaviour the ticket asks for "
    "(it fails before the fix and passes with it); confirm the updated assertions",
    "regression_failed": "the change breaks existing tests that passed before",
    "regression_inconclusive": "some related tests gave no clear result",
    "suite_failed": "the project's test suite fails with the change",
    "suite_inconclusive": "the project's test suite gave no clear result",
    "candidate_test_failed": "the new test still fails with the change",
    "fix_budget_exhausted": "no attempt passed every check within the attempts allowed",
    "performance_regression": "the change is measurably slower",
    "performance_inconclusive": "its effect on performance could not be told from noise",
}
# Environment notes, kept with the technical details rather than in what the reviewer must check.
_ENVIRONMENT = ("Commands ran on the local runner",)
# Wording the pipeline writes into the limitations and the PR checklist recognises. A line with
# one of these is always shown: not proven, a test changed or contradicted, a model that stood in.
UNCOVERED = "Not covered by the new test, so not proven fixed"
INDIRECT = "The new test checks an internal step of the code"
TEST_UPDATED = "was updated to the behaviour the ticket asks for"
TEST_CONTRADICTS = "fails with this fix. The model states that it expects"
FALLBACK = "was written by the fallback model"
_MUST_SEE = (UNCOVERED, INDIRECT, TEST_UPDATED, TEST_CONTRADICTS, FALLBACK)
# Marks a failed check to list at the top of the PR (DEFECT_LOCAL_CHECKS=label).
ATTENTION = "Check before merging:"
# The second-pass review found nothing blocking.
REVIEW_CLEAN = "Second-pass review: no blocking findings."
# The second-pass review could not be made.
REVIEW_NOT_MADE = "Second-pass review: not made."
# Only the tests near the change ran on the VisionIQ fix machine.
AFFECTED = "Tests near the change:"
# No test could depend on the change (documentation only, for example).
NOT_APPLICABLE = "no test project depends on the changed code"
# Changed files no nearby test could be chosen for: left to the pipeline's full suite.
NOT_CHECKED = "no nearby test could be chosen for the changed files"
# Items to check listed at the top of the pull request at most.
_MAX_ATTENTION = 8
# Other lines the reviewer is asked to check, after every must-see line.
_MORE_CHECKS = 5


def _must_see(line: str) -> bool:
    return any(phrase in line for phrase in _MUST_SEE)


def _gate(result: FixResult, name: str) -> Gate | None:
    return next((gate for gate in result.gates if gate.name == name), None)


def _gate_row(gate: Gate) -> str:
    need = "required" if gate.required else "informational"
    return (
        f"| {_GATE_LABEL[gate.name]} | {_MARK[gate.status]} ({need}) | "
        f"{_cell(gate.detail)} | {_runs(gate.execution_ids)} |"
    )


def _execution_row(execution: Execution) -> str:
    exit_code = "timeout" if execution.timed_out else execution.exit_code
    return (
        f"| {execution.execution_id} | {execution.purpose} | {execution.code} "
        f"`{_short(execution.commit_sha)}` | {execution.outcome} | {exit_code} | "
        f"`{execution.log_sha256[:12]}` |"
    )


_TAGS = re.compile(r"^(?:\[[^\]\n]{1,60}\]\s*)+")


def ticket_name(title: str, ticket_id: str) -> str:
    """The ticket's title without what the PR title already says. Seen live (117024): the stored
    title starts "Bug 117024: [VisionIQ E2E] ...", so the PR title named the ticket twice and
    carried the ticket's tags."""
    text = " ".join(title.split())
    own_id = rf"^[A-Za-z][A-Za-z ]{{0,30}}?\s+#?{re.escape(ticket_id)}\s*[:\-\u2013]\s*"
    text = re.sub(own_id, "", text)
    return _TAGS.sub("", text).strip()


def _attention(result: FixResult) -> list[str]:
    """What the engineer must check before merging, without the prefix that marks it."""
    return [
        line[len(ATTENTION) :].strip() for line in result.limitations if line.startswith(ATTENTION)
    ]


def title(result: FixResult) -> str:
    name = ticket_name(result.ticket.title or "", result.ticket.id)
    # The same for every draft: what needs checking is at the top of the description.
    text = f"[VisionIQ draft] #{result.ticket.id} {name}".strip()
    return text[:MAX_TITLE_CHARS].rstrip(": ")


def _status(result: FixResult) -> str:
    reasons = [_REASON.get(code, code.replace("_", " ")) for code in result.reason_codes]
    because = "; ".join(reasons)
    if result.verdict == "VERIFIED":
        return (
            "**Verified in the sandbox.** The defect was reproduced with a test and this change "
            "passed every check VisionIQ ran."
        )
    if result.verdict == "FAIL":
        return (
            f"**Some checks did not pass** ({because}). Shared so an engineer can see what was "
            "tried."
        )
    if LOCAL_PROOF in result.reason_codes:
        others = "; ".join(
            _REASON.get(code, code.replace("_", " "))
            for code in result.reason_codes
            if code != LOCAL_PROOF
        )
        return (
            "**Tested on the VisionIQ fix machine.** The new tests fail on the original code and "
            "pass with the fix, and the tests near the change pass, run there with no AI; an "
            "engineer confirms the change before merging."
            + (f" Also check: {others}." if others else "")
        )
    return f"**Draft for review.** Points to check: {because or 'see the checks below'}."


_ICON = {"PASS": "✅", "FAIL": "❌"}
_SKIPPED = ("NOT_RUN", "NOT_APPLICABLE")


def _icon(status: str) -> str:
    return _ICON.get(status, "⚠️")


def _glance(result: FixResult) -> list[tuple[str, str]]:
    """One table row per sandbox check that ran: what was checked, and its result."""
    rows: list[tuple[str, str]] = []
    reproduced = _gate(result, "reproduction")
    if reproduced is not None:
        said = (
            f"Yes, fails for the predicted reason (runs {_runs(reproduced.execution_ids)})"
            if reproduced.status == "PASS"
            else f"{_MARK[reproduced.status]}: {_cell(reproduced.detail)}"
        )
        rows.append(("Defect reproduced before the change", f"{_icon(reproduced.status)} {said}"))
    candidate = _gate(result, "candidate_test")
    if candidate is not None and candidate.status != "NOT_RUN":
        said = (
            f"Yes (run {_runs(candidate.execution_ids)})"
            if candidate.status == "PASS"
            else _MARK[candidate.status]
        )
        rows.append(("New test passes with the change", f"{_icon(candidate.status)} {said}"))
    regression = _gate(result, "historical_regression")
    if regression is not None and regression.status not in _SKIPPED:
        tests = result.regression.tests
        failing = sorted(
            {f"`{test.test_path.rsplit('/', 1)[-1]}`" for test in tests if test.outcome != "PASS"}
        )
        if regression.status == "PASS":
            passed = sum(1 for test in tests if test.outcome == "PASS")
            said = f"{passed} still pass" if passed else "None found for this area"
        elif regression.status == "UNAVAILABLE":
            said = "UNAVAILABLE: no existing test of this area was found"
        elif failing:
            said = f"{len(failing)} not passing: {', '.join(failing[:4])}"
        else:
            said = f"{_MARK[regression.status]}: {_cell(regression.detail)}"
        rows.append(("Existing related tests", f"{_icon(regression.status)} {said}"))
    suite = _gate(result, "touched_suite")
    near = next((line for line in result.limitations if line.startswith(AFFECTED)), None)
    if near is not None:
        said = near[len(AFFECTED) :].split(";", 1)[0].strip()
        status = suite.status if suite is not None else "PASS"
        if said == NOT_APPLICABLE:
            shown = f"\u2796 Not applicable: {said}"
        elif said == NOT_CHECKED:
            shown = f"\u26a0\ufe0f Not checked here: {said}; the pipeline's full suite covers them"
        else:
            shown = f"{_icon(status)} {said}"
        rows.append(("Tests near the change", _cell(shown)))
        rows.append(("Full suite", "Runs in this repository's pipeline"))
    elif suite is not None and suite.status not in _SKIPPED:
        said = f"{_icon(suite.status)} {_MARK[suite.status]}"
        rows.append(("Project test suite (sandbox)", said))
    else:
        rows.append(("Project test suite", "Not run here; this repository's pipeline runs it"))
    performance = _gate(result, "performance")
    if performance is not None and performance.status not in _SKIPPED:
        said = "No slowdown" if performance.status == "PASS" else _cell(performance.detail)
        rows.append(("Performance", f"{_icon(performance.status)} {said}"))
    policy = _gate(result, "patch_policy")
    if policy is not None and policy.status not in _SKIPPED:
        said = "Within allowed files and size" if policy.status == "PASS" else _cell(policy.detail)
        rows.append(("Repository rules", f"{_icon(policy.status)} {said}"))
    return rows


def description(result: FixResult) -> str:
    """Markdown for the PR description: what a reviewer needs first, the technical trail after
    it. The API links the run page above "At a glance" when it opens the pull request."""
    reproduction = result.reproduction
    patch = result.patch
    attention = _attention(result)
    # Items to check come first: in the heading and before the summary.
    headline = (
        f"## \U0001f50e VisionIQ checks: \u26a0\ufe0f {len(attention)} item(s) need your attention"
        if attention
        else "## \U0001f50e VisionIQ checks"
    )
    # Azure DevOps shows "#<id>" as the work item with its title, so the title is not repeated.
    head = [
        headline,
        "",
        f"**VisionIQ draft for #{result.ticket.id}.** A proposal for an engineer to review; "
        "VisionIQ cannot approve or merge it.",
        "",
        _status(result),
    ]
    rows = _glance(result)
    if REVIEW_CLEAN in result.limitations:
        rows.append(("Second-pass review", "\u2705 No blocking findings"))
    elif REVIEW_NOT_MADE in result.limitations:
        rows.append(("Second-pass review", "\u26a0\ufe0f Not reviewed"))
    if attention:
        rows.append(("Items to check", f"\u26a0\ufe0f {len(attention)}, listed below"))
    head += [
        "",
        "### At a glance",
        "| Check | Result |",
        "| --- | --- |",
        *(f"| {check} | {said} |" for check, said in rows),
    ]
    if attention:
        shown = attention[:_MAX_ATTENTION]
        head += [
            "",
            "### \u26a0\ufe0f Please check before merging",
            *(f"- \u26a0\ufe0f **{_plain(_sentences(line))}**" for line in shown),
        ]
        if len(attention) > len(shown):
            head.append(f"- And {len(attention) - len(shown)} more, in the stored result.")
    summary: list[str] = []
    if patch is not None:
        cause = _plain(_sentences(patch.cause, 700)) if patch.cause else "Not stated."
        change = _plain(_sentences((patch.summary or "See the diff").rstrip(".") + ".", 500))
        summary += [
            f"- **Cause** (model's analysis, not yet checked by a person): {cause}",
            f"- **Change:** {change}",
        ]
    if reproduction.test is not None and reproduction.evidence is not None:
        # The test name is the model's text: a backtick in it would end the code span and let
        # the rest become markup (a link, a mention).
        # The method and file name only: the full id and path made the line unreadable.
        test_id = _cell(reproduction.test.test_id).rsplit(" > ", 1)[-1].replace("`", "'")
        test_file = reproduction.test.path.rsplit("/", 1)[-1].replace("`", "'")
        summary.append(f"- **Reproduction test:** `{test_id}` in `{test_file}`")
        if reproduction.evidence.failure_signature:
            # Inside a code span nothing is markup; a backtick in the text would end the span.
            failure = _sentences(_cell(reproduction.evidence.failure_signature), 200)
            failure = failure.replace("`", "'")
            summary.append(f"- **Before the change it failed with:** `{failure}`")
    if summary:
        head += ["", "### Summary", *summary]
    if patch is not None and patch.files:
        head += [
            "",
            "### Files changed",
            *(
                f"- `{file.path}` (+{file.added_lines} -{file.removed_lines})"
                for file in patch.files[:8]
            ),
        ]
    lines = [
        _sentences(line)
        for line in result.limitations
        if not line.startswith((*_ENVIRONMENT, ATTENTION, REVIEW_CLEAN, REVIEW_NOT_MADE, AFFECTED))
    ]
    # Seen live (PR 38851): the one scenario the test did not cover was cut by the limit, while
    # less important lines stayed. Must-see lines are all shown, first, and only repeated word for
    # word are dropped: two scenarios can share a long start. The limit applies to the rest.
    must = list(dict.fromkeys(line for line in lines if _must_see(line)))
    rest = [line for line in _distinct(must + lines) if not _must_see(line)][:_MORE_CHECKS]

    def checks(extra: list[str]) -> list[str]:
        # Limitations can quote a model's own words, so they are plain text too.
        return [
            "",
            "### Please check",
            *(f"- [ ] {_plain(line)}" for line in must + extra),
            "- [ ] Review the change; this repository's pipeline must pass before merging.",
        ]

    manifest = result.manifests[-1] if result.manifests else None
    trail = [
        "",
        "### Details",
        f"Baseline `{result.base_sha}`, sandbox candidate "
        f"`{patch.candidate_sha if patch and patch.candidate_sha else 'none'}`"
        + (f", iteration {patch.iteration}" if patch else "")
        + ".",
    ]
    if manifest is not None:
        runner = manifest.runner
        trail.append(
            f"Runner: {runner.kind}"
            + (f" `{runner.image}`" if runner.image else "")
            + f", network {runner.network}. Policy `{manifest.policy_revision}`. "
            f"Manifest `{manifest.sha256[:12]}`."
        )
    trail += [
        "",
        "| Check | Result | Detail | Runs |",
        "| --- | --- | --- | --- |",
        *(_gate_row(gate) for gate in result.gates),
        "",
        "| Run | Purpose | Code | Outcome | Exit | Log SHA-256 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    footer = [
        "",
        f"Full result: fix `{result.fix_id}`, run `{result.run_id}`.",
    ]

    tail = "\n".join(footer)
    # Over the limit, the optional checks are dropped first, then the technical details, so the
    # text is never cut mid-sentence.
    while rest and len("\n".join([*head, *checks(rest)])) + len(tail) > MAX_DESCRIPTION_CHARS:
        rest.pop()
    head += checks(rest)
    details = len("\n".join([*head, *trail])) + len(tail) <= MAX_DESCRIPTION_CHARS
    if not details:
        trail = ["", "The checks' details and every run are in the stored result."]
    fixed = "\n".join([*head, *trail])
    # Benchmark runs are many and all alike: one line for them, a row for every other run.
    benchmarks = [e.execution_id for e in result.executions if e.purpose == "benchmark"]
    if benchmarks and details:
        tail = (
            f"\n{len(benchmarks)} benchmark run(s): {benchmarks[0]} to {benchmarks[-1]}.\n" + tail
        )
    rows = [_execution_row(e) for e in result.executions if e.purpose != "benchmark" and details]
    kept: list[str] = []
    for index, row in enumerate(rows):
        remaining = len(rows) - index
        note = f"\n({remaining} more run(s) are in the stored result.)"
        if len(fixed) + sum(len(r) + 1 for r in kept) + len(row) + 1 + len(note) + len(tail) > (
            MAX_DESCRIPTION_CHARS
        ):
            tail = note + "\n" + tail
            break
        kept.append(row)
    text = "\n".join([fixed, *kept]) + "\n" + tail
    if len(text) > MAX_DESCRIPTION_CHARS:
        # Last resort: end at a whole line, never inside a word or a code span.
        text = text[: text.rfind("\n", 0, MAX_DESCRIPTION_CHARS)]
    return text


def pull_request(result: FixResult, target_branch: str) -> PullRequestDraft | None:
    """The draft PR for a result that has a committed candidate; None otherwise."""
    patch = result.patch
    if patch is None or patch.candidate_sha is None or patch.branch is None:
        return None
    return PullRequestDraft(
        source_branch=patch.branch,
        target_branch=target_branch,
        base_sha=result.base_sha,
        head_sha=patch.candidate_sha,
        work_item_id=result.ticket.id,
        title=title(result),
        description=description(result),
        checks=gate_rules.pull_request_checks(result.gates, patch.candidate_sha),
    )
