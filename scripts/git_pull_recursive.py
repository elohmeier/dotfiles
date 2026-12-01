import os
import subprocess
from pathlib import Path

import click

OPERATIONS = (
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_START",
    "rebase-apply",
    "rebase-merge",
    "sequencer",
)


def git(repo: Path, *args: str, check: bool = True, capture: bool = True) -> str:
    return (
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=check,
            capture_output=capture,
            text=True,
            errors="surrogateescape",
        ).stdout
        or ""
    )


def find_repos(root: Path) -> list[Path]:
    top = git(root, "rev-parse", "--show-toplevel", check=False).removesuffix("\n")
    repos = {Path(top)} if top else set()
    for path, dirs, files in os.walk(root):
        if ".git" in dirs:
            dirs.remove(".git")
            repos.add(Path(path))
        elif ".git" in files:
            repos.add(Path(path))
    return sorted(repos)


def pull(repo: Path) -> str:
    prefix, _, git_dir = git(
        repo, "rev-parse", "--show-prefix", "--absolute-git-dir"
    ).partition("\n")
    if prefix:
        return "Skipped (no longer a repository root)"

    branch = git(repo, "symbolic-ref", "--quiet", "HEAD", check=False).strip()
    if not branch:
        return "Skipped (detached HEAD)"
    if any((Path(git_dir.removesuffix("\n")) / name).exists() for name in OPERATIONS):
        return "Skipped (Git operation in progress)"

    upstream, _, remote_info = (
        git(
            repo,
            "for-each-ref",
            "--format=%(upstream)%00%(upstream:remotename)%00%(upstream:remoteref)",
            branch,
        )
        .strip()
        .partition("\0")
    )
    if not upstream:
        return "Skipped (no upstream)"
    remote, ref = remote_info.split("\0")
    if git(
        repo,
        "status",
        "--porcelain",
        "--untracked-files=no",
        "--ignore-submodules=dirty",
    ):
        return "Skipped (tracked changes)"

    git(
        repo,
        "fetch",
        "--no-all",
        "--no-tags",
        "--no-prune",
        "--no-recurse-submodules",
        "--",
        remote,
        ref,
        capture=False,
    )
    if git(repo, "symbolic-ref", "--quiet", "HEAD", check=False).strip() != branch:
        return "Skipped (branch changed during fetch)"

    target = git(repo, "rev-parse", "--verify", f"{upstream}^{{commit}}").strip()
    ahead, behind = map(
        int,
        git(repo, "rev-list", "--left-right", "--count", f"HEAD...{target}").split(),
    )
    if ahead:
        return "Skipped (diverged)" if behind else "Ahead of upstream"
    if not behind:
        return "Already up to date"

    # Git pull cannot pass the no-overwrite check for ignored files to git merge.
    git(
        repo,
        "-c",
        "submodule.recurse=false",
        "merge",
        "--ff-only",
        "--no-squash",
        "--no-autostash",
        "--no-overwrite-ignore",
        "--",
        target,
        capture=False,
    )
    return "Fast-forwarded"


@click.command()
def main() -> None:
    """Fast-forward Git worktrees in and below the current directory."""
    repos = find_repos(Path.cwd().resolve())
    if not repos:
        click.echo("No Git worktrees found.")
    failed = False
    for repo in repos:
        click.echo(str(repo))
        try:
            click.echo(f"  {pull(repo)}")
        except subprocess.CalledProcessError as error:
            if error.stderr:
                click.echo(error.stderr.rstrip(), err=True)
            click.echo("  Update failed", err=True)
            failed = True
    if failed:
        raise click.exceptions.Exit(1)
