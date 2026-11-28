"""Only past fixes in the base commit's history reach the fixer."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from app.defect.pipeline import _FixRun
from app.defect.sources import HistoricalFix
from app.defect.workspace import Workspace


def _git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *arguments],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _history(tmp_path: Path) -> tuple[Workspace, dict[str, str]]:
    """main: start -> later; a topic branch with its own commit; the base is "start"."""
    repo = tmp_path / "candidate"
    repo.mkdir(parents=True)
    _git(repo, "init", "--quiet", "-b", "main")
    (repo / "screen.vue").write_text("a\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "start")
    start = _git(repo, "rev-parse", "HEAD")
    (repo / "screen.vue").write_text("b\n")
    _git(repo, "commit", "--quiet", "-am", "later on main")
    later = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "--quiet", "-c", "topic", start)
    (repo / "other.vue").write_text("c\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "on another branch")
    other = _git(repo, "rev-parse", "HEAD")
    shas = {"start": start, "later": later, "other": other}
    return Workspace(tmp_path, start, "VisionIQ", "visioniq@example.invalid"), shas


def test_the_workspace_tells_which_commits_are_in_the_base(tmp_path: Path) -> None:
    workspace, shas = _history(tmp_path)

    assert workspace.contains(shas["start"]) is True
    assert workspace.contains(shas["later"]) is False  # merged after the base
    assert workspace.contains(shas["other"]) is False  # only on another branch
    assert workspace.contains("f" * 40) is False  # on no branch this clone has
    assert workspace.contains("--output=x") is None  # never reaches git


def test_a_shallow_workspace_cannot_tell(tmp_path: Path) -> None:
    _, shas = _history(tmp_path / "full")
    shallow = tmp_path / "shallow"
    _git(
        tmp_path,
        "clone",
        "--quiet",
        "--depth",
        "1",
        (tmp_path / "full" / "candidate").as_uri(),
        str(shallow / "candidate"),
    )
    head = _git(shallow / "candidate", "rev-parse", "HEAD")

    assert Workspace(shallow, head, "v", "v@example.invalid").contains(shas["start"]) is None


def test_only_past_fixes_in_the_base_reach_the_fixer(tmp_path: Path) -> None:
    workspace, shas = _history(tmp_path)
    fixes = [
        HistoricalFix("1", "PR 11", ("screen.vue",), commits=(shas["start"],)),
        HistoricalFix("2", "PR 12", ("screen.vue",), commits=(shas["later"],)),
        HistoricalFix("3", "PR 13", ("other.vue",), commits=(shas["other"], "f" * 40)),
        HistoricalFix("4", "PR 14", ("screen.vue",)),  # no commit known: kept
        HistoricalFix("5", "PR 15", ("screen.vue",), commits=(shas["later"], shas["start"])),
    ]
    pipeline = SimpleNamespace(workspace=workspace)

    kept = _FixRun._in_base_code(pipeline, fixes)  # type: ignore[arg-type]

    assert [fix.fix_reference for fix in kept] == ["PR 11", "PR 14", "PR 15"]


def test_without_a_workspace_every_past_fix_is_kept() -> None:
    fixes = [HistoricalFix("1", "PR 11", ("a",), commits=("a" * 40,))]

    assert _FixRun._in_base_code(SimpleNamespace(workspace=None), fixes) == fixes  # type: ignore[arg-type]
