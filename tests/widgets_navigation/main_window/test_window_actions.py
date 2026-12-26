"""Main window behaviour exercised through a real window and database."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication

from tests.test_support import make_fs_track


def _drop_event(*paths) -> MagicMock:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    event = MagicMock()
    event.mimeData.return_value = mime
    return event




def test_selecting_a_track_opens_its_lyrics_in_every_view(library):
    library.select(library.plain)

    assert library.window._editing_track_id == library.plain
    for view in library.window._all_lyrics_views():
        assert view.plain.toPlainText() == "Other words"


def test_selecting_a_missing_track_clears_the_editor(library):
    library.select(library.plain)
    library.select(999_999)

    assert library.window._editing_track_id is None
    assert library.window._editing_saved_lyrics == ("", "")


def test_play_next_and_previous_stay_inside_the_queue(library):
    window = library.window
    library.state.player = MagicMock()
    library.state.player.track = None
    try:
        queue = window.track_list.current_queue_track_ids()
        assert len(queue) == 3
        window.on_play_track(queue[0])
        window.play_prev()
        window.play_next()
        window.play_next()
        window.play_next()
        window.play_prev()
        played = [call.args[1].track_id for call in library.state.player.play_file.call_args_list]
        assert played == [queue[0], queue[1], queue[2], queue[1]]
    finally:
        library.state.player = None


def test_playing_without_an_audio_backend_still_opens_the_track(library):
    library.window.on_play_track(library.plain)
    assert library.window._editing_track_id == library.plain


@pytest.mark.parametrize(("name", "accepted"), [("a.mp3", True), ("a.lrc", True), ("a.TXT", True), ("a.png", False)])
def test_drag_accepts_only_supported_files(library, tmp_path, name, accepted):
    path = tmp_path / name
    path.touch()
    event = _drop_event(path)
    library.window.dragEnterEvent(event)
    assert event.acceptProposedAction.called is accepted


def test_dropping_a_new_folder_adds_it_once_and_rescans(library, tmp_path):
    from db.queries import get_directories, set_directories

    folder = tmp_path / "more music"
    folder.mkdir()
    original = get_directories(library.db)
    library.window.refresh_library = MagicMock()
    try:
        library.window.dropEvent(_drop_event(folder))
        library.window.dropEvent(_drop_event(folder))
        assert len(get_directories(library.db)) == len(original) + 1
        library.window.refresh_library.assert_called_once_with()
    finally:
        set_directories(library.db, original)


def test_dropping_audio_imports_only_unknown_files(library, tmp_path):
    new = tmp_path / "New.mp3"
    new.write_bytes(b"audio")
    known = library.track(library.plain).file_path
    with patch(
        "ui.main_window_parts.file_drop.new_fs_track_from_path",
        side_effect=lambda path, **_kwargs: make_fs_track(new, artist="Artist", album="Album", title="New"),
    ) as read:
        library.window._handle_dropped_files([known, str(new)])

    read.assert_called_once()
    assert library.db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 4


def test_qt_delivers_drops_to_the_window(library, tmp_path):
    lyrics = tmp_path / "words.txt"
    lyrics.write_text("Dropped words", encoding="utf-8")
    library.select(library.empty)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(lyrics))])
    arguments = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    enter = QDragEnterEvent(QPoint(5, 5), *arguments)
    QApplication.sendEvent(library.window, enter)
    assert enter.isAccepted()
    QApplication.sendEvent(library.window, QDropEvent(QPointF(5, 5), *arguments))
    assert library.track(library.empty).dirty_txt_lyrics == "Dropped words"


def test_dropping_lyrics_applies_to_the_open_track(library, tmp_path):
    lyrics = tmp_path / "words.txt"
    lyrics.write_text("Dropped words", encoding="utf-8")
    library.select(library.empty)
    library.window.dropEvent(_drop_event(lyrics))
    assert library.track(library.empty).dirty_txt_lyrics == "Dropped words"


def test_selection_actions_use_the_checked_tracks(library):
    window = library.window
    window._on_bulk_download_requested = MagicMock()
    window.on_refresh_tracks = MagicMock()
    window._on_mark_instrumental = MagicMock()
    window._on_unmark_instrumental = MagicMock()
    window._export_track_ids = MagicMock(return_value=False)
    window.publish_history = MagicMock()

    window._selected_track_ids_for_toolbar = list
    window._download_selected_tracks("synced_only")
    window._export_selected_tracks()
    window._publish_selected_tracks(True)
    window._on_bulk_download_requested.assert_not_called()
    window._export_track_ids.assert_not_called()

    ids = [library.plain, library.synced]
    window._selected_track_ids_for_toolbar = lambda: ids
    window._download_selected_tracks("synced_only")
    window._refresh_selected_tracks()
    window._mark_selected_tracks_instrumental()
    window._unmark_selected_tracks_instrumental()
    window._export_selected_tracks()
    window._publish_selected_tracks(False)
    window._on_bulk_download_requested.assert_called_once_with(ids, "synced_only")
    window.on_refresh_tracks.assert_called_once_with(ids)
    window._on_mark_instrumental.assert_called_once_with(ids)
    window._on_unmark_instrumental.assert_called_once_with(ids)
    window.publish_history.publish_batch.assert_called_once_with(ids, False)
    assert window.lyrics_view.btn_export_files.text() == "Export Busy"


@pytest.mark.parametrize(
    ("stats", "label"),
    [({}, "Exported"), ({"failed": 1}, "Partial"), ({"cancelled": True}, "Cancelled")],
)
def test_export_result_is_shown_on_the_export_button(library, stats, label):
    library.window._on_lyrics_export_finished(True, "Done", stats)
    assert library.window.lyrics_view.btn_export_files.text() == label


@pytest.mark.parametrize("handler", ["_on_track_lyrics_output_synced", "_on_lyrics_exported"])
def test_lyrics_file_errors_reach_the_user(library, handler):
    seen: list[str] = []
    library.state.notification.connect(lambda note: seen.append(note.message))
    callback = getattr(library.window, handler)
    callback(library.plain, {"sidecar_error": OSError("disk full")})
    callback(library.plain, {"embed_error": OSError("read only")})
    callback(library.plain, {"sidecar_paths": ("/music/a.lrc",), "embedded": True})
    assert len(seen) == 2
    assert "disk full" in seen[0]
    assert "read only" in seen[1]


def test_lyrics_pane_toggle_restores_the_previous_sizes(library):
    window = library.window
    window.resize(1200, 760)
    window.show()
    window.content_splitter.setSizes([700, 400])
    before = window.content_splitter.sizes()
    try:
        window._toggle_lyrics_pane(window.content_splitter)
        assert window._build_library_splitter_state()["lyrics_collapsed"] is True
        assert window.content_splitter.sizes()[1] == 0
        window._toggle_lyrics_pane(window.content_splitter)
        assert window._build_library_splitter_state()["lyrics_collapsed"] is False
        assert window.content_splitter.sizes() == pytest.approx(before, abs=3)
    finally:
        window.hide()


def test_playback_preferences_are_saved_once(library):
    from db.queries import get_config

    window = library.window
    window._persist_playback_speed(1.25)
    window._persist_playback_volume(0.4)
    window._flush_playback_speed()
    window._flush_playback_volume()
    config = get_config(library.db)
    assert (config.playback_speed, config.playback_volume) == (1.25, 0.4)
    assert window._pending_playback_speed is None
    assert window._pending_playback_volume is None

    player = MagicMock()
    library.state.player = player
    try:
        window._apply_saved_playback_speed()
        window._apply_saved_playback_volume()
    finally:
        library.state.player = None
    player.set_playback_speed.assert_called_once_with(1.25)
    player.set_volume.assert_called_once_with(0.4)


def test_ai_sync_uses_the_draft_and_saved_settings(library):
    library.select(library.plain)
    library.edit_plain("Edited words")
    library.window._flush_dirty_lyrics()
    with (
        patch("ui.workers.ai.sync_worker.AiSyncWorker") as worker,
        patch("ui.main_window_parts.ai_sync.ensure_ai_sync_dependencies", return_value=True),
    ):
        library.window._on_auto_sync_requested()

    assert worker.call_args.args[1] == "Edited words"
    worker.return_value.start.assert_called_once_with()
    assert not library.window.lyrics_view.btn_auto_sync.isEnabled()

    library.window._ai_sync_worker = running = MagicMock()
    running.isRunning.return_value = True
    library.window._cancel_ai_sync()
    running.requestInterruption.assert_called_once_with()
    library.window._on_ai_sync_thread_finished(running)
    assert library.window._ai_sync_worker is None
    assert library.window.lyrics_view.btn_auto_sync.isEnabled()


def test_ai_sync_needs_a_track_and_its_audio_file(library):
    allow = patch("ui.main_window_parts.ai_sync.ensure_ai_sync_dependencies", return_value=True)
    with patch("ui.workers.ai.sync_worker.AiSyncWorker") as worker, allow:
        library.select(None)
        library.window._on_auto_sync_requested()
        library.db.execute("UPDATE tracks SET file_path = 'missing.mp3' WHERE id = ?", (library.plain,))
        library.db.commit()
        library.select(library.plain)
        library.window._on_auto_sync_requested()
    worker.assert_not_called()


@pytest.mark.parametrize(
    ("message", "shown"),
    [
        ("", "Working…"),
        ("Loading audio file (a.mp3)", "Preparing audio…"),
        ("Loading WhisperX ASR", "Preparing speech recognition…"),
        ("WhisperX transcription", "Transcribing audio…"),
        ("lyrics-aligner failed", "Trying a compatible alignment method…"),
        ("Something new", "Something new"),
    ],
)
def test_ai_progress_hides_implementation_details(library, message, shown):
    assert library.window._humanize_ai_sync_progress(message) == shown


def test_navigation_opens_an_album_and_returns_to_all_tracks(library):
    from ui.library_routes import tracks_all

    album_id = library.track(library.plain).album_id
    library.window._navigate_current_track_album(library.plain)
    assert library.window.navigation.current_route.album_ids == (album_id,)
    library.window.navigate_to(tracks_all())
    assert library.window.navigation.current_route.album_ids == ()


def test_save_shortcut_only_saves_enabled_editors(library):
    window = library.window
    saved = MagicMock()
    window.lyrics_view.saveRequested.connect(saved)
    try:
        library.select(None)
        window._save_active_lyrics()
        saved.assert_not_called()
        library.select(library.plain)
        library.edit_plain("Two lines\nOf words")
        window._sync_track_lyrics_outputs = MagicMock(return_value=True)
        window._save_active_lyrics()
        saved.assert_called_once()
    finally:
        window.lyrics_view.saveRequested.disconnect(saved)
    assert library.track(library.plain).txt_lyrics == "Two lines\nOf words"


def test_background_activity_button_reopens_the_running_overlay(library):
    window = library.window
    idle = SimpleNamespace(is_active=False, isVisible=lambda: False, reopen=MagicMock())
    running = SimpleNamespace(is_active=True, isVisible=lambda: False, reopen=MagicMock())
    for name in ("download_overlay", "export_overlay", "publish_overlay", "scan_overlay"):
        setattr(window, name, idle)
    window.ai_sync_overlay = running
    window._update_bg_activity_button()
    assert not window.top_bar.btn_bg_activity.isHidden()
    window._reopen_bg_overlay()
    running.reopen.assert_called_once_with()
    idle.reopen.assert_not_called()


def test_lrclib_address_is_normalized(library):
    normalize = library.window._normalize_lrclib_base
    assert normalize("") == "https://lrclib.net/api"
    assert normalize(" https://example.test/ ") == "https://example.test/api"
    assert normalize("https://example.test/api") == "https://example.test/api"


def test_splitter_orientation_round_trip(library):
    for orientation in (Qt.Orientation.Horizontal, Qt.Orientation.Vertical):
        name = library.window._splitter_orientation_name(orientation)
        assert library.window._parse_splitter_orientation(name) is orientation
