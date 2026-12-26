from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from core.state import AppState
from db.queries import (
    add_tracks,
    get_config,
    get_track_by_id,
    set_config,
    set_directories,
    update_track_plain_lyrics,
    update_track_synced_lyrics,
)
from tests.test_support import make_fs_track, qt_app
from ui.theme_tokens import STYLE_TOKENS


class LibraryWindow:
    """A real main window over an isolated library with three tracks.

    ``synced`` and ``plain`` have saved lyrics, ``empty`` has none.
    """

    def __init__(self, tmp_path) -> None:
        from dataclasses import replace

        from db.database import initialize_database
        from ui.main_window import MainWindow

        self.app = qt_app()
        self.music = tmp_path / "music"
        self.music.mkdir()
        data = tmp_path / "data"
        data.mkdir()
        self.db = initialize_database(str(data))
        set_directories(self.db, [str(self.music)])
        set_config(self.db, replace(get_config(self.db), save_lyrics_sidecars=False, try_embed_lyrics=False))
        tracks = []
        for title in ("Synced", "Plain", "Empty"):
            path = self.music / f"{title}.mp3"
            path.write_bytes(b"audio")
            tracks.append(make_fs_track(path, artist="Artist", album="Album", title=title))
        self._tracks = tracks
        self.toasts: list[tuple[str, str]] = []
        self.state = AppState()
        self.state.db = self.db
        self.state.db_path = str(data / "pylrcget.db.sqlite3")
        self.state.app_data_dir = str(data)
        self.state.log_path = str(data / "app.log")
        self.window = MainWindow(self.state)
        self.window.toasts.show_toast = lambda message, kind="info", *_a, **_k: self.toasts.append((message, kind))
        self._attributes = dict(self.window.__dict__)

    def reset(self) -> None:
        """Restore the library and every attribute a test replaced."""
        self.window.__dict__.clear()
        self.window.__dict__.update(self._attributes)
        self.window._dirty_lyrics_timer.stop()
        self.db.execute("DELETE FROM tracks")
        self.db.commit()
        add_tracks(self.db, self._tracks)
        ids = dict(self.db.execute("SELECT title, id FROM tracks").fetchall())
        self.synced, self.plain, self.empty = ids["Synced"], ids["Plain"], ids["Empty"]
        update_track_synced_lyrics(self.db, self.synced, "[00:01.00] Saved line", "Saved line")
        update_track_plain_lyrics(self.db, self.plain, "Other words")
        self.window.tabs.setCurrentWidget(self.window.tracks_tab)
        self.window._apply_track_filters()
        self.window._clear_selected_track_views()
        self.toasts.clear()

    def track(self, track_id: int):
        return get_track_by_id(self.db, track_id)

    def select(self, track_id: int | None) -> None:
        self.window._preview_track(track_id)

    def edit_plain(self, text: str) -> None:
        self.window.lyrics_view.plain.setPlainText(text)


@pytest.fixture(scope="module")
def _shared_library(tmp_path_factory):
    # Building the window takes seconds, so the tests of a module share one.
    app = qt_app()
    appearance = app.styleSheet(), app.palette(), app.font()
    tokens = dict(STYLE_TOKENS)
    harness = LibraryWindow(tmp_path_factory.mktemp("library"))
    yield harness
    harness.window._dirty_lyrics_timer.stop()
    harness.window._pending_dirty_lyrics = None
    harness.window.close()
    harness.window.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    harness.db.close()
    app.setStyleSheet(appearance[0])
    app.setPalette(appearance[1])
    app.setFont(appearance[2])
    STYLE_TOKENS.clear()
    STYLE_TOKENS.update(tokens)


@pytest.fixture
def library(_shared_library):
    _shared_library.reset()
    return _shared_library
