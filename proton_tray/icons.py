from __future__ import annotations

from contextlib import ExitStack
from importlib.resources import as_file, files
import logging

from PyQt6.QtGui import QIcon

logger = logging.getLogger(__name__)

_ICON_CANDIDATES = (
    "assets/proton-tray.svg",
    "assets/proton-tray.png",
)


def load_tray_icon(
    theme_fallback: str = "network-vpn",
    stack: ExitStack | None = None,
) -> QIcon:
    """Load the bundled tray icon via importlib.resources, falling back to a theme icon."""
    package_root = files("proton_tray")

    for rel_path in _ICON_CANDIDATES:
        resource = package_root.joinpath(rel_path)
        if not resource.is_file():
            continue

        try:
            if stack is not None:
                path = stack.enter_context(as_file(resource))
                icon = QIcon(str(path))
            else:
                with as_file(resource) as path:
                    icon = QIcon(str(path))

            if not icon.isNull():
                return icon
        except (FileNotFoundError, OSError, TypeError) as exc:
            logger.warning("Failed loading bundled icon %s: %s", rel_path, exc)

    fallback = QIcon.fromTheme(theme_fallback)
    if fallback.isNull():
        logger.warning("Theme fallback icon %r is also null; tray may have no icon", theme_fallback)
    return fallback