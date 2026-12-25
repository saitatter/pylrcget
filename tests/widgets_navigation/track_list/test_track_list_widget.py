import tempfile

from PySide6.QtWidgets import QMenu

from db.database import initialize_database
from db.query_modules.track_queries import add_tracks
from tests.test_support import make_fs_track
from tests.widgets_navigation._shared import *


@unittest.skipUnless(HAS_QT, "PySide6 is required for widget tests")
class TrackListWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def test_apply_route_artist_refreshes_once_and_sets_scope(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        try:
            with patch.object(widget, "refresh") as refresh:
                widget.apply_route(tracks_artist((7,), label="Radiohead"))
            refresh.assert_called_once()
            self.assertEqual(widget._artist_id, 7)
            self.assertIsNone(widget._album_id)
            self.assertEqual(widget._scope_label, "Artist: Radiohead")
        finally:
            widget.deleteLater()
            app_state.db.close()

    def _widget_with_tracks(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app_state = simple_app_state(initialize_database(tmp.name))
        self.addCleanup(app_state.db.close)
        add_tracks(
            app_state.db,
            [make_fs_track(Path(f"/music/{n}.mp3"), artist="A", album="B", title=f"Song {n}") for n in range(3)],
        )
        widget = TrackListWidget(app_state)
        self.addCleanup(widget.deleteLater)
        with patch("ui.widgets.track_list_widget.get_directories", return_value=["/music"]):
            widget.refresh()
        self.assertEqual(widget.model.rowCount(), 3)
        return widget

    def test_restoring_a_selection_does_not_report_it_as_a_preview(self):
        widget = self._widget_with_tracks()
        previews = []
        widget.previewTrack.connect(previews.append)
        track_id = widget.model.track_id_at(1)
        widget.restore_selection({track_id})
        # A reload resets the model, so the restored row has no current index yet.
        widget.model.set_rows(list(widget.model._rows))
        previews.clear()
        widget.restore_selection({track_id})
        self.assertEqual(widget.selected_track_ids(), [track_id])
        self.assertEqual(previews, [])

    def test_reapplying_the_search_keeps_the_opened_artist(self):
        widget = self._widget_with_tracks()
        widget.apply_route(tracks_artist((7,), label="A"))
        widget.setSearchValue("")
        self.assertEqual(widget._artist_id, 7)
        widget.setSearchValue("song")
        self.assertIsNone(widget._artist_id)

    def test_unchanged_page_size_keeps_page_and_selection(self):
        widget = self._widget_with_tracks()
        with patch.object(widget, "refresh") as refresh:
            widget.set_page_size(widget._page_size)
            refresh.assert_not_called()
            widget.set_page_size(widget._page_size + 10)
            refresh.assert_called_once()

    def test_narrow_list_gives_up_duration_before_the_title(self):
        widget = self._widget_with_tracks()
        for width, hidden in ((520, True), (1000, False)):
            widget.resize(width, 400)
            widget.show()
            self.app.processEvents()
            self.assertEqual(widget.table.isColumnHidden(2), hidden, width)
            self.assertGreaterEqual(widget.table.columnWidth(1), 180, width)

    def test_apply_route_album_refreshes_once_and_sets_scope(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        try:
            with patch.object(widget, "refresh") as refresh:
                widget.apply_route(tracks_album((11,), label="Kid A"))
            refresh.assert_called_once()
            self.assertEqual(widget._album_id, 11)
            self.assertIsNone(widget._artist_id)
            self.assertEqual(widget._scope_label, "Album: Kid A")
        finally:
            widget.deleteLater()
            app_state.db.close()

    def test_metadata_link_navigation_targets_album_and_artist_tabs(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        routes = []
        try:
            widget.navigateRequested.connect(routes.append)

            widget._emit_artist_navigation(7)
            widget._emit_album_navigation(11)

            self.assertEqual(routes[0], artists_detail((7,)))
            self.assertEqual(routes[1], albums_detail((11,)))
        finally:
            widget.deleteLater()
            app_state.db.close()

    def test_track_metadata_delegate_handles_links_in_track_column(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        opened_albums: list[int] = []
        try:
            widget.openAlbum.connect(opened_albums.append)
            widget.model.set_rows(
                [
                    TrackListRow(
                        track_id=1,
                        title="Song",
                        artist="Radiohead",
                        artist_id=7,
                        album="Kid A",
                        album_id=11,
                        track_number=1,
                        duration_s=120,
                        lyrics_state=LyricsState.SYNCED,
                    )
                ]
            )
            widget.resize(900, 260)
            widget.show()
            self.app.processEvents()

            track_index = widget.model.index(0, 1)
            rect = widget.table.visualRect(track_index)
            option = QStyleOptionViewItem()
            option.widget = widget.table
            option.rect = rect
            option.font = widget.table.font()

            content = rect.adjusted(10, 6, -10, -6)
            meta_font = QFont(option.font)
            meta_font.setPointSize(max(meta_font.pointSize() - 1, 9))
            metrics = QFontMetrics(meta_font)
            meta_rect = QRect(content.left(), content.bottom() - metrics.height(), content.width(), metrics.height())
            _, _, _, album_rect, _ = widget.track_info._metadata_layout(
                meta_rect,
                metrics,
                widget.model._rows[0],
            )
            pos = album_rect.center()
            release = QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                QPointF(pos),
                QPointF(pos),
                QPointF(widget.table.viewport().mapToGlobal(pos)),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )

            self.assertTrue(widget.track_info.editorEvent(release, widget.model, option, track_index))
            self.assertEqual(opened_albums, [11])
            self.assertFalse(widget.track_info.editorEvent(release, widget.model, option, widget.model.index(0, 0)))
        finally:
            widget.deleteLater()
            app_state.db.close()

    def test_context_menu_exposes_artist_and_album_navigation(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        routes = []
        try:
            widget.navigateRequested.connect(routes.append)
            focused_row = TrackListRow(
                track_id=1,
                title="Song",
                artist="Radiohead",
                artist_id=7,
                album="Kid A",
                album_id=11,
                track_number=1,
                duration_s=120,
                lyrics_state=LyricsState.SYNCED,
            )
            menu = QMenu(widget)
            actions = widget._build_track_context_menu(
                menu,
                selected_ids=[1],
                current_track_id=1,
                focused_row=focused_row,
            )

            self.assertEqual(actions["open_artist"].text(), "Open artist")
            self.assertEqual(actions["open_album"].text(), "Open album")

            widget._handle_track_context_menu_choice(
                actions["open_album"],
                actions,
                selected_ids=[1],
                current_track_id=1,
                focused_artist_id=7,
                focused_album_id=11,
            )
            self.assertEqual(routes[-1], albums_detail((11,)))

            widget._handle_track_context_menu_choice(
                actions["open_artist"],
                actions,
                selected_ids=[1],
                current_track_id=1,
                focused_artist_id=7,
                focused_album_id=11,
            )
            self.assertEqual(routes[-1], artists_detail((7,)))
        finally:
            widget.deleteLater()
            app_state.db.close()

    def test_context_menu_can_request_lyrics_cleanup_for_selection(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        routes = []
        try:
            widget.cleanupLyricsRequested.connect(routes.append)
            focused_row = TrackListRow(
                track_id=1,
                title="Song",
                artist="Radiohead",
                artist_id=7,
                album="Kid A",
                album_id=11,
                track_number=1,
                duration_s=120,
                lyrics_state=LyricsState.SYNCED,
            )
            menu = QMenu(widget)
            actions = widget._build_track_context_menu(
                menu,
                selected_ids=[1, 2],
                current_track_id=1,
                focused_row=focused_row,
            )
            self.assertEqual(actions["cleanup_lyrics"].text(), "Clear lyrics…")

            widget._handle_track_context_menu_choice(
                actions["cleanup_lyrics"],
                actions,
                selected_ids=[1, 2],
                current_track_id=1,
                focused_artist_id=7,
                focused_album_id=11,
            )

            self.assertEqual(routes, [[1, 2]])
        finally:
            widget.deleteLater()
            app_state.db.close()

    def test_context_menu_keeps_row_actions_and_omits_bulk_actions(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        downloaded = []
        exported = []
        try:
            widget.downloadLyrics.connect(downloaded.append)
            widget.exportLyricsFiles.connect(exported.append)
            focused_row = TrackListRow(
                track_id=1,
                title="Song",
                artist="Radiohead",
                artist_id=7,
                album="Kid A",
                album_id=11,
                track_number=1,
                duration_s=120,
                lyrics_state=LyricsState.SYNCED,
            )
            menu = QMenu(widget)
            actions = widget._build_track_context_menu(
                menu,
                selected_ids=[1],
                current_track_id=1,
                focused_row=focused_row,
            )

            self.assertEqual(actions["download"].text(), "Download lyrics")
            self.assertEqual(actions["export"].text(), "Export lyrics files")
            widget._handle_track_context_menu_choice(
                actions["download"],
                actions,
                selected_ids=[1],
                current_track_id=1,
                focused_artist_id=7,
                focused_album_id=11,
            )
            widget._handle_track_context_menu_choice(
                actions["export"],
                actions,
                selected_ids=[1],
                current_track_id=1,
                focused_artist_id=7,
                focused_album_id=11,
            )
            self.assertEqual(downloaded, [1])
            self.assertEqual(exported, [1])
            self.assertIsNone(actions["refresh_selected"])
            self.assertIsNone(actions["download_selected"])
            self.assertIsNone(actions["download_synced"])
            self.assertIsNone(actions["download_plain"])
            self.assertIsNone(actions["mark_instrumental"])
            self.assertIsNone(actions["unmark_instrumental"])
            self.assertIsNone(actions["publish_synced"])
            self.assertIsNone(actions["publish_plain"])
        finally:
            widget.deleteLater()
            app_state.db.close()

    def test_track_table_keeps_lyrics_status_column_visible(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        try:
            self.assertEqual(widget.model.columnCount(), 5)
            self.assertEqual(widget.model.headerData(0, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole), "#")
            self.assertEqual(widget.model.headerData(3, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole), "Lyrics")
            self.assertEqual(
                widget.model.headerData(3, Qt.Orientation.Horizontal, Qt.ItemDataRole.TextAlignmentRole),
                int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter),
            )
            self.assertFalse(widget.table.isColumnHidden(0))
            self.assertFalse(widget.table.isColumnHidden(3))
            self.assertGreaterEqual(widget.table.columnWidth(0), 50)
            self.assertGreaterEqual(widget.table.columnWidth(2), 90)
            self.assertEqual(widget.header.sectionResizeMode(3), QHeaderView.ResizeMode.Fixed)
            self.assertGreaterEqual(widget.table.columnWidth(3), 100)
            self.assertEqual(widget.table.verticalHeader().defaultSectionSize(), 44)
        finally:
            widget.deleteLater()
            app_state.db.close()

    def test_open_track_folder_opens_parent_directory(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        try:
            with TemporaryDirectory() as tmp:
                audio_path = Path(tmp) / "artist" / "song.mp3"
                audio_path.parent.mkdir()
                track = SimpleNamespace(file_path=str(audio_path))

                with patch("ui.widgets.track_list_widget.get_track_by_id", return_value=track), patch(
                    "ui.widgets.track_list_widget.QDesktopServices.openUrl", return_value=True
                ) as open_url:
                    self.assertTrue(widget._open_track_folder(7))

                open_url.assert_called_once()
                self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()), audio_path.parent)
        finally:
            widget.deleteLater()
            app_state.db.close()

    def test_open_track_folder_ignores_missing_path(self):
        app_state = simple_app_state()
        widget = TrackListWidget(app_state)
        try:
            track = SimpleNamespace(file_path="")
            with patch("ui.widgets.track_list_widget.get_track_by_id", return_value=track), patch(
                "ui.widgets.track_list_widget.QDesktopServices.openUrl"
            ) as open_url:
                self.assertFalse(widget._open_track_folder(7))

            open_url.assert_not_called()
        finally:
            widget.deleteLater()
            app_state.db.close()
