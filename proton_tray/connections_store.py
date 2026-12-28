from __future__ import annotations

from importlib.resources import files
import json
import os
from pathlib import Path
import tempfile
from typing import Any


def connections_config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "proton-tray" / "connections.json"


def entry_label(entry: dict[str, Any]) -> str:
    """Return the canonical label for a connection or legacy profile entry."""
    label = str(entry.get("label") or "").strip()
    if label:
        return label
    return str(entry.get("name") or "").strip()


def normalize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Normalize a connection/profile entry to prefer `label` while preserving metadata."""
    normalized = dict(entry)
    label = entry_label(normalized)
    if label:
        normalized["label"] = label
    normalized.pop("name", None)

    raw_args = normalized.get("args")
    if isinstance(raw_args, list):
        cleaned = [str(arg).strip() for arg in raw_args if str(arg).strip()]
        if cleaned:
            normalized["args"] = cleaned
        else:
            normalized.pop("args", None)

    return normalized


def _extract_entries(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract raw dict entries from primary `connections` and legacy `profiles` keys."""
    entries: list[dict[str, Any]] = []
    seen_labels: set[str] = set()

    for key in ("connections", "profiles"):
        raw = data.get(key)
        if not isinstance(raw, list):
            continue
        for item in raw:
            if not isinstance(item, dict):
                continue
            label = entry_label(item)
            if label:
                if label in seen_labels:
                    continue
                seen_labels.add(label)
            entries.append(item)

    return entries


def extract_entries(data: Any) -> list[dict[str, Any]]:
    """Return normalized connection entries from a connections/profiles payload."""
    if not isinstance(data, dict):
        return []
    return [normalize_entry(entry) for entry in _extract_entries(data)]


def normalize_connections_data(data: Any) -> dict[str, Any]:
    """Normalize loaded or in-memory data into the canonical `{"connections": [...]}` schema."""
    if not isinstance(data, dict):
        return {"connections": []}

    normalized = {k: v for k, v in data.items() if k not in ("connections", "profiles")}
    normalized["connections"] = extract_entries(data)
    return normalized


def _load_bundled_seed() -> dict[str, Any] | None:
    try:
        resource = files("proton_tray").joinpath("data/connections.json")
        if resource.is_file():
            return json.loads(resource.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError, TypeError):
        return None
    return None


def load_connections(
    seed_path: Path | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    target = path or connections_config_path()
    if target.is_file():
        raw = json.loads(target.read_text(encoding="utf-8"))
        return normalize_connections_data(raw)

    if seed_path is not None:
        if seed_path.is_file():
            raw = json.loads(seed_path.read_text(encoding="utf-8"))
            return normalize_connections_data(raw)
        return {"connections": []}

    bundled = _load_bundled_seed()
    if bundled is not None:
        return normalize_connections_data(bundled)

    return {"connections": []}


def save_connections(data: dict[str, Any], path: Path | None = None) -> Path:
    cfg_path = path or connections_config_path()
    target = cfg_path.resolve() if cfg_path.is_symlink() else cfg_path
    target.parent.mkdir(parents=True, exist_ok=True)
    normalized = normalize_connections_data(data)

    fd, tmp_name = tempfile.mkstemp(prefix=".connections-", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(normalized, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return target
