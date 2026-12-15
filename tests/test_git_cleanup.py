import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from scripts.git_cleanup import main


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit_file(repo: Path, name: str, content: str, message: str) -> str:
    (repo / name).write_text(content)
    git(repo, "add", name)
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def branches(repo: Path) -> set[str]:
    return set(
        git(
            repo, "for-each-ref", "--format=%(refname:short)", "refs/heads"
        ).splitlines()
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    origin = tmp_path / "origin"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    checkout = tmp_path / "repo"
    git(tmp_path, "clone", str(origin), str(checkout))
    commit_file(checkout, "base.txt", "base\n", "initial")
    git(checkout, "push", "-u", "origin", "main")
    git(checkout, "remote", "set-head", "origin", "main")
    return checkout


def test_cleans_merged_rebased_and_squash_merged_branches(repo: Path) -> None:
    # Standard merge commit
    git(repo, "switch", "-c", "feat/merged")
    commit_file(repo, "merged.txt", "a\n", "merged commit")
    git(repo, "switch", "main")
    git(repo, "merge", "--no-ff", "feat/merged", "-m", "Merge feat/merged")

    # Squash-merged branch
    git(repo, "switch", "-c", "feat/squashed")
    commit_file(repo, "s1.txt", "1\n", "squash 1")
    commit_file(repo, "s2.txt", "2\n", "squash 2")
    git(repo, "switch", "main")
    git(repo, "merge", "--squash", "feat/squashed")
    git(repo, "commit", "-m", "Squash feat/squashed")

    # Rebased / cherry-picked branch
    git(repo, "switch", "-c", "feat/rebased")
    c1 = commit_file(repo, "r1.txt", "1\n", "rebase 1")
    c2 = commit_file(repo, "r2.txt", "2\n", "rebase 2")
    git(repo, "switch", "main")
    git(repo, "cherry-pick", c1, c2)

    # Unmerged branch (must remain)
    git(repo, "switch", "-c", "feat/unmerged")
    commit_file(repo, "wip.txt", "wip\n", "wip")
    git(repo, "switch", "main")

    dry = CliRunner().invoke(main, ["--dry-run", str(repo)])
    assert dry.exit_code == 0, dry.output
    assert "Dry run: would remove 3 branches." in dry.output
    assert {
        "feat/merged",
        "feat/squashed",
        "feat/rebased",
        "feat/unmerged",
    } <= branches(repo)

    res = CliRunner().invoke(main, ["--yes", str(repo)])
    assert res.exit_code == 0, res.output
    assert "Removed 3 branches." in res.output
    assert branches(repo) == {"main", "feat/unmerged"}


def test_worktree_cleanup_and_safety_checks(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wts = repo.parent / "worktrees"

    # Clean merged worktree -> remove worktree + branch
    wt_clean = wts / "clean"
    git(repo, "worktree", "add", "-b", "feat/wt-clean", str(wt_clean), "main")
    commit_file(wt_clean, "clean.txt", "ok\n", "clean wt")
    git(repo, "merge", "--no-ff", "feat/wt-clean", "-m", "Merge feat/wt-clean")

    # Dirty merged worktree -> skip both
    wt_dirty = wts / "dirty"
    git(repo, "worktree", "add", "-b", "feat/wt-dirty", str(wt_dirty), "main")
    commit_file(wt_dirty, "dirty.txt", "ok\n", "dirty wt")
    git(repo, "merge", "--no-ff", "feat/wt-dirty", "-m", "Merge feat/wt-dirty")
    (wt_dirty / "untracked.txt").write_text("keep me\n")

    # Locked merged worktree -> skip both
    wt_locked = wts / "locked"
    git(repo, "worktree", "add", "-b", "feat/wt-locked", str(wt_locked), "main")
    git(repo, "worktree", "lock", str(wt_locked), "--reason", "active agent")

    # Current directory merged worktree -> skip both
    wt_cwd = wts / "cwd"
    git(repo, "worktree", "add", "-b", "feat/wt-cwd", str(wt_cwd), "main")

    # Detached merged worktree -> remove worktree
    wt_detached = wts / "detached"
    git(repo, "worktree", "add", "--detach", str(wt_detached), "main")

    # Prunable merged worktree -> prune worktree + delete branch
    wt_prunable = wts / "prunable"
    git(repo, "worktree", "add", "-b", "feat/wt-prunable", str(wt_prunable), "main")
    shutil.rmtree(wt_prunable)

    # Unmerged worktree -> untouched
    wt_unmerged = wts / "unmerged"
    git(repo, "worktree", "add", "-b", "feat/wt-unmerged", str(wt_unmerged), "main")
    commit_file(wt_unmerged, "unmerged.txt", "wip\n", "unmerged")

    monkeypatch.chdir(wt_cwd)
    res = CliRunner().invoke(main, ["--yes", str(repo)])
    assert res.exit_code == 0, res.output
    assert "Removed 3 worktrees and 2 branches." in res.output

    assert not wt_clean.exists()
    assert not wt_detached.exists()
    assert wt_dirty.exists() and (wt_dirty / "untracked.txt").read_text() == "keep me\n"
    assert wt_locked.exists()
    assert wt_cwd.exists()
    assert wt_unmerged.exists()
    assert branches(repo) == {
        "main",
        "feat/wt-dirty",
        "feat/wt-locked",
        "feat/wt-cwd",
        "feat/wt-unmerged",
    }


def test_checks_origin_main_and_switches_checked_out_branch(
    repo: Path,
) -> None:
    # Create two branches and merge one via a second clone into origin/main
    git(repo, "switch", "-c", "feat/merged-remote")
    commit_file(repo, "remote.txt", "r\n", "remote merge")
    git(repo, "push", "-u", "origin", "feat/merged-remote")

    git(repo, "switch", "-c", "feat/current", "main")
    # Simulate another machine merging feat/merged-remote into origin/main
    other = repo.parent / "other"
    git(repo.parent, "clone", str(repo.parent / "origin"), str(other))
    git(other, "merge", "--no-ff", "origin/feat/merged-remote", "-m", "Merge remote")
    git(other, "push", "origin", "main")

    # Main repo is on feat/current (merged into main) and local main is behind origin/main
    dry = CliRunner().invoke(main, ["--fetch", "--dry-run", str(repo)])
    assert dry.exit_code == 0, dry.output
    assert "merged (switch to main)" in dry.output
    assert "Dry run: would switch to main and remove 2 branches." in dry.output

    declined = CliRunner().invoke(main, [str(repo)], input="n\n")
    assert declined.exit_code == 0, declined.output
    assert "Switch to main and remove 2 branches?" in declined.output
    assert git(repo, "branch", "--show-current") == "feat/current"
    assert branches(repo) == {"main", "feat/current", "feat/merged-remote"}

    res = CliRunner().invoke(main, [str(repo)], input="y\n")
    assert res.exit_code == 0, res.output
    assert "Switch to main and remove 2 branches?" in res.output
    assert "Switched to main and removed 2 branches." in res.output
    assert git(repo, "branch", "--show-current") == "main"
    assert branches(repo) == {"main"}


def test_skips_checked_out_branch_when_dirty_or_target_in_worktree(
    repo: Path,
) -> None:
    git(repo, "switch", "-c", "feat/current")
    (repo / "dirty.txt").write_text("wip\n")

    res = CliRunner().invoke(main, ["--yes", str(repo)])
    assert res.exit_code == 0, res.output
    assert "skip (checked out, dirty)" in res.output
    assert git(repo, "branch", "--show-current") == "feat/current"
    assert branches(repo) == {"main", "feat/current"}

    (repo / "dirty.txt").unlink()
    wt_main = repo.parent / "wt-main"
    git(repo, "worktree", "add", str(wt_main), "main")

    res = CliRunner().invoke(main, ["--yes", str(repo)])
    assert res.exit_code == 0, res.output
    assert "skip (checked out)" in res.output
    assert git(repo, "branch", "--show-current") == "feat/current"
    assert branches(repo) == {"main", "feat/current"}


def test_switches_to_remote_default_when_local_main_missing(repo: Path) -> None:
    git(repo, "switch", "-c", "feat/current")
    git(repo, "branch", "-D", "main")

    res = CliRunner().invoke(main, ["--yes", str(repo)])
    assert res.exit_code == 0, res.output
    assert "Switched to main and removed 1 branch." in res.output
    assert git(repo, "branch", "--show-current") == "main"
    assert branches(repo) == {"main"}


def test_scans_directory_of_multiple_repos_and_custom_base(repo: Path) -> None:
    workspace = repo.parent / "workspace"
    r1 = workspace / "r1"
    r2 = workspace / "r2"
    git(repo.parent, "clone", str(repo.parent / "origin"), str(r1))
    git(repo.parent, "clone", str(repo.parent / "origin"), str(r2))

    git(r1, "switch", "-c", "develop")
    git(r1, "switch", "-c", "feat/one")
    commit_file(r1, "one.txt", "1\n", "one")
    git(r1, "switch", "develop")
    git(r1, "merge", "--no-ff", "feat/one", "-m", "Merge one")

    git(r2, "switch", "-c", "develop")
    git(r2, "switch", "-c", "feat/two")
    commit_file(r2, "two.txt", "2\n", "two")
    git(r2, "switch", "develop")
    git(r2, "merge", "--no-ff", "feat/two", "-m", "Merge two")

    res = CliRunner().invoke(main, ["--base", "develop", "--yes", str(workspace)])
    assert res.exit_code == 0, res.output
    assert branches(r1) == {"main", "develop"}
    assert branches(r2) == {"main", "develop"}
