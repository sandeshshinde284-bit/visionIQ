"""The draft pull request's title names the ticket once and carries no copied ticket tags."""

from __future__ import annotations

import pytest

from app.defect.report import MAX_TITLE_CHARS, ticket_name


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        # Seen live (117024).
        (
            "Bug 117024: [VisionIQ E2E] ITSO: Continue Button Remains Disabled When Railcard "
            "Option Is Selected as None",
            "ITSO: Continue Button Remains Disabled When Railcard Option Is Selected as None",
        ),
        ("Bug 4711: customer charged twice", "customer charged twice"),
        ("Task #4711 - [Pilot] [E2E] retry fails", "retry fails"),
        ("User Story 4711: add an option", "add an option"),
        ("customer charged twice", "customer charged twice"),
        # Another ticket's number, or a tag later in the title, is kept.
        ("Bug 999: duplicate of 4711", "Bug 999: duplicate of 4711"),
        ("Payment [card] refused", "Payment [card] refused"),
        ("  Bug   4711:   spaced    out  ", "spaced out"),
    ],
)
def test_the_ticket_name_drops_its_own_number_and_leading_tags(stored: str, expected: str) -> None:
    assert ticket_name(stored, "4711" if "117024" not in stored else "117024") == expected


def test_the_title_names_the_ticket_once() -> None:
    from types import SimpleNamespace

    from app.defect.report import title

    result = SimpleNamespace(
        ticket=SimpleNamespace(
            id="117024",
            title="Bug 117024: [VisionIQ E2E] ITSO: Continue Button Remains Disabled When "
            "Railcard Option Is Selected as None",
        )
    )

    made = title(result)  # type: ignore[arg-type]

    assert made == (
        "[VisionIQ draft] #117024 ITSO: Continue Button Remains Disabled When Railcard "
        "Option Is Selected as None"
    )
    assert made.count("117024") == 1 and len(made) <= MAX_TITLE_CHARS


def test_a_ticket_with_no_title_still_gets_one() -> None:
    from types import SimpleNamespace

    from app.defect.report import title

    made = title(SimpleNamespace(ticket=SimpleNamespace(id="4711", title="")))  # type: ignore[arg-type]

    assert made == "[VisionIQ draft] #4711"
