# ui/track_list_widget.py
from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, QItemSelectionModel, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from core.tracklist_models import DownloadState, LyricsState
from db.database import (
    get_directories,
    get_duplicate_track_ids,
    get_track_by_id,
    get_track_list_rows,
)
from db.query_modules.track_queries import get_track_letter_counts
from ui.delegates.actions_delegate import ActionsDelegate
from ui.delegates.lyrics_status_delegate import LyricsStatusDelegate
from ui.delegates.track_info_delegate import TrackInfoDelegate
from ui.library_routes import LibraryRoute, albums_detail, artists_detail
from ui.models.track_table_model import TrackTableModel
from ui.spacing import set_layout_spacing
from ui.style_loader import load_stylesheet
from ui.widgets.alpha_index_widget import AlphaIndexWidget
from ui.widgets.empty_state_widget import EmptyStateWidget
from ui.widgets.sortable_header_view import SortableHeaderView
from ui.widgets.table_pagination import TablePaginationBar
from ui.widgets.track_list_rows import build_track_list_rows
from ui.workers.bulk_lyrics_export_worker import TrackExportScope

TRACK_NUMBER_COLUMN_WIDTH = 56
TRACK_DURATION_COLUMN_WIDTH = 92
TRACK_LYRICS_COLUMN_WIDTH = 150
TRACK_LYRICS_COLUMN_COMPACT_WIDTH = 104
TRACK_INFO_COLUMN_MIN_WIDTH = 180
TRACK_ACTIONS_COLUMN_WIDTH = 142


class TrackListWidget(QWidget):
    previewTrack = Signal(object)  # track_id or None
    playTrack = Signal(int)       # track_id
    refreshTrack = Signal(int)    # track_id
    bulkRefreshRequested = Signal(list)  # track_ids
    downloadLyrics = Signal(int)  # track_id
    exportLyricsFiles = Signal(int)  # track_id
    importLyricsFile = Signal(int, str)  # track_id, file_path
    bulkAISyncRequested = Signal(list)
    bulkDownloadRequested = Signal(list, str)  # track_ids, mode
    bulkPublishRequested = Signal(list, bool)   # track_ids, is_synced
    openArtist = Signal(int)
    openAlbum = Signal(int)
    navigateRequested = Signal(object)
    markInstrumental = Signal(list)        # list[int]
    unmarkInstrumental = Signal(list)      # list[int]
    clearFiltersRequested = Signal()
    configureFoldersRequested = Signal()
    cleanupLyricsRequested = Signal(list)  # track_ids

    def __init__(self, app_state, *, show_bulk_context_actions: bool = True):
        super().__init__()
        self._restoring_selection = False
        self._show_duration = True
        self.app_state = app_state
        self._show_bulk_context_actions = show_bulk_context_actions
        self._active = True
        self._page_size = 250
        self._search = ""
        self._filters = {
            "synced": True,
            "plain": True,
            "instrumental": False,
            "none": True,
            "unsaved": False,
        }
        self._artist_id: int | None = None
        self._album_id: int | None = None
        self._artist_ids: list[int] | None = None
        self._album_ids: list[int] | None = None
        self._scope_label: str = ""
        self._scope_banner_enabled = True
        self._download_states: dict[int, DownloadState] = {}
        self._sort_column = 1
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._has_more_rows = False
        self._loading_more = False
        self._page_index = 0
        self._explicit_page_request = False
        self._duplicate_ids: set[int] = set()
        self._ui_scale = 1.0
        self._drag_lyrics_path = ""
        self._letter_prefix: str | None = None
        self._alpha_page: int = 0

        self.scope_bar = QWidget()
        self.scope_bar.setObjectName("TrackScopeBar")
        scope_layout = QHBoxLayout(self.scope_bar)
        scope_layout.setContentsMargins(10, 6, 10, 6)
        scope_layout.setSpacing(8)
        self.scope_label = QLabel("")
        self.scope_label.setObjectName("TrackScopeLabel")
        self.scope_clear_btn = QPushButton("Clear Filter")
        self.scope_clear_btn.setObjectName("TrackScopeClearButton")
        self.scope_clear_btn.clicked.connect(self.clearFiltersRequested.emit)
        scope_layout.addWidget(self.scope_label, 1)
        scope_layout.addWidget(self.scope_clear_btn)
        self.scope_bar.hide()

        self.stack = QStackedWidget()
        self.table = QTableView()
        self.model = TrackTableModel([])
        self.table.setModel(self.model)
        self.header = SortableHeaderView(
            Qt.Orientation.Horizontal,
            self.table,
            default_sort_column=1,
            default_sort_order=Qt.SortOrder.AscendingOrder,
            non_sortable_columns={4},
        )
        self.table.setHorizontalHeader(self.header)

        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setMouseTracking(True)
        self.table.viewport().setMouseTracking(True)
        self.table.setAcceptDrops(True)
        self.table.viewport().setAcceptDrops(True)
        self.table.viewport().installEventFilter(self)
        self._suppress_left_click_until = 0.0
        self.table.setSortingEnabled(False)
        self.header.setSortIndicator(1, Qt.SortOrder.AscendingOrder)
        self.header.sortIndicatorChanged.connect(self._on_sort_changed)
        self.table.verticalScrollBar().valueChanged.connect(self._maybe_load_more)

        self.header.setStretchLastSection(False)
        self.header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setObjectName("TrackTable")
        self._apply_column_widths()

        self.table.verticalHeader().setDefaultSectionSize(44)

        self._apply_styles()

        # Actions delegate (Download button in last column)
        self.actions = ActionsDelegate(self.table)
        self.actions.refreshClicked.connect(self.refreshTrack.emit)
        self.actions.downloadClicked.connect(self.downloadLyrics.emit)
        self.table.setItemDelegateForColumn(4, self.actions)

        self.track_info = TrackInfoDelegate(self.table, track_column=1)
        self.track_info.artistClicked.connect(self._emit_artist_navigation)
        self.track_info.albumClicked.connect(self._emit_album_navigation)
        self.table.setItemDelegateForColumn(1, self.track_info)

        self.lyrics_status = LyricsStatusDelegate(self.table)
        self.table.setItemDelegateForColumn(3, self.lyrics_status)

        # Double click -> play
        self.table.doubleClicked.connect(self._on_double_click)

        # Right-click context menu
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_context_menu)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)

        self.empty_state = EmptyStateWidget()
        self.empty_state.actionTriggered.connect(self._on_empty_state_action)

        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty_state)

        # Alpha index bar (shown in root tracks view)
        self.alpha_index = AlphaIndexWidget()
        self.alpha_index.set_page_size(self._page_size)
        self.alpha_index.letterChanged.connect(self._on_letter_changed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.scope_bar)
        layout.addWidget(self.alpha_index)
        layout.addWidget(self.stack)
        self.pagination = TablePaginationBar()
        self.pagination.previousRequested.connect(self._show_previous_page)
        self.pagination.nextRequested.connect(self._show_next_page)
        layout.addWidget(self.pagination)

        self._empty_action = ""

    def set_ui_scale(self, scale: float) -> None:
        self._ui_scale = max(0.85, min(1.5, float(scale or 1.0)))
        self.table.verticalHeader().setDefaultSectionSize(max(44, round(44 * self._ui_scale)))
        self._apply_column_widths()
        if hasattr(self.actions, "set_ui_scale"):
            self.actions.set_ui_scale(self._ui_scale)

    def set_page_size(self, size: int) -> None:
        size = max(10, min(1000, int(size)))
        if size == self._page_size:
            # Appearance changes reapply every preference; keep page and selection.
            return
        self._page_size = size
        self.alpha_index.set_page_size(self._page_size)
        self.alpha_index.reset()
        self._letter_prefix = None
        self._alpha_page = 0
        self._page_index = 0
        self._loaded_db_rows = 0
        if self._active:
            self.refresh()

    def _fit_columns(self) -> None:
        """Give up duration and spacing before the title becomes unreadable."""
        scale = self._ui_scale
        available = self.table.viewport().width() - round(
            (TRACK_NUMBER_COLUMN_WIDTH + TRACK_ACTIONS_COLUMN_WIDTH + TRACK_INFO_COLUMN_MIN_WIDTH) * scale
        )
        lyrics = 0 if self.table.isColumnHidden(3) else round(TRACK_LYRICS_COLUMN_WIDTH * scale)
        duration = round(TRACK_DURATION_COLUMN_WIDTH * scale) if self._show_duration else 0
        if lyrics and available < lyrics + duration:
            lyrics = round(TRACK_LYRICS_COLUMN_COMPACT_WIDTH * scale)
        if lyrics:
            self.table.setColumnWidth(3, lyrics)
        self.table.setColumnHidden(2, not duration or available < lyrics + duration)

    def set_show_duration_column(self, show: bool) -> None:
        self._show_duration = bool(show)
        self._fit_columns()

    def set_show_lyrics_column(self, show: bool) -> None:
        self.table.setColumnHidden(3, not bool(show))
        self._fit_columns()

    def apply_current_palette(self) -> None:
        self._apply_styles()
        self.table.viewport().update()
        self.table.update()

    def _apply_column_widths(self) -> None:
        self.table.setColumnWidth(0, round(TRACK_NUMBER_COLUMN_WIDTH * self._ui_scale))
        self.table.setColumnWidth(2, round(TRACK_DURATION_COLUMN_WIDTH * self._ui_scale))
        self.table.setColumnWidth(4, round(TRACK_ACTIONS_COLUMN_WIDTH * self._ui_scale))
        self._fit_columns()

    # -------------------------
    # External API
    # -------------------------
    def setActive(self, active: bool):
        self._active = active
        self.setVisible(active)
        if active:
            self.refresh()

    def setSearchValue(self, text: str):
        text = text or ""
        # Navigation also reapplies the search, so only a new one may leave the
        # artist or album being viewed.
        if text and text != self._search:
            self._artist_id = None
            self._album_id = None
            self._artist_ids = None
            self._album_ids = None
            self._scope_label = ""
            self._update_scope_banner()
        self._search = text
        if self._active:
            self.refresh()

    def setFilters(self, synced: bool, plain: bool, instrumental: bool, none_: bool, unsaved: bool = False):
        self._filters = {"synced": synced, "plain": plain, "instrumental": instrumental, "none": none_, "unsaved": unsaved}
        if self._active:
            self.refresh()

    def setScopeBannerEnabled(self, enabled: bool) -> None:
        self._scope_banner_enabled = bool(enabled)
        self._update_scope_banner()

    def apply_route(self, route: LibraryRoute) -> None:
        if route.tab != "tracks":
            return

        if route.mode == "root":
            self._artist_id = None
            self._album_id = None
            self._artist_ids = None
            self._album_ids = None
            self._scope_label = ""
        elif route.mode == "artist":
            self._album_id = None
            self._album_ids = None
            if len(route.artist_ids) > 1:
                values = [int(v) for v in route.artist_ids]
                self._artist_ids = values
                self._artist_id = None
            else:
                self._artist_id = int(route.artist_ids[0]) if route.artist_ids else None
                self._artist_ids = None
            self._scope_label = f"Artist: {route.artist_label}" if route.artist_label else "Artist filter active"
        elif route.mode == "album":
            self._artist_id = None
            self._artist_ids = None
            if len(route.album_ids) > 1:
                values = [int(v) for v in route.album_ids]
                self._album_ids = values
                self._album_id = None
            else:
                self._album_id = int(route.album_ids[0]) if route.album_ids else None
                self._album_ids = None
            self._scope_label = f"Album: {route.album_label}" if route.album_label else "Album filter active"

        self._update_scope_banner()
        if self._active:
            self.refresh()

    def refresh(self):
        self._page_index = 0
        self._load_rows(reset=True)

    def _show_previous_page(self) -> None:
        if self._page_index <= 0 or self._letter_prefix is not None:
            return
        self._page_index -= 1
        self._explicit_page_request = True
        try:
            self._load_rows(reset=True)
        finally:
            self._explicit_page_request = False

    def _show_next_page(self) -> None:
        if not self._has_more_rows or self._letter_prefix is not None:
            return
        self._page_index += 1
        self._explicit_page_request = True
        try:
            self._load_rows(reset=True)
        finally:
            self._explicit_page_request = False

    def _update_pagination(self) -> None:
        self.pagination.set_page_state(
            page=self._page_index,
            has_next=self._has_more_rows,
            visible=(
                self._letter_prefix is None
                and self.model.rowCount() > 0
                and self.stack.currentWidget() is self.table
            ),
        )

    def _load_rows(self, *, reset: bool) -> None:
        db = self.app_state.db
        directories = get_directories(db)
        if not directories:
            self.model.set_rows([])
            self._has_more_rows = False
            self.pagination.set_page_state(page=0, has_next=False, visible=False)
            self._show_empty_state(
                icon_name="folder-open.svg",
                title="No music folders yet",
                body="Add one or more folders to build your library and start browsing tracks.",
                action_text="Open Music Folders",
                action_key="configure-folders",
            )
            return

        is_root_mode = (self._artist_id is None and not self._artist_ids and self._album_id is None and not self._album_ids)
        self.alpha_index.setVisible(is_root_mode)

        if is_root_mode and self._letter_prefix is not None:
            db_offset = self._alpha_page * self._page_size
            rows = get_track_list_rows(
                db=db,
                search_query=self._search,
                synced_lyrics_tracks=self._filters["synced"],
                plain_lyrics_tracks=self._filters["plain"],
                instrumental_tracks=self._filters["instrumental"],
                no_lyrics_tracks=self._filters["none"],
                unsaved_draft_only=self._filters.get("unsaved", False),
                limit=self._page_size,
                offset=db_offset,
                artist_id=self._artist_id,
                album_id=self._album_id,
                artist_ids=self._artist_ids,
                album_ids=self._album_ids,
                sort_column=self._sort_column,
                sort_order="desc" if self._sort_order == Qt.SortOrder.DescendingOrder else "asc",
                letter_prefix=self._letter_prefix,
            )
            self._has_more_rows = False
            visible_rows = rows
        else:
            rows = get_track_list_rows(
                db=db,
                search_query=self._search,
                synced_lyrics_tracks=self._filters["synced"],
                plain_lyrics_tracks=self._filters["plain"],
                instrumental_tracks=self._filters["instrumental"],
                no_lyrics_tracks=self._filters["none"],
                unsaved_draft_only=self._filters.get("unsaved", False),
                limit=self._page_size + 1,
                offset=(
                    self._page_index * self._page_size
                    if self._explicit_page_request
                    else (0 if reset else self.model.rowCount())
                ),
                artist_id=self._artist_id,
                album_id=self._album_id,
                artist_ids=self._artist_ids,
                album_ids=self._album_ids,
                sort_column=self._sort_column,
                sort_order="desc" if self._sort_order == Qt.SortOrder.DescendingOrder else "asc",
            )
            self._has_more_rows = len(rows) > self._page_size
            visible_rows = rows[: self._page_size]

        if reset:
            self._duplicate_ids = get_duplicate_track_ids(db)

        ui_rows = build_track_list_rows(visible_rows, self._download_states, self._duplicate_ids)

        if reset:
            self.model.set_rows(ui_rows)
        else:
            self.model.append_rows(ui_rows)
        self._loading_more = False
        if self.model.rowCount():
            self.stack.setCurrentWidget(self.table)
        elif self._letter_prefix is not None:
            self._show_empty_state(
                icon_name="search-x.svg",
                title=f"No tracks under '{self._letter_prefix}'",
                body="Try selecting a different letter or click 'All' to show all tracks.",
                action_text="Show All",
                action_key="show-all",
            )
        else:
            self._show_empty_state(
                icon_name="search-x.svg",
                title="No tracks match the current filters",
                body="Try clearing the search or relaxing the lyric filters to show more tracks.",
                action_text="Clear Filters",
                action_key="clear-filters",
            )

        self._update_pagination()

        if reset and is_root_mode:
            self._refresh_letter_counts()

    def current_track_id(self) -> int | None:
        sm = self.table.selectionModel()
        if sm is None or not sm.hasSelection():
            return None
        idxs = sm.selectedRows()
        if not idxs:
            return None
        try:
            return int(self.model.track_id_at(idxs[0].row()))
        except (ValueError, IndexError, AttributeError):
            return None

    # -------------------------
    # UI Events
    # -------------------------
    def _on_double_click(self, index):
        if not index.isValid():
            return
        track_id = self.model.track_id_at(index.row())
        if track_id is not None:
            self.playTrack.emit(int(track_id))

    def _on_selection_changed(self, *_args) -> None:
        if self._restoring_selection:
            return
        track_id = self.selected_track_id()
        if track_id is not None:
            self.previewTrack.emit(int(track_id))
        else:
            self.previewTrack.emit(None)

    def _on_context_menu(self, pos):
        idx = self.table.indexAt(pos)
        if not idx.isValid():
            return

        # If clicked row isn't selected, select it (common UX)
        sm = self.table.selectionModel()
        if sm is not None and not sm.isRowSelected(idx.row(), idx.parent()):
            sm.setCurrentIndex(idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)

        selected_ids = self.selected_track_ids()
        if not selected_ids:
            return

        menu = QMenu(self)
        menu.setObjectName("TrackContextMenu")
        current_track_id = self.model.track_id_at(idx.row())
        focused_row = self.model.index(idx.row(), 0).data(Qt.ItemDataRole.UserRole) if idx.isValid() else None
        focused_artist_id = getattr(focused_row, "artist_id", None)
        focused_album_id = getattr(focused_row, "album_id", None)
        actions = self._build_track_context_menu(
            menu,
            selected_ids=selected_ids,
            current_track_id=current_track_id,
            focused_row=focused_row,
        )

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            self._suppress_next_table_left_click()
            return
        self._handle_track_context_menu_choice(
            chosen,
            actions,
            selected_ids=selected_ids,
            current_track_id=current_track_id,
            focused_artist_id=focused_artist_id,
            focused_album_id=focused_album_id,
        )

    @staticmethod
    def _add_context_section(menu: QMenu, title: str, detail: str = ""):
        action = QWidgetAction(menu)
        header = QWidget(menu)
        header.setObjectName("ContextMenuSection")
        header_layout = QVBoxLayout(header)
        set_layout_spacing(header_layout, margins=(10, 6, 10, 4), spacing=1)
        title_label = QLabel(title.upper())
        title_label.setObjectName("ContextMenuSectionTitle")
        header_layout.addWidget(title_label)
        if detail:
            detail_label = QLabel(detail)
            detail_label.setObjectName("ContextMenuSectionDetail")
            header_layout.addWidget(detail_label)
        action.setDefaultWidget(header)
        menu.addAction(action)
        return action

    def _build_track_context_menu(self, menu: QMenu, *, selected_ids: list[int], current_track_id: int | None, focused_row) -> dict[str, object]:
        has_focused_track = current_track_id is not None
        focused_artist_id = getattr(focused_row, "artist_id", None)
        focused_album_id = getattr(focused_row, "album_id", None)

        actions: dict[str, object] = {
            "play": menu.addAction("Play now"),
        }
        actions["play"].setEnabled(has_focused_track)

        menu.addSeparator()
        self._add_context_section(menu, "Focused Track")
        actions["open_folder"] = menu.addAction("Open containing folder")
        actions["open_artist"] = menu.addAction("Open artist")
        actions["open_album"] = menu.addAction("Open album")
        actions["download"] = menu.addAction("Download lyrics")
        actions["open_folder"].setEnabled(has_focused_track)
        actions["open_artist"].setEnabled(focused_artist_id is not None)
        actions["open_album"].setEnabled(focused_album_id is not None)
        actions["download"].setEnabled(has_focused_track)

        menu.addSeparator()
        self._add_context_section(menu, "Lyrics", f"{len(selected_ids)} selected track(s)")
        actions["ai_sync_selected"] = menu.addAction("Sync selected tracks with AI")
        actions["ai_sync_selected"].setEnabled(bool(selected_ids))
        actions["export"] = menu.addAction("Export lyrics files")
        actions["cleanup_lyrics"] = menu.addAction("Clear lyrics…")
        actions["export"].setEnabled(has_focused_track)
        actions["cleanup_lyrics"].setEnabled(bool(selected_ids))

        actions.update(
            {
                "refresh_selected": None,
                "download_selected": None,
                "download_synced": None,
                "download_plain": None,
                "mark_instrumental": None,
                "unmark_instrumental": None,
                "publish_synced": None,
                "publish_plain": None,
            }
        )
        return actions

    def _handle_track_context_menu_choice(
        self,
        chosen,
        actions: dict[str, object],
        *,
        selected_ids: list[int],
        current_track_id: int | None,
        focused_artist_id: int | None,
        focused_album_id: int | None,
    ) -> None:
        if chosen == actions.get("play"):
            if current_track_id is not None:
                self.playTrack.emit(int(current_track_id))
        elif chosen == actions.get("refresh_selected"):
            self.bulkRefreshRequested.emit(selected_ids)
        elif chosen == actions.get("open_folder"):
            if current_track_id is not None:
                self._open_track_folder(int(current_track_id))
        elif chosen == actions.get("open_artist"):
            if focused_artist_id is not None:
                self._emit_artist_navigation(int(focused_artist_id))
        elif chosen == actions.get("open_album"):
            if focused_album_id is not None:
                self._emit_album_navigation(int(focused_album_id))
        elif chosen == actions.get("download"):
            if current_track_id is not None:
                self.downloadLyrics.emit(int(current_track_id))
        elif chosen == actions.get("export"):
            if current_track_id is not None:
                self.exportLyricsFiles.emit(int(current_track_id))
        elif chosen == actions.get("ai_sync_selected"):
            self.bulkAISyncRequested.emit(selected_ids)
        elif chosen == actions.get("cleanup_lyrics"):
            self.cleanupLyricsRequested.emit(selected_ids)
        elif chosen == actions.get("download_selected"):
            self.bulkDownloadRequested.emit(selected_ids, "use_global")
        elif chosen == actions.get("download_synced"):
            self.bulkDownloadRequested.emit(selected_ids, "synced_only")
        elif chosen == actions.get("download_plain"):
            self.bulkDownloadRequested.emit(selected_ids, "plain_only")
        elif chosen == actions.get("mark_instrumental"):
            self.markInstrumental.emit(selected_ids)
        elif chosen == actions.get("unmark_instrumental"):
            self.unmarkInstrumental.emit(selected_ids)
        elif chosen == actions.get("publish_synced"):
            self.bulkPublishRequested.emit(selected_ids, True)
        elif chosen == actions.get("publish_plain"):
            self.bulkPublishRequested.emit(selected_ids, False)

    def eventFilter(self, watched, event):
        if watched is self.table.viewport() and event.type() == QEvent.Type.Leave:
            self.actions.clear_hover(self.table)
        if watched is self.table.viewport() and event.type() == QEvent.Type.Resize:
            self._fit_columns()

        if watched is self.table.viewport() and event.type() in {
            QEvent.Type.DragEnter,
            QEvent.Type.DragMove,
            QEvent.Type.Drop,
        }:
            if event.type() == QEvent.Type.DragEnter:
                self._drag_lyrics_path = self._lyrics_file_from_mime(event.mimeData(), check_exists=True)
            lyrics_path = self._drag_lyrics_path
            idx = self.table.indexAt(self._event_position(event))
            track_id = self.model.track_id_at(idx.row()) if idx.isValid() else None
            if lyrics_path and track_id is not None:
                event.acceptProposedAction()
                if event.type() == QEvent.Type.Drop:
                    self.importLyricsFile.emit(int(track_id), lyrics_path)
                    self._drag_lyrics_path = ""
                return True
            if event.type() == QEvent.Type.Drop:
                self._drag_lyrics_path = ""

        if watched is self.table.viewport() and event.type() in {
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.MouseButtonDblClick,
        } and (
            event.button() == Qt.MouseButton.LeftButton
            and time.monotonic() < self._suppress_left_click_until
        ):
            event.accept()
            return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _event_position(event):
        if hasattr(event, "position"):
            return event.position().toPoint()
        return event.pos()

    @staticmethod
    def _lyrics_file_from_mime(mime_data, *, check_exists: bool = False) -> str:
        if not mime_data.hasUrls():
            return ""
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            path = url.toLocalFile()
            if Path(path).suffix.lower() in {".lrc", ".txt"} and (not check_exists or Path(path).is_file()):
                return str(path)
        return ""

    def _suppress_next_table_left_click(self) -> None:
        self._suppress_left_click_until = time.monotonic() + 0.35

    def _open_track_folder(self, track_id: int) -> bool:
        track = get_track_by_id(self.app_state.db, int(track_id))
        file_path = str(track.file_path or "").strip()
        if not file_path:
            return False
        folder = Path(file_path).expanduser().parent
        if not str(folder) or not folder.exists():
            return False
        return QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _emit_artist_navigation(self, artist_id: int) -> None:
        self.openArtist.emit(int(artist_id))
        self.navigateRequested.emit(artists_detail((int(artist_id),)))

    def _emit_album_navigation(self, album_id: int) -> None:
        self.openAlbum.emit(int(album_id))
        self.navigateRequested.emit(albums_detail((int(album_id),)))

    def set_now_playing(self, track_id: int | None):
        if track_id is None:
            self.table.clearSelection()
            return

        row = self.model.row_for_track_id(track_id)
        if row < 0:
            return  # track not in current filtered view

        idx = self.model.index(row, 0)
        sm = self.table.selectionModel()
        if sm is None:
            return

        sm.setCurrentIndex(idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self.table.scrollTo(idx, QTableView.ScrollHint.PositionAtCenter)

    def current_queue_track_ids(self) -> list[int]:
        return self.model.all_track_ids()

    def export_scope(self) -> TrackExportScope:
        return TrackExportScope(
            search_query=self._search,
            synced_lyrics_tracks=self._filters["synced"],
            plain_lyrics_tracks=self._filters["plain"],
            instrumental_tracks=self._filters["instrumental"],
            no_lyrics_tracks=self._filters["none"],
            unsaved_draft_only=self._filters.get("unsaved", False),
            artist_id=self._artist_id,
            album_id=self._album_id,
            artist_ids=tuple(self._artist_ids or ()),
            album_ids=tuple(self._album_ids or ()),
            sort_column=self._sort_column,
            sort_order="desc" if self._sort_order == Qt.SortOrder.DescendingOrder else "asc",
        )

    def selected_track_id(self) -> int | None:
        idx = self.table.currentIndex()
        if not idx.isValid():
            return None
        return self.model.track_id_at(idx.row())

    def setArtistFilter(self, artist_id: int | Sequence[int] | None):
        if isinstance(artist_id, Sequence) and not isinstance(artist_id, (str, bytes)):
            values = [int(v) for v in artist_id]
            self._artist_ids = values or None
            self._artist_id = values[0] if len(values) == 1 else None
        else:
            self._artist_id = int(artist_id) if artist_id is not None else None
            self._artist_ids = None
        if self._artist_id is None and self._artist_ids is None:
            self._scope_label = ""
        elif not self._scope_label.startswith("Artist: "):
            self._scope_label = "Artist filter active"
        self._update_scope_banner()
        if self._active:
            self.refresh()

    def setArtistFilterLabel(self, label: str) -> None:
        self._scope_label = f"Artist: {label}" if label else "Artist filter active"
        self._update_scope_banner()

    def setAlbumFilter(self, album_id: int | Sequence[int] | None):
        if isinstance(album_id, Sequence) and not isinstance(album_id, (str, bytes)):
            values = [int(v) for v in album_id]
            self._album_ids = values or None
            self._album_id = values[0] if len(values) == 1 else None
        else:
            self._album_id = int(album_id) if album_id is not None else None
            self._album_ids = None
        if self._album_id is None and self._album_ids is None:
            self._scope_label = ""
        elif not self._scope_label.startswith("Album: "):
            self._scope_label = "Album filter active"
        self._update_scope_banner()
        if self._active:
            self.refresh()

    def setAlbumFilterLabel(self, label: str) -> None:
        self._scope_label = f"Album: {label}" if label else "Album filter active"
        self._update_scope_banner()

    def selected_track_ids(self) -> list[int]:
        sm = self.table.selectionModel()
        if sm is None or not sm.hasSelection():
            return []
        ids: list[int] = []
        for idx in sm.selectedRows():
            tid = self.model.track_id_at(idx.row())
            if tid is not None:
                ids.append(int(tid))
        # keep stable order (row order)
        return ids

    def restore_selection(self, track_ids: set[int]):
        if not track_ids:
            return
        sm = self.table.selectionModel()
        if sm is None:
            return

        # The current index is invalid after a model reset. Reporting the steps
        # below as user selection changes would clear the open lyrics.
        first_idx = None
        self._restoring_selection = True
        try:
            sm.clearSelection()
            for row in range(self.model.rowCount()):
                tid = self.model.track_id_at(row)
                if tid is None:
                    continue
                if int(tid) in track_ids:
                    idx = self.model.index(row, 0)
                    sm.select(idx, QItemSelectionModel.Select | QItemSelectionModel.Rows)
                    if first_idx is None:
                        first_idx = idx
            if first_idx is not None:
                sm.setCurrentIndex(first_idx, QItemSelectionModel.Current | QItemSelectionModel.Rows)
        finally:
            self._restoring_selection = False

        if first_idx is not None:
            self.table.scrollTo(first_idx, QTableView.ScrollHint.PositionAtCenter)

    def _apply_styles(self):
        self.setStyleSheet(load_stylesheet("data_table.qss", table_name="TrackTable"))

    def _update_scope_banner(self) -> None:
        if not self._scope_banner_enabled:
            self.scope_bar.hide()
            self.scope_label.setText("")
            return
        active = bool(
            self._artist_id is not None
            or self._album_id is not None
            or self._artist_ids
            or self._album_ids
        )
        self.scope_bar.setVisible(active)
        if not active:
            self.scope_label.setText("")
            return
        detail = self._scope_label.strip() or "Library filter active"
        self.scope_label.setText(f"Showing a filtered view. {detail}")

    def _show_empty_state(self, *, icon_name: str, title: str, body: str, action_text: str, action_key: str) -> None:
        self._empty_action = action_key
        self.empty_state.configure(
            icon_name=icon_name,
            title=title,
            body=body,
            action_text=action_text,
        )
        self.stack.setCurrentWidget(self.empty_state)

    def _on_empty_state_action(self) -> None:
        if self._empty_action == "clear-filters":
            self.clearFiltersRequested.emit()
        elif self._empty_action == "configure-folders":
            self.configureFoldersRequested.emit()
        elif self._empty_action == "show-all":
            self.alpha_index.reset()
            self._letter_prefix = None
            self._alpha_page = 0
            self.refresh()

    def _on_letter_changed(self, letter: str, page: int) -> None:
        self._letter_prefix = letter if letter else None
        self._alpha_page = page
        self._load_rows(reset=True)

    def _refresh_letter_counts(self) -> None:
        try:
            counts = get_track_letter_counts(
                db=self.app_state.db,
                search_query=self._search,
                synced_lyrics_tracks=self._filters["synced"],
                plain_lyrics_tracks=self._filters["plain"],
                instrumental_tracks=self._filters["instrumental"],
                no_lyrics_tracks=self._filters["none"],
                unsaved_draft_only=self._filters.get("unsaved", False),
                artist_id=self._artist_id,
                album_id=self._album_id,
                artist_ids=self._artist_ids,
                album_ids=self._album_ids,
            )
            self.alpha_index.refresh(counts)
        except Exception:  # noqa: BLE001, S110
            pass

    def set_ignore_articles(self, ignore: bool) -> None:
        self.alpha_index.set_ignore_articles(ignore)

    def set_download_state(self, track_id: int, state: str | DownloadState) -> None:
        normalized = state if isinstance(state, DownloadState) else DownloadState(str(state))
        self._download_states[int(track_id)] = normalized
        row = self.model.row_for_track_id(int(track_id))
        if row < 0:
            return
        current = self.model._rows[row]
        self.model._rows[row] = replace(current, download_state=normalized)
        idx = self.model.index(row, 3)
        self.model.dataChanged.emit(idx, idx, [Qt.DisplayRole, Qt.UserRole])

    def set_dirty_lyrics_state(self, track_id: int, has_dirty_lyrics: bool) -> None:
        row = self.model.row_for_track_id(int(track_id))
        if row < 0:
            return
        current = self.model._rows[row]
        self.model._rows[row] = replace(current, has_dirty_lyrics=bool(has_dirty_lyrics))
        idx = self.model.index(row, 3)
        self.model.dataChanged.emit(idx, idx, [Qt.DisplayRole, Qt.ForegroundRole, Qt.FontRole, Qt.UserRole])

    def update_track_lyrics_state(self, track_id: int, lyrics_state: LyricsState) -> None:
        row = self.model.row_for_track_id(int(track_id))
        if row < 0:
            return
        current = self.model._rows[row]
        self.model._rows[row] = replace(current, lyrics_state=lyrics_state, has_dirty_lyrics=False)
        idx = self.model.index(row, 2)
        self.model.dataChanged.emit(idx, idx, [Qt.DisplayRole, Qt.ForegroundRole, Qt.FontRole, Qt.UserRole])

    def get_download_state(self, track_id: int) -> DownloadState:
        return self._download_states.get(int(track_id), DownloadState.IDLE)

    def _on_sort_changed(self, column: int, order: Qt.SortOrder) -> None:
        if column == 4:
            return
        self._sort_column = int(column)
        self._sort_order = order
        if self._active:
            self.refresh()

    def _maybe_load_more(self, value: int) -> None:
        # Indexed paging replaces the old implicit load-more-on-scroll behavior.
        # Keep the slot connected for compatibility with existing table setup.
        return
