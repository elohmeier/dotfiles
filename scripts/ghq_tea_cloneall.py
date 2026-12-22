"""Clone all Forgejo/Gitea repositories via tea using ghq."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urlsplit

import rich_click as click
from rich.console import Console
from rich.progress import Progress

console = Console()


def _require_commands(*commands: str) -> None:
    missing = [cmd for cmd in commands if shutil.which(cmd) is None]
    if missing:
        noun = "command" if len(missing) == 1 else "commands"
        raise click.ClickException(f"Missing required {noun}: {', '.join(missing)}")


def _ghq_roots() -> list[str]:
    result = subprocess.run(
        ["ghq", "root", "--all"], capture_output=True, check=False, text=True
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "ghq root failed"
        raise click.ClickException(detail)
    return result.stdout.splitlines()


def _fetch_repositories(login: str | None) -> list[dict[str, Any]]:
    """Return all repositories accessible to the configured tea login."""
    _require_commands("tea")
    console.print("Fetching repositories...")
    all_repos: list[dict[str, Any]] = []
    login_args = ["--login", login] if login else []
    page = 1

    while True:
        result = subprocess.run(
            ["tea", "api", *login_args, f"/user/repos?limit=50&page={page}"],
            capture_output=True,
            check=False,
            text=True,
        )
        if result.returncode != 0:
            detail = (
                result.stderr.strip()
                or result.stdout.strip()
                or f"tea exited with {result.returncode}"
            )
            raise click.ClickException(f"Failed to fetch repos: {detail}")

        try:
            repos = json.loads(result.stdout) if result.stdout else []
        except json.JSONDecodeError as exc:
            raise click.ClickException(f"Invalid JSON from tea: {exc}") from None
        if not repos:
            break

        all_repos.extend(repos)
        console.print(f"Fetched page {page} ({len(repos)} repositories)")
        page += 1

    return all_repos


def _repo_url(repo: dict[str, Any], use_https: bool) -> str:
    """Return the clone URL for a repository."""
    return repo["clone_url"] if use_https else repo["ssh_url"]


def _repo_path(
    repo: dict[str, Any], ghq_roots: list[str], use_https: bool
) -> str | None:
    """Return the existing checkout under any configured ghq root."""
    host = urlsplit(_repo_url(repo, use_https)).hostname or ""
    for root in ghq_roots:
        path = os.path.join(root, host, repo["full_name"])
        if os.path.exists(os.path.join(path, ".git")):
            return path
    return None


def _sync_repo(
    repo: dict[str, Any],
    dry_run: bool,
    use_https: bool,
    ghq_roots: list[str],
) -> tuple[bool | str, str]:
    """Clone a repository or fetch its remote branches without pulling."""
    name = repo["full_name"]
    url = _repo_url(repo, use_https)
    repo_path = _repo_path(repo, ghq_roots, use_https)
    command = (
        [
            "git",
            "-C",
            repo_path,
            "fetch",
            "--prune",
            "--no-tags",
            "--no-prune-tags",
            "--no-recurse-submodules",
            url,
            "+refs/heads/*:refs/remotes/origin/*",
        ]
        if repo_path
        else ["ghq", "get", "--no-recursive", url]
    )

    if dry_run:
        return f"Would run: {' '.join(command)}", name

    result = subprocess.run(command, capture_output=True, check=False, text=True)
    if result.returncode != 0:
        return result.stderr.strip() or result.stdout.strip() or False, name
    return True, name


@click.command()
@click.option(
    "--login",
    "-l",
    default=None,
    help="tea login name (defaults to tea's default login)",
)
@click.option(
    "--owner",
    "-O",
    multiple=True,
    help="Filter by owner or organization (can be repeated)",
)
@click.option(
    "--include-archived",
    is_flag=True,
    help="Include archived repositories",
)
@click.option(
    "--https",
    "use_https",
    is_flag=True,
    help="Clone via HTTPS instead of SSH",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be done",
)
@click.option(
    "--parallel",
    default=1,
    type=int,
    help="Number of parallel repository operations (default: 1)",
)
def main(
    login: str | None,
    owner: tuple[str, ...],
    include_archived: bool,
    use_https: bool,
    dry_run: bool,
    parallel: int,
) -> None:
    """Clone or fetch all accessible Forgejo/Gitea repositories in ghq."""
    _require_commands("ghq", "git")
    ghq_roots = _ghq_roots()
    repos = _fetch_repositories(login)
    if owner:
        owners = {o.lower() for o in owner}
        repos = [
            r
            for r in repos
            if r.get("owner", {}).get("login", r["full_name"].split("/", 1)[0]).lower()
            in owners
        ]
    if not include_archived:
        repos = [r for r in repos if not r.get("archived")]

    if not repos:
        console.print("[yellow]No repositories found[/yellow]")
        sys.exit(0)

    console.print(f"Found {len(repos)} repositories")
    failed: list[str] = []

    with Progress() as progress:
        task = progress.add_task("Processing repos...", total=len(repos))

        if parallel == 1:
            for repo in repos:
                name = repo["full_name"]
                progress.update(task, description=f"Processing {name}")

                result, repo_name = _sync_repo(repo, dry_run, use_https, ghq_roots)
                if dry_run:
                    console.print(f"[dim]{result}[/dim]")
                elif result is not True:
                    console.print(f"[red]Failed {repo_name}: {result}[/red]")
                    failed.append(repo_name)

                progress.update(task, advance=1)
        else:
            with ThreadPoolExecutor(max_workers=parallel) as executor:
                futures = {
                    executor.submit(_sync_repo, repo, dry_run, use_https, ghq_roots): (
                        repo
                    )
                    for repo in repos
                }

                for future in as_completed(futures):
                    repo = futures[future]
                    name = repo["full_name"]

                    try:
                        result, repo_name = future.result()
                        progress.update(task, description=f"Processed {repo_name}")
                        if dry_run:
                            console.print(f"[dim]{result}[/dim]")
                        elif result is not True:
                            console.print(f"[red]Failed {repo_name}: {result}[/red]")
                            failed.append(repo_name)
                    except Exception as exc:  # noqa: BLE001
                        console.print(f"[red]Error processing {name}: {exc}[/red]")
                        failed.append(name)

                    progress.update(task, advance=1)

    if failed:
        sys.exit(1)

    console.print("[green]Done![/green]")


__all__ = ["main"]
