"""Lyrics actions exercised through a real main window and database."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QDialog

LYRICS_ACTIONS = "ui.main_window_parts.lyrics_actions"


def _draft(track):
    return track.dirty_lyrics_present, track.dirty_lrc_lyrics, track.dirty_txt_lyrics


def test_edits_become_a_draft_of_the_edited_track_when_the_selection_changes(library):
    library.select(library.plain)
    library.edit_plain("Edited words")
    library.select(library.synced)

    assert _draft(library.track(library.plain)) == (True, None, "Edited words")
    assert library.track(library.plain).txt_lyrics == "Other words"
    assert not library.track(library.synced).dirty_lyrics_present


def test_batch_ai_sync_leaves_an_untouched_selected_track_without_a_draft(library):
    library.select(library.synced)

    library.window._get_ai_batch_track(library.synced)

    assert not library.track(library.synced).dirty_lyrics_present


def test_batch_ai_sync_never_copies_an_earlier_draft_to_the_selected_track(library):
    library.select(library.plain)
    library.edit_plain("Edited words")
    library.select(library.synced)

    library.window._get_ai_batch_track(library.synced)

    assert not library.track(library.synced).dirty_lyrics_present


def test_batch_ai_sync_uses_the_latest_unsaved_edit(library):
    library.select(library.plain)
    library.edit_plain("Edited words")

    assert library.window._get_ai_batch_track(library.plain).dirty_txt_lyrics == "Edited words"


def test_discarding_a_draft_also_drops_an_edit_that_is_still_pending(library):
    library.select(library.plain)
    library.edit_plain("Edited words")

    library.window._on_discard_draft_requested()
    library.window._flush_dirty_lyrics()

    assert not library.track(library.plain).dirty_lyrics_present
    assert library.window.lyrics_view.plain.toPlainText() == "Other words"
    assert not library.window._dirty_lyrics_timer.isActive()


def test_undoing_an_edit_by_hand_removes_the_draft(library):
    library.select(library.plain)
    library.edit_plain("Edited words")
    library.window._flush_dirty_lyrics()
    library.edit_plain("Other words")
    library.window._flush_dirty_lyrics()

    assert not library.track(library.plain).dirty_lyrics_present


def test_saving_commits_the_lyrics_and_clears_the_draft(library):
    library.select(library.plain)
    library.edit_plain("Edited words")
    library.window._flush_dirty_lyrics()
    library.window._sync_track_lyrics_outputs = MagicMock(return_value=True)

    library.window._on_lyrics_save_requested("", "Edited words")

    track = library.track(library.plain)
    assert track.txt_lyrics == "Edited words"
    assert not track.dirty_lyrics_present
    assert ("Lyrics saved.", "success") in library.toasts
    library.window._sync_track_lyrics_outputs.assert_called_once()


def test_saving_empty_text_clears_the_lyrics(library):
    library.select(library.synced)
    library.window._sync_track_lyrics_outputs = MagicMock(return_value=True)

    library.window._on_lyrics_save_requested("", " ")

    track = library.track(library.synced)
    assert not track.lrc_lyrics
    assert not track.txt_lyrics


def test_saving_warns_when_the_lyrics_files_cannot_be_written_yet(library):
    library.select(library.plain)
    library.window._sync_track_lyrics_outputs = MagicMock(return_value=False)

    with patch(f"{LYRICS_ACTIONS}.notify_user") as notify:
        library.window._on_lyrics_save_requested("", "Edited words")

    assert library.track(library.plain).txt_lyrics == "Edited words"
    assert notify.call_args.args[2] == "warning"


def test_saving_a_track_that_left_the_library_reports_the_failure(library):
    library.select(library.plain)
    library.db.execute("DELETE FROM tracks WHERE id = ?", (library.plain,))
    library.db.commit()

    with patch(f"{LYRICS_ACTIONS}.log_and_notify") as notify:
        library.window._on_lyrics_save_requested("", "Edited words")

    notify.assert_called_once()
    assert library.window.lyrics_view.btn_save.text() == "Save Failed"


def test_actions_without_a_selected_track_only_warn(library):
    library.select(None)
    window = library.window
    with patch(f"{LYRICS_ACTIONS}.notify_user") as notify:
        window._on_lyrics_save_requested("", "text")
        window._on_propagate_lyrics_requested("", "text")
        window._download_current_track_lyrics()
        window._search_current_track_lyrics()
        window._export_current_track_sidecars()
        window._on_discard_draft_requested()

    assert [call.args[2] for call in notify.call_args_list] == ["warning"] * 5


def _apply_from_search(library, plain: str, synced: str) -> None:
    class Dialog:
        def __init__(self, *_args, **kwargs) -> None:
            self.initial = kwargs
            self.lyricsSelected = MagicMock()

        def exec(self) -> None:
            self.lyricsSelected.connect.call_args.args[0](plain, synced)

    library.window._sync_track_lyrics_outputs = MagicMock(return_value=True)
    with patch("ui.dialogs.search_lyrics_dialog.SearchLyricsDialog", Dialog):
        library.window._search_current_track_lyrics()


def test_applying_synced_search_results_updates_the_editor_and_the_lists(library):
    from core.tracklist_models import LyricsState

    library.select(library.empty)
    library.window._update_single_track_lyrics_state = MagicMock(
        wraps=library.window._update_single_track_lyrics_state
    )
    _apply_from_search(library, "", "[00:02.00]Found line")

    track = library.track(library.empty)
    assert track.lrc_lyrics == "[00:02.00]Found line"
    assert track.txt_lyrics == "Found line"
    assert library.window._lyrics_state_from_track(track) is LyricsState.SYNCED
    library.window._update_single_track_lyrics_state.assert_called_once()
    library.window._sync_track_lyrics_outputs.assert_called_once()


def test_applying_plain_search_results_replaces_a_draft(library):
    library.select(library.plain)
    library.edit_plain("Edited words")
    _apply_from_search(library, "Found words", "")
    library.window._flush_dirty_lyrics()

    track = library.track(library.plain)
    assert track.txt_lyrics == "Found words"
    assert not track.dirty_lyrics_present


def test_empty_search_results_change_nothing(library):
    library.select(library.plain)
    _apply_from_search(library, " ", "")

    assert library.track(library.plain).txt_lyrics == "Other words"
    library.window._sync_track_lyrics_outputs.assert_not_called()


def _propagate(library, *, accepted: bool, targets: list[int], matches=({"id": 1},)) -> None:
    dialog = MagicMock()
    dialog.exec.return_value = QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected
    dialog.selected_track_ids.return_value = targets
    library.window.lyrics_output.sync_tracks = MagicMock(return_value=True)
    with (
        patch(f"{LYRICS_ACTIONS}.get_similar_lyrics_track_rows", return_value=list(matches)),
        patch("ui.dialogs.lyrics_propagate_dialog.LyricsPropagateDialog", return_value=dialog),
    ):
        library.window._on_propagate_lyrics_requested("[00:01.00]Saved line", "Saved line")


def test_propagating_saves_the_source_and_every_checked_track(library):
    library.select(library.synced)
    _propagate(library, accepted=True, targets=[library.plain, library.empty])

    for track_id in (library.synced, library.plain, library.empty):
        assert library.track(track_id).lrc_lyrics == "[00:01.00] Saved line"
    assert library.window.lyrics_output.sync_tracks.call_args.args[0] == [
        library.synced, library.plain, library.empty,
    ]


def test_propagating_changes_nothing_when_cancelled_or_nothing_is_checked(library):
    library.select(library.synced)
    _propagate(library, accepted=False, targets=[library.plain])
    _propagate(library, accepted=True, targets=[])
    _propagate(library, accepted=True, targets=[library.plain], matches=())

    assert library.track(library.plain).txt_lyrics == "Other words"
    assert not library.track(library.plain).lrc_lyrics


def test_cleanup_refreshes_the_open_track(library):
    from db.queries import update_track_null_lyrics

    library.select(library.plain)

    def cleanup(track_ids, _options, *, on_item_finished, on_finished):
        update_track_null_lyrics(library.db, track_ids[0])
        on_item_finished(track_ids[0], {"status": "cleaned"})
        on_finished(True, "Cleared 1 track.", {"cleaned": 1})
        return True

    library.window.lyrics_cleanup.cleanup = cleanup
    dialog = MagicMock()
    dialog.exec.return_value = QDialog.DialogCode.Accepted
    with patch(f"{LYRICS_ACTIONS}.LyricsCleanupDialog", return_value=dialog):
        library.window._clear_current_track_lyrics()

    assert library.window._editing_saved_lyrics == ("", "")
    assert ("Cleared 1 track.", "success") in library.toasts


def test_dropped_lyrics_files_load_as_a_draft_that_a_pending_edit_cannot_replace(library, tmp_path):
    source = tmp_path / "new.lrc"
    source.write_text("[00:03.00]Dropped line", encoding="utf-8")
    library.select(library.plain)
    library.edit_plain("Edited words")

    library.window._import_lyrics_file_as_draft(library.plain, str(source))
    library.window._flush_dirty_lyrics()

    assert _draft(library.track(library.plain)) == (True, "[00:03.00] Dropped line", "Dropped line")
    assert library.track(library.plain).txt_lyrics == "Other words"


def test_dropped_lyrics_files_without_usable_content_are_rejected(library, tmp_path):
    library.select(library.plain)
    for name, text in (("empty.txt", " "), ("untimed.lrc", "no timestamps"), ("image.png", "x")):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        library.window._import_lyrics_file_as_draft(library.plain, str(path))
    library.window._import_lyrics_file_as_draft(library.plain, str(tmp_path / "missing.txt"))

    assert not library.track(library.plain).dirty_lyrics_present


def test_ai_result_is_a_draft_that_a_pending_edit_cannot_replace(library):
    library.select(library.plain)
    library.edit_plain("Edited words")

    assert library.window._on_auto_sync_finished(True, "Ready", "[00:01.00]Timed", library.plain)
    library.window._flush_dirty_lyrics()

    track = library.track(library.plain)
    assert track.dirty_lrc_lyrics == "[00:01.00]Timed"
    assert track.txt_lyrics == "Other words"


def test_ai_watchdog_stops_when_the_sync_finishes(library):
    library.select(library.plain)
    window = library.window
    window._on_ai_sync_progress("__AI_SYNC_PROGRESS__|7|8|Aligning lyric lines")
    timer = window._ai_sync_watchdog_timer
    assert timer.isActive()

    window._on_auto_sync_finished(False, "Cancelled.", "", library.plain)

    assert not timer.isActive()
    assert window._ai_sync_watchdog_timer is None
