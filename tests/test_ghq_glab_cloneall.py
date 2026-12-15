import shutil
import subprocess

import pytest
from click.testing import CliRunner

from scripts import ghq_glab_cloneall


@pytest.mark.skipif(shutil.which("ghq") is None, reason="ghq is required")
def test_cloneall_finds_checkout_in_url_specific_root(tmp_path, monkeypatch):
    host = "gitlab.example:8443"
    url = f"https://{host}/group/subgroup/project.git"
    remote = tmp_path / "source.git"
    subprocess.run(
        ["git", "init", "--bare", str(remote)], capture_output=True, check=True
    )
    config = tmp_path / "gitconfig"
    config.write_text(
        "[ghq]\n"
        "    root = ~/repos\n"
        f'[ghq "https://{host}/"]\n'
        "    root = ~/Work\n"
        f'[url "{remote.as_uri()}"]\n'
        f"    insteadOf = {url}\n"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GHQ_ROOT", raising=False)
    monkeypatch.setattr(
        ghq_glab_cloneall,
        "_fetch_repositories",
        lambda _: [
            {"http_url_to_repo": url, "path_with_namespace": "group/subgroup/project"}
        ],
    )
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(ghq_glab_cloneall.main, ["--host", host])
    assert result.exit_code == 0, result.output
    assert "Failed" not in result.output
    checkout = tmp_path / "Work/gitlab.example/group/subgroup/project"
    assert (checkout / ".git").is_dir()

    result = runner.invoke(ghq_glab_cloneall.main, ["--host", host, "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "fetch" in result.output
    assert "ghq get" not in result.output


def test_missing_ghq_fails_before_fetching(monkeypatch):
    monkeypatch.setattr(
        ghq_glab_cloneall.shutil,
        "which",
        lambda cmd: None if cmd == "ghq" else f"/usr/bin/{cmd}",
    )
    monkeypatch.setattr(
        ghq_glab_cloneall,
        "_fetch_repositories",
        lambda _: pytest.fail("should not fetch when ghq is missing"),
    )

    result = CliRunner().invoke(ghq_glab_cloneall.main, ["--host", "gitlab.example"])
    assert result.exit_code == 1
    assert "Missing required command: ghq" in result.output
    assert "Traceback" not in result.output
