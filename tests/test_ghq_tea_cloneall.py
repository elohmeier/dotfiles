import shutil
import subprocess

import pytest
from click.testing import CliRunner

from scripts import ghq_tea_cloneall


@pytest.mark.skipif(shutil.which("ghq") is None, reason="ghq is required")
def test_cloneall_clones_and_then_fetches_existing_checkout(tmp_path, monkeypatch):
    ssh_url = "ssh://git@forgejo.example:2222/org/project.git"
    clone_url = "https://forgejo.example/org/project.git"
    remote = tmp_path / "source.git"
    subprocess.run(
        ["git", "init", "--bare", str(remote)], capture_output=True, check=True
    )
    config = tmp_path / "gitconfig"
    config.write_text(
        "[ghq]\n"
        "    root = ~/repos\n"
        f'[url "{remote.as_uri()}"]\n'
        f"    insteadOf = {ssh_url}\n"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GHQ_ROOT", raising=False)
    monkeypatch.setattr(
        ghq_tea_cloneall,
        "_fetch_repositories",
        lambda _: [
            {
                "full_name": "org/project",
                "owner": {"login": "org"},
                "ssh_url": ssh_url,
                "clone_url": clone_url,
                "archived": False,
            },
            {
                "full_name": "org/old",
                "owner": {"login": "org"},
                "ssh_url": "ssh://git@forgejo.example:2222/org/old.git",
                "clone_url": "https://forgejo.example/org/old.git",
                "archived": True,
            },
        ],
    )
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(ghq_tea_cloneall.main, [])
    assert result.exit_code == 0, result.output
    assert "Failed" not in result.output
    checkout = tmp_path / "repos/forgejo.example/org/project"
    assert (checkout / ".git").is_dir()
    assert not (tmp_path / "repos/forgejo.example/org/old").exists()

    result = runner.invoke(ghq_tea_cloneall.main, ["--dry-run"])
    assert result.exit_code == 0, result.output
    assert "fetch" in result.output
    assert "ghq get" not in result.output

    result = runner.invoke(ghq_tea_cloneall.main, ["--include-archived", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "org/old.git" in result.output


def test_missing_ghq_fails_before_fetching(monkeypatch):
    monkeypatch.setattr(
        ghq_tea_cloneall.shutil,
        "which",
        lambda cmd: None if cmd == "ghq" else f"/usr/bin/{cmd}",
    )
    monkeypatch.setattr(
        ghq_tea_cloneall,
        "_fetch_repositories",
        lambda _: pytest.fail("should not fetch when ghq is missing"),
    )

    result = CliRunner().invoke(ghq_tea_cloneall.main, [])
    assert result.exit_code == 1
    assert "Missing required command: ghq" in result.output
    assert "Traceback" not in result.output


def test_missing_tea_fails_cleanly(monkeypatch):
    monkeypatch.setattr(
        ghq_tea_cloneall.shutil,
        "which",
        lambda cmd: None if cmd == "tea" else f"/usr/bin/{cmd}",
    )
    monkeypatch.setattr(ghq_tea_cloneall, "_ghq_roots", list)

    result = CliRunner().invoke(ghq_tea_cloneall.main, [])
    assert result.exit_code == 1
    assert "Missing required command: tea" in result.output
    assert "Traceback" not in result.output
