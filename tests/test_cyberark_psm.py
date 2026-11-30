import os

import pytest
from click.testing import CliRunner

from scripts import cyberark_psm


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (0, "", b""),
        (0, "complete", b"complete"),
        (23, "partial", b"existing"),
    ],
)
def test_single_file_download(status, payload, expected, tmp_path, monkeypatch):
    client = tmp_path / "scp"
    client.write_text(
        "#!/bin/sh\nfor destination do :; done\n"
        'printf "%s" "$SCP_TEST_PAYLOAD" > "$destination"\n'
        'exit "$SCP_TEST_STATUS"\n'
    )
    client.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SCP_TEST_PAYLOAD", payload)
    monkeypatch.setenv("SCP_TEST_STATUS", str(status))
    monkeypatch.setattr(
        cyberark_psm,
        "_load_settings",
        lambda: cyberark_psm.Settings(transfer_hosts=("demo",)),
    )
    destination = tmp_path / "destination"
    destination.write_bytes(b"existing")
    destination.chmod(0o600)
    result = CliRunner().invoke(
        cyberark_psm.cli, ["cp", "demo:/tmp/payload", str(destination)]
    )

    assert result.exit_code == status
    assert destination.read_bytes() == expected
    assert destination.stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob(".cyberark-download-*"))
    message = (
        f"({len(expected)} bytes)."
        if status == 0
        else f"scp failed with exit status {status}."
    )
    assert message in result.stderr
