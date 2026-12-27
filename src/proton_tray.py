#!/usr/bin/env python3
"""PyQt6 system-tray wrapper for protonvpn CLI on Fedora KDE with repo JSON config & location browser."""

import json
import re
import shutil
import sys
from pathlib import Path
from PyQt6.QtCore import QProcess, QTimer
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

POLL_INTERVAL_MS = 5000
APP_NAME = "ProtonVPN Tray"

_HERE = Path(__file__).resolve().parent
BASE_DIR = _HERE.parent if _HERE.name == "src" else _HERE
CONFIG_PATH = BASE_DIR / "data" / "connections.json"
ICON_PATH = BASE_DIR / "assets" / "proton-tray.png"

DEFAULT_CONNECTIONS = [
    {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
    {"label": "Los Angeles (US)", "args": ["connect", "--city", "Los Angeles"]},
    {"label": "New York (US)", "args": ["connect", "--city", "New York"]},
    {"label": "Fastest", "args": ["connect"]},
]


def load_connections() -> list[dict]:
    if not CONFIG_PATH.exists():
        write_connections(DEFAULT_CONNECTIONS)
        return list(DEFAULT_CONNECTIONS)

    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        items = data.get("connections", [])
        valid = [
            item
            for item in items
            if isinstance(item, dict)
            and isinstance(item.get("label"), str)
            and isinstance(item.get("args"), list)
            and all(isinstance(a, str) for a in item["args"])
        ]

        if valid:
            return valid

        write_connections(DEFAULT_CONNECTIONS)
        return list(DEFAULT_CONNECTIONS)
    except (OSError, json.JSONDecodeError):
        write_connections(DEFAULT_CONNECTIONS)
        return list(DEFAULT_CONNECTIONS)


def write_connections(connections: list[dict]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps({"connections": connections}, indent=2) + "\n",
        encoding="utf-8",
    )


def save_connection(label: str, args: list[str]) -> bool:
    """Append a new connection entry to connections.json if it doesn't already exist."""
    current = load_connections()
    if any(item["args"] == args for item in current):
        return False
    current.append({"label": label, "args": args})
    write_connections(current)
    return True


def remove_connection(index: int) -> bool:
    """Remove a connection entry by index from connections.json."""
    current = load_connections()
    if not (0 <= index < len(current)):
        return False
    current.pop(index)
    write_connections(current)
    return True


def parse_countries_output(output: str) -> list[tuple[str, str]]:
    """Parse `protonvpn countries list` tabular output into (Country Name, Code) tuples."""
    countries: list[tuple[str, str]] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("Country") or stripped.startswith("---"):
            continue
        parts = re.split(r"\s{2,}", stripped)
        if len(parts) >= 2 and re.fullmatch(r"[A-Z]{2}", parts[-1].strip()):
            countries.append((parts[0].strip(), parts[-1].strip()))
    return countries


def parse_cities_output(output: str) -> list[str]:
    """Parse `protonvpn cities list <CODE>` tabular output into city names."""
    cities: list[str] = []
    for line in output.splitlines():
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith("Cities in")
            or stripped.startswith("City")
            or stripped.startswith("---")
        ):
            continue
        parts = re.split(r"\s{2,}", stripped)
        if parts and parts[0].strip():
            cities.append(parts[0].strip())
    return cities


def make_status_icon(color_hex: str) -> QIcon:
    size = 24
    pm = QPixmap(size, size)
    pm.fill(QColor(0, 0, 0, 0))

    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Outer shield/circle
    painter.setPen(QColor("#1e1e2e"))
    painter.setBrush(QColor(color_hex))
    painter.drawEllipse(2, 2, size - 4, size - 4)

    # Inner lock/dot indicator
    painter.setPen(QColor("#11111b"))
    painter.setBrush(QColor("#11111b"))
    painter.drawEllipse(8, 8, size - 16, size - 16)
    painter.end()
    return QIcon(pm)


def parse_active_proton_connection(nmcli_output: str) -> str | None:
    for line in nmcli_output.splitlines():
        if "wireguard" in line.lower() and "proton" in line.lower():
            # nmcli -t -f NAME,TYPE,DEVICE returns colon-separated fields
            parts = line.split(":")
            if parts and parts[0].strip():
                return parts[0].strip()
        # Fallback for tabular output
        match = re.search(r"(ProtonVPN\S*)", line)
        if match:
            return match.group(1)
    return None


class LocationBrowserDialog(QDialog):
    """Browse ProtonVPN countries & cities, connect immediately, and manage connections.json."""

    def __init__(self, proton_bin: str, on_connect, on_changed=None, parent=None) -> None:
        super().__init__(parent)
        self.proton_bin = proton_bin
        self.on_connect = on_connect
        self.on_changed = on_changed
        self.selected_country_name = ""
        self.selected_country_code = ""
        self._proc: QProcess | None = None

        self.setWindowTitle("ProtonVPN Locations")
        self.resize(620, 440)
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)

        # --- Tab 1: Browse Countries & Cities ---
        browse_tab = QWidget()
        browse_layout = QVBoxLayout(browse_tab)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter countries (e.g. Australia, US, Japan)...")
        self.search_input.textChanged.connect(self._filter_countries)
        browse_layout.addWidget(self.search_input)

        lists_layout = QHBoxLayout()
        left = QVBoxLayout()
        left.addWidget(QLabel("Countries"))
        self.country_list = QListWidget()
        left.addWidget(self.country_list)

        right = QVBoxLayout()
        right.addWidget(QLabel("Cities"))
        self.city_list = QListWidget()
        right.addWidget(self.city_list)

        lists_layout.addLayout(left)
        lists_layout.addLayout(right)
        browse_layout.addLayout(lists_layout)

        self.status_label = QLabel("Loading countries...")
        browse_layout.addWidget(self.status_label)

        btn_layout = QHBoxLayout()
        self.btn_connect_now = QPushButton("Connect Now")
        self.btn_add_country = QPushButton("Add Country to Menu")
        self.btn_add_city = QPushButton("Add City to Menu")
        self.btn_connect_now.setEnabled(False)
        self.btn_add_country.setEnabled(False)
        self.btn_add_city.setEnabled(False)

        btn_layout.addWidget(self.btn_connect_now)
        btn_layout.addWidget(self.btn_add_country)
        btn_layout.addWidget(self.btn_add_city)
        btn_layout.addStretch()
        browse_layout.addLayout(btn_layout)

        self.tabs.addTab(browse_tab, "Browse Locations")

        # --- Tab 2: Saved Connections ---
        saved_tab = QWidget()
        saved_layout = QVBoxLayout(saved_tab)
        saved_layout.addWidget(QLabel(f"Saved in {CONFIG_PATH}"))
        self.saved_list = QListWidget()
        saved_layout.addWidget(self.saved_list)

        saved_btns = QHBoxLayout()
        self.btn_saved_connect = QPushButton("Connect Selected")
        self.btn_saved_remove = QPushButton("Remove Selected")
        self.btn_saved_connect.setEnabled(False)
        self.btn_saved_remove.setEnabled(False)
        saved_btns.addWidget(self.btn_saved_connect)
        saved_btns.addWidget(self.btn_saved_remove)
        saved_btns.addStretch()
        saved_layout.addLayout(saved_btns)

        self.tabs.addTab(saved_tab, "Saved Connections")

        # Bottom close button
        bottom = QHBoxLayout()
        bottom.addStretch()
        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self.close)
        bottom.addWidget(self.btn_close)
        root.addLayout(bottom)

        # Signals
        self.country_list.currentItemChanged.connect(self._on_country_selected)
        self.city_list.currentItemChanged.connect(
            lambda cur, _prev: self.btn_add_city.setEnabled(cur is not None)
        )
        self.btn_connect_now.clicked.connect(self._connect_selected)
        self.btn_add_country.clicked.connect(self._add_selected_country)
        self.btn_add_city.clicked.connect(self._add_selected_city)

        self.saved_list.currentItemChanged.connect(self._on_saved_selected)
        self.btn_saved_connect.clicked.connect(self._connect_saved)
        self.btn_saved_remove.clicked.connect(self._remove_saved)

        self._refresh_saved_list()
        self._load_countries()

    def _run_cli(self, args: list[str], callback) -> None:
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.kill()
            self._proc.waitForFinished(500)
        proc = QProcess(self)
        proc.finished.connect(lambda code, _st, p=proc: self._handle_cli_done(p, code, callback))
        self._proc = proc
        proc.start(self.proton_bin, args)

    def _handle_cli_done(self, proc: QProcess, code: int, callback) -> None:
        out = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        err = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace")
        proc.deleteLater()
        if proc is self._proc:
            self._proc = None
        callback(code, out, err)

    def _load_countries(self) -> None:
        self._run_cli(["countries", "list"], self._on_countries_loaded)

    def _on_countries_loaded(self, code: int, out: str, err: str) -> None:
        if code != 0:
            self.status_label.setText(f"Failed to load countries: {(err or out).strip()[:120]}")
            return
        countries = parse_countries_output(out)
        self.country_list.clear()
        for name, iso in countries:
            self.country_list.addItem(f"{name} ({iso})")
        self._filter_countries(self.search_input.text())
        self.status_label.setText(f"Loaded {len(countries)} countries. Select one to view cities.")

    def _filter_countries(self, text: str) -> None:
        query = text.strip().lower()
        for i in range(self.country_list.count()):
            item = self.country_list.item(i)
            item.setHidden(bool(query) and query not in item.text().lower())

    def _on_country_selected(self, current, _prev) -> None:
        self.city_list.clear()
        self.btn_add_city.setEnabled(False)
        if current is None:
            self.btn_add_country.setEnabled(False)
            self.btn_connect_now.setEnabled(False)
            return
        text = current.text()
        match = re.match(r"^(.*)\s+\(([A-Z]{2})\)$", text)
        if not match:
            self.btn_add_country.setEnabled(False)
            self.btn_connect_now.setEnabled(False)
            return
        self.selected_country_name = match.group(1).strip()
        self.selected_country_code = match.group(2).strip()
        self.btn_add_country.setEnabled(True)
        self.btn_connect_now.setEnabled(True)
        self.status_label.setText(f"Loading cities for {self.selected_country_name}...")
        self._run_cli(["cities", "list", self.selected_country_code], self._on_cities_loaded)

    def _on_cities_loaded(self, code: int, out: str, err: str) -> None:
        if code != 0:
            self.status_label.setText(f"Failed to load cities: {(err or out).strip()[:120]}")
            return
        cities = parse_cities_output(out)
        self.city_list.clear()
        for city in cities:
            self.city_list.addItem(city)
        self.status_label.setText(f"{self.selected_country_name}: {len(cities)} cities found.")

    def _connect_selected(self) -> None:
        city_item = self.city_list.currentItem()
        if city_item is not None:
            self.on_connect(["connect", "--city", city_item.text().strip()])
        elif self.selected_country_code:
            self.on_connect(["connect", "--country", self.selected_country_code])

    def _add_selected_country(self) -> None:
        if not self.selected_country_code:
            return
        label = f"{self.selected_country_name} ({self.selected_country_code})"
        args = ["connect", "--country", self.selected_country_code]
        self._persist_and_notify(label, args)

    def _add_selected_city(self) -> None:
        item = self.city_list.currentItem()
        if item is None or not self.selected_country_code:
            return
        city = item.text().strip()
        label = f"{city} ({self.selected_country_code})"
        args = ["connect", "--city", city]
        self._persist_and_notify(label, args)

    def _persist_and_notify(self, label: str, args: list[str]) -> None:
        added = save_connection(label, args)
        if added:
            self.status_label.setText(f"Added '{label}' to {CONFIG_PATH.name}")
            self._refresh_saved_list()
            if self.on_changed:
                self.on_changed()
        else:
            QMessageBox.information(
                self,
                APP_NAME,
                f"A connection with args {args} is already in {CONFIG_PATH.name}.",
            )

    def _refresh_saved_list(self) -> None:
        self._saved_entries = load_connections()
        self.saved_list.clear()
        for entry in self._saved_entries:
            self.saved_list.addItem(f"{entry['label']}  —  {' '.join(entry['args'])}")
        has_sel = self.saved_list.currentRow() >= 0
        self.btn_saved_connect.setEnabled(has_sel)
        self.btn_saved_remove.setEnabled(has_sel)

    def _on_saved_selected(self, current, _prev) -> None:
        enabled = current is not None
        self.btn_saved_connect.setEnabled(enabled)
        self.btn_saved_remove.setEnabled(enabled)

    def _connect_saved(self) -> None:
        row = self.saved_list.currentRow()
        if 0 <= row < len(self._saved_entries):
            self.on_connect(list(self._saved_entries[row]["args"]))

    def _remove_saved(self) -> None:
        row = self.saved_list.currentRow()
        if remove_connection(row):
            self._refresh_saved_list()
            if self.on_changed:
                self.on_changed()


class ProtonTrayApp:
    def __init__(self, app: QApplication) -> None:
        self.app = app
        self.proton_bin = shutil.which("protonvpn") or "protonvpn"
        self.nmcli_bin = shutil.which("nmcli") or "nmcli"

        self.icon_connected = make_status_icon("#a6e3a1")     # green
        self.icon_disconnected = make_status_icon("#6c7086")  # slate
        self.icon_busy = make_status_icon("#f9e2af")          # amber

        self.tray = QSystemTrayIcon(self.icon_disconnected, parent=app)
        self.tray.setToolTip("ProtonVPN: Disconnected")
        self.tray.activated.connect(self._on_tray_activated)

        self.menu = QMenu()
        self.status_action = QAction("Status: Disconnected", self.menu)
        self.status_action.setEnabled(False)
        self.menu.addAction(self.status_action)
        self.menu.addSeparator()

        # Dynamic connection actions inserted before Disconnect
        self.connect_actions: list[QAction] = []
        self.act_disconnect = QAction("Disconnect", self.menu)
        self.act_browse = QAction("Browse Countries / Cities...", self.menu)
        self.act_refresh = QAction("Refresh Status", self.menu)
        self.act_quit = QAction("Quit Tray", self.menu)

        self.act_disconnect.triggered.connect(lambda: self.run_proton(["disconnect"]))
        self.act_browse.triggered.connect(self.open_location_browser)
        self.act_refresh.triggered.connect(self.refresh_status)
        self.act_quit.triggered.connect(self.app.quit)

        self.menu.addAction(self.act_disconnect)
        self.menu.addSeparator()
        self.menu.addAction(self.act_browse)
        self.menu.addAction(self.act_refresh)
        self.menu.addAction(self.act_quit)

        self.menu.aboutToShow.connect(self.rebuild_connection_menu)
        self.is_busy = False
        self.browser_dialog: LocationBrowserDialog | None = None
        self.rebuild_connection_menu()

        self.tray.setContextMenu(self.menu)
        self.tray.show()

        self.cmd_proc: QProcess | None = None
        self.poll_proc: QProcess | None = None

        self.timer = QTimer(app)
        self.timer.setInterval(POLL_INTERVAL_MS)
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start()

        self.refresh_status()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.open_location_browser()

    def open_location_browser(self) -> None:
        if self.browser_dialog is None:
            self.browser_dialog = LocationBrowserDialog(
                self.proton_bin,
                on_connect=self.run_proton,
                on_changed=self.rebuild_connection_menu,
            )
        else:
            self.browser_dialog._refresh_saved_list()
        self.browser_dialog.show()
        self.browser_dialog.raise_()
        self.browser_dialog.activateWindow()

    def rebuild_connection_menu(self) -> None:
        for action in self.connect_actions:
            self.menu.removeAction(action)
            action.deleteLater()
        self.connect_actions.clear()

        for entry in load_connections():
            label = f"Connect: {entry['label']}"
            args = list(entry["args"])
            act = QAction(label, self.menu)
            act.setEnabled(not self.is_busy)
            act.triggered.connect(lambda _checked=False, a=args: self.run_proton(a))
            self.menu.insertAction(self.act_disconnect, act)
            self.connect_actions.append(act)

    def set_busy(self, busy: bool, label: str = "Working...") -> None:
        self.is_busy = busy
        for act in (*self.connect_actions, self.act_disconnect):
            act.setEnabled(not busy)
        if busy:
            self.tray.setIcon(self.icon_busy)
            self.status_action.setText(f"Status: {label}")
            self.tray.setToolTip(f"ProtonVPN: {label}")

    def run_proton(self, args: list[str]) -> None:
        if self.cmd_proc is not None and self.cmd_proc.state() != QProcess.ProcessState.NotRunning:
            return

        label = "Disconnecting..." if args == ["disconnect"] else f"Connecting ({' '.join(args[1:]) or 'fastest'})..."
        self.set_busy(True, label)

        proc = QProcess(self.app)
        proc.finished.connect(lambda code, _status, p=proc: self._on_cmd_finished(p, code))
        self.cmd_proc = proc
        proc.start(self.proton_bin, args)

    def _on_cmd_finished(self, proc: QProcess, exit_code: int) -> None:
        stdout = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace").strip()
        stderr = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace").strip()
        proc.deleteLater()
        self.cmd_proc = None

        if exit_code != 0 and self.tray.supportsMessages():
            msg = stderr or stdout or f"Exited with code {exit_code}"
            self.tray.showMessage(APP_NAME, msg[:240], QSystemTrayIcon.MessageIcon.Warning, 4000)

        self.refresh_status()

    def refresh_status(self) -> None:
        if self.cmd_proc is not None and self.cmd_proc.state() != QProcess.ProcessState.NotRunning:
            return
        if self.poll_proc is not None and self.poll_proc.state() != QProcess.ProcessState.NotRunning:
            return

        proc = QProcess(self.app)
        proc.finished.connect(lambda _code, _status, p=proc: self._on_poll_finished(p))
        self.poll_proc = proc
        proc.start(self.nmcli_bin, ["-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"])

    def _on_poll_finished(self, proc: QProcess) -> None:
        out = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        proc.deleteLater()
        self.poll_proc = None

        active = parse_active_proton_connection(out)
        self.set_busy(False)

        if active:
            self.tray.setIcon(self.icon_connected)
            self.status_action.setText(f"Active: {active}")
            self.tray.setToolTip(f"ProtonVPN: {active}")
        else:
            self.tray.setIcon(self.icon_disconnected)
            self.status_action.setText("Status: Disconnected")
            self.tray.setToolTip("ProtonVPN: Disconnected")


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("System tray is not available on this desktop.", file=sys.stderr)
        return 1

    if ICON_PATH.exists():
        app.setWindowIcon(QIcon(str(ICON_PATH)))

    _tray = ProtonTrayApp(app)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
