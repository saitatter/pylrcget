"""AI synchronization orchestration, independent from the Qt subprocess boundary."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from .alignment import (
    _align_lyrics_to_segments,
    _align_lyrics_to_segments_viterbi,
    _repair_repeated_prefix_timestamp_gaps,
)
from .audio_cache import get_cached_audio
from .demucs_candidate import (
    AlignmentCandidate,
)
from .demucs_candidate import (
    candidate_quality as _demucs_candidate_quality,
)
from .demucs_candidate import (
    is_available as _demucs_available,
)
from .demucs_candidate import (
    separated_vocal_audio as _separated_vocal_audio,
)
from .inference_runtime import (
    _check_ai_sync_available,
    _get_cached_align_model,
    _get_cached_whisperx_model,
    _patch_whisperx_audio_loading,
    _preferred_whisper_compute_type,
)
from .language import detect_text_language
from .local_rescue import (
    build_rescue_windows,
    replace_segments_in_windows,
    transcribe_local_rescue,
)
from .lrc import (
    _build_lrc_from_segments,
    _format_ts,
)
from .lyrics_aligner import align as _align_with_lyrics_aligner
from .lyrics_aligner import is_available as _lyrics_aligner_available
from .router import build_default_router
from .transcription import (
    _align_segments_per_chunks,
    _approximate_word_timestamps_from_segments,
    _find_targeted_retry_window,
    _normalized_transcribe_language,
    _segment_tail_seconds,
    _select_best_relaxed_segments,
    _should_retry_with_relaxed_vad,
    _should_retry_with_short_windows,
    _should_use_per_chunk_alignment,
    _transcribe_fixed_windows,
)

logger = logging.getLogger(__name__)
_DEMUCS_QUALITY_GATE = 14.0
_LEGACY_FULL_RETRIES_ENV = "PYLRCGET_AI_LEGACY_FULL_RETRIES"
_BACKEND_ROUTER = build_default_router()


def _legacy_full_retries_enabled() -> bool:
    """Return whether the pre-v2 stack of full-song retries is requested."""
    return os.environ.get(_LEGACY_FULL_RETRIES_ENV, "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _relaxed_vad_retry_configs(
    *,
    device: str,
    legacy_full_retries: bool,
) -> tuple[dict[str, float], ...]:
    """Return conservative retries by default, or the legacy full stack."""
    configs: tuple[dict[str, float], ...]
    if device == "cuda":
        configs = ({"vad_onset": 0.15, "vad_offset": 0.05},)
    else:
        configs = (
            {"vad_onset": 0.15, "vad_offset": 0.05},
            {"vad_onset": 0.10, "vad_offset": 0.03},
            {"vad_onset": 0.02, "vad_offset": 0.01},
        )
    return configs if legacy_full_retries else configs[:1]


def _select_alignment_backend(language: str | None, *, device: str):
    return _BACKEND_ROUTER.select(
        language,
        device=device,
        available_backends={"lyrics-aligner": _lyrics_aligner_available()},
    )


def align_with_optional_demucs(
    audio_path: str,
    plain_lyrics: str,
    *,
    device: str,
    enable_demucs_candidate: bool,
    aligner_device: str | None = None,
    aligner=_align_with_lyrics_aligner,
    demucs_available=_demucs_available,
    separated_audio=_separated_vocal_audio,
    quality=_demucs_candidate_quality,
) -> AlignmentCandidate:
    """Align the mix, adding separated-vocal evidence when Demucs is enabled.

    The aligner searches one path over the scores of the mix and of its
    separated vocals, which is more accurate than either recording alone.
    Separation takes a few seconds on an accelerator and is then always used.
    On the CPU it takes far longer than the alignment itself, so it only runs
    when the mix alignment looks structurally poor.

    ``device`` drives vocal separation; ``aligner_device`` may place the
    aligner model elsewhere and defaults to the same device.
    """
    aligner_device = aligner_device or device
    use_demucs = enable_demucs_candidate and demucs_available()

    def align_with_vocal_stem() -> AlignmentCandidate | None:
        try:
            with separated_audio(audio_path, device=device) as vocal_path:
                lrc = aligner(
                    audio_path,
                    plain_lyrics,
                    device=aligner_device,
                    vocal_stem_path=vocal_path,
                )
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("Demucs vocal evidence failed; aligning the mix alone: %s", exc)
            return None
        if not lrc.strip():
            return None
        return AlignmentCandidate(
            lrc=lrc, source="mix + Demucs vocal", quality=quality(lrc, plain_lyrics)
        )

    if use_demucs and device != "cpu":
        candidate = align_with_vocal_stem()
        if candidate is not None:
            return candidate

    mix_lrc = aligner(audio_path, plain_lyrics, device=aligner_device)
    mix = AlignmentCandidate(
        lrc=mix_lrc, source="mix", quality=quality(mix_lrc, plain_lyrics)
    )
    if not use_demucs or device != "cpu" or not mix.lrc.strip():
        return mix
    if mix.quality >= _DEMUCS_QUALITY_GATE:
        logger.info(
            "Skipping CPU vocal separation because the mix alignment looks consistent (%.2f).",
            mix.quality,
        )
        return mix
    return align_with_vocal_stem() or mix


def _lyrics_aligner_device(worker, device: str) -> str:
    """Place the English aligner on the CPU unless a device was chosen explicitly.

    Its recurrent layers walk one long sequence step by step, which measured
    slower on CUDA than on the CPU with identical output. Automatic selection
    therefore keeps the accelerator for stages that benefit from it.
    """
    requested = str(getattr(worker, "_device", "") or "").strip().lower()
    return "cpu" if requested == "auto" else device


def _try_lyrics_aligner(
    worker,
    *,
    device: str,
    stage: int,
    stage_message: str,
    fallback_stage: int | None = None,
    fallback_message: str | None = None,
    empty_message: str | None = None,
    router=align_with_optional_demucs,
) -> AlignmentCandidate | None:
    """Run the configured English aligner once and centralize fallback handling."""
    if getattr(worker, "manual_anchors", None) or not _lyrics_aligner_available():
        return None
    worker._emit_stage(stage, 8, stage_message)
    try:
        candidate = router(
            worker.audio_path,
            worker.plain_lyrics,
            device=device,
            aligner_device=_lyrics_aligner_device(worker, device),
            enable_demucs_candidate=worker._enable_demucs_candidate,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("lyrics-aligner failed; falling back to WhisperX: %s", exc)
        if fallback_stage is not None and fallback_message:
            worker._emit_stage(fallback_stage, 8, fallback_message)
        return None
    if candidate.lrc.strip():
        return candidate
    logger.warning("lyrics-aligner returned no aligned lyric lines; using WhisperX.")
    if fallback_stage is not None:
        message = empty_message or fallback_message
        if message:
            worker._emit_stage(fallback_stage, 8, message)
    return None


def _complete_with_lyrics_aligner(worker, candidate: AlignmentCandidate) -> None:
    worker._emit_stage(8, 8, "Finalizing lyrics-aligner result…")
    worker.completed.emit(
        True,
        "Lyrics synchronized successfully with lyrics-aligner "
        f"({candidate.source}).",
        candidate.lrc,
    )


class _SyncStopped(Exception):
    """End the run with a message for the user."""


class _AiSyncRun:
    """One synchronization: phonetic alignment first, WhisperX otherwise."""

    def __init__(self, worker, align_optional_demucs) -> None:
        self.worker = worker
        self.align_optional_demucs = align_optional_demucs
        self.legacy_full_retries = _legacy_full_retries_enabled()
        self.plain_lines = worker.plain_lyrics.splitlines() if worker.plain_lyrics else []
        self.lyrics_aligner_attempted = False

    def stage(self, step: int, message: str) -> None:
        self.worker._emit_stage(step, 8, message)

    def check_cancelled(self) -> None:
        if self.worker.isInterruptionRequested():
            raise _SyncStopped("Cancelled.")

    def run(self) -> None:
        self.device = self.worker._resolve_device()
        self.stage(1, f"Loading audio file ({Path(self.worker.audio_path).name})…")
        self.check_cancelled()
        self.language = self._language_from_settings_or_text()
        self.detected_language = self.language
        if self._complete_english_before_transcription():
            return
        self._load_whisperx()
        if self._complete_english_after_audio_detection():
            return

        segments = self._transcribe_and_align(self.model, pass_label="base pass")
        self._report_backend()
        segments = self._rescue_uncertain_window(segments)
        segments = self._retry_with_short_windows(segments)
        segments = self._retry_with_relaxed_vad(segments)
        lrc = self._build_lrc(segments)
        self.stage(8, "Finalizing AI sync result…")
        if not lrc.strip():
            raise _SyncStopped("Could not generate synced lyrics — no speech detected.")
        self.worker.completed.emit(True, "Lyrics synchronized successfully.", lrc)

    # Language and the English aligner

    def _language_from_settings_or_text(self) -> str | None:
        language = _normalized_transcribe_language(self.worker._language)
        if language is not None or not self.plain_lines:
            return language
        self.stage(1, "Detecting lyrics language from supplied text…")
        language = detect_text_language(self.worker.plain_lyrics).language
        if language is not None:
            self.stage(1, f"Detected lyrics language: {language} (text evidence).")
        return language

    def _uses_lyrics_aligner(self, language: str | None) -> bool:
        backend = _select_alignment_backend(language, device=self.device)
        return backend.backend_name == "lyrics-aligner"

    def _complete_with_aligner(self, **stages) -> bool:
        self.lyrics_aligner_attempted = True
        candidate = _try_lyrics_aligner(
            self.worker, device=self.device, router=self.align_optional_demucs, **stages
        )
        if candidate is None:
            return False
        _complete_with_lyrics_aligner(self.worker, candidate)
        return True

    def _complete_english_before_transcription(self) -> bool:
        if (
            not self.plain_lines
            or self.worker.manual_anchors
            or self.language != "en"
            or not self._uses_lyrics_aligner(self.language)
        ):
            return False
        return self._complete_with_aligner(
            stage=2,
            stage_message="English selected — lyrics-aligner phonetic alignment…",
            fallback_stage=2,
            fallback_message="lyrics-aligner failed — loading WhisperX fallback…",
        )

    def _complete_english_after_audio_detection(self) -> bool:
        if not self.plain_lines or self.lyrics_aligner_attempted or self.worker.manual_anchors:
            return False
        if self.language is None:
            self.stage(3, f"WhisperX language detection only (device: {self.device})…")
            try:
                detection = self.model.transcribe(self.audio)
                self.detected_language = _normalized_transcribe_language(detection.get("language"))
            except (RuntimeError, TypeError, ValueError) as exc:
                logger.warning("Language detection failed; continuing with WhisperX: %s", exc)
        if not self._uses_lyrics_aligner(self.detected_language):
            return False
        if self._complete_with_aligner(
            stage=4,
            stage_message="English detected — lyrics-aligner phonetic alignment…",
        ):
            return True
        if _lyrics_aligner_available():
            raise _SyncStopped("English lyrics-aligner failed; WhisperX was not used as a fallback.")
        return False

    def _report_backend(self) -> None:
        language = (self.detected_language or "unknown").lower()
        self.stage(
            5,
            f"Detected language: {language}. "
            f"Selecting English lyrics-aligner or WhisperX fallback…",
        )
        if self.plain_lines and language == "en" and not _lyrics_aligner_available():
            self.stage(5, "English detected, but lyrics-aligner is not configured — using WhisperX…")

    # WhisperX transcription and word alignment

    def _load_whisperx(self) -> None:
        import whisperx

        self.whisperx = whisperx
        self.compute_type = _preferred_whisper_compute_type(self.device)
        self.stage(
            2,
            f"Loading WhisperX ASR ({self.worker.whisper_model}, device: {self.device}, "
            f"compute: {self.compute_type})…",
        )
        self.model = self._whisperx_model()
        self.check_cancelled()
        _patch_whisperx_audio_loading()
        self.audio = get_cached_audio(
            self.worker.audio_path,
            sample_rate=16000,
            loader=lambda: whisperx.load_audio(self.worker.audio_path),
        )
        self.duration_s = float(len(self.audio)) / 16000.0 if hasattr(self.audio, "__len__") else 0.0

    def _whisperx_model(self, **options):
        return _get_cached_whisperx_model(
            self.whisperx,
            self.worker.whisper_model,
            device=self.device,
            compute_type=self.compute_type,
            **options,
        )

    def _transcribe_and_align(
        self,
        model,
        *,
        pass_label: str,
        fixed_window_s: float = 60.0,
        fixed_step_s: float = 45.0,
    ) -> list[dict]:
        self.stage(
            3,
            f"WhisperX transcription ({pass_label}, language: {self.language or 'auto-detect'}, "
            f"device: {self.device})…",
        )
        options = {} if self.language is None else {"language": self.language}
        result = model.transcribe(self.audio, **options)
        self.detected_language = self.language or _normalized_transcribe_language(result.get("language"))
        raw_segments = [dict(segment) for segment in result.get("segments", [])]
        chunked_segments = self._transcribe_missing_tail(model, raw_segments, fixed_window_s, fixed_step_s)
        if chunked_segments:
            raw_segments = chunked_segments

        self.stage(
            4,
            f"WhisperX forced alignment ({pass_label}, language: "
            f"{self.detected_language or 'auto'})…",
        )
        language = self.language or result.get("language", "en")
        aligned_segments = self._align_words(
            raw_segments if chunked_segments else result.get("segments", []),
            language="en" if language == "auto" else str(language),
            chunked=bool(chunked_segments),
        )
        lost_s = _last_segment_end(raw_segments) - _segment_tail_seconds(aligned_segments)
        if lost_s >= 12.0:
            recovered_segments = _approximate_word_timestamps_from_segments(raw_segments)
            if recovered_segments:
                logger.warning(
                    "Forced alignment lost %.2fs of ASR coverage; using coarse segment word timings.",
                    lost_s,
                )
                return recovered_segments
        return aligned_segments

    def _transcribe_missing_tail(self, model, raw_segments, window_s: float, step_s: float) -> list[dict]:
        """Return fixed-window segments when they cover more than the first pass."""
        tail = _last_segment_end(raw_segments)
        if not self.legacy_full_retries or self.duration_s - tail < 20.0:
            return []
        chunked_segments = _transcribe_fixed_windows(
            model,
            self.audio,
            duration_s=self.duration_s,
            language=self.detected_language,
            window_s=window_s,
            step_s=step_s,
        )
        if len(chunked_segments) <= len(raw_segments):
            return []
        logger.warning(
            "ASR coverage ended at %.2fs of %.2fs; using %d fixed-window segments.",
            tail,
            self.duration_s,
            len(chunked_segments),
        )
        return chunked_segments

    def _align_words(self, segments: list[dict], *, language: str, chunked: bool) -> list[dict]:
        """Add word times, retrying on the CPU and keeping the segments on failure."""
        try:
            aligned = self._align_on(self.device, segments, language)
            if chunked and _should_use_per_chunk_alignment(segments, aligned):
                return self._align_on(self.device, segments, language, per_chunk=True)
            return aligned
        except Exception as exc:  # noqa: BLE001
            if self.device == "cpu":
                logger.warning("CPU alignment failed, using raw segments: %s", exc)
                return segments
            logger.warning("Alignment on %s failed, retrying on CPU: %s", self.device, exc)
        try:
            return self._align_on("cpu", segments, language, per_chunk=chunked)
        except Exception as exc:  # noqa: BLE001
            logger.warning("CPU alignment also failed, using raw segments: %s", exc)
            return segments

    def _align_on(self, device: str, segments, language: str, *, per_chunk: bool = False) -> list[dict]:
        align_model, metadata = _get_cached_align_model(self.whisperx, language_code=language, device=device)
        if per_chunk:
            return _align_segments_per_chunks(
                self.whisperx, segments, align_model, metadata, self.audio, device
            )
        aligned = self.whisperx.align(segments, align_model, metadata, self.audio, device)
        return aligned.get("segments", [])

    # Second attempts for weak passages

    def _rescue_uncertain_window(self, segments: list[dict]) -> list[dict]:
        window = _find_targeted_retry_window(segments, self.plain_lines)
        if window is None:
            return segments
        logger.info(
            "Detected repeated lyrics near an ASR gap; targeted retry window: %.2fs-%.2fs.",
            window[0],
            window[1],
        )
        if os.environ.get("PYLRCGET_AI_LOCAL_RESCUE", "0") != "1":
            return segments
        windows = build_rescue_windows([window], audio_duration_seconds=self.duration_s, max_windows=1)
        self.stage(5, "Rescuing uncertain local lyric window…")
        rescued_segments = transcribe_local_rescue(
            self.model,
            self.audio,
            windows,
            language=self.language,
            is_cancelled=self.worker.isInterruptionRequested,
        )
        if not rescued_segments:
            return segments
        return replace_segments_in_windows(segments, rescued_segments, windows)

    def _retry_with_short_windows(self, segments: list[dict]) -> list[dict]:
        if (
            not self.legacy_full_retries
            or self.device == "cuda"
            or not _should_retry_with_short_windows(segments)
        ):
            return segments
        logger.info("Detected a long low-density ASR segment; retrying with short windows.")
        return self._transcribe_and_align(
            self.model,
            pass_label="short-window retry",
            fixed_window_s=30.0,
            fixed_step_s=20.0,
        )

    def _retry_with_relaxed_vad(self, segments: list[dict]) -> list[dict]:
        self.stage(5, "Checking speech coverage and selecting best pass…")
        if not _should_retry_with_relaxed_vad(self.audio, segments, self.plain_lines):
            return segments
        configs = _relaxed_vad_retry_configs(
            device=self.device,
            legacy_full_retries=self.legacy_full_retries,
        )
        candidates: list[list[dict]] = []
        for index, vad_options in enumerate(configs, start=1):
            onset = f"onset {vad_options['vad_onset']:.2f}"
            self.stage(
                5,
                f"Low coverage detected — running relaxed VAD retry ({index}/{len(configs)}, {onset})…",
            )
            model = self._whisperx_model(vad_method="pyannote", vad_options=vad_options)
            candidates.append(self._transcribe_and_align(model, pass_label=f"relaxed VAD pass ({onset})"))
        best = _select_best_relaxed_segments(segments, candidates, self.plain_lines, self.duration_s)
        if best is None:
            return segments
        logger.info(
            "Using relaxed VAD result (tail %.2fs -> %.2fs).",
            _segment_tail_seconds(segments),
            _segment_tail_seconds(best),
        )
        return best

    # Output

    def _build_lrc(self, segments: list[dict]) -> str:
        self.stage(6, "Building synced LRC output…")
        if not self.plain_lines:
            self.stage(7, "No plain lyrics provided — using segment-level timestamps…")
            return _build_lrc_from_segments(segments)
        anchors = self.worker.manual_anchors
        if anchors:
            self.stage(7, f"Aligning lyric lines (using {len(anchors)} manual anchor hint(s))…")
        else:
            self.stage(7, "Aligning lyric lines to word timestamps…")
        try:
            raw = _align_lyrics_to_segments_viterbi(self.plain_lines, segments, manual_anchors=anchors)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Viterbi alignment failed, falling back to greedy: %s", exc)
            raw = _align_lyrics_to_segments(
                self.plain_lines,
                segments,
                enable_fuzzy=self.worker._enable_fuzzy,
                fuzzy_threshold=self.worker._fuzzy_threshold,
                fuzzy_window_words=self.worker._fuzzy_window_words,
            )
        return _normalize_lrc_lines(_repair_repeated_prefix_timestamp_gaps(raw))


def _last_segment_end(segments: list[dict]) -> float:
    return max(
        (float(segment.get("end", 0.0)) for segment in segments if segment.get("end") is not None),
        default=0.0,
    )


def _normalize_lrc_lines(raw: str) -> str:
    """Rewrite well-formed timestamped lines and drop everything else."""
    lines: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("["):
            continue
        try:
            end = line.index("]")
            minutes, rest = line[1:end].split(":")
            seconds, centiseconds = rest.split(".")
            total = int(minutes) * 60 + int(seconds) + int(centiseconds) / 100.0
        except ValueError:
            continue
        lines.append(f"[{_format_ts(total)}] {line[end + 1:].strip()}")
    return "\n".join(lines)


def run_ai_sync_pipeline(self, *, align_optional_demucs=None) -> None:
    if align_optional_demucs is None:
        align_optional_demucs = align_with_optional_demucs
    try:
        ok, msg = _check_ai_sync_available()
        if not ok:
            raise _SyncStopped(msg)
        _AiSyncRun(self, align_optional_demucs).run()
    except _SyncStopped as stopped:
        self.completed.emit(False, str(stopped), "")
    except Exception as exc:
        logger.exception("AI sync failed")
        self.completed.emit(False, f"AI sync failed: {exc}", "")

__all__ = ["AlignmentCandidate", "align_with_optional_demucs", "run_ai_sync_pipeline"]
