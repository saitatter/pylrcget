"""Lyrics files written next to or into the audio files."""

from __future__ import annotations

import logging
import os
from dataclasses import replace

from db.queries import get_config
from ui.services.feedback import exception_message, log_and_notify

logger = logging.getLogger(__name__)


class LyricsFilesMixin:
    """Lyrics files written next to or into the audio files."""

    def _cancel_lyrics_export(self) -> None:
        controller = getattr(self, "lyrics_output", None)
        if controller is not None:
            controller.cancel_export()

    def _sync_track_lyrics_outputs(self, track) -> bool:
        return self.lyrics_output.sync_tracks(
            [int(track.id)],
            on_item_finished=self._on_track_lyrics_output_synced,
            on_finished=self._on_track_lyrics_output_sync_finished,
        )

    def _on_track_lyrics_output_synced(self, track_id: int, payload: dict) -> None:
        if payload.get("sidecar_error") is not None:
            log_and_notify(
                self.app_state,
                logger,
                logging.ERROR,
                exception_message("Failed to export lyrics files", payload["sidecar_error"]),
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
            return

        sidecar_paths = payload.get("sidecar_paths") or ()
        if sidecar_paths:
            self._show_status_message(f"Lyrics exported to {os.path.dirname(sidecar_paths[0])}", 3000)

        if payload.get("embed_error") is not None:
            log_and_notify(
                self.app_state,
                logger,
                logging.ERROR,
                exception_message("Failed to embed lyrics", payload["embed_error"]),
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
        elif payload.get("embedded"):
            self._show_status_message("Lyrics embedded into the audio file.", 3000)

    def _on_track_lyrics_output_sync_finished(self, ok: bool, summary: str, stats: dict) -> None:
        del ok, stats
        if summary:
            self._show_status_message(summary, 2500)

    def _on_lyrics_exported(self, track_id: int, payload: dict) -> None:
        del track_id
        if payload.get("sidecar_error") is not None:
            log_and_notify(
                self.app_state,
                logger,
                logging.ERROR,
                exception_message("Failed to export lyrics files", payload["sidecar_error"]),
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
            return
        sidecar_paths = payload.get("sidecar_paths") or ()
        if sidecar_paths:
            self._show_status_message(f"Lyrics exported to {os.path.dirname(sidecar_paths[0])}", 3000)
        if payload.get("embed_error") is not None:
            log_and_notify(
                self.app_state,
                logger,
                logging.ERROR,
                exception_message("Failed to embed lyrics", payload["embed_error"]),
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
        elif payload.get("embedded"):
            self._show_status_message("Lyrics embedded into the audio file.", 3000)

    def _on_lyrics_export_finished(self, ok: bool, summary: str, stats: dict) -> None:
        del ok
        cancelled = bool(stats.get("cancelled"))
        failed = int(stats.get("failed", 0))
        state = "error" if cancelled or failed else "success"
        label = "Cancelled" if cancelled else "Exported" if not failed else "Partial"
        for view in self._all_lyrics_views():
            view.set_export_feedback(state, label)
        if summary:
            self._show_status_message(summary, 2500)

    def _export_library_tracks(self) -> None:
        widget = self._active_track_list_widget()
        if widget is None:
            self._show_status_message("Select a track list first.")
            return
        self._export_tracks_from_widget(widget)

    def _export_track_sidecars(self, track_id: int):
        self._export_track_ids([int(track_id)])

    def _export_track_ids(self, track_ids: list[int]) -> bool:
        export_config = self._export_config_for_sidecars()
        return self.lyrics_output.export_tracks(
            [int(track_id) for track_id in track_ids],
            export_config=export_config,
            on_item_finished=self._on_lyrics_exported,
            on_finished=self._on_lyrics_export_finished,
        )

    def _export_tracks_from_widget(self, widget) -> bool:
        export_config = self._export_config_for_sidecars()
        scope = widget.export_scope()
        return self.lyrics_output.export_tracks(
            [],
            export_config=export_config,
            export_scope=scope,
            on_item_finished=self._on_lyrics_exported,
            on_finished=self._on_lyrics_export_finished,
        )

    def _export_config_for_sidecars(self):
        config = get_config(self.app_state.db)
        return replace(config, save_lyrics_sidecars=True, try_embed_lyrics=False)
