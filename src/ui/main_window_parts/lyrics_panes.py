"""Shared size, orientation and visibility of the lyrics panes."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSplitter

from ui.widgets.lyrics_editor_widget import LyricsEditorWidget
from ui.widgets.lyrics_pane_splitter import LyricsPaneSplitter


class LyricsPanesMixin:
    """Shared size, orientation and visibility of the lyrics panes."""

    def _all_library_splitters(self) -> list[QSplitter]:
        splitters = [self.content_splitter, self.albums_splitter, self.artists_splitter]
        if hasattr(self, "album_artists_splitter"):
            splitters.append(self.album_artists_splitter)
        return splitters

    def _connect_library_splitter_sync(self) -> None:
        for splitter in self._all_library_splitters():
            splitter.splitterMoved.connect(
                lambda _pos, _index, current=splitter: self._sync_library_splitters_from(current)
            )

    def _library_lyrics_pairs(self) -> list[tuple[LyricsPaneSplitter, LyricsEditorWidget]]:
        pairs: list[tuple[LyricsPaneSplitter, LyricsEditorWidget]] = []
        for splitter_name, lyrics_name in (
            ("content_splitter", "lyrics_view"),
            ("albums_splitter", "albums_lyrics_view"),
            ("artists_splitter", "artists_lyrics_view"),
            ("album_artists_splitter", "album_artists_lyrics_view"),
        ):
            if hasattr(self, splitter_name) and hasattr(self, lyrics_name):
                pairs.append((getattr(self, splitter_name), getattr(self, lyrics_name)))
        return pairs

    def _connect_lyrics_pane_toggles(self) -> None:
        for splitter, _lyrics_view in self._library_lyrics_pairs():
            splitter.toggleRequested.connect(
                lambda current=splitter: self._toggle_lyrics_pane(current)
            )
            splitter.set_lyrics_collapsed(False)

    def _set_lyrics_pane_collapsed(self, collapsed: bool) -> None:
        self._lyrics_pane_collapsed = bool(collapsed)
        for splitter, _lyrics_view in self._library_lyrics_pairs():
            splitter.set_lyrics_collapsed(self._lyrics_pane_collapsed)

    def _apply_lyrics_pane_collapsed_state(self) -> None:
        if not getattr(self, "_lyrics_pane_collapsed", False):
            return
        for splitter, _lyrics_view in self._library_lyrics_pairs():
            sizes = splitter.sizes()
            total = sum(max(0, int(value)) for value in sizes)
            if total <= 0:
                total = splitter.width() if splitter.orientation() == Qt.Orientation.Horizontal else splitter.height()
            splitter.setSizes([max(1, total), 0])

    def _toggle_lyrics_pane(self, source: QSplitter | None = None) -> None:
        collapsed = not bool(getattr(self, "_lyrics_pane_collapsed", False))
        if collapsed:
            source = source if source in self._all_library_splitters() else self.content_splitter
            sizes = [int(value) for value in source.sizes()]
            if len(sizes) == 2 and all(value > 0 for value in sizes):
                self._lyrics_splitter_restore_sizes = sizes
            self._set_lyrics_pane_collapsed(True)
            self._apply_lyrics_pane_collapsed_state()
            return

        source = source if source in self._all_library_splitters() else self.content_splitter
        restore_sizes = self._lyrics_splitter_restore_sizes or [60, 40]
        self._set_lyrics_pane_collapsed(False)
        self._apply_library_splitter_state(source.orientation(), restore_sizes)
        self._lyrics_splitter_restore_sizes = None

    @staticmethod
    def _splitter_orientation_name(orientation: Qt.Orientation) -> str:
        return "vertical" if orientation == Qt.Orientation.Vertical else "horizontal"

    @staticmethod
    def _parse_splitter_orientation(value) -> Qt.Orientation:
        if str(value).lower() == "vertical":
            return Qt.Orientation.Vertical
        return Qt.Orientation.Horizontal

    def _scaled_splitter_sizes(self, splitter: QSplitter, source_sizes: list[int]) -> list[int]:
        source_total = max(1, sum(max(0, int(value)) for value in source_sizes))
        target_total = sum(max(0, int(value)) for value in splitter.sizes())
        if target_total <= 0:
            target_total = source_total
        first = max(1, round(target_total * max(0, int(source_sizes[0])) / source_total))
        second = max(1, target_total - first)
        return [first, second]

    def _build_library_splitter_state(self) -> dict[str, object]:
        sizes = [int(value) for value in self.content_splitter.sizes()]
        return {
            "orientation": self._splitter_orientation_name(self.content_splitter.orientation()),
            "sizes": sizes,
            "lyrics_collapsed": bool(getattr(self, "_lyrics_pane_collapsed", False)),
        }

    def _apply_library_splitter_state(self, orientation: Qt.Orientation, sizes: list[int]) -> None:
        if len(sizes) != 2 or not all(int(value) > 0 for value in sizes):
            return
        self._syncing_library_splitters = True
        try:
            for splitter in self._all_library_splitters():
                if splitter.orientation() != orientation:
                    splitter.setOrientation(orientation)
                if splitter is self.content_splitter:
                    splitter.setSizes([int(value) for value in sizes])
                else:
                    splitter.setSizes(self._scaled_splitter_sizes(splitter, sizes))
        finally:
            self._syncing_library_splitters = False

    def _restore_library_splitter_state(self, state: dict[str, object]) -> None:
        shared = state.get("library_splitter") if isinstance(state.get("library_splitter"), dict) else None
        sizes: list[int] | None = None
        orientation = Qt.Orientation.Horizontal
        lyrics_collapsed = bool(shared.get("lyrics_collapsed")) if shared is not None else False
        if shared is not None:
            raw_sizes = shared.get("sizes")
            if isinstance(raw_sizes, list):
                try:
                    parsed = [int(value) for value in raw_sizes]
                except (TypeError, ValueError):
                    parsed = []
                if len(parsed) == 2 and all(value > 0 for value in parsed):
                    sizes = parsed
                    orientation = self._parse_splitter_orientation(shared.get("orientation"))

        if sizes is None:
            for key, splitter in [
                ("tracks_splitter", self.content_splitter),
                ("albums_splitter", self.albums_splitter),
                ("artists_splitter", self.artists_splitter),
                ("album_artists_splitter", self.album_artists_splitter),
            ]:
                raw_sizes = state.get(key)
                if not isinstance(raw_sizes, list):
                    continue
                try:
                    parsed = [int(value) for value in raw_sizes]
                except (TypeError, ValueError):
                    continue
                if len(parsed) == 2 and all(value > 0 for value in parsed):
                    sizes = parsed
                    orientation = splitter.orientation()
                    break

        if sizes is not None:
            self._apply_library_splitter_state(orientation, sizes)
        self._set_lyrics_pane_collapsed(lyrics_collapsed)
        self._apply_lyrics_pane_collapsed_state()

    def _sync_library_splitters_from(self, source: QSplitter) -> None:
        if self._syncing_library_splitters:
            return
        if source not in self._all_library_splitters():
            return
        sizes = [int(value) for value in source.sizes()]
        if len(sizes) != 2 or not all(value > 0 for value in sizes):
            return
        self._syncing_library_splitters = True
        try:
            for splitter in self._all_library_splitters():
                if splitter is source:
                    continue
                if splitter.orientation() != source.orientation():
                    splitter.setOrientation(source.orientation())
                splitter.setSizes(self._scaled_splitter_sizes(splitter, sizes))
        finally:
            self._syncing_library_splitters = False
