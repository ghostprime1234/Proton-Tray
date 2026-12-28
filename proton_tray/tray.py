from __future__ import annotations

from contextlib import ExitStack
import logging
from pathlib import Path
import subprocess
from typing import TYPE_CHECKING

from PyQt6.QtCore import QProcess, QTimer
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from proton_tray.config_cli import parse_active_proton_connection
from proton_tray.connections_store import entry_label, extract_entries
from proton_tray.controllers import ProtonConfigController, profile_to_cli_args
from proton_tray.dialogs import SettingsDialog
from proton_tray.icons import load_tray_icon
from proton_tray.settings_store import TraySettings, load_settings, save_settings

if TYPE_CHECKING:
    from proton_tray.single_instance import SingleInstanceGuard

logger = logging.getLogger(__name__)

APP_NAME = "Proton Tray"
_CONNECT_MENU_MIN_WIDTH = 200
DEFAULT_DISCONNECT_ON_QUIT_TIMEOUT_S = 5.0


class ProtonTrayApp:
    """System tray controller for ProtonVPN CLI status, actions, and settings."""

    def __init__(
        self,
        app: QApplication,
        instance_guard: SingleInstanceGuard | None = None,
        proton_bin: str = "protonvpn",
        poll_interval_ms: int | None = None,
        tray_settings: TraySettings | None = None,
        settings_path: Path | None = None,
        disconnect_timeout_s: float = DEFAULT_DISCONNECT_ON_QUIT_TIMEOUT_S,
    ) -> None:
        self.app = app
        self.instance_guard = instance_guard
        self.proton_bin = proton_bin
        self._settings_path = settings_path
        self._disconnect_timeout_s = max(0.1, float(disconnect_timeout_s))
        self.tray_settings = (
            tray_settings if tray_settings is not None else load_settings(path=settings_path)
        )
        effective_poll_interval_ms = (
            poll_interval_ms
            if poll_interval_ms is not None
            else self.tray_settings.poll_interval_ms
        )

        self._resource_stack = ExitStack()
        self.config_controller = ProtonConfigController(proton_bin=proton_bin, parent=self.app)
        self.settings_dialog: SettingsDialog | None = None

        self._active_connection: str | None = None
        self._busy: bool = False
        self._closing: bool = False
        self._disconnect_on_quit_attempted: bool = False
        self._poll_proc: QProcess | None = None
        self._cmd_proc: QProcess | None = None
        self._saved_presets: dict[str, list[str]] = {}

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

        self.reconnect_last_action = QAction("Reconnect Last", self._menu)
        self.reconnect_last_action.setVisible(False)
        self.reconnect_last_action.setEnabled(False)
        self.reconnect_last_action.triggered.connect(self._on_reconnect_last)
        self._menu.addAction(self.reconnect_last_action)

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
        self._poll_timer.setInterval(effective_poll_interval_ms)
        self._poll_timer.timeout.connect(self.refresh_status)
        self._poll_timer.start()

        self.refresh_status()

    def _rebuild_connect_menu(self, data: dict) -> None:
        if self._connect_menu.isVisible():
            self._connect_menu.hide()

        self._connect_menu.clear()
        self._profile_actions.clear()
        self._saved_presets.clear()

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
                self._saved_presets[label] = list(cmd)
                action = QAction(label, self._connect_menu)
                action.triggered.connect(
                    lambda _checked=False, args=cmd, preset_label=label: self._run_vpn_command(
                        args, preset_label=preset_label
                    )
                )
                self._connect_menu.addAction(action)
                self._profile_actions.append(action)

        self._connect_menu.setMinimumWidth(0)
        self._connect_menu.adjustSize()
        min_width = max(_CONNECT_MENU_MIN_WIDTH, self._connect_menu.sizeHint().width() + 24)
        self._connect_menu.setMinimumWidth(min_width)
        self._connect_menu.adjustSize()

        self._update_reconnect_last_action()
        self.set_busy(self._busy)

    def _has_reconnect_last_target(self) -> bool:
        label = self.tray_settings.last_connected_label
        return bool(label and label in self._saved_presets)

    def _update_reconnect_last_action(self) -> None:
        label = self.tray_settings.last_connected_label
        if label and label in self._saved_presets:
            self.reconnect_last_action.setText(f"Reconnect Last ({label})")
            self.reconnect_last_action.setVisible(True)
            self.reconnect_last_action.setEnabled(not self._busy)
        else:
            self.reconnect_last_action.setText("Reconnect Last")
            self.reconnect_last_action.setVisible(False)
            self.reconnect_last_action.setEnabled(False)

    def _on_reconnect_last(self) -> None:
        label = self.tray_settings.last_connected_label
        if not label:
            return
        args = self._saved_presets.get(label)
        if not args:
            self._update_reconnect_last_action()
            return
        self._run_vpn_command(list(args), preset_label=label)

    def _save_tray_settings(self) -> None:
        try:
            save_settings(self.tray_settings, path=self._settings_path)
        except OSError as exc:
            logger.warning("Failed to save tray settings: %s", exc)

    def _record_last_connected_label(self, label: str) -> None:
        cleaned = label.strip()
        if not cleaned:
            return
        self.tray_settings = TraySettings(
            version=1,
            last_connected_label=cleaned,
            poll_interval_ms=self.tray_settings.poll_interval_ms,
            notifications_enabled=self.tray_settings.notifications_enabled,
            disconnect_on_quit=self.tray_settings.disconnect_on_quit,
        )
        self._save_tray_settings()
        if self.settings_dialog is not None:
            self.settings_dialog.sync_last_connected_label(cleaned)
        self._update_reconnect_last_action()

    def apply_tray_settings(self, settings: TraySettings) -> None:
        self.tray_settings = TraySettings(
            version=1,
            last_connected_label=self.tray_settings.last_connected_label,
            poll_interval_ms=settings.poll_interval_ms,
            notifications_enabled=settings.notifications_enabled,
            disconnect_on_quit=settings.disconnect_on_quit,
        )
        self._poll_timer.setInterval(self.tray_settings.poll_interval_ms)
        self._save_tray_settings()
        if self.settings_dialog is not None:
            self.settings_dialog.set_tray_settings(self.tray_settings)

    def _on_dialog_tray_settings_changed(self, settings: TraySettings) -> None:
        label_mismatch = settings.last_connected_label != self.tray_settings.last_connected_label
        self.tray_settings = TraySettings(
            version=1,
            last_connected_label=self.tray_settings.last_connected_label,
            poll_interval_ms=settings.poll_interval_ms,
            notifications_enabled=settings.notifications_enabled,
            disconnect_on_quit=settings.disconnect_on_quit,
        )
        self._poll_timer.setInterval(self.tray_settings.poll_interval_ms)
        if label_mismatch:
            self._save_tray_settings()
            if self.settings_dialog is not None:
                self.settings_dialog.sync_last_connected_label(
                    self.tray_settings.last_connected_label
                )

    def _notify(
        self,
        title: str,
        message: str,
        icon: QSystemTrayIcon.MessageIcon = QSystemTrayIcon.MessageIcon.Information,
        msecs: int = 3000,
    ) -> None:
        if self._closing or not self.tray_settings.notifications_enabled:
            return
        try:
            self.tray.showMessage(title, message, icon, msecs)
        except RuntimeError:
            pass

    def _is_vpn_active(self) -> bool:
        return bool(self._active_connection) or self.config_controller.is_connected()

    @staticmethod
    def _stop_qprocess(proc: QProcess | None) -> None:
        if proc is None:
            return
        try:
            proc.blockSignals(True)
            if proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill()
                proc.waitForFinished(500)
            proc.deleteLater()
        except RuntimeError:
            pass

    def _disconnect_on_quit(self) -> None:
        if self._disconnect_on_quit_attempted:
            return
        self._disconnect_on_quit_attempted = True

        try:
            result = subprocess.run(
                [self.proton_bin, "disconnect"],
                capture_output=True,
                text=True,
                timeout=self._disconnect_timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            logger.warning(
                "Timed out after %.1fs waiting for '%s disconnect' during quit.",
                self._disconnect_timeout_s,
                self.proton_bin,
            )
            return
        except OSError as exc:
            logger.warning(
                "Failed to run '%s disconnect' during quit: %s",
                self.proton_bin,
                exc,
            )
            return

        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            logger.warning(
                "'%s disconnect' exited with code %d during quit%s",
                self.proton_bin,
                result.returncode,
                f": {detail}" if detail else "",
            )
            return

        self._active_connection = None
        try:
            self.config_controller.set_connected(False)
        except RuntimeError:
            pass

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.app.aboutToQuit.disconnect(self.close)
        except (TypeError, RuntimeError):
            pass

        should_disconnect = self.tray_settings.disconnect_on_quit and self._is_vpn_active()

        try:
            self._poll_timer.stop()
        except RuntimeError:
            pass

        for attr in ("_poll_proc", "_cmd_proc"):
            proc = getattr(self, attr)
            setattr(self, attr, None)
            self._stop_qprocess(proc)

        self.config_controller.shutdown()

        if self.settings_dialog is not None:
            try:
                self.settings_dialog.close()
            except RuntimeError:
                pass
        try:
            self.tray.hide()
        except RuntimeError:
            pass

        if should_disconnect:
            self._disconnect_on_quit()

        self._resource_stack.close()
        if not QApplication.closingDown():
            self.app.quit()

    def present_primary_ui(self) -> None:
        """Bring the active settings dialog to front if open, else show the tray menu."""
        if self.settings_dialog is not None and self.settings_dialog.isVisible():
            self.settings_dialog.present()
            return
        self._notify(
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
                tray_settings=self.tray_settings,
                settings_path=self._settings_path,
            )
            self.settings_dialog.connect_profile_requested.connect(
                lambda label, args: self._run_vpn_command(args, preset_label=label)
            )
            self.settings_dialog.tray_settings_changed.connect(
                self._on_dialog_tray_settings_changed
            )
        else:
            self.settings_dialog.set_tray_settings(self.tray_settings)
        self.settings_dialog.present()

    def refresh_status(self) -> None:
        if self._closing or self._poll_proc is not None:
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
        if hasattr(self, "reconnect_last_action"):
            self.reconnect_last_action.setEnabled(
                not busy and self._has_reconnect_last_target()
            )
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

    def _run_vpn_command(
        self,
        args: list[str],
        preset_label: str | None = None,
    ) -> None:
        if self._closing or self._cmd_proc is not None:
            return
        if preset_label and preset_label in self._saved_presets:
            self._record_last_connected_label(preset_label)
        self.set_busy(True)
        proc = QProcess(self.app)
        self._cmd_proc = proc
        proc.finished.connect(self._on_cmd_finished)
        proc.errorOccurred.connect(self._on_cmd_error)
        proc.start(self.proton_bin, args)

    def _on_cmd_error(self, _error: QProcess.ProcessError) -> None:
        proc = self._cmd_proc
        self._cmd_proc = None
        if proc is not None:
            detail = proc.errorString() or "Failed to run protonvpn command."
            proc.deleteLater()
            if not self._closing:
                self._notify(APP_NAME, detail, QSystemTrayIcon.MessageIcon.Warning, 4000)
        if self._closing:
            return
        self.set_busy(False)
        self.refresh_status()

    def _on_cmd_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        proc = self._cmd_proc
        if proc is None:
            return
        self._cmd_proc = None
        if self._closing:
            proc.deleteLater()
            return
        stdout = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace").strip()
        stderr = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace").strip()
        args = proc.arguments()
        proc.deleteLater()

        if exit_code != 0:
            msg = stderr or stdout or f"protonvpn exited with code {exit_code}."
            self._notify(APP_NAME, msg, QSystemTrayIcon.MessageIcon.Warning, 4000)
        elif stdout:
            self._notify(
                APP_NAME,
                stdout.splitlines()[0],
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )

        if "disconnect" in args:
            if exit_code == 0:
                self._active_connection = None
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
        self._poll_proc = None
        if self._closing:
            proc.deleteLater()
            return
        out = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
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
        if self._closing:
            return
        if self.settings_dialog is None or not self.settings_dialog.isVisible():
            self._notify(APP_NAME, message, QSystemTrayIcon.MessageIcon.Warning, 4000)

