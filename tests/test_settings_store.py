from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from PyQt6.QtWidgets import QApplication
import pytest

from proton_tray.connections_store import (
    connections_config_path,
    load_connections,
    save_connections,
)
from proton_tray.settings_store import (
    DEFAULT_POLL_INTERVAL_MS,
    MAX_POLL_INTERVAL_MS,
    MIN_POLL_INTERVAL_MS,
    TraySettings,
    load_settings,
    save_settings,
    settings_config_path,
)
from proton_tray.tray import ProtonTrayApp


def test_settings_config_path_uses_xdg_or_home_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert settings_config_path() == tmp_path / "proton-tray" / "settings.json"

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert settings_config_path() == Path.home() / ".config" / "proton-tray" / "settings.json"


def test_load_settings_returns_defaults_when_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    loaded = load_settings()
    assert loaded == TraySettings(
        version=1,
        last_connected_label=None,
        poll_interval_ms=DEFAULT_POLL_INTERVAL_MS,
        notifications_enabled=True,
        disconnect_on_quit=False,
    )


@pytest.mark.parametrize(
    "raw_content",
    [
        "{not valid json",
        "",
        "[1, 2, 3]",
        '"a string"',
        "null",
        "42",
    ],
)
def test_load_settings_recovers_from_corrupt_or_non_dict_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_content: str,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_path = settings_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(raw_content, encoding="utf-8")

    assert load_settings() == TraySettings()


def test_load_settings_recovers_from_invalid_utf8(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_path = settings_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_bytes(b"\xff\xfe\xfd")

    assert load_settings() == TraySettings()


def test_poll_interval_clamping_and_field_normalization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    assert TraySettings(poll_interval_ms=0).poll_interval_ms == MIN_POLL_INTERVAL_MS
    assert TraySettings(poll_interval_ms=999).poll_interval_ms == MIN_POLL_INTERVAL_MS
    assert TraySettings(poll_interval_ms=MIN_POLL_INTERVAL_MS).poll_interval_ms == MIN_POLL_INTERVAL_MS
    assert TraySettings(poll_interval_ms=MAX_POLL_INTERVAL_MS).poll_interval_ms == MAX_POLL_INTERVAL_MS
    assert TraySettings(poll_interval_ms=120_000).poll_interval_ms == MAX_POLL_INTERVAL_MS
    assert TraySettings(poll_interval_ms=True).poll_interval_ms == DEFAULT_POLL_INTERVAL_MS  # type: ignore[arg-type]
    assert TraySettings(last_connected_label="   ").last_connected_label is None
    assert TraySettings(last_connected_label=" Sydney (AU) ").last_connected_label == "Sydney (AU)"

    cfg_path = settings_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)

    # Below minimum & invalid notifications type & blank label
    cfg_path.write_text(
        json.dumps(
            {
                "version": 99,
                "last_connected_label": "   ",
                "poll_interval_ms": 250,
                "notifications_enabled": "yes",
            }
        ),
        encoding="utf-8",
    )
    assert load_settings() == TraySettings(
        version=1,
        last_connected_label=None,
        poll_interval_ms=MIN_POLL_INTERVAL_MS,
        notifications_enabled=True,
    )

    # Above maximum
    cfg_path.write_text(
        json.dumps({"poll_interval_ms": 999_999, "notifications_enabled": False}),
        encoding="utf-8",
    )
    assert load_settings() == TraySettings(
        version=1,
        last_connected_label=None,
        poll_interval_ms=MAX_POLL_INTERVAL_MS,
        notifications_enabled=False,
    )

    # Non-numeric and boolean poll_interval_ms fall back to default
    for invalid_interval in ("fast", True, None):
        cfg_path.write_text(
            json.dumps({"poll_interval_ms": invalid_interval}),
            encoding="utf-8",
        )
        assert load_settings().poll_interval_ms == DEFAULT_POLL_INTERVAL_MS


def test_atomic_save_and_load_roundtrip_and_failure_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_path = settings_config_path()

    original = TraySettings(
        last_connected_label="Sydney (AU)",
        poll_interval_ms=15_000,
        notifications_enabled=False,
        disconnect_on_quit=True,
    )
    saved_path = save_settings(original)
    assert saved_path == cfg_path
    assert cfg_path.is_file()
    assert load_settings() == original

    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert raw == {
        "version": 1,
        "last_connected_label": "Sydney (AU)",
        "poll_interval_ms": 15_000,
        "notifications_enabled": False,
        "disconnect_on_quit": True,
    }
    assert list(cfg_path.parent.glob(".settings-*.tmp")) == []

    # Simulate failure during atomic replace; original file stays intact and temp file is cleaned up
    def _boom(_src: Path, _dst: Path) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", _boom)
    with pytest.raises(OSError, match="simulated replace failure"):
        save_settings(TraySettings(last_connected_label="Tokyo (JP)", poll_interval_ms=2000))

    assert load_settings() == original
    assert list(cfg_path.parent.glob(".settings-*.tmp")) == []


def test_save_settings_replaces_symlink_and_is_isolated_from_connections_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xdg_dir = tmp_path / "xdg"
    repo_connections = tmp_path / "repo" / "proton_tray" / "data" / "connections.json"
    repo_connections.parent.mkdir(parents=True, exist_ok=True)
    initial_connections = {
        "connections": [
            {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
        ]
    }
    repo_connections.write_text(json.dumps(initial_connections), encoding="utf-8")

    external_settings_target = tmp_path / "repo" / "do-not-touch-settings.json"
    external_settings_target.write_text('{"poll_interval_ms": 3000}\n', encoding="utf-8")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    conn_cfg = connections_config_path()
    conn_cfg.parent.mkdir(parents=True, exist_ok=True)
    conn_cfg.symlink_to(repo_connections)

    settings_cfg = settings_config_path()
    settings_cfg.symlink_to(external_settings_target)

    saved = save_settings(
        TraySettings(
            last_connected_label="Sydney (AU)",
            poll_interval_ms=12_000,
            notifications_enabled=False,
        )
    )

    # settings.json must become a regular machine-local file, leaving external target untouched
    assert saved == settings_cfg
    assert not settings_cfg.is_symlink()
    assert settings_cfg.is_file()
    assert json.loads(external_settings_target.read_text(encoding="utf-8")) == {
        "poll_interval_ms": 3000
    }
    assert load_settings() == TraySettings(
        last_connected_label="Sydney (AU)",
        poll_interval_ms=12_000,
        notifications_enabled=False,
    )

    # connections.json symlink and its repo target remain completely intact and isolated
    assert conn_cfg.is_symlink()
    assert conn_cfg.resolve() == repo_connections.resolve()
    assert json.loads(repo_connections.read_text(encoding="utf-8")) == initial_connections

    # Updating connections still writes through its symlink without affecting settings.json
    updated_connections = {
        "connections": [
            {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
            {"label": "Tokyo (JP)", "args": ["connect", "--city", "Tokyo"]},
        ]
    }
    save_connections(updated_connections)
    assert conn_cfg.is_symlink()
    assert load_connections() == updated_connections
    assert not settings_cfg.is_symlink()
    assert load_settings().poll_interval_ms == 12_000


def test_tray_uses_settings_poll_interval_unless_explicitly_overridden(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_settings(TraySettings(poll_interval_ms=12_500))

    tray_default = ProtonTrayApp(app=qapp, proton_bin="true")
    tray_override = ProtonTrayApp(app=qapp, proton_bin="true", poll_interval_ms=45_000)
    try:
        assert tray_default._poll_timer.interval() == 12_500
        assert tray_override._poll_timer.interval() == 45_000
    finally:
        tray_default.close()
        tray_override.close()


def test_tray_persists_last_connected_label_and_exposes_reconnect_last(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_connections(
        {
            "connections": [
                {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
                {"label": "Tokyo (JP)", "args": ["connect", "--city", "Tokyo"]},
            ]
        }
    )

    tray_app = ProtonTrayApp(app=qapp, proton_bin="true", poll_interval_ms=60_000)
    try:
        assert not tray_app.reconnect_last_action.isVisible()
        assert not tray_app.reconnect_last_action.isEnabled()

        # Connect to Sydney (AU) via Connect submenu
        sydney_action = next(
            a for a in tray_app._connect_menu.actions() if a.text() == "Sydney (AU)"
        )
        sydney_action.trigger()

        if tray_app._cmd_proc is not None:
            tray_app._cmd_proc.waitForFinished(2000)
            qapp.processEvents()

        assert tray_app.tray_settings.last_connected_label == "Sydney (AU)"
        assert load_settings().last_connected_label == "Sydney (AU)"
        assert tray_app.reconnect_last_action.isVisible()
        assert tray_app.reconnect_last_action.text() == "Reconnect Last (Sydney (AU))"
    finally:
        tray_app.close()

    # On restart, Reconnect Last appears automatically and reconnects the matching preset
    tray_restarted = ProtonTrayApp(app=qapp, proton_bin="true", poll_interval_ms=60_000)
    try:
        assert tray_restarted.reconnect_last_action.isVisible()
        assert tray_restarted.reconnect_last_action.isEnabled()
        assert tray_restarted.reconnect_last_action.text() == "Reconnect Last (Sydney (AU))"

        captured: list[tuple[list[str], str | None]] = []
        monkeypatch.setattr(
            tray_restarted,
            "_run_vpn_command",
            lambda args, preset_label=None: captured.append((list(args), preset_label)),
        )
        tray_restarted.reconnect_last_action.trigger()
        assert captured == [(["connect", "--city", "Sydney"], "Sydney (AU)")]

        # Removing the matching preset hides Reconnect Last
        assert tray_restarted.config_controller.remove_profile("Sydney (AU)") is True
        assert not tray_restarted.reconnect_last_action.isVisible()
        assert not tray_restarted.reconnect_last_action.isEnabled()
    finally:
        tray_restarted.close()


def test_tray_notifications_guarded_by_settings(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_settings(TraySettings(notifications_enabled=False))

    tray_app = ProtonTrayApp(app=qapp, proton_bin="true", poll_interval_ms=60_000)
    try:
        shown: list[tuple[str, str]] = []
        monkeypatch.setattr(
            tray_app.tray,
            "showMessage",
            lambda title, msg, *_args: shown.append((title, msg)),
        )

        tray_app.present_primary_ui()
        tray_app._on_config_error("some error")
        assert shown == []

        tray_app.apply_tray_settings(TraySettings(notifications_enabled=True))
        tray_app.present_primary_ui()
        tray_app._on_config_error("some error")
        assert len(shown) == 2
        assert shown[1][1] == "some error"
    finally:
        tray_app.close()


def test_settings_dialog_updates_tray_preferences_and_live_timer(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_connections(
        {
            "connections": [
                {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
            ]
        }
    )
    save_settings(
        TraySettings(
            last_connected_label="Sydney (AU)",
            poll_interval_ms=5000,
            notifications_enabled=True,
        )
    )

    tray_app = ProtonTrayApp(app=qapp, proton_bin="true")
    try:
        tray_app.open_settings()
        dialog = tray_app.settings_dialog
        assert dialog is not None
        if tray_app.config_controller._proc is not None:
            tray_app.config_controller._proc.waitForFinished(2000)
            qapp.processEvents()

        assert dialog.apply_btn.isEnabled()
        assert dialog.poll_interval_spin.minimum() == MIN_POLL_INTERVAL_MS
        assert dialog.poll_interval_spin.maximum() == MAX_POLL_INTERVAL_MS
        assert dialog.poll_interval_spin.value() == 5000
        assert dialog.notifications_cb.isChecked() is True
        assert dialog.disconnect_on_quit_cb.isChecked() is False

        dialog.poll_interval_spin.setValue(9000)
        dialog.notifications_cb.setChecked(False)
        dialog.disconnect_on_quit_cb.setChecked(True)
        dialog.apply_btn.click()

        assert tray_app.tray_settings == TraySettings(
            last_connected_label="Sydney (AU)",
            poll_interval_ms=9000,
            notifications_enabled=False,
            disconnect_on_quit=True,
        )
        assert tray_app._poll_timer.interval() == 9000
        assert load_settings() == tray_app.tray_settings
        assert dialog.status_label.text() == "Saved tray preferences."

        # Connecting via Connect Selected in SettingsDialog preserves disconnect_on_quit
        tray_app.config_controller.upsert_profile(
            {"label": "Tokyo (JP)", "args": ["connect", "--city", "Tokyo"]}
        )
        dialog.profiles_list.setCurrentRow(1)
        dialog.connect_selected_btn.click()
        if tray_app._cmd_proc is not None:
            tray_app._cmd_proc.waitForFinished(2000)
            qapp.processEvents()

        assert tray_app.tray_settings.last_connected_label == "Tokyo (JP)"
        assert tray_app.tray_settings.disconnect_on_quit is True
        assert load_settings().last_connected_label == "Tokyo (JP)"
        assert load_settings().disconnect_on_quit is True
        assert tray_app.reconnect_last_action.isVisible()
        assert tray_app.reconnect_last_action.text() == "Reconnect Last (Tokyo (JP))"
    finally:
        tray_app.close()


def test_disconnect_on_quit_normalization_on_load_and_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_path = settings_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)

    # Non-bool JSON values safely default to False
    for invalid_value in ("true", 1, None, []):
        cfg_path.write_text(
            json.dumps({"disconnect_on_quit": invalid_value}),
            encoding="utf-8",
        )
        assert load_settings().disconnect_on_quit is False

    # Valid boolean True persists and reloads cleanly
    save_settings(TraySettings(last_connected_label="Sydney (AU)", disconnect_on_quit=True))
    loaded = load_settings()
    assert loaded.disconnect_on_quit is True
    assert loaded.last_connected_label == "Sydney (AU)"


def test_disconnect_on_quit_runs_once_when_active_and_preserves_last_connected_label(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_settings(
        TraySettings(
            last_connected_label="Sydney (AU)",
            poll_interval_ms=60_000,
            disconnect_on_quit=True,
        )
    )

    calls: list[tuple[list[str], float | None]] = []

    def _fake_run(
        cmd: list[str],
        *,
        capture_output: bool = False,
        text: bool = False,
        timeout: float | None = None,
        check: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        calls.append((list(cmd), timeout))
        return subprocess.CompletedProcess(cmd, 0, stdout="Disconnected", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    tray_app = ProtonTrayApp(
        app=qapp,
        proton_bin="protonvpn",
        poll_interval_ms=60_000,
        disconnect_timeout_s=2.5,
    )
    tray_app._active_connection = "ProtonVPN AU#258"
    tray_app.config_controller.set_connected(True)

    # Calling close() multiple times (and emitting aboutToQuit) runs disconnect only once
    tray_app.close()
    tray_app.close()
    tray_app._disconnect_on_quit()

    assert calls == [(["protonvpn", "disconnect"], 2.5)]
    assert tray_app._active_connection is None
    assert tray_app.config_controller.is_connected() is False
    assert tray_app.tray_settings.last_connected_label == "Sydney (AU)"
    assert load_settings().last_connected_label == "Sydney (AU)"


@pytest.mark.parametrize(
    ("disconnect_on_quit", "active_connection"),
    [
        (False, "ProtonVPN AU#258"),
        (True, None),
        (False, None),
    ],
)
def test_disconnect_on_quit_noop_when_disabled_or_disconnected(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    disconnect_on_quit: bool,
    active_connection: str | None,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_settings(
        TraySettings(
            last_connected_label="Sydney (AU)",
            poll_interval_ms=60_000,
            disconnect_on_quit=disconnect_on_quit,
        )
    )

    calls: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    tray_app = ProtonTrayApp(app=qapp, proton_bin="protonvpn", poll_interval_ms=60_000)
    tray_app._active_connection = active_connection
    tray_app.config_controller.set_connected(bool(active_connection))

    tray_app.close()

    assert calls == []
    assert load_settings().last_connected_label == "Sydney (AU)"


def test_disconnect_on_quit_handles_timeout_and_teardown_errors_cleanly(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_settings(
        TraySettings(
            last_connected_label="Melbourne (AU)",
            poll_interval_ms=60_000,
            disconnect_on_quit=True,
        )
    )

    def _timeout_run(
        cmd: list[str],
        *,
        timeout: float | None = None,
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout or 0.1)

    monkeypatch.setattr(subprocess, "run", _timeout_run)

    tray_app = ProtonTrayApp(
        app=qapp,
        proton_bin="protonvpn",
        poll_interval_ms=60_000,
        disconnect_timeout_s=0.1,
    )
    tray_app._active_connection = "ProtonVPN AU#301"
    tray_app.config_controller.set_connected(True)
    monkeypatch.setattr(
        tray_app.tray,
        "hide",
        lambda: (_ for _ in ()).throw(RuntimeError("wrapped C/C++ object deleted")),
    )

    # Should not hang or raise on timeout or deleted Qt teardown object
    tray_app.close()
    assert tray_app._closing is True
    assert tray_app._disconnect_on_quit_attempted is True
    assert load_settings().last_connected_label == "Melbourne (AU)"

