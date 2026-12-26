"""Construction of the lyrics editor controls."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ui.button_roles import set_button_role
from ui.hotkeys import lyrics_hotkey_defaults
from ui.spacing import SPACE_2, set_layout_spacing
from ui.widgets.empty_state_widget import EmptyStateWidget
from ui.widgets.lyrics_editor_parts import ElidedLabel, FlowLayout, TitleFlowLayout
from ui.widgets.lyrics_editor_parts import hotkeys as lyrics_editor_hotkeys
from ui.widgets.lyrics_editor_parts.columns import (
    LINE_NUMBER_COLUMN,
    LINE_NUMBER_HEADER_WIDTH,
    TEXT_COLUMN,
    TIME_COLUMN,
)
from ui.widgets.lyrics_editor_parts.table import (
    _HeightForWidthWidget,
    _LyricsTableWidget,
)

SHIFT_SPIN_MIN_WIDTH = 96


class EditorLayoutMixin:
    """Construction of the lyrics editor controls."""

    def _build_header(self, root: QVBoxLayout) -> None:
        self.header_widget = _HeightForWidthWidget()
        self.header_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        header = QVBoxLayout(self.header_widget)
        set_layout_spacing(header, margins=0, spacing=SPACE_2)

        title_row = TitleFlowLayout(spacing=SPACE_2)

        self.title = ElidedLabel("Lyrics")
        self.title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.title.setObjectName("LyricsTitle")
        title_row.addWidget(self.title)
        self.validation_badge = QLabel("")
        self.validation_badge.setObjectName("LyricsValidationBadge")
        self.validation_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.validation_badge.hide()
        title_row.addWidget(self.validation_badge)

        self.dirty_badge = QLabel("")
        self.dirty_badge.setObjectName("LyricsDirtyBadge")
        self.dirty_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dirty_badge.hide()
        title_row.addWidget(self.dirty_badge)

        self.btn_discard_draft = QPushButton("Discard")
        self.btn_discard_draft.setObjectName("LyricsDiscardDraft")
        set_button_role(self.btn_discard_draft, "danger")
        self.btn_discard_draft.setToolTip("Discard draft and revert to saved lyrics")
        self.btn_discard_draft.hide()
        self.btn_discard_draft.clicked.connect(self.discardDraftRequested.emit)
        title_row.addWidget(self.btn_discard_draft)

        self.btn_show_diff = QPushButton("Diff")
        self.btn_show_diff.setObjectName("LyricsShowDiff")
        set_button_role(self.btn_show_diff, "secondary")
        self.btn_show_diff.setToolTip("Show differences between saved and draft lyrics")
        self.btn_show_diff.hide()
        self.btn_show_diff.clicked.connect(self._show_diff)
        title_row.addWidget(self.btn_show_diff)

        self.mode_selector = QWidget()
        self.mode_selector.setObjectName("LyricsModeSelector")
        mode_layout = QHBoxLayout(self.mode_selector)
        set_layout_spacing(mode_layout, margins=2, spacing=0)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.btn_mode_synced = QPushButton("Synced", self.mode_selector)
        self.btn_mode_synced.setObjectName("LyricsModeButton")
        set_button_role(self.btn_mode_synced, "segmented")
        self.btn_mode_synced.setCheckable(True)
        self.btn_mode_synced.setAccessibleName("Synced lyrics mode")
        self.btn_mode_synced.setToolTip("Edit timestamped synced lyrics")
        self.btn_mode_plain = QPushButton("Plain", self.mode_selector)
        self.btn_mode_plain.setObjectName("LyricsModeButton")
        set_button_role(self.btn_mode_plain, "segmented")
        self.btn_mode_plain.setCheckable(True)
        self.btn_mode_plain.setAccessibleName("Plain lyrics mode")
        self.btn_mode_plain.setToolTip("Edit plain text lyrics")
        self.mode_group.addButton(self.btn_mode_synced)
        self.mode_group.addButton(self.btn_mode_plain)
        self.btn_mode_synced.clicked.connect(lambda: self._select_editor_mode("synced"))
        self.btn_mode_plain.clicked.connect(lambda: self._select_editor_mode("plain"))
        mode_layout.addWidget(self.btn_mode_synced)
        mode_layout.addWidget(self.btn_mode_plain)
        self.mode_selector.hide()
        title_row.addWidget(self.mode_selector)

        self.btn_clear_timestamps = QPushButton("Clear Timestamps")
        self.btn_clear_timestamps.setObjectName("LyricsClearTimestamps")
        set_button_role(self.btn_clear_timestamps, "secondary")
        self.btn_clear_timestamps.setToolTip("Reset all synced timestamps to 00:00 (undoable)")
        self.btn_clear_timestamps.hide()
        self.btn_clear_timestamps.clicked.connect(self._clear_timestamps)
        title_row.addWidget(self.btn_clear_timestamps)

        self.btn_auto_sync = QPushButton("Sync with AI")
        self.btn_auto_sync.setObjectName("LyricsAutoSync")
        set_button_role(self.btn_auto_sync, "primary")
        self.btn_auto_sync.setToolTip("Automatically synchronize these lyrics with the local audio using AI.")
        self.btn_auto_sync.hide()
        self.btn_auto_sync.clicked.connect(self.autoSyncRequested.emit)
        title_row.addWidget(self.btn_auto_sync)

        for title_control in (
            self.validation_badge,
            self.dirty_badge,
            self.btn_discard_draft,
            self.btn_show_diff,
            self.btn_clear_timestamps,
            self.btn_auto_sync,
            self.mode_selector,
        ):
            title_control.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        header.addLayout(title_row)
        self._build_toolbar(header)
        root.addWidget(self.header_widget)

        self.validation_hint = QLabel("")
        self.validation_hint.setObjectName("LyricsValidationHint")
        self.validation_hint.hide()
        root.addWidget(self.validation_hint)

    def _build_toolbar(self, header: QVBoxLayout) -> None:
        toolbar = FlowLayout(spacing=SPACE_2)

        self._lyrics_hotkeys = lyrics_hotkey_defaults()

        self.btn_snap = QPushButton("Snap")
        set_button_role(self.btn_snap, "secondary")
        self.btn_shift_minus = QPushButton("-0.1s")
        set_button_role(self.btn_shift_minus, "secondary")
        self.btn_shift_minus.setToolTip("Shift selected lines 100ms earlier (Left)")
        self.btn_shift_plus = QPushButton("+0.1s")
        set_button_role(self.btn_shift_plus, "secondary")
        self.btn_shift_plus.setToolTip("Shift selected lines 100ms later (Right)")
        self.shift_spin = QDoubleSpinBox()
        self.shift_spin.setRange(-30.0, 30.0)
        self.shift_spin.setDecimals(2)
        self.shift_spin.setSingleStep(0.05)
        self.shift_spin.setValue(0.10)
        self.shift_spin.setSuffix(" s")
        self.shift_spin.setToolTip("Custom shift amount in seconds")
        self.shift_spin.setObjectName("LyricsShiftSpin")
        self.shift_spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.shift_spin.setMinimumWidth(SHIFT_SPIN_MIN_WIDTH)
        self.btn_shift_selected = QPushButton("Shift Selected")
        set_button_role(self.btn_shift_selected, "secondary")
        self.btn_shift_all_from_first = QPushButton("Shift All from First")
        set_button_role(self.btn_shift_all_from_first, "secondary")
        self.btn_add = QPushButton("+ Line")
        set_button_role(self.btn_add, "secondary")
        self.btn_add.setToolTip("Insert a new line after the current selection (Ctrl+N or Insert)")
        self.btn_del = QPushButton("Delete")
        set_button_role(self.btn_del, "danger")
        self.btn_del.setToolTip("Delete the selected line (Delete)")
        self.btn_autofix = QPushButton("Autofix")
        self.btn_autofix.setObjectName("LyricsAutofix")
        set_button_role(self.btn_autofix, "secondary")
        self.btn_autofix.setToolTip("Automatically fix safe lyrics validation issues")
        self.btn_autofix.hide()
        self.btn_save = QPushButton("Save")
        set_button_role(self.btn_save, "primary")
        self.btn_save.setToolTip("Save lyrics to the library (Ctrl+S)")
        self.btn_sync_others = QPushButton("Sync to Others")
        set_button_role(self.btn_sync_others, "secondary")
        self.btn_sync_others.setToolTip("Copy the current lyrics to similar tracks")
        self.btn_export_files = QPushButton("Export Files")
        set_button_role(self.btn_export_files, "secondary")
        self.btn_export_files.setToolTip("Export .lrc and .txt sidecar files next to the audio file")

        self.btn_snap.setEnabled(False)
        self.btn_shift_minus.setEnabled(False)
        self.btn_shift_plus.setEnabled(False)
        self.shift_spin.setEnabled(False)
        self.btn_shift_selected.setEnabled(False)
        self.btn_shift_all_from_first.setEnabled(False)
        self.btn_clear_timestamps.setEnabled(False)
        self.btn_add.setEnabled(False)
        self.btn_del.setEnabled(False)
        self.btn_save.setEnabled(False)
        self.btn_sync_others.setEnabled(False)
        self.btn_export_files.setEnabled(False)

        self.btn_snap.clicked.connect(self._snap_selected_line_to_current_time)
        self.btn_shift_minus.clicked.connect(lambda: self._shift_selected_lines(-100))
        self.btn_shift_plus.clicked.connect(lambda: self._shift_selected_lines(100))
        self.btn_shift_selected.clicked.connect(self._shift_selected_lines_by_custom_amount)
        self.btn_shift_all_from_first.clicked.connect(self._shift_all_lines_from_first_delta)
        self.btn_add.clicked.connect(self._add_line_after_selection)
        self.btn_del.clicked.connect(self._delete_selected_line)
        self.btn_autofix.clicked.connect(self._autofix_validation_problems)
        self.btn_save.clicked.connect(self._emit_save)
        self.btn_sync_others.clicked.connect(self._emit_propagate)
        self.btn_export_files.clicked.connect(self.exportFilesRequested.emit)

        toolbar.addWidget(self.btn_snap)
        toolbar.addWidget(self.btn_shift_minus)
        toolbar.addWidget(self.btn_shift_plus)
        toolbar.addWidget(self.shift_spin)
        toolbar.addWidget(self.btn_shift_selected)
        toolbar.addWidget(self.btn_add)
        toolbar.addWidget(self.btn_del)
        toolbar.addWidget(self.btn_autofix)
        toolbar.addWidget(self.btn_save)

        self.btn_publish_synced = QPushButton("Publish Synced")
        set_button_role(self.btn_publish_synced, "secondary")
        self.btn_publish_synced.setToolTip("Publish synced (LRC) lyrics to LRCLIB")
        self.btn_publish_plain = QPushButton("Publish Plain")
        set_button_role(self.btn_publish_plain, "secondary")
        self.btn_publish_plain.setToolTip("Publish plain text lyrics to LRCLIB")
        self.btn_publish_synced.setEnabled(False)
        self.btn_publish_plain.setEnabled(False)
        self.btn_publish_synced.clicked.connect(lambda: self.publishSyncedRequested.emit())
        self.btn_publish_plain.clicked.connect(lambda: self.publishPlainRequested.emit())

        self.btn_clear_lyrics = QPushButton("Clear Lyrics")
        self.btn_clear_lyrics.setObjectName("LyricsClearLyrics")
        set_button_role(self.btn_clear_lyrics, "danger")
        self.btn_clear_lyrics.setToolTip("Clear saved lyrics, sidecar files, or embedded lyrics")
        self.btn_clear_lyrics.setEnabled(False)
        self.btn_clear_lyrics.clicked.connect(self.clearLyricsRequested.emit)

        self.btn_more_actions = QPushButton("More")
        self.btn_more_actions.setObjectName("LyricsMoreActions")
        set_button_role(self.btn_more_actions, "ghost")
        self.btn_more_actions.setToolTip("More lyrics editing actions")
        self.more_actions_menu = QMenu(self)
        self.btn_more_actions.setMenu(self.more_actions_menu)
        self._more_action_bindings = []
        for button in (
            self.btn_shift_all_from_first,
            self.btn_sync_others,
            self.btn_export_files,
            self.btn_publish_synced,
            self.btn_publish_plain,
            self.btn_clear_lyrics,
        ):
            action = self.more_actions_menu.addAction(button.text())
            if button is self.btn_clear_lyrics:
                action.triggered.connect(self.clearLyricsRequested.emit)
            else:
                action.triggered.connect(button.click)
            self._more_action_bindings.append((action, button))
        bound_actions = {action for action, _button in self._more_action_bindings}
        for action in tuple(self.more_actions_menu.actions()):
            if action not in bound_actions:
                self.more_actions_menu.removeAction(action)
        self.more_actions_menu.aboutToShow.connect(self._sync_more_actions)
        for button in (
            self.btn_shift_all_from_first,
            self.btn_sync_others,
            self.btn_export_files,
            self.btn_publish_synced,
            self.btn_publish_plain,
            self.btn_clear_lyrics,
        ):
            button.hide()

        toolbar.addWidget(self.btn_more_actions)

        self._editor_toolbar_controls = (
            self.btn_snap,
            self.btn_shift_minus,
            self.btn_shift_plus,
            self.shift_spin,
            self.btn_shift_selected,
            self.btn_add,
            self.btn_del,
            self.btn_autofix,
            self.btn_save,
            self.btn_more_actions,
        )

        for button in (
            self.btn_snap,
            self.btn_shift_minus,
            self.btn_shift_plus,
            self.btn_shift_selected,
            self.btn_shift_all_from_first,
            self.btn_clear_timestamps,
            self.btn_add,
            self.btn_del,
            self.btn_autofix,
            self.btn_save,
            self.btn_sync_others,
            self.btn_export_files,
            self.btn_publish_synced,
            self.btn_publish_plain,
            self.btn_clear_lyrics,
            self.btn_more_actions,
        ):
            button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        header.addLayout(toolbar)

    def _build_editors(self, root: QVBoxLayout) -> None:
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        self.empty_state = EmptyStateWidget()
        self.empty_state.action.setProperty("neutralAction", True)
        self.empty_state.actionTriggered.connect(self.downloadRequested.emit)
        self.empty_state.secondaryActionTriggered.connect(self.searchRequested.emit)
        self.empty_state.tertiaryActionTriggered.connect(self._start_writing_lyrics)
        self.empty_state.quaternaryActionTriggered.connect(self._start_ai_sync_from_empty_state)
        self.stack.addWidget(self.empty_state)

        # Plain editor (editable if you want)
        self.plain = QTextEdit()
        self.plain.setObjectName("LyricsPlainEditor")
        self.plain.setAcceptRichText(False)
        self.plain.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.plain.setPlaceholderText("Lyrics will appear here")
        self.plain.textChanged.connect(self._on_any_edit)
        self.stack.addWidget(self.plain)

        # Synced editor table
        self.table = _LyricsTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["#", "Time", "Lyrics"])
        line_header = self.table.verticalHeader()
        line_header.setVisible(False)
        line_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(self.table.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(self.table.EditTrigger.DoubleClicked | self.table.EditTrigger.EditKeyPressed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.installEventFilter(self)
        self.table.viewport().installEventFilter(self)
        self.validation_hint.installEventFilter(self)
        self.table.cellClicked.connect(self._on_table_clicked_seek)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.table.itemChanged.connect(self._on_table_item_changed)
        self.table.customContextMenuRequested.connect(self._show_synced_context_menu)
        self._line_navigation_widgets = {
            self.btn_snap,
            self.btn_shift_minus,
            self.btn_shift_plus,
            self.btn_shift_selected,
            self.btn_shift_all_from_first,
            self.btn_clear_timestamps,
            self.btn_add,
            self.btn_del,
            self.btn_autofix,
            self.btn_save,
            self.btn_sync_others,
            self.btn_export_files,
        }
        for widget in self._line_navigation_widgets:
            widget.installEventFilter(self)

        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(TIME_COLUMN, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(TEXT_COLUMN, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(LINE_NUMBER_COLUMN, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(TIME_COLUMN, 95)
        self.table.setColumnWidth(LINE_NUMBER_COLUMN, LINE_NUMBER_HEADER_WIDTH)

        self.stack.addWidget(self.table)

    def _build_shortcuts(self) -> None:
        self._shortcut_undo = QShortcut(QKeySequence.StandardKey.Undo, self)
        self._shortcut_undo.activated.connect(self._undo)
        self._shortcut_redo = QShortcut(QKeySequence.StandardKey.Redo, self)
        self._shortcut_redo.activated.connect(self._redo)
        self._shortcut_shift_minus = self._make_shortcut("Left", lambda: self._shift_selected_lines(-100))
        self._shortcut_shift_plus = self._make_shortcut("Right", lambda: self._shift_selected_lines(100))
        self._shortcut_add_line = self._make_shortcut("Insert", self._add_line_after_selection)
        self._shortcut_add_line_new = self._make_shortcut("Ctrl+N", self._add_line_after_selection)
        self._shortcut_add_line_before = self._make_shortcut("Ctrl+Shift+N", self._add_line_before_selection)
        self._shortcut_delete_line = self._make_shortcut("Delete", self._delete_selected_line)

        self._shortcut_snap: QShortcut | None = None
        self._shortcut_snap_enter: QShortcut | None = None
        self._shortcut_shift_selected: QShortcut | None = None
        self._shortcut_shift_selected_enter: QShortcut | None = None
        self._shortcut_shift_all: QShortcut | None = None
        self._shortcut_shift_all_enter: QShortcut | None = None
        self.set_hotkey_bindings(self._lyrics_hotkeys)

    def _make_shortcut(self, key: str, callback) -> QShortcut:
        return lyrics_editor_hotkeys.make_shortcut(self, key, callback)
