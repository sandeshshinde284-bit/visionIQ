"""The historical Git fetch must never import later commits or use a newer cache."""

from pathlib import Path

from app.defect.workspace import _fetch_historical, run_git


def test_historical_fetch_contains_only_baseline_objects(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    run_git(source, ["init", "--quiet"])
    run_git(source, ["config", "user.name", "Test"])
    run_git(source, ["config", "user.email", "test@example.invalid"])
    file = source / "code.txt"
    file.write_text("old defect", encoding="utf-8")
    run_git(source, ["add", "code.txt"])
    run_git(source, ["commit", "-m", "baseline"])
    base = run_git(source, ["rev-parse", "HEAD"]).strip()
    file.write_text("human fix", encoding="utf-8")
    run_git(source, ["commit", "-am", "future fix"])
    future = run_git(source, ["rev-parse", "HEAD"]).strip()
    run_git(source, ["tag", "future-fix"])

    root = tmp_path / "isolated"
    root.mkdir()
    _fetch_historical(root, source.as_uri(), base, {})
    repo = root / "candidate"
    assert run_git(repo, ["rev-list", base]).splitlines() == [base]
    assert run_git(repo, ["cat-file", "-t", future], check=False) == ""
    assert run_git(repo, ["tag"]) == ""
    assert run_git(repo, ["rev-parse", "--is-shallow-repository"]).strip() == "false"
