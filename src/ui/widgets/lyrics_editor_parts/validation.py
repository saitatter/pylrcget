"""Validation messages, invalid rows and automatic fixes."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor

from core.lyrics_validator import (
    LyricsValidationProblem,
    autofix_plain_lyrics,
    autofix_synced_lyrics,
    validate_plain_lyrics,
    validate_synced_lyrics,
)
from ui.widgets.lyrics_editor_parts.columns import TEXT_COLUMN, TIME_COLUMN


class ValidationMixin:
    """Validation messages, invalid rows and automatic fixes."""

    def _set_validation_message(self, message: str, *, state: str = "idle"):
        self.validation_hint.setText(message)
        self.validation_hint.setProperty("validationState", state if message else "")
        if message and self._validation_problems:
            self.validation_hint.setCursor(Qt.CursorShape.PointingHandCursor)
            self.validation_hint.setToolTip("Click to jump to the first validation issue.")
        else:
            self.validation_hint.unsetCursor()
            self.validation_hint.setToolTip("")
        self.validation_hint.style().unpolish(self.validation_hint)
        self.validation_hint.style().polish(self.validation_hint)
        self.validation_hint.update()
        self.validation_hint.setVisible(bool(message))

    def _set_validation_badge(self, text: str, *, state: str = "") -> None:
        self.validation_badge.setText(text)
        self.validation_badge.setProperty("validationState", state if text else "")
        self.validation_badge.style().unpolish(self.validation_badge)
        self.validation_badge.style().polish(self.validation_badge)
        self.validation_badge.update()
        self.validation_badge.setVisible(bool(text))

    def _validate_current_lyrics(self, *, show_success: bool = False) -> bool:
        if self.stack.currentWidget() is self.table:
            problems = self._timestamp_problems() + validate_synced_lyrics(self._take_snapshot())
        elif self.stack.currentWidget() is self.plain:
            problems = validate_plain_lyrics(self.plain.toPlainText() or "")
        else:
            problems = []

        self._validation_problems = problems
        self._lint_rows = {problem.line - 1 for problem in problems if problem.line > 0}
        self._row_validation_messages = self._validation_messages_by_row(problems)
        can_autofix = any(problem.fixable for problem in problems)
        self.btn_autofix.setVisible(bool(problems))
        self.btn_autofix.setEnabled(can_autofix)

        if problems:
            self._set_validation_message(self._format_validation_message(problems), state="error")
            issue_word = "issue" if len(problems) == 1 else "issues"
            self._set_validation_badge(f"{len(problems)} {issue_word}", state="error")
        elif show_success:
            self._set_validation_message("Lyrics validation passed.", state="success")
            self._set_validation_badge("Valid", state="success")
        else:
            self._set_validation_message("")
            if self.stack.currentWidget() in {self.table, self.plain}:
                self._set_validation_badge("Valid", state="success")
            else:
                self._set_validation_badge("")

        self._update_save_enabled()
        self._update_publish_enabled()
        if self.stack.currentWidget() is self.table:
            self._refresh_row_styles()
        return not problems

    @staticmethod
    def _validation_messages_by_row(problems: list[LyricsValidationProblem]) -> dict[int, list[str]]:
        messages: dict[int, list[str]] = {}
        for problem in problems:
            if problem.line <= 0:
                continue
            messages.setdefault(problem.line - 1, []).append(problem.message)
        return messages

    def _row_validation_tooltip(self, row: int) -> str:
        messages = self._row_validation_messages.get(row, [])
        if not messages:
            return ""
        return "\n".join(messages)

    def _jump_to_first_validation_problem(self) -> None:
        first_problem = next((problem for problem in self._validation_problems if problem.line > 0), None)
        if first_problem is None:
            return
        row = max(0, first_problem.line - 1)

        if self.stack.currentWidget() is self.table:
            if row >= self.table.rowCount():
                return
            column = self._validation_problem_column(first_problem)
            target = self.table.item(row, column) or self.table.item(row, TEXT_COLUMN)
            self.table.setFocus()
            self.table.selectRow(row)
            self.table.setCurrentCell(row, column)
            if target is not None:
                self.table.scrollToItem(target, self.table.ScrollHint.PositionAtCenter)
            return

        if self.stack.currentWidget() is self.plain:
            block = self.plain.document().findBlockByNumber(row)
            if not block.isValid():
                return
            cursor = QTextCursor(block)
            self.plain.setTextCursor(cursor)
            self.plain.setFocus()
            self.plain.ensureCursorVisible()

    @staticmethod
    def _validation_problem_column(problem: LyricsValidationProblem) -> int:
        message = problem.message.lower()
        if "timestamp" in message or "monotonically" in message:
            return TIME_COLUMN
        return TEXT_COLUMN

    def _timestamp_problems(self) -> list[LyricsValidationProblem]:
        return [
            LyricsValidationProblem(
                line=row + 1,
                message="Timestamp must use mm:ss, mm:ss.xx or mm:ss.xxx.",
            )
            for row in sorted(self._invalid_rows)
        ]

    @staticmethod
    def _format_validation_message(problems: list[LyricsValidationProblem]) -> str:
        head = problems[:3]
        lines = [f"Line {problem.line}: {problem.message}" for problem in head]
        if len(problems) > len(head):
            lines.append(f"...and {len(problems) - len(head)} more issue(s).")
        return "\n".join(lines)

    def _autofix_validation_problems(self) -> None:
        if not any(problem.fixable for problem in self._validation_problems):
            return

        if self.stack.currentWidget() is self.table:
            self._push_undo()
            self._restore_snapshot(autofix_synced_lyrics(self._take_snapshot()))
        elif self.stack.currentWidget() is self.plain:
            fixed = autofix_plain_lyrics(self.plain.toPlainText() or "")
            if fixed == (self.plain.toPlainText() or ""):
                return
            self.plain.setPlainText(fixed)
        else:
            return

        if self._validate_current_lyrics(show_success=True):
            self._set_validation_message("Autofix applied. Lyrics validation passed.", state="success")
        else:
            self._set_validation_message(
                "Autofix applied. Some issues still need manual changes:\n"
                + self._format_validation_message(self._validation_problems),
                state="error",
            )
        self._refresh_row_styles()
        self._emit_dirty_draft_changed()
