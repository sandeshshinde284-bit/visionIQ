"""Phase 2: fix tasks for a developer's machine and what comes back from it."""

from __future__ import annotations

import json
from typing import Any

from app.defect.guardrails import hides_tests
from app.defect.local_fix import (
    HEARTBEAT_PREFIX,
    BucketChannel,
    brief_knowledge,
    build_task,
    machine_steps,
    parse_result,
    pull_request_url,
    wait_for_result,
    work_item_url,
)

RUN = "07baa7ce-821d-491c-bf26-a688f7616697"
BASE = "1e80ea285ec61abbbecec0c03cdf1a6d1a7ec5e8"


def result(**changes: Any) -> dict[str, Any]:
    value = {
        "task_version": 1,
        "run_id": RUN,
        "base_sha": BASE,
        "status": "fixed",
        "cause": "Continue stays disabled when None is chosen again.",
        "summary": "Emit the selection again and enable Continue on load.",
        "tests": [
            {
                "path": "ui/src/RailcardList.test.ts",
                "test_ids": ["RailcardList > emits again for None"],
                "content": "test",
                "change": "added",
                "red": {"outcome": "FAIL_TARGET_SIGNATURE", "signature": "expected emit"},
                "green": {"outcome": "PASS"},
            }
        ],
        "changes": [{"path": "ui/src/RailcardList.vue", "content": "<template/>"}],
        "suite": {"outcome": "PASS", "cases": 1722},
        "machine": {"os": "windows", "architecture": "x86_64"},
        "agent": {"name": "claude-code", "version": "2.3.0"},
    }
    value.update(changes)
    return value


def raw(value: dict[str, Any]) -> bytes:
    return json.dumps(value).encode()


def test_a_result_for_this_run_and_commit_is_accepted() -> None:
    parsed, problem = parse_result(raw(result()), RUN, BASE)

    assert problem == "" and parsed is not None
    assert parsed.tests[0].red.outcome == "FAIL_TARGET_SIGNATURE"
    assert parsed.changes[0].path == "ui/src/RailcardList.vue"


def test_a_result_for_another_run_or_commit_is_refused() -> None:
    assert parse_result(raw(result(run_id="other")), RUN, BASE)[0] is None
    assert parse_result(raw(result(base_sha="a" * 40)), RUN, BASE)[0] is None


def test_unsafe_or_repeated_paths_are_refused() -> None:
    escape = result(changes=[{"path": "../outside.ts", "content": "x"}])
    twice = result(changes=[{"path": "a.ts", "content": "x"}, {"path": "a.ts", "content": "y"}])

    assert parse_result(raw(escape), RUN, BASE)[0] is None
    assert parse_result(raw(twice), RUN, BASE)[0] is None


def test_a_fixed_result_needs_a_test_and_a_change() -> None:
    assert parse_result(raw(result(changes=[])), RUN, BASE)[0] is None
    assert parse_result(raw(result(tests=[])), RUN, BASE)[0] is None


def test_unknown_fields_and_bad_json_are_refused() -> None:
    assert parse_result(raw(result(extra="x")), RUN, BASE)[0] is None
    assert parse_result(b"{not json", RUN, BASE)[0] is None


def test_the_task_names_where_the_result_goes_and_carries_the_knowledge() -> None:
    task = build_task(
        run_id=RUN,
        ticket={"project": "p", "id": "117024", "title": "t", "text": "x"},
        repository={"id": "KIOSK_TVM", "source": "https://example/repo"},
        base_sha=BASE,
        knowledge={"brief_files": ["a.vue"], "similar_fixes": []},
        rules={"writable_paths": ["**/*.vue"]},
        deadline_epoch=1000.5,
    )

    assert task["result_object"] == f"fix-results/{RUN}/result.json"
    assert task["knowledge"]["brief_files"] == ["a.vue"]
    assert task["deadline_epoch"] == 1000


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Channel:
    def __init__(self, answers: list[Any]) -> None:
        self.answers = answers
        self.reads = 0

    def get(self, name: str) -> bytes | None:
        self.reads += 1
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_the_wait_ends_when_the_result_arrives_and_survives_a_failed_read() -> None:
    clock = Clock()
    channel = Channel([None, RuntimeError("download_http_503"), b"{}"])

    found = wait_for_result(channel, "r", 60, 10, clock, clock.sleep)  # type: ignore[arg-type]

    assert found == b"{}" and channel.reads == 3 and clock.now == 20


def test_the_wait_gives_up_when_no_machine_answers() -> None:
    clock = Clock()

    found = wait_for_result(Channel([]), "r", 60, 10, clock, clock.sleep)  # type: ignore[arg-type]

    assert found is None and clock.now <= 60


class Session:
    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> Any:
        self.posts.append({"url": url, **kwargs})
        return type("R", (), {"status_code": 200})()

    def get(self, url: str, **kwargs: Any) -> Any:
        return type("R", (), {"status_code": 404, "content": b""})()


def test_the_channel_writes_json_objects_and_reads_missing_as_none() -> None:
    session = Session()
    channel = BucketChannel("bucket", session)

    channel.put("fix-tasks/r.json", {"b": 1, "a": 2})

    sent = session.posts[0]
    assert sent["params"] == {"uploadType": "media", "name": "fix-tasks/r.json"}
    assert json.loads(sent["data"]) == {"a": 2, "b": 1}
    assert channel.get("fix-results/r/result.json") is None


def test_the_brief_reaches_the_task_as_its_conclusions_not_only_file_names() -> None:
    document = {
        "advice": [
            {
                "advice_id": "ADV-001",
                "kind": "likely_cause",
                "statement": "The flag is reset only on the first choice.",
                "evidence_ids": ["E1"],
                "support": [{"evidence_id": "E1", "quote": "first"}],
                "evidence_state": "SUPPORTED",
            }
        ],
        "risk": {"band": "MODERATE", "explanation": "Two recent fixes here.", "factors": []},
        "predicted_scope": [
            {"path": "src/a.vue", "basis": "named_in_ticket", "confidence": "exact"}
        ],
        "evidence": [
            {"id": "E1", "kind": "work_item", "title": "Bug 9", "url": None, "snippet": "x"}
        ],
        "limitations": ["No screenshot was readable.", 7],
    }

    brief = brief_knowledge(document)

    assert brief["advice"] == [
        {
            "id": "ADV-001",
            "kind": "likely_cause",
            "statement": "The flag is reset only on the first choice.",
            "evidence_ids": ["E1"],
            "evidence_state": "SUPPORTED",
        }
    ]
    assert brief["risk"] == {"band": "MODERATE", "explanation": "Two recent fixes here."}
    assert brief["predicted_files"][0]["basis"] == "named_in_ticket"
    assert brief["limitations"] == ["No screenshot was readable."]
    assert brief_knowledge(None) == {} and brief_knowledge({"advice": "not a list"})["advice"] == []


def test_links_to_the_ticket_and_to_a_past_fix_pull_request() -> None:
    assert (
        work_item_url("https://dev.azure.com/org/", "Genoa Kiosk", "117024")
        == "https://dev.azure.com/org/Genoa%20Kiosk/_workitems/edit/117024"
    )
    assert work_item_url(None, "p", "1") is None
    source = "https://dev.azure.com/org/Genoa%20Kiosk/_git/KIOSK_TVM"
    assert pull_request_url(source, "PR 38324") == f"{source}/pullrequest/38324"
    assert pull_request_url(source, "commit 1e80ea285ec6") is None
    assert pull_request_url("/local/repo", "PR 1") is None


def test_a_skipped_or_focused_test_is_noticed() -> None:
    old = "it('a', () => {\n  expect(1).toBe(1);\n});\n"

    assert not hides_tests(old, old + "it('b', () => {\n  expect(2).toBe(2);\n});\n")
    assert hides_tests(old, old + "it.only('b', () => {\n  expect(2).toBe(2);\n});\n")
    assert hides_tests(old, old.replace("it('a'", "it.skip('a'"))


def test_an_assertion_made_always_true_is_refused() -> None:
    # Found in review: an unrelated `expect(w.price()).toBe(12)` made `expect(true).toBe(true)`
    # was accepted as an updated existing test.
    from app.defect.guardrails import updated_tests_problem

    old = "it('price', () => {\n  expect(w.price()).toBe(12);\n});\n"
    for weakened in ("expect(true).toBe(true);", "expect(w.price()).toBe(w.price());"):
        problem, _, _ = updated_tests_problem(
            old, old.replace("expect(w.price()).toBe(12);", weakened)
        )
        assert problem and "never fail" in problem
    problem, touched, _ = updated_tests_problem(old, old.replace("toBe(12)", "toBe(14)"))
    assert problem is None and touched == ["expect(w.price()).toBe(12);"]
    assert updated_tests_problem(
        "def test_a():\n    assert total() == 4\n", "def test_a():\n    assert True\n"
    )[0]


def test_every_agents_heartbeat_is_listed_with_its_time() -> None:
    class Listing:
        def get(self, url: str, **kwargs: Any) -> Any:
            self.url, self.params = url, kwargs["params"]
            body = {
                "items": [
                    {"name": "fix-agents/a1.json", "updated": "2026-11-28T15:05:16.9Z"},
                    {"name": "fix-agents/b2.json", "updated": "2026-11-28T15:07:00Z"},
                ]
            }
            return type("R", (), {"status_code": 200, "json": lambda self: body})()

    session = Listing()
    beats = BucketChannel("bucket", session).list(HEARTBEAT_PREFIX)

    assert session.url.endswith("/b/bucket/o")
    assert session.params["prefix"] == "fix-agents/"
    # The most recent first.
    assert [name for name, _ in beats] == ["fix-agents/b2.json", "fix-agents/a1.json"]
    assert beats[1][1].isoformat().startswith("2026-11-28T15:05:16")


def test_every_page_of_heartbeats_is_read_and_the_newest_kept() -> None:
    pages = [
        {
            "items": [{"name": "fix-agents/old.json", "updated": "2026-01-01T00:00:00Z"}],
            "nextPageToken": "p2",
        },
        {"items": [{"name": "fix-agents/zz-new.json", "updated": "2026-11-28T15:00:00Z"}]},
    ]
    tokens: list[Any] = []

    class Paged:
        def get(self, url: str, **kwargs: Any) -> Any:
            tokens.append(kwargs["params"].get("pageToken"))
            body = pages[len(tokens) - 1]
            return type("R", (), {"status_code": 200, "json": lambda self: body})()

    beats = BucketChannel("bucket", Paged()).list(HEARTBEAT_PREFIX, limit=1)

    assert tokens == [None, "p2"]
    assert [name for name, _ in beats] == ["fix-agents/zz-new.json"]


def test_only_known_machine_steps_with_plain_facts_are_shown() -> None:
    raw = json.dumps(
        {
            "run_id": RUN,
            "steps": [
                {"step": "fix_started", "at": "2026-11-29T11:30:13Z", "facts": {"model": "opus"}},
                {"step": "fix_done", "facts": {"turns": 74, "status": "x", "note": "<b>hi</b>"}},
                {"step": "rm -rf", "facts": {}},
            ],
        }
    ).encode()

    steps = machine_steps(raw, RUN)

    assert [s["step"] for s in steps] == ["fix_started", "fix_done"]
    assert steps[0]["facts"] == {"model": "opus"}
    assert steps[1]["facts"] == {"turns": 74}  # no reserved name, no markup
    assert machine_steps(raw, "another-run") == []


def test_no_heartbeat_lists_none() -> None:
    class Empty:
        def get(self, url: str, **kwargs: Any) -> Any:
            return type("R", (), {"status_code": 200, "json": lambda self: {}})()

    assert BucketChannel("bucket", Empty()).list(HEARTBEAT_PREFIX) == []


def test_the_wait_ends_when_told_to_stop() -> None:
    from app.defect.local_fix import wait_for_result

    class Empty:
        def get(self, name: str) -> None:
            return None

    clock = {"now": 0.0}
    found = wait_for_result(
        Empty(),  # type: ignore[arg-type]
        "r",
        3600,
        10,
        lambda: clock["now"],
        lambda seconds: clock.update(now=clock["now"] + seconds),
        lambda: clock["now"] >= 900,
    )

    assert found is None and clock["now"] == 900
