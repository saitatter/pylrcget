"""The order of AI sync decisions, with every model replaced by a fake."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ui.workers.ai import pipeline
from ui.workers.ai.demucs_candidate import AlignmentCandidate

WORDS = [
    {"start": 1.0, "end": 3.0, "text": "First line", "words": [
        {"word": "First", "start": 1.0, "end": 1.5}, {"word": "line", "start": 1.6, "end": 2.0}]},
    {"start": 4.0, "end": 6.0, "text": "Second line", "words": [
        {"word": "Second", "start": 4.0, "end": 4.5}, {"word": "line", "start": 4.6, "end": 5.0}]},
]
LYRICS = "First line\nSecond line"


class Worker:
    """The part of the Qt worker that the pipeline uses."""

    def __init__(self, lyrics=LYRICS, *, language="auto", device="cpu", anchors=None, cancel_at=None) -> None:
        self.audio_path = "song.wav"
        self.plain_lyrics = lyrics
        self.manual_anchors = anchors or []
        self.whisper_model = "base"
        self._language = language
        self._device = device
        self._enable_fuzzy = True
        self._fuzzy_threshold = 60
        self._fuzzy_window_words = 6
        self._enable_demucs_candidate = True
        self._checks = 0
        self._cancel_at = cancel_at
        self.stages: list[tuple[int, str]] = []
        self.results: list[tuple[bool, str, str]] = []
        self.completed = SimpleNamespace(emit=lambda *result: self.results.append(result))

    def _resolve_device(self) -> str:
        return self._device

    def _emit_stage(self, step, total, message) -> None:
        assert total == 8
        self.stages.append((step, message))

    def isInterruptionRequested(self) -> bool:
        self._checks += 1
        return self._cancel_at is not None and self._checks >= self._cancel_at


@pytest.fixture
def ai(monkeypatch):
    whisperx = MagicMock()
    whisperx.align.side_effect = lambda segments, *_args: {"segments": segments}
    model = MagicMock()
    model.transcribe.side_effect = lambda *_args, **_kwargs: {"language": "ro", "segments": [dict(s) for s in WORDS]}
    state = SimpleNamespace(
        whisperx=whisperx, model=model, aligner=False, relaxed=False,
        load_model=MagicMock(return_value=model), load_aligner=MagicMock(return_value=("align", "meta")),
        router=MagicMock(return_value=AlignmentCandidate("[00:01.00]First line", "mix", 20.0)),
    )
    monkeypatch.setitem(sys.modules, "whisperx", whisperx)
    for name, value in {
        "_check_ai_sync_available": lambda: (True, ""),
        "_patch_whisperx_audio_loading": lambda: None,
        "_preferred_whisper_compute_type": lambda _device: "int8",
        "_get_cached_whisperx_model": state.load_model,
        "_get_cached_align_model": state.load_aligner,
        "get_cached_audio": lambda *_args, **_kwargs: [0.0] * 16000 * 8,
        "_lyrics_aligner_available": lambda: state.aligner,
        "_should_retry_with_relaxed_vad": lambda *_args: state.relaxed,
        "detect_text_language": lambda _text: SimpleNamespace(language=None),
    }.items():
        monkeypatch.setattr(pipeline, name, value)
    monkeypatch.delenv("PYLRCGET_AI_LEGACY_FULL_RETRIES", raising=False)
    monkeypatch.delenv("PYLRCGET_AI_LOCAL_RESCUE", raising=False)
    state.run = lambda worker: pipeline.run_ai_sync_pipeline(worker, align_optional_demucs=state.router)
    return state


def test_missing_dependencies_stop_before_any_work(ai, monkeypatch):
    monkeypatch.setattr(pipeline, "_check_ai_sync_available", lambda: (False, "Install the AI packages."))
    worker = Worker()
    ai.run(worker)
    assert worker.results == [(False, "Install the AI packages.", "")]
    assert worker.stages == []


def test_english_lyrics_use_the_phonetic_aligner_without_loading_whisperx(ai):
    ai.aligner = True
    worker = Worker(language="en")
    ai.run(worker)
    assert worker.results == [
        (True, "Lyrics synchronized successfully with lyrics-aligner (mix).", "[00:01.00]First line"),
    ]
    ai.load_model.assert_not_called()
    assert [step for step, _message in worker.stages] == [1, 2, 8]


def test_language_detected_from_the_text_selects_the_aligner(ai, monkeypatch):
    ai.aligner = True
    monkeypatch.setattr(pipeline, "detect_text_language", lambda _text: SimpleNamespace(language="en"))
    worker = Worker()
    ai.run(worker)
    assert worker.results[0][0]
    ai.load_model.assert_not_called()


@pytest.mark.parametrize("outcome", [RuntimeError("model"), AlignmentCandidate("", "mix", 0.0)])
def test_failed_english_alignment_falls_back_to_whisperx_once(ai, outcome):
    ai.aligner = True
    ai.router.side_effect = [outcome]
    worker = Worker(language="en")
    ai.run(worker)
    assert worker.results == [
        (True, "Lyrics synchronized successfully.", "[00:01.00] First line\n[00:04.00] Second line"),
    ]
    assert ai.router.call_count == 1
    assert ai.model.transcribe.call_args.kwargs == {"language": "en"}


def test_language_detected_from_audio_selects_the_aligner(ai):
    ai.aligner = True
    ai.model.transcribe.side_effect = [{"language": "en", "segments": []}]
    worker = Worker()
    ai.run(worker)
    assert worker.results[0][1].endswith("lyrics-aligner (mix).")
    ai.whisperx.align.assert_not_called()


def test_failed_alignment_after_audio_detection_is_reported(ai):
    ai.aligner = True
    ai.router.side_effect = RuntimeError("model")
    ai.model.transcribe.side_effect = [{"language": "en", "segments": []}]
    worker = Worker()
    ai.run(worker)
    assert worker.results == [
        (False, "English lyrics-aligner failed; WhisperX was not used as a fallback.", ""),
    ]


def test_other_languages_use_whisperx(ai):
    ai.aligner = True
    worker = Worker(language="ro")
    ai.run(worker)
    ai.router.assert_not_called()
    assert worker.results == [
        (True, "Lyrics synchronized successfully.", "[00:01.00] First line\n[00:04.00] Second line"),
    ]
    assert [step for step, _message in worker.stages] == [1, 2, 3, 4, 5, 5, 6, 7, 8]


def test_manual_anchors_skip_the_phonetic_aligner(ai):
    ai.aligner = True
    worker = Worker(language="en", anchors=[{"line_index": 0, "start": 1.0}])
    ai.run(worker)
    ai.router.assert_not_called()
    assert worker.results[0][0]
    assert any("1 manual anchor hint" in message for _step, message in worker.stages)


def test_missing_lyrics_build_lines_from_speech(ai):
    worker = Worker("")
    ai.run(worker)
    ok, _message, lrc = worker.results[0]
    assert ok
    assert "First line" in lrc
    assert ai.model.transcribe.call_count == 1


def test_silence_is_reported(ai):
    ai.model.transcribe.side_effect = lambda *_args, **_kwargs: {"language": "ro", "segments": []}
    worker = Worker("")
    ai.run(worker)
    assert worker.results == [(False, "Could not generate synced lyrics — no speech detected.", "")]


def test_word_alignment_retries_on_the_cpu(ai):
    ai.whisperx.align.side_effect = [RuntimeError("cuda"), {"segments": WORDS}]
    worker = Worker(language="ro", device="cuda")
    ai.run(worker)
    assert [call.kwargs["device"] for call in ai.load_aligner.call_args_list] == ["cuda", "cpu"]
    assert worker.results[0][0]


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_failed_word_alignment_keeps_the_transcribed_segments(ai, device):
    ai.whisperx.align.side_effect = RuntimeError("broken")
    worker = Worker(language="ro", device=device)
    ai.run(worker)
    assert worker.results[0][2] == "[00:01.00] First line\n[00:04.00] Second line"


def test_lost_word_coverage_uses_the_segment_times(ai):
    late = [{"start": 20.0, "end": 24.0, "text": "First line"}, {"start": 30.0, "end": 34.0, "text": "Second line"}]
    ai.model.transcribe.side_effect = lambda *_args, **_kwargs: {"language": "ro", "segments": late}
    ai.whisperx.align.side_effect = lambda *_args: {"segments": []}
    worker = Worker(language="ro")
    ai.run(worker)
    assert worker.results[0][2].startswith("[00:20.00] First line")


def test_low_coverage_runs_one_relaxed_pass(ai, monkeypatch):
    ai.relaxed = True
    better = [dict(segment, start=segment["start"] + 1) for segment in WORDS]
    monkeypatch.setattr(pipeline, "_select_best_relaxed_segments", lambda *_args: better)
    worker = Worker("", language="ro")
    ai.run(worker)
    assert ai.load_model.call_count == 2
    assert ai.load_model.call_args.kwargs["vad_options"] == {"vad_onset": 0.15, "vad_offset": 0.05}
    assert worker.results[0][0]
    assert any("(1/1, onset 0.15)" in message for _step, message in worker.stages)


def test_line_matching_falls_back_to_the_greedy_search(ai, monkeypatch):
    monkeypatch.setattr(pipeline, "_align_lyrics_to_segments_viterbi", MagicMock(side_effect=ValueError("x")))
    greedy = MagicMock(return_value="[00:01.00] First line\nnot a line\n[bad] x")
    monkeypatch.setattr(pipeline, "_align_lyrics_to_segments", greedy)
    worker = Worker(language="ro")
    ai.run(worker)
    assert greedy.call_args.kwargs == {"enable_fuzzy": True, "fuzzy_threshold": 60, "fuzzy_window_words": 6}
    assert worker.results[0][2] == "[00:01.00] First line"


def test_local_rescue_replaces_only_the_uncertain_window(ai, monkeypatch):
    monkeypatch.setenv("PYLRCGET_AI_LOCAL_RESCUE", "1")
    monkeypatch.setattr(pipeline, "_find_targeted_retry_window", lambda *_args: (3.0, 6.0))
    rescue = MagicMock(return_value=[dict(WORDS[1])])
    monkeypatch.setattr(pipeline, "transcribe_local_rescue", rescue)
    replace = MagicMock(return_value=WORDS)
    monkeypatch.setattr(pipeline, "replace_segments_in_windows", replace)
    worker = Worker(language="ro")
    ai.run(worker)
    rescue.assert_called_once()
    replace.assert_called_once()
    assert worker.results[0][0]


def test_legacy_mode_repeats_the_song_in_short_windows(ai, monkeypatch):
    monkeypatch.setenv("PYLRCGET_AI_LEGACY_FULL_RETRIES", "1")
    monkeypatch.setattr(pipeline, "_should_retry_with_short_windows", lambda _segments: True)
    monkeypatch.setattr(pipeline, "get_cached_audio", lambda *_args, **_kwargs: range(16000 * 60))
    windows = MagicMock(return_value=[*WORDS, dict(WORDS[1], start=40.0, end=42.0)])
    monkeypatch.setattr(pipeline, "_transcribe_fixed_windows", windows)
    monkeypatch.setattr(pipeline, "_should_use_per_chunk_alignment", lambda *_args: True)
    chunks = MagicMock(return_value=WORDS)
    monkeypatch.setattr(pipeline, "_align_segments_per_chunks", chunks)
    worker = Worker(language="ro")
    ai.run(worker)
    assert [(c.kwargs["window_s"], c.kwargs["step_s"]) for c in windows.call_args_list] == [(60.0, 45.0), (30.0, 20.0)]
    assert chunks.call_count == 2
    assert worker.results[0][0]


@pytest.mark.parametrize("cancel_at", [1, 2])
def test_cancellation_stops_before_transcription(ai, cancel_at):
    worker = Worker(language="ro", cancel_at=cancel_at)
    ai.run(worker)
    assert worker.results == [(False, "Cancelled.", "")]
    ai.model.transcribe.assert_not_called()


def test_unexpected_errors_are_reported(ai):
    ai.load_model.side_effect = RuntimeError("out of memory")
    worker = Worker(language="ro")
    ai.run(worker)
    assert worker.results == [(False, "AI sync failed: out of memory", "")]
