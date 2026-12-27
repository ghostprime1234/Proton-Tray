from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal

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
        self._connections: dict[str, Any] = {"profiles": []}
        self.reload_connections()

    @property
    def is_connected(self) -> bool:
        return self._connected

    def set_connected(self, connected: bool) -> None:
        self._connected = connected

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