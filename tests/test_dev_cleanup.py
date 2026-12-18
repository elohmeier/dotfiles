import fcntl
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def tools(tmp_path):
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("Linux/macOS cache maintenance")
    home = tmp_path / "home"
    home.mkdir()
    binaries = tmp_path / "bin"
    binaries.mkdir()
    log = tmp_path / "commands"
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": str(binaries) + os.pathsep + os.environ["PATH"],
        "CLEANUP_LOG": str(log),
        "XDG_CACHE_HOME": str(home / ".cache"),
    }

    def stub(name, contents):
        script = binaries / name
        script.write_text("#!/bin/sh\n" + contents + "\n")
        script.chmod(0o755)

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="dev-cleanup-") as sock_dir:
        docker_host = "unix:///var/run/docker.sock"
        if sys.platform == "darwin":
            sock_path = Path(sock_dir) / "docker.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.bind(str(sock_path))
            docker_host = f"unix://{sock_path}"
        env["DOCKER_TEST_HOST"] = docker_host
        yield home, log, env, stub, docker_host


def render_cleanup(tools, tmp_path):
    home, _log, env, stub, docker_host = tools
    chezmoi = shutil.which("chezmoi")
    if not chezmoi:
        pytest.skip("chezmoi required")
    for name in ("cargo-sweep", "podman", "npm", "go", "limactl", "brew"):
        stub(name, f'printf \'{name} %s\\n\' "$*" >> "$CLEANUP_LOG"')
    pnpm_store = home / "pnpm-store/v11"
    stub(
        "pnpm",
        'if [ "${1:-}" = store ] && [ "${2:-}" = path ]; then '
        f"printf '%s\\n' '{pnpm_store}'; exit 0; fi\n"
        'printf \'pnpm %s\\n\' "$*" >> "$CLEANUP_LOG"',
    )
    stub(
        "uv",
        'if [ "${1:-}" = cache ] && [ "${2:-}" = dir ]; then '
        "printf '%s\\n' \"$XDG_CACHE_HOME/uv\"; exit 0; fi\n"
        'printf \'uv %s\\n\' "$*" >> "$CLEANUP_LOG"',
    )
    stub(
        "docker",
        'if [ "${1:-}" = context ] && [ "${2:-}" = inspect ]; then '
        "printf '%s\\n' \"$DOCKER_TEST_HOST\"; exit 0; fi\n"
        'printf \'docker %s\\n\' "$*" >> "$CLEANUP_LOG"',
    )
    project = home / "repos/host/owner/project"
    (project / "target/debug").mkdir(parents=True)
    (project / "Cargo.toml").write_text("")
    (project / "target/debug/.cargo-lock").touch()
    env.pop("CARGO_HOME", None)
    rustup_bin = home / ".cargo/bin"
    rustup_bin.mkdir(parents=True)
    rustup_cargo = rustup_bin / "rustup-cargo"
    rustup_cargo.write_text(
        '#!/bin/sh\nprintf \'{"target_directory":"%s/target"}\\n\' "$PWD"\n'
    )
    rustup_cargo.chmod(0o755)
    stub("cargo", 'test "$RUSTUP_AUTO_INSTALL" = 0 && exec rustup-cargo "$@"')
    (home / ".cache").mkdir()
    source = tmp_path / "source"
    source.mkdir()
    template = ROOT / "home/dot_local/bin/executable_dev-cleanup.tmpl"
    rendered = subprocess.run(
        [
            chezmoi,
            "--source",
            str(source),
            "--config",
            str(tmp_path / "chezmoi.toml"),
            "--skip-secrets",
            "execute-template",
        ],
        input=template.read_text(),
        text=True,
        env=env,
        check=True,
        capture_output=True,
    ).stdout
    script = tmp_path / "dev-cleanup"
    script.write_text(rendered)
    script.chmod(0o755)
    return script, project, docker_host


def test_cleanup_uses_local_stores_and_preserves_volumes(tools, tmp_path):
    _home, log, env, _stub, docker_host = tools
    script, _project, _docker_host = render_cleanup(tools, tmp_path)
    subprocess.run([str(script), "--dry-run"], env=env, check=True)
    assert "prune" not in log.read_text()
    log.unlink()
    subprocess.run([str(script)], env=env, check=True)
    commands = log.read_text().splitlines()
    prunes = [line for line in commands if "prune" in line]
    if sys.platform == "linux":
        assert len(prunes) == 4
        assert prunes[3].startswith("podman --remote=false system prune")
    else:
        assert len(prunes) == 3
    assert all(f"--host {docker_host}" in x for x in prunes[:3])
    assert "--max-used-space 20GB" in prunes[0]
    assert all("--filter until=168h" in x for x in prunes[1:])
    assert all("--volumes" not in x and "volume prune" not in x for x in prunes)
    assert any("sweep --maxsize 20GB" in x for x in commands)
    assert all(
        not line.startswith(("uv ", "npm ", "pnpm ", "go ", "limactl ", "brew "))
        for line in commands
    )


@pytest.mark.parametrize("npm_status", [0, 1])
def test_package_cache_cleanup_runs_independently(tools, tmp_path, npm_status):
    _home, log, env, stub, _docker_host = tools
    script, _project, _docker_host = render_cleanup(tools, tmp_path)
    stub("npm", f'printf \'npm %s\\n\' "$*" >> "$CLEANUP_LOG"\nexit {npm_status}')
    command = [str(script), "--package-caches"]
    subprocess.run([*command, "--dry-run"], env=env, check=True)
    assert not log.exists()
    result = subprocess.run(command, env=env, check=False)
    assert result.returncode == npm_status
    assert log.read_text().splitlines() == [
        "uv cache prune",
        "npm cache verify",
        "pnpm store prune",
        "go clean -cache",
        "go clean -modcache",
        "limactl prune --keep-referred",
        "brew cleanup --prune=30",
    ]


def test_package_cache_cleanup_removes_legacy_pnpm_stores(tools, tmp_path):
    home, _log, env, _stub, _docker_host = tools
    script, _project, _docker_host = render_cleanup(tools, tmp_path)
    for version in ("v3", "v10", "v11"):
        (home / "pnpm-store" / version).mkdir(parents=True)
    subprocess.run([str(script), "--package-caches", "--dry-run"], env=env, check=True)
    assert (home / "pnpm-store/v10").exists()
    subprocess.run([str(script), "--package-caches"], env=env, check=True)
    assert not (home / "pnpm-store/v3").exists()
    assert not (home / "pnpm-store/v10").exists()
    assert (home / "pnpm-store/v11").exists()


def test_package_cache_cleanup_skips_busy_uv_cache(tools, tmp_path):
    home, log, env, _stub, _docker_host = tools
    script, _project, _docker_host = render_cleanup(tools, tmp_path)
    uv_lock = home / ".cache/uv/.lock"
    uv_lock.parent.mkdir(parents=True)
    uv_lock.touch()
    with uv_lock.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        result = subprocess.run(
            [str(script), "--package-caches"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    assert f"Skipping uv cache prune because the cache lock is busy ({uv_lock})" in (
        result.stderr
    )
    assert log.read_text().splitlines() == [
        "npm cache verify",
        "pnpm store prune",
        "go clean -cache",
        "go clean -modcache",
        "limactl prune --keep-referred",
        "brew cleanup --prune=30",
    ]


def test_cleanup_prunes_cargo_new_layout_and_nested_projects(tools, tmp_path):
    home, log, env, _stub, _docker_host = tools
    script, project, _docker_host = render_cleanup(tools, tmp_path)
    # Workspace member under project should not trigger a duplicate sweep.
    member = project / "member"
    member.mkdir()
    (member / "Cargo.toml").write_text("")
    # Standalone nested crate (e.g. repo/engine/Cargo.toml) should be swept.
    nested = home / "repos/host/owner/polyglot/engine"
    (nested / "target/debug").mkdir(parents=True)
    (nested / "Cargo.toml").write_text("")

    now = time.time()
    old_31d = now - 31 * 86400
    old_8d = now - 8 * 86400
    old_2d = now - 2 * 86400

    build = project / "target/debug/build/sp-api"
    for name, mtime in (("old31", old_31d), ("old2", old_2d), ("fresh", now)):
        fp = build / name / "fingerprint"
        fp.mkdir(parents=True)
        os.utime(fp, (mtime, mtime))

    inc = project / "target/debug/incremental"
    for name, mtime in (("inc8", old_8d), ("inc2", old_2d), ("incfresh", now)):
        entry = inc / name
        entry.mkdir(parents=True)
        os.utime(entry, (mtime, mtime))

    subprocess.run([str(script), "--dry-run"], env=env, check=True)
    assert (build / "old31").exists()
    assert (inc / "inc8").exists()

    subprocess.run([str(script)], env=env, check=True)
    sweeps = [line for line in log.read_text().splitlines() if "cargo-sweep" in line]
    assert sweeps == [
        f"cargo-sweep sweep --maxsize 20GB {project}",
        f"cargo-sweep sweep --maxsize 20GB {nested}",
    ]
    assert not (build / "old31").exists()
    assert (build / "old2").exists()
    assert (build / "fresh").exists()
    assert not (inc / "inc8").exists()
    assert (inc / "inc2").exists()
    assert (inc / "incfresh").exists()

    # Over budget: prune build units and incremental sessions older than 1 day.
    (build / "old2" / "out").mkdir()
    (build / "old2" / "out" / "blob").write_bytes(b"x" * 4096)
    subprocess.run(
        [str(script)], env={**env, "DEV_CLEANUP_CARGO_MAX_KB": "1"}, check=True
    )
    assert not (build / "old2").exists()
    assert (build / "fresh").exists()
    assert not (inc / "inc2").exists()
    assert (inc / "incfresh").exists()


def test_cleanup_prunes_stale_macos_cache_targets(tools, tmp_path):
    if sys.platform != "darwin":
        pytest.skip("macOS stale cache target cleanup")
    home, _log, env, _stub, _docker_host = tools
    script, _project, _docker_host = render_cleanup(tools, tmp_path)
    old = time.time() - 31 * 86400
    stale_dirs = [
        home / ".cache/old-target",
        home / ".cache/proj/engine-target",
        home / "Library/Developer/Xcode/DerivedData/OldApp",
    ]
    for path in stale_dirs:
        path.mkdir(parents=True)
        marker = path / "artifact"
        marker.write_text("stale")
        os.utime(marker, (old, old))
        os.utime(path, (old, old))
    fresh = home / ".cache/fresh-target"
    fresh.mkdir(parents=True)
    (fresh / "artifact").write_text("active")

    subprocess.run([str(script), "--dry-run"], env=env, check=True)
    assert all(path.exists() for path in stale_dirs)
    subprocess.run([str(script)], env=env, check=True)
    assert all(not path.exists() for path in stale_dirs)
    assert fresh.exists()


def test_cleanup_skips_a_busy_cargo_target(tools, tmp_path):
    _home, log, env, _stub, docker_host = tools
    script, project, _docker_host = render_cleanup(tools, tmp_path)
    with (project / "target/debug/.cargo-lock").open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run(
            [str(script)], env=env, check=True, capture_output=True, text=True
        )
    assert f"Skipping Cargo sweep for {project} because the build lock is busy" in (
        result.stderr
    )
    commands = log.read_text()
    assert "cargo-sweep" not in commands
    assert f"docker --host {docker_host} builder prune" in commands


def test_cleanup_logs_cargo_metadata_failures(tools, tmp_path):
    _home, log, env, stub, docker_host = tools
    script, project, _docker_host = render_cleanup(tools, tmp_path)
    stub("cargo", "exit 1")
    result = subprocess.run(
        [str(script)], env=env, check=True, capture_output=True, text=True
    )
    assert f"Skipping Cargo sweep for {project} because Cargo metadata failed" in (
        result.stderr
    )
    commands = log.read_text()
    assert "cargo-sweep" not in commands
    assert f"docker --host {docker_host} builder prune" in commands


def test_cleanup_skips_remote_docker_context_on_macos(tools, tmp_path):
    if sys.platform != "darwin":
        pytest.skip("macOS Docker context detection")
    _home, log, env, _stub, _docker_host = tools
    script, _project, _docker_host = render_cleanup(tools, tmp_path)
    subprocess.run(
        [str(script)],
        env={**env, "DOCKER_TEST_HOST": "ssh://remote-docker"},
        check=True,
    )
    assert "docker " not in log.read_text()


def migration_tools(tools):
    if sys.platform != "linux":
        pytest.skip("Linux Btrfs cache migration")
    home, log, env, stub, _docker_host = tools
    stub(
        "getent", f"printf 'test:x:{os.getuid()}:{os.getgid()}::%s:/bin/sh\\n' '{home}'"
    )
    stub("findmnt", "echo btrfs")
    stub("systemctl", 'test "${USER_MANAGER_ACTIVE:-0}" = 1')
    stub(
        "btrfs", 'mkdir "$3"; touch "$3/.test-subvolume"; echo create >> "$CLEANUP_LOG"'
    )
    stat = shutil.which("stat")
    cp = shutil.which("cp")
    assert stat and cp
    stub(
        "stat",
        'if [ "$2" = %i ] && [ -f "$3/.test-subvolume" ]; then echo 256; '
        f'else exec "{stat}" "$@"; fi',
    )
    stub("cp", f'test "$2" = --reflink=auto || exit 1; exec "{cp}" "$@"')
    return home, log, env


def test_cache_migration_preserves_contents_and_is_idempotent(tools):
    home, log, env = migration_tools(tools)
    cache = home / ".cache"
    cache.mkdir(mode=0o700)
    (cache / "data").write_text("keep this")
    (home / "source").write_text("source survives")
    (cache / "link").symlink_to(home / "source")
    os.link(cache / "data", cache / "hardlink")
    command = [
        "bash",
        str(ROOT / "scripts/btrfs-cache-subvolumes.sh"),
        str(os.getuid()),
    ]
    subprocess.run(command, env=env, check=True)
    assert (cache / "data").read_text() == "keep this"
    assert (cache / "link").is_symlink()
    assert (home / "source").read_text() == "source survives"
    assert (cache / "data").stat().st_ino == (cache / "hardlink").stat().st_ino
    assert cache.stat().st_mode & 0o777 == 0o700
    assert not (home / ".cache.chezmoi-subvolume").exists()
    creates = log.read_text()
    subprocess.run(command, env=env, check=True)
    assert log.read_text() == creates


def test_cache_migration_refuses_a_running_user_manager(tools):
    home, log, env = migration_tools(tools)
    cache = home / ".cache"
    cache.mkdir()
    (cache / "data").write_text("untouched")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/btrfs-cache-subvolumes.sh"), str(os.getuid())],
        check=False,
        env={**env, "USER_MANAGER_ACTIVE": "1"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "before user@" in result.stderr
    assert (cache / "data").read_text() == "untouched"
    assert not log.exists()


def test_failed_cache_copy_keeps_original_and_refuses_retry(tools):
    home, log, env = migration_tools(tools)
    cache = home / ".cache"
    cache.mkdir()
    (cache / "data").write_text("original")
    stub = tools[3]
    stub("cp", "exit 1")
    command = [
        "bash",
        str(ROOT / "scripts/btrfs-cache-subvolumes.sh"),
        str(os.getuid()),
    ]
    assert subprocess.run(command, env=env, check=False).returncode == 1
    assert (cache / "data").read_text() == "original"
    created = log.read_text()
    result = subprocess.run(
        command, env=env, check=False, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "needs inspection" in result.stderr
    assert log.read_text() == created


def test_cache_migration_leaves_symlinked_external_storage_alone(tools, tmp_path):
    home, _log, env = migration_tools(tools)
    external = tmp_path / "external"
    (external / "registry").mkdir(parents=True)
    (external / "registry/data").write_text("external data")
    (home / ".cargo").symlink_to(external, target_is_directory=True)
    subprocess.run(
        ["bash", str(ROOT / "scripts/btrfs-cache-subvolumes.sh"), str(os.getuid())],
        env=env,
        check=True,
    )
    assert (external / "registry/data").read_text() == "external data"
    assert not (external / "registry/.test-subvolume").exists()
    assert not (external / "git").exists()
