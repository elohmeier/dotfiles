import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from scripts.git_pull_recursive import main


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    repo = tmp_path / "upstream"
    git(tmp_path, "init", "-b", "main", str(repo))
    (repo / ".gitignore").write_text("ignored\n")
    (repo / "tracked").write_text("initial")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "initial")
    return repo


def clone(upstream: Path, target: Path) -> None:
    git(upstream, "clone", str(upstream), str(target))


def advance(repo: Path) -> str:
    git(repo, "commit", "--allow-empty", "-m", "upstream change")
    return git(repo, "rev-parse", "HEAD")


def test_updates_containing_repo_and_nested_worktrees(upstream, monkeypatch):
    repo = upstream.parent / "checkout"
    clone(upstream, repo)
    start = repo / "subdir"
    nested = start / "nested checkout"
    clone(upstream, nested)
    linked = start / "linked worktree"
    git(repo, "worktree", "add", "--track", "-b", "linked", str(linked), "origin/main")
    sibling = repo / "sibling"
    clone(upstream, sibling)
    previous = git(repo, "rev-parse", "HEAD")
    updated = advance(upstream)

    monkeypatch.chdir(start)
    result = CliRunner().invoke(main)

    assert result.exit_code == 0, result.output
    for worktree in (repo, nested, linked):
        assert git(worktree, "rev-parse", "HEAD") == updated
    assert git(sibling, "rev-parse", "HEAD") == previous


@pytest.mark.parametrize("attached", [False, True])
def test_submodule_updates_only_on_a_tracking_branch(upstream, monkeypatch, attached):
    dependency = upstream.parent / "dependency"
    clone(upstream, dependency)
    git(
        upstream,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(dependency),
        "submodule",
    )
    git(upstream, "commit", "-m", "add submodule")
    repo = upstream.parent / "checkout"
    clone(upstream, repo)
    git(repo, "-c", "protocol.file.allow=always", "submodule", "update", "--init")
    git(repo, "config", "submodule.recurse", "true")
    submodule = repo / "submodule"
    previous = git(submodule, "rev-parse", "HEAD")
    if attached:
        git(submodule, "switch", "-c", "work", "--track", "origin/main")
    updated = advance(dependency)
    git(upstream / "submodule", "pull", "--ff-only")
    git(upstream, "add", "submodule")
    git(upstream, "commit", "-m", "advance submodule pointer")

    monkeypatch.chdir(repo)
    result = CliRunner().invoke(main)

    assert result.exit_code == 0, result.output
    assert git(repo, "rev-parse", "HEAD") == git(upstream, "rev-parse", "HEAD")
    assert git(submodule, "rev-parse", "HEAD") == (updated if attached else previous)


@pytest.mark.parametrize("filename", ["untracked", "ignored"])
def test_preserves_local_files_and_continues(upstream, monkeypatch, filename):
    start = upstream.parent / "checkouts"
    blocked = start / "blocked"
    healthy = start / "healthy"
    clone(upstream, blocked)
    clone(upstream, healthy)
    previous = git(blocked, "rev-parse", "HEAD")
    (blocked / filename).write_text("local")
    (upstream / filename).write_text("remote")
    git(upstream, "add", "-f", filename)
    git(upstream, "commit", "-m", "track file")

    monkeypatch.chdir(start)
    result = CliRunner().invoke(main)

    assert result.exit_code == 1, result.output
    assert (blocked / filename).read_text() == "local"
    assert git(blocked, "rev-parse", "HEAD") == previous
    assert (healthy / filename).read_text() == "remote"


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ("ahead", "Ahead of upstream"),
        ("detached", "detached HEAD"),
        ("diverged", "diverged"),
        ("no upstream", "no upstream"),
        ("staged", "tracked changes"),
        ("unstaged", "tracked changes"),
    ],
)
def test_skips_unsafe_branches(upstream, monkeypatch, state, message):
    repo = upstream.parent / "checkout"
    clone(upstream, repo)
    if state in {"ahead", "diverged"}:
        git(repo, "commit", "--allow-empty", "-m", "local commit")
    elif state == "detached":
        git(repo, "switch", "--detach")
    elif state == "no upstream":
        git(repo, "branch", "--unset-upstream")
    else:
        (repo / "tracked").write_text("local")
        if state == "staged":
            git(repo, "add", "tracked")
    if state != "ahead":
        advance(upstream)
    previous = git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)

    result = CliRunner().invoke(main)

    assert result.exit_code == 0, result.output
    assert message in result.output
    assert git(repo, "rev-parse", "HEAD") == previous
    if state in {"staged", "unstaged"}:
        assert (repo / "tracked").read_text() == "local"
