"""Actions for the tracks selected in the visible list."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from ui.constants import LIBRARY_NAV_BAR_HEIGHT
from ui.spacing import SPACE_1, SPACE_2, set_layout_spacing


class SelectionBarMixin:
    """Actions for the tracks selected in the visible list."""

    def _create_selection_actions_bar(self):
        bar = QWidget()
        bar.setObjectName("SelectionActionsBar")
        bar.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(bar)
        set_layout_spacing(layout, margins=(SPACE_2, 0, SPACE_2, 0), spacing=SPACE_1)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        label = QLabel("No selection")
        label.setObjectName("SelectionActionsLabel")
        layout.addWidget(label)

        plain_actions = QWidget(bar)
        plain_actions.setObjectName("SelectionActionGroup")
        plain_layout = QHBoxLayout(plain_actions)
        set_layout_spacing(plain_layout, margins=0, spacing=SPACE_1)
        layout.addWidget(plain_actions)

        separator = QWidget(bar)
        separator.setObjectName("SelectionActionSeparator")
        separator.setFixedWidth(1)
        separator.setFixedHeight(20)
        layout.addWidget(separator)

        menu_actions = QWidget(bar)
        menu_actions.setObjectName("SelectionActionMenuGroup")
        menu_layout = QHBoxLayout(menu_actions)
        set_layout_spacing(menu_layout, margins=0, spacing=SPACE_1)
        layout.addWidget(menu_actions)

        buttons: list[QWidget] = []

        def add_button(text: str, tooltip: str, handler) -> QPushButton:
            button = QPushButton(text)
            button.setObjectName("SelectionActionButton")
            button.setToolTip(tooltip)
            button.clicked.connect(handler)
            plain_layout.addWidget(button)
            buttons.append(button)
            return button

        def add_menu_button(text: str, tooltip: str, menu_items: list[tuple[str, object]]) -> QToolButton:
            button = QToolButton()
            button.setObjectName("SelectionActionMenuButton")
            button.setText(text)
            button.setToolTip(tooltip)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

            menu = QMenu(button)
            for item_text, item_handler in menu_items:
                action = menu.addAction(item_text)
                action.triggered.connect(item_handler)
            button.setMenu(menu)

            menu_layout.addWidget(button)
            buttons.append(button)
            return button

        add_button(
            "Refresh",
            "Refresh the selected tracks from their source files on disk.",
            self._refresh_selected_tracks,
        )
        add_menu_button(
            "Download",
            "Download lyrics for the selected tracks using the global download mode.",
            [
                ("Use current mode", lambda: self._download_selected_tracks("use_global")),
                ("Synced only", lambda: self._download_selected_tracks("synced_only")),
                ("Plain only", lambda: self._download_selected_tracks("plain_only")),
            ],
        )
        add_button(
            "Sync with AI",
            "Synchronize lyrics for selected tracks, one at a time, as unsaved drafts.",
            lambda: self._on_bulk_ai_sync_requested(self._selected_track_ids_for_toolbar()),
        )
        add_button(
            "Export",
            "Export lyrics files for the selected tracks using the current sidecar settings.",
            self._export_selected_tracks,
        )
        add_menu_button(
            "Instrumental",
            "Mark or unmark the selected tracks as instrumental.",
            [
                ("Mark instrumental", self._mark_selected_tracks_instrumental),
                ("Unmark instrumental", self._unmark_selected_tracks_instrumental),
            ],
        )
        add_menu_button(
            "Publish",
            "Publish lyrics from the selected tracks to LRCLIB.",
            [
                ("Publish synced", lambda: self._publish_selected_tracks(True)),
                ("Publish plain", lambda: self._publish_selected_tracks(False)),
            ],
        )
        layout.addStretch(1)
        bar.setFixedHeight(LIBRARY_NAV_BAR_HEIGHT)
        bar.hide()
        return bar, label, buttons

    def _selection_bar_targets(self):
        targets = [
            (self.selection_actions_bar, self.selection_actions_label, self.selection_action_buttons, self.track_list),
            (
                self.albums_selection_actions_bar,
                self.albums_selection_actions_label,
                self.albums_selection_action_buttons,
                self.albums_tab.track_list,
            ),
            (
                self.artists_selection_actions_bar,
                self.artists_selection_actions_label,
                self.artists_selection_action_buttons,
                self.artists_tab.album_browser.track_list,
            ),
        ]
        if hasattr(self, "album_artists_selection_actions_bar"):
            targets.append(
                (
                    self.album_artists_selection_actions_bar,
                    self.album_artists_selection_actions_label,
                    self.album_artists_selection_action_buttons,
                    self.album_artists_tab.album_browser.track_list,
                )
            )
        return targets

    def _selected_track_ids_for_toolbar(self) -> list[int]:
        track_list = self._active_track_list_widget() if hasattr(self, "track_list") else None
        if track_list is None:
            return []
        return track_list.selected_track_ids()

    def _download_selected_tracks(self, mode: str) -> None:
        track_ids = self._selected_track_ids_for_toolbar()
        if track_ids:
            self._on_bulk_download_requested(track_ids, mode)

    def _refresh_selected_tracks(self) -> None:
        track_ids = self._selected_track_ids_for_toolbar()
        if track_ids:
            self.on_refresh_tracks(track_ids)

    def _export_selected_tracks(self) -> None:
        track_ids = self._selected_track_ids_for_toolbar()
        if not track_ids:
            return
        for view in self._all_lyrics_views():
            view.set_export_feedback("loading", "Exporting...")
        if not self._export_track_ids(track_ids):
            for view in self._all_lyrics_views():
                view.set_export_feedback("error", "Export Busy")

    def _mark_selected_tracks_instrumental(self) -> None:
        track_ids = self._selected_track_ids_for_toolbar()
        if track_ids:
            self._on_mark_instrumental(track_ids)

    def _unmark_selected_tracks_instrumental(self) -> None:
        track_ids = self._selected_track_ids_for_toolbar()
        if track_ids:
            self._on_unmark_instrumental(track_ids)

    def _publish_selected_tracks(self, is_synced: bool) -> None:
        track_ids = self._selected_track_ids_for_toolbar()
        if track_ids:
            self.publish_history.publish_batch(track_ids, is_synced)

    def _update_selection_actions_bar(self, *_args) -> None:
        if not hasattr(self, "selection_actions_bar"):
            return

        count = len(self._selected_track_ids_for_toolbar())
        has_selection = count > 0
        label = f"Selected tracks: {count}" if has_selection else "Selected tracks: none"
        active_track_list = self._active_track_list_widget()
        if hasattr(self, "breadcrumbs"):
            self.breadcrumbs.setVisible(not has_selection)
        for bar, bar_label, buttons, track_list in self._selection_bar_targets():
            is_active = track_list is active_track_list
            bar.setVisible(is_active and has_selection)
            if not is_active:
                continue
            bar_label.setText(label)
            for button in buttons:
                button.setEnabled(has_selection)
