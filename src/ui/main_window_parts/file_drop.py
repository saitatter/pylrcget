"""Folders, audio and lyrics files dropped on the main window."""

from __future__ import annotations

import logging
import os
import sqlite3

from core.text_files import read_lyrics_text
from core.utils import parse_lrc
from db.queries import (
    add_tracks,
    get_config,
    get_directories,
    get_existing_file_paths,
    get_track_by_id,
    set_directories,
    update_track_dirty_lyrics,
)
from library.scan_library import AUDIO_EXTS, new_fs_track_from_path
from ui.main_window_parts import canonical_lyrics_pair, lyrics_actions
from ui.services.feedback import exception_message, log_and_notify, notify_user

logger = logging.getLogger(__name__)


class FileDropMixin:
    """Folders, audio and lyrics files dropped on the main window."""

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if not url.isLocalFile():
                    continue
                path = url.toLocalFile()
                if os.path.isdir(path):
                    event.acceptProposedAction()
                    return
                ext = os.path.splitext(path)[1].lower()
                if ext in AUDIO_EXTS or ext in {".lrc", ".txt"}:
                    event.acceptProposedAction()
                    return

    def dropEvent(self, event):
        dropped_dirs: list[str] = []
        dropped_files: list[str] = []
        dropped_lyrics: list[str] = []
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = url.toLocalFile()
            if os.path.isdir(path):
                dropped_dirs.append(os.path.normpath(path))
            else:
                ext = os.path.splitext(path)[1].lower()
                if ext in AUDIO_EXTS:
                    dropped_files.append(os.path.normpath(path))
                elif ext in {".lrc", ".txt"}:
                    dropped_lyrics.append(os.path.normpath(path))

        if not dropped_dirs and not dropped_files and not dropped_lyrics:
            return
        event.acceptProposedAction()

        if dropped_dirs:
            self._handle_dropped_directories(dropped_dirs)
        if dropped_files:
            self._handle_dropped_files(dropped_files)
        if dropped_lyrics and self._editing_track_id is not None:
            self._import_lyrics_file_as_draft(int(self._editing_track_id), dropped_lyrics[0])

    def _handle_dropped_directories(self, dropped_dirs: list[str]) -> None:
        existing = get_directories(self.app_state.db)
        existing_set = {os.path.normcase(os.path.normpath(d)) for d in existing}
        new_dirs = [d for d in dropped_dirs if os.path.normcase(os.path.normpath(d)) not in existing_set]

        if not new_dirs:
            notify_user(
                self.app_state,
                "Dropped folder(s) are already in the library.",
                "info",
                show_status=self._show_status_message,
                status_timeout_ms=3000,
            )
            return

        merged = existing + new_dirs
        set_directories(self.app_state.db, merged)
        label = ", ".join(os.path.basename(d) for d in new_dirs)
        notify_user(
            self.app_state,
            f"Added {len(new_dirs)} folder(s): {label}",
            "success",
            show_status=self._show_status_message,
            status_timeout_ms=4000,
        )
        self.refresh_library()

    def _handle_dropped_files(self, dropped_files: list[str]) -> None:
        config = get_config(self.app_state.db)
        added = 0
        skipped = 0

        # Batch-check existing paths to avoid per-file SELECT
        existing_paths = get_existing_file_paths(self.app_state.db, dropped_files)

        fs_tracks: list = []
        for file_path in dropped_files:
            if file_path in existing_paths:
                skipped += 1
                continue

            fs_track = new_fs_track_from_path(
                file_path,
                lyrics_lookup_subdir=config.lyrics_lookup_subdir,
                lyrics_file_pattern=config.lyrics_file_pattern,
                scan_lyrics_source_mode=getattr(config, "scan_lyrics_source_mode", "both"),
            )
            if fs_track is None:
                skipped += 1
                continue
            fs_tracks.append(fs_track)

        if fs_tracks:
            try:
                add_tracks(self.app_state.db, fs_tracks)
                added = len(fs_tracks)
            except sqlite3.Error as exc:
                logger.warning("Failed to import dropped files: %s", exc)
                skipped += len(fs_tracks)

        if added:
            self._refresh_visible_library_view_after_downloads()
            msg = f"Imported {added} track(s)."
            if skipped:
                msg += f" {skipped} skipped (already in library or unreadable)."
            notify_user(
                self.app_state,
                msg,
                "success",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
        elif skipped:
            notify_user(
                self.app_state,
                "All dropped files are already in the library or could not be read.",
                "info",
                show_status=self._show_status_message,
                status_timeout_ms=3000,
            )

    def _import_lyrics_file_as_draft(self, track_id: int, file_path: str) -> None:
        ext = os.path.splitext(file_path)[1].lower()
        if ext not in {".lrc", ".txt"}:
            return

        try:
            text = read_lyrics_text(file_path).strip()
        except OSError as exc:
            log_and_notify(
                self.app_state,
                logger,
                logging.ERROR,
                exception_message("Failed to read lyrics file", exc),
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
            return

        if not text:
            notify_user(
                self.app_state,
                "Lyrics file is empty.",
                "warning",
                show_status=self._show_status_message,
                status_timeout_ms=3000,
            )
            return

        if ext == ".lrc":
            if not parse_lrc(text):
                notify_user(
                    self.app_state,
                    "The dropped .lrc file does not contain valid timestamps.",
                    "warning",
                    show_status=self._show_status_message,
                    status_timeout_ms=4000,
                )
                return
            lrc, plain = canonical_lyrics_pair(text, "")
        else:
            lrc, plain = "", text

        if self._editing_track_id == int(track_id):
            lyrics_actions.drop_pending_draft(self)
        try:
            update_track_dirty_lyrics(self.app_state.db, int(track_id), lrc, plain)
            track = get_track_by_id(self.app_state.db, int(track_id))
            if self._editing_track_id == int(track_id):
                self._set_track_lyrics_views(track)
            self.track_list.set_dirty_lyrics_state(int(track_id), True)
            self.albums_tab.set_dirty_lyrics_state(int(track_id), True)
            self.artists_tab.set_dirty_lyrics_state(int(track_id), True)
            self.album_artists_tab.set_dirty_lyrics_state(int(track_id), True)
            notify_user(
                self.app_state,
                f"Loaded {os.path.basename(file_path)} as an unsaved lyrics draft.",
                "success",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
        except (sqlite3.Error, KeyError, ValueError) as exc:
            log_and_notify(
                self.app_state,
                logger,
                logging.ERROR,
                exception_message("Failed to load lyrics file as draft", exc),
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
