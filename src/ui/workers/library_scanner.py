# ui/library_scanner.py (or wherever LibraryScanner is defined)
import dataclasses
import logging
import os
import sqlite3
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from core.models import FsTrack
from core.utils import prepare_input
from db.database import (
    delete_tracks_by_paths,
    get_library_scan_index,
    get_orphan_lyrics_index,
    get_track_ids_by_paths,
    get_track_scan_state_index,
    prune_library,
    upsert_track_scan_states,
)
from db.query_modules.track_queries import TrackBatchInserter
from library.scan_library import (
    ScanRootUnavailableError,
    SidecarLookupCache,
    get_audio_file_signature,
    get_audio_signature,
    get_sidecar_scan_state,
    iter_audio_paths_with_signatures_and_audio_signatures,
    new_fs_track_from_path,
    read_audio_metadata_for_scan,
    read_lyrics_for_scan,
)
from library.scan_state import (
    TRACK_SCAN_STATE_SIGNATURE_VERSION,
    TrackScanState,
)
from ui.workers.scan_timings import ScanTimingStats as _ScanTimingStats

logger = logging.getLogger(__name__)
LIBRARY_SCAN_MAX_WORKERS = 4
LIBRARY_SCAN_MAX_PENDING_MULTIPLIER = 4
LIBRARY_SCAN_PROGRESS_INTERVAL_S = 0.75
LIBRARY_SCAN_BATCH_SIZE = 500


def _scan_mode_allows_sidecar(mode: str | None) -> bool:
    normalized = (mode or "both").strip().lower()
    return normalized not in {"embedded_only", "embedded-only"}


def _scan_mode_allows_embedded(mode: str | None) -> bool:
    normalized = (mode or "both").strip().lower()
    return normalized not in {"sidecar_only", "sidecar-only"}


def _no_sidecars_present(state: TrackScanState) -> bool:
    return state.sidecar_txt_present is False and state.sidecar_lrc_present is False


@dataclass(frozen=True)
class _ScanTaskResult:
    path: str
    replace_existing: bool
    track: object | None
    scan_state: TrackScanState | None = None


def _read_metadata_for_scan(path: str, *, timings: _ScanTimingStats | None = None):
    started_at = time.perf_counter()
    try:
        return read_audio_metadata_for_scan(path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Skipping unreadable audio file during scan: %s (%s)", path, exc)
        return None
    finally:
        if timings is not None:
            timings.record("metadata_read_s", time.perf_counter() - started_at)


def _scan_worker_count() -> int:
    cpu_count = os.cpu_count() or LIBRARY_SCAN_MAX_WORKERS
    return max(1, min(LIBRARY_SCAN_MAX_WORKERS, cpu_count))


def _scan_track_for_path(
    path: str,
    *,
    replace_existing: bool,
    lyrics_lookup_subdir: str,
    lyrics_file_pattern: str,
    scan_lyrics_source_mode: str,
    audio_signature: tuple[float | None, int | None] | None = None,
    audio_signature_ns: tuple[int | None, int | None] | None = None,
    sidecar_lookup_cache: SidecarLookupCache | None = None,
    timings: _ScanTimingStats | None = None,
) -> _ScanTaskResult:
    metadata_result = _read_metadata_for_scan(path, timings=timings)
    if metadata_result is None:
        return _ScanTaskResult(path=path, replace_existing=replace_existing, track=None)
    audio, metadata = metadata_result
    sidecar_state = get_sidecar_scan_state(
        path,
        lyrics_lookup_subdir,
        metadata=metadata,
        lyrics_file_pattern=lyrics_file_pattern,
        scan_lyrics_source_mode=scan_lyrics_source_mode,
        sidecar_lookup_cache=sidecar_lookup_cache,
        audio_signature=audio_signature,
        timing_hook=None if timings is None else timings.record,
    )
    signature = sidecar_state.file_signature
    if signature is None:
        sidecar_started = time.perf_counter()
        signature = get_audio_file_signature(
            path,
            lyrics_lookup_subdir,
            metadata=metadata,
            lyrics_file_pattern=lyrics_file_pattern,
            scan_lyrics_source_mode=scan_lyrics_source_mode,
            audio_signature=audio_signature,
            sidecar_lookup_cache=sidecar_lookup_cache,
            timing_hook=None if timings is None else timings.record,
            count_hook=None if timings is None else timings.record,
        )
        if timings is not None:
            timings.record("signature_lookup_s", time.perf_counter() - sidecar_started)
    lyrics_result = read_lyrics_for_scan(
        path,
        audio=audio,
        lyrics_lookup_subdir=lyrics_lookup_subdir,
        metadata=metadata,
        lyrics_file_pattern=lyrics_file_pattern,
        scan_lyrics_source_mode=scan_lyrics_source_mode,
        sidecar_lookup_cache=sidecar_lookup_cache,
        sidecar_state=sidecar_state,
        timing_hook=None if timings is None else timings.record,
    )
    track = new_fs_track_from_path(
        path,
        signature=signature,
        audio_signature=audio_signature,
        lyrics_lookup_subdir=lyrics_lookup_subdir,
        lyrics_file_pattern=lyrics_file_pattern,
        scan_lyrics_source_mode=scan_lyrics_source_mode,
        sidecar_lookup_cache=sidecar_lookup_cache,
        metadata=metadata,
        audio=audio,
        lyrics_result=lyrics_result,
        timing_hook=None if timings is None else timings.record,
    )
    if track is None:
        return _ScanTaskResult(path=path, replace_existing=replace_existing, track=None)
    audio_state = audio_signature_ns or get_audio_signature(path)
    use_embedded = _scan_mode_allows_embedded(scan_lyrics_source_mode)
    use_sidecar = _scan_mode_allows_sidecar(scan_lyrics_source_mode)
    scan_state = TrackScanState(
        track_id=0,
        audio_mtime_ns=audio_state[0],
        audio_size=audio_state[1],
        sidecar_signature=sidecar_state.signature,
        embedded_txt_present=lyrics_result.embedded_txt is not None if use_embedded else None,
        embedded_lrc_present=lyrics_result.embedded_lrc is not None if use_embedded else None,
        sidecar_txt_present=sidecar_state.txt_present if use_sidecar else None,
        sidecar_lrc_present=sidecar_state.lrc_present if use_sidecar else None,
        embedded_txt_lyrics=lyrics_result.embedded_txt if use_embedded else None,
        embedded_lrc_lyrics=lyrics_result.embedded_lrc if use_embedded else None,
        signature_version=TRACK_SCAN_STATE_SIGNATURE_VERSION,
        last_scan_at=time.time(),
    )
    return _ScanTaskResult(
        path=path,
        replace_existing=replace_existing,
        track=track,
        scan_state=scan_state,
    )


def _scan_sidecar_only_for_path(
    path: str,
    *,
    replace_existing: bool,
    metadata,
    previous_state: TrackScanState,
    sidecar_state,
    legacy_signature: tuple[float | None, int | None],
    lyrics_lookup_subdir: str,
    lyrics_file_pattern: str,
    scan_lyrics_source_mode: str,
    sidecar_lookup_cache: SidecarLookupCache,
    timings: _ScanTimingStats | None = None,
) -> _ScanTaskResult:
    if _scan_mode_allows_embedded(scan_lyrics_source_mode) and (
        previous_state.embedded_txt_present is None
        or previous_state.embedded_lrc_present is None
    ):
        return _ScanTaskResult(path=path, replace_existing=replace_existing, track=None)

    sidecar_lyrics = read_lyrics_for_scan(
        path,
        lyrics_lookup_subdir=lyrics_lookup_subdir,
        metadata=metadata,
        lyrics_file_pattern=lyrics_file_pattern,
        scan_lyrics_source_mode="sidecar_only",
        sidecar_lookup_cache=sidecar_lookup_cache,
        sidecar_state=sidecar_state,
        read_sidecar_txt=not (
            _scan_mode_allows_embedded(scan_lyrics_source_mode)
            and bool(previous_state.embedded_txt_present)
        ),
        read_sidecar_lrc=not (
            _scan_mode_allows_embedded(scan_lyrics_source_mode)
            and bool(previous_state.embedded_lrc_present)
        ),
        timing_hook=None if timings is None else timings.record,
    )
    use_embedded = _scan_mode_allows_embedded(scan_lyrics_source_mode)
    use_sidecar = _scan_mode_allows_sidecar(scan_lyrics_source_mode)
    embedded_txt = previous_state.embedded_txt_lyrics if use_embedded else None
    embedded_lrc = previous_state.embedded_lrc_lyrics if use_embedded else None
    sidecar_txt = sidecar_lyrics.sidecar_txt if use_sidecar else None
    sidecar_lrc = sidecar_lyrics.sidecar_lrc if use_sidecar else None
    # FsTrack is intentionally constructed here instead of opening the audio
    # file. Metadata is already represented by the DB index.
    track = FsTrack(
        file_path=path,
        file_name=os.path.basename(path),
        title=metadata.title,
        album=metadata.album,
        artist=metadata.artist,
        album_artist=metadata.album_artist,
        duration=metadata.duration,
        txt_lyrics=embedded_txt or sidecar_txt,
        lrc_lyrics=embedded_lrc or sidecar_lrc,
        track_number=metadata.track_number,
        modified_time=legacy_signature[0],
        file_size=legacy_signature[1],
        isrc=metadata.isrc,
        txt_lyrics_source="embedded" if embedded_txt else "sidecar" if sidecar_txt else None,
        lrc_lyrics_source="embedded" if embedded_lrc else "sidecar" if sidecar_lrc else None,
    )
    state = dataclasses.replace(
        previous_state,
        audio_mtime_ns=previous_state.audio_mtime_ns,
        audio_size=previous_state.audio_size,
        sidecar_signature=sidecar_state.signature,
        embedded_txt_present=(previous_state.embedded_txt_present if use_embedded else None),
        embedded_lrc_present=(previous_state.embedded_lrc_present if use_embedded else None),
        sidecar_txt_present=sidecar_state.txt_present if use_sidecar else None,
        sidecar_lrc_present=sidecar_state.lrc_present if use_sidecar else None,
        embedded_txt_lyrics=embedded_txt,
        embedded_lrc_lyrics=embedded_lrc,
        signature_version=TRACK_SCAN_STATE_SIGNATURE_VERSION,
        last_scan_at=time.time(),
    )
    return _ScanTaskResult(
        path=path,
        replace_existing=replace_existing,
        track=track,
        scan_state=state,
    )


class _ScanCancelled(Exception):
    """The user stopped the scan."""


class _LibraryScan:
    """One reconciliation of the library with the files on disk.

    Known files go through the cheapest check that proves them unchanged. The
    rest are read by worker threads; only the scan thread touches the database.
    """

    def __init__(self, scanner: "LibraryScanner", db: sqlite3.Connection) -> None:
        self.scanner = scanner
        self.db = db
        self.mode = scanner.scan_lyrics_source_mode
        self.started_at = self.last_progress_emit = time.perf_counter()
        self.timings = _ScanTimingStats()
        self.sidecar_lookup_cache = SidecarLookupCache()
        # Arguments shared by every sidecar and signature lookup.
        self.lookup_options = {
            "lyrics_file_pattern": scanner.lyrics_file_pattern,
            "scan_lyrics_source_mode": self.mode,
            "sidecar_lookup_cache": self.sidecar_lookup_cache,
        }
        self.total = self.scanned = self.unchanged = self.updated = 0
        self.reattached = self.worker_failures = 0
        self.batch: list = []
        self.pending_replacements: list[str] = []
        self.pending_scan_states: dict[str, TrackScanState] = {}
        self.batch_inserter = TrackBatchInserter(db)
        self.futures: dict[Future[_ScanTaskResult], None] = {}

    def run(self) -> str:
        """Scan everything and return the summary shown to the user."""
        self.existing_index = get_library_scan_index(self.db)
        scan_state_index = get_track_scan_state_index(self.db)
        self.existing_track_ids = get_track_ids_by_paths(self.db, list(self.existing_index))
        self.scan_state_by_path = {
            path: scan_state_index[track_id]
            for path, track_id in self.existing_track_ids.items()
            if track_id in scan_state_index
        }
        self._check_cancelled()
        paths = self._discover_paths()
        self._check_cancelled()
        self.total = len(paths)
        current_path_set = set(paths)
        removed_paths = [path for path in self.existing_index if path not in current_path_set]

        # Build orphan index *before* deleting removed tracks so we can
        # transfer lyrics to new tracks that match by metadata.
        self.orphan_index = get_orphan_lyrics_index(self.db, removed_paths)

        self._scan_paths(paths)
        self._flush_batch("")
        self._remove_tracks(removed_paths)
        self._log_summary(len(removed_paths))

        message = (
            f"Library scanning complete. Updated {self.updated}, "
            f"unchanged {self.unchanged}, removed {len(removed_paths)}."
        )
        if self.reattached:
            message += f" Reattached lyrics for {self.reattached} moved file(s)."
        return message

    def _check_cancelled(self) -> None:
        if self.scanner.isInterruptionRequested():
            raise _ScanCancelled

    def _discover_paths(self) -> list[str]:
        started = time.perf_counter()
        paths, self.signatures, self.audio_signatures = iter_audio_paths_with_signatures_and_audio_signatures(
            self.scanner.directories,
            excluded_paths=self.scanner.excluded_paths,
            excluded_patterns=self.scanner.excluded_patterns,
            strict_roots=True,
            sidecar_lookup_cache=self.sidecar_lookup_cache,
        )
        self.timings.record("path_discovery_s", time.perf_counter() - started)
        return paths

    def _scan_paths(self, paths: list[str]) -> None:
        max_workers = self.scanner.scan_worker_count
        max_pending = max_workers * LIBRARY_SCAN_MAX_PENDING_MULTIPLIER
        executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="library-scan")
        cancelled = False
        try:
            for path in paths:
                self._check_cancelled()
                while len(self.futures) >= max_pending:
                    self._check_cancelled()
                    self._drain_completed(block=True)
                if not self._scan_known_track(path):
                    self._submit(executor, path)
                self._drain_completed(block=False)
            while self.futures:
                self._check_cancelled()
                self._drain_completed(block=True)
        except _ScanCancelled:
            cancelled = True
            raise
        finally:
            executor.shutdown(wait=not cancelled, cancel_futures=cancelled)
            if cancelled:
                self.db.rollback()

    def _submit(self, executor: ThreadPoolExecutor, path: str) -> None:
        future = executor.submit(
            _scan_track_for_path,
            path,
            replace_existing=path in self.existing_index,
            lyrics_lookup_subdir=self.scanner.lyrics_lookup_subdir,
            audio_signature=self.signatures.get(path),
            audio_signature_ns=self.audio_signatures.get(path),
            timings=self.timings,
            **self.lookup_options,
        )
        self.futures[future] = None

    def _drain_completed(self, *, block: bool) -> None:
        if not self.futures:
            return
        done, _pending = wait(
            self.futures,
            timeout=None if block else 0,
            return_when=FIRST_COMPLETED,
        )
        for future in done:
            self.futures.pop(future, None)
            self.scanned += 1
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001
                self.worker_failures += 1
                logger.warning("Skipping audio file during scan worker failure: %s", exc)
                self._emit_progress("")
                continue
            self._store_result(result)

    def _scan_known_track(self, path: str) -> bool:
        """Settle a track without reading its audio file; False if it must be read."""
        existing = self.existing_index.get(path)
        if existing is None:
            return False
        previous_state = self.scan_state_by_path.get(path)
        if previous_state is None:
            return self._adopt_unchanged_track(path, existing)
        return self._scan_with_state(path, existing[1], previous_state)

    def _scan_with_state(self, path: str, metadata, previous_state: TrackScanState) -> bool:
        audio_signature = self.audio_signatures.get(path) or get_audio_signature(path)
        embedded_state_available = not _scan_mode_allows_embedded(self.mode) or (
            previous_state.embedded_txt_present is not None
            and previous_state.embedded_lrc_present is not None
        )
        if (
            previous_state.signature_version != TRACK_SCAN_STATE_SIGNATURE_VERSION
            or not embedded_state_available
            or (previous_state.audio_mtime_ns, previous_state.audio_size) != audio_signature
        ):
            return False

        started = time.perf_counter()
        sidecar_state = self._sidecar_state(path, metadata)
        self.timings.record("signature_check_s", time.perf_counter() - started)
        if previous_state.sidecar_signature == sidecar_state.signature:
            self.timings.record("audio_fast_path_s", 0.0000001)
            self.timings.record("audio_fast_path_count", 1)
            self.timings.record("audio_fast_path_hit_count", 1)
            self._mark_unchanged(path)
            return True

        # Normalized DB entity names can render a different set
        # of missing metadata-based candidates than the original
        # audio tags. If neither state has a sidecar, this hash-only
        # difference cannot change effective lyrics; update only the
        # scan state instead of replacing the track row.
        if _no_sidecars_present(previous_state) and (
            not sidecar_state.txt_present and not sidecar_state.lrc_present
        ):
            self.pending_scan_states[path] = dataclasses.replace(
                previous_state,
                sidecar_signature=sidecar_state.signature,
                sidecar_txt_present=False,
                sidecar_lrc_present=False,
                last_scan_at=time.time(),
            )
            self._mark_unchanged(path)
            return True

        file_signature = sidecar_state.file_signature
        if file_signature is None:
            file_signature = self._file_signature(path, metadata, timing="signature_lookup_s")
        result = _scan_sidecar_only_for_path(
            path,
            replace_existing=True,
            metadata=metadata,
            previous_state=previous_state,
            sidecar_state=sidecar_state,
            legacy_signature=file_signature,
            lyrics_lookup_subdir=self.scanner.lyrics_lookup_subdir,
            timings=self.timings,
            **self.lookup_options,
        )
        if result.track is None:
            return False
        self.scanned += 1
        self._store_result(result)
        return True

    def _adopt_unchanged_track(self, path: str, existing) -> bool:
        """Record scan state for an unchanged track stored before states existed."""
        existing_signature, metadata, has_content = existing
        if existing_signature != self._file_signature(path, metadata, timing="signature_check_s"):
            return False
        sidecar_state = self._sidecar_state(path, metadata)
        track_id = self.existing_track_ids.get(path)
        if track_id is not None:
            embedded_present = False if _scan_mode_allows_embedded(self.mode) and not has_content else None
            use_sidecar = _scan_mode_allows_sidecar(self.mode)
            audio_mtime_ns, audio_size = self.audio_signatures.get(path, (None, None))
            self.pending_scan_states[path] = TrackScanState(
                track_id=track_id,
                audio_mtime_ns=audio_mtime_ns,
                audio_size=audio_size,
                sidecar_signature=sidecar_state.signature,
                embedded_txt_present=embedded_present,
                embedded_lrc_present=embedded_present,
                sidecar_txt_present=sidecar_state.txt_present if use_sidecar else None,
                sidecar_lrc_present=sidecar_state.lrc_present if use_sidecar else None,
                signature_version=TRACK_SCAN_STATE_SIGNATURE_VERSION,
                last_scan_at=time.time(),
            )
        self._mark_unchanged(path)
        return True

    def _sidecar_state(self, path: str, metadata):
        return get_sidecar_scan_state(
            path,
            self.scanner.lyrics_lookup_subdir,
            metadata=metadata,
            audio_signature=self.signatures.get(path),
            timing_hook=self.timings.record,
            **self.lookup_options,
        )

    def _file_signature(self, path: str, metadata, *, timing: str):
        started = time.perf_counter()
        signature = get_audio_file_signature(
            path,
            self.scanner.lyrics_lookup_subdir,
            metadata=metadata,
            audio_signature=self.signatures.get(path),
            timing_hook=self.timings.record,
            count_hook=self.timings.record,
            **self.lookup_options,
        )
        self.timings.record(timing, time.perf_counter() - started)
        return signature

    def _mark_unchanged(self, path: str) -> None:
        self.scanned += 1
        self.unchanged += 1
        self._emit_progress(path)

    def _store_result(self, result: _ScanTaskResult) -> None:
        track = result.track
        # Keep the known track when its file is locked or half-written;
        # its scan state is unchanged, so the next scan retries it.
        if track is not None:
            if result.replace_existing:
                self.pending_replacements.append(result.path)
            if result.scan_state is not None:
                self.pending_scan_states[result.path] = result.scan_state
            self.batch.append(self._reattach_orphan_lyrics(result.path, track))
            self.updated += 1
        if len(self.batch) >= LIBRARY_SCAN_BATCH_SIZE:
            self._flush_batch(result.path)
        else:
            self._emit_progress(result.path)

    def _reattach_orphan_lyrics(self, path: str, track):
        if not self.orphan_index or track.txt_lyrics or track.lrc_lyrics:
            return track
        key = (prepare_input(track.title), prepare_input(track.artist), round(track.duration))
        orphan = self.orphan_index.pop(key, None)
        if orphan is None:
            return track
        self.reattached += 1
        logger.info("Reattached orphan lyrics to: %s", path)
        return dataclasses.replace(
            track,
            txt_lyrics=orphan[0],
            lrc_lyrics=orphan[1],
            instrumental=orphan[2],
            txt_lyrics_source=orphan[3],
            lrc_lyrics_source=orphan[4],
        )

    def _flush_batch(self, current_path: str) -> None:
        if not self.batch and not self.pending_replacements and not self.pending_scan_states:
            return
        started = time.perf_counter()
        with self.db:
            replaced = set(self.pending_replacements)
            self.batch_inserter.replace_tracks([track for track in self.batch if track.file_path in replaced])
            self.batch_inserter.add_tracks([track for track in self.batch if track.file_path not in replaced])
            track_ids = get_track_ids_by_paths(self.db, [track.file_path for track in self.batch])
            states = [
                dataclasses.replace(state, track_id=track_ids.get(path, state.track_id))
                for path, state in self.pending_scan_states.items()
                if track_ids.get(path, state.track_id)
            ]
            upsert_track_scan_states(self.db, states, commit=False)
        self.timings.record("db_flush_s", time.perf_counter() - started)
        self.batch.clear()
        self.pending_replacements.clear()
        self.pending_scan_states.clear()
        self._emit_progress(current_path, force=True)

    def _remove_tracks(self, removed_paths: list[str]) -> None:
        started = time.perf_counter()
        if removed_paths:
            delete_tracks_by_paths(self.db, removed_paths)
        prune_library(self.db)
        self.timings.record("db_flush_s", time.perf_counter() - started)

    def _emit_progress(self, current_path: str, *, force: bool = False) -> None:
        now = time.perf_counter()
        if not force:
            if now - self.last_progress_emit < LIBRARY_SCAN_PROGRESS_INTERVAL_S:
                return
            self.last_progress_emit = now
        self.scanner.progress_signal.emit(self.scanned, self.total, current_path, now - self.started_at)

    def _log_summary(self, removed: int) -> None:
        self.timings.merge()
        self._emit_progress("", force=True)
        total_elapsed = time.perf_counter() - self.started_at
        logger.info(
            "Library scan summary: %d discovered, %d scanned, %d unchanged, %d updated, %d removed, %d worker failures",
            self.total,
            self.scanned,
            self.unchanged,
            self.updated,
            removed,
            self.worker_failures,
        )
        self.timings.log_summary(scanned=self.scanned, total_elapsed=total_elapsed)
        if not _scan_mode_allows_sidecar(self.mode) and (
            self.timings.sidecar_lookup_s > 0 or self.timings.signature_sidecar_stat_s > 0
        ):
            logger.warning(
                "Library scan recorded sidecar timing while scan mode=%s; this suggests a caller/config mismatch.",
                self.mode,
            )


class LibraryScanner(QThread):
    progress_signal = Signal(int, int, str, float)     # scanned, total, current path, elapsed seconds
    finished_signal = Signal(bool, str)    # ok, message

    def __init__(
        self,
        db_path: str,
        directories: list[str],
        *,
        excluded_paths: str = "",
        excluded_patterns: str = "",
        lyrics_lookup_subdir: str = "",
        lyrics_file_pattern: str = "",
        scan_lyrics_source_mode: str = "both",
        scan_worker_count: int = LIBRARY_SCAN_MAX_WORKERS,
    ):
        super().__init__()
        self.db_path = db_path
        self.directories = directories
        self.excluded_paths = excluded_paths
        self.excluded_patterns = excluded_patterns
        self.lyrics_lookup_subdir = lyrics_lookup_subdir
        self.lyrics_file_pattern = lyrics_file_pattern
        self.scan_lyrics_source_mode = scan_lyrics_source_mode
        self.scan_worker_count = max(1, int(scan_worker_count or LIBRARY_SCAN_MAX_WORKERS))

    def run(self):
        db = None
        try:
            # IMPORTANT: open db connection inside this thread
            db = sqlite3.connect(self.db_path)
            db.row_factory = sqlite3.Row
            config_row = db.execute(
                "SELECT scan_lyrics_source_mode FROM config_data LIMIT 1"
            ).fetchone()
            if config_row is not None:
                self.scan_lyrics_source_mode = str(
                    config_row["scan_lyrics_source_mode"] or self.scan_lyrics_source_mode or "both"
                )
            logger.debug("Library scan lyrics source mode: %s", self.scan_lyrics_source_mode)
            message = _LibraryScan(self, db).run()
            self.finished_signal.emit(True, message)
        except _ScanCancelled:
            self.finished_signal.emit(False, "Library scan cancelled.")
        except ScanRootUnavailableError as exc:
            logger.error("Library scan aborted before reconciliation: %s", exc)
            self.finished_signal.emit(False, f"Scan failed: {exc}")
        except Exception as e:
            logger.exception("Library scan failed")
            self.finished_signal.emit(False, f"Scan failed: {e}")
        finally:
            if db is not None:
                db.close()
