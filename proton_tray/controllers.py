from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QProcess, pyqtSignal

from proton_tray.config_cli import DEFAULT_CLI_CONFIG, parse_protonvpn_config
from proton_tray.connections_store import (
    connections_config_path,
    load_connections,
    save_connections,
)

logger = logging.getLogger(__name__)


class ProtonConfigController(QObject):
    """Manages ProtonVPN CLI settings, connection state, and XDG profile storage."""

    error_occurred = pyqtSignal(str)
    connections_changed = pyqtSignal(dict)
    config_loaded = pyqtSignal(dict)
    status_changed = pyqtSignal(str)
    busy_changed = pyqtSignal(bool)
    connected_changed = pyqtSignal(bool)

    def __init__(
        self,
        proton_bin: str = "protonvpn",
        connections_path: Path | None = None,
        seed_path: Path | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.proton_bin = proton_bin
        self.connections_path = connections_path or connections_config_path()
        self.seed_path = seed_path
        self._connected = False
        self._busy = False
        self._proc: QProcess | None = None
        self._pending_commands: list[list[str]] = []
        self._connections: dict[str, Any] = {"profiles": []}
        self.reload_connections()

    def is_connected(self) -> bool:
        return self._connected

    def is_busy(self) -> bool:
        return self._busy

    def set_connected(self, connected: bool) -> None:
        if self._connected != connected:
            self._connected = connected
            self.connected_changed.emit(self._connected)

    def _set_busy(self, busy: bool) -> None:
        if self._busy != busy:
            self._busy = busy
            self.busy_changed.emit(self._busy)

    def connections_data(self) -> dict[str, Any]:
        return self._connections

    def reload_connections(self) -> dict[str, Any]:
        try:
            data = load_connections(seed_path=self.seed_path)
        except (OSError, json.JSONDecodeError) as exc:
            msg = f"Failed to load {self.connections_path}: {exc}"
            logger.warning(msg)
            self.error_occurred.emit(msg)
            return self._connections

        if not isinstance(data, dict):
            data = {"profiles": []}
        data.setdefault("profiles", [])
        self._connections = data
        self.connections_changed.emit(self._connections)
        return self._connections

    def refresh(self) -> None:
        self.reload_connections()
        if self._proc is not None:
            return
        self._pending_commands = []
        self._set_busy(True)
        self.status_changed.emit("Loading ProtonVPN config...")
        proc = QProcess(self)
        self._proc = proc
        proc.finished.connect(self._on_show_finished)
        proc.errorOccurred.connect(self._on_proc_error)
        proc.start(self.proton_bin, ["config", "show"])

    def apply_commands(self, commands: list[list[str]]) -> None:
        if self._proc is not None or not commands:
            return
        self._pending_commands = [list(cmd) for cmd in commands]
        self._set_busy(True)
        self._run_next_command()

    def _run_next_command(self) -> None:
        if not self._pending_commands:
            self._set_busy(False)
            self.status_changed.emit("Settings applied.")
            self.refresh()
            return

        args = self._pending_commands.pop(0)
        self.status_changed.emit(f"Running: protonvpn {' '.join(args)}")
        proc = QProcess(self)
        self._proc = proc
        proc.finished.connect(self._on_apply_finished)
        proc.errorOccurred.connect(self._on_proc_error)
        proc.start(self.proton_bin, args)

    def _on_apply_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        stderr = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace").strip()
        stdout = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace").strip()
        proc.deleteLater()

        if exit_code != 0:
            msg = stderr or stdout or f"protonvpn exited with code {exit_code}."
            self._pending_commands.clear()
            self._set_busy(False)
            self.error_occurred.emit(msg)
            return

        self._run_next_command()

    def _on_show_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        out = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        err = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace").strip()
        proc.deleteLater()
        self._set_busy(False)

        if exit_code != 0:
            msg = err or f"protonvpn config show exited with code {exit_code}."
            self.error_occurred.emit(msg)
            self.config_loaded.emit(dict(DEFAULT_CLI_CONFIG))
            return

        cfg = parse_protonvpn_config(out)
        self.status_changed.emit("Ready.")
        self.config_loaded.emit(cfg)

    def _on_proc_error(self, _error: QProcess.ProcessError) -> None:
        proc = self._proc
        self._proc = None
        detail = "Failed to run protonvpn CLI."
        if proc is not None:
            detail = proc.errorString() or detail
            proc.deleteLater()
        self._pending_commands.clear()
        self._set_busy(False)
        self.error_occurred.emit(detail)

    def save_connections_data(self, data: dict[str, Any]) -> bool:
        normalized = dict(data)
        normalized.setdefault("profiles", [])
        try:
            save_connections(normalized)
        except (OSError, TypeError, ValueError) as exc:
            msg = f"Failed to save {self.connections_path}: {exc}"
            logger.warning(msg)
            self.error_occurred.emit(msg)
            return False

        self._connections = normalized
        self.connections_changed.emit(self._connections)
        return True

    def upsert_profile(self, profile: dict[str, Any]) -> bool:
        profiles = [
            p for p in self._connections.get("profiles", [])
            if p.get("name") != profile.get("name")
        ]
        profiles.append(profile)
        next_data = {**self._connections, "profiles": profiles}
        return self.save_connections_data(next_data)