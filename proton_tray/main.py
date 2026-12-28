from __future__ import annotations

from contextlib import ExitStack
import sys

from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

from proton_tray.icons import load_tray_icon
from proton_tray.settings_store import load_settings
from proton_tray.single_instance import (
    acquire_single_instance,
    attach_peer_handler,
    release_single_instance,
)
from proton_tray.tray import APP_NAME, ProtonTrayApp


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("proton-tray")
    app.setQuitOnLastWindowClosed(False)

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("System tray is not available on this desktop.", file=sys.stderr)
        return 1

    guard = acquire_single_instance()
    if guard is None:
        return 0

    with ExitStack() as stack:
        app.aboutToQuit.connect(stack.close)
        app_icon = load_tray_icon(stack=stack)
        if not app_icon.isNull():
            app.setWindowIcon(app_icon)

    tray_settings = load_settings()
    tray = ProtonTrayApp(
        app=app,
        instance_guard=guard,
        tray_settings=tray_settings,
    )

    def _on_peer_command(command: str) -> None:
        if command == "raise":
            tray.present_primary_ui()
        elif command == "settings":
            tray.open_settings()

    attach_peer_handler(guard, _on_peer_command)
    app.aboutToQuit.connect(lambda: release_single_instance(guard))

    try:
        return app.exec()
    finally:
        tray.close()
        release_single_instance(guard)


if __name__ == "__main__":
    raise SystemExit(main())
