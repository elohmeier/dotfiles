import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import rich_click as click
from rich.console import Console
from rich.table import Table

SKIP = {"node_modules", ".venv", "venv", ".terraform", ".direnv", "__pycache__"}


@dataclass
class Worktree:
    path: Path
    head: str = ""
    branch: str | None = None
    locked: bool = False
    prunable: bool = False
    is_main: bool = False


@dataclass
class Item:
    repo: Path
    kind: str
    target: str
    reason: str
    skip: bool = False
    worktree: Worktree | None = None
    switch_to: str | None = None


def git(path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=False,
        capture_output=True,
        text=True,
    )


def list_worktrees(repo: Path) -> list[Worktree]:
    out = git(repo, "worktree", "list", "--porcelain", "-z").stdout
    wts: list[Worktree] = []
    for block in out.split("\0\0"):
        fields = [f for f in block.split("\0") if f]
        if not fields:
            continue
        wt = Worktree(path=Path(), is_main=not wts)
        for field in fields:
            if field.startswith("worktree "):
                wt.path = Path(field[9:])
            elif field.startswith("HEAD "):
                wt.head = field[5:]
            elif field.startswith("branch refs/heads/"):
                wt.branch = field[18:]
            elif field == "locked" or field.startswith("locked "):
                wt.locked = True
            elif field == "prunable" or field.startswith("prunable "):
                wt.prunable = True
        wts.append(wt)
    return wts


def main_worktree(path: Path) -> tuple[Path, Path] | None:
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common.returncode != 0:
        return None
    common_dir = Path(common.stdout.strip()).resolve()
    wts = list_worktrees(path)
    return common_dir, (wts[0].path if wts else common_dir.parent)


def find_repos(root: Path) -> list[Path]:
    if found := main_worktree(root):
        return [found[1]]
    repos: dict[Path, Path] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        if ".git" in dirnames or ".git" in filenames:
            if found := main_worktree(Path(dirpath)):
                repos.setdefault(found[0], found[1])
            dirnames.clear()
        else:
            dirnames[:] = [d for d in dirnames if d not in SKIP]
    return sorted(repos.values())


def default_branch(repo: Path) -> str | None:
    sym = git(
        repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"
    ).stdout.strip()
    if sym:
        return sym.removeprefix("refs/remotes/origin/")
    for cand in ("origin/main", "origin/master", "main", "master"):
        if (
            git(
                repo, "rev-parse", "--verify", "--quiet", f"{cand}^{{commit}}"
            ).returncode
            == 0
        ):
            return cand.removeprefix("origin/")
    return None


def switch_target(repo: Path, base: str | None, default: str | None) -> str | None:
    candidates = [base.removeprefix("origin/")] if base else []
    if default and default not in candidates:
        candidates.append(default)
    for cand in candidates:
        for ref in (f"refs/heads/{cand}", f"refs/remotes/origin/{cand}"):
            if git(repo, "show-ref", "--verify", "--quiet", ref).returncode == 0:
                return cand
    return None


def resolve_base(
    repo: Path, base: str | None
) -> tuple[set[str], list[str], str | None] | None:
    default = default_branch(repo)
    protected = {default} if default else set()
    if base:
        if (
            git(
                repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"
            ).returncode
            != 0
        ):
            return None
        return (
            protected | {base, base.removeprefix("origin/")},
            [base],
            switch_target(repo, base, default),
        )
    if not default:
        return None

    targets: list[str] = []
    seen: set[str] = set()
    for ref in (f"origin/{default}", default):
        res = git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        sha = res.stdout.strip()
        if res.returncode == 0 and sha not in seen:
            seen.add(sha)
            targets.append(ref)
    return (protected, targets, switch_target(repo, None, default)) if targets else None


def merge_status(repo: Path, ref: str, targets: list[str]) -> str | None:
    for target in targets:
        if git(repo, "merge-base", "--is-ancestor", ref, target).returncode == 0:
            return "merged"
    for target in targets:
        cherry = git(repo, "cherry", target, ref).stdout.splitlines()
        if cherry and all(line.startswith("- ") for line in cherry):
            return "rebased"
        mb = git(repo, "merge-base", target, ref)
        if mb.returncode != 0:
            continue
        base = mb.stdout.strip()
        tree = git(repo, "rev-parse", f"{ref}^{{tree}}").stdout.strip()
        base_tree = git(repo, "rev-parse", f"{base}^{{tree}}").stdout.strip()
        if tree and base_tree and tree != base_tree:
            sq = git(repo, "commit-tree", tree, "-p", base, "-m", "_").stdout.strip()
            if sq and git(repo, "cherry", target, sq).stdout.startswith("- "):
                return "squash-merged"
    return None


def is_dirty(path: Path) -> bool:
    return bool(git(path, "status", "--porcelain").stdout.strip())


def format_path(path: Path, root: Path) -> str:
    if path.is_relative_to(root):
        return str(path.relative_to(root)) or "."
    home = Path.home()
    if path.is_relative_to(home):
        return f"~/{path.relative_to(home)}"
    return str(path)


def plan_repo(
    repo: Path, base: str | None, do_fetch: bool, cwd: Path, root: Path
) -> list[Item]:
    if do_fetch:
        res = git(repo, "fetch", "--prune")
        if res.returncode != 0 and res.stderr.strip():
            click.echo(
                f"fetch failed for {format_path(repo, root)}: {res.stderr.strip()}",
                err=True,
            )

    resolved = resolve_base(repo, base)
    if not resolved:
        return [
            Item(repo, "repo", format_path(repo, root), "no base branch", skip=True)
        ]
    protected, targets, switch_to = resolved

    wts = list_worktrees(repo)
    branch_wt = {wt.branch: wt for wt in wts if wt.branch}
    status_cache: dict[str, str | None] = {}

    def status_of(ref: str) -> str | None:
        if ref not in status_cache:
            status_cache[ref] = merge_status(repo, ref, targets)
        return status_cache[ref]

    items: list[Item] = []
    skipped_wt_reason: dict[Path, str] = {}

    for wt in wts:
        if wt.is_main:
            continue
        label = format_path(wt.path, root)
        if wt.branch and wt.branch in protected:
            continue
        if wt.locked:
            if (
                wt.prunable
                or (wt.branch and status_of(wt.branch))
                or (not wt.branch and status_of(wt.head))
            ):
                skipped_wt_reason[wt.path] = "locked"
                items.append(
                    Item(repo, "worktree", label, "locked", skip=True, worktree=wt)
                )
            continue
        if wt.prunable:
            items.append(Item(repo, "worktree", label, "prunable", worktree=wt))
            continue

        reason = status_of(wt.branch) if wt.branch else status_of(wt.head)
        if not reason:
            continue
        if cwd.is_relative_to(wt.path.resolve()):
            skipped_wt_reason[wt.path] = "current directory"
            items.append(
                Item(
                    repo, "worktree", label, "current directory", skip=True, worktree=wt
                )
            )
        elif is_dirty(wt.path):
            skipped_wt_reason[wt.path] = "dirty"
            items.append(Item(repo, "worktree", label, "dirty", skip=True, worktree=wt))
        else:
            items.append(Item(repo, "worktree", label, reason, worktree=wt))

    branches = git(
        repo, "for-each-ref", "--format=%(refname:short)", "refs/heads"
    ).stdout.splitlines()
    for branch in branches:
        if branch in protected:
            continue
        reason = status_of(branch)
        if not reason:
            continue
        wt = branch_wt.get(branch)
        if wt and wt.is_main:
            if is_dirty(wt.path):
                items.append(
                    Item(repo, "branch", branch, "checked out, dirty", skip=True)
                )
            elif switch_to and switch_to not in branch_wt:
                items.append(Item(repo, "branch", branch, reason, switch_to=switch_to))
            else:
                items.append(Item(repo, "branch", branch, "checked out", skip=True))
        elif wt and wt.path in skipped_wt_reason:
            items.append(
                Item(
                    repo,
                    "branch",
                    branch,
                    f"worktree {skipped_wt_reason[wt.path]}",
                    skip=True,
                )
            )
        else:
            items.append(Item(repo, "branch", branch, reason))

    return items


def plural(count: int, word: str) -> str:
    return (
        f"{count} {word}"
        if count == 1
        else f"{count} {word}s"
        if word != "branch"
        else f"{count} branches"
    )


def summary_parts(wt_count: int, br_count: int) -> str:
    parts = [
        p
        for c, w in ((wt_count, "worktree"), (br_count, "branch"))
        if c and (p := plural(c, w))
    ]
    return " and ".join(parts)


def switch_phrase(targets: list[str], multi: bool, past: bool = False) -> str:
    verb = "switched" if past else "switch"
    if not multi:
        return f"{verb} to {targets[0]}"
    if len(set(targets)) == 1:
        return f"{verb} {plural(len(targets), 'repo')} to {targets[0]}"
    return f"{verb} {plural(len(targets), 'repo')}"


def action_summary(
    switched: list[str],
    wt_count: int,
    br_count: int,
    multi: bool,
    past: bool = False,
) -> str:
    parts: list[str] = []
    if switched:
        parts.append(switch_phrase(switched, multi, past=past))
    if removed := summary_parts(wt_count, br_count):
        parts.append(f"{'removed' if past else 'remove'} {removed}")
    return " and ".join(parts)


def sentence(text: str) -> str:
    return f"{text[0].upper()}{text[1:]}" if text else ""


@click.command()
@click.argument(
    "root", default=".", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@click.option(
    "-b", "--base", default=None, help="Base branch or ref to check merges against."
)
@click.option(
    "-f", "--fetch", "do_fetch", is_flag=True, help="Run `git fetch --prune` first."
)
@click.option(
    "-n",
    "--dry-run",
    is_flag=True,
    help="Show what would be removed without deleting anything.",
)
@click.option("-y", "--yes", is_flag=True, help="Skip confirmation prompt.")
def main(
    root: Path, base: str | None, do_fetch: bool, dry_run: bool, yes: bool
) -> None:
    """Clean up merged local branches and linked worktrees in or below ROOT."""
    console = Console()
    root = root.resolve()
    cwd = Path.cwd().resolve()
    repos = find_repos(root)
    if not repos:
        console.print("No git repositories found.")
        return

    items = [
        item for repo in repos for item in plan_repo(repo, base, do_fetch, cwd, root)
    ]
    if not items:
        console.print("Nothing to clean up.")
        return

    multi = len(repos) > 1
    table = Table(box=None, header_style="bold")
    if multi:
        table.add_column("repo", overflow="fold")
    table.add_column("kind", no_wrap=True)
    table.add_column("target", overflow="fold")
    table.add_column("status", no_wrap=True)

    for item in items:
        kind_style = (
            "dim" if item.skip else ("yellow" if item.kind == "worktree" else "cyan")
        )
        if item.skip:
            status_cell = f"[dim]skip ({item.reason})[/]"
        elif item.switch_to:
            status_cell = (
                f"[green]{item.reason}[/] [yellow](switch to {item.switch_to})[/]"
            )
        else:
            status_cell = f"[green]{item.reason}[/]"
        row = [f"[{kind_style}]{item.kind}[/]", item.target, status_cell]
        if multi:
            row.insert(0, format_path(item.repo, root))
        table.add_row(*row)
    console.print(table)

    removable = [i for i in items if not i.skip]
    wt_items = [i for i in removable if i.kind == "worktree"]
    br_items = [i for i in removable if i.kind == "branch"]
    if not removable:
        console.print("Nothing to remove.")
        return

    planned_switches = [i.switch_to for i in br_items if i.switch_to]
    desc = action_summary(planned_switches, len(wt_items), len(br_items), multi)
    if dry_run:
        console.print(f"Dry run: would {desc}.")
        return
    if not yes and not click.confirm(f"{sentence(desc)}?", default=True):
        return

    pruned_ok: dict[Path, bool] = {}
    failed_branches: set[tuple[Path, str]] = set()
    switched_targets: list[str] = []
    removed_wt = 0
    removed_br = 0
    failed = False

    for item in wt_items:
        wt = item.worktree
        assert wt is not None
        if wt.prunable:
            if item.repo not in pruned_ok:
                res = git(item.repo, "worktree", "prune")
                pruned_ok[item.repo] = res.returncode == 0
                if res.returncode != 0:
                    console.print(f"[red]{res.stderr.strip()}[/]")
                    failed = True
            if pruned_ok[item.repo]:
                removed_wt += 1
            elif wt.branch:
                failed_branches.add((item.repo, wt.branch))
        else:
            res = git(item.repo, "worktree", "remove", "--", str(wt.path))
            if res.returncode != 0:
                console.print(
                    f"[red]Failed to remove worktree {item.target}: {res.stderr.strip()}[/]"
                )
                if wt.branch:
                    failed_branches.add((item.repo, wt.branch))
                failed = True
            else:
                removed_wt += 1

    for item in br_items:
        if (item.repo, item.target) in failed_branches:
            continue
        if item.switch_to:
            has_local = (
                git(
                    item.repo,
                    "show-ref",
                    "--verify",
                    "--quiet",
                    f"refs/heads/{item.switch_to}",
                ).returncode
                == 0
            )
            res = (
                git(item.repo, "switch", item.switch_to)
                if has_local
                else git(item.repo, "switch", "-t", f"origin/{item.switch_to}")
            )
            if res.returncode != 0:
                console.print(
                    f"[red]Failed to switch to {item.switch_to}: {res.stderr.strip()}[/]"
                )
                failed = True
                continue
            switched_targets.append(item.switch_to)
        res = git(item.repo, "branch", "-D", "--", item.target)
        if res.returncode != 0:
            console.print(
                f"[red]Failed to delete branch {item.target}: {res.stderr.strip()}[/]"
            )
            failed = True
        else:
            removed_br += 1

    if summary := action_summary(
        switched_targets, removed_wt, removed_br, multi, past=True
    ):
        console.print(f"{sentence(summary)}.")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
