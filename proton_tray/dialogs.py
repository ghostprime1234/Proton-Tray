from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from proton_tray.config_cli import DEFAULT_CLI_CONFIG, validate_dns_list
from proton_tray.controllers import ProtonConfigController

if TYPE_CHECKING:
    from proton_tray.single_instance import SingleInstanceGuard

REPO_ROOT = Path(__file__).resolve().parents[2]
ICON_PATH = REPO_ROOT / "assets" / "proton-tray.svg"


class SettingsDialog(QDialog):
    """Dialog for viewing and updating all `protonvpn config` settings."""

    def __init__(
        self,
        controller: ProtonConfigController,
        instance_guard: SingleInstanceGuard | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.instance_guard = instance_guard
        self._current: dict[str, str] = dict(DEFAULT_CLI_CONFIG)

        self.setWindowTitle("ProtonVPN Settings")
        self.setMinimumWidth(430)
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))

        layout = QVBoxLayout(self)
        form = QFormLayout()

        # Combo boxes
        self.netshield_combo = QComboBox()
        self.netshield_combo.addItems(["off", "malware-only", "malware-ads-trackers"])
        form.addRow("NetShield:", self.netshield_combo)

        kill_switch_box = QVBoxLayout()
        kill_switch_box.setContentsMargins(0, 0, 0, 0)
        self.kill_switch_combo = QComboBox()
        self.kill_switch_combo.addItems(["off", "standard"])
        self.kill_switch_note = QLabel("")
        self.kill_switch_note.setStyleSheet("color: #f9e2af; font-size: 11px;")
        self.kill_switch_note.setWordWrap(True)
        self.kill_switch_note.setVisible(False)
        kill_switch_box.addWidget(self.kill_switch_combo)
        kill_switch_box.addWidget(self.kill_switch_note)
        form.addRow("Kill Switch:", kill_switch_box)

        # Boolean toggles
        self.port_forwarding_cb = QCheckBox("Enable port forwarding (P2P)")
        self.port_forwarding_cb.setToolTip(
            "Requires an external lease-refresh script to keep the forwarded port active."
        )
        form.addRow("Port Forwarding:", self.port_forwarding_cb)

        self.vpn_accelerator_cb = QCheckBox("Enable VPN Accelerator")
        form.addRow("VPN Accelerator:", self.vpn_accelerator_cb)

        self.moderate_nat_cb = QCheckBox("Enable Moderate NAT (gaming/P2P)")
        form.addRow("Moderate NAT:", self.moderate_nat_cb)

        self.ipv6_cb = QCheckBox("Route IPv6 through VPN tunnel")
        form.addRow("IPv6:", self.ipv6_cb)

        self.crash_reports_cb = QCheckBox("Send anonymous crash reports")
        form.addRow("Crash Reports:", self.crash_reports_cb)

        # Custom DNS toggle + IP input
        dns_container = QVBoxLayout()
        dns_container.setContentsMargins(0, 0, 0, 0)
        self.custom_dns_cb = QCheckBox("Use custom DNS servers")
        self.custom_dns_input = QLineEdit()
        self.custom_dns_input.setPlaceholderText("e.g. 1.1.1.1, 9.9.9.9")
        self.custom_dns_input.setEnabled(False)
        self.dns_error_label = QLabel("")
        self.dns_error_label.setStyleSheet("color: #ff6b6b; font-size: 11px;")
        self.dns_error_label.setVisible(False)
        dns_container.addWidget(self.custom_dns_cb)
        dns_container.addWidget(self.custom_dns_input)
        dns_container.addWidget(self.dns_error_label)
        form.addRow("Custom DNS:", dns_container)

        layout.addLayout(form)

        note = QLabel("Note: Changes like IPv6 and custom DNS may require reconnecting.")
        note.setStyleSheet("color: gray; font-size: 11px;")
        layout.addWidget(note)

        if self.instance_guard is not None:
            lock_info = QLabel(f"Single-instance socket: {self.instance_guard.socket_name}")
            lock_info.setStyleSheet("color: gray; font-size: 10px;")
            layout.addWidget(lock_info)

        # Status + buttons
        self.status_label = QLabel("Ready.")
        layout.addWidget(self.status_label)

        button_row = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh")
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Close
        )
        self.apply_btn = self.buttons.button(QDialogButtonBox.StandardButton.Apply)
        button_row.addWidget(self.refresh_btn)
        button_row.addStretch()
        button_row.addWidget(self.buttons)
        layout.addLayout(button_row)

        # Signals
        self.custom_dns_cb.toggled.connect(self._on_dns_toggled)
        self.custom_dns_input.textChanged.connect(self._validate_form)
        self.refresh_btn.clicked.connect(self.controller.refresh)
        self.apply_btn.clicked.connect(self._on_apply)
        self.buttons.rejected.connect(self.reject)

        self.controller.config_loaded.connect(self._apply_loaded_config)
        self.controller.status_changed.connect(self.status_label.setText)
        self.controller.error_occurred.connect(self._on_error)
        self.controller.busy_changed.connect(self._set_busy)
        self.controller.connected_changed.connect(self._sync_connection_state)

        self._apply_loaded_config(self._current)
        self._sync_connection_state(self.controller.is_connected())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.controller.refresh()

    def present(self) -> None:
        """Bring the dialog to the front when already open or reopen it."""
        self.show()
        self.raise_()
        self.activateWindow()

    def _sync_connection_state(self, connected: bool) -> None:
        self.kill_switch_combo.setEnabled(not connected and not self.controller.is_busy())
        if connected:
            self.kill_switch_note.setText(
                "Disconnect ProtonVPN before changing Kill Switch (CLI blocks changes while active)."
            )
            self.kill_switch_note.setVisible(True)
        else:
            self.kill_switch_note.setText("")
            self.kill_switch_note.setVisible(False)

    def _on_dns_toggled(self, checked: bool) -> None:
        self.custom_dns_input.setEnabled(checked)
        self._validate_form()

    def _validate_form(self) -> bool:
        if not self.custom_dns_cb.isChecked():
            self.dns_error_label.setVisible(False)
            self.apply_btn.setEnabled(not self.controller.is_busy())
            return True

        ok, _ips, err = validate_dns_list(self.custom_dns_input.text())
        self.dns_error_label.setText(err)
        self.dns_error_label.setVisible(not ok)
        self.apply_btn.setEnabled(ok and not self.controller.is_busy())
        return ok

    def _set_busy(self, busy: bool) -> None:
        self.refresh_btn.setEnabled(not busy)
        self.kill_switch_combo.setEnabled(not busy and not self.controller.is_connected())
        if busy:
            self.apply_btn.setEnabled(False)
        else:
            self._validate_form()

    def _on_error(self, message: str) -> None:
        self.status_label.setText(f"Error: {message}")

    def _apply_loaded_config(self, cfg: dict[str, str]) -> None:
        self._current = dict(DEFAULT_CLI_CONFIG)
        self._current.update(cfg)

        self._set_combo(self.netshield_combo, self._current["netshield"])
        self._set_combo(self.kill_switch_combo, self._current["kill-switch"])

        self.port_forwarding_cb.setChecked(self._current["port-forwarding"] == "on")
        self.vpn_accelerator_cb.setChecked(self._current["vpn-accelerator"] == "on")
        self.moderate_nat_cb.setChecked(self._current["moderate-nat"] == "on")
        self.ipv6_cb.setChecked(self._current["ipv6"] == "on")
        self.crash_reports_cb.setChecked(self._current["anonymous-crash-reports"] == "on")

        raw_dns = self._current["custom-dns"]
        if raw_dns.lower() == "off":
            self.custom_dns_cb.setChecked(False)
        else:
            self.custom_dns_cb.setChecked(True)
            if raw_dns.lower() != "on":
                self.custom_dns_input.setText(raw_dns)

        self._validate_form()

    @staticmethod
    def _set_combo(combo: QComboBox, value: str) -> None:
        idx = combo.findText(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _on_apply(self) -> None:
        if not self._validate_form():
            return

        commands: list[list[str]] = []

        desired_netshield = self.netshield_combo.currentText()
        if self._current.get("netshield") != desired_netshield:
            commands.append(["config", "set", "netshield", desired_netshield])

        desired_kill_switch = self.kill_switch_combo.currentText()
        kill_switch_blocked = False
        if self._current.get("kill-switch") != desired_kill_switch:
            if self.controller.is_connected():
                kill_switch_blocked = True
            else:
                commands.append(["config", "set", "kill-switch", desired_kill_switch])

        desired_bools = {
            "port-forwarding": "on" if self.port_forwarding_cb.isChecked() else "off",
            "vpn-accelerator": "on" if self.vpn_accelerator_cb.isChecked() else "off",
            "moderate-nat": "on" if self.moderate_nat_cb.isChecked() else "off",
            "ipv6": "on" if self.ipv6_cb.isChecked() else "off",
            "anonymous-crash-reports": "on" if self.crash_reports_cb.isChecked() else "off",
        }

        for key, value in desired_bools.items():
            if self._current.get(key) != value:
                commands.append(["config", "set", key, value])

        if self.custom_dns_cb.isChecked():
            _ok, ips, _err = validate_dns_list(self.custom_dns_input.text())
            dns_arg = ",".join(ips)
            if self._current.get("custom-dns") != dns_arg:
                commands.append(["config", "set", "custom-dns", "on", "--dns", dns_arg])
        elif self._current.get("custom-dns") != "off":
            commands.append(["config", "set", "custom-dns", "off"])

        if not commands:
            if kill_switch_blocked:
                self.status_label.setText(
                    "Disconnect ProtonVPN first to change Kill Switch; other settings have no changes."
                )
            else:
                self.status_label.setText("No changes to apply.")
            return

        if kill_switch_blocked:
            self.status_label.setText(
                "Applying other changes; Kill Switch skipped until disconnected."
            )

        self.controller.apply_commands(commands)