from __future__ import annotations

from contextlib import ExitStack
from typing import TYPE_CHECKING

from PyQt6.QtCore import QProcess, QTimer
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from proton_tray.config_cli import parse_active_proton_connection
from proton_tray.connections_store import entry_label, extract_entries
from proton_tray.controllers import ProtonConfigController, profile_to_cli_args
from proton_tray.dialogs import SettingsDialog
from proton_tray.icons import load_tray_icon

if TYPE_CHECKING:
    from proton_tray.single_instance import SingleInstanceGuard

APP_NAME = "Proton Tray"
_CONNECT_MENU_MIN_WIDTH = 200


class ProtonTrayApp:
    """System tray controller for ProtonVPN CLI status, actions, and settings."""

    def __init__(
        self,
        app: QApplication,
        instance_guard: SingleInstanceGuard | None = None,
        proton_bin: str = "protonvpn",
        poll_interval_ms: int = 5000,
    ) -> None:
        self.app = app
        self.instance_guard = instance_guard
        self.proton_bin = proton_bin

        self._resource_stack = ExitStack()
        self.config_controller = ProtonConfigController(proton_bin=proton_bin, parent=self.app)
        self.settings_dialog: SettingsDialog | None = None

        self._active_connection: str | None = None
        self._busy: bool = False
        self._closing: bool = False
        self._poll_proc: QProcess | None = None
        self._cmd_proc: QProcess | None = None

        self.tray = QSystemTrayIcon(self.app)
        icon = load_tray_icon(stack=self._resource_stack)
        if not icon.isNull():
            self.tray.setIcon(icon)
        self.tray.setToolTip(f"{APP_NAME} - Checking status...")

        self._menu = QMenu()
        self.status_action = QAction("Status: Checking...", self._menu)
        self.status_action.setEnabled(False)
        self._menu.addAction(self.status_action)
        self._menu.addSeparator()

        self._connect_menu = QMenu("Connect", self._menu)
        self._connect_menu.setMinimumWidth(_CONNECT_MENU_MIN_WIDTH)
        self._menu.addMenu(self._connect_menu)
        self._profile_actions: list[QAction] = []

        self.disconnect_action = QAction("Disconnect", self._menu)
        self.disconnect_action.triggered.connect(
            lambda: self._run_vpn_command(["disconnect"])
        )
        self._menu.addAction(self.disconnect_action)

        self._menu.addSeparator()

        self.settings_action = QAction("Settings...", self._menu)
        self.settings_action.triggered.connect(self.open_settings)
        self._menu.addAction(self.settings_action)

        self.refresh_action = QAction("Refresh Status", self._menu)
        self.refresh_action.triggered.connect(self.refresh_status)
        self._menu.addAction(self.refresh_action)

        self._menu.addSeparator()

        self.quit_action = QAction("Quit", self._menu)
        self.quit_action.triggered.connect(self.close)
        self._menu.addAction(self.quit_action)

        self.config_controller.connections_changed.connect(self._rebuild_connect_menu)
        self._rebuild_connect_menu(self.config_controller.connections_data())

        self.tray.setContextMenu(self._menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

        self.app.aboutToQuit.connect(self.close)
        self.config_controller.error_occurred.connect(self._on_config_error)

        self._poll_timer = QTimer(self.app)
        self._poll_timer.setInterval(poll_interval_ms)
        self._poll_timer.timeout.connect(self.refresh_status)
        self._poll_timer.start()

        self.refresh_status()

    def _rebuild_connect_menu(self, data: dict) -> None:
        if self._connect_menu.isVisible():
            self._connect_menu.hide()

        self._connect_menu.clear()
        self._profile_actions.clear()

        entries = extract_entries(data)
        if not entries:
            fallback = QAction("Connect (Sydney)", self._connect_menu)
            fallback.triggered.connect(
                lambda _checked=False: self._run_vpn_command(["connect", "--city", "Sydney"])
            )
            self._connect_menu.addAction(fallback)
            self._profile_actions.append(fallback)
        else:
            for idx, entry in enumerate(entries):
                label = (
                    entry_label(entry)
                    or str(entry.get("city") or "").strip()
                    or str(entry.get("country") or "").strip()
                    or str(entry.get("server") or "").strip()
                    or f"Profile {idx + 1}"
                )
                cmd = profile_to_cli_args(entry)
                action = QAction(label, self._connect_menu)
                action.triggered.connect(
                    lambda _checked=False, args=cmd: self._run_vpn_command(args)
                )
                self._connect_menu.addAction(action)
                self._profile_actions.append(action)

        self._connect_menu.setMinimumWidth(0)
        self._connect_menu.adjustSize()
        min_width = max(_CONNECT_MENU_MIN_WIDTH, self._connect_menu.sizeHint().width() + 24)
        self._connect_menu.setMinimumWidth(min_width)
        self._connect_menu.adjustSize()

        self.set_busy(self._busy)

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.app.aboutToQuit.disconnect(self.close)
        except (TypeError, RuntimeError):
            pass

        self._poll_timer.stop()
        for attr in ("_poll_proc", "_cmd_proc"):
            proc = getattr(self, attr)
            if proc is not None:
                setattr(self, attr, None)
                if proc.state() != QProcess.ProcessState.NotRunning:
                    proc.kill()
                    proc.waitForFinished(500)
                proc.deleteLater()
        if self.settings_dialog is not None:
            self.settings_dialog.close()
        self.tray.hide()
        self._resource_stack.close()
        if not QApplication.closingDown():
            self.app.quit()

    def present_primary_ui(self) -> None:
        """Bring the active settings dialog to front if open, else show the tray menu."""
        if self.settings_dialog is not None and self.settings_dialog.isVisible():
            self.settings_dialog.present()
            return
        self.tray.showMessage(
            APP_NAME,
            self._status_summary(),
            QSystemTrayIcon.MessageIcon.Information,
            2500,
        )

    def open_settings(self) -> None:
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(
                controller=self.config_controller,
                instance_guard=self.instance_guard,
            )
            self.settings_dialog.connect_requested.connect(self._run_vpn_command)
        self.settings_dialog.present()

    def refresh_status(self) -> None:
        if self._poll_proc is not None:
            return
        proc = QProcess(self.app)
        self._poll_proc = proc
        proc.finished.connect(self._on_poll_finished)
        proc.errorOccurred.connect(self._on_poll_error)
        proc.start(
            "nmcli",
            ["-t", "-f", "NAME,TYPE,DEVICE,STATE", "connection", "show", "--active"],
        )

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        for action in self._profile_actions:
            action.setEnabled(not busy)
        if hasattr(self, "disconnect_action"):
            self.disconnect_action.setEnabled(not busy and self._active_connection is not None)
        if hasattr(self, "refresh_action"):
            self.refresh_action.setEnabled(not busy)

    def _status_summary(self) -> str:
        if self._active_connection:
            return f"Active: {self._active_connection}"
        return "Disconnected"

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.open_settings()

    def _run_vpn_command(self, args: list[str]) -> None:
        if self._cmd_proc is not None:
            return
        self.set_busy(True)
        proc = QProcess(self.app)
        self._cmd_proc = proc
        proc.finished.connect(self._on_cmd_finished)
        proc.errorOccurred.connect(self._on_cmd_error)
        proc.start(self.proton_bin, args)

    def _on_cmd_error(self, _error: QProcess.ProcessError) -> None:
        proc = self._cmd_proc
        if proc is not None:
            detail = proc.errorString() or "Failed to run protonvpn command."
            self._cmd_proc = None
            proc.deleteLater()
            self.tray.showMessage(APP_NAME, detail, QSystemTrayIcon.MessageIcon.Warning, 4000)
        self.set_busy(False)
        self.refresh_status()

    def _on_cmd_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        proc = self._cmd_proc
        if proc is None:
            return
        stdout = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace").strip()
        stderr = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace").strip()
        args = proc.arguments()
        self._cmd_proc = None
        proc.deleteLater()

        if exit_code != 0:
            msg = stderr or stdout or f"protonvpn exited with code {exit_code}."
            self.tray.showMessage(APP_NAME, msg, QSystemTrayIcon.MessageIcon.Warning, 4000)
        elif stdout:
            self.tray.showMessage(
                APP_NAME,
                stdout.splitlines()[0],
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )

        if "disconnect" in args:
            self.config_controller.set_connected(False)

        self.set_busy(False)
        self.refresh_status()

    def _on_poll_error(self, _error: QProcess.ProcessError) -> None:
        proc = self._poll_proc
        if proc is not None:
            self._poll_proc = None
            proc.deleteLater()

    def _on_poll_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        proc = self._poll_proc
        if proc is None:
            return
        out = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._poll_proc = None
        proc.deleteLater()

        if exit_code == 0:
            active = parse_active_proton_connection(out)
            self._active_connection = active
            self.config_controller.set_connected(bool(active))
            summary = self._status_summary()
            self.status_action.setText(f"Status: {summary}")
            self.tray.setToolTip(f"{APP_NAME} - {summary}")
            self.disconnect_action.setEnabled(not self._busy and active is not None)

    def _on_config_error(self, message: str) -> None:
        if self.settings_dialog is None or not self.settings_dialog.isVisible():
            self.tray.showMessage(APP_NAME, message, QSystemTrayIcon.MessageIcon.Warning, 4000)
