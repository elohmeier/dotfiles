import functools
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

import httpx
import questionary
import rich_click as click
from rich.console import Group
from rich.live import Live
from rich.table import Table
from rich.text import Text

from scripts import teamcity
from scripts.glab_ship import git, osc, poll, show

BUILD = (
    "build(id,buildTypeId,number,state,status,statusText,webUrl,branchName,"
    "percentageComplete,waitReason,buildType(name),revisions(revision(version)),"
    "lastChanges(change(comment)))"
)
ICONS = {
    "SUCCESS": "[green]✔[/]",
    "FAILURE": "[red]✘[/]",
    "UNKNOWN": "[red]⊘[/]",
    "running": "[blue]⟳[/]",
    "queued": "[yellow]…[/]",
}
PR_URL = re.compile(r"https?://\S+/(?:pull-requests|pull|merge_requests)/(\d+)")
MERGED = r"^(?:Merge )?[Pp]ull request #{n}\b"
CONFIG = teamcity.Config("", None, None, True, 60)


def tc(path: str, method: str = "GET", body: dict | None = None, **params: str):
    return teamcity.request(
        CONFIG, f"/app/rest/{path}", list(params.items()), method=method, body=body
    ).json()


def builds(locator: str) -> list[dict]:
    locator += ",defaultFilter:false,state:any"
    return tc("builds", locator=locator, fields=BUILD).get("build", [])


def connect(url: str, host: str | None, token_command: str | None, verify: bool):
    global CONFIG
    CONFIG = teamcity.Config(url.rstrip("/"), host, token_command, verify, 60)
    # resolve the token once instead of running the token command on every poll
    os.environ["TEAMCITY_TOKEN"] = teamcity.token(CONFIG)


def discover() -> str:
    """The topmost TeamCity project with a VCS root for the origin remote."""
    url = git("config", "--get", "remote.origin.url")
    roots = tc(
        "vcs-roots",
        locator=f"property:(name:url,value:({url}),matchType:equals)",
        fields="vcs-root(project(id,parentProjectId))",
    ).get("vcs-root", [])
    ids = {r["project"]["id"] for r in roots}
    top = {
        r["project"]["id"] for r in roots if r["project"]["parentProjectId"] not in ids
    }
    if len(top) != 1:
        raise click.ClickException(
            f"{len(top)} TeamCity projects use {url}, pass --project"
        )
    return top.pop()


def build_types(project: str) -> dict[str, dict]:
    return {
        b["id"]: b
        for b in tc(
            "buildTypes",
            locator=f"affectedProject:(id:{project}),count:1000",
            fields="buildType(id,name,vcs-root-entries(vcs-root-entry(id)),"
            "snapshot-dependencies(snapshot-dependency(source-buildType(id))))",
        )["buildType"]
    }


def chain(bts: dict[str, dict], bt: str) -> list[str]:
    """The build type and its transitive snapshot dependencies, dependencies first."""
    out: list[str] = []

    def visit(i: str):
        for d in bts[i]["snapshot-dependencies"].get("snapshot-dependency", []):
            if (src := d["source-buildType"]["id"]) in bts:
                visit(src)
        if i not in out:
            out.append(i)

    visit(bt)
    return out


def complete_target(ctx: click.Context, _param, incomplete: str) -> list[str]:
    p = ctx.params
    connect(p["url"], p.get("host"), p.get("token_command"), p.get("verify", True))
    return [i for i in build_types(p.get("project") or discover()) if incomplete in i]


def vcs_type(bts: dict[str, dict], target: str) -> str:
    """The first build type of the chain with a VCS root."""
    return next(
        i
        for i in chain(bts, target)
        if bts[i]["vcs-root-entries"].get("vcs-root-entry")
    )


def existing(bts: dict[str, dict], target: str, sha: str) -> int | None:
    """The newest queued, running or successful target build whose chain built sha."""
    found = [
        b
        for root in builds(
            f"buildType:(id:{vcs_type(bts, target)}),revision:(version:{sha})"
        )
        for b in builds(
            f"buildType:(id:{target}),snapshotDependency:(from:(id:{root['id']}))"
        )
        if b["state"] != "finished" or b["status"] == "SUCCESS"
    ]
    return max((b["id"] for b in found), default=None)


def start(bts: dict[str, dict], target: str, sha: str, branch: str) -> int:
    """Queue the target pinned to sha; TeamCity reuses dependency builds of that revision."""
    vcs = vcs_type(bts, target)
    show(f"waiting for TeamCity to see {sha[:8]}")
    locator = f"version:{sha},buildType:(id:{vcs})"
    change = poll(
        lambda: next(
            iter(tc("changes", locator=locator, fields="change(id)").get("change", [])),
            None,
        ),
        5,
    )
    body = {
        "buildType": {"id": target},
        "lastChanges": {"change": [{"id": change["id"]}]},
    }
    # branch filters like "+:<default>" reject the default branch by its name
    branches = tc(
        f"buildTypes/id:{vcs}/branches",
        locator="policy:ALL_BRANCHES",
        fields="branch(name,default)",
    ).get("branch", [])
    if not any(b.get("default") and b["name"] == branch for b in branches):
        body["branchName"] = branch
    return tc("buildQueue", "POST", body, fields="id")["id"]


@functools.cache
def bitbucket_auth() -> tuple[str, str]:
    token = (
        os.getenv("BITBUCKET_TOKEN")
        or subprocess.check_output(
            shlex.split(os.environ["BITBUCKET_TOKEN_COMMAND"]), text=True
        ).splitlines()[0]
    )
    return os.environ["BITBUCKET_USERNAME"], token.strip()


def bb(method: str, path: str, body: dict | None = None) -> dict:
    """Bitbucket Server REST request below BITBUCKET_URL."""
    host = os.getenv("BITBUCKET_HOST")
    insecure = os.getenv("BITBUCKET_INSECURE", "").lower() in ("1", "true", "yes")
    with httpx.Client(
        auth=bitbucket_auth(),
        headers={"X-Atlassian-Token": "no-check"} | ({"Host": host} if host else {}),
        verify=not insecure,
        timeout=60,
    ) as client:
        r = client.request(
            method,
            os.environ["BITBUCKET_URL"].rstrip("/") + path,
            json=body,
            extensions={"sni_hostname": host} if host else None,
        )
    if r.is_error:
        try:
            detail = r.json()["errors"][0]["message"]
        except (ValueError, KeyError, IndexError):
            detail = r.reason_phrase
        raise click.ClickException(f"Bitbucket {method} {path}: {detail}")
    return r.json() if r.content else {}


def bitbucket(url: str) -> dict | None:
    """The Bitbucket Server pull request, if BITBUCKET_URL is configured."""
    path = urlsplit(url).path
    if not os.getenv("BITBUCKET_URL") or not path.startswith("/projects/"):
        return None
    return bb("GET", f"/rest/api/1.0{path}")


def review(url: str, pr: dict, approve: bool, merge: bool) -> str:
    """Approve, then merge the open pull request once all its builds succeeded."""
    if not (approve or merge):
        return ""
    sha = pr["fromRef"]["latestCommit"]
    states = {
        s["state"]
        for s in bb("GET", f"/rest/build-status/1.0/commits/{sha}?limit=100")["values"]
    }
    if states != {"SUCCESSFUL"}:
        return "builds failed" if "FAILED" in states else "waiting for builds"
    api = f"/rest/api/1.0{urlsplit(url).path}"
    user = os.environ["BITBUCKET_USERNAME"]
    me = next((r for r in pr["reviewers"] if r["user"]["name"] == user), None)
    if approve and not (me and me["approved"]):
        slug = me["user"]["slug"] if me else user
        bb(
            "PUT",
            f"{api}/participants/{slug}",
            {"user": {"name": user}, "approved": True, "status": "APPROVED"},
        )
        return "approved"
    if not merge:
        return ""
    check = bb("GET", f"{api}/merge")
    if not check["canMerge"]:
        return "; ".join(v["summaryMessage"] for v in check["vetoes"])
    bb("POST", f"{api}/merge?version={pr['version']}", {})
    return "merging"


def icon(b: dict) -> str:
    return ICONS.get(b["status"] if b["state"] == "finished" else b["state"], "?")


def table(title: str, bs: list[dict]) -> Table:
    t = Table(
        title=title, title_justify="left", show_header=False, box=None, padding=(0, 1)
    )
    for b in bs:
        rev = (b.get("revisions", {}).get("revision") or [{}])[0].get("version", "")
        if b["state"] == "running":
            info = f"{b.get('percentageComplete', 0)}% {b.get('statusText', '')}"
        else:
            info = b.get("statusText") or b.get("waitReason") or b["state"]
        t.add_row(
            f"  {icon(b)}",
            f"[link={b['webUrl']}]{b['buildType']['name']}[/]",
            f"#{b['number']}" if "number" in b else "",
            b.get("branchName") or "",
            rev[:8],
            Text(info),
        )
    return t


def watch(
    project: str,
    bts: dict[str, dict],
    build_id: int,
    pattern: str,
    approve: bool = False,
    merge: bool = False,
):
    """Watch the chain, then the pull request it created and the builds of its merge."""
    order: dict[str, int] = {}
    chain_builds: list[dict] = []
    target: dict = {}
    with Live(auto_refresh=False) as live:
        while True:
            if target.get("state") != "finished":
                chain_builds = builds(
                    f"snapshotDependency:(to:(id:{build_id}),includeInitial:true)"
                )
                target = next(b for b in chain_builds if b["id"] == build_id)
                order = order or {
                    i: n for n, i in enumerate(chain(bts, target["buildTypeId"]))
                }
                chain_builds.sort(key=lambda b: order.get(b["buildTypeId"], -1))
            parts: list = [
                table(f"[bold]{target['buildType']['name']}[/] chain", chain_builds)
            ]
            done = sum(b["state"] == "finished" for b in chain_builds)
            pr = PR_URL.search(target.get("statusText", ""))
            if target["state"] != "finished":
                show(f"chain {done}/{len(chain_builds)}", done, len(chain_builds))
            elif target["status"] != "SUCCESS" or not pr:
                live.update(Group(*parts), refresh=True)
                if target["status"] != "SUCCESS":
                    raise click.ClickException(
                        f"{target['buildType']['name']}: {target.get('statusText')}"
                    )
                return
            else:
                url, n = pr.group(0), pr.group(1)
                later = builds(
                    f"affectedProject:(id:{project}),branch:default:any,sinceBuild:(id:{build_id})"
                )
                merged_by = re.compile(pattern.format(n=n), re.MULTILINE)
                deploys = [
                    b
                    for b in later
                    if any(
                        merged_by.search(c.get("comment", ""))
                        for c in b.get("lastChanges", {}).get("change", [])
                    )
                ]
                checks = [
                    b for b in later if (b.get("branchName") or "").endswith(f"/{n}")
                ]
                pull = bitbucket(url)
                if pull and pull["state"] == "DECLINED":
                    raise click.ClickException(f"pull request declined: {url}")
                if deploys or (pull and pull["state"] == "MERGED"):
                    status = "[green]merged[/]"
                else:
                    approved = [
                        r["user"]["displayName"]
                        for r in (pull or {}).get("reviewers", [])
                        if r["approved"]
                    ]
                    note = review(url, pull, approve, merge) if pull else ""
                    status = (
                        "[yellow]waiting for approval/merge[/]"
                        + (f" (approved: {', '.join(approved)})" if approved else "")
                        + (f" [dim]{note}[/]" if note else "")
                    )
                parts.append(Text.from_markup(f"{status}: [link={url}]{url}[/]"))
                if checks:
                    parts.append(table("pull request checks", checks))
                if deploys:
                    parts.append(table("[bold]deployment[/]", deploys))
                    finished = sum(b["state"] == "finished" for b in deploys)
                    show(f"deploy {finished}/{len(deploys)}", finished, len(deploys))
                    if finished == len(deploys):
                        live.update(Group(*parts), refresh=True)
                        if failed := [
                            b["buildType"]["name"]
                            for b in deploys
                            if b["status"] != "SUCCESS"
                        ]:
                            raise click.ClickException(f"failed: {', '.join(failed)}")
                        return
                else:
                    show(f"waiting for merge of #{n}")
                    osc("9;4;4;100")
            live.update(Group(*parts), refresh=True)
            time.sleep(5 if target["state"] != "finished" or deploys else 15)


@click.command()
@click.option("--url", envvar="TEAMCITY_URL", required=True, help="TeamCity base URL.")
@click.option(
    "--host", envvar="TEAMCITY_HOST", help="Host header and TLS SNI override."
)
@click.option("--token-command", envvar="TEAMCITY_TOKEN_COMMAND")
@click.option(
    "--verify/--no-verify", envvar="TEAMCITY_VERIFY", default=True, show_default=True
)
@click.option(
    "-p",
    "--project",
    help="TeamCity project ID, discovered from the origin remote by default.",
)
@click.option(
    "-t",
    "--target",
    shell_complete=complete_target,
    help="Build configuration ID to run; prompts if omitted.",
)
@click.option(
    "-a", "--attach", type=int, help="Watch an existing build instead of starting one."
)
@click.option(
    "--merge-pattern",
    default=MERGED,
    show_default=True,
    help="Regex for the merge commit message; {n} is the pull request number.",
)
@click.option(
    "--approve",
    is_flag=True,
    envvar="TC_DEPLOY_APPROVE",
    help="Approve the pull request once its builds succeeded (Bitbucket Server).",
)
@click.option(
    "--merge",
    is_flag=True,
    envvar="TC_DEPLOY_MERGE",
    help="Merge the pull request once its builds succeeded and it is mergeable.",
)
@click.option(
    "-n",
    "--new",
    is_flag=True,
    help="Queue a new build even if one for HEAD is queued, running or succeeded.",
)
@click.option(
    "-y",
    "--yes/--confirm",
    default=True,
    show_default=True,
    help="Skip the confirmation.",
)
def main(
    url: str,
    host: str | None,
    token_command: str | None,
    verify: bool,
    project: str | None,
    target: str | None,
    attach: int | None,
    merge_pattern: str,
    approve: bool,
    merge: bool,
    new: bool,
    yes: bool,
):
    """Run a TeamCity build chain for HEAD of the current repository and watch it.

    Discovers the TeamCity project from the origin remote and starts the
    selected build configuration pinned to HEAD; its snapshot dependencies
    run first or reuse builds of the same revision. If the build reports a
    pull request URL in its status, waits for the approval and merge, then
    watches the builds started by the merge commit until they finish.
    Optionally reads the pull request state from Bitbucket Server via
    BITBUCKET_URL, BITBUCKET_USERNAME and BITBUCKET_TOKEN(_COMMAND); with
    --approve and --merge, approves and merges it once all builds reported
    for its latest commit succeeded and Bitbucket allows the merge.
    """
    # turn kill/closed tab into SystemExit so the progress bar shows the error
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(1))
    try:
        connect(url, host, token_command, verify)
        project = project or discover()
        bts = build_types(project)
        if (approve or merge) and not os.getenv("BITBUCKET_URL"):
            raise click.ClickException("--approve/--merge need BITBUCKET_URL")
        if not attach:
            attach = deploy(project, bts, target, new, yes)
        watch(project, bts, attach, merge_pattern, approve, merge)
    except BaseException as e:
        osc("9;4;0" if isinstance(e, (KeyboardInterrupt, click.Abort)) else "9;4;2")
        if isinstance(e, KeyboardInterrupt) and attach:
            click.echo(f"stopped watching, resume with: tc-deploy --attach {attach}")
        raise
    osc("9;4;0")
    show("✓ done", 1, 1)


def deploy(
    project: str, bts: dict[str, dict], target: str | None, new: bool, yes: bool
) -> int:
    sha, branch = git("rev-parse", "HEAD"), git("rev-parse", "--abbrev-ref", "HEAD")
    if subprocess.run(
        ["git", "merge-base", "--is-ancestor", "HEAD", "@{u}"], check=False
    ).returncode:
        raise click.ClickException("HEAD is not pushed")
    click.echo(f"{project} @ {branch} {git('log', '-1', '--format=%h %s')}")

    def label(i: str) -> str:
        return " → ".join(bts[c]["name"] for c in chain(bts, i))

    if not target:
        default = max(bts, key=lambda i: len(chain(bts, i)))
        target = questionary.select(
            "target:", [questionary.Choice(label(i), i) for i in bts], default=default
        ).ask()
        if not target:
            raise click.Abort()
    elif target not in bts:
        raise click.ClickException(f"unknown build configuration {target} in {project}")
    if not new and (build_id := existing(bts, target, sha)):
        click.echo(f"attaching to build {build_id} for {sha[:8]}, use --new to rerun")
        return build_id
    if not yes and not questionary.confirm(f"run {label(target)}?").ask():
        raise click.Abort()
    build_id = start(bts, target, sha, branch)
    click.echo(f"queued build {build_id}, resume with: tc-deploy --attach {build_id}")
    return build_id


if __name__ == "__main__":
    main()
