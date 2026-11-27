"""Learning from outcomes: what people did with VisionIQ's earlier fixes and advice reaches the
next fix of the ticket or of the same files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brief_support import ScriptedProvider, gateway_for
from defect_support import (
    SAFE_FIX,
    TEST_ANSWER,
    FakeFixSources,
    FakeRunner,
    honest,
    make_demo,
    request,
    settings,
)
from test_defect_local_pipeline import Machine, fixed, local

from app.defect.outcomes import MAX_LESSONS, PastFix, RatedAdvice, lessons
from app.defect.pipeline import run_fix

SOURCE_PATH = "src/payments/retry.py"


def test_the_same_tickets_own_merged_fix_comes_first() -> None:
    found = lessons(
        "4711",
        [
            PastFix("900", "completed", False, (SOURCE_PATH,)),
            PastFix("4711", "completed", True, (SOURCE_PATH,)),
        ],
        [],
    )

    assert found[0].startswith("An earlier VisionIQ fix for this ticket (it changed retry.py)")
    assert "merged only after people changed" in found[0]
    assert (
        found[1]
        == "An earlier VisionIQ fix for ticket 900 (it changed retry.py) was merged as proposed."
    )


def test_an_abandoned_fix_teaches_nothing() -> None:
    # Seen live (117024): drafts abandoned while cleaning up test runs told the next fixer that
    # its correct approach had been rejected. No reason is recorded for an abandoned PR.
    found = lessons(
        "4711",
        [
            PastFix("4711", "abandoned", False, (SOURCE_PATH,), "The retry counter is reset."),
            PastFix("900", "abandoned", True, (SOURCE_PATH,)),
        ],
        [],
    )

    assert found == ()


def test_rejected_and_changed_advice_carry_the_engineers_note() -> None:
    found = lessons(
        "4711",
        [],
        [
            RatedAdvice(
                "ADV-002", "REJECTED", "Add a lock around the retry.", "we use a queue here"
            ),
            RatedAdvice("ADV-003", "MODIFIED", "Log the payment id."),
        ],
    )

    assert found == (
        'Engineers rejected this advice on the ticket\'s brief: "Add a lock around the retry.". '
        "Their note: we use a queue here",
        'Engineers changed this advice on the ticket\'s brief: "Log the payment id.".',
    )


def test_changed_fixes_in_the_same_files_warn_and_one_merged_fix_is_kept() -> None:
    found = lessons(
        "4711",
        [
            PastFix("801", "completed", False, ("a.py",)),
            PastFix("802", "completed", True, ("a.py", "b.py", "c.py", "d.py")),
            PastFix("803", "completed", False, ("a.py",)),
        ],
        [],
    )

    assert (
        "ticket 802 (it changed a.py, b.py, c.py and 1 more) was merged only after people changed"
        in found[0]
    )
    assert found[1].endswith("ticket 801 (it changed a.py) was merged as proposed.")
    assert len(found) == 2


def test_lessons_stay_few_and_short() -> None:
    many = [PastFix(str(n), "completed", True, ("a.py",)) for n in range(20)]

    found = lessons("4711", many, [])

    assert len(found) == MAX_LESSONS
    assert all(len(line) < 400 for line in found)


def test_the_cloud_fixer_is_shown_the_lessons_next_to_its_facts(tmp_path: Path) -> None:
    seen: list[tuple[str, ...]] = []
    answers = [TEST_ANSWER, SAFE_FIX]

    def answer(task: Any, context: Any) -> Any:
        seen.append(tuple(context.facts))
        return answers[min(len(seen), len(answers)) - 1]

    demo = make_demo(tmp_path)
    sources = FakeFixSources(
        lessons=("An earlier VisionIQ fix for this ticket was abandoned by the team.",)
    )

    outcome = run_fix(
        request(demo),
        sources,
        gateway_for(ScriptedProvider("claude", answer)),
        demo.policy,
        settings(tmp_path),
        lambda _policy: FakeRunner(honest),
        lambda: 0.0,
    )

    assert outcome.result.verdict == "VERIFIED"
    assert seen and all(
        any("was abandoned by the team" in fact for fact in facts) for facts in seen
    )


def test_the_task_for_a_developers_machine_carries_the_lessons(tmp_path: Path) -> None:
    machine = Machine(fixed)
    sources = FakeFixSources(
        lessons=('Engineers rejected this advice on the ticket\'s brief: "x".',)
    )

    local(tmp_path, machine, sources=sources)

    (task,) = machine.tasks.values()
    assert task["knowledge"]["lessons"] == [
        'Engineers rejected this advice on the ticket\'s brief: "x".'
    ]


class Unreadable(FakeFixSources):
    def past_outcomes(self, project_id: str, ticket_id: str, paths: Any) -> tuple[str, ...]:
        raise RuntimeError("database unavailable")


def test_a_run_never_fails_because_the_outcomes_cannot_be_read(tmp_path: Path) -> None:
    demo = make_demo(tmp_path)

    outcome = run_fix(
        request(demo),
        Unreadable(),
        gateway_for(ScriptedProvider("claude", [TEST_ANSWER, SAFE_FIX])),
        demo.policy,
        settings(tmp_path),
        lambda _policy: FakeRunner(honest),
        lambda: 0.0,
    )

    assert outcome.result.verdict == "VERIFIED"


def test_lessons_are_masked_before_they_reach_a_prompt() -> None:
    # Found in review: an engineer's rating note reached prompts and the fix task unmasked.
    from app.defect.outcomes import RatedAdvice, lessons

    advice = RatedAdvice(
        "ADV-001", "REJECTED", "Retry the payment", "Wrong: password=Hunter2Secret was in the log"
    )

    out = " ".join(lessons("1", (), (advice,)))

    assert "Retry the payment" in out and "Hunter2Secret" not in out and "[REDACTED" in out
