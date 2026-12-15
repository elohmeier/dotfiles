"""Clone all Bitbucket Server repositories using ghq."""

from __future__ import annotations

import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests
import rich_click as click
import urllib3
from rich.console import Console
from rich.progress import Progress

console = Console()


def _require_commands(*commands: str) -> None:
    missing = [cmd for cmd in commands if shutil.which(cmd) is None]
    if missing:
        noun = "command" if len(missing) == 1 else "commands"
        raise click.ClickException(f"Missing required {noun}: {', '.join(missing)}")


def _get_ssh_url(repo: dict[str, Any]) -> str | None:
    """Extract SSH clone URL from repo links."""
    for link in repo.get("links", {}).get("clone", []):
        if link.get("name") == "ssh":
            return link.get("href")
    return None


def _fetch_paginated(
    session: requests.Session, url: str, params: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Fetch all pages from a paginated Bitbucket API endpoint."""
    items: list[dict[str, Any]] = []
    params = params or {}
    params.setdefault("limit", 100)
    start = 0

    while True:
        params["start"] = start
        resp = session.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()
        items.extend(data.get("values", []))

        if data.get("isLastPage", True):
            break
        start = data.get("nextPageStart", start + params["limit"])

    return items


def _fetch_all_repos(
    base_url: str,
    session: requests.Session,
    project_filter: tuple[str, ...],
    include_personal: bool,
    include_forks: bool,
) -> list[dict[str, Any]]:
    """Fetch all repositories from all projects."""
    console.print("Fetching projects...")
    projects = _fetch_paginated(session, f"{base_url}/rest/api/1.0/projects")
    console.print(f"Found {len(projects)} projects")

    if project_filter:
        filter_set = {p.upper() for p in project_filter}
        projects = [p for p in projects if p["key"].upper() in filter_set]
        console.print(f"Filtered to {len(projects)} projects")

    if not include_personal:
        projects = [
            p
            for p in projects
            if p.get("type") != "PERSONAL" and not p["key"].startswith("~")
        ]
        console.print(f"Excluding personal projects: {len(projects)} remain")

    all_repos: list[dict[str, Any]] = []
    skipped_forks = 0
    for project in projects:
        key = project["key"]
        repos = _fetch_paginated(
            session, f"{base_url}/rest/api/1.0/projects/{key}/repos"
        )
        if not include_forks:
            non_forks = [repo for repo in repos if not repo.get("origin")]
            skipped_forks += len(repos) - len(non_forks)
            repos = non_forks
        console.print(f"  {key}: {len(repos)} repositories")
        all_repos.extend(repos)

    if not include_forks:
        console.print(f"Excluded {skipped_forks} forks")

    return all_repos


def _clone_repo(
    repo: dict[str, Any], dry_run: bool, verbose: bool
) -> tuple[bool | str, str]:
    """Clone a single repository via ghq."""
    ssh_url = _get_ssh_url(repo)
    name = f"{repo['project']['key']}/{repo['slug']}"

    if not ssh_url:
        return False, name

    command = ["ghq", "get", "--update", "--no-recursive", ssh_url]

    if dry_run:
        return f"Would run: {' '.join(command)}", name

    result = subprocess.run(command, capture_output=not verbose, text=True, check=False)
    return result.returncode == 0, name


@click.command()
@click.option(
    "--url", envvar="BITBUCKET_URL", required=True, help="Bitbucket Server base URL"
)
@click.option("--host", envvar="BITBUCKET_HOST", help="Override HTTP Host header")
@click.option(
    "--insecure",
    is_flag=True,
    envvar="BITBUCKET_INSECURE",
    help="Skip TLS verification",
)
@click.option(
    "--username", envvar="BITBUCKET_USERNAME", required=True, help="Bitbucket username"
)
@click.option(
    "--token", envvar="BITBUCKET_TOKEN", required=True, help="Bitbucket token"
)
@click.option(
    "--project", "-p", multiple=True, help="Filter by project key (can be repeated)"
)
@click.option("--include-personal", is_flag=True, help="Include personal projects")
@click.option("--include-forks", is_flag=True, help="Include forked repositories")
@click.option("--dry-run", is_flag=True, help="Show what would be done without cloning")
@click.option("--verbose", "-v", is_flag=True, help="Show ghq command output")
@click.option(
    "--parallel", default=1, type=int, help="Number of parallel clone operations"
)
def main(
    url: str,
    host: str | None,
    insecure: bool,
    username: str,
    token: str,
    project: tuple[str, ...],
    include_personal: bool,
    include_forks: bool,
    dry_run: bool,
    verbose: bool,
    parallel: int,
) -> None:
    """Clone all Bitbucket Server repositories into ghq."""
    _require_commands("ghq")
    session = requests.Session()
    session.auth = (username, token)
    if host:
        session.headers["Host"] = host
    if insecure:
        session.verify = False
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    base_url = url.rstrip("/")
    all_repos = _fetch_all_repos(
        base_url, session, project, include_personal, include_forks
    )

    if not all_repos:
        console.print("[yellow]No repositories found[/yellow]")
        sys.exit(0)

    console.print(f"Found {len(all_repos)} repositories total")
    failed: list[str] = []

    with Progress() as progress:
        task = progress.add_task("Processing repos...", total=len(all_repos))

        if parallel == 1:
            for repo in all_repos:
                ssh_url = _get_ssh_url(repo)
                name = f"{repo['project']['key']}/{repo['slug']}"
                progress.update(task, description=f"Processing {name}")

                if not ssh_url:
                    console.print(f"[yellow]No SSH URL for {name}[/yellow]")
                elif dry_run:
                    console.print(
                        f"[dim]Would run: ghq get --update --no-recursive {ssh_url}[/dim]"
                    )
                else:
                    result = subprocess.run(
                        ["ghq", "get", "--update", "--no-recursive", ssh_url],
                        capture_output=not verbose,
                        check=False,
                    )
                    if result.returncode != 0:
                        failed.append(name)

                progress.update(task, advance=1)
        else:
            with ThreadPoolExecutor(max_workers=parallel) as executor:
                futures = {
                    executor.submit(_clone_repo, repo, dry_run, verbose): repo
                    for repo in all_repos
                }

                for future in as_completed(futures):
                    repo = futures[future]
                    name = f"{repo['project']['key']}/{repo['slug']}"

                    try:
                        result, repo_name = future.result()
                        progress.update(task, description=f"Processed {repo_name}")
                        if dry_run and isinstance(result, str):
                            console.print(f"[dim]{result}[/dim]")
                        elif result is False:
                            failed.append(repo_name)
                    except Exception as exc:  # noqa: BLE001
                        console.print(f"[red]Error processing {name}: {exc}[/red]")
                        failed.append(name)

                    progress.update(task, advance=1)

    if failed:
        console.print(f"[red]Failed: {len(failed)} repositories[/red]")
        for name in failed:
            console.print(f"[red]{name}[/red]")
        sys.exit(1)

    console.print("[green]Done![/green]")


__all__ = ["main"]
