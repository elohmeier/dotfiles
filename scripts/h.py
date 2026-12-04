"""Find or clone repositories in ghq roots and print their directory."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Never
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

import click

CODE_ROOT = Path.home() / "repos"


def abort(message: str) -> Never:
    click.echo(Path.cwd())
    click.echo(message, err=True)
    raise SystemExit(1)


def output(*args: str) -> str:
    return subprocess.run(
        args, check=False, stdout=subprocess.PIPE, text=True
    ).stdout.strip()


def checkout_roots() -> tuple[Path, ...]:
    if override := os.environ.get("GHQ_ROOT"):
        paths = override.split(os.pathsep)
    else:
        general = output(
            "git", "config", "--path", "--get-all", "ghq.root"
        ).splitlines()
        scoped = output(
            "git", "config", "--null", "--path", "--get-regexp", r"^ghq\..+\.root$"
        )
        paths = list(reversed(general or [str(CODE_ROOT)]))
        paths.extend(entry.partition("\n")[2] for entry in scoped.split("\0") if entry)
    return tuple(dict.fromkeys(Path(path).expanduser().absolute() for path in paths))


def url_path(url: str) -> Path:
    if "://" not in url:
        url = "ssh://" + url.replace(":", "/", 1)
    parsed = urlsplit(url)
    relative = Path(parsed.hostname or "") / parsed.path.lstrip("/")
    if relative.suffix == ".git":
        relative = relative.with_suffix("")

    roots = checkout_roots()
    configured = ""
    if not os.environ.get("GHQ_ROOT"):
        configured = output(
            "git", "config", "--path", "--get-urlmatch", "ghq.root", url
        )
    root = Path(configured).expanduser().absolute() if configured else roots[0]
    candidates = (candidate / relative for candidate in (root, *roots))
    return next((path for path in candidates if path.is_dir()), root / relative)


def find_repo(term: str) -> Path | None:
    def matches(path: Path) -> bool:
        name = path.name.lower() if term == term.lower() else path.name
        return name == term

    found = None
    found_depth = -1
    for root in checkout_roots():
        for directory, children, _ in os.walk(root):
            children.sort()
            path = Path(directory)
            depth = len(path.relative_to(root).parts)
            if matches(path) and depth > found_depth:
                found, found_depth = path, depth
            if depth >= 3:
                children.clear()
    if found is not None or not shutil.which("ghq"):
        return found

    # ghq discovers actual checkouts in deeper namespaces.
    paths = output("ghq", "list", "--full-path").splitlines()
    return next((path for path in map(Path, sorted(paths)) if matches(path)), None)


@click.command(
    add_help_option=False,
    context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False},
)
@click.argument("term", required=False)
@click.argument("git_opts", nargs=-1, type=click.UNPROCESSED)
def main(term: str | None, git_opts: tuple[str, ...]) -> None:
    """Find or clone a repository, passing trailing options to git clone."""
    if term is None or term in ("-h", "--help"):
        abort("Usage: h (<name> | <repo>/<name> | <url>) [git opts]")

    # git config: h.rewrite = "<regex> <replacement>", h.svn = <svn URL prefix>
    for rule in output("git", "config", "--get-all", "h.rewrite").splitlines():
        pattern, replacement = rule.split(maxsplit=1)
        term = re.sub(pattern, replacement, term, count=1)
    svn = next(
        (
            p
            for p in output("git", "config", "--get-all", "h.svn").split()
            if term.startswith(p)
        ),
        None,
    )
    url = term
    if match := re.fullmatch(r"([\w.\-]+)/([\w.\-]+)", term):
        owner, repo = match.groups()
        try:
            with urlopen(f"https://api.github.com/repos/{owner}/{repo}") as response:
                info = json.load(response)
            owner, repo = info["owner"]["login"], info["name"]
        except HTTPError:
            pass
        url = f"git@github.com:{owner}/{repo}.git"
        path = url_path(url)
    elif svn:
        fetch = output("git", "ls-remote", "--get-url", term)
        url = output(
            "svn", "info", "--non-interactive", "--show-item", "repos-root-url", fetch
        )
        if not url:
            abort(f"{term} not found")
        svn = term[: len(term) - len(fetch) + len(url)]
        path = url_path(svn)
    elif "://" in term or re.fullmatch(r"git(?:ea)?@[^:]+:.*", term):
        path = url_path(term)
    elif re.fullmatch(r"[\w.\-]+", term):
        path = find_repo(term)
        if path is not None and path.suffix == ".git":
            path = path.with_suffix("")
    else:
        abort(f"Unknown pattern for {term}")

    if path is None:
        abort(f"{term} not found")
    if not path.is_dir():
        missing = []
        parent = path.parent
        while not parent.is_dir():
            missing.append(parent)
            parent = parent.parent
        path.parent.mkdir(parents=True, exist_ok=True)
        clone = (
            ["svn", "clone", f"--rewrite-root={svn}", *(git_opts or ("-r", "HEAD"))]
            if svn
            else ["clone", *(git_opts or ("--recursive",))]
        )
        result = subprocess.run(
            ["git", *clone, "--", url, str(path)], check=False, stdout=sys.stderr
        )
        if result.returncode:
            for parent in missing:
                parent.rmdir()
            raise SystemExit(result.returncode)
    click.echo(path)


if __name__ == "__main__":
    main()
