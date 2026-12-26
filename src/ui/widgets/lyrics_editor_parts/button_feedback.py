"""Temporary results shown on the editor buttons."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QPushButton


class ButtonFeedbackMixin:
    """Temporary results shown on the editor buttons."""

    def set_save_feedback(self, state: str, message: str | None = None) -> None:
        self._set_button_feedback(self.btn_save, state, message)

    def set_sync_others_feedback(self, state: str, message: str | None = None) -> None:
        self._set_button_feedback(self.btn_sync_others, state, message)

    def set_publish_feedback(self, *, is_synced: bool, state: str, message: str | None = None) -> None:
        button = self.btn_publish_synced if is_synced else self.btn_publish_plain
        self._set_button_feedback(button, state, message)

    def set_export_feedback(self, state: str, message: str | None = None) -> None:
        self._set_button_feedback(self.btn_export_files, state, message)

    def _set_button_feedback(self, button: QPushButton, state: str, message: str | None = None) -> None:
        default_text = self._default_button_text.get(button, button.text())
        text = message or {
            "loading": "Working...",
            "success": "Done",
            "error": "Try Again",
        }.get(state, default_text)

        button.setText(text)
        button.setProperty("actionState", state if state != "idle" else "")
        button.style().unpolish(button)
        button.style().polish(button)
        button.update()
        button.setEnabled(state != "loading")

        if state in {"success", "error"}:
            QTimer.singleShot(1800, lambda b=button, t=default_text: self._reset_button_feedback(b, t))

    def _reset_button_feedback(self, button: QPushButton, default_text: str) -> None:
        button.setText(default_text)
        button.setProperty("actionState", "")
        button.style().unpolish(button)
        button.style().polish(button)
        button.update()
        if button is self.btn_save or button is self.btn_sync_others:
            self._update_save_enabled()
        elif button is self.btn_export_files:
            button.setEnabled(self.stack.currentWidget() in {self.table, self.plain})
        elif button is self.btn_publish_synced or button is self.btn_publish_plain:
            self._update_publish_enabled()
