from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile
from typing import Any

DEFAULT_POLL_INTERVAL_MS = 5000
MIN_POLL_INTERVAL_MS = 1000
MAX_POLL_INTERVAL_MS = 60_000


def settings_config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "proton-tray" / "settings.json"


def clamp_poll_interval(value: Any) -> int:
    if isinstance(value, bool):
        return DEFAULT_POLL_INTERVAL_MS
    try:
        interval = int(value)
    except (TypeError, ValueError):
        return DEFAULT_POLL_INTERVAL_MS
    return max(MIN_POLL_INTERVAL_MS, min(MAX_POLL_INTERVAL_MS, interval))


_clamp_poll_interval = clamp_poll_interval


@dataclass(slots=True)
class TraySettings:
    version: int = 1
    last_connected_label: str | None = None
    poll_interval_ms: int = DEFAULT_POLL_INTERVAL_MS
    notifications_enabled: bool = True
    disconnect_on_quit: bool = False

    def __post_init__(self) -> None:
        self.version = 1
        if isinstance(self.last_connected_label, str):
            cleaned = self.last_connected_label.strip()
            self.last_connected_label = cleaned or None
        else:
            self.last_connected_label = None
        self.poll_interval_ms = clamp_poll_interval(self.poll_interval_ms)
        self.notifications_enabled = bool(self.notifications_enabled)
        self.disconnect_on_quit = bool(self.disconnect_on_quit)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "last_connected_label": self.last_connected_label,
            "poll_interval_ms": self.poll_interval_ms,
            "notifications_enabled": self.notifications_enabled,
            "disconnect_on_quit": self.disconnect_on_quit,
        }


def load_settings(path: Path | None = None) -> TraySettings:
    cfg_path = path or settings_config_path()
    if not cfg_path.is_file():
        return TraySettings()

    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return TraySettings()

    if not isinstance(raw, dict):
        return TraySettings()

    raw_label = raw.get("last_connected_label")
    label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else None

    raw_notif = raw.get("notifications_enabled")
    notifications_enabled = raw_notif if isinstance(raw_notif, bool) else True

    raw_disconnect_on_quit = raw.get("disconnect_on_quit")
    disconnect_on_quit = (
        raw_disconnect_on_quit if isinstance(raw_disconnect_on_quit, bool) else False
    )

    return TraySettings(
        version=1,
        last_connected_label=label,
        poll_interval_ms=clamp_poll_interval(raw.get("poll_interval_ms")),
        notifications_enabled=notifications_enabled,
        disconnect_on_quit=disconnect_on_quit,
    )


def save_settings(settings: TraySettings, path: Path | None = None) -> Path:
    cfg_path = path or settings_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)

    payload = TraySettings(
        version=1,
        last_connected_label=settings.last_connected_label,
        poll_interval_ms=settings.poll_interval_ms,
        notifications_enabled=settings.notifications_enabled,
        disconnect_on_quit=settings.disconnect_on_quit,
    ).to_dict()

    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=cfg_path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, cfg_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return cfg_path
