# ui/lyrics_view.py
from __future__ import annotations

import logging
from bisect import bisect_right

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.lyrics_validator import (
    LyricsValidationProblem,
)
from core.utils import (
    ms_to_ts as _ms_to_ts,
)
from core.utils import (
    parse_lrc,
)
from ui.hotkeys import HOTKEY_SPECS, effective_hotkey_text
from ui.spacing import SPACE_2, SPACE_3, set_layout_spacing
from ui.style_loader import load_stylesheet
from ui.theme_colors import theme_color
from ui.widgets.lyrics_editor_parts import hotkeys as lyrics_editor_hotkeys
from ui.widgets.lyrics_editor_parts.button_feedback import ButtonFeedbackMixin
from ui.widgets.lyrics_editor_parts.columns import (
    LINE_NUMBER_COLUMN,
    LINE_NUMBER_HEADER_WIDTH,
    TEXT_COLUMN,
    TIME_COLUMN,
    TIMESTAMP_MS_ROLE,
    TIMESTAMP_VALID_ROLE,
)
from ui.widgets.lyrics_editor_parts.layout import (
    SHIFT_SPIN_MIN_WIDTH,
    EditorLayoutMixin,
)
from ui.widgets.lyrics_editor_parts.synced_lines import SyncedLinesMixin
from ui.widgets.lyrics_editor_parts.validation import ValidationMixin

logger = logging.getLogger(__name__)


class LyricsEditorWidget(
    EditorLayoutMixin,
    ValidationMixin,
    SyncedLinesMixin,
    ButtonFeedbackMixin,
    QWidget,
):
    """
    Right-side lyrics panel:
      - Synced editor: table (Time | Text), editable
      - Plain editor: QTextEdit
      - None/instrumental: message

    Features:
      - click row -> seek
      - snap selected row time to current playback time
      - highlight current row while playing
      - add/delete row
      - save -> emits (lrc_text, plain_text)
    """
    seekRequested = Signal(int)          # ms
    publishSyncedRequested = Signal()
    publishPlainRequested = Signal()
    saveRequested = Signal(str, str)     # lrc_text, plain_text
    propagateRequested = Signal(str, str)  # lrc_text, plain_text
    dirtyDraftChanged = Signal(str, str)  # lrc_text, plain_text
    discardDraftRequested = Signal()
    autoSyncRequested = Signal()
    downloadRequested = Signal()
    searchRequested = Signal()
    exportFilesRequested = Signal()
    clearLyricsRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)

        self._ui_scale: float = 1.0
        self._current_pos_ms: int = 0
        self._times: list[int] = []
        self._current_index: int = -1
        self._invalid_rows: set[int] = set()
        self._lint_rows: set[int] = set()
        self._row_validation_messages: dict[int, list[str]] = {}
        self._validation_problems: list[LyricsValidationProblem] = []
        self._default_button_text: dict[QPushButton, str] = {}
        self._publish_synced_available = False
        self._publish_plain_available = False
        self._loading_track = False
        self._has_dirty_draft = False
        self._reaction_delay_ms: int = 0
        self._current_position_provider = None
        self._saved_lrc: str = ""
        self._saved_txt: str = ""

        # Snapshot-based undo/redo for the synced table editor
        self._undo_stack: list[list[tuple[int, str]]] = []
        self._redo_stack: list[list[tuple[int, str]]] = []

        root = QVBoxLayout(self)
        set_layout_spacing(root, margins=(SPACE_3, 6, SPACE_3, SPACE_3), spacing=SPACE_2)

        self._build_header(root)
        self._build_editors(root)
        self._build_shortcuts()

        self._default_button_text = {
            self.btn_save: "Save",
            self.btn_sync_others: "Sync to Others",
            self.btn_export_files: "Export Files",
            self.btn_publish_synced: "Publish Synced",
            self.btn_publish_plain: "Publish Plain",
            self.btn_clear_lyrics: "Clear Lyrics",
        }

        self._apply_styles()
        self._sync_header_height()
        self.show_none("Choose a track to review or edit its lyrics.")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_header_height()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_header_height()

    def refresh_layout(self) -> None:
        self._sync_header_height()
        for widget in (self, self.header_widget, self.stack, self.empty_state):
            layout = widget.layout()
            if layout is None:
                continue
            layout.invalidate()
            layout.activate()
        self.empty_state.updateGeometry()
        self.updateGeometry()
        self.update()

    @property
    def lyrics_hotkeys(self) -> dict[str, str]:
        return {
            action: effective_hotkey_text(binding, HOTKEY_SPECS[action])
            for action, binding in self._lyrics_hotkeys.items()
        }

    def set_ui_scale(self, scale: float) -> None:
        self._ui_scale = max(0.85, min(1.5, float(scale or 1.0)))
        self.shift_spin.setMinimumWidth(round(SHIFT_SPIN_MIN_WIDTH * self._ui_scale))
        self.table.setColumnWidth(TIME_COLUMN, round(95 * self._ui_scale))
        self.table.setColumnWidth(LINE_NUMBER_COLUMN, round(LINE_NUMBER_HEADER_WIDTH * self._ui_scale))
        self.table.verticalHeader().setDefaultSectionSize(round(30 * self._ui_scale))

    def set_hotkey_bindings(self, bindings: dict[str, dict[str, object]] | None) -> None:
        lyrics_editor_hotkeys.set_hotkey_bindings(self, bindings)

    def _replace_action_shortcuts(self, primary_attr: str, secondary_attr: str, key: str, callback) -> None:
        lyrics_editor_hotkeys.replace_action_shortcuts(self, primary_attr, secondary_attr, key, callback)

    def _replace_shortcut(self, attr_name: str, key: str | None, callback) -> None:
        lyrics_editor_hotkeys.replace_shortcut(self, attr_name, key, callback)

    @staticmethod
    def _shortcut_variants(key: str) -> tuple[str, str | None]:
        return lyrics_editor_hotkeys.shortcut_variants(key)

    def eventFilter(self, watched, event):
        if (
            watched is self.validation_hint
            and event.type() == QEvent.Type.MouseButtonRelease
            and self._validation_problems
        ):
            self._jump_to_first_validation_problem()
            return True
        if (
            watched in self._line_navigation_widgets
            and self.stack.currentWidget() is self.table
            and event.type() == QEvent.Type.KeyPress
        ):
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if modifiers == Qt.KeyboardModifier.NoModifier:
                if event.key() == Qt.Key.Key_Up and self.move_selection_by_rows(-1):
                    return True
                if event.key() == Qt.Key.Key_Down and self.move_selection_by_rows(1):
                    return True
        if watched in {self.table, self.table.viewport()} and event.type() == QEvent.Type.KeyPress:
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if (
                event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}
                and modifiers == Qt.KeyboardModifier.NoModifier
                and self._handle_synced_table_enter()
            ):
                return True
        return super().eventFilter(watched, event)

    # --- public API ---
    def on_player_position(self, ms: int):
        self._current_pos_ms = int(ms)

        # only highlight in synced view
        if self.stack.currentWidget() is not self.table:
            return
        if not self._times:
            return

        pos = self._current_pos_ms
        idx = bisect_right(self._times, pos) - 1
        idx = max(idx, 0)
        if idx == self._current_index:
            return

        self._current_index = idx

        self._refresh_row_styles()

        self.table.scrollToItem(self.table.item(idx, TEXT_COLUMN), self.table.ScrollHint.PositionAtCenter)

    def set_reaction_delay_ms(self, reaction_delay_ms: int) -> None:
        self._reaction_delay_ms = int(reaction_delay_ms or 0)

    def set_current_position_provider(self, provider) -> None:
        self._current_position_provider = provider

    def _apply_styles(self):
        self.setStyleSheet(load_stylesheet("lyrics_editor.qss"))
        if hasattr(self, "empty_state") and self.empty_state:
            self.empty_state._apply_styles()

    def _sync_header_height(self) -> None:
        header_layout = self.header_widget.layout()
        if header_layout is None:
            return
        width = self.header_widget.width()
        if width <= 0:
            return
        required_height = header_layout.totalHeightForWidth(width)
        if required_height <= 0:
            return
        self.header_widget.setFixedHeight(required_height)
        self.header_widget.updateGeometry()

    def _sync_more_actions(self) -> None:
        for action, button in self._more_action_bindings:
            action.setText(button.text() or self._default_button_text.get(button, "More"))
            action.setEnabled(button.isEnabled())

    def show_none(self, message: str):
        self._reset_state()
        self._set_editor_toolbar_visible(False)
        self._set_dirty_badge(False)
        self.empty_state.set_content_centered(True)
        self.empty_state.configure(
            icon_name="audio-lines.svg",
            title="No track selected",
            body=message,
            action_text=None,
        )
        self.stack.setCurrentWidget(self.empty_state)
        self._sync_header_height()

    def set_track_lyrics(
        self,
        title: str,
        txt_lyrics: str | None,
        lrc_lyrics: str | None,
        instrumental: bool,
        dirty_txt_lyrics: str | None = None,
        dirty_lrc_lyrics: str | None = None,
        dirty_lyrics_present: bool = False,
        track_id: int | None = None,
    ):
        self._loading_track = True
        self.empty_state.set_content_centered(False)
        self._saved_lrc = (lrc_lyrics or "").strip()
        self._saved_txt = (txt_lyrics or "").strip()
        self.title.setText(title or "Lyrics")
        has_track = track_id is not None
        has_dirty_draft = bool(
            dirty_lyrics_present
            and ((dirty_txt_lyrics or "").strip() or (dirty_lrc_lyrics or "").strip())
        )

        if instrumental:
            self._reset_state()
            self._set_editor_toolbar_visible(False)
            self.btn_clear_lyrics.setEnabled(has_track)
            self.empty_state.configure(
                icon_name="audio-lines.svg",
                title="Instrumental track",
                body="This track is marked as instrumental, so there are no lyrics to edit or publish.",
                action_text=None,
            )
            self.stack.setCurrentWidget(self.empty_state)
            self._set_dirty_badge(False)
            self._loading_track = False
            return

        lrc = (dirty_lrc_lyrics or lrc_lyrics or "").strip()
        txt = (dirty_txt_lyrics or txt_lyrics or "").strip()

        publish_synced_available = bool((lrc_lyrics or "").strip()) and not has_dirty_draft
        publish_plain_available = bool((txt_lyrics or "").strip()) and not has_dirty_draft
        self._set_dirty_badge(has_dirty_draft)
        self.btn_clear_lyrics.setEnabled(has_track)

        # Prefer showing synced editor if we have LRC that parses
        if lrc:
            pairs = parse_lrc(lrc)
            if pairs:
                self._set_synced(pairs)
                self._set_publish_available(publish_synced_available, publish_plain_available)
                # still keep plain editor content synced
                if txt:
                    self.plain.blockSignals(True)
                    self.plain.setPlainText(txt)
                    self.plain.blockSignals(False)
                else:
                    # derive plain from table text (not timestamps)
                    self.plain.blockSignals(True)
                    self.plain.setPlainText("\n".join([t.rstrip() for _, t in pairs]).rstrip())
                    self.plain.blockSignals(False)
                self.btn_clear_lyrics.setEnabled(has_track)
                self._sync_header_height()
                self._loading_track = False
                return

            # Some legacy/provider data was stored in the synced field without
            # LRC timestamps. Keep that content visible instead of treating the
            # track as empty; it can be corrected or saved as plain lyrics.
            if not txt:
                txt = lrc
            self._set_plain(txt)
            self._set_publish_available(False, bool(txt) and not has_dirty_draft)
            self.btn_clear_lyrics.setEnabled(has_track)
            self._sync_header_height()
            self._loading_track = False
            return

        # else fall back to plain
        if txt:
            self._set_plain(txt)
            self._set_publish_available(publish_synced_available, publish_plain_available)
        else:
            self._reset_state()
            self._set_editor_toolbar_visible(False)
            self._set_publish_available(False, False)
            self.empty_state.set_content_centered(True)
            self.empty_state.configure(
                icon_name="audio-lines.svg",
                title="No lyrics yet",
                body="Download lyrics from enabled providers or search manually, then edit them here.",
                action_text="Download Lyrics",
                secondary_action_text="Search Lyrics",
                tertiary_action_text="Write Lyrics",
                quaternary_action_text="Sync with AI",
            )
            self.stack.setCurrentWidget(self.empty_state)
        self.btn_clear_lyrics.setEnabled(has_track)
        self._sync_header_height()
        self._loading_track = False

    # --- internal helpers ---
    def _set_editor_toolbar_visible(self, visible: bool) -> None:
        """Show editing controls only when the panel has editable lyrics state."""
        for control in self._editor_toolbar_controls:
            control.setVisible(bool(visible))

    def _reset_state(self):
        self._times = []
        self._current_index = -1
        self._publish_synced_available = False
        self._publish_plain_available = False
        self._invalid_rows.clear()
        self._lint_rows.clear()
        self._row_validation_messages.clear()
        self._validation_problems = []
        self._undo_stack.clear()
        self._redo_stack.clear()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        self._sync_line_numbers()
        self._set_validation_message("")
        self._set_validation_badge("")
        self.btn_snap.setEnabled(False)
        self.btn_shift_minus.setEnabled(False)
        self.btn_shift_plus.setEnabled(False)
        self.shift_spin.setEnabled(False)
        self.btn_shift_selected.setEnabled(False)
        self.btn_shift_all_from_first.setEnabled(False)
        self.btn_clear_timestamps.setEnabled(False)
        self.btn_add.setEnabled(False)
        self.btn_del.setEnabled(False)
        self.btn_autofix.setEnabled(False)
        self.btn_autofix.hide()
        self.btn_save.setEnabled(False)
        self.btn_sync_others.setEnabled(False)
        self.btn_export_files.setEnabled(False)
        self.btn_clear_lyrics.setEnabled(False)
        self._update_publish_enabled()
        self.mode_selector.hide()
        self.btn_clear_timestamps.hide()
        self.btn_auto_sync.hide()

    def _set_dirty_badge(self, visible: bool) -> None:
        self._has_dirty_draft = bool(visible)
        self.dirty_badge.setText("Unsaved draft" if visible else "")
        self.dirty_badge.setVisible(bool(visible))
        self.btn_discard_draft.setVisible(bool(visible))
        self.btn_show_diff.setVisible(bool(visible))
        self._sync_header_height()
        self._update_publish_enabled()

    def _show_diff(self) -> None:
        from ui.dialogs.lyrics_diff_dialog import LyricsDiffDialog

        saved = self._saved_lrc or self._saved_txt or ""
        _draft_lrc, draft_txt = self._current_lyrics_text()
        draft = _draft_lrc or draft_txt or ""

        dlg = LyricsDiffDialog(saved, draft, title="Lyrics Diff — Saved vs Draft", parent=self.window())
        dlg.exec()

    def _set_plain(self, txt: str):
        self._reset_state()
        self._set_editor_toolbar_visible(True)
        self.plain.blockSignals(True)
        self.plain.setPlainText(txt)
        self.plain.blockSignals(False)
        self.stack.setCurrentWidget(self.plain)

        # plain editing
        self.btn_add.setEnabled(False)
        self.btn_del.setEnabled(False)
        self.btn_snap.setEnabled(False)
        self.btn_shift_minus.setEnabled(False)
        self.btn_shift_plus.setEnabled(False)
        self.shift_spin.setEnabled(False)
        self.btn_shift_selected.setEnabled(False)
        self.btn_shift_all_from_first.setEnabled(False)
        self.btn_export_files.setEnabled(True)
        self.btn_sync_others.setEnabled(True)
        self._set_editor_mode("plain")
        self.btn_auto_sync.setVisible(True)
        self._validate_current_lyrics()

    def _start_writing_lyrics(self):
        """Switch to an empty plain editor so the user can write lyrics from scratch."""
        self._set_plain("")
        self.plain.setFocus()

    def _start_ai_sync_from_empty_state(self):
        """Expose AI sync from the empty state while keeping the regular editor visible."""
        self._start_writing_lyrics()
        self.autoSyncRequested.emit()

    def _select_editor_mode(self, mode: str) -> None:
        should_toggle = (
            mode == "synced" and self.stack.currentWidget() is self.plain
        ) or (
            mode == "plain" and self.stack.currentWidget() is self.table
        )
        if should_toggle:
            self._toggle_editor_mode()
        else:
            self._set_editor_mode(mode)

    def _set_editor_mode(self, mode: str) -> None:
        synced = mode == "synced"
        self.btn_mode_synced.setChecked(synced)
        self.btn_mode_plain.setChecked(not synced)
        self.mode_selector.setVisible(True)

    def _toggle_editor_mode(self):
        """Switch between synced (table) and plain text editing modes."""
        if self.stack.currentWidget() is self.table:
            # Synced → Plain: cache synced pairs so we can restore timestamps
            self._cached_synced_pairs = self._take_snapshot()
            lines: list[str] = []
            for r in range(self.table.rowCount()):
                it_text = self.table.item(r, TEXT_COLUMN)
                lines.append(it_text.text().rstrip() if it_text else "")
            txt = "\n".join(lines)
            self._set_plain(txt)
            self._emit_dirty_draft_changed()
        elif self.stack.currentWidget() is self.plain:
            # Plain → Synced: parse pasted LRC first, otherwise restore cached timestamps.
            txt = self.plain.toPlainText() or ""
            if not txt.strip():
                return
            parsed = parse_lrc(txt)
            if parsed:
                self._cached_synced_pairs = None
                self._set_synced(parsed)
                self._emit_dirty_draft_changed()
                return
            lines = txt.split("\n")
            cached = getattr(self, "_cached_synced_pairs", None)
            cached_lines = list(cached or [])
            while len(cached_lines) > len(lines) and not cached_lines[-1][1].strip():
                cached_lines.pop()
            if cached_lines and len(cached_lines) == len(lines):
                pairs = [(ms, line.rstrip()) for (ms, _), line in zip(cached_lines, lines)]
            else:
                pairs = [(0, line.rstrip()) for line in lines]
            self._cached_synced_pairs = None
            self._set_synced(pairs)
            self._emit_dirty_draft_changed()

    # --- Undo / Redo (snapshot-based for synced table) ---
    def _take_snapshot(self) -> list[tuple[int, str]]:
        """Capture all (ms, text) pairs from the synced table."""
        pairs: list[tuple[int, str]] = []
        for r in range(self.table.rowCount()):
            it_time = self.table.item(r, TIME_COLUMN)
            it_text = self.table.item(r, TEXT_COLUMN)
            ms = int(it_time.data(TIMESTAMP_MS_ROLE) or 0) if it_time else 0
            text = it_text.text() if it_text else ""
            pairs.append((ms, text))
        return pairs

    def _push_undo(self):
        """Save current state to undo stack before a mutating operation."""
        if self.stack.currentWidget() is not self.table:
            return
        self._undo_stack.append(self._take_snapshot())
        self._redo_stack.clear()
        # Cap undo stack at 50 levels
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)

    def _restore_snapshot(self, pairs: list[tuple[int, str]]):
        """Restore the synced table from a snapshot."""
        self.table.blockSignals(True)
        self.table.setRowCount(len(pairs))
        self._times = []
        self._invalid_rows.clear()
        for row, (ms, text) in enumerate(pairs):
            it_time = QTableWidgetItem(_ms_to_ts(ms))
            it_time.setData(TIMESTAMP_MS_ROLE, ms)
            it_time.setData(TIMESTAMP_VALID_ROLE, True)
            it_time.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            it_time.setFlags(it_time.flags() | Qt.ItemIsEditable)
            it_text = QTableWidgetItem(text)
            it_text.setFlags(it_text.flags() | Qt.ItemIsEditable)
            self.table.setItem(row, TIME_COLUMN, it_time)
            self.table.setItem(row, TEXT_COLUMN, it_text)
            self.table.setItem(row, LINE_NUMBER_COLUMN, self._line_number_item(row))
            self._times.append(ms)
        self._sync_line_numbers()
        self.table.blockSignals(False)
        self._rebuild_times_cache()
        self._validate_current_lyrics()
        self._refresh_row_styles()

    def _undo(self):
        if self.stack.currentWidget() is self.plain:
            self.plain.undo()
            return
        if self.stack.currentWidget() is not self.table:
            return
        if not self._undo_stack:
            return
        self._redo_stack.append(self._take_snapshot())
        snapshot = self._undo_stack.pop()
        self._restore_snapshot(snapshot)
        self._set_validation_message("Undo", state="success")

    def _redo(self):
        if self.stack.currentWidget() is self.plain:
            self.plain.redo()
            return
        if self.stack.currentWidget() is not self.table:
            return
        if not self._redo_stack:
            return
        self._undo_stack.append(self._take_snapshot())
        snapshot = self._redo_stack.pop()
        self._restore_snapshot(snapshot)
        self._set_validation_message("Redo", state="success")

    def _set_synced(self, pairs: list[tuple[int, str]]):
        self._reset_state()
        self._set_editor_toolbar_visible(True)
        self.stack.setCurrentWidget(self.table)

        self.table.blockSignals(True)
        self.table.setRowCount(len(pairs))
        self._times = []

        for row, (ms, text) in enumerate(pairs):
            self._times.append(int(ms))

            it_time = QTableWidgetItem(_ms_to_ts(int(ms)))
            it_time.setData(TIMESTAMP_MS_ROLE, int(ms))
            it_time.setData(TIMESTAMP_VALID_ROLE, True)
            it_time.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            it_time.setFlags(it_time.flags() | Qt.ItemIsEditable)

            it_text = QTableWidgetItem(text)
            it_text.setFlags(it_text.flags() | Qt.ItemIsEditable)

            self.table.setItem(row, TIME_COLUMN, it_time)
            self.table.setItem(row, TEXT_COLUMN, it_text)
            self.table.setItem(row, LINE_NUMBER_COLUMN, self._line_number_item(row))

        self._sync_line_numbers()
        self.table.blockSignals(False)
        self._refresh_row_styles()

        # enable editing controls
        self.btn_add.setEnabled(True)
        self.btn_shift_all_from_first.setEnabled(bool(self.table.rowCount()))
        self.btn_clear_timestamps.setEnabled(bool(self.table.rowCount()))
        has_selection = self.table.currentRow() >= 0
        self.btn_del.setEnabled(has_selection)
        self.btn_snap.setEnabled(has_selection)
        self.btn_shift_minus.setEnabled(has_selection)
        self.btn_shift_plus.setEnabled(has_selection)
        self.shift_spin.setEnabled(has_selection)
        self.btn_shift_selected.setEnabled(has_selection)
        self.btn_export_files.setEnabled(True)
        self.btn_sync_others.setEnabled(True)
        self._set_editor_mode("synced")
        self.btn_clear_timestamps.setVisible(True)
        self.btn_auto_sync.setVisible(True)
        self._validate_current_lyrics()

    def _rebuild_times_cache(self):
        times: list[int] = []
        for r in range(self.table.rowCount()):
            it_time = self.table.item(r, TIME_COLUMN)
            ms = int(it_time.data(TIMESTAMP_MS_ROLE) or 0) if it_time else 0
            times.append(ms)
        self._times = times

    def _refresh_row_styles(self):
        current_row = self._current_index if self.stack.currentWidget() is self.table else -1
        selected_row = self.table.currentRow()

        default_fg = theme_color("color-text", "#e5e7eb")
        invalid_bg = theme_color("color-error-bg", "#3f1418")
        invalid_fg = theme_color("color-error-text", "#fecaca")
        current_selected_bg = theme_color("color-selection-bg", "#0b2942")
        current_selected_fg = theme_color("color-selection-text", "#e0f2fe")
        current_bg = theme_color("color-selection-bg", "#0f2235")
        current_fg = theme_color("color-text-strong", "#bae6fd")
        selected_bg = theme_color("color-bg-control", "#172554")
        selected_fg = theme_color("color-text-strong", "#dbeafe")
        muted_fg = theme_color("color-text-muted", "#94a3b8")
        line_number_bg = theme_color("color-bg-control", "#3a3a3a")

        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            is_current = row == current_row
            is_selected = row == selected_row
            is_invalid = row in self._invalid_rows or row in self._lint_rows

            bg = None
            fg = default_fg
            if is_invalid:
                bg = invalid_bg
                fg = invalid_fg
            elif is_current and is_selected:
                bg = current_selected_bg
                fg = current_selected_fg
            elif is_current:
                bg = current_bg
                fg = current_fg
            elif is_selected:
                bg = selected_bg
                fg = selected_fg

            for col in range(self.table.columnCount()):
                item = self.table.item(row, col)
                if not item:
                    continue
                if col == LINE_NUMBER_COLUMN:
                    item.setBackground(line_number_bg)
                    item.setForeground(invalid_fg if is_invalid else muted_fg)
                else:
                    if bg is None:
                        item.setBackground(Qt.GlobalColor.transparent)
                    else:
                        item.setBackground(bg)
                    item.setForeground(fg)
                item.setToolTip(self._row_validation_tooltip(row))
        self.table.blockSignals(False)

    def _update_save_enabled(self):
        if self.stack.currentWidget() is self.table:
            can_use_lyrics = not self._invalid_rows and not self._validation_problems
            self.btn_save.setEnabled(can_use_lyrics)
            self.btn_sync_others.setEnabled(can_use_lyrics)
        elif self.stack.currentWidget() is self.plain:
            can_use_lyrics = not self._validation_problems
            self.btn_save.setEnabled(can_use_lyrics)
            self.btn_sync_others.setEnabled(can_use_lyrics)
        else:
            self.btn_save.setEnabled(False)
            self.btn_sync_others.setEnabled(False)

    def _set_publish_available(self, synced_available: bool, plain_available: bool) -> None:
        self._publish_synced_available = bool(synced_available)
        self._publish_plain_available = bool(plain_available)
        self._update_publish_enabled()

    def _update_publish_enabled(self) -> None:
        if self.stack.currentWidget() is self.table:
            can_publish_current = not self._invalid_rows and not self._validation_problems
        elif self.stack.currentWidget() is self.plain:
            can_publish_current = not self._validation_problems
        else:
            can_publish_current = False

        synced_enabled = self._publish_synced_available and can_publish_current and not self._has_dirty_draft
        plain_enabled = self._publish_plain_available and can_publish_current and not self._has_dirty_draft

        self.btn_publish_synced.setEnabled(synced_enabled)
        self.btn_publish_plain.setEnabled(plain_enabled)
        self.btn_publish_synced.setToolTip(
            self._publish_tooltip(
                is_synced=True,
                available=self._publish_synced_available,
                can_publish_current=can_publish_current,
            )
        )
        self.btn_publish_plain.setToolTip(
            self._publish_tooltip(
                is_synced=False,
                available=self._publish_plain_available,
                can_publish_current=can_publish_current,
            )
        )

    def _publish_tooltip(self, *, is_synced: bool, available: bool, can_publish_current: bool) -> str:
        if not can_publish_current and self._validation_problems:
            return "Fix validation issues before publishing."
        if self._has_dirty_draft:
            return "Save the draft before publishing to LRCLIB."
        if available and can_publish_current:
            return "Publish synced (LRC) lyrics to LRCLIB" if is_synced else "Publish plain text lyrics to LRCLIB"
        lyric_kind = "synced" if is_synced else "plain"
        return f"No saved {lyric_kind} lyrics available to publish."

    def _on_any_edit(self):
        # Any edit in plain view keeps save enabled
        if self.stack.currentWidget() is self.plain:
            self._validate_current_lyrics()
            self._emit_dirty_draft_changed()

    def _on_table_selection_changed(self):
        has = bool(self._selected_rows())
        self.btn_del.setEnabled(has)
        self.btn_snap.setEnabled(has)
        self.btn_shift_minus.setEnabled(has)
        self.btn_shift_plus.setEnabled(has)
        self.shift_spin.setEnabled(has)
        self.btn_shift_selected.setEnabled(has)
        self.btn_shift_all_from_first.setEnabled(bool(self.table.rowCount()))
        self._refresh_row_styles()

    def _current_lyrics_text(self) -> tuple[str, str]:
        if self.stack.currentWidget() is self.table:
            pairs: list[tuple[int, str]] = []
            for r in range(self.table.rowCount()):
                it_time = self.table.item(r, TIME_COLUMN)
                it_text = self.table.item(r, TEXT_COLUMN)
                ms = int(it_time.data(TIMESTAMP_MS_ROLE) or 0) if it_time else 0
                text = it_text.text() if it_text else ""
                pairs.append((ms, text.rstrip()))

            pairs.sort(key=lambda x: x[0])
            lrc_lines: list[str] = []
            for ms, text in pairs:
                t = _ms_to_ts(ms)
                lrc_lines.append(f"[{t}] {text.strip()}" if text.strip() else f"[{t}]")
            return "\n".join(lrc_lines).strip(), "\n".join([text.rstrip() for _, text in pairs]).rstrip()

        if self.stack.currentWidget() is self.plain:
            return "", (self.plain.toPlainText() or "").strip()

        return "", ""

    def _emit_dirty_draft_changed(self) -> None:
        if self._loading_track:
            return
        if self.stack.currentWidget() not in {self.table, self.plain}:
            return
        lrc, txt = self._current_lyrics_text()
        if self.stack.currentWidget() is self.table:
            current_pairs = sorted(self._take_snapshot(), key=lambda pair: pair[0])
            saved_pairs = sorted(parse_lrc(self._saved_lrc), key=lambda pair: pair[0])
            if saved_pairs:
                has_changes = current_pairs != saved_pairs
            else:
                has_changes = self._normalize_lyrics_text(txt) != self._normalize_lyrics_text(self._saved_txt)
        else:
            saved_txt = self._saved_txt
            if not saved_txt and self._saved_lrc:
                saved_txt = "\n".join(text.rstrip() for _, text in parse_lrc(self._saved_lrc)).strip()
            has_changes = self._normalize_lyrics_text(txt) != self._normalize_lyrics_text(saved_txt)
        self._set_dirty_badge(has_changes)
        if has_changes:
            self.dirtyDraftChanged.emit(lrc, txt)
        else:
            self.dirtyDraftChanged.emit(self._saved_lrc, self._saved_txt)

    @staticmethod
    def _normalize_lyrics_text(text: str) -> tuple[str, ...]:
        return tuple(line.rstrip() for line in text.strip().splitlines())

    def ai_sync_manual_anchors(self, *, max_hints: int = 8) -> list[dict]:
        """
        Return manual AI-sync anchors captured from synced rows.

        Heuristic: only non-zero timestamps are treated as explicit anchor hints, so
        plain->synced default 00:00 rows are ignored until the user snaps lines.
        """
        if self.stack.currentWidget() is not self.table:
            return []

        hints: list[dict] = []
        for row in range(self.table.rowCount()):
            if len(hints) >= max_hints:
                break
            it_time = self.table.item(row, TIME_COLUMN)
            it_text = self.table.item(row, TEXT_COLUMN)
            if it_time is None or it_text is None:
                continue

            text = (it_text.text() or "").strip()
            if not text:
                continue

            try:
                ms = int(it_time.data(TIMESTAMP_MS_ROLE) or 0)
            except (TypeError, ValueError):
                continue
            if ms <= 0:
                continue

            hints.append({"line_index": row, "time_ms": ms, "text": text})

        return hints

    def ai_sync_plain_source(self) -> str:
        """
        Return the best plain-lyrics source currently visible in the editor.
        """
        _lrc, txt = self._current_lyrics_text()
        return (txt or "").strip()

    def _emit_save(self):
        # Synced view: build LRC + plain
        if self.stack.currentWidget() is self.table:
            if not self._validate_current_lyrics():
                return
            lrc, plain = self._current_lyrics_text()
            self.saveRequested.emit(lrc, plain)
            return

        # Plain view: save plain only
        if self.stack.currentWidget() is self.plain:
            if not self._validate_current_lyrics():
                return
            _lrc, txt = self._current_lyrics_text()
            self.saveRequested.emit("", txt)
            return

    def _emit_propagate(self):
        if self.stack.currentWidget() is self.table:
            if not self._validate_current_lyrics():
                return
            lrc, plain = self._current_lyrics_text()
            self.propagateRequested.emit(lrc, plain)
            return

        if self.stack.currentWidget() is self.plain:
            if not self._validate_current_lyrics():
                return
            _lrc, txt = self._current_lyrics_text()
            self.propagateRequested.emit("", txt)
            return

