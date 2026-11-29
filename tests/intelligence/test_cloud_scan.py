"""Cloud code-scan job: one-commit fetch with no checkout, then the existing scanner.

No network, secrets or database: the source is a local repository (file:// URL), and the
ingest step is replaced where a test reaches it.
"""

import subprocess
from pathlib import Path

import pytest

from app.code_intelligence import cloud_scan, scan_repository


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def make_source(tmp_path: Path) -> tuple[Path, str]:
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    git(source, "config", "user.name", "CI Test")
    git(source, "config", "user.email", "ci@example.test")
    (source / "src").mkdir()
    (source / "src" / "hello.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    git(source, "add", ".")
    git(source, "commit", "-qm", "first")
    (source / "src" / "hello.py").write_text("def hello():\n    return 2\n", encoding="utf-8")
    git(source, "commit", "-qam", "second")
    git(source, "branch", "-M", "release_copy")
    return source, git(source, "rev-parse", "HEAD")


def test_fetches_only_the_branch_head_with_no_history_and_no_files(tmp_path: Path) -> None:
    source, head = make_source(tmp_path)
    work = tmp_path / "work"

    commit = cloud_scan.fetch_branch_head(work, source.as_uri(), "release_copy")

    assert commit == head
    assert git(work, "rev-parse", "--is-shallow-repository") == "true"
    assert git(work, "rev-list", "--count", "HEAD") == "1"
    assert [p.name for p in work.iterdir()] == [".git"]


def test_the_scanner_reads_the_fetched_commit_without_a_checkout(tmp_path: Path) -> None:
    source, head = make_source(tmp_path)
    work = tmp_path / "work"
    cloud_scan.fetch_branch_head(work, source.as_uri(), "release_copy")

    scan = scan_repository(work)

    assert scan.commit_sha == head
    assert [file.path for file in scan.files] == ["src/hello.py"]


@pytest.mark.parametrize("branch", ["-x", "main..other", "a b", "", "x" * 201])
def test_an_unsafe_branch_name_is_refused_before_git_runs(tmp_path: Path, branch: str) -> None:
    with pytest.raises(ValueError, match="branch"):
        cloud_scan.fetch_branch_head(tmp_path / "work", "https://example.invalid/repo", branch)


def test_the_repository_address_is_built_from_org_project_and_repository() -> None:
    assert (
        cloud_scan.repository_url("https://dev.azure.com/contoso/", "Demo Project", "demo-repo")
        == "https://dev.azure.com/contoso/Demo%20Project/_git/demo-repo"
    )


POLICY = """{
  // comments and trailing commas are allowed, as the API allows them
  "policy_revision": "2026-11-16-active",
  "organization_url": "https://dev.azure.com/contoso/", /* a // inside a string stays */
  "projects": [
    {
      "project": "Demo Project",
      "repository_id": "demo-repo",
      "branch": "release_copy", // inline
    },
  ],
}"""


def test_the_scan_target_is_read_from_the_pickup_policy() -> None:
    assert cloud_scan.scan_target(POLICY) == ("Demo Project", "demo-repo", "release_copy")


@pytest.mark.parametrize("branch", ['"branch": "", ', ""])
def test_a_missing_branch_is_refused_never_main(branch: str) -> None:
    policy = '{"projects": [{"project": "P", ' + branch + '"repository_id": "R"}]}'
    with pytest.raises(ValueError, match="branch"):
        cloud_scan.scan_target(policy)


@pytest.mark.parametrize(
    "policy",
    [
        "not json",
        "[]",
        '{"projects": []}',
        '{"projects": [{"project": "A", "repository_id": "R"}, {"project": "B"}]}',
        '{"projects": [{"project": "P"}]}',
    ],
)
def test_an_unusable_policy_is_refused(policy: str) -> None:
    with pytest.raises(ValueError, match="pickup policy"):
        cloud_scan.scan_target(policy)


def configure(monkeypatch, tmp_path: Path, source_uri: str) -> None:
    """Job settings and a policy file; the built address is replaced by a local test repository."""
    policy = tmp_path / "pickup-policy.json"
    policy.write_text(
        '{"projects": [{"project": "Project", "repository_id": "repo", "branch": "release_copy"}]}',
        encoding="utf-8",
    )
    monkeypatch.setenv("PICKUP_POLICY_FILE", str(policy))
    monkeypatch.setenv("ADO_ORG_URL", "https://dev.azure.com/example")
    monkeypatch.setattr(cloud_scan, "repository_url", lambda *_: source_uri)


def test_a_missing_policy_file_stops_the_job_with_exit_code_1(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PICKUP_POLICY_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setenv("ADO_ORG_URL", "https://dev.azure.com/example")

    assert cloud_scan.main([]) == 1


def test_a_missing_setting_stops_the_job_with_exit_code_1(tmp_path, monkeypatch) -> None:
    configure(monkeypatch, tmp_path, (tmp_path / "unused").as_uri())
    monkeypatch.delenv("ADO_ORG_URL")

    assert cloud_scan.main([]) == 1


def test_a_failed_fetch_exits_3_and_never_reaches_the_scan(tmp_path, monkeypatch) -> None:
    configure(monkeypatch, tmp_path, (tmp_path / "missing").as_uri())
    monkeypatch.setattr(cloud_scan.ingest_cli, "main", lambda _args: pytest.fail("scan ran"))

    assert cloud_scan.main([]) == cloud_scan.FETCH_FAILED


def test_the_scan_runs_on_the_fetched_commit_and_the_copy_is_removed(tmp_path, monkeypatch) -> None:
    source, _ = make_source(tmp_path)
    configure(monkeypatch, tmp_path, source.as_uri())
    seen = {}

    def fake_ingest(args: list[str]) -> int:
        seen["args"] = args
        seen["repo"] = Path(args[args.index("--repo") + 1])
        seen["existed"] = (seen["repo"] / ".git").is_dir()
        return 0

    monkeypatch.setattr(cloud_scan.ingest_cli, "main", fake_ingest)

    assert cloud_scan.main([]) == 0
    assert seen["existed"]
    assert not seen["repo"].exists()
    args = seen["args"]
    assert args[args.index("--project-id") + 1] == "Project"
    assert args[args.index("--repository-id") + 1] == "repo"
    assert args[args.index("--ado-source-instance") + 1] == "https://dev.azure.com/example"
