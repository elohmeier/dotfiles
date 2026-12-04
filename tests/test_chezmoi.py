import base64
import gzip
import hashlib
import hmac
import json
import os
import plistlib
import queue
import re
import shutil
import subprocess
import sys
import threading
import tomllib
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
THEMES = ("tokyonight_day", "tokyonight_night", "cyberdream_light", "cyberdream")


@pytest.fixture
def render(tmp_path):
    tools = {}
    for name in ("chezmoi", "fish", "bash", "zsh", "jq"):
        executable = shutil.which(name)
        if executable is None:
            pytest.skip(f"{name} is required for dotfiles validation")
        tools[name] = executable

    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in [
        "fish",
        "nvim",
        "bat",
        "fzf",
        "vivid",
        "uv",
        "mise",
        "rbenv",
        "starship",
        "zoxide",
        "atuin",
        "tmux",
        "claude",
        "codex",
        "agy",
        "brew",
        "apk",
        "lbu",
        "tic",
        "task",
        "git",
        "sqlite3",
        "lockf",
        "flock",
    ]:
        binary = bin_dir / name
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
    for name, output in {
        "stat": "ext4",
        "sha256sum": "test-ca-hash",
        "npm": "12.0.0",
    }.items():
        binary = bin_dir / name
        binary.write_text(f"#!/bin/sh\nprintf '%s\\n' '{output}'\n")
        binary.chmod(0o755)
    (bin_dir / "python3").symlink_to(sys.executable)
    (bin_dir / "jq").symlink_to(tools["jq"])
    env = {
        "HOME": str(home),
        "PATH": str(bin_dir) + os.pathsep + os.defpath,
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local/share"),
    }

    def run(platform, theme, extra_data=None):
        override_data = {
            "chezmoi": {
                "os": "linux" if platform == "wsl" else platform,
                "hostname": "test",
                "homeDir": str(home),
                "kernel": {
                    "osrelease": "microsoft-standard-WSL2"
                    if platform == "wsl"
                    else platform
                },
            },
            "isWSL": platform == "wsl",
            "theme": theme,
            **(extra_data or {}),
        }
        args = [
            tools["chezmoi"],
            "--no-tty",
            "--skip-secrets",
            "--source",
            str(ROOT / "home"),
            "--working-tree",
            str(ROOT),
            "--destination",
            str(home),
            "--config",
            str(tmp_path / "chezmoi.toml"),
            "--persistent-state",
            str(tmp_path / "state.boltdb"),
            "--cache",
            str(tmp_path / "cache"),
            "--override-data",
            json.dumps(override_data),
        ]
        subprocess.run(
            [*args, "init", "--data=false", "--promptDefaults"],
            env=env,
            check=True,
            capture_output=True,
        )
        result = subprocess.run(
            [*args, "dump", "--format=json"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(result.stdout), tools

    return run


@pytest.mark.parametrize("platform", ("darwin", "linux", "wsl"))
@pytest.mark.parametrize("theme", THEMES)
def test_rendered_configuration(render, platform, theme):
    entries, tools = render(platform, theme)
    assert ".config/fish/config.fish" in entries
    assert ".local/bin/taskwarrior-backup" in entries
    assert (".local/bin/ocr" in entries) == (platform == "darwin")
    assert ("Library/LaunchAgents/de.enno.taskwarrior-backup.plist" in entries) == (
        platform == "darwin"
    )
    assert (".config/systemd/user/taskwarrior-backup.timer" in entries) == (
        platform != "darwin"
    )
    assert ("Library/Application Support/k9s" in entries) == (platform == "darwin")
    assert any(".chezmoiscripts/wsl/" in name for name in entries) == (
        platform == "wsl"
    )
    assert any(".chezmoiscripts/darwin/" in name for name in entries) == (
        platform == "darwin"
    )
    assert any(".chezmoiscripts/linux/" in name for name in entries) == (
        platform != "darwin"
    )

    for name, entry in entries.items():
        if entry["type"] not in ("file", "script"):
            continue
        contents = entry.get("contents", "")
        suffix = Path(name).suffix
        if suffix == ".json":
            json.loads(contents)
        elif suffix == ".plist":
            plistlib.loads(contents.encode())
        elif suffix == ".toml":
            tomllib.loads(contents)
        elif suffix in (".yaml", ".yml"):
            yaml.safe_load(contents)

        shell = None
        if suffix == ".fish":
            shell = "fish"
        elif name in (".bashrc", ".zshrc"):
            shell = name[1:-2]
        elif match := re.match(r"^#![^\n]*\b(bash|sh|zsh)\s*(?:\n|$)", contents):
            shell = match[1]
        if shell:
            checked = subprocess.run(
                [tools.get(shell, shell), "-n"],
                check=False,
                input=contents,
                capture_output=True,
                text=True,
            )
            assert checked.returncode == 0, f"{name}: {checked.stderr}"
        if "<<'FISH'\n" in contents:
            body = contents.split("<<'FISH'\n", 1)[1].split("\nFISH", 1)[0]
            checked = subprocess.run(
                [tools["fish"], "--no-config", "-n"],
                check=False,
                input=body,
                capture_output=True,
                text=True,
            )
            assert checked.returncode == 0, f"{name}: {checked.stderr}"


@pytest.mark.parametrize("theme", THEMES)
def test_neovim_ignores_external_runtime_and_packages(render, tmp_path, theme):
    nvim = shutil.which("nvim")
    if nvim is None:
        pytest.skip("Neovim is required for runtime validation")
    version = subprocess.check_output([nvim, "--version"], text=True).splitlines()[0]
    match = re.search(r"v(\d+)\.(\d+)", version)
    if match is None or tuple(map(int, match.groups())) < (0, 12):
        pytest.skip("Neovim 0.12 or later is required")

    entries, _ = render("linux", theme)
    home = tmp_path / "home"
    for name, entry in entries.items():
        if name.startswith(".config/nvim/") and entry["type"] == "file":
            path = home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(entry["contents"])

    data = tmp_path / "nvim-data"
    site = data / "nvim/site"
    for path in (
        site / "plugin/unwanted.lua",
        site / "pack/test/start/unwanted/plugin/unwanted.lua",
    ):
        path.parent.mkdir(parents=True)
        path.write_text("vim.g.unwanted_runtime_loaded = true\n")
    (site / "parser").mkdir()
    (site / "parser/c.so").touch()

    env = os.environ.copy()
    for key in ("VIM", "VIMRUNTIME", "NVIM_APPNAME"):
        env.pop(key, None)
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(data),
        XDG_STATE_HOME=str(tmp_path / "nvim-state"),
        XDG_CACHE_HOME=str(tmp_path / "nvim-cache"),
    )
    expected = theme.replace("_", "-")
    check = tmp_path / "check.lua"
    check.write_text(f"""
if vim.v.errmsg ~= "" or vim.g.colors_name ~= "{expected}"
  or vim.g.unwanted_runtime_loaded or vim.o.runtimepath:find(vim.fn.stdpath("data") .. "/site", 1, true)
  or vim.fn.exists(":Undotree") ~= 2 or vim.fn.exists(":DiffTool") ~= 2
  or vim.fn.exists(":Telescope") ~= 0 or vim.fn.exists(":Gitsigns") ~= 0
  or vim.fn.maparg("ys", "n") == ""
  or vim.fn.exists(":TSInstall") ~= 0 or vim.fn.exists(":TSUpdate") ~= 0
  then vim.cmd.cquit() end
""")
    env["DOTFILES_NVIM_CHECK"] = str(check)
    result = subprocess.run(
        [
            nvim,
            "--headless",
            "-i",
            "NONE",
            "-c",
            "lua dofile(vim.env.DOTFILES_NVIM_CHECK)",
            "-c",
            "qa",
        ],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_bootstrap_detects_tools_installed_by_package_hook(tmp_path):
    executable = shutil.which("chezmoi")
    if executable is None:
        pytest.skip("chezmoi is required for bootstrap validation")
    home = tmp_path / "home"
    source = tmp_path / "source"
    hooks = source / ".chezmoiscripts"
    hooks.mkdir(parents=True)
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (source / "tool.tmpl").write_text('{{ if lookPath "new-tool" }}installed{{ end }}')
    (hooks / "run_onchange_before_install-packages.sh.tmpl").write_text(
        f"#!/bin/sh\nprintf '#!/bin/sh\\n' > '{bin_dir}/new-tool'\n"
        f"chmod +x '{bin_dir}/new-tool'\n"
    )
    config = tmp_path / "chezmoi.toml"
    config.write_text("")
    wrapper = bin_dir / "chezmoi"
    wrapper.write_text(
        f"#!/bin/sh\nexec '{executable}' --source '{source}' "
        f"--destination '{home}' --config '{config}' "
        f"--persistent-state '{tmp_path}/state.boltdb' \"$@\"\n"
    )
    wrapper.chmod(0o755)
    subprocess.run(
        ["sh", str(ROOT / "scripts/bootstrap.sh")],
        env={"HOME": str(home), "PATH": str(bin_dir) + os.pathsep + os.defpath},
        check=True,
        capture_output=True,
    )
    assert (home / "tool").read_text() == "installed"


def test_antigravity_pushover_plugin_and_notifier(render, tmp_path):
    entries_off, _ = render("linux", "tokyonight_day")
    assert ".gemini/config/plugins/pushover/plugin.json" not in entries_off
    assert ".gemini/config/plugins/pushover/hooks.json" not in entries_off

    entries, _ = render(
        "linux",
        "tokyonight_day",
        extra_data={"pushoverUserKey": "user-key", "pushoverApiToken": "api-token"},
    )
    plugin = json.loads(
        entries[".gemini/config/plugins/pushover/plugin.json"]["contents"]
    )
    hooks = json.loads(
        entries[".gemini/config/plugins/pushover/hooks.json"]["contents"]
    )
    assert plugin["name"] == "pushover"
    assert hooks["pushover"]["Stop"][0]["command"].endswith(
        "/.local/bin/agent-pushover-notify Antigravity"
    )
    assert hooks["pushover"]["PreToolUse"][0]["matcher"] == "ask_question"

    script_src = entries[".local/bin/agent-pushover-notify"]["contents"]
    compile(script_src, "agent-pushover-notify", "exec")

    enc_key = "0" * 64
    encrypted_entries, _ = render(
        "linux",
        "tokyonight_day",
        extra_data={
            "pushoverUserKey": "user-key",
            "pushoverApiToken": "api-token",
            "pushoverEncryptionKey": enc_key,
        },
    )
    encrypted_src = encrypted_entries[".local/bin/agent-pushover-notify"]["contents"]
    compile(encrypted_src, "agent-pushover-notify-encrypted", "exec")

    requests: queue.Queue[dict[str, str]] = queue.Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode()
            requests.put(
                {
                    k: v[0]
                    for k, v in urllib.parse.parse_qs(
                        body, keep_blank_values=True
                    ).items()
                }
            )
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    env = {**os.environ, "PUSHOVER_API_URL": f"http://127.0.0.1:{server.server_port}"}

    script = tmp_path / "agent-pushover-notify"
    script.write_text(script_src)
    script.chmod(0o755)
    enc_script = tmp_path / "agent-pushover-notify-encrypted"
    enc_script.write_text(encrypted_src)
    enc_script.chmod(0o755)

    project = tmp_path / "demo-repo"
    project.mkdir()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        "\n".join(
            json.dumps(step)
            for step in (
                {"type": "USER_INPUT", "content": "old prompt"},
                {"type": "PLANNER_RESPONSE", "content": "stale reply"},
                {"type": "USER_INPUT", "content": "new prompt"},
                {
                    "type": "PLANNER_RESPONSE",
                    "content": "**All** [tests](https://example.com) passed",
                },
            )
        )
        + "\n"
    )
    subagent_transcript = tmp_path / "subagent.jsonl"
    subagent_transcript.write_text(
        "\n".join(
            json.dumps(step)
            for step in (
                {"type": "SYSTEM_MESSAGE", "content": "sender=parent-id"},
                {"type": "PLANNER_RESPONSE", "content": "subagent done"},
            )
        )
        + "\n"
    )

    def run_hook(payload: dict, bin_path: Path = script) -> dict:
        res = subprocess.run(
            [str(bin_path), "Antigravity"],
            input=json.dumps(payload),
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(res.stdout)

    try:
        # 1. Stop (normal, fullyIdle=true) reads latest PLANNER_RESPONSE after last USER_INPUT
        assert run_hook(
            {
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
                "cwd": str(project),
                "transcriptPath": str(transcript),
            }
        ) == {"decision": "stop"}
        sent = requests.get(timeout=3)
        assert sent["title"] == "demo-repo · Antigravity"
        assert sent["message"].startswith("All tests passed\n—")
        assert sent["sound"] == "classical"

        # 2. Stop (intermediate pause with fullyIdle=false) suppresses Pushover
        assert run_hook(
            {
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": False,
                "cwd": str(project),
                "transcriptPath": str(transcript),
            }
        ) == {"decision": "stop"}
        with pytest.raises(queue.Empty):
            requests.get(timeout=0.3)

        # 3. Stop (subagent transcript without USER_INPUT) suppresses Pushover
        assert run_hook(
            {
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
                "cwd": str(project),
                "transcriptPath": str(subagent_transcript),
            }
        ) == {"decision": "stop"}
        with pytest.raises(queue.Empty):
            requests.get(timeout=0.3)

        # 4. Stop (USER_CANCELED) suppresses Pushover
        assert run_hook(
            {
                "hookEventName": "Stop",
                "terminationReason": "USER_CANCELED",
                "fullyIdle": True,
                "cwd": str(project),
                "transcriptPath": str(transcript),
            }
        ) == {"decision": "stop"}
        with pytest.raises(queue.Empty):
            requests.get(timeout=0.3)

        # 5. Stop (ERROR) still notifies even if fullyIdle=false
        assert run_hook(
            {
                "hookEventName": "Stop",
                "terminationReason": "ERROR",
                "fullyIdle": False,
                "error": "rate limit exceeded",
                "cwd": str(project),
                "transcriptPath": str(transcript),
            }
        ) == {"decision": "stop"}
        sent = requests.get(timeout=3)
        assert sent["message"].startswith("rate limit exceeded\n—")

        # 6. PreToolUse (ask_question) allows tool and notifies with questions
        assert run_hook(
            {
                "hookEventName": "PreToolUse",
                "cwd": str(project),
                "toolCall": {
                    "name": "ask_question",
                    "args": {
                        "questions": [
                            {"question": "Deploy to prod?"},
                            {"question": "Run migrations?"},
                        ]
                    },
                },
            }
        ) == {"decision": "allow"}
        sent = requests.get(timeout=3)
        assert sent["title"] == "demo-repo · Antigravity needs input"
        assert sent["message"].startswith("Deploy to prod?\nRun migrations?\n—")

        # 7. Claude Notification and generic Shell callers
        subprocess.run(
            [str(script), "Claude"],
            input=json.dumps(
                {
                    "cwd": str(project),
                    "hook_event_name": "Notification",
                    "message": "Allow `rm -rf`?",
                }
            ),
            env=env,
            text=True,
            check=True,
        )
        sent = requests.get(timeout=3)
        assert sent["title"] == "demo-repo · Claude needs input"
        assert sent["message"].startswith("Allow rm -rf?\n—")
        assert sent["sound"] == "classical"

        subprocess.run(
            [str(script), "Shell", "cargo build finished"],
            cwd=project,
            env=env,
            check=True,
        )
        sent = requests.get(timeout=3)
        assert sent["title"] == "demo-repo · Shell"
        assert sent["message"].startswith("cargo build finished\n—")
        assert "sound" not in sent

        # 8. Encrypted payload matches iv || aes-256-cbc(gzip(text)) || hmac-sha256
        subprocess.run(
            [str(enc_script), "Shell", "secret done"],
            cwd=project,
            env=env,
            check=True,
        )
        sent = requests.get(timeout=3)
        assert sent["encrypted"] == "1"
        raw = base64.b64decode(sent["message"])
        iv, ciphertext, mac = raw[:16], raw[16:-32], raw[-32:]
        assert (
            mac
            == hmac.new(
                bytes.fromhex(enc_key), iv + ciphertext, hashlib.sha256
            ).digest()
        )
        decrypted = subprocess.run(
            ["openssl", "enc", "-d", "-aes-256-cbc", "-K", enc_key, "-iv", iv.hex()],
            input=ciphertext,
            capture_output=True,
            check=True,
        ).stdout
        assert gzip.decompress(decrypted).decode().startswith("secret done\n—")
    finally:
        server.shutdown()
        server.server_close()
