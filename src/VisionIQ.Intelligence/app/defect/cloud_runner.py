"""S11-02: a runner that hands each execution to a short-lived Cloud Run job

The service never runs generated code itself, and Cloud Run has no Docker daemon. Each execution
is therefore sent to the project's own test-room job, which knows nothing of VisionIQ beyond one
small contract (``scripts/defect-sandbox/visioniq-sandbox.sh``):

1. the tree (an export of one commit, never a Git checkout) is packed and uploaded to
   ``gs://<bucket>/defect-runs/<id>/input.tar.gz``;
2. the job is started with the recipe as its arguments and a short-lived token that can only
   read and write objects under that one folder (a Credential Access Boundary);
3. the job unpacks the tree, runs the command under a time limit as an unprivileged user and
   uploads ``result.json`` (exit code), ``log.txt`` and ``output.tar.gz`` (the report folder);
4. the runner reads them back into the tree and removes the folder.

The test room runs as a service account without roles, and its network reaches Google APIs only:
no database password, no VisionIQ token, no internet. What the job runs (image, tools, memory) is
deployed with the project; the image actually used is read from the job and recorded.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tarfile
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import structlog

from app.defect.policy import RunnerPolicy
from app.defect.runner import LAUNCH_FAILED, MAX_LOG_BYTES, RunResult, store_log
from app.defect.schema import RunnerInfo
from app.defect.workspace import OUTPUT_DIR

RUN_API = "https://run.googleapis.com/v2"
STORAGE_API = "https://storage.googleapis.com"
PREFIX = "defect-runs"
SANDBOX_FAILED = "sandbox_failed"
SANDBOX_UNAVAILABLE = "sandbox_unavailable"
# Job start-up and the transfers on both ends, on top of the command's own time limit.
STARTUP_SECONDS = 300
POLL_SECONDS = 5.0
# Upload and job start, tried this often before a run is reported as unavailable.
LAUNCH_ATTEMPTS = 3
LAUNCH_BACKOFF_SECONDS = 10.0
MAX_INPUT_BYTES = 1024 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
MAX_RESULT_BYTES = 64 * 1024
FILES = ("input.tar.gz", "result.json", "log.txt", "output.tar.gz")


def _scoped_token(source: Any, bucket: str, prefix: str) -> str:
    """A token that can read and create objects under ``prefix`` only, valid about an hour."""
    from google.auth import downscoped
    from google.auth.transport.requests import Request

    request = Request()
    source.refresh(request)  # a fresh source token gives the scoped token its full lifetime
    rule = downscoped.AccessBoundaryRule(
        available_resource=f"//storage.googleapis.com/projects/_/buckets/{bucket}",
        available_permissions=[
            "inRole:roles/storage.objectViewer",
            "inRole:roles/storage.objectCreator",
        ],
        availability_condition=downscoped.AvailabilityCondition(
            expression=(f"resource.name.startsWith('projects/_/buckets/{bucket}/objects/{prefix}')")
        ),
    )
    scoped = downscoped.Credentials(
        source_credentials=source,
        credential_access_boundary=downscoped.CredentialAccessBoundary(rules=[rule]),
    )
    scoped.refresh(request)
    return str(scoped.token)


class CloudRunJobRunner:
    def __init__(
        self,
        policy: RunnerPolicy,
        project: str,
        bucket: str,
        session: Any = None,
        token_for: Callable[[str], str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        assert policy.job is not None and policy.region is not None  # checked by the policy
        self._policy = policy
        self._project = project
        self._bucket = bucket
        self._job = f"projects/{project}/locations/{policy.region}/jobs/{policy.job}"
        self._sleep = sleep
        self._clock = clock
        self._image: str | None = policy.image
        self._image_read = False
        if session is None or token_for is None:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession

            credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            session = session or AuthorizedSession(credentials)
            token_for = token_for or (lambda prefix: _scoped_token(credentials, bucket, prefix))
        self._session = session
        self._token_for = token_for
        # upload_once: one folder per fix run, holding the workspace uploaded once (base.tar.gz)
        # and a subfolder per execution with only the files that differ from it.
        self._root = f"{PREFIX}/{uuid.uuid4().hex}/"
        self._base_object = self._root + "base.tar.gz"
        self._base: dict[str, str] | None = None

    def close(self) -> None:
        """Remove the workspace uploaded for this fix run, if any."""
        if self._base is not None:
            with contextlib.suppress(Exception):
                self._session.delete(self._object(self._base_object), timeout=30)
            self._base = None

    def _input(self, tree: Path) -> tuple[bytes, str | None]:
        """What this execution uploads, and the base it lays over (None: the whole tree).

        Seen live: every execution packed and uploaded the whole repository (about 280 MB), 16 to
        20 times per fix run. With upload_once the first execution uploads it once; each one after
        sends only the files that differ, and the names of the files that are gone."""
        if not self._policy.upload_once:
            return _pack(tree), None
        digests = _digests(tree)
        if self._base is None:
            self._upload(self._base_object, _pack(tree))
            self._base = digests
        changed = sorted(path for path, digest in digests.items() if self._base.get(path) != digest)
        deleted = sorted(set(self._base) - set(digests))
        return _pack_changes(tree, changed, deleted), self._base_object

    def describe(self) -> RunnerInfo:
        return RunnerInfo(
            kind="cloud_run_job",
            image=self._job_image(),
            os="linux",
            architecture="x86_64",
            network="google_apis_only",
        )

    def environment_names(self) -> list[str]:
        return sorted(self._policy.env)

    def _job_image(self) -> str | None:
        """The image the job runs, read once (by digest when the job was deployed by digest)."""
        if not self._image_read:
            self._image_read = True
            # On failure the record keeps the policy's image; the run itself decides.
            with contextlib.suppress(Exception):
                response = self._session.get(f"{RUN_API}/{self._job}", timeout=30)
                if response.status_code == 200:
                    containers = response.json().get("template", {}).get("template", {})
                    image = (containers.get("containers") or [{}])[0].get("image")
                    if isinstance(image, str) and "@sha256:" in image:
                        self._image = image
        return self._image

    def run(self, argv: Sequence[str], tree: Path, timeout_seconds: float, log: Path) -> RunResult:
        started_at = datetime.now(UTC)
        started = self._clock()

        def finish(
            exit_code: int | None,
            output: bytes,
            timed_out: bool = False,
            error: str | None = None,
        ) -> RunResult:
            elapsed = int((self._clock() - started) * 1000)
            return RunResult(
                started_at, elapsed, exit_code, timed_out, store_log(log, output), error
            )

        if (tree / ".git").exists():
            return finish(None, b"git_checkout_refused", error=LAUNCH_FAILED)
        scope = self._root if self._policy.upload_once else f"{PREFIX}/"
        prefix = f"{scope}{uuid.uuid4().hex}/"
        phases: dict[str, int] = {}

        def lap(name: str, since: float) -> float:
            now = self._clock()
            phases[f"{name}_ms"] = int((now - since) * 1000)
            return now

        try:
            mark = self._clock()
            archive, base = self._input(tree)
            mark = lap("pack", mark)
            phases["input_bytes"] = len(archive)
        except Exception as error:  # type only: messages can carry URLs and project names
            self._remove(prefix)
            return finish(None, type(error).__name__.encode(), error=SANDBOX_UNAVAILABLE)
        if len(archive) > MAX_INPUT_BYTES:
            return finish(None, b"input_too_large", error=LAUNCH_FAILED)
        # Seen live: six launch failures in a row (0 ms each) used up the run's model attempts and
        # ended it as BLOCKED. Upload and start are retried here, so a passing Google Cloud fault
        # never counts as a test result or costs a model call.
        for launch in range(LAUNCH_ATTEMPTS):
            try:
                self._upload(prefix + "input.tar.gz", archive)
                mark = lap("upload", mark)
                execution = self._start(argv, prefix, timeout_seconds, base)
                mark = lap("start", mark)
                break
            except Exception as error:  # type only: messages can carry URLs and project names
                structlog.get_logger().warning(
                    "sandbox_launch_retry", attempt=launch + 1, error=type(error).__name__
                )
                if launch + 1 == LAUNCH_ATTEMPTS:
                    self._remove(prefix)
                    return finish(None, type(error).__name__.encode(), error=SANDBOX_UNAVAILABLE)
                self._sleep(LAUNCH_BACKOFF_SECONDS * (launch + 1))
                mark = self._clock()
        try:
            state, deadline_passed = self._wait(execution, timeout_seconds)
            lap("job", mark)
            structlog.get_logger().info("sandbox_run_timing", **phases)
            result = self._download_json(prefix + "result.json")
            output = self._download(prefix + "log.txt", MAX_LOG_BYTES) or b""
            reports = self._download(prefix + "output.tar.gz", MAX_OUTPUT_BYTES)
            if reports:
                _unpack(reports, tree / OUTPUT_DIR)
        except Exception as error:
            self._cancel(execution)
            return finish(None, type(error).__name__.encode(), error=SANDBOX_FAILED)
        finally:
            self._remove(prefix)
        if result is None:
            # The job ended (or was stopped) without reporting: the room, not the test, failed.
            note = f"\nsandbox_{state}".encode()
            if deadline_passed:
                return finish(None, output + note, timed_out=True)
            return finish(None, output + note, error=SANDBOX_FAILED)
        exit_code = result.get("exit_code")
        timed_out = bool(result.get("timed_out"))
        if timed_out:
            return finish(None, output, timed_out=True)
        if not isinstance(exit_code, int) or isinstance(exit_code, bool):
            return finish(None, output + b"\nsandbox_result_unreadable", error=SANDBOX_FAILED)
        return finish(exit_code, output)

    def _start(
        self, argv: Sequence[str], prefix: str, timeout_seconds: float, base: str | None = None
    ) -> str:
        environment = [
            {"name": name, "value": value} for name, value in sorted(self._policy.env.items())
        ]
        environment += [
            {"name": "VISIONIQ_SANDBOX_BUCKET", "value": self._bucket},
            {"name": "VISIONIQ_SANDBOX_PREFIX", "value": prefix},
            {"name": "VISIONIQ_SANDBOX_TIMEOUT", "value": str(int(timeout_seconds))},
            # With a base, the token reaches this fix run's folder (base and execution); else
            # only the execution's own folder.
            {
                "name": "VISIONIQ_SANDBOX_TOKEN",
                "value": self._token_for(self._root if base else prefix),
            },
        ]
        if base:
            environment.append({"name": "VISIONIQ_SANDBOX_BASE", "value": base})
        body = {
            "overrides": {
                "containerOverrides": [{"args": list(argv), "env": environment}],
                "taskCount": 1,
                "timeout": f"{int(timeout_seconds) + STARTUP_SECONDS}s",
            }
        }
        response = self._session.post(f"{RUN_API}/{self._job}:run", json=body, timeout=60)
        if response.status_code != 200:
            raise RuntimeError(f"job_start_http_{response.status_code}")
        name = response.json().get("metadata", {}).get("name")
        if not isinstance(name, str) or "/executions/" not in name:
            raise RuntimeError("job_start_without_execution")
        return name

    def _wait(self, execution: str, timeout_seconds: float) -> tuple[str, bool]:
        """Poll until the execution ends; stop it once its time is up. Returns its state."""
        deadline = self._clock() + timeout_seconds + STARTUP_SECONDS
        while True:
            response = self._session.get(f"{RUN_API}/{execution}", timeout=30)
            if response.status_code == 200:
                state = response.json()
                if state.get("completionTime"):
                    if state.get("succeededCount"):
                        return "succeeded", False
                    return ("cancelled" if state.get("cancelledCount") else "failed"), False
            if self._clock() >= deadline:
                self._cancel(execution)
                return "timed_out", True
            self._sleep(POLL_SECONDS)

    def _cancel(self, execution: str) -> None:
        with contextlib.suppress(Exception):
            self._session.post(f"{RUN_API}/{execution}:cancel", json={}, timeout=30)

    def _object(self, name: str) -> str:
        return f"{STORAGE_API}/storage/v1/b/{self._bucket}/o/{quote(name, safe='')}"

    def _upload(self, name: str, data: bytes) -> None:
        response = self._session.post(
            f"{STORAGE_API}/upload/storage/v1/b/{self._bucket}/o",
            params={"uploadType": "media", "name": name},
            data=data,
            headers={"Content-Type": "application/gzip"},
            timeout=600,
        )
        if response.status_code != 200:
            raise RuntimeError(f"upload_http_{response.status_code}")

    def _download(self, name: str, limit: int = MAX_RESULT_BYTES) -> bytes | None:
        """At most ``limit`` bytes: what the room sends back is untrusted and may be huge."""
        response = self._session.get(
            self._object(name),
            params={"alt": "media"},
            headers={"Range": f"bytes=0-{limit - 1}"},
            timeout=300,
        )
        if response.status_code == 404:
            return None
        if response.status_code not in (200, 206):
            raise RuntimeError(f"download_http_{response.status_code}")
        return bytes(response.content)[:limit]

    def _download_json(self, name: str) -> dict[str, Any] | None:
        data = self._download(name)
        if data is None:
            return None
        value = json.loads(data)
        return value if isinstance(value, dict) else None

    def _remove(self, prefix: str) -> None:
        for name in FILES:
            with contextlib.suppress(Exception):
                self._session.delete(self._object(prefix + name), timeout=30)


def _pack(tree: Path) -> bytes:
    buffer = io.BytesIO()
    # Fastest compression: the archive crosses one region once, and level 9 on one vCPU took
    # most of each run's time.
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1) as tar:
        tar.add(tree, arcname=".")
    return buffer.getvalue()


DELETED_LIST = ".visioniq-deleted"


def _digests(tree: Path) -> dict[str, str]:
    """Every file of the tree (a link by its target), by path relative to the tree."""
    digests: dict[str, str] = {}
    for path in sorted(tree.rglob("*")):
        relative = path.relative_to(tree).as_posix()
        if path.is_symlink():
            digests[relative] = "link:" + os.readlink(path)
        elif path.is_file():
            digests[relative] = hashlib.blake2b(path.read_bytes(), digest_size=16).hexdigest()
    return digests


def _pack_changes(tree: Path, changed: Sequence[str], deleted: Sequence[str]) -> bytes:
    """The files that differ from the base, the report folder, and the list of files gone."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1) as tar:
        if (tree / OUTPUT_DIR).is_dir():
            tar.add(tree / OUTPUT_DIR, arcname=OUTPUT_DIR, recursive=False)
        for relative in changed:
            tar.add(tree / relative, arcname=relative, recursive=False)
        listing = "".join(f"{relative}\n" for relative in deleted).encode("utf-8")
        info = tarfile.TarInfo(DELETED_LIST)
        info.size = len(listing)
        tar.addfile(info, io.BytesIO(listing))
    return buffer.getvalue()


def _unpack(data: bytes, target: Path) -> None:
    """The report folder the room sent back; links and special files are refused."""
    target.mkdir(parents=True, exist_ok=True)
    # nosemgrep: tarfile-extractall-traversal
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        tar.extractall(target, filter="data")


def build_cloud_runner(policy: RunnerPolicy) -> CloudRunJobRunner:
    """The runner for a ``cloud_run_job`` policy, with the service's project and bucket."""
    project = os.environ.get("GCP_PROJECT_ID", "").strip()
    bucket = os.environ.get("GCS_EVIDENCE_BUCKET", "").strip()
    if not project or not bucket:
        raise ValueError("a cloud_run_job runner needs GCP_PROJECT_ID and GCS_EVIDENCE_BUCKET")
    return CloudRunJobRunner(policy, project, bucket)
