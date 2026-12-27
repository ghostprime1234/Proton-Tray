from __future__ import annotations

import os

from PyQt6.QtWidgets import QApplication
import pytest


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app
