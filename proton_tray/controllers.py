from __future__ import annotations

import json
import logging
from pathlib import Path
import re
from typing import Any

from PyQt6.QtCore import QObject, QProcess, pyqtSignal

from proton_tray.config_cli import DEFAULT_CLI_CONFIG, parse_protonvpn_config
from proton_tray.connections_store import (
    connections_config_path,
    entry_label,
    extract_entries,
    load_connections,
    normalize_connections_data,
    normalize_entry,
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
        self._explicit_connections_path = connections_path
        self.seed_path = seed_path
        self._connected = False
        self._busy = False
        self._proc: QProcess | None = None
        self._pending_commands: list[list[str]] = []
        self._connections: dict[str, Any] = {"connections": []}
        self.reload_connections()

    @property
    def connections_path(self) -> Path:
        return self._explicit_connections_path or connections_config_path()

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
            data = load_connections(
                seed_path=self.seed_path,
                path=self._explicit_connections_path,
            )
        except (OSError, json.JSONDecodeError) as exc:
            msg = f"Failed to load {self.connections_path}: {exc}"
            logger.warning(msg)
            self.error_occurred.emit(msg)
            return self._connections

        self._connections = normalize_connections_data(data)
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
        proc.start(self.proton_bin, ["config", "list"])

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
            msg = err or f"protonvpn config list exited with code {exit_code}."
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

    def shutdown(self) -> None:
        """Stop any in-flight CLI process safely during application teardown."""
        self._pending_commands.clear()
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.blockSignals(True)
                if proc.state() != QProcess.ProcessState.NotRunning:
                    proc.kill()
                    proc.waitForFinished(500)
                proc.deleteLater()
            except RuntimeError:
                pass
        self._set_busy(False)

    def save_connections_data(self, data: dict[str, Any]) -> bool:
        normalized = normalize_connections_data(data)
        try:
            save_connections(normalized, path=self._explicit_connections_path)
        except (OSError, TypeError, ValueError) as exc:
            msg = f"Failed to save {self.connections_path}: {exc}"
            logger.warning(msg)
            self.error_occurred.emit(msg)
            return False

        self._connections = normalized
        self.connections_changed.emit(self._connections)
        return True

    def upsert_profile(self, profile: dict[str, Any]) -> bool:
        if not isinstance(profile, dict):
            return False
        normalized_profile = normalize_entry(profile)
        target_label = entry_label(normalized_profile)
        if not target_label:
            return False

        updated: list[dict[str, Any]] = []
        replaced = False
        for existing in extract_entries(self._connections):
            if entry_label(existing) == target_label:
                if not replaced:
                    updated.append(normalized_profile)
                    replaced = True
            else:
                updated.append(existing)
        if not replaced:
            updated.append(normalized_profile)

        next_data = {
            k: v
            for k, v in self._connections.items()
            if k not in ("connections", "profiles")
        }
        next_data["connections"] = updated
        return self.save_connections_data(next_data)

    def remove_profile(self, name: str) -> bool:
        target = str(name or "").strip()
        if not target:
            return False

        existing = extract_entries(self._connections)
        filtered = [p for p in existing if entry_label(p) != target]
        if len(filtered) == len(existing):
            return False

        next_data = {
            k: v
            for k, v in self._connections.items()
            if k not in ("connections", "profiles")
        }
        next_data["connections"] = filtered
        return self.save_connections_data(next_data)


def profile_to_cli_args(profile: dict[str, Any]) -> list[str]:
    """Convert a saved profile entry into `protonvpn` CLI arguments."""
    raw_args = profile.get("args")
    if isinstance(raw_args, list):
        cleaned = [str(a).strip() for a in raw_args if str(a).strip()]
        if cleaned:
            return cleaned

    city = str(profile.get("city") or "").strip()
    if city:
        return ["connect", "--city", city]

    country = str(profile.get("country") or "").strip()
    if country:
        return ["connect", "--country", country]

    server = str(profile.get("server") or "").strip()
    if server:
        return ["connect", server]

    return ["connect"]


GLOBAL_FASTEST_COUNTRY = "Fastest (Global)"
FASTEST_CITY_OPTION = "Fastest / Any"

COMMON_VPN_LOCATIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "Australia": ("AU", ("Sydney", "Melbourne", "Brisbane", "Perth", "Adelaide")),
    "Brazil": ("BR", ("Sao Paulo",)),
    "Canada": ("CA", ("Toronto", "Montreal", "Vancouver")),
    "France": ("FR", ("Paris", "Marseille")),
    "Germany": ("DE", ("Frankfurt", "Berlin")),
    "Ireland": ("IE", ("Dublin",)),
    "Italy": ("IT", ("Milan", "Rome")),
    "Japan": ("JP", ("Tokyo", "Osaka")),
    "Netherlands": ("NL", ("Amsterdam",)),
    "New Zealand": ("NZ", ("Auckland",)),
    "Norway": ("NO", ("Oslo",)),
    "Singapore": ("SG", ("Singapore",)),
    "South Korea": ("KR", ("Seoul",)),
    "Spain": ("ES", ("Madrid", "Barcelona")),
    "Sweden": ("SE", ("Stockholm",)),
    "Switzerland": ("CH", ("Zurich", "Geneva")),
    "United Kingdom": ("UK", ("London", "Manchester")),
    "United States": (
        "US",
        ("Los Angeles", "New York", "Chicago", "Dallas", "Miami", "San Jose", "Seattle"),
    ),
}

_LABEL_CODE_RE = re.compile(r"\(([A-Za-z]{2})\)\s*$")


def _extract_flag_value(args: list[str], flag: str) -> str:
    for idx, token in enumerate(args):
        if token == flag and idx + 1 < len(args):
            return args[idx + 1].strip()
        if token.startswith(f"{flag}="):
            return token.split("=", 1)[1].strip()
    return ""


def _append_unique_ci(items: list[str], value: str) -> None:
    cleaned = value.strip()
    if not cleaned:
        return
    lower = cleaned.lower()
    if not any(existing.lower() == lower for existing in items):
        items.append(cleaned)


def build_location_catalog(
    connections_data: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build a Country -> {code, cities} catalog seeded from defaults and saved connections."""
    catalog: dict[str, dict[str, Any]] = {
        GLOBAL_FASTEST_COUNTRY: {"code": "", "cities": []},
    }
    code_to_country: dict[str, str] = {}
    city_to_country: dict[str, str] = {}

    for country in sorted(COMMON_VPN_LOCATIONS):
        code, cities = COMMON_VPN_LOCATIONS[country]
        city_list = list(cities)
        catalog[country] = {"code": code, "cities": city_list}
        code_to_country[code.upper()] = country
        for city in city_list:
            city_to_country[city.lower()] = country

    if connections_data:
        for entry in extract_entries(connections_data):
            label = entry_label(entry)
            args = profile_to_cli_args(entry)
            city = _extract_flag_value(args, "--city") or str(entry.get("city") or "").strip()
            country_arg = (
                _extract_flag_value(args, "--country") or str(entry.get("country") or "").strip()
            )

            code_match = _LABEL_CODE_RE.search(label)
            label_code = code_match.group(1).upper() if code_match else ""

            target_country = ""
            if country_arg:
                upper_arg = country_arg.upper()
                if upper_arg in code_to_country:
                    target_country = code_to_country[upper_arg]
                elif country_arg in catalog:
                    target_country = country_arg
                else:
                    clean_name = _LABEL_CODE_RE.sub("", label).strip() or country_arg
                    code = upper_arg if len(upper_arg) == 2 and upper_arg.isalpha() else label_code
                    target_country = clean_name
                    catalog.setdefault(target_country, {"code": code, "cities": []})
                    if code:
                        code_to_country.setdefault(code, target_country)

            if city:
                if not target_country and label_code and label_code in code_to_country:
                    target_country = code_to_country[label_code]
                if not target_country and city.lower() in city_to_country:
                    target_country = city_to_country[city.lower()]
                if not target_country:
                    target_country = label_code or "Other"
                    catalog.setdefault(target_country, {"code": label_code, "cities": []})
                    if label_code:
                        code_to_country.setdefault(label_code, target_country)

                _append_unique_ci(catalog[target_country]["cities"], city)
                city_to_country.setdefault(city.lower(), target_country)

    return catalog


def build_location_profile(
    country: str,
    city: str = FASTEST_CITY_OPTION,
    country_code: str = "",
) -> dict[str, Any]:
    """Build a canonical connection profile dict from Country and City browser selections."""
    country_clean = country.strip()
    city_clean = city.strip()
    code = country_code.strip().upper()

    if not country_clean or country_clean == GLOBAL_FASTEST_COUNTRY:
        return {"label": "Fastest", "args": ["connect"]}

    if not city_clean or city_clean == FASTEST_CITY_OPTION:
        target = code or country_clean
        label = f"{country_clean} ({code})" if code and not country_clean.endswith(f"({code})") else country_clean
        return {"label": label, "args": ["connect", "--country", target]}

    label = f"{city_clean} ({code})" if code else city_clean
    return {"label": label, "args": ["connect", "--city", city_clean]}
