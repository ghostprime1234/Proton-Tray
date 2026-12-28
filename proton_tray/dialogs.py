from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import shlex
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from proton_tray.config_cli import DEFAULT_CLI_CONFIG, validate_dns_list
from proton_tray.connections_store import entry_label, extract_entries
from proton_tray.controllers import (
    FASTEST_CITY_OPTION,
    GLOBAL_FASTEST_COUNTRY,
    ProtonConfigController,
    build_location_catalog,
    build_location_profile,
    profile_to_cli_args,
)
from proton_tray.icons import load_tray_icon
from proton_tray.settings_store import (
    MAX_POLL_INTERVAL_MS,
    MIN_POLL_INTERVAL_MS,
    TraySettings,
    load_settings,
    save_settings,
)

if TYPE_CHECKING:
    from proton_tray.single_instance import SingleInstanceGuard


def parse_profile_target_args(target: str) -> list[str]:
    """Parse user input from the Settings target field into `protonvpn` CLI arguments."""
    raw = target.strip()
    if not raw:
        return ["connect"]

    tokens = shlex.split(raw)
    if not tokens:
        return ["connect"]

    if tokens[0] == "connect":
        return tokens
    if tokens[0].startswith("-"):
        return ["connect", *tokens]
    if len(tokens) == 1 and "#" in tokens[0]:
        return ["connect", tokens[0]]
    if len(tokens) == 1 and len(tokens[0]) == 2 and tokens[0].isalpha():
        return ["connect", "--country", tokens[0].upper()]
    return ["connect", "--city", raw]


class SettingsDialog(QDialog):
    """Dialog for viewing and updating `protonvpn config` settings and saved connections."""

    connect_requested = pyqtSignal(list)
    connect_profile_requested = pyqtSignal(str, list)
    tray_settings_changed = pyqtSignal(object)

    def __init__(
        self,
        controller: ProtonConfigController,
        instance_guard: SingleInstanceGuard | None = None,
        tray_settings: TraySettings | None = None,
        settings_path: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.instance_guard = instance_guard
        self._settings_path = settings_path
        self._tray_settings: TraySettings = (
            tray_settings if tray_settings is not None else load_settings(path=settings_path)
        )
        self._current: dict[str, str] = dict(DEFAULT_CLI_CONFIG)
        self._location_catalog: dict[str, dict[str, Any]] = {}
        self._resource_stack = ExitStack()
        self._icon_loaded = False

        self.setWindowTitle("ProtonVPN Settings")
        self.setMinimumWidth(520)
        self._load_window_icon()

        stack = self._resource_stack
        self.finished.connect(self._on_teardown)
        self.destroyed.connect(stack.close)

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

        # Machine-local tray preferences group
        tray_prefs_group = QGroupBox("Tray Preferences (Local)")
        tray_prefs_form = QFormLayout(tray_prefs_group)

        self.poll_interval_spin = QSpinBox()
        self.poll_interval_spin.setRange(MIN_POLL_INTERVAL_MS, MAX_POLL_INTERVAL_MS)
        self.poll_interval_spin.setSingleStep(500)
        self.poll_interval_spin.setSuffix(" ms")
        self.poll_interval_spin.setToolTip(
            "How often to poll nmcli for active ProtonVPN tunnel status (1000–60000 ms)."
        )
        tray_prefs_form.addRow("Status Poll Interval:", self.poll_interval_spin)

        self.notifications_cb = QCheckBox("Enable desktop tray notifications")
        tray_prefs_form.addRow("Notifications:", self.notifications_cb)

        self.disconnect_on_quit_cb = QCheckBox("Disconnect Proton VPN when quitting")
        self.disconnect_on_quit_cb.setToolTip(
            "Run 'protonvpn disconnect' on exit if a VPN connection is active (preserves your last connected preset)."
        )
        tray_prefs_form.addRow("On Quit:", self.disconnect_on_quit_cb)

        layout.addWidget(tray_prefs_group)

        # Saved connections group
        profiles_group = QGroupBox("Saved Connections (XDG)")
        profiles_layout = QVBoxLayout(profiles_group)

        self.profiles_list = QListWidget()
        self.profiles_list.setMinimumHeight(140)
        self.profiles_list.setUniformItemSizes(True)
        self.profiles_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.profiles_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.profiles_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        profiles_layout.addWidget(self.profiles_list)

        # Country -> City browser row
        browser_row = QHBoxLayout()
        self.country_combo = QComboBox()
        self.city_combo = QComboBox()
        self.add_location_btn = QPushButton("Add Connection")
        browser_row.addWidget(QLabel("Country:"))
        browser_row.addWidget(self.country_combo, 1)
        browser_row.addWidget(QLabel("City:"))
        browser_row.addWidget(self.city_combo, 1)
        browser_row.addWidget(self.add_location_btn)
        profiles_layout.addLayout(browser_row)

        # Manual custom label / CLI args row
        entry_row = QHBoxLayout()
        self.profile_name_input = QLineEdit()
        self.profile_name_input.setPlaceholderText("Label (e.g. Sydney)")
        self.profile_name_input.setMinimumWidth(165)

        self.profile_target_input = QLineEdit()
        self.profile_target_input.setPlaceholderText("City / country or args (e.g. --city Sydney)")
        self.profile_target_input.setMinimumWidth(180)

        self.add_profile_btn = QPushButton("Add / Update")
        self.remove_profile_btn = QPushButton("Remove")

        entry_row.addWidget(self.profile_name_input, stretch=2)
        entry_row.addWidget(self.profile_target_input, stretch=3)
        entry_row.addWidget(self.add_profile_btn, stretch=0)
        entry_row.addWidget(self.remove_profile_btn, stretch=0)
        
        # Saved connection actions row
        profile_actions_row = QHBoxLayout()
        self.connect_selected_btn = QPushButton("Connect Selected")
        self.remove_profile_btn = QPushButton("Remove")
        profile_actions_row.addWidget(self.connect_selected_btn)
        profile_actions_row.addStretch()
        profile_actions_row.addWidget(self.remove_profile_btn)
        profiles_layout.addLayout(profile_actions_row)

        layout.addWidget(profiles_group)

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

        self.country_combo.currentTextChanged.connect(self._on_country_changed)
        self.add_location_btn.clicked.connect(self._on_add_location_profile)

        self.profiles_list.currentItemChanged.connect(self._on_profile_selected)
        self.profiles_list.itemClicked.connect(self._on_profile_selected)
        self.profile_name_input.textChanged.connect(self._update_profile_buttons)
        self.add_profile_btn.clicked.connect(self._on_add_or_update_profile)
        self.connect_selected_btn.clicked.connect(self._on_connect_selected)
        self.remove_profile_btn.clicked.connect(self._on_remove_profile)

        self.controller.config_loaded.connect(self._apply_loaded_config)
        self.controller.status_changed.connect(self.status_label.setText)
        self.controller.error_occurred.connect(self._on_error)
        self.controller.busy_changed.connect(self._set_busy)
        self.controller.connected_changed.connect(self._sync_connection_state)
        self.controller.connections_changed.connect(self._on_connections_changed)

        self._apply_loaded_config(self._current)
        self._apply_loaded_tray_settings(self._tray_settings)
        self._sync_connection_state(self.controller.is_connected())
        self._on_connections_changed(self.controller.connections_data())

    def set_tray_settings(self, settings: TraySettings) -> None:
        self._tray_settings = TraySettings(
            version=1,
            last_connected_label=settings.last_connected_label,
            poll_interval_ms=settings.poll_interval_ms,
            notifications_enabled=settings.notifications_enabled,
            disconnect_on_quit=settings.disconnect_on_quit,
        )
        self._apply_loaded_tray_settings(self._tray_settings)

    def sync_last_connected_label(self, label: str | None) -> None:
        self._tray_settings = TraySettings(
            version=1,
            last_connected_label=label,
            poll_interval_ms=self._tray_settings.poll_interval_ms,
            notifications_enabled=self._tray_settings.notifications_enabled,
            disconnect_on_quit=self._tray_settings.disconnect_on_quit,
        )

    def _apply_loaded_tray_settings(self, settings: TraySettings) -> None:
        self.poll_interval_spin.setValue(settings.poll_interval_ms)
        self.notifications_cb.setChecked(settings.notifications_enabled)
        self.disconnect_on_quit_cb.setChecked(settings.disconnect_on_quit)

    def _load_window_icon(self) -> None:
        icon = load_tray_icon(stack=self._resource_stack)
        if not icon.isNull():
            self.setWindowIcon(icon)
        self._icon_loaded = True

    def _on_teardown(self, *_args: Any) -> None:
        self._resource_stack.close()
        self._icon_loaded = False

    def closeEvent(self, event) -> None:
        self._on_teardown()
        super().closeEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._icon_loaded:
            self._load_window_icon()
        self.controller.refresh()

    def present(self) -> None:
        """Bring the dialog to the front when already open or reopen it."""
        self.show()
        self.raise_()
        self.activateWindow()

    def _on_connections_changed(self, data: dict[str, Any]) -> None:
        self._refresh_location_catalog(data)
        self._refresh_profiles_list(data)

    def _refresh_location_catalog(self, data: dict[str, Any]) -> None:
        prev_country = self.country_combo.currentText()
        prev_city = self.city_combo.currentText()

        self._location_catalog = build_location_catalog(data)
        countries = list(self._location_catalog.keys())

        self.country_combo.blockSignals(True)
        try:
            self.country_combo.clear()
            for country in countries:
                code = str(self._location_catalog[country].get("code") or "")
                self.country_combo.addItem(country, code)
            if prev_country in self._location_catalog:
                self.country_combo.setCurrentText(prev_country)
            elif countries:
                self.country_combo.setCurrentIndex(0)
        finally:
            self.country_combo.blockSignals(False)

        self._on_country_changed(self.country_combo.currentText(), preferred_city=prev_city)

    def _on_country_changed(self, country: str, preferred_city: str = "") -> None:
        info = self._location_catalog.get(country, {"code": "", "cities": []})
        cities = list(info.get("cities") or [])

        self.city_combo.blockSignals(True)
        try:
            self.city_combo.clear()
            self.city_combo.addItem(FASTEST_CITY_OPTION)
            for city in cities:
                self.city_combo.addItem(city)

            is_global = not country or country == GLOBAL_FASTEST_COUNTRY
            self.city_combo.setEnabled(not is_global)

            if preferred_city and self.city_combo.findText(preferred_city) >= 0:
                self.city_combo.setCurrentText(preferred_city)
            else:
                self.city_combo.setCurrentIndex(0)
        finally:
            self.city_combo.blockSignals(False)

    def _select_profile_by_label(self, label: str) -> None:
        for row in range(self.profiles_list.count()):
            item = self.profiles_list.item(row)
            entry = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(entry, dict) and entry_label(entry) == label:
                self.profiles_list.setCurrentRow(row)
                self.profiles_list.scrollToItem(item)
                self._on_profile_selected(item)
                break

    def _on_add_location_profile(self) -> None:
        country = self.country_combo.currentText().strip()
        city = self.city_combo.currentText().strip()
        code = str(self._location_catalog.get(country, {}).get("code") or "")
        profile = build_location_profile(country, city, country_code=code)
        label = entry_label(profile)

        if self.controller.upsert_profile(profile):
            self._select_profile_by_label(label)
            self.status_label.setText(f"Saved connection: {label}")

    def _refresh_profiles_list(self, data: dict[str, Any]) -> None:
        selected_label = ""
        current = self.profiles_list.currentItem()
        if current is not None:
            current_entry = current.data(Qt.ItemDataRole.UserRole)
            if isinstance(current_entry, dict):
                selected_label = entry_label(current_entry)

        self.profiles_list.blockSignals(True)
        try:
            self.profiles_list.clear()
            restore_row = -1
            for idx, entry in enumerate(extract_entries(data)):
                label = (
                    entry_label(entry)
                    or str(entry.get("city") or "").strip()
                    or str(entry.get("country") or "").strip()
                    or str(entry.get("server") or "").strip()
                    or f"Profile {idx + 1}"
                )
                args = profile_to_cli_args(entry)
                args_text = shlex.join(args)
                item = QListWidgetItem(f"{label} — {args_text}")
                item.setToolTip(f"{label}\nprotonvpn {args_text}")
                item.setData(Qt.ItemDataRole.UserRole, {"label": label, "args": args})
                self.profiles_list.addItem(item)
                if selected_label and label == selected_label:
                    restore_row = idx

            if restore_row >= 0:
                self.profiles_list.setCurrentRow(restore_row)
        finally:
            self.profiles_list.blockSignals(False)

        self._update_profile_buttons()

    def _on_profile_selected(
        self,
        current: QListWidgetItem | None,
        _previous: QListWidgetItem | None = None,
    ) -> None:
        if current is not None:
            entry = current.data(Qt.ItemDataRole.UserRole)
            if isinstance(entry, dict):
                self.profile_name_input.setText(entry_label(entry))
                args = profile_to_cli_args(entry)
                self.profile_target_input.setText(shlex.join(args))
        self._update_profile_buttons()

    def _update_profile_buttons(self) -> None:
        has_selection = self.profiles_list.currentItem() is not None
        has_label = bool(self.profile_name_input.text().strip())
        self.remove_profile_btn.setEnabled(has_selection or has_label)
        self.connect_selected_btn.setEnabled(has_selection and not self.controller.is_busy())

    def _on_add_or_update_profile(self) -> None:
        label = self.profile_name_input.text().strip()
        if not label:
            self.status_label.setText("Enter a label for the connection profile.")
            return

        try:
            args = parse_profile_target_args(self.profile_target_input.text())
        except ValueError as exc:
            self.status_label.setText(f"Invalid connection arguments: {exc}")
            return

        if self.controller.upsert_profile({"label": label, "args": args}):
            self._select_profile_by_label(label)
            self.status_label.setText(f"Saved connection: {label}")

    def _on_connect_selected(self) -> None:
        current = self.profiles_list.currentItem()
        if current is None:
            self.status_label.setText("Select a connection profile to connect.")
            return
        entry = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, dict):
            return
        label = entry_label(entry)
        args = profile_to_cli_args(entry)
        self.status_label.setText(f"Connecting: {label}...")
        self.connect_requested.emit(args)
        self.connect_profile_requested.emit(label, args)

    def _on_remove_profile(self) -> None:
        label = ""
        current = self.profiles_list.currentItem()
        if current is not None:
            entry = current.data(Qt.ItemDataRole.UserRole)
            if isinstance(entry, dict):
                label = entry_label(entry)
        if not label:
            label = self.profile_name_input.text().strip()
        if not label:
            self.status_label.setText("Select a connection profile to remove.")
            return

        if self.controller.remove_profile(label):
            self.profiles_list.clearSelection()
            self.profiles_list.setCurrentRow(-1)
            self.profile_name_input.clear()
            self.profile_target_input.clear()
            self._update_profile_buttons()
            self.status_label.setText(f"Removed connection: {label}")
        else:
            self.status_label.setText(f"Connection not found: {label}")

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
        self._update_profile_buttons()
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

        desired_poll_ms = int(self.poll_interval_spin.value())
        desired_notifications = self.notifications_cb.isChecked()
        desired_disconnect_on_quit = self.disconnect_on_quit_cb.isChecked()
        tray_prefs_changed = (
            self._tray_settings.poll_interval_ms != desired_poll_ms
            or self._tray_settings.notifications_enabled != desired_notifications
            or self._tray_settings.disconnect_on_quit != desired_disconnect_on_quit
        )

        tray_prefs_saved = False
        if tray_prefs_changed:
            updated_tray_settings = TraySettings(
                version=1,
                last_connected_label=self._tray_settings.last_connected_label,
                poll_interval_ms=desired_poll_ms,
                notifications_enabled=desired_notifications,
                disconnect_on_quit=desired_disconnect_on_quit,
            )
            try:
                save_settings(updated_tray_settings, path=self._settings_path)
            except OSError as exc:
                self.status_label.setText(f"Error saving tray preferences: {exc}")
                return
            self._tray_settings = updated_tray_settings
            self.tray_settings_changed.emit(updated_tray_settings)
            tray_prefs_saved = True

        if not commands:
            if tray_prefs_saved and kill_switch_blocked:
                self.status_label.setText(
                    "Saved tray preferences; disconnect ProtonVPN first to change Kill Switch."
                )
            elif tray_prefs_saved:
                self.status_label.setText("Saved tray preferences.")
            elif kill_switch_blocked:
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

