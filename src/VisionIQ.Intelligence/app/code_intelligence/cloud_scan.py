"""LRN-06 code scan as a Cloud Run Job.

Fetches the head commit of the pickup policy's branch (no history, no checkout), runs
``ingest_cli`` on it and removes the copy. The read token reaches git only through its
environment (``clone_credentials``).

Exit codes: those of ``ingest_cli``; 3 when the commit could not be fetched; 1 for a missing
setting or an unusable policy.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from urllib.parse import quote

import structlog

from app.code_intelligence import ingest_cli
from app.defect.workspace import (
    GIT_NETWORK_TIMEOUT_SECONDS,
    WorkspaceError,
    clone_credentials,
    run_git,
)
from app.logging_config import configure_from_environment

FETCH_FAILED = 3

_BRANCH = re.compile(r"^(?!-)(?!.*\.\.)[A-Za-z0-9._/-]{1,200}$")
# Comments and trailing commas outside strings, which the API's parser allows.
_STRING = r'("(?:\\.|[^"\\])*")'
_COMMENT = re.compile(_STRING + r"|//[^\n]*|/\*.*?\*/", re.DOTALL)
_TRAILING_COMMA = re.compile(_STRING + r"|,(\s*[}\]])")


def _plain_json(text: str) -> str:
    text = _COMMENT.sub(lambda m: m.group(1) or "", text)
    return _TRAILING_COMMA.sub(lambda m: m.group(1) or m.group(2), text)


def scan_target(policy_text: str) -> tuple[str, str, str]:
    """(project, repository_id, branch) of the pickup policy's single project.

    Parsed as the API parses it: comments and trailing commas allowed, branch required.
    """
    text = _plain_json(policy_text)
    try:
        projects = json.loads(text).get("projects") or []
    except (ValueError, AttributeError) as error:
        raise ValueError("The pickup policy is not valid JSON") from error
    if not isinstance(projects, list) or len(projects) != 1 or not isinstance(projects[0], dict):
        raise ValueError("The pickup policy must list exactly one project to scan")
    entry = projects[0]
    project = str(entry.get("project") or "").strip()
    repository = str(entry.get("repository_id") or "").strip()
    branch = str(entry.get("branch") or "").strip()
    if not project or not repository or not branch:
        raise ValueError(
            "The pickup policy's project needs 'project', 'repository_id' and 'branch'"
        )
    return project, repository, branch


def _setting(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Required runtime configuration is missing: {name}")
    return value


def repository_url(organization: str, project: str, repository: str) -> str:
    """``<organization>/<project>/_git/<repository>``, each name URL-encoded."""
    return f"{organization.rstrip('/')}/{quote(project, safe='')}/_git/{quote(repository, safe='')}"


def fetch_branch_head(
    work: Path, source: str, branch: str, credentials: dict[str, str] | None = None
) -> str:
    """Fetch only the head commit of ``branch`` into ``work``, point HEAD at it, return its SHA."""
    if not _BRANCH.match(branch):
        raise ValueError("The pickup policy's branch is not a valid branch name")
    ref = f"refs/heads/{branch}"
    work.mkdir(parents=True, exist_ok=True)
    run_git(work, ["init", "--quiet"])
    run_git(
        work,
        [
            "fetch",
            "--quiet",
            "--update-head-ok",
            "--depth",
            "1",
            "--no-tags",
            source,
            f"+{ref}:{ref}",
        ],
        extra_environment=credentials,
        timeout_seconds=GIT_NETWORK_TIMEOUT_SECONDS,
    )
    run_git(work, ["symbolic-ref", "HEAD", ref])
    return run_git(work, ["rev-parse", "--verify", "HEAD^{commit}"]).strip()


def main(argv: list[str] | None = None) -> int:
    configure_from_environment()
    log = structlog.get_logger("visioniq.scanner.cloud")
    try:
        organization = _setting("ADO_ORG_URL")
        policy_file = _setting("PICKUP_POLICY_FILE")
        try:
            policy_text = Path(policy_file).read_text(encoding="utf-8")
        except OSError as error:
            raise ValueError("PICKUP_POLICY_FILE is not readable") from error
        project, repository, branch = scan_target(policy_text)
        source = repository_url(organization, project, repository)
    except ValueError as error:
        log.error("cloud_scan.misconfigured", reason=str(error))
        return 1

    work = Path(tempfile.mkdtemp(prefix="visioniq-scan-"))
    try:
        credentials = clone_credentials(source, os.environ.get("ADO_READ_PAT"), organization)
        log.info(
            "cloud_scan.fetch_started",
            repository_id=repository,
            branch=branch,
            authenticated=bool(credentials),
        )
        try:
            commit = fetch_branch_head(work / "repository", source, branch, credentials)
        except (WorkspaceError, ValueError) as error:
            cause = getattr(error, "cause", None) or getattr(error, "code", None) or str(error)
            log.error(
                "cloud_scan.fetch_failed", repository_id=repository, branch=branch, cause=cause
            )
            return FETCH_FAILED
        log.info("cloud_scan.fetched", repository_id=repository, branch=branch, commit=commit)

        exit_code = ingest_cli.main(
            [
                "--repo",
                str(work / "repository"),
                "--cache",
                str(work / "scan-cache"),
                "--project-id",
                project,
                "--repository-id",
                repository,
                "--source-url",
                source,
                "--ado-source-instance",
                organization,
            ]
        )
        log.info(
            "cloud_scan.finished", repository_id=repository, commit=commit, exit_code=exit_code
        )
        return exit_code
    finally:
        _remove(work)


def _remove(path: Path) -> None:
    """Removes a folder, including files git leaves read-only on Windows."""

    def writable(function, target, _error) -> None:
        os.chmod(target, stat.S_IWRITE)
        function(target)

    try:
        shutil.rmtree(path, onexc=writable)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
