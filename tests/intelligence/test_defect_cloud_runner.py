"""S11-02: the cloud_run_job runner against a fake Cloud Run and Cloud Storage."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from urllib.parse import unquote

import pytest
import structlog.testing
from pydantic import ValidationError

from app.defect.cloud_runner import (
    SANDBOX_FAILED,
    SANDBOX_UNAVAILABLE,
    STARTUP_SECONDS,
    CloudRunJobRunner,
)
from app.defect.policy import RunnerPolicy
from app.defect.runner import LAUNCH_FAILED

IMAGE = "europe-west1-docker.pkg.dev/p/r/room@sha256:" + "a" * 64
JOB = "projects/p/locations/europe-west3/jobs/room"
EXECUTION = f"{JOB}/executions/room-x1"


class Response:
    def __init__(self, status: int, body: object = None, content: bytes = b"") -> None:
        self.status_code = status
        self._body = body
        self.content = content

    def json(self) -> object:
        return self._body


def _tar(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakeCloud:
    """Cloud Run and Cloud Storage as the runner sees them; the job 'runs' when first polled."""

    def __init__(
        self,
        result: dict | None,
        *,
        start_status: int = 200,
        finishes: bool = True,
        start_failures: int = 0,
    ):
        self.objects: dict[str, bytes] = {}
        self.start_failures = start_failures
        self.result = result
        self.start_status = start_status
        self.finishes = finishes
        self.started: dict | None = None
        self.cancelled = False
        self.deleted: list[str] = []
        self.ran = False

    def _name(self, url: str) -> str:
        return unquote(url.rsplit("/o/", 1)[1])

    def post(self, url: str, json=None, data=None, params=None, headers=None, timeout=None):
        if url.endswith(":run"):
            if self.start_failures:
                self.start_failures -= 1
                return Response(503, {})
            self.started = json
            if self.start_status != 200:
                return Response(self.start_status, {})
            return Response(200, {"metadata": {"name": EXECUTION}})
        if url.endswith(":cancel"):
            self.cancelled = True
            return Response(200, {})
        self.objects[params["name"]] = data
        return Response(200, {})

    def get(self, url: str, params=None, headers=None, timeout=None):
        if url.endswith(JOB):
            return Response(200, {"template": {"template": {"containers": [{"image": IMAGE}]}}})
        if url.endswith(EXECUTION):
            if not self.ran:
                self.ran = True
                self._run()
            if not self.finishes:
                return Response(200, {"runningCount": 1})
            return Response(200, {"completionTime": "2026-11-20T12:00:00Z", "succeededCount": 1})
        name = self._name(url)
        if name not in self.objects:
            return Response(404)
        return Response(200, content=self.objects[name])

    def delete(self, url: str, timeout=None):
        self.deleted.append(self._name(url))
        self.objects.pop(self._name(url), None)
        return Response(204)

    def _run(self) -> None:
        name = next(name for name in self.objects if name.endswith("input.tar.gz"))
        prefix = name.rsplit("input.tar.gz", 1)[0]
        with tarfile.open(fileobj=io.BytesIO(self.objects[prefix + "input.tar.gz"])) as tar:
            self.input_names = sorted(tar.getnames())
        if not self.finishes or self.result is None:
            return
        self.objects[prefix + "log.txt"] = b"1 failed"
        self.objects[prefix + "output.tar.gz"] = _tar({"./X1.xml": b"<testsuite/>"})
        self.objects[prefix + "result.json"] = json.dumps(self.result).encode()


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _policy(**changes) -> RunnerPolicy:
    values = {
        "kind": "cloud_run_job",
        "job": "room",
        "region": "europe-west3",
        "env": {"CI": "true"},
    }
    return RunnerPolicy(**{**values, **changes})


def _runner(cloud: FakeCloud, clock: Clock | None = None) -> CloudRunJobRunner:
    clock = clock or Clock()
    return CloudRunJobRunner(
        _policy(),
        "p",
        "bucket",
        session=cloud,
        token_for=lambda prefix: f"scoped-for-{prefix}",
        sleep=clock.sleep,
        clock=clock,
    )


def _tree(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    (tree / ".visioniq-out").mkdir(parents=True)
    (tree / "src").mkdir()
    (tree / "src" / "app.ts").write_text("export const x = 1\n", encoding="utf-8")
    return tree


def test_an_execution_runs_in_the_job_and_its_report_comes_back(tmp_path: Path) -> None:
    cloud = FakeCloud({"exit_code": 1, "timed_out": False})
    tree = _tree(tmp_path)
    log = tmp_path / "X1.log"

    result = _runner(cloud).run(["pwsh", "-File", "t.ps1"], tree, 900, log)

    assert result.exit_code == 1 and not result.timed_out and result.error is None
    assert (tree / ".visioniq-out" / "X1.xml").read_bytes() == b"<testsuite/>"
    assert log.read_bytes() == b"1 failed"
    assert "./src/app.ts" in cloud.input_names
    started = cloud.started["overrides"]
    container = started["containerOverrides"][0]
    assert container["args"] == ["pwsh", "-File", "t.ps1"]
    environment = {item["name"]: item["value"] for item in container["env"]}
    prefix = environment["VISIONIQ_SANDBOX_PREFIX"]
    assert prefix.startswith("defect-runs/") and prefix.endswith("/")
    assert environment["VISIONIQ_SANDBOX_TOKEN"] == f"scoped-for-{prefix}"
    assert environment["VISIONIQ_SANDBOX_BUCKET"] == "bucket"
    assert environment["VISIONIQ_SANDBOX_TIMEOUT"] == "900"
    assert environment["CI"] == "true"
    assert started["timeout"] == f"{900 + STARTUP_SECONDS}s" and started["taskCount"] == 1
    assert cloud.objects == {}  # the run's folder is removed


def test_each_run_logs_where_its_time_went(tmp_path: Path) -> None:
    cloud = FakeCloud({"exit_code": 0, "timed_out": False})

    with structlog.testing.capture_logs() as logs:
        _runner(cloud).run(["t"], _tree(tmp_path), 60, tmp_path / "X1.log")

    timing = next(entry for entry in logs if entry["event"] == "sandbox_run_timing")
    assert {"pack_ms", "upload_ms", "start_ms", "job_ms"} <= timing.keys()
    assert timing["input_bytes"] > 0


def test_a_command_that_ran_out_of_time_is_a_timeout(tmp_path: Path) -> None:
    cloud = FakeCloud({"exit_code": None, "timed_out": True})

    result = _runner(cloud).run(["t"], _tree(tmp_path), 60, tmp_path / "X1.log")

    assert result.timed_out and result.exit_code is None and result.error is None


def test_a_job_that_never_ends_is_stopped_at_its_deadline(tmp_path: Path) -> None:
    cloud = FakeCloud(None, finishes=False)
    clock = Clock()

    result = _runner(cloud, clock).run(["t"], _tree(tmp_path), 60, tmp_path / "X1.log")

    assert cloud.cancelled and result.timed_out and result.exit_code is None
    assert clock.now >= 60 + STARTUP_SECONDS


def test_a_room_that_reports_nothing_is_an_environment_error(tmp_path: Path) -> None:
    cloud = FakeCloud(None)

    result = _runner(cloud).run(["t"], _tree(tmp_path), 60, tmp_path / "X1.log")

    assert result.error == SANDBOX_FAILED and result.exit_code is None and not result.timed_out


def test_a_job_that_cannot_start_leaves_nothing_behind(tmp_path: Path) -> None:
    cloud = FakeCloud({"exit_code": 0, "timed_out": False}, start_status=403)

    result = _runner(cloud).run(["t"], _tree(tmp_path), 60, tmp_path / "X1.log")

    assert result.error == SANDBOX_UNAVAILABLE and cloud.objects == {}
    assert any(name.endswith("input.tar.gz") for name in cloud.deleted)


def test_a_launch_that_fails_for_a_moment_is_retried_not_reported(tmp_path: Path) -> None:
    # Seen live (117024, 20 Nov): six launch failures in a row ended the run as BLOCKED.
    cloud = FakeCloud({"exit_code": 1, "timed_out": False}, start_failures=2)
    clock = Clock()

    result = _runner(cloud, clock).run(["t"], _tree(tmp_path), 60, tmp_path / "X1.log")

    assert result.error is None and result.exit_code == 1
    assert clock.now >= 30  # waited 10 s, then 20 s, before the third launch


def test_a_git_checkout_is_never_sent(tmp_path: Path) -> None:
    cloud = FakeCloud({"exit_code": 0, "timed_out": False})
    tree = _tree(tmp_path)
    (tree / ".git").mkdir()

    result = _runner(cloud).run(["t"], tree, 60, tmp_path / "X1.log")

    assert result.error == LAUNCH_FAILED and cloud.started is None


def test_the_record_names_the_image_the_job_runs_and_its_network() -> None:
    described = _runner(FakeCloud(None)).describe()

    assert described.kind == "cloud_run_job" and described.image == IMAGE
    assert described.network == "google_apis_only"


@pytest.mark.parametrize(
    "changes",
    [{"job": None}, {"job": "Bad_Name"}, {"region": None}, {"image": "room:latest"}],
)
def test_the_policy_refuses_an_incomplete_cloud_run_job(changes: dict) -> None:
    with pytest.raises(ValidationError):
        _policy(**changes)


def test_the_policy_still_refuses_a_credential_for_the_room() -> None:
    with pytest.raises(ValidationError):
        _policy(env={"SANDBOX_TOKEN": "x"})


# ---- upload_once: the workspace once per fix run, then only what each execution changes ---------


def _upload_once_runner(cloud: FakeCloud) -> CloudRunJobRunner:
    clock = Clock()
    return CloudRunJobRunner(
        _policy(upload_once=True),
        "p",
        "bucket",
        session=cloud,
        token_for=lambda prefix: f"scoped-for-{prefix}",
        sleep=clock.sleep,
        clock=clock,
    )


def _names(archive: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return sorted(tar.getnames())


def test_the_workspace_is_uploaded_once_and_then_only_what_differs(tmp_path: Path) -> None:
    # Seen live: every execution packed and uploaded the whole repository, about 280 MB, 16 to 20
    # times per fix run.
    cloud = FakeCloud({"exit_code": 0, "timed_out": False})
    runner = _upload_once_runner(cloud)
    tree = _tree(tmp_path)
    (tree / "src" / "other.ts").write_text("export const y = 2\n", encoding="utf-8")

    first, base = runner._input(tree)

    assert base is not None and base in cloud.objects
    assert "./src/app.ts" in _names(cloud.objects[base])  # the whole tree, once
    assert _names(first) == [".visioniq-deleted", ".visioniq-out"]  # nothing differs yet

    (tree / "src" / "app.ts").write_text("export const x = 3\n", encoding="utf-8")
    (tree / "src" / "new.ts").write_text("export const z = 4\n", encoding="utf-8")
    (tree / "src" / "other.ts").unlink()
    second, again = runner._input(tree)

    assert again == base
    assert _names(second) == [".visioniq-deleted", ".visioniq-out", "src/app.ts", "src/new.ts"]
    with tarfile.open(fileobj=io.BytesIO(second)) as tar:
        assert tar.extractfile(".visioniq-deleted").read() == b"src/other.ts\n"

    runner.close()
    assert base not in cloud.objects  # removed when the fix run ends


def test_with_a_base_the_room_is_told_where_it_is_and_may_read_it(tmp_path: Path) -> None:
    cloud = FakeCloud({"exit_code": 0, "timed_out": False})
    runner = _upload_once_runner(cloud)

    result = runner.run(["t"], _tree(tmp_path), 60, tmp_path / "X1.log")

    assert result.exit_code == 0
    environment = {
        e["name"]: e["value"] for e in cloud.started["overrides"]["containerOverrides"][0]["env"]
    }
    base = environment["VISIONIQ_SANDBOX_BASE"]
    prefix = environment["VISIONIQ_SANDBOX_PREFIX"]
    root = base.rsplit("base.tar.gz", 1)[0]
    assert prefix.startswith(root) and prefix != root  # each execution in the fix run's folder
    assert environment["VISIONIQ_SANDBOX_TOKEN"] == f"scoped-for-{root}"  # not the whole bucket


def test_without_upload_once_nothing_changes_for_the_room(tmp_path: Path) -> None:
    cloud = FakeCloud({"exit_code": 0, "timed_out": False})

    _runner(cloud).run(["t"], _tree(tmp_path), 60, tmp_path / "X1.log")

    names = {e["name"] for e in cloud.started["overrides"]["containerOverrides"][0]["env"]}
    assert "VISIONIQ_SANDBOX_BASE" not in names
