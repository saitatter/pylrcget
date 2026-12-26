"""Playback queue, player state and saved playback preferences."""

from __future__ import annotations

import logging
import os
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication

from db.queries import get_config, get_track_by_id, set_config
from player.player import NowPlaying, Player
from ui.services.feedback import notify_user

logger = logging.getLogger(__name__)


class PlaybackMixin:
    """Playback queue, player state and saved playback preferences."""

    def initialize_player_backend(self) -> None:
        if self.app_state.player is not None:
            return
        try:
            player = Player()
        except (RuntimeError, OSError) as exc:
            logger.warning("Player backend unavailable: %s", exc)
            notify_user(
                self.app_state,
                f"Player unavailable: {exc}",
                "warning",
                show_status=self._show_status_message,
                status_timeout_ms=5000,
            )
            self.show_queued_notifications()
            return

        self.app_state.player = player
        self.app_state.player.trackChanged.connect(self._on_player_track_changed)
        self.app_state.player.statusChanged.connect(self._on_player_status_changed)
        self.player_bar.attach_player(player)
        for view in self._all_lyrics_views():
            view.set_current_position_provider(player.position_ms)
            player.positionChanged.connect(view.on_player_position)
        self._apply_saved_playback_speed()
        self._apply_saved_playback_volume()

    def _toggle_play_pause(self) -> None:
        from PySide6.QtWidgets import (
            QAbstractButton,
            QAbstractSpinBox,
            QComboBox,
            QLineEdit,
            QPlainTextEdit,
            QSlider,
            QTextEdit,
        )
        focus = QApplication.focusWidget()
        if isinstance(
            focus,
            (QAbstractButton, QAbstractSpinBox, QComboBox, QLineEdit, QPlainTextEdit, QSlider, QTextEdit),
        ):
            return
        if self.app_state.player:
            self.app_state.player.toggle_play_pause()

    def _seek_player(self, ms: int) -> None:
        if self.app_state.player:
            self.app_state.player.seek_ms(ms)

    def on_play_track(self, track_id: int):
        self._preview_track(track_id)
        if not self.app_state.player:
            notify_user(
                self.app_state,
                "Audio backend is still starting. Please try again in a moment.",
                "warning",
                show_status=self._show_status_message,
                status_timeout_ms=2500,
            )
            return

        try:
            track = get_track_by_id(self.app_state.db, track_id)
        except KeyError:
            self._show_status_message("This track is no longer in the library.", 3000)
            return

        self._queue_ids = self.track_list.current_queue_track_ids()
        try:
            self._queue_index = self._queue_ids.index(int(track_id))
        except ValueError:
            self._queue_index = -1

        path = self._track_playback_path(track)
        meta = self._now_playing_meta(track)

        self.app_state.player.play_file(path, meta)

        self._set_track_lyrics_views(track)

    def play_next(self):
        if not self._queue_ids:
            self._queue_ids = self.track_list.current_queue_track_ids()
        if not self._queue_ids:
            return

        if self._queue_index < 0 and self.app_state.player and self.app_state.player.track:
            cur_id = int(self.app_state.player.track.track_id)
            self._queue_index = self._queue_ids.index(cur_id) if cur_id in self._queue_ids else -1

        nxt = self._queue_index + 1
        if nxt >= len(self._queue_ids):
            return

        self._queue_index = nxt
        self.on_play_track(self._queue_ids[self._queue_index])

    def play_prev(self):
        if not self._queue_ids:
            self._queue_ids = self.track_list.current_queue_track_ids()
        if not self._queue_ids:
            return

        if self._queue_index < 0 and self.app_state.player and self.app_state.player.track:
            cur_id = int(self.app_state.player.track.track_id)
            self._queue_index = self._queue_ids.index(cur_id) if cur_id in self._queue_ids else -1

        prv = self._queue_index - 1
        if prv < 0:
            return

        self._queue_index = prv
        self.on_play_track(self._queue_ids[self._queue_index])

    def _on_player_track_changed(self, now_playing):
        if hasattr(self, "track_list") and self.track_list:
            if now_playing:
                self.track_list.set_now_playing(now_playing.track_id)
            else:
                self.track_list.set_now_playing(None)
        if hasattr(self, "albums_tab") and hasattr(self.albums_tab, "track_list"):
            self.albums_tab.track_list.set_now_playing(now_playing.track_id if now_playing else None)
        if hasattr(self, "artists_tab") and hasattr(self.artists_tab, "album_browser"):
            self.artists_tab.album_browser.track_list.set_now_playing(now_playing.track_id if now_playing else None)
        if hasattr(self, "album_artists_tab") and hasattr(self.album_artists_tab, "album_browser"):
            self.album_artists_tab.album_browser.track_list.set_now_playing(now_playing.track_id if now_playing else None)

    def _on_player_status_changed(self, status):
        # No text-based status display currently needed
        pass

    def _current_player_track_id(self) -> int | None:
        if not self.app_state.player or not self.app_state.player.track:
            return None
        return int(self.app_state.player.track.track_id)

    def _track_playback_path(self, track) -> str:
        path = track.file_path
        if os.path.isdir(path):
            path = os.path.join(track.file_path, track.file_name)
        return path

    def _now_playing_meta(self, track) -> NowPlaying:
        return NowPlaying(
            track_id=track.id,
            title=track.title,
            artist=track.artist_name,
            path=self._track_playback_path(track),
            album=track.album_name,
        )

    def _update_current_player_track_meta(self, track) -> None:
        if not self.app_state.player:
            return
        self.app_state.player.track = self._now_playing_meta(track)
        self.app_state.player.trackChanged.emit(self.app_state.player.track)

    def _clear_current_player_track(self) -> None:
        if not self.app_state.player:
            return
        try:
            self.app_state.player.stop()
        except (RuntimeError, AttributeError):
            pass
        self.app_state.player.track = None
        self.app_state.player.trackChanged.emit(None)
        for view in self._all_lyrics_views():
            view.show_none("Select a track to see lyrics")

    def _apply_saved_playback_speed(self) -> None:
        config = get_config(self.app_state.db)
        speed = float(config.playback_speed or 1.0)
        if self.app_state.player and hasattr(self.app_state.player, "set_playback_speed"):
            try:
                self.app_state.player.set_playback_speed(speed)
            except (AttributeError, RuntimeError):
                speed = 1.0
        self.player_bar.set_playback_speed_value(speed)

    def _apply_saved_playback_volume(self) -> None:
        config = get_config(self.app_state.db)
        volume = float(config.playback_volume)
        if self.app_state.player and hasattr(self.app_state.player, "set_volume"):
            try:
                self.app_state.player.set_volume(volume)
            except (AttributeError, RuntimeError) as exc:
                logger.warning("Failed to apply saved volume: %s", exc)
                volume = 0.7
        self.player_bar.set_volume_value(volume)

    def _persist_playback_speed(self, speed: float) -> None:
        self._pending_playback_speed = float(speed)
        self._playback_speed_save_timer.start()

    def _persist_playback_volume(self, volume: float) -> None:
        self._pending_playback_volume = float(volume)
        self._playback_volume_save_timer.start()

    def _flush_playback_speed(self) -> None:
        if self._pending_playback_speed is None:
            return
        config = get_config(self.app_state.db)
        set_config(self.app_state.db, replace(config, playback_speed=float(self._pending_playback_speed)))
        self._pending_playback_speed = None

    def _flush_playback_volume(self) -> None:
        if self._pending_playback_volume is None:
            return
        config = get_config(self.app_state.db)
        set_config(self.app_state.db, replace(config, playback_volume=float(self._pending_playback_volume)))
        self._pending_playback_volume = None

    def _register_track_play_shortcuts(self) -> None:
        track_lists = [
            self.track_list,
            self.albums_tab.track_list,
            self.artists_tab.album_browser.track_list,
            self.album_artists_tab.album_browser.track_list,
        ]
        for track_list in track_lists:
            for key in ("Return", "Enter"):
                shortcut = QShortcut(QKeySequence(key), track_list.table)
                shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                shortcut.activated.connect(
                    lambda checked=False, source=track_list: self._play_selected_from_track_list(source)
                )

    def _play_selected_from_track_list(self, track_list) -> None:
        tid = track_list.selected_track_id()
        if tid is not None:
            self.on_play_track(tid)
