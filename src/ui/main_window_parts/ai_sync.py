"""AI lyrics synchronization for the open track and for selections."""

from __future__ import annotations

import logging
import os
import sqlite3

from PySide6.QtCore import QTimer

from db.queries import get_config, get_track_by_id, update_track_dirty_lyrics
from ui.ai_sync_settings import load_ai_sync_settings
from ui.controllers.ai_batch_sync_controller import batch_lyrics_source
from ui.main_window_parts import lyrics_actions
from ui.services.ai_setup import ensure_ai_sync_dependencies
from ui.services.feedback import exception_message, log_and_notify, notify_user

logger = logging.getLogger(__name__)


class AiSyncMixin:
    """AI lyrics synchronization for the open track and for selections."""

    def _get_ai_batch_track(self, track_id: int):
        self._flush_dirty_lyrics()
        return get_track_by_id(self.app_state.db, track_id)

    def _on_bulk_ai_sync_requested(self, track_ids: list[int]) -> None:
        if not track_ids:
            return
        if self.ai_batch_sync.busy or (
            self._ai_sync_worker is not None and self._ai_sync_worker.isRunning()
        ):
            self._show_status_message("AI sync is already running. Please wait.")
            return
        self._flush_dirty_lyrics()
        settings = load_ai_sync_settings(get_config(self.app_state.db).ui_state_json)
        if ensure_ai_sync_dependencies(self, settings):
            self.ai_batch_sync.start(track_ids, settings)

    def _on_auto_sync_requested(self) -> None:
        from ui.workers.ai.sync_worker import AiSyncWorker

        if self.ai_batch_sync.busy:
            self._show_status_message("AI sync is already running. Please wait.")
            return

        track_id = self._editing_track_id
        if track_id is None:
            notify_user(
                self.app_state,
                "Select a track before starting AI Sync.",
                "warning",
                show_status=self._show_status_message,
                status_timeout_ms=3000,
            )
            return

        if self._ai_sync_worker is not None and self._ai_sync_worker.isRunning():
            notify_user(
                self.app_state,
                "AI sync is already running. Please wait.",
                "warning",
                show_status=self._show_status_message,
                status_timeout_ms=3000,
            )
            return

        config = get_config(self.app_state.db) if getattr(self.app_state, "db", None) else None
        ai_sync_settings = load_ai_sync_settings(config.ui_state_json) if config else {}
        if not ensure_ai_sync_dependencies(self, ai_sync_settings):
            return

        track = get_track_by_id(self.app_state.db, int(track_id))
        audio_path = self._track_playback_path(track)
        if not os.path.isfile(audio_path):
            notify_user(
                self.app_state,
                "Audio file not found on disk.",
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=3000,
            )
            return

        active_view = self._active_lyrics_view()
        # Get plain lyrics source in strict priority:
        # active editor -> dirty draft -> saved plain -> plain derived from saved LRC
        plain_lyrics = active_view.ai_sync_plain_source() if active_view is not None else ""
        if not plain_lyrics:
            if track.dirty_lyrics_present and track.dirty_txt_lyrics:
                plain_lyrics = track.dirty_txt_lyrics
            elif track.txt_lyrics:
                plain_lyrics = track.txt_lyrics
            elif track.lrc_lyrics:
                from core.utils import plain_text_from_lrc
                plain_lyrics = plain_text_from_lrc(track.lrc_lyrics)
        manual_anchors = active_view.ai_sync_manual_anchors() if active_view is not None else []

        for view in self._all_lyrics_views():
            view.btn_auto_sync.setEnabled(False)
            view.btn_auto_sync.setText("Syncing…")

        self.ai_sync_overlay.start_batch("Current track", 8)
        self.ai_sync_overlay.update_progress(0, 8, "AI Sync", "Preparing to sync lyrics…")
        self._show_status_message("Starting AI Sync…")
        sync_track_id = int(track_id)

        worker = AiSyncWorker(
            audio_path,
            plain_lyrics,
            manual_anchors=manual_anchors,
            whisper_model="base",
            device=str(ai_sync_settings.get("device") or "auto"),
            language=str(ai_sync_settings.get("language") or "auto"),
            enable_fuzzy=bool(ai_sync_settings.get("enable_fuzzy", True)),
            fuzzy_threshold=int(ai_sync_settings.get("fuzzy_threshold", 60)),
            enable_demucs_candidate=bool(
                ai_sync_settings.get("enable_demucs_candidate", True)
            ),
        )
        worker.progress.connect(self._on_ai_sync_progress)
        worker.completed.connect(
            lambda ok, msg, lrc, sync_worker=worker: self._on_auto_sync_finished(
                ok,
                msg,
                lrc,
                sync_track_id,
                cancelled_worker=sync_worker is getattr(
                    self, "_ai_sync_cancelled_worker", None
                ),
            )
        )
        worker.finished.connect(lambda: self._on_ai_sync_thread_finished(worker))
        self._ai_sync_worker = worker
        worker.start()

    def _on_auto_sync_finished(
        self,
        ok: bool,
        msg: str,
        lrc: str,
        track_id: int,
        *,
        cancelled_worker: bool = False,
        batch: bool = False,
    ) -> bool:
        if cancelled_worker:
            return False

        if not batch:
            self._stop_ai_sync_watchdog()
            for view in self._all_lyrics_views():
                view.btn_auto_sync.setEnabled(True)
                view.btn_auto_sync.setText("Sync with AI")

            overlay = getattr(self, "ai_sync_overlay", None)
            if overlay is not None:
                overlay.append_result("AI Sync", msg, ok)
                overlay.finish_batch(
                    "AI sync cancelled." if msg == "Cancelled." else msg,
                    cancelled=(msg == "Cancelled."),
                )

        if not ok:
            notify_user(
                self.app_state,
                msg,
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=5000,
            )
            return False

        try:
            from core.utils import plain_text_from_lrc
            track = get_track_by_id(self.app_state.db, int(track_id))
            plain_source = ""
            if track.dirty_lyrics_present and track.dirty_txt_lyrics:
                plain_source = (track.dirty_txt_lyrics or "").strip()
            elif track.txt_lyrics:
                plain_source = (track.txt_lyrics or "").strip()
            if batch:
                plain_source = batch_lyrics_source(track)
            plain = plain_source if plain_source else plain_text_from_lrc(lrc)
            if self._editing_track_id == track_id:
                lyrics_actions.drop_pending_draft(self)
            update_track_dirty_lyrics(self.app_state.db, int(track_id), lrc.strip(), plain.strip())
            if self._editing_track_id == track_id:
                refreshed_track = get_track_by_id(self.app_state.db, int(track_id))
                self._set_track_lyrics_views(refreshed_track)
            self.track_list.set_dirty_lyrics_state(int(track_id), True)
            self.albums_tab.set_dirty_lyrics_state(int(track_id), True)
            self.artists_tab.set_dirty_lyrics_state(int(track_id), True)
            self.album_artists_tab.set_dirty_lyrics_state(int(track_id), True)
            if not batch:
                notify_user(
                    self.app_state,
                    msg + " (loaded as draft — save to apply)",
                    "success",
                    show_status=self._show_status_message,
                    status_timeout_ms=4000,
                )
            return True
        except (sqlite3.Error, KeyError, OSError, ValueError) as exc:
            log_and_notify(
                self.app_state,
                logger,
                logging.ERROR,
                exception_message("Failed to load AI-synced lyrics as draft", exc),
                "error",
                show_status=self._show_status_message,
                status_timeout_ms=4000,
            )
            return False

    def _on_ai_sync_thread_finished(self, worker) -> None:
        was_cancelled = getattr(self, "_ai_sync_cancelled_worker", None) is worker
        if self._ai_sync_worker is worker:
            self._ai_sync_worker = None
        if getattr(self, "_ai_sync_cancelled_worker", None) is worker:
            self._ai_sync_cancelled_worker = None
        if was_cancelled:
            for view in self._all_lyrics_views():
                view.btn_auto_sync.setEnabled(True)
                view.btn_auto_sync.setText("Sync with AI")

    @staticmethod
    def _humanize_ai_sync_progress(message: str) -> str:
        """Keep implementation details out of ordinary AI Sync progress UI."""
        text = str(message or "").strip()
        if not text:
            return "Working…"

        lowered = text.casefold()
        if "loading audio" in lowered:
            return "Preparing audio…"
        if "detecting lyrics language" in lowered or "language detection" in lowered:
            return "Detecting lyrics language…"
        if "lyrics-aligner failed" in lowered or "fallback" in lowered:
            return "Trying a compatible alignment method…"
        if "selecting english lyrics-aligner" in lowered:
            return "Selecting the best alignment method…"
        if "loading whisperx" in lowered or "asr model" in lowered:
            return "Preparing speech recognition…"
        if "transcri" in lowered:
            return "Transcribing audio…"
        if "performing alignment" in lowered:
            return "Aligning lyrics…"
        if "forced alignment" in lowered or "aligning detected words" in lowered:
            return "Aligning detected words…"
        if "rescuing uncertain" in lowered or "relaxed vad" in lowered:
            return "Checking uncertain lyric sections…"
        if "coverage" in lowered:
            return "Checking audio coverage…"
        if "building lrc" in lowered or "building synced" in lowered:
            return "Building synced lyrics…"
        if "aligning lyric lines" in lowered:
            return "Matching lyrics to the audio…"
        if "finalizing" in lowered:
            return "Finalizing synced lyrics…"
        return text

    def _on_ai_sync_progress(self, message: str) -> None:
        raw_message = str(message or "").strip()
        display_message = raw_message
        total = 8
        step = 0
        marker = "__AI_SYNC_PROGRESS__|"
        if raw_message.startswith(marker):
            payload = raw_message[len(marker):]
            parts = payload.split("|", 2)
            if len(parts) == 3:
                try:
                    step = max(0, int(parts[0]))
                    total = max(1, int(parts[1]))
                    display_message = parts[2].strip() or "Working…"
                except (TypeError, ValueError):
                    step = 0
                    total = 8
                    display_message = raw_message
        else:
            lowered = raw_message.lower()
            if "loading audio" in lowered:
                step = 1
            elif "whisperx model" in lowered or "asr model" in lowered:
                step = 2
            elif "transcribing" in lowered:
                step = 3
            elif "forced alignment" in lowered or "aligning detected words" in lowered:
                step = 4
            elif "coverage" in lowered or "relaxed vad" in lowered:
                step = 5
            elif "building lrc" in lowered or "building synced" in lowered:
                step = 6
            elif "aligning lyric lines" in lowered:
                step = 7
            elif "finalizing" in lowered:
                step = 8

        display_message = self._humanize_ai_sync_progress(display_message)
        self._show_status_message(display_message)
        overlay = getattr(self, "ai_sync_overlay", None)
        if overlay is None:
            return
        overlay.update_progress(step, total, "AI Sync", display_message)

        # Watchdog: if building LRC (final step) takes too long, show a soft timeout message
        try:
            # cancel previous watchdog if any when not in building step
            if step != 4:
                self._stop_ai_sync_watchdog()

            if step >= max(1, total - 2) and not getattr(self, "_ai_sync_watchdog_timer", None):
                # start a 2-minute watchdog that nudges the overlay if not completed
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.setInterval(120000)  # 2 minutes
                def _on_watchdog():
                    ov = getattr(self, "ai_sync_overlay", None)
                    if ov is not None:
                        ov.update_progress(-1, total, "AI Sync", "Still working on the final timing — you can cancel")
                timer.timeout.connect(_on_watchdog)
                timer.start()
                self._ai_sync_watchdog_timer = timer
        except Exception:  # noqa: BLE001, S110
            # non-fatal; overlay is advisory
            pass

    def _stop_ai_sync_watchdog(self) -> None:
        timer = getattr(self, "_ai_sync_watchdog_timer", None)
        if timer is not None:
            timer.stop()
            self._ai_sync_watchdog_timer = None

    def _cancel_ai_sync(self) -> None:
        if self.ai_batch_sync.busy:
            self.ai_batch_sync.cancel()
            return
        worker = getattr(self, "_ai_sync_worker", None)
        if worker is not None and worker.isRunning():
            self._ai_sync_cancelled_worker = worker
            self._stop_ai_sync_watchdog()
            worker.requestInterruption()
            overlay = getattr(self, "ai_sync_overlay", None)
            if overlay is not None:
                overlay.finish_batch("AI sync cancelled.", cancelled=True)
