from __future__ import annotations

from collections import deque

from PyQt6.QtCore import QObject, QProcess, pyqtSignal

from proton_tray.config_cli import parse_protonvpn_config


class ProtonConfigController(QObject):
    """Runs `protonvpn config list/set` commands serially via QProcess."""

    config_loaded = pyqtSignal(dict)
    status_changed = pyqtSignal(str)
    error_occurred = pyqtSignal(str)
    busy_changed = pyqtSignal(bool)
    connected_changed = pyqtSignal(bool)

    def __init__(self, proton_bin: str = "protonvpn", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.proton_bin = proton_bin
        self._queue: deque[tuple[str, list[str]]] = deque()
        self._proc: QProcess | None = None
        self._active_kind: str = ""
        self._active_args: list[str] = []
        self._is_connected: bool = False

    def is_busy(self) -> bool:
        return self._proc is not None

    def is_connected(self) -> bool:
        return self._is_connected

    def set_connected(self, connected: bool) -> None:
        connected = bool(connected)
        if connected == self._is_connected:
            return
        self._is_connected = connected
        self.connected_changed.emit(connected)

    def refresh(self) -> None:
        """Queue a `protonvpn config list` read."""
        self._enqueue("list", ["config", "list"])

    def apply_commands(self, commands: list[list[str]]) -> None:
        """Queue one or more `config set ...` arg lists, then refresh."""
        if not commands:
            return
        for args in commands:
            self._enqueue("set", args)
        self._enqueue("list", ["config", "list"])

    def _enqueue(self, kind: str, args: list[str]) -> None:
        self._queue.append((kind, args))
        if self._proc is None:
            self._run_next()

    def _run_next(self) -> None:
        if not self._queue:
            self.busy_changed.emit(False)
            self.status_changed.emit("Settings synced.")
            return

        self._active_kind, self._active_args = self._queue.popleft()
        self.busy_changed.emit(True)

        if self._active_kind == "list":
            self.status_changed.emit("Reading Proton VPN settings...")
        else:
            self.status_changed.emit(f"Running: protonvpn {' '.join(self._active_args)}")

        proc = QProcess(self)
        self._proc = proc
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_process_error)
        proc.start(self.proton_bin, self._active_args)

    def _on_process_error(self, _error: QProcess.ProcessError) -> None:
        proc = self._proc
        if proc is None:
            return
        detail = proc.errorString() or "Failed to launch protonvpn CLI."
        self.error_occurred.emit(detail)
        self._cleanup_and_continue()

    def _on_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        proc = self._proc
        if proc is None:
            return

        stdout = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace").strip()
        stderr = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace").strip()

        if exit_code != 0:
            msg = stderr or stdout or f"`protonvpn {' '.join(self._active_args)}` exited with code {exit_code}."
            self.error_occurred.emit(msg)
        elif self._active_kind == "list":
            parsed = parse_protonvpn_config(stdout)
            if parsed:
                self.config_loaded.emit(parsed)
            else:
                self.error_occurred.emit("Could not parse `protonvpn config list` output.")

        self._cleanup_and_continue()

    def _cleanup_and_continue(self) -> None:
        if self._proc is not None:
            self._proc.deleteLater()
            self._proc = None
        self._run_next()