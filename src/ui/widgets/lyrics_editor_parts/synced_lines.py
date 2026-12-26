"""Selecting, copying, timing and changing lines of the synced table."""

from __future__ import annotations

import json
import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu, QTableWidgetItem

from core.utils import ms_to_ts as _ms_to_ts
from core.utils import parse_lrc
from core.utils import parse_ts_str as _parse_ts_str
from db.queries import get_config
from ui.widgets.lyrics_editor_parts.columns import (
    LINE_NUMBER_COLUMN,
    TEXT_COLUMN,
    TIME_COLUMN,
    TIMESTAMP_MS_ROLE,
    TIMESTAMP_VALID_ROLE,
)

logger = logging.getLogger(__name__)


class SyncedLinesMixin:
    """Selecting, copying, timing and changing lines of the synced table."""

    def _selected_rows(self) -> list[int]:
        model = self.table.selectionModel()
        if not model:
            return []
        return sorted({index.row() for index in model.selectedRows()})

    def _show_synced_context_menu(self, pos) -> None:
        clicked_row = self.table.rowAt(pos.y())
        selected_rows = self._selected_rows()
        if clicked_row >= 0 and clicked_row not in selected_rows:
            self.table.selectRow(clicked_row)
            selected_rows = [clicked_row]

        menu = QMenu(self.table)
        insert_above_action = menu.addAction("Insert Line Above")
        insert_below_action = menu.addAction("Insert Line Below")
        menu.addSeparator()

        copy_action = menu.addAction("Copy")
        copy_action.setEnabled(self.table.rowCount() > 0)

        copy_all_action = None
        if selected_rows and len(selected_rows) != self.table.rowCount():
            copy_all_action = menu.addAction("Copy All")

        paste_action = menu.addAction("Paste")
        paste_action.setEnabled(bool(QApplication.clipboard().text().strip()))

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == insert_above_action:
            self._add_line_before_selection()
        elif chosen == insert_below_action:
            self._add_line_after_selection()
        elif chosen == copy_action:
            self._copy_synced_selection_to_clipboard()
        elif copy_all_action is not None and chosen == copy_all_action:
            self._copy_synced_all_to_clipboard()
        elif chosen == paste_action:
            self._paste_synced_from_clipboard()

    def _copy_synced_selection_to_clipboard(self) -> None:
        rows = self._selected_rows() or list(range(self.table.rowCount()))
        self._copy_synced_rows_to_clipboard(rows)

    def _copy_synced_all_to_clipboard(self) -> None:
        self._copy_synced_rows_to_clipboard(list(range(self.table.rowCount())))

    def _copy_synced_rows_to_clipboard(self, rows: list[int]) -> None:
        text = self._synced_lrc_text_for_rows(rows)
        if not text:
            return
        QApplication.clipboard().setText(text)
        self._set_validation_message("Copied synced lyrics.", state="success")

    def _synced_lrc_text_for_rows(self, rows: list[int]) -> str:
        lines: list[str] = []
        for row in rows:
            if row < 0 or row >= self.table.rowCount():
                continue
            it_time = self.table.item(row, TIME_COLUMN)
            it_text = self.table.item(row, TEXT_COLUMN)
            ms = int(it_time.data(TIMESTAMP_MS_ROLE) or 0) if it_time else 0
            text = it_text.text().strip() if it_text else ""
            timestamp = _ms_to_ts(ms)
            lines.append(f"[{timestamp}] {text}" if text else f"[{timestamp}]")
        return "\n".join(lines).strip()

    def _paste_synced_from_clipboard(self) -> bool:
        return self._paste_synced_text(QApplication.clipboard().text())

    def _paste_synced_text(self, text: str) -> bool:
        text = (text or "").strip()
        if not text:
            return False

        parsed = parse_lrc(text)
        pairs = parsed if parsed else [(0, line.rstrip()) for line in text.splitlines()]
        if not pairs:
            return False

        self._push_undo()
        self._restore_snapshot(pairs)
        if self.table.rowCount():
            self.table.selectRow(0)
            self.table.setCurrentCell(0, TEXT_COLUMN)
        if not self._invalid_rows and not self._validation_problems:
            self._set_validation_message("Pasted synced lyrics.", state="success")
        self._emit_dirty_draft_changed()
        return True

    def _on_table_clicked_seek(self, row: int, col: int):
        self._seek_to_table_row(row)

    def _handle_synced_table_enter(self) -> bool:
        if self.stack.currentWidget() is not self.table:
            return False
        row = self.table.currentRow()
        col = self.table.currentColumn()
        if row < 0 or col < 0:
            return False
        if self.table.state() == self.table.State.EditingState:
            return False
        if col == TIME_COLUMN:
            item = self.table.item(row, TIME_COLUMN)
            if item is None:
                return False
            self.table.editItem(item)
            return True
        if col == TEXT_COLUMN:
            self._seek_to_table_row(row)
            return True
        return False

    def _seek_to_table_row(self, row: int) -> None:
        it_time = self.table.item(row, TIME_COLUMN)
        if not it_time:
            return
        ms = it_time.data(TIMESTAMP_MS_ROLE)
        if ms is None:
            return
        ms_val = int(ms)
        if ms_val < 0:
            return
        if ms_val == 0 and (row != 0 or self._table_has_only_zero_timestamps()):
            return
        self.seekRequested.emit(ms_val)

    def move_selection_by_rows(self, delta: int) -> bool:
        if self.stack.currentWidget() is not self.table:
            return False
        if self.table.rowCount() <= 0 or delta == 0:
            return False

        current_row = self.table.currentRow()
        if current_row < 0:
            target_row = 0 if delta > 0 else self.table.rowCount() - 1
        else:
            target_row = max(0, min(self.table.rowCount() - 1, current_row + delta))
            if target_row == current_row:
                return False

        self.table.selectRow(target_row)
        current_column = self.table.currentColumn()
        if current_column < 0:
            current_column = TEXT_COLUMN
        self.table.setCurrentCell(target_row, current_column)
        target_item = self.table.item(target_row, current_column)
        if target_item is None:
            target_item = self.table.item(target_row, TEXT_COLUMN)
        if target_item is not None:
            self.table.scrollToItem(target_item, self.table.ScrollHint.PositionAtCenter)
        return True

    def _table_has_only_zero_timestamps(self) -> bool:
        has_timestamps = False
        for row in range(self.table.rowCount()):
            it_time = self.table.item(row, TIME_COLUMN)
            it_text = self.table.item(row, TEXT_COLUMN)
            if it_time is None or it_text is None or not it_text.text().strip():
                continue
            has_timestamps = True
            if int(it_time.data(TIMESTAMP_MS_ROLE) or 0) > 0:
                return False
        return has_timestamps

    def _on_table_item_changed(self, item: QTableWidgetItem):
        # If user edited the Time cell, validate and update ms
        if item.column() != TIME_COLUMN:
            self._validate_current_lyrics()
            self._refresh_row_styles()
            self._emit_dirty_draft_changed()
            return

        row = item.row()
        new_ms = _parse_ts_str(item.text())
        if new_ms is None:
            item.setData(TIMESTAMP_VALID_ROLE, False)
            item.setToolTip("Use mm:ss, mm:ss.xx or mm:ss.xxx")
            self._invalid_rows.add(row)
            self._validate_current_lyrics()
            self._refresh_row_styles()
            self._emit_dirty_draft_changed()
            return

        item.setData(TIMESTAMP_MS_ROLE, int(new_ms))
        item.setData(TIMESTAMP_VALID_ROLE, True)
        item.setToolTip("Timestamp is valid")
        item.setText(_ms_to_ts(int(new_ms)))  # normalize format
        self._invalid_rows.discard(row)
        self._rebuild_times_cache()
        self._validate_current_lyrics(show_success=True)
        self._refresh_row_styles()
        self._emit_dirty_draft_changed()

    def _chronological_insert_index(self, ms: int) -> int:
        for r in range(self.table.rowCount()):
            it = self.table.item(r, TIME_COLUMN)
            if it:
                row_ms = it.data(TIMESTAMP_MS_ROLE)
                if row_ms is not None and int(row_ms) > ms:
                    return r
        return self.table.rowCount()

    def _auto_edit_on_add_line(self) -> bool:
        if hasattr(self, "_auto_edit_override") and self._auto_edit_override is not None:
            return bool(self._auto_edit_override)
        if not hasattr(self, "app_state") or not self.app_state:
            return False
        config = get_config(self.app_state.db)
        try:
            ui_state = json.loads(config.ui_state_json or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            ui_state = {}
        if not isinstance(ui_state, dict):
            ui_state = {}
        return bool(ui_state.get("editor_auto_edit_on_add_line", False))

    def _add_line_after_selection(self):
        ms = int(self._current_playback_ms())
        insert_at = self._chronological_insert_index(ms)
        self._insert_line_at(insert_at, ms)

    def _add_line_before_selection(self):
        ms = int(self._current_playback_ms())
        insert_at = self._chronological_insert_index(ms)
        self._insert_line_at(insert_at, ms)

    def _insert_line_at(self, insert_at: int, ms: int | None = None):
        self._push_undo()
        insert_at = max(0, min(int(insert_at), self.table.rowCount()))
        auto_scroll = self.table.hasAutoScroll()
        self.table.setAutoScroll(False)

        # default time: current playback time
        if ms is None:
            ms = int(self._current_playback_ms())

        self.table.blockSignals(True)
        self.table.insertRow(insert_at)

        it_time = QTableWidgetItem(_ms_to_ts(ms))
        it_time.setData(TIMESTAMP_MS_ROLE, ms)
        it_time.setData(TIMESTAMP_VALID_ROLE, True)
        it_time.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        it_time.setFlags(it_time.flags() | Qt.ItemIsEditable)

        it_text = QTableWidgetItem("")
        it_text.setFlags(it_text.flags() | Qt.ItemIsEditable)

        self.table.setItem(insert_at, TIME_COLUMN, it_time)
        self.table.setItem(insert_at, TEXT_COLUMN, it_text)
        self.table.setItem(insert_at, LINE_NUMBER_COLUMN, self._line_number_item(insert_at))
        self._sync_line_numbers()
        self.table.blockSignals(False)

        self._rebuild_times_cache()
        self._refresh_row_styles()
        self._validate_current_lyrics()
        self._emit_dirty_draft_changed()
        self.table.setAutoScroll(auto_scroll)

        # Select the newly added row
        self.table.setCurrentCell(insert_at, TEXT_COLUMN)
        self.table.scrollToItem(it_text, self.table.ScrollHint.EnsureVisible)
        self.table.setFocus()

        # Automatically enter editing mode if enabled
        if self._auto_edit_on_add_line():
            self.table.editItem(it_text)

    def _delete_selected_line(self):
        rows = self._selected_rows()
        if not rows:
            return
        auto_scroll = self.table.hasAutoScroll()
        self.table.setAutoScroll(False)
        self._push_undo()
        self.table.blockSignals(True)
        for row in reversed(rows):
            self.table.removeRow(row)
        self._sync_line_numbers()
        self.table.blockSignals(False)
        self._invalid_rows = {
            r for r in range(self.table.rowCount())
            if self.table.item(r, TIME_COLUMN) and self.table.item(r, TIME_COLUMN).data(TIMESTAMP_VALID_ROLE) is False
        }
        self._rebuild_times_cache()
        self._validate_current_lyrics()
        self._refresh_row_styles()
        self._emit_dirty_draft_changed()
        self.table.setAutoScroll(auto_scroll)
        self.table.setFocus()

    def _snap_selected_line_to_current_time(self):
        row = self.table.currentRow()
        if row < 0:
            return

        it_time = self.table.item(row, TIME_COLUMN)
        if not it_time:
            return

        self._push_undo()
        ms = max(0, int(self._current_playback_ms()) + int(self._reaction_delay_ms))
        self.table.blockSignals(True)
        it_time.setData(TIMESTAMP_MS_ROLE, ms)
        it_time.setData(TIMESTAMP_VALID_ROLE, True)
        it_time.setText(_ms_to_ts(ms))
        self.table.blockSignals(False)
        self._invalid_rows.discard(row)

        self._rebuild_times_cache()
        if self._validate_current_lyrics():
            if self._reaction_delay_ms:
                direction = "earlier" if self._reaction_delay_ms < 0 else "later"
                self._set_validation_message(
                    f"Snapped line using {abs(self._reaction_delay_ms)} ms reaction delay ({direction}).",
                    state="success",
                )
            else:
                self._set_validation_message("Snapped selected line to current playback time.", state="success")
        self._refresh_row_styles()
        self._emit_dirty_draft_changed()
        self.table.setFocus()

    def _shift_selected_lines_by_custom_amount(self):
        delta_ms = round(float(self.shift_spin.value()) * 1000.0)
        self._shift_selected_lines(delta_ms)

    def _shift_selected_lines(self, delta_ms: int):
        rows = self._selected_rows()
        if not rows:
            return
        if not self._apply_delta_to_rows(rows, delta_ms):
            return
        rendered = f"{delta_ms:+d} ms"
        line_word = "line" if len(rows) == 1 else "lines"
        self._set_validation_message(
            f"Shifted {len(rows)} selected {line_word} by {rendered}.",
            state="success",
        )
        self.table.setFocus()

    def _shift_all_lines_from_first_delta(self):
        if self.table.rowCount() <= 0:
            return
        first_item = self.table.item(0, TIME_COLUMN)
        if not first_item:
            return
        first_ms = int(first_item.data(TIMESTAMP_MS_ROLE) or 0)
        target_ms = max(0, int(self._current_playback_ms()) + int(self._reaction_delay_ms))
        delta_ms = target_ms - first_ms
        if delta_ms == 0:
            self._set_validation_message("First line already matches the current playback time.", state="success")
            return
        if not self._apply_delta_to_rows(list(range(self.table.rowCount())), delta_ms):
            return
        self._set_validation_message(
            f"Shifted all lines by {delta_ms:+d} ms using the first line as reference.",
            state="success",
        )
        self.table.setFocus()

    def _apply_delta_to_rows(self, rows: list[int], delta_ms: int) -> bool:
        if not rows:
            return False
        collapse_rows = self._rows_that_would_collapse_to_zero(rows, delta_ms)
        if len(collapse_rows) > 1:
            self._set_validation_message(
                "Shift cancelled because multiple selected lines would collapse to 00:00.00.",
                state="error",
            )
            return False
        self._push_undo()
        self.table.blockSignals(True)
        for row in rows:
            it_time = self.table.item(row, TIME_COLUMN)
            if not it_time:
                continue
            current_ms = int(it_time.data(TIMESTAMP_MS_ROLE) or 0)
            updated_ms = max(0, current_ms + delta_ms)
            it_time.setData(TIMESTAMP_MS_ROLE, updated_ms)
            it_time.setData(TIMESTAMP_VALID_ROLE, True)
            it_time.setText(_ms_to_ts(updated_ms))
            self._invalid_rows.discard(row)
        self.table.blockSignals(False)
        self._rebuild_times_cache()
        self._validate_current_lyrics()
        self._refresh_row_styles()
        self._emit_dirty_draft_changed()
        return True

    def _rows_that_would_collapse_to_zero(self, rows: list[int], delta_ms: int) -> list[int]:
        collapse_rows: list[int] = []
        if delta_ms >= 0:
            return collapse_rows
        for row in rows:
            it_time = self.table.item(row, TIME_COLUMN)
            if not it_time:
                continue
            current_ms = int(it_time.data(TIMESTAMP_MS_ROLE) or 0)
            if current_ms + delta_ms <= 0:
                collapse_rows.append(row)
        return collapse_rows

    def _current_playback_ms(self) -> int:
        provider = self._current_position_provider
        if provider is not None:
            try:
                return int(provider())
            except (TypeError, ValueError, AttributeError) as exc:
                logger.warning("Failed to get playback position from provider: %s", exc)
        return int(self._current_pos_ms)

    def _clear_timestamps(self) -> None:
        if self.stack.currentWidget() is not self.table or not self.table.rowCount():
            return
        if not any(self._take_snapshot()[row][0] for row in range(self.table.rowCount())):
            return
        self._push_undo()
        self._restore_snapshot(
            [(0, self.table.item(row, TEXT_COLUMN).text() if self.table.item(row, TEXT_COLUMN) else "")
             for row in range(self.table.rowCount())]
        )
        self._set_validation_message("Timestamps cleared.", state="success")
        self._emit_dirty_draft_changed()

    def _line_number_item(self, row: int) -> QTableWidgetItem:
        item = QTableWidgetItem(str(row + 1))
        self._apply_line_number_style(item)
        return item

    def _sync_line_numbers(self) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, LINE_NUMBER_COLUMN)
            if item is None:
                item = self._line_number_item(row)
                self.table.setItem(row, LINE_NUMBER_COLUMN, item)
            else:
                item.setText(str(row + 1))
                self._apply_line_number_style(item)

    @staticmethod
    def _apply_line_number_style(item: QTableWidgetItem) -> None:
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setFlags(
            (item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            | Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
        )
