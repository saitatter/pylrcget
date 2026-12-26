"""The Space shortcut follows keyboard focus for as long as its window exists."""

from __future__ import annotations

import shiboken6
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import QWidget

from tests.test_support import qt_app
from ui.main_window_parts.preferences import update_play_pause_shortcut


def test_focus_change_after_the_window_is_destroyed_is_ignored():
    qt_app()
    window = QWidget()
    shortcut = QShortcut(window)
    window._global_shortcuts = {"play_pause": shortcut}
    update_play_pause_shortcut(window)
    assert shortcut.isEnabled()

    shiboken6.delete(shortcut)
    update_play_pause_shortcut(window)
