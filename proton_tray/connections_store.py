from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any


def connections_config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "proton-tray" / "connections.json"


def load_connections(seed_path: Path | None = None) -> dict[str, Any]:
    path = connections_config_path()
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))

    if seed_path is not None and seed_path.is_file():
        return json.loads(seed_path.read_text(encoding="utf-8"))

    return {"profiles": []}


def save_connections(data: dict[str, Any]) -> Path:
    path = connections_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(prefix=".connections-", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return path