from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from tests.test_support import qt_app
from ui.dialogs.publish_lyrics_dialog import (
    LintProblem,
    PublishLyricsDialog,
    PublishProgress,
    lint_lyrics,
)

SYNCED = "[ar:Artist]\n[00:01.00]First [Chorus] line\n[00:02.00]\n[00:03.00][00:05.00]Second line"


@pytest.fixture(autouse=True)
def app():
    return qt_app()


def _dialog(text=SYNCED, *, is_synced=True, lint=None, title="Song"):
    return PublishLyricsDialog(title, "Artist", "Album", 120.4, text, is_synced, lint)


def _started_payload(dialog) -> dict:
    with patch("ui.dialogs.publish_lyrics_dialog.PublishWorker") as worker:
        dialog._on_primary()
    worker.return_value.start.assert_called_once_with()
    return worker.call_args.args[0]


def test_lint_accepts_metadata_and_ordered_lines():
    assert lint_lyrics("[ar:Artist]\n[00:01.00]One\n[00:02.000]Two", is_synced=True) == []


@pytest.mark.parametrize(
    ("text", "is_synced", "expected"),
    [
        (" \n", False, [(1, "error")]),
        ("Only one line", False, [(1, "warning")]),
        ("[00:01.00]One\nTwo", True, [(2, "error")]),
        ("[00:05.00]One\n[00:01.00]Two\n[00:00.50]Three", True, [(2, "warning")]),
        ("[00:01.00]One\n[00:01.000]Two", True, [(2, "warning")]),
    ],
)
def test_lint_reports_the_line_and_severity(text, is_synced, expected):
    assert [(p.line, p.severity) for p in lint_lyrics(text, is_synced=is_synced)] == expected


def test_synced_publish_keeps_brackets_inside_the_plain_lyrics():
    payload = _started_payload(_dialog())

    assert payload["syncedLyrics"] == SYNCED
    assert payload["plainLyrics"] == "First [Chorus] line\n\nSecond line"


def test_plain_publish_sends_no_synced_lyrics():
    payload = _started_payload(_dialog("One\nTwo", is_synced=False))

    assert payload["plainLyrics"] == "One\nTwo"
    assert payload["syncedLyrics"] == ""


def test_errors_only_allow_closing():
    dialog = _dialog(lint=[LintProblem(1, "error", "Broken"), LintProblem(2, "warning", "Odd")])
    assert dialog.lint_table.rowCount() == 2
    assert dialog.btn_secondary.isHidden()

    with patch("ui.dialogs.publish_lyrics_dialog.PublishWorker") as worker:
        dialog._on_primary()

    worker.assert_not_called()
    assert dialog.publish_result is None


def test_warnings_need_a_second_confirmation():
    dialog = _dialog(lint=[LintProblem(1, "warning", "Short")])
    with patch("ui.dialogs.publish_lyrics_dialog.PublishWorker") as worker:
        dialog._on_primary()
        worker.assert_not_called()
        assert dialog.btn_primary.text() == "Publish Now"
        dialog._on_primary()
        worker.assert_called_once()


def test_dialog_cannot_be_dismissed_while_lyrics_are_being_published():
    dialog = _dialog()
    dialog.show()
    _started_payload(dialog)

    dialog.reject()
    dialog._on_secondary()
    dialog.close()
    assert dialog.isVisible()

    dialog._publish_done(False, "Rejected")
    assert dialog.publish_result is False
    assert dialog.btn_primary.isEnabled()
    dialog.reject()
    assert not dialog.isVisible()


def test_successful_publish_reports_progress_and_result():
    dialog = _dialog()
    _started_payload(dialog)
    dialog._set_progress(PublishProgress("Done", "In progress...", "Pending"))
    assert dialog.progress_table.item(1, 1).text() == "In progress..."

    with patch("ui.dialogs.publish_lyrics_dialog.QTimer") as timer:
        dialog._publish_done(True, "Published")

    assert dialog.publish_result is True
    timer.singleShot.assert_called_once_with(1000, dialog.accept)


def test_track_names_are_shown_literally():
    dialog = _dialog(title="I <3 You & Me")
    assert "I &lt;3 You &amp; Me" in dialog.info_label.text()
    dialog = _dialog(title="I <3 You", lint=[LintProblem(1, "warning", "Short")])
    dialog._on_primary()
    assert "I &lt;3 You" in dialog.info_label.text()
    dialog._set_primary_feedback = MagicMock()
    _started_payload(dialog)
    assert "I &lt;3 You" in dialog.info_label.text()
