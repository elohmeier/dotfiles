"""CyberArk PSM connection tool."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import shlex
import stat
import subprocess
import tempfile
import time
import webbrowser
from contextlib import ExitStack
from pathlib import Path

import questionary
import requests
import rich_click as click
from click.exceptions import Exit
from pydantic_settings import BaseSettings
from rich.console import Console
from rich.table import Table

console = Console(stderr=True)

CONFIG_DIR = Path.home() / ".config" / "cyberark-psm"
CONFIG_FILE = CONFIG_DIR / "config.json"
CACHE_DIR = Path.home() / ".cache" / "cyberark-psm"
ACCOUNTS_CACHE = CACHE_DIR / "accounts.json"
LISTINGS_DIR = CACHE_DIR / "listings"
LISTING_MAX_AGE = 600
PSMP_OPTIONS = ["-o", "ControlMaster=no", "-o", "ControlPath=none"]
SSH_ALIAS = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")
SFTP_LISTING_ENTRY = re.compile(
    r"(?P<kind>[-bcdlps])[rwxstST?-]{9}\s+(?:\S+\s+){6}\S+ (?P<name>.+)"
)

_verbose = False


def log(msg: str) -> None:
    if _verbose:
        console.print(f"[dim]{msg}[/dim]")


# --- Settings ---


class Settings(BaseSettings):
    url: str | None = None
    user: str | None = None
    password_cmd: str | None = None
    component: str | None = None
    transfer_hosts: tuple[str, ...] = ()
    transfer_password_cmd: str | None = None


def _load_settings() -> Settings:
    if CONFIG_FILE.exists():
        return Settings.model_validate_json(CONFIG_FILE.read_text())
    return Settings()


def _save_settings(settings: Settings) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(settings.model_dump_json(indent=2, exclude_none=True))


def _resolve_password(password: str | None, settings: Settings) -> str | None:
    if password:
        return password
    if settings.password_cmd:
        log(f"Running password command: {settings.password_cmd}")
        result = subprocess.run(
            shlex.split(settings.password_cmd),
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        )
        return result.stdout.strip()
    return None


# --- API helpers ---


def api_url(base: str, path: str) -> str:
    base = base.rstrip("/")
    if base.lower().endswith("/passwordvault"):
        base = base[: -len("/passwordvault")]
    return f"{base}/PasswordVault/API{path}"


def _token_path(url: str, user: str) -> Path:
    key = hashlib.sha256(f"{url}\0{user}".encode()).hexdigest()[:16]
    return CACHE_DIR / f"{key}.token"


def _load_cached_token(url: str, user: str) -> str | None:
    path = _token_path(url, user)
    if path.exists():
        log(f"Loaded cached token from {path}")
        return path.read_text().strip()
    log("No cached token found")
    return None


def _save_token(url: str, user: str, token: str) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _token_path(url, user)
    path.write_text(token)
    path.chmod(0o600)
    log(f"Saved token to {path}")


def _login(url: str, user: str, password: str, insecure: bool) -> str:
    login_url = api_url(url, "/Auth/LDAP/Logon")
    log(f"POST {login_url}")
    resp = requests.post(
        login_url,
        json={"username": user, "password": password, "concurrentSession": True},
        verify=not insecure,
    )
    if not resp.ok:
        detail = (resp.text or "")[:200].strip()
        msg = f"Login failed: {resp.status_code} {resp.reason}"
        if detail:
            msg += f"\n{detail}"
        raise click.ClickException(msg)
    log("Login successful")
    return resp.json()


def _get_session(ctx) -> requests.Session:
    if "session" not in ctx.obj:
        url = ctx.obj.get("url")
        if not url:
            raise click.UsageError("Missing option '--url' or CYBERARK_URL env var.")
        user = ctx.obj["user"]
        insecure = ctx.obj["insecure"]

        session = requests.Session()
        session.verify = not insecure

        # Try cached token first
        token = _load_cached_token(url, user)
        if token:
            session.headers["Authorization"] = token
            validate_url = api_url(url, "/Safes?limit=1")
            log(f"Validating cached token: GET {validate_url}")
            resp = session.get(validate_url)
            if resp.ok:
                log("Cached token valid")
                ctx.obj["session"] = session
                return session
            log(f"Cached token expired ({resp.status_code})")

        password = _resolve_password(ctx.obj.get("password"), ctx.obj["settings"])
        if password is None:
            password = click.prompt("Password", hide_input=True)
        token = _login(url, user, password, insecure)
        _save_token(url, user, token)
        session.headers["Authorization"] = token
        ctx.obj["session"] = session
    return ctx.obj["session"]


def _search_accounts(
    session: requests.Session,
    url: str,
    query: str,
    safe: str | None = None,
    limit: int = 25,
) -> list[dict]:
    params: dict = {"search": query, "limit": limit}
    if safe:
        params["filter"] = f"safeName eq {safe}"
    req_url = api_url(url, "/Accounts")
    log(f"GET {req_url} params={params}")
    resp = session.get(req_url, params=params)
    if not resp.ok:
        raise click.ClickException(
            f"Account search failed: {resp.status_code} {resp.reason}"
        )
    accounts = resp.json().get("value", [])
    log(f"Found {len(accounts)} account(s)")
    return accounts


# --- Account ID cache ---


def _load_accounts_cache() -> dict[str, str]:
    if ACCOUNTS_CACHE.exists():
        return json.loads(ACCOUNTS_CACHE.read_text())
    return {}


def _save_accounts_cache(cache: dict[str, str]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ACCOUNTS_CACHE.write_text(json.dumps(cache))


def _resolve_account_id(session: requests.Session, url: str, id_or_query: str) -> str:
    if re.fullmatch(r"[\d_]+", id_or_query):
        log(f"Using {id_or_query} as account ID")
        return id_or_query

    # Check account ID cache
    cache = _load_accounts_cache()
    if id_or_query in cache:
        account_id = cache[id_or_query]
        log(f"Cached account ID for '{id_or_query}': {account_id}")
        return account_id

    accounts = _search_accounts(session, url, id_or_query)
    if not accounts:
        raise click.ClickException(f"No accounts found for '{id_or_query}'.")

    if len(accounts) == 1:
        account_id = accounts[0]["id"]
        log(f"Auto-selected {account_id} ({accounts[0].get('userName', '')})")
        cache[id_or_query] = account_id
        _save_accounts_cache(cache)
        return account_id

    choices = [
        questionary.Choice(
            title=f"{a.get('userName', '')}@{a.get('address', '')} ({a.get('safeName', '')})",
            value=a["id"],
        )
        for a in accounts
    ]
    account_id = questionary.select("Select account:", choices=choices).ask()
    if not account_id:
        raise click.ClickException("No account selected.")
    cache[id_or_query] = account_id
    _save_accounts_cache(cache)
    return account_id


# --- CLI ---


@click.group()
@click.option("--url", envvar="CYBERARK_URL", show_envvar=True, help="PVWA base URL.")
@click.option(
    "-u",
    "--user",
    envvar="CYBERARK_USER",
    show_envvar=True,
    help="Username.",
)
@click.option(
    "-p",
    "--password",
    envvar="CYBERARK_PASSWORD",
    show_envvar=True,
    help="Password (prompts if not set).",
)
@click.option("-k", "--insecure", is_flag=True, help="Skip TLS verification.")
@click.option("-v", "--verbose", is_flag=True, help="Show detailed progress.")
@click.pass_context
def cli(
    ctx,
    url: str | None,
    user: str | None,
    password: str | None,
    insecure: bool,
    verbose: bool,
) -> None:
    """CyberArk PSM connection tool."""
    global _verbose
    _verbose = verbose
    ctx.ensure_object(dict)

    settings = _load_settings()
    url = url or settings.url
    user = user or settings.user or os.environ.get("USER")
    ctx.obj.update(
        url=url,
        user=user,
        password=password,
        insecure=insecure,
        settings=settings,
    )


@cli.command()
@click.option("--url", "cfg_url", help="PVWA base URL.")
@click.option("--user", "cfg_user", help="Username.")
@click.option("--password-cmd", help="Shell command to get password.")
@click.option("--component", help="Default PSM connection component.")
@click.option(
    "--transfer-host",
    "transfer_hosts",
    multiple=True,
    help="Set PSMP SSH aliases for file transfers. Repeat for multiple aliases.",
)
@click.option(
    "--transfer-password-cmd",
    help="Command that supplies the PSMP SSH password. Set to an empty string to use SSH prompts.",
)
@click.pass_context
def config(
    ctx,
    cfg_url: str | None,
    cfg_user: str | None,
    password_cmd: str | None,
    component: str | None,
    transfer_hosts: tuple[str, ...],
    transfer_password_cmd: str | None,
) -> None:
    """Show or update stored configuration."""
    settings = ctx.obj["settings"]
    for host in transfer_hosts:
        if not SSH_ALIAS.fullmatch(host):
            raise click.BadParameter(
                f"Invalid SSH alias: {host}", param_hint="--transfer-host"
            )
    updates = {
        k: v
        for k, v in {
            "url": cfg_url,
            "user": cfg_user,
            "password_cmd": password_cmd,
            "component": component,
            "transfer_hosts": tuple(dict.fromkeys(transfer_hosts)) or None,
            "transfer_password_cmd": transfer_password_cmd,
        }.items()
        if v is not None
    }
    if updates:
        merged = settings.model_dump()
        merged.update(updates)
        settings = Settings(**merged)
        _save_settings(settings)
        console.print("Configuration saved.")
    table = Table(title=f"Config ({CONFIG_FILE})")
    table.add_column("Key")
    table.add_column("Value")
    for k, v in settings.model_dump().items():
        value = ", ".join(v) if isinstance(v, tuple) else v
        table.add_row(k, value or "[dim]not set[/dim]")
    console.print(table)


def _remote_operand(value: str) -> tuple[str, str] | None:
    host, separator, path = value.partition(":")
    if separator and "/" not in host:
        return host, path
    return None


def _transfer_target(ctx: click.Context, target: str) -> tuple[str, str]:
    host, path = _remote_operand(target) or (target, "")
    if not SSH_ALIAS.fullmatch(host) or host not in ctx.obj["settings"].transfer_hosts:
        raise click.UsageError(
            f"Unknown transfer host {host!r}. Set a PSMP SSH alias with "
            "cyberark-psm config --transfer-host."
        )
    return host, path


def _run_file_client(
    ctx: click.Context, client: str, args: list[str], batch: str | None = None
) -> str:
    argv = [client, *PSMP_OPTIONS]
    password_cmd = ctx.obj["settings"].transfer_password_cmd
    try:
        with ExitStack() as stack:
            env = None
            if password_cmd:
                askpass = (
                    Path(stack.enter_context(tempfile.TemporaryDirectory())) / "askpass"
                )
                command = shlex.join(shlex.split(password_cmd))
                if not command:
                    raise click.ClickException(
                        "The transfer password command is empty."
                    )
                askpass.write_text(
                    "#!/bin/sh\n"
                    'case "${SSH_ASKPASS_PROMPT-}:$1" in\n'
                    '    :*[Pp]assword:|:*[Pp]assword:" ") ;;\n'
                    "    *) exit 1 ;;\n"
                    "esac\n"
                    'mkdir "$0.used" 2>/dev/null || exit 1\n'
                    f"password=$({command} </dev/null) || "
                    '{ echo "Transfer password command failed." >&2; exit 1; }\n'
                    'password=${password%%"\n"*}\n'
                    'if [ -z "$password" ]; then\n'
                    '    echo "Transfer password command returned no password." >&2\n'
                    "    exit 1\n"
                    "fi\n"
                    'printf "%s\\n" "$password"\n'
                )
                askpass.chmod(0o700)
                env = {
                    **os.environ,
                    "SSH_ASKPASS": str(askpass),
                    "SSH_ASKPASS_REQUIRE": "force",
                }
                env.pop("SSH_ASKPASS_PROMPT", None)
                argv.extend(
                    [
                        "-o",
                        "PubkeyAuthentication=no",
                        "-o",
                        "NumberOfPasswordPrompts=1",
                        "-o",
                        "StrictHostKeyChecking=yes",
                    ]
                )
            result = subprocess.run(
                [*argv, *args],
                check=False,
                input=batch,
                text=True,
                stdout=subprocess.PIPE if batch is not None else None,
                env=env,
            )
    except FileNotFoundError as error:
        raise click.ClickException(f"Command not found: {error.filename}") from None
    if result.returncode:
        click.echo(f"{client} failed with exit status {result.returncode}.", err=True)
        raise Exit(result.returncode)
    return result.stdout or ""


def _listing_file(host: str, directory: str) -> Path:
    directory = directory.rstrip("/") or "/"
    key = hashlib.sha256(f"{host}\0{directory}".encode()).hexdigest()
    return LISTINGS_DIR / key


def _download_file(ctx: click.Context, source: str, destination: str) -> bool:
    target = Path(destination)
    try:
        if target.is_dir():
            name = source.partition(":")[2].rsplit("/", 1)[-1]
            if name in {"", ".", ".."} or any(char in name for char in r"\*?["):
                return False
            target /= name
        elif destination.endswith("/"):
            return False

        mode = None
        if target.exists(follow_symlinks=False):
            current = target.lstat()
            if (
                not stat.S_ISREG(current.st_mode)
                or current.st_nlink > 1
                or current.st_uid != os.geteuid()
                or not os.access(target, os.W_OK)
            ):
                return False
            mode = current.st_mode & 0o777

        with tempfile.TemporaryDirectory(
            prefix=".cyberark-download-", dir=target.parent
        ) as staging:
            downloaded = Path(staging).absolute() / target.name
            _run_file_client(ctx, "scp", ["--", source, str(downloaded)])
            size = downloaded.stat().st_size
            if mode is not None:
                downloaded.chmod(mode)
            downloaded.replace(target)
    except OSError as error:
        raise click.ClickException(
            f"Could not save {target}: {error.strerror}."
        ) from None
    click.echo(f"Downloaded {target} ({size:,} bytes).", err=True)
    return True


@cli.command()
@click.option("-r", "--recursive", is_flag=True, help="Copy directories recursively.")
@click.argument("source")
@click.argument("destination")
@click.pass_context
def cp(ctx, source: str, destination: str, recursive: bool) -> None:
    """Copy between a local path and HOST:PATH through PSMP."""
    remote = [value for value in (source, destination) if _remote_operand(value)]
    if len(remote) != 1:
        raise click.UsageError("Specify one local path and one remote HOST:PATH.")
    _transfer_target(ctx, remote[0])
    if any(ord(char) < 32 for char in remote[0]):
        raise click.UsageError("Remote paths cannot contain control characters.")
    if (
        not recursive
        and remote[0] == source
        and _download_file(ctx, source, destination)
    ):
        return
    args = ["-r"] if recursive else []
    _run_file_client(ctx, "scp", [*args, "--", source, destination])


@cli.command()
@click.argument("target", metavar="HOST[:DIRECTORY]")
@click.pass_context
def browse(ctx, target: str) -> None:
    """Open an interactive SFTP session through PSMP."""
    host, directory = _transfer_target(ctx, target)
    remote = f"{host}:{directory.rstrip('/')}/" if directory else host
    _run_file_client(ctx, "sftp", ["--", remote])


@cli.command()
@click.argument("target", metavar="HOST[:DIRECTORY]")
@click.pass_context
def ls(ctx, target: str) -> None:
    """List a remote directory and refresh its fish completions."""
    host, directory = _transfer_target(ctx, target)
    directory = directory or "."
    if any(ord(char) < 32 for char in directory):
        raise click.UsageError("Remote paths cannot contain control characters.")
    escaped = directory.replace("\\", "\\\\").replace('"', '\\"')
    output = _run_file_client(
        ctx,
        "sftp",
        ["-o", "BatchMode=no", "-b", "-", "--", host],
        batch=f'@cd "{escaped}"\n@ls -lan\n',
    )
    click.echo(output, nl=False)
    names = []
    for line in output.splitlines():
        match = SFTP_LISTING_ENTRY.fullmatch(line)
        if match is None:
            click.echo("Unable to cache this SFTP listing for completion.", err=True)
            return
        name = match["name"]
        if name in {".", ".."} or "/" in name or not name.isprintable():
            continue
        names.append(f"{name}/" if match["kind"] == "d" else name)
    LISTINGS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile("w", dir=LISTINGS_DIR, delete=False) as listing:
        json.dump(names, listing)
    Path(listing.name).replace(_listing_file(host, directory))


@cli.command("_complete", hidden=True)
@click.option("--copy", is_flag=True)
@click.argument("token")
@click.pass_context
def complete_transfer(ctx, token: str, copy: bool) -> None:
    hosts = ctx.obj["settings"].transfer_hosts
    remote = _remote_operand(token)
    if remote is None:
        for host in hosts:
            click.echo(f"{host}:")
        return
    host, path = remote
    if host not in hosts:
        return
    directory, separator, _ = path.rpartition("/")
    prefix = directory + separator
    listing = _listing_file(host, prefix or ".")
    try:
        if time.time() - listing.stat().st_mtime < LISTING_MAX_AGE:
            for name in json.loads(listing.read_text()):
                if not copy or not any(char in name for char in r"\*?["):
                    click.echo(f"{host}:{prefix}{name}")
    except FileNotFoundError:
        pass


@cli.command()
@click.argument("query")
@click.option("-n", "--limit", default=25, help="Max results.")
@click.option("-s", "--safe", help="Filter by safe name.")
@click.pass_context
def search(ctx, query: str, limit: int, safe: str | None) -> None:
    """Search accounts."""
    session = _get_session(ctx)
    accounts = _search_accounts(session, ctx.obj["url"], query, safe, limit)
    table = Table(title="Accounts")
    for col in ("ID", "Username", "Address", "Safe", "Platform"):
        table.add_column(col)
    for a in accounts:
        table.add_row(
            a.get("id", ""),
            a.get("userName", ""),
            a.get("address", ""),
            a.get("safeName", ""),
            a.get("platformId", ""),
        )
    console.print(table)


def _build_autopost_html(psmgw_url: str, psmgw_request_b64: str) -> str:
    payload = json.loads(base64.b64decode(psmgw_request_b64))
    inputs = "\n".join(
        f'<input name="{html.escape(k)}" type="hidden" value="{html.escape(str(v))}">'
        for k, v in payload.items()
    )
    return (
        "<!doctype html><html><body>"
        f'<form id="psm" method="POST" action="{html.escape(psmgw_url)}">'
        f"{inputs}</form>"
        "<script>document.getElementById('psm').submit();</script>"
        "</body></html>"
    )


def _win(*args: str) -> str:
    try:
        return subprocess.run(
            args, capture_output=True, text=True, cwd="/mnt/c", check=True
        ).stdout.strip()
    except OSError as e:
        raise click.ClickException(
            f"Cannot run {args[0]} ({e.strerror}): WSL interop is unavailable. Fix:\n"
            "echo ':WSLInterop:M::MZ::/init:PF' | sudo tee /etc/binfmt.d/WSLInterop.conf"
            " && sudo systemctl restart systemd-binfmt"
        ) from e


def _open_page(page: str) -> None:
    if os.environ.get("WSL_DISTRO_NAME"):
        # Bypass webbrowser/wslview: Windows can't open \\wsl$ paths reliably
        win_tmp = Path(_win("wslpath", "-u", _win("cmd.exe", "/c", "echo %TEMP%")))
        path = win_tmp / f"psm-{os.getpid()}.html"
        path.write_text(page)
        subprocess.run(
            ["explorer.exe", _win("wslpath", "-w", str(path))],
            cwd="/mnt/c",
            check=False,
        )
        return
    with tempfile.NamedTemporaryFile(suffix=".html", delete=False) as f:
        f.write(page.encode())
    webbrowser.open(f"file://{f.name}")


@cli.command()
@click.argument("id_or_query")
@click.option(
    "-c",
    "--component",
    envvar="CYBERARK_COMPONENT",
    show_envvar=True,
    help="PSM connection component.",
)
@click.option("-r", "--reason", help="Connection reason.")
@click.option(
    "-P",
    "--param",
    "params",
    multiple=True,
    help="Connection param key=value (repeatable).",
)
@click.pass_context
def connect(
    ctx,
    id_or_query: str,
    component: str | None,
    reason: str | None,
    params: tuple[str, ...],
) -> None:
    """Connect to account via PSM."""
    component = component or ctx.obj["settings"].component
    if not component:
        raise click.UsageError(
            "Missing option '-c' / '--component' (no default in config)."
        )

    session = _get_session(ctx)
    url = ctx.obj["url"]
    account_id = _resolve_account_id(session, url, id_or_query)

    body: dict = {"ConnectionComponent": component}
    if reason:
        body["reason"] = reason
    if params:
        body["ConnectionParams"] = {
            k: {"value": v, "ShouldSave": False}
            for p in params
            for k, v in [p.split("=", 1)]
        }
        log(f"ConnectionParams: {body['ConnectionParams']}")

    connect_url = api_url(url, f"/Accounts/{account_id}/PSMConnect")
    log(f"POST {connect_url}")
    resp = session.post(connect_url, json=body)
    if not resp.ok:
        raise click.ClickException(
            f"PSM connect failed: {resp.status_code} {resp.reason} {resp.text[:500]}"
        )
    data = resp.json()

    log(f"PSMGWURL: {data['PSMGWURL']}")
    _open_page(_build_autopost_html(data["PSMGWURL"], data["PSMGWRequest"]))
    console.print(f"Opening PSM session for account {account_id}...")


@cli.command()
@click.option("-s", "--search", "search_term", help="Search safes.")
@click.pass_context
def safes(ctx, search_term: str | None) -> None:
    """List accessible safes."""
    session = _get_session(ctx)
    params: dict = {"limit": 100}
    if search_term:
        params["search"] = search_term
    safes_url = api_url(ctx.obj["url"], "/Safes")
    log(f"GET {safes_url} params={params}")
    resp = session.get(safes_url, params=params)
    if not resp.ok:
        raise click.ClickException(
            f"Safes query failed: {resp.status_code} {resp.reason}"
        )
    table = Table(title="Safes")
    table.add_column("Safe Name")
    for s in resp.json().get("value", []):
        table.add_row(s.get("safeName", ""))
    console.print(table)


def main() -> None:
    cli(standalone_mode=True)


if __name__ == "__main__":
    main()
