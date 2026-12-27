from __future__ import annotations

import fcntl
import os
from pathlib import Path

from PyQt6.QtCore import QCoreApplication
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
import pytest

from proton_tray.config_cli import (
    DEFAULT_CLI_CONFIG,
    parse_active_proton_connection,
    parse_protonvpn_config,
    validate_dns_list,
)
from proton_tray.single_instance import (
    acquire_single_instance,
    attach_peer_handler,
    instance_identifiers,
    release_single_instance,
)


@pytest.fixture(scope="module")
def qapp() -> QCoreApplication:
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    return app


def test_parse_protonvpn_config_and_defaults() -> None:
    sample = """
    Setting                  Value
    -----------------------  --------------------
    netshield                malware-ads-trackers
    kill-switch              off
    port-forwarding          off
    custom-dns               1.1.1.1,9.9.9.9
    ipv6                     on
    """
    parsed = parse_protonvpn_config(sample)
    assert parsed["netshield"] == "malware-ads-trackers"
    assert parsed["kill-switch"] == "off"
    assert parsed["custom-dns"] == "1.1.1.1,9.9.9.9"
    assert "vpn-accelerator" in DEFAULT_CLI_CONFIG


def test_parse_active_proton_connection_with_spaces() -> None:
    nmcli_out = "\n".join(
        [
            "pvpn-killswitch:dummy:pvpnksintrf0:activated",
            "TelstraAB7161:802-11-wireless:wlp0s20f3:activated",
            "ProtonVPN AU#258:wireguard:proton0:activated",
            "tailscale0:tun:tailscale0:activated",
        ]
    )
    assert parse_active_proton_connection(nmcli_out) == "ProtonVPN AU#258"


def test_validate_dns_list() -> None:
    ok, ips, err = validate_dns_list("1.1.1.1, 9.9.9.9")
    assert ok is True
    assert err == ""
    assert ips == ["1.1.1.1", "9.9.9.9"]

    bad_ok, _bad_ips, bad_err = validate_dns_list("not-an-ip")
    assert bad_ok is False
    assert "Invalid IP address" in bad_err


def test_single_instance_blocks_duplicate_and_recovers_stale_socket(
    qapp: QCoreApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    test_key = f"test-{os.getpid()}"
    socket_name, lock_path = instance_identifiers(instance_key=test_key)
    stale_socket = Path(f"/tmp/{socket_name}")

    QLocalServer.removeServer(socket_name)
    stale_socket.write_text("stale", encoding="utf-8")

    received: list[str] = []
    guard = acquire_single_instance(
        timeout_ms=200,
        instance_key=test_key,
        lock_timeout_s=1.0,
    )
    try:
        assert guard is not None
        assert lock_path.exists()
        assert not guard.lock_file.closed

        attach_peer_handler(guard, received.append)

        duplicate = acquire_single_instance(
            timeout_ms=200,
            instance_key=test_key,
            lock_timeout_s=1.0,
        )
        assert duplicate is None

        for _ in range(10):
            qapp.processEvents()
            if received:
                break

        assert received == ["raise"]
    finally:
        release_single_instance(guard)
        if guard is not None:
            assert guard.lock_file.closed
        QLocalServer.removeServer(socket_name)
        if stale_socket.exists():
            stale_socket.unlink()

    # Socket should no longer accept connections after teardown.
    assert not stale_socket.exists()
    probe = QLocalSocket()
    probe.connectToServer(socket_name)
    assert not probe.waitForConnected(100)

    # Exclusive lock should be immediately acquirable again.
    if lock_path.exists():
        with open(lock_path, "a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)