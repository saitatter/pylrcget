import logging
import sqlite3
from dataclasses import replace

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.request_pacing import lrclib_request_pacer
from core.tracklist_models import LyricsState
from db.queries import (
    clear_track_dirty_lyrics,
    get_album_by_id,
    get_artist_by_id,
    get_config,
    get_directories,
    get_track_by_id,
    mark_tracks_instrumental,
    unmark_tracks_instrumental,
)
from lyrics.source_settings import load_lyrics_source_settings
from ui.constants import (
    DIRTY_LYRICS_FLUSH_MS,
    FEEDBACK_RESET_MS,
    LIBRARY_NAV_BAR_HEIGHT,
    LIBRARY_PANE_MIN_WIDTH,
    LYRICS_PANE_MIN_WIDTH,
    PLAYBACK_SPEED_SAVE_MS,
    PLAYBACK_VOLUME_SAVE_MS,
    SEARCH_DEBOUNCE_MS,
)
from ui.controllers.ai_batch_sync_controller import (
    AIBatchSyncController,
)
from ui.controllers.lyrics_cleanup_controller import LyricsCleanupController
from ui.controllers.lyrics_download_controller import LyricsDownloadController
from ui.controllers.lyrics_output_controller import LyricsOutputController
from ui.controllers.navigation_controller import NavigationController
from ui.controllers.publish_history_controller import PublishHistoryController
from ui.controllers.top_bar_controller import TopBarController
from ui.controllers.track_maintenance_controller import TrackMaintenanceController
from ui.dialogs.about_dialog import AboutDialog
from ui.dialogs.first_run_dialog import FirstRunDialog
from ui.dialogs.music_folders_dialog import MusicFoldersDialog
from ui.icon_loader import load_app_icon
from ui.library_routes import (
    LibraryRoute,
    deserialize_route,
    tracks_album,
    tracks_all,
    tracks_artist,
)
from ui.main_window_parts import (
    canonical_lyrics_pair,
    library_actions,
    library_filters,
    lyrics_actions,
    preferences,
)
from ui.main_window_parts.ai_sync import AiSyncMixin
from ui.main_window_parts.file_drop import FileDropMixin
from ui.main_window_parts.lyrics_files import LyricsFilesMixin
from ui.main_window_parts.lyrics_panes import LyricsPanesMixin
from ui.main_window_parts.playback import PlaybackMixin
from ui.main_window_parts.selection_bar import SelectionBarMixin
from ui.player_bar import PlayerBar
from ui.services.feedback import (
    normalize_notify_type,
    notify_user,
)
from ui.services.logging_preferences import apply_logging_verbosity
from ui.spacing import SPACE_1, SPACE_2, SPACE_3, set_layout_spacing
from ui.widgets.album_artist_list_widget import AlbumArtistListWidget
from ui.widgets.album_list_widget import AlbumListWidget
from ui.widgets.artist_list_widget import ArtistListWidget
from ui.widgets.download_progress_overlay import DownloadProgressOverlay
from ui.widgets.hotkey_hints import HotkeyHintManager
from ui.widgets.library_navigation_tab_bar import LibraryNavigationTabBar
from ui.widgets.log_panel import LogPanel, QtLogHandler
from ui.widgets.lrclib_browser_widget import LrclibBrowserWidget
from ui.widgets.lyrics_editor_widget import LyricsEditorWidget
from ui.widgets.lyrics_pane_splitter import LyricsPaneSplitter
from ui.widgets.my_lrclib_widget import MyLrclibWidget
from ui.widgets.toast import ToastManager
from ui.widgets.track_list_widget import TrackListWidget

logger = logging.getLogger(__name__)

DEFAULT_WINDOW_WIDTH = 1200
DEFAULT_WINDOW_HEIGHT = 760
LYRICS_ACTIVITY_MIN_HEIGHT = 300


class MainWindow(
    SelectionBarMixin,
    FileDropMixin,
    PlaybackMixin,
    AiSyncMixin,
    LyricsFilesMixin,
    LyricsPanesMixin,
    QMainWindow,
):
    @staticmethod
    def _display_album_name(value: str | None) -> str:
        text = (value or "").strip()
        if text.casefold() in {"", "album", "unknown album"}:
            return "N/A"
        return text

    @staticmethod
    def _display_artist_name(value: str | None) -> str:
        text = (value or "").strip()
        if text.casefold() in {"", "artist", "unknown artist"}:
            return "N/A"
        return text

    def __init__(self, app_state):
        super().__init__()
        self.setWindowTitle("PyLrcGet")
        self.setWindowIcon(load_app_icon())
        self.resize(DEFAULT_WINDOW_WIDTH, DEFAULT_WINDOW_HEIGHT)
        self.setAcceptDrops(True)
        self.app_state = app_state
        lrclib_request_pacer.configure(
            load_lyrics_source_settings(get_config(app_state.db).ui_state_json)["lrclib"]["request_interval_s"]
        )

        self._queue_ids: list[int] = []
        self._queue_index: int = -1
        self._editing_track_id: int | None = None
        self._editing_saved_lyrics: tuple[str, str] = ("", "")
        self._loading_lyrics_views = False
        self._refresh_default_label = "Global Actions"
        self._pending_playback_speed: float | None = None
        self._pending_playback_volume: float | None = None
        self._ai_sync_worker = None
        self._track_refresh_worker = None
        self._dirty_lyrics_timer = QTimer(self)
        self._dirty_lyrics_timer.setSingleShot(True)
        self._dirty_lyrics_timer.setInterval(DIRTY_LYRICS_FLUSH_MS)
        self._dirty_lyrics_timer.timeout.connect(self._flush_dirty_lyrics)
        # The edited track with its latest text, until the draft is stored.
        self._pending_dirty_lyrics: tuple[int, str, str] | None = None
        self._recent_toast_messages: set[str] = set()
        self.hotkey_hints = HotkeyHintManager(self)
        self.scanner = None
        self._playback_speed_save_timer = QTimer(self)
        self._playback_speed_save_timer.setSingleShot(True)
        self._playback_speed_save_timer.setInterval(PLAYBACK_SPEED_SAVE_MS)
        self._playback_speed_save_timer.timeout.connect(self._flush_playback_speed)
        self._playback_volume_save_timer = QTimer(self)
        self._playback_volume_save_timer.setSingleShot(True)
        self._playback_volume_save_timer.setInterval(PLAYBACK_VOLUME_SAVE_MS)
        self._playback_volume_save_timer.timeout.connect(self._flush_playback_volume)
        self._search_apply_timer = QTimer(self)
        self._search_apply_timer.setSingleShot(True)
        self._search_apply_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_apply_timer.timeout.connect(self._apply_library_search)
        self._global_shortcuts: dict[str, QShortcut | None] = {
            "play_pause": None,
            "play_next": None,
            "play_previous": None,
            "save_lyrics": None,
            "focus_search": None,
            "clear_search": None,
            "toggle_hotkey_hints": None,
        }
        # --- Player signals ---
        if self.app_state.player:
            self.app_state.player.trackChanged.connect(self._on_player_track_changed)
            self.app_state.player.statusChanged.connect(self._on_player_status_changed)

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.layout = QVBoxLayout(self.central_widget)
        set_layout_spacing(self.layout, margins=0, spacing=0)
        self.content_widget = QWidget()
        self.content_layout = QVBoxLayout(self.content_widget)
        set_layout_spacing(
            self.content_layout,
            margins=(SPACE_3, SPACE_3, SPACE_3, 0),
            spacing=SPACE_3,
        )
        self.layout.addWidget(self.content_widget, 1)

        self.toasts = ToastManager(self.central_widget)
        self.app_state.notification.connect(self._on_notify)
        self._ui_log_handler = QtLogHandler()
        self._ui_log_handler.setLevel(logging.INFO)
        self._ui_log_handler.setFormatter(
            logging.Formatter("%(asctime)s  %(levelname)s  %(name)s: %(message)s", "%H:%M:%S")
        )
        logging.getLogger().addHandler(self._ui_log_handler)
        self._apply_logging_preferences(get_config(self.app_state.db))

        # --- Top controls (search + filters) ---
        self.top_bar = TopBarController(
            on_refresh=self.refresh_library,
            on_download_missing=self._download_missing_lyrics,
            on_export_library=self._export_library_tracks,
            on_open_settings=self.open_config_modal,
            on_open_about=self.open_about_modal,
            on_toggle_logs=self._toggle_logs_panel,
            on_toggle_hotkey_hints=self._toggle_hotkey_hints,
            on_schedule_search=self._schedule_library_search,
            on_filter_changed=self._apply_track_filters,
            parent=self,
        )
        self.content_layout.addWidget(self.top_bar)

        self.nav_bar = QWidget()
        self.nav_bar.setObjectName("LibraryNavBar")
        self.nav_bar.setFixedHeight(LIBRARY_NAV_BAR_HEIGHT)
        nav_layout = QHBoxLayout(self.nav_bar)
        self.nav_layout = nav_layout
        set_layout_spacing(nav_layout, margins=(SPACE_2, 0, SPACE_2, 0), spacing=SPACE_2)
        self.breadcrumbs = QWidget()
        self.breadcrumbs.setObjectName("LibraryBreadcrumbs")
        self.breadcrumbs.setFixedHeight(LIBRARY_NAV_BAR_HEIGHT)
        self.breadcrumbs_layout = QHBoxLayout(self.breadcrumbs)
        set_layout_spacing(self.breadcrumbs_layout, margins=0, spacing=SPACE_1)
        nav_layout.addWidget(self.breadcrumbs, 1)
        self.content_layout.addWidget(self.nav_bar)

        # --- Tabs ---
        self.tabs = QTabWidget()
        self.tabs.setObjectName("MainTabs")
        self.tabs.setTabBar(LibraryNavigationTabBar())
        self.tabs.tabBar().setObjectName("MainNavigationTabBar")
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setDrawBase(False)

        # Tracks tab
        self.tracks_tab = QWidget()
        tracks_layout = QVBoxLayout(self.tracks_tab)
        set_layout_spacing(tracks_layout, margins=0, spacing=SPACE_2)

        splitter = LyricsPaneSplitter(Qt.Orientation.Horizontal)
        self.content_splitter = splitter

        self.track_pane = QWidget()
        track_pane_layout = QVBoxLayout(self.track_pane)
        set_layout_spacing(track_pane_layout, margins=0, spacing=SPACE_2)
        (
            self.selection_actions_bar,
            self.selection_actions_label,
            self.selection_action_buttons,
        ) = self._create_selection_actions_bar()

        self.track_list = TrackListWidget(self.app_state, show_bulk_context_actions=False)
        track_pane_layout.addWidget(self.track_list, 1)
        splitter.addWidget(self.track_pane)

        self.lyrics_view = LyricsEditorWidget()
        self.lyrics_view.show_none("Select a track to see lyrics")
        self._wire_lyrics_view(self.lyrics_view)

        splitter.addWidget(self.lyrics_view)

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, True)
        self.track_pane.setMinimumWidth(LIBRARY_PANE_MIN_WIDTH)
        self.lyrics_view.setMinimumWidth(LYRICS_PANE_MIN_WIDTH)

        tracks_layout.addWidget(splitter)

        self.albums_tab = AlbumListWidget(self.app_state)
        self.albums_page = QWidget()
        albums_layout = QVBoxLayout(self.albums_page)
        set_layout_spacing(albums_layout, margins=0, spacing=SPACE_2)
        (
            self.albums_selection_actions_bar,
            self.albums_selection_actions_label,
            self.albums_selection_action_buttons,
        ) = self._create_selection_actions_bar()
        self.albums_splitter = LyricsPaneSplitter(Qt.Orientation.Horizontal)
        self.albums_splitter.addWidget(self.albums_tab)
        self.albums_lyrics_view = LyricsEditorWidget()
        self.albums_lyrics_view.show_none("Select a track to see lyrics")
        self._wire_lyrics_view(self.albums_lyrics_view)
        self.albums_splitter.addWidget(self.albums_lyrics_view)
        self.albums_splitter.setStretchFactor(0, 3)
        self.albums_splitter.setStretchFactor(1, 2)
        self.albums_splitter.setCollapsible(0, False)
        self.albums_splitter.setCollapsible(1, True)
        self.albums_tab.setMinimumWidth(LIBRARY_PANE_MIN_WIDTH)
        self.albums_lyrics_view.setMinimumWidth(LYRICS_PANE_MIN_WIDTH)
        albums_layout.addWidget(self.albums_splitter)

        self.artists_tab = ArtistListWidget(self.app_state)
        self.artists_page = QWidget()
        artists_layout = QVBoxLayout(self.artists_page)
        set_layout_spacing(artists_layout, margins=0, spacing=SPACE_2)
        (
            self.artists_selection_actions_bar,
            self.artists_selection_actions_label,
            self.artists_selection_action_buttons,
        ) = self._create_selection_actions_bar()
        self.artists_splitter = LyricsPaneSplitter(Qt.Orientation.Horizontal)
        self.artists_splitter.addWidget(self.artists_tab)
        self.artists_lyrics_view = LyricsEditorWidget()
        self.artists_lyrics_view.show_none("Select a track to see lyrics")
        self._wire_lyrics_view(self.artists_lyrics_view)
        self.artists_splitter.addWidget(self.artists_lyrics_view)
        self.artists_splitter.setStretchFactor(0, 3)
        self.artists_splitter.setStretchFactor(1, 2)
        self.artists_splitter.setCollapsible(0, False)
        self.artists_splitter.setCollapsible(1, True)
        self.artists_tab.setMinimumWidth(LIBRARY_PANE_MIN_WIDTH)
        self.artists_lyrics_view.setMinimumWidth(LYRICS_PANE_MIN_WIDTH)
        artists_layout.addWidget(self.artists_splitter)

        # --- Album Artists tab ---
        self.album_artists_tab = AlbumArtistListWidget(self.app_state)
        self.album_artists_page = QWidget()
        album_artists_layout = QVBoxLayout(self.album_artists_page)
        set_layout_spacing(album_artists_layout, margins=0, spacing=SPACE_2)
        (
            self.album_artists_selection_actions_bar,
            self.album_artists_selection_actions_label,
            self.album_artists_selection_action_buttons,
        ) = self._create_selection_actions_bar()
        self.album_artists_splitter = LyricsPaneSplitter(Qt.Orientation.Horizontal)
        self.album_artists_splitter.addWidget(self.album_artists_tab)
        self.album_artists_lyrics_view = LyricsEditorWidget()
        self.album_artists_lyrics_view.show_none("Select a track to see lyrics")
        self._wire_lyrics_view(self.album_artists_lyrics_view)
        self.album_artists_splitter.addWidget(self.album_artists_lyrics_view)
        self.album_artists_splitter.setStretchFactor(0, 3)
        self.album_artists_splitter.setStretchFactor(1, 2)
        self.album_artists_splitter.setCollapsible(0, False)
        self.album_artists_splitter.setCollapsible(1, True)
        self.album_artists_tab.setMinimumWidth(LIBRARY_PANE_MIN_WIDTH)
        self.album_artists_lyrics_view.setMinimumWidth(LYRICS_PANE_MIN_WIDTH)
        album_artists_layout.addWidget(self.album_artists_splitter)

        for selection_bar in (
            self.selection_actions_bar,
            self.albums_selection_actions_bar,
            self.artists_selection_actions_bar,
            self.album_artists_selection_actions_bar,
        ):
            self.nav_layout.addWidget(selection_bar)

        self._syncing_library_splitters = False
        self._lyrics_pane_collapsed = False
        self._lyrics_splitter_restore_sizes: list[int] | None = None
        self._connect_library_splitter_sync()
        self._connect_lyrics_pane_toggles()

        self.mylrclib_tab = MyLrclibWidget(self.app_state)
        # Hidden pages also count toward the tab height. Without a cap this one
        # squeezes the selection toolbar in short windows.
        self.mylrclib_tab.setMinimumHeight(LYRICS_ACTIVITY_MIN_HEIGHT)

        self.lrclib_browser_tab = LrclibBrowserWidget(self.app_state)
        self.lrclib_browser_tab.set_lrclib_url(
            self._normalize_lrclib_base(get_config(self.app_state.db).lrclib_instance)
        )

        self.tabs.addTab(self.tracks_tab, "Tracks")
        self.tabs.addTab(self.albums_page, "Albums")
        self.tabs.addTab(self.artists_page, "Artists")
        self.tabs.addTab(self.album_artists_page, "Album Artists")
        self.tabs.addTab(self.lrclib_browser_tab, "Lyrics Browser")
        self.tabs.addTab(self.mylrclib_tab, "Lyrics Activity")
        self.tabs.setAccessibleName("Library navigation tabs")

        self.content_layout.addWidget(self.tabs)

        # --- PlayerBar ---
        self.player_bar = PlayerBar(self.app_state.player, self)
        self.toasts.set_bottom_anchor(self.player_bar)
        self.player_bar.set_prev_next_handlers(self.play_prev, self.play_next)
        self.player_bar.playbackSpeedChanged.connect(self._persist_playback_speed)
        self.player_bar.volumeChanged.connect(self._persist_playback_volume)
        self.player_bar.artistNavigationRequested.connect(self._navigate_current_track_artist)
        self.player_bar.albumNavigationRequested.connect(self._navigate_current_track_album)
        self.player_bar.slider.installEventFilter(self)
        for view in self._all_lyrics_views():
            view.set_reaction_delay_ms(get_config(self.app_state.db).reaction_delay_ms)
            view.set_current_position_provider(self.app_state.player.position_ms if self.app_state.player else None)
        self._apply_saved_playback_speed()
        self._apply_saved_playback_volume()
        self._apply_appearance_preferences(get_config(self.app_state.db))

        self.download_overlay = DownloadProgressOverlay(self.central_widget)
        self.download_overlay.sync_to_parent()
        self.export_overlay = DownloadProgressOverlay(self.central_widget, verb="Export")
        self.export_overlay.sync_to_parent()
        self.downloads = LyricsDownloadController(
            self.app_state,
            self.download_overlay,
            normalize_lrclib_base=self._normalize_lrclib_base,
            show_status=self._show_status_message,
            current_lyrics_track_id=lambda: self._editing_track_id,
            set_track_lyrics_views=self._set_track_lyrics_views,
            refresh_visible_library_view=self._refresh_visible_library_view_after_downloads,
            refresh_history=self.mylrclib_tab.refresh,
            set_track_download_state=self._set_track_download_state_all,
            get_track_download_state=self._get_primary_track_download_state,
            parent=self,
        )
        self.download_overlay.cancelRequested.connect(self.downloads.cancel)
        self.export_overlay.cancelRequested.connect(self._cancel_lyrics_export)
        self.publish_overlay = DownloadProgressOverlay(self.central_widget, verb="Publish")
        self.publish_overlay.sync_to_parent()
        self.scan_overlay = DownloadProgressOverlay(self.central_widget, verb="Scan")
        self.scan_overlay.sync_to_parent()
        self.ai_sync_overlay = DownloadProgressOverlay(self.central_widget, verb="AI Sync")
        self.ai_sync_overlay.sync_to_parent()
        self.ai_batch_sync = AIBatchSyncController(
            get_track=self._get_ai_batch_track,
            playback_path=self._track_playback_path,
            store_result=lambda track_id, lrc: self._on_auto_sync_finished(
                True, "Draft ready", lrc, track_id, batch=True,
            ),
            overlay=self.ai_sync_overlay,
            progress_text=self._humanize_ai_sync_progress,
            parent=self,
        )
        self.publish_history = PublishHistoryController(
            self.app_state,
            normalize_lrclib_base=self._normalize_lrclib_base,
            current_player_track_id=lambda: self._editing_track_id,
            lyrics_views=self._all_lyrics_views,
            refresh_history=self.mylrclib_tab.refresh,
            show_status=self._show_status_message,
            publish_overlay=self.publish_overlay,
            parent=self,
        )
        self.lyrics_output = LyricsOutputController(
            self.app_state,
            show_status=self._show_status_message,
            lyrics_views=self._all_lyrics_views,
            export_overlay=self.export_overlay,
            parent=self,
        )
        self.lyrics_cleanup = LyricsCleanupController(
            self.app_state,
            show_status=self._show_status_message,
            parent=self,
        )
        self.track_maintenance = TrackMaintenanceController(
            self.app_state,
            window=self,
            confirm_bulk=self._confirm_bulk,
            active_track_list_widget=self._active_track_list_widget,
            refresh_visible_library_view=self._refresh_visible_library_view_after_downloads,
            show_status=self._show_status_message,
            normalize_lrclib_base=self._normalize_lrclib_base,
            parent=self,
        )
        self.publish_overlay.cancelRequested.connect(self._cancel_bulk_publish)
        self.scan_overlay.cancelRequested.connect(self._cancel_scan)
        self.ai_sync_overlay.cancelRequested.connect(self._cancel_ai_sync)

        # Background activity button — shows when an overlay is minimized
        self.download_overlay.activeChanged.connect(self._update_bg_activity_button)
        self.export_overlay.activeChanged.connect(self._update_bg_activity_button)
        self.publish_overlay.activeChanged.connect(self._update_bg_activity_button)
        self.scan_overlay.activeChanged.connect(self._update_bg_activity_button)
        self.ai_sync_overlay.activeChanged.connect(self._update_bg_activity_button)
        self.download_overlay.minimized.connect(self._update_bg_activity_button)
        self.export_overlay.minimized.connect(self._update_bg_activity_button)
        self.publish_overlay.minimized.connect(self._update_bg_activity_button)
        self.scan_overlay.minimized.connect(self._update_bg_activity_button)
        self.ai_sync_overlay.minimized.connect(self._update_bg_activity_button)
        self.download_overlay.dismissed.connect(self._update_bg_activity_button)
        self.export_overlay.dismissed.connect(self._update_bg_activity_button)
        self.publish_overlay.dismissed.connect(self._update_bg_activity_button)
        self.scan_overlay.dismissed.connect(self._update_bg_activity_button)
        self.ai_sync_overlay.dismissed.connect(self._update_bg_activity_button)
        self.top_bar.btn_bg_activity.clicked.connect(self._reopen_bg_overlay)

        self.lyrics_view.publishSyncedRequested.connect(self.publish_history.publish_synced)
        self.lyrics_view.publishPlainRequested.connect(self.publish_history.publish_plain)
        self.albums_lyrics_view.publishSyncedRequested.connect(self.publish_history.publish_synced)
        self.albums_lyrics_view.publishPlainRequested.connect(self.publish_history.publish_plain)
        self.artists_lyrics_view.publishSyncedRequested.connect(self.publish_history.publish_synced)
        self.artists_lyrics_view.publishPlainRequested.connect(self.publish_history.publish_plain)
        self.album_artists_lyrics_view.publishSyncedRequested.connect(self.publish_history.publish_synced)
        self.album_artists_lyrics_view.publishPlainRequested.connect(self.publish_history.publish_plain)

        # --- Scan progress (pretty + hidden when idle) ---
        self.scan_row = QWidget()
        scan_layout = QHBoxLayout(self.scan_row)
        set_layout_spacing(scan_layout, margins=(SPACE_3, SPACE_2, SPACE_3, SPACE_2), spacing=SPACE_2)

        self.scan_label = QLabel("Scanning…")
        self.scan_label.setObjectName("ScanLabel")
        self.scan_details = QLabel("Preparing scan…")
        self.scan_details.setObjectName("ScanDetails")

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("ScanProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)

        scan_text = QVBoxLayout()
        set_layout_spacing(scan_text, spacing=SPACE_1)
        scan_text.addWidget(self.scan_label)
        scan_text.addWidget(self.scan_details)

        self.btn_cancel_scan = QPushButton("Cancel")
        self.btn_cancel_scan.setObjectName("ScanCancelButton")
        self.btn_cancel_scan.clicked.connect(self._cancel_scan)
        self.btn_cancel_scan.setEnabled(False)

        scan_layout.addLayout(scan_text)
        scan_layout.addWidget(self.progress_bar, 1)
        scan_layout.addWidget(self.btn_cancel_scan)

        self.content_layout.addWidget(self.scan_row)
        self.scan_row.setVisible(False)
        self.scan_row.setObjectName("ScanRow")

        self.log_panel = LogPanel(self)
        self.log_panel.set_log_file_path(getattr(self.app_state, "log_path", ""))
        self.log_panel.setVisible(False)
        self.content_layout.addWidget(self.log_panel)
        self.layout.addWidget(self.player_bar)
        self._ui_log_handler.bridge.messageReady.connect(self._on_log_message)
        logging.getLogger().addHandler(self._ui_log_handler)

        self.navigation = NavigationController(
            db=self.app_state.db,
            tabs=self.tabs,
            tracks_tab=self.tracks_tab,
            albums_page=self.albums_page,
            artists_page=self.artists_page,
            album_artists_page=self.album_artists_page,
            breadcrumbs_layout=self.breadcrumbs_layout,
            apply_route=self._apply_library_route,
            display_artist_name=self._display_artist_name,
            display_album_name=self._display_album_name,
            parent=self,
        )

        # --- Signals from track list ---
        self.track_list.playTrack.connect(self.on_play_track)
        self.track_list.previewTrack.connect(self._preview_track)
        self.track_list.refreshTrack.connect(self.on_refresh_track)
        self.track_list.bulkRefreshRequested.connect(self.on_refresh_tracks)
        self.track_list.downloadLyrics.connect(self.on_download_lyrics)
        self.track_list.exportLyricsFiles.connect(self._export_track_sidecars)
        self.track_list.importLyricsFile.connect(self._import_lyrics_file_as_draft)
        self.track_list.bulkDownloadRequested.connect(self._on_bulk_download_requested)
        self.track_list.bulkAISyncRequested.connect(self._on_bulk_ai_sync_requested)
        self.track_list.bulkPublishRequested.connect(self.publish_history.publish_batch)
        self.track_list.navigateRequested.connect(self.navigate_to)
        self.track_list.markInstrumental.connect(self._on_mark_instrumental)
        self.track_list.unmarkInstrumental.connect(self._on_unmark_instrumental)
        self.track_list.clearFiltersRequested.connect(self._reset_track_filters)
        self.track_list.configureFoldersRequested.connect(self.open_config_modal)
        self.track_list.cleanupLyricsRequested.connect(self._on_cleanup_lyrics_requested)
        self.albums_tab.playTrack.connect(self.on_play_track)
        self.albums_tab.previewTrack.connect(self._preview_track)
        self.albums_tab.refreshTrack.connect(self.on_refresh_track)
        self.albums_tab.bulkRefreshRequested.connect(self.on_refresh_tracks)
        self.albums_tab.downloadLyrics.connect(self.on_download_lyrics)
        self.albums_tab.exportLyricsFiles.connect(self._export_track_sidecars)
        self.albums_tab.importLyricsFile.connect(self._import_lyrics_file_as_draft)
        self.albums_tab.bulkDownloadRequested.connect(self._on_bulk_download_requested)
        self.albums_tab.bulkAISyncRequested.connect(self._on_bulk_ai_sync_requested)
        self.albums_tab.navigateRequested.connect(self.navigate_to)
        self.albums_tab.markInstrumental.connect(self._on_mark_instrumental)
        self.albums_tab.unmarkInstrumental.connect(self._on_unmark_instrumental)
        self.albums_tab.clearFiltersRequested.connect(self._reset_track_filters)
        self.albums_tab.clearSearchRequested.connect(self._clear_library_search)
        self.albums_tab.refreshLibraryRequested.connect(self.refresh_library)
        self.albums_tab.configureFoldersRequested.connect(self.open_config_modal)
        self.albums_tab.cleanupLyricsRequested.connect(self._on_cleanup_lyrics_requested)
        self.artists_tab.playTrack.connect(self.on_play_track)
        self.artists_tab.previewTrack.connect(self._preview_track)
        self.artists_tab.refreshTrack.connect(self.on_refresh_track)
        self.artists_tab.bulkRefreshRequested.connect(self.on_refresh_tracks)
        self.artists_tab.downloadLyrics.connect(self.on_download_lyrics)
        self.artists_tab.exportLyricsFiles.connect(self._export_track_sidecars)
        self.artists_tab.importLyricsFile.connect(self._import_lyrics_file_as_draft)
        self.artists_tab.bulkDownloadRequested.connect(self._on_bulk_download_requested)
        self.artists_tab.bulkAISyncRequested.connect(self._on_bulk_ai_sync_requested)
        self.artists_tab.navigateRequested.connect(self.navigate_to)
        self.artists_tab.markInstrumental.connect(self._on_mark_instrumental)
        self.artists_tab.unmarkInstrumental.connect(self._on_unmark_instrumental)
        self.artists_tab.clearFiltersRequested.connect(self._reset_track_filters)
        self.artists_tab.clearSearchRequested.connect(self._clear_library_search)
        self.artists_tab.refreshLibraryRequested.connect(self.refresh_library)
        self.artists_tab.configureFoldersRequested.connect(self.open_config_modal)
        self.artists_tab.cleanupLyricsRequested.connect(self._on_cleanup_lyrics_requested)
        # --- Album Artists tab signals ---
        self.album_artists_tab.playTrack.connect(self.on_play_track)
        self.album_artists_tab.previewTrack.connect(self._preview_track)
        self.album_artists_tab.refreshTrack.connect(self.on_refresh_track)
        self.album_artists_tab.bulkRefreshRequested.connect(self.on_refresh_tracks)
        self.album_artists_tab.downloadLyrics.connect(self.on_download_lyrics)
        self.album_artists_tab.exportLyricsFiles.connect(self._export_track_sidecars)
        self.album_artists_tab.importLyricsFile.connect(self._import_lyrics_file_as_draft)
        self.album_artists_tab.bulkDownloadRequested.connect(self._on_bulk_download_requested)
        self.album_artists_tab.bulkAISyncRequested.connect(self._on_bulk_ai_sync_requested)
        self.album_artists_tab.navigateRequested.connect(self.navigate_to)
        self.album_artists_tab.markInstrumental.connect(self._on_mark_instrumental)
        self.album_artists_tab.unmarkInstrumental.connect(self._on_unmark_instrumental)
        self.album_artists_tab.clearFiltersRequested.connect(self._reset_track_filters)
        self.album_artists_tab.clearSearchRequested.connect(self._clear_library_search)
        self.album_artists_tab.refreshLibraryRequested.connect(self.refresh_library)
        self.album_artists_tab.configureFoldersRequested.connect(self.open_config_modal)
        self.album_artists_tab.cleanupLyricsRequested.connect(self._on_cleanup_lyrics_requested)
        self.mylrclib_tab.playTrack.connect(self.on_play_track)

        # --- Filters wiring ---
        self.top_bar.bind_tab_order(self, self.tabs)
        self._register_track_play_shortcuts()
        self._apply_hotkey_preferences(get_config(self.app_state.db))
        self._sync_download_mode_ui()

        # --- Selection counter ---
        self._selection_label = QLabel("")
        self.track_list.table.selectionModel().selectionChanged.connect(self._update_selection_counter)
        self.track_list.table.selectionModel().selectionChanged.connect(self._update_selection_actions_bar)
        self.albums_tab.track_list.table.selectionModel().selectionChanged.connect(self._update_selection_actions_bar)
        self.artists_tab.album_browser.track_list.table.selectionModel().selectionChanged.connect(self._update_selection_actions_bar)
        self.album_artists_tab.album_browser.track_list.table.selectionModel().selectionChanged.connect(self._update_selection_actions_bar)
        self.albums_tab.stack.currentChanged.connect(self._update_selection_actions_bar)
        self.artists_tab.stack.currentChanged.connect(self._update_selection_actions_bar)
        self.artists_tab.album_browser.stack.currentChanged.connect(self._update_selection_actions_bar)
        self.album_artists_tab.stack.currentChanged.connect(self._update_selection_actions_bar)
        self.album_artists_tab.album_browser.stack.currentChanged.connect(self._update_selection_actions_bar)
        self.tabs.currentChanged.connect(self._update_selection_actions_bar)
        self.tabs.currentChanged.connect(self._refresh_active_lyrics_view_layout)

        # initial load
        self._apply_track_filters()
        self.show_queued_notifications()
        self._update_responsive_layout()
        self._apply_startup_view()
        self._update_selection_actions_bar()
        self._refresh_active_lyrics_view_layout()
        QTimer.singleShot(0, self._maybe_show_first_run_onboarding)

        self._apply_styles()

        # Restore persisted window state (geometry, splitter sizes, tab index)
        self._restore_window_state()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_responsive_layout()
        if hasattr(self, "download_overlay"):
            self.download_overlay.sync_to_parent()
        if hasattr(self, "publish_overlay"):
            self.publish_overlay.sync_to_parent()
        if hasattr(self, "scan_overlay"):
            self.scan_overlay.sync_to_parent()
        if hasattr(self, "ai_sync_overlay"):
            self.ai_sync_overlay.sync_to_parent()
        if hasattr(self, "toasts"):
            self.toasts.sync_to_parent()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._flush_dirty_lyrics()
        if not self.ai_batch_sync.shutdown():
            self._show_status_message("AI sync is still shutting down. Please try closing again.")
            event.ignore()
            return
        # Cancel running workers before shutdown
        if self._ai_sync_worker is not None and self._ai_sync_worker.isRunning():
            self._ai_sync_worker.requestInterruption()
            if not self._ai_sync_worker.wait(5000):
                notify_user(
                    self.app_state,
                    "AI sync is still shutting down. Please try closing again in a moment.",
                    "warning",
                    show_status=self._show_status_message,
                    status_timeout_ms=4000,
                )
                event.ignore()
                return
        try:
            from ui.workers.ai.service import shutdown_all_ai_runtimes

            shutdown_all_ai_runtimes()
        except (ImportError, OSError, RuntimeError):
            pass
        self.downloads.cancel()
        if self.scanner is not None and self.scanner.isRunning():
            self.scanner.requestInterruption()
            self.scanner.wait(2000)
        self._save_window_state()
        self._flush_playback_speed()
        self._flush_playback_volume()
        self.navigation.flush_pending_route()
        logging.getLogger().removeHandler(self._ui_log_handler)
        super().closeEvent(event)

    # ------------------ filters ------------------
    def _apply_track_filters(self):
        library_filters.apply_track_filters(self)
        self._validate_current_selected_track()

    def _schedule_library_search(self):
        library_filters.schedule_library_search(self)

    def _apply_library_search(self):
        library_filters.apply_library_search(self)

    # ------------------ modals ------------------
    def open_config_modal(self):
        previous_config = get_config(self.app_state.db)
        dlg = MusicFoldersDialog(self.app_state, self)
        if dlg.exec():
            updated_config = get_config(self.app_state.db)
            lrclib_request_pacer.configure(
                load_lyrics_source_settings(updated_config.ui_state_json)["lrclib"]["request_interval_s"]
            )
            appearance_changed = any(
                getattr(previous_config, field) != getattr(updated_config, field)
                for field in (
                    "theme_mode",
                    "ui_scale_percent",
                    "font_size_mode",
                    "show_album_art",
                    "ignore_sort_articles",
                    "items_per_tab_page",
                )
            )
            if appearance_changed:
                self._apply_appearance_preferences(updated_config)
            if previous_config.logging_verbosity != updated_config.logging_verbosity:
                self._apply_logging_preferences(updated_config)
            if previous_config.hotkey_bindings_json != updated_config.hotkey_bindings_json:
                self._apply_hotkey_preferences(updated_config)
            if previous_config.download_lyrics_mode != updated_config.download_lyrics_mode:
                self._sync_download_mode_ui()
            if previous_config.lrclib_instance != updated_config.lrclib_instance:
                self.lrclib_browser_tab.set_lrclib_url(
                    self._normalize_lrclib_base(updated_config.lrclib_instance)
                )
            if previous_config.reaction_delay_ms != updated_config.reaction_delay_ms:
                for view in self._all_lyrics_views():
                    view.set_reaction_delay_ms(updated_config.reaction_delay_ms)
            after_dirs = get_directories(self.app_state.db)
            if dlg.directories_changed:
                if after_dirs:
                    self.refresh_library()
                else:
                    from db.database import purge_all_tracks
                    purge_all_tracks(self.app_state.db)
                    self._apply_track_filters()
            self._validate_current_selected_track()

    def _sync_download_mode_ui(self) -> None:
        config = get_config(self.app_state.db)
        self.top_bar.set_download_missing_mode(str(config.download_lyrics_mode or "prefer_synced"))

    def _apply_logging_preferences(self, config) -> None:
        level = apply_logging_verbosity(getattr(config, "logging_verbosity", "info"))
        self._ui_log_handler.setLevel(level)
        logger.debug(
            "Applied logging verbosity: %s (%s)",
            getattr(config, "logging_verbosity", "info"),
            logging.getLevelName(level),
        )

    def open_about_modal(self):
        dlg = AboutDialog(self.app_state, self)
        dlg.exec()

    def _maybe_show_first_run_onboarding(self):
        if get_directories(self.app_state.db):
            return

        self.tabs.setCurrentWidget(self.tracks_tab)
        dlg = FirstRunDialog(self)
        if dlg.exec():
            self.open_config_modal()
            if get_directories(self.app_state.db):
                self.refresh_library()

    # ------------------ scanning ------------------
    def refresh_library(self):
        library_actions.refresh_library(self)

    def _update_scan_progress(self, scanned: int, total: int, current_path: str, elapsed_s: float):
        library_actions.update_scan_progress(self, scanned, total, current_path, elapsed_s)

    def _on_notify(self, n):
        # n is core.state.Notify
        kind = normalize_notify_type(getattr(n, "notify_type", "info") or "info")

        msg = getattr(n, "message", "") or ""
        if not msg:
            return

        self._show_deduped_toast(msg, kind, 3000)

    def _on_log_message(self, level: str, message: str) -> None:
        self.log_panel.append_log(level, message)
        normalized_level = (level or "").upper()
        if normalized_level in {"ERROR", "CRITICAL"}:
            self.top_bar.set_logs_checked(True)
            self.log_panel.setVisible(True)
            self._refresh_hotkey_hints_after_layout()
            self._show_deduped_toast(message, "error", 4000)

    def _show_deduped_toast(self, message: str, notify_type: str, timeout_ms: int) -> None:
        key = f"{notify_type.lower()}::{message.strip()}"
        if key in self._recent_toast_messages:
            return
        self._recent_toast_messages.add(key)
        self.toasts.show_toast(message, notify_type=notify_type, timeout_ms=timeout_ms)
        QTimer.singleShot(
            max(1000, int(timeout_ms) + 500),
            self,
            lambda k=key: self._recent_toast_messages.discard(k),
        )

    def _scan_finished(self, ok: bool, msg: str):
        library_actions.scan_finished(self, ok, msg)

    def _cancel_scan(self):
        library_actions.cancel_scan(self)

    def _toggle_logs_panel(self, checked: bool) -> None:
        self.log_panel.setVisible(bool(checked))
        self._refresh_hotkey_hints_after_layout()

    def _refresh_hotkey_hints_after_layout(self) -> None:
        if not getattr(self, "hotkey_hints", None) or not self.hotkey_hints.is_visible:
            return
        QTimer.singleShot(0, self.hotkey_hints.refresh_positions)
        QTimer.singleShot(50, self.hotkey_hints.refresh_positions)

    # ------------------ track actions ------------------
    def _preview_track(self, track_id: int | None) -> None:
        self._flush_dirty_lyrics()
        if track_id is None:
            self._clear_selected_track_views()
            return
        try:
            track = get_track_by_id(self.app_state.db, int(track_id))
        except (sqlite3.Error, KeyError, ValueError):
            self._clear_selected_track_views()
            return
        self._editing_track_id = int(track_id)
        self._editing_saved_lyrics = canonical_lyrics_pair(track.lrc_lyrics, track.txt_lyrics)
        self._set_track_lyrics_views(track)

    def _validate_current_selected_track(self) -> None:
        editing_id = getattr(self, "_editing_track_id", None)
        if editing_id is None:
            return
        try:
            get_track_by_id(self.app_state.db, int(editing_id))
        except (sqlite3.Error, KeyError, ValueError, AttributeError):
            self._clear_selected_track_views()

    def _clear_selected_track_views(self) -> None:
        self._editing_track_id = None
        self._editing_saved_lyrics = ("", "")
        for view in self._all_lyrics_views():
            view.set_track_lyrics(
                title="No Track Selected",
                txt_lyrics="",
                lrc_lyrics="",
                instrumental=False,
                dirty_txt_lyrics=None,
                dirty_lrc_lyrics=None,
                dirty_lyrics_present=False,
            )
        for track_list in (
            getattr(self, "track_list", None),
            getattr(getattr(self, "albums_tab", None), "track_list", None),
            getattr(getattr(getattr(self, "artists_tab", None), "album_browser", None), "track_list", None),
            getattr(getattr(getattr(self, "album_artists_tab", None), "album_browser", None), "track_list", None),
        ):
            if track_list and hasattr(track_list, "table") and track_list.table.selectionModel():
                track_list.table.selectionModel().clearSelection()

    def _normalize_dirty_lyrics_state(self, track):
        if not bool(getattr(track, "dirty_lyrics_present", False)):
            return track

        dirty_lrc, dirty_txt = canonical_lyrics_pair(
            getattr(track, "dirty_lrc_lyrics", None),
            getattr(track, "dirty_txt_lyrics", None),
        )
        saved_lrc, saved_txt = canonical_lyrics_pair(
            getattr(track, "lrc_lyrics", None),
            getattr(track, "txt_lyrics", None),
        )
        if (dirty_lrc, dirty_txt) != (saved_lrc, saved_txt):
            return track

        try:
            clear_track_dirty_lyrics(self.app_state.db, int(track.id))
            cleaned = get_track_by_id(self.app_state.db, int(track.id))
        except sqlite3.Error as exc:
            logger.warning("Failed to normalize dirty lyrics state for track %s: %s", track.id, exc)
            return track

        self.track_list.set_dirty_lyrics_state(int(track.id), False)
        self.albums_tab.set_dirty_lyrics_state(int(track.id), False)
        self.artists_tab.set_dirty_lyrics_state(int(track.id), False)
        self.album_artists_tab.set_dirty_lyrics_state(int(track.id), False)
        return cleaned

    def on_refresh_track(self, track_id: int) -> None:
        self.on_refresh_tracks([int(track_id)])

    def on_refresh_tracks(self, track_ids: list[int]) -> None:
        library_actions.refresh_tracks(self, track_ids)

    # ------------------ player + notifications ------------------
    def show_queued_notifications(self):
        for n in getattr(self.app_state, "queued_notifications", []):
            self._on_notify(n)
        if hasattr(self.app_state, "queued_notifications"):
            self.app_state.queued_notifications.clear()

    # ------------------ lyrics download & save ------------------
    def on_download_lyrics(self, track_id: int):
        library_actions.on_download_lyrics(self, track_id)

    def _on_bulk_download_requested(self, track_ids: list[int], mode: str) -> None:
        library_actions.on_bulk_download_requested(self, track_ids, mode)

    def _download_missing_lyrics(self) -> None:
        library_actions.download_missing_lyrics(self)

    def _set_track_download_state_all(self, track_id: int, state: str) -> None:
        library_actions.set_track_download_state_all(self, track_id, state)

    def _get_primary_track_download_state(self, track_id: int) -> str:
        return library_actions.get_primary_track_download_state(self, track_id)

    def _show_status_message(self, message: str, timeout_ms: int | None = None) -> None:
        # Keep this callback for controllers that expose status feedback, but do
        # not render a persistent message strip above the player bar.
        return

    def _clear_status_message(self) -> None:
        self.toasts.clear_status()

    def _update_selection_counter(self):
        sm = self.track_list.table.selectionModel()
        count = len(sm.selectedRows()) if sm else 0
        if count > 1:
            self._selection_label.setText(f"{count} tracks selected")
        else:
            self._selection_label.setText("")

    def _update_search_feedback(self):
        query = self.top_bar.search_text()
        if query:
            count = self.track_list.model.rowCount()
            has_more = getattr(self.track_list, '_has_more_rows', False)
            suffix = "+" if has_more else ""
            self._show_status_message(f"{count}{suffix} result{'s' if count != 1 else ''} for \"{query}\"")
        else:
            self._clear_status_message()

    def _refresh_visible_library_view_after_downloads(self) -> None:
        editing_track_id = self._editing_track_id
        current = self.tabs.currentWidget()
        if current is self.tracks_tab:
            route = self.navigation.current_route
            self.track_list.apply_route(route if route.tab == "tracks" else tracks_all())
        elif current is self.albums_page:
            route = self.navigation.current_route
            self.albums_tab.apply_route(route if route.tab == "albums" else LibraryRoute(tab="albums", mode="root"))
        elif current is self.artists_page:
            route = self.navigation.current_route
            self.artists_tab.apply_route(route if route.tab == "artists" else LibraryRoute(tab="artists", mode="root"))
        elif current is self.album_artists_page:
            route = self.navigation.current_route
            self.album_artists_tab.apply_route(route if route.tab == "album_artists" else LibraryRoute(tab="album_artists", mode="root"))

        if editing_track_id is not None:
            active_track_list = self._active_track_list_widget()
            if active_track_list is not None:
                active_track_list.restore_selection({int(editing_track_id)})

    def _active_track_list_widget(self):
        current = self.tabs.currentWidget()
        if current is self.tracks_tab:
            return self.track_list
        if current is self.albums_page and self.albums_tab.stack.currentWidget() is self.albums_tab.track_list:
            return self.albums_tab.track_list
        if current is self.artists_page and self.artists_tab.stack.currentWidget() is self.artists_tab.album_browser:
            album_browser = self.artists_tab.album_browser
            if album_browser.stack.currentWidget() is album_browser.track_list:
                return album_browser.track_list
        if current is self.album_artists_page and self.album_artists_tab.stack.currentWidget() is self.album_artists_tab.album_browser:
            album_browser = self.album_artists_tab.album_browser
            if album_browser.stack.currentWidget() is album_browser.track_list:
                return album_browser.track_list
        return None

    @staticmethod
    def _lyrics_state_from_track(track) -> LyricsState:
        return lyrics_actions.lyrics_state_from_track(track)

    def _update_single_track_lyrics_state(self, track) -> None:
        lyrics_actions.update_single_track_lyrics_state(self, track)


    def _on_lyrics_save_requested(self, lrc: str, txt: str):
        lyrics_actions.on_lyrics_save_requested(self, lrc, txt)

    def _on_cleanup_lyrics_requested(self, track_ids: list[int]) -> None:
        lyrics_actions.cleanup_lyrics(self, track_ids)

    def _clear_current_track_lyrics(self) -> None:
        track_id = getattr(self, "_editing_track_id", None)
        if track_id is not None:
            lyrics_actions.cleanup_lyrics(self, [int(track_id)])

    def _on_propagate_lyrics_requested(self, lrc: str, txt: str) -> None:
        lyrics_actions.on_propagate_lyrics_requested(self, lrc, txt)

    def _save_lyrics_text_to_track(self, track_id: int, lrc: str, txt: str):
        return lyrics_actions.save_lyrics_text_to_track(self, track_id, lrc, txt)

    def _mark_track_lyrics_clean(self, track) -> None:
        lyrics_actions.mark_track_lyrics_clean(self, track)

    def _on_dirty_lyrics_changed(self, lrc: str, txt: str) -> None:
        lyrics_actions.on_dirty_lyrics_changed(self, lrc, txt)

    def _flush_dirty_lyrics(self) -> None:
        lyrics_actions.flush_dirty_lyrics(self)

    def _on_discard_draft_requested(self) -> None:
        lyrics_actions.on_discard_draft_requested(self)

    # ------------------ helpers ------------------
    def _normalize_lrclib_base(self, url: str) -> str:
        u = (url or "").strip().rstrip("/")
        if not u:
            u = "https://lrclib.net"
        if not u.endswith("/api"):
            u += "/api"
        return u

    def _reset_track_filters(self):
        self.top_bar.reset_track_filters()
        self.track_list.apply_route(tracks_all())
        self._apply_track_filters()

    def _clear_library_search(self) -> None:
        self.top_bar.clear_library_search()
        current = self.tabs.currentWidget()
        if current is self.tracks_tab:
            self._apply_track_filters()
        elif current is self.albums_page:
            self.albums_tab.setSearchValue("")
        elif current is self.artists_page:
            self.artists_tab.setSearchValue("")
        elif current is self.album_artists_page:
            self.album_artists_tab.setSearchValue("")
    def _download_current_track_lyrics(self):
        lyrics_actions.download_current_track_lyrics(self)

    def _search_current_track_lyrics(self):
        lyrics_actions.search_current_track_lyrics(self)

    def _export_current_track_sidecars(self):
        lyrics_actions.export_current_track_sidecars(self)

    def _save_active_lyrics(self):
        """Ctrl+S: trigger save on the currently visible lyrics editor."""
        view = self._active_lyrics_view()
        if view is None:
            return
        if view.btn_save.isEnabled():
            view._emit_save()

    def _active_lyrics_view(self) -> LyricsEditorWidget | None:
        current = self.tabs.currentWidget()
        if current is self.tracks_tab:
            return self.lyrics_view
        if current is self.albums_page:
            return self.albums_lyrics_view
        if current is self.artists_page:
            return self.artists_lyrics_view
        if current is self.album_artists_page:
            return self.album_artists_lyrics_view
        return None

    def _move_active_lyrics_selection(self, delta: int) -> bool:
        view = self._active_lyrics_view()
        if view is None:
            return False
        return view.move_selection_by_rows(delta)

    def _refresh_active_lyrics_view_layout(self, *_args) -> None:
        view = self._active_lyrics_view()
        if view is None:
            return
        view.refresh_layout()
        QTimer.singleShot(0, view.refresh_layout)

    def _focus_search(self):
        """Ctrl+F: focus the search box."""
        preferences.focus_search(self)

    def _clear_search(self):
        """Escape: clear the search box and return focus to the track list."""
        preferences.clear_search(self)

    def _toggle_hotkey_hints(self) -> None:
        preferences.toggle_hotkey_hints(self, FEEDBACK_RESET_MS)

    def _apply_hotkey_preferences(self, config) -> None:
        preferences.apply_hotkey_preferences(self, config)

    def _apply_global_shortcuts(self, bindings: dict[str, dict[str, object]]) -> None:
        preferences.apply_global_shortcuts(self, bindings)

    def _replace_global_shortcut(self, action: str, key: str, callback) -> None:
        preferences.replace_global_shortcut(self, action, key, callback)

    def _register_hotkey_hints(self, bindings: dict[str, dict[str, object]] | None = None) -> None:
        preferences.register_hotkey_hints(self, bindings)

    def _wire_lyrics_view(self, view: LyricsEditorWidget) -> None:
        view.app_state = self.app_state
        view.saveRequested.connect(self._on_lyrics_save_requested)
        view.propagateRequested.connect(self._on_propagate_lyrics_requested)
        view.dirtyDraftChanged.connect(self._on_dirty_lyrics_changed)
        view.discardDraftRequested.connect(self._on_discard_draft_requested)
        view.autoSyncRequested.connect(self._on_auto_sync_requested)
        view.seekRequested.connect(self._seek_player)
        view.downloadRequested.connect(self._download_current_track_lyrics)
        view.searchRequested.connect(self._search_current_track_lyrics)
        view.exportFilesRequested.connect(self._export_current_track_sidecars)
        view.clearLyricsRequested.connect(self._clear_current_track_lyrics)

    def eventFilter(self, watched, event):
        if watched is self.player_bar.slider and event.type() == QEvent.Type.KeyPress:
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if (
                modifiers == Qt.KeyboardModifier.NoModifier
                and event.key() == Qt.Key.Key_Up
                and self._move_active_lyrics_selection(-1)
            ):
                return True
            if (
                modifiers == Qt.KeyboardModifier.NoModifier
                and event.key() == Qt.Key.Key_Down
                and self._move_active_lyrics_selection(1)
            ):
                return True
        return super().eventFilter(watched, event)

    def _all_lyrics_views(self) -> list[LyricsEditorWidget]:
        views = [self.lyrics_view, self.albums_lyrics_view, self.artists_lyrics_view]
        if hasattr(self, "album_artists_lyrics_view"):
            views.append(self.album_artists_lyrics_view)
        return views

    def _set_track_lyrics_views(self, track) -> None:
        track = self._normalize_dirty_lyrics_state(track)
        if getattr(self, "_editing_track_id", None) == int(track.id):
            self._editing_saved_lyrics = canonical_lyrics_pair(track.lrc_lyrics, track.txt_lyrics)
        title = f"{track.artist_name} — {track.title}"
        self._loading_lyrics_views = True
        try:
            for view in self._all_lyrics_views():
                view.set_track_lyrics(
                    title=title,
                    txt_lyrics=track.txt_lyrics,
                    lrc_lyrics=track.lrc_lyrics,
                    instrumental=bool(track.instrumental),
                    dirty_txt_lyrics=getattr(track, "dirty_txt_lyrics", None),
                    dirty_lrc_lyrics=getattr(track, "dirty_lrc_lyrics", None),
                    dirty_lyrics_present=bool(getattr(track, "dirty_lyrics_present", False)),
                    track_id=int(track.id),
                )
        finally:
            self._loading_lyrics_views = False

    def _reset_refresh_feedback(self):
        preferences.reset_refresh_feedback(self)

    def _update_responsive_layout(self):
        preferences.update_responsive_layout(self)

    def _save_window_state(self):
        preferences.save_window_state(self)

    def _build_window_state_payload(self) -> dict[str, object]:
        return preferences.build_window_state_payload(self)

    def _persist_window_state_payload(self, state: dict[str, object]) -> None:
        preferences.persist_window_state_payload(self, state)

    def _restore_window_state(self):
        preferences.restore_window_state(self)

    def _load_window_state_payload(self) -> dict[str, object]:
        return preferences.load_window_state_payload(self)

    def _apply_styles(self):
        preferences.apply_styles(self)

    def _appearance_scale(self, ui_scale_percent: int) -> float:
        return preferences.appearance_scale(ui_scale_percent)

    def _apply_appearance_preferences(self, config) -> None:
        preferences.apply_appearance_preferences(self, config)
        if hasattr(self, "track_list"):
            self.track_list.set_show_lyrics_column(bool(config.show_line_count))
            self.track_list.set_show_duration_column(True)
            self.track_list.apply_current_palette()
        if hasattr(self, "albums_tab"):
            self.albums_tab.apply_current_palette()
        if hasattr(self, "artists_tab"):
            self.artists_tab.apply_current_palette()
        if hasattr(self, "album_artists_tab"):
            self.album_artists_tab.apply_current_palette()
        self._apply_styles()
        if hasattr(self, "top_bar"):
            self.top_bar.apply_current_palette()
        if hasattr(self, "albums_lyrics_view"):
            self.albums_lyrics_view._apply_styles()
        if hasattr(self, "artists_lyrics_view"):
            self.artists_lyrics_view._apply_styles()
        if hasattr(self, "album_artists_lyrics_view"):
            self.album_artists_lyrics_view._apply_styles()
        self._update_responsive_layout()

    def _clear_breadcrumbs(self) -> None:
        while self.breadcrumbs_layout.count():
            item = self.breadcrumbs_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _apply_startup_view(self) -> None:
        config = get_config(self.app_state.db)
        startup_view = str(config.startup_view or "remember_last")
        if startup_view == "albums":
            self.navigate_to(LibraryRoute(tab="albums", mode="root"), record_history=False)
            return
        if startup_view == "artists":
            self.navigate_to(LibraryRoute(tab="artists", mode="root"), record_history=False)
            return
        if startup_view == "my_lrclib":
            self.tabs.setCurrentWidget(self.mylrclib_tab)
            self._clear_breadcrumbs()
            return

        if startup_view == "remember_last" and deserialize_route(config.last_library_route) is not None:
            QTimer.singleShot(0, self.navigation.restore_last_route)
            return

        self.navigate_to(tracks_all(), record_history=False)
        if startup_view == "remember_last":
            # No persisted route to restore yet; keep the default tracks root view.
            return

    def navigate_to(self, route: LibraryRoute, *, record_history: bool = True) -> None:
        self.navigation.navigate_to(route, record_history=record_history)

    def _apply_library_route(self, route: LibraryRoute) -> None:
        if route.tab == "tracks":
            self.top_bar.clear_library_search()
            self.track_list.apply_route(route)
        elif route.tab == "albums":
            self.albums_tab.apply_route(route)
        elif route.tab == "artists":
            self.artists_tab.apply_route(route)
        elif route.tab == "album_artists":
            self.album_artists_tab.apply_route(route)
        self._schedule_library_search()

    def _apply_theme(self, theme_mode: str):
        config = get_config(self.app_state.db)
        self._apply_appearance_preferences(replace(config, theme_mode=theme_mode))

    def _on_open_album(self, album_id: int):
        try:
            album = get_album_by_id(self.app_state.db, int(album_id))
            label = self._display_album_name(album.get("album_name", ""))
        except (sqlite3.Error, KeyError, TypeError):
            label = ""
        self.navigate_to(tracks_album((int(album_id),), label=label))
    
    def _on_open_artist(self, artist_id: int):
        try:
            artist = get_artist_by_id(self.app_state.db, int(artist_id))
            label = self._display_artist_name(artist.get("artist_name", ""))
        except (sqlite3.Error, KeyError, TypeError):
            label = ""
        self.navigate_to(tracks_artist((int(artist_id),), label=label))

    def _route_for_current_track_album(self, track_id: int) -> LibraryRoute | None:
        try:
            track = get_track_by_id(self.app_state.db, int(track_id))
            if track.album_id is None:
                return None
            return tracks_album((int(track.album_id),), label=self._display_album_name(track.album_name))
        except (sqlite3.Error, KeyError, AttributeError, TypeError):
            return None

    def _route_for_current_track_artist(self, track_id: int) -> LibraryRoute | None:
        try:
            track = get_track_by_id(self.app_state.db, int(track_id))
            if track.artist_id is None:
                return None
            return tracks_artist((int(track.artist_id),), label=self._display_artist_name(track.artist_name))
        except (sqlite3.Error, KeyError, AttributeError, TypeError):
            return None

    def _navigate_current_track_album(self, track_id: int) -> None:
        route = self._route_for_current_track_album(track_id)
        if route is not None:
            self.navigate_to(route)

    def _navigate_current_track_artist(self, track_id: int) -> None:
        route = self._route_for_current_track_artist(track_id)
        if route is not None:
            self.navigate_to(route)
    
    def _confirm_bulk(self, title: str, text: str, count: int) -> bool:
        return library_actions.confirm_bulk(self, title, text, count)


    def _on_mark_instrumental(self, track_ids: list[int]):
        controller = getattr(self, "track_maintenance", None)
        if controller is not None:
            controller.mark_instrumental(track_ids)
            return
        library_actions.on_mark_instrumental(self, track_ids, mark_tracks=mark_tracks_instrumental)

    def _on_unmark_instrumental(self, track_ids: list[int]):
        controller = getattr(self, "track_maintenance", None)
        if controller is not None:
            controller.unmark_instrumental(track_ids)
            return
        library_actions.on_unmark_instrumental(self, track_ids, unmark_tracks=unmark_tracks_instrumental)

    def _cancel_bulk_publish(self) -> None:
        worker = getattr(self.publish_history, "_bulk_worker", None)
        if worker is not None and worker.isRunning():
            worker.requestInterruption()

    def _update_bg_activity_button(self, *_args) -> None:
        """Show the background-activity button when any overlay is active but hidden."""
        overlays = [
            getattr(self, "download_overlay", None),
            getattr(self, "export_overlay", None),
            getattr(self, "publish_overlay", None),
            getattr(self, "scan_overlay", None),
            getattr(self, "ai_sync_overlay", None),
        ]
        has_background_activity = any(
            overlay is not None and overlay.is_active and not overlay.isVisible()
            for overlay in overlays
        )
        self.top_bar.btn_bg_activity.setVisible(has_background_activity)

    def _reopen_bg_overlay(self) -> None:
        """Re-show whichever overlay is running in the background."""
        overlays = [
            getattr(self, "download_overlay", None),
            getattr(self, "export_overlay", None),
            getattr(self, "publish_overlay", None),
            getattr(self, "scan_overlay", None),
            getattr(self, "ai_sync_overlay", None),
        ]
        for overlay in overlays:
            if overlay is not None and overlay.is_active:
                overlay.reopen()
                break

    def _publish_instrumental_to_lrclib(self, track_ids: list[int]) -> None:
        controller = getattr(self, "track_maintenance", None)
        if controller is not None:
            controller.publish_instrumental(track_ids)
            return
        library_actions.publish_instrumental_to_lrclib(self, track_ids)
