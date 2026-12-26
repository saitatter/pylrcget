"""Thread-safe timing totals for a library scan."""

import logging
import threading

# Benchmarks and log filters follow the whole scan under one logger name.
logger = logging.getLogger("ui.workers.library_scanner")


class ScanTimingStats:
    def __init__(self) -> None:
        self.path_discovery_s = 0.0
        self.audio_fast_path_s = 0.0
        self.signature_check_s = 0.0
        self.signature_lookup_s = 0.0
        self.signature_audio_stat_s = 0.0
        self.signature_sidecar_stat_s = 0.0
        self.metadata_read_s = 0.0
        self.embedded_lyrics_read_s = 0.0
        self.sidecar_lookup_s = 0.0
        self.db_flush_s = 0.0
        self.path_discovery_count = 0
        self.audio_fast_path_count = 0
        self.audio_fast_path_hit_count = 0
        self.signature_check_count = 0
        self.signature_sidecar_candidate_count = 0
        self.metadata_read_count = 0
        self.embedded_lyrics_read_count = 0
        self.sidecar_lookup_count = 0
        self.db_flush_count = 0
        self._local = threading.local()
        self._buckets: list[dict[str, dict[str, float]]] = []
        self._buckets_lock = threading.Lock()

    def _bucket(self) -> dict[str, dict[str, float]]:
        bucket = getattr(self._local, "bucket", None)
        if bucket is None:
            bucket = {"timings": {}, "counts": {}}
            with self._buckets_lock:
                self._buckets.append(bucket)
            self._local.bucket = bucket
        return bucket

    def record(self, field_name: str, elapsed_s: float) -> None:
        if elapsed_s <= 0:
            return
        bucket = self._bucket()
        if field_name.endswith("_count"):
            counts = bucket["counts"]
            counts[field_name] = counts.get(field_name, 0.0) + int(elapsed_s)
            return
        timings = bucket["timings"]
        timings[field_name] = timings.get(field_name, 0.0) + elapsed_s

    def merge(self) -> None:
        with self._buckets_lock:
            buckets = list(self._buckets)
        for bucket in buckets:
            for field_name, elapsed_s in bucket["timings"].items():
                setattr(self, field_name, getattr(self, field_name) + elapsed_s)
            for field_name, count in bucket["counts"].items():
                setattr(self, field_name, getattr(self, field_name) + int(count))

    def log_summary(self, *, scanned: int, total_elapsed: float) -> None:
        cumulative_worker_s = (
            self.path_discovery_s
            + self.audio_fast_path_s
            + self.signature_check_s
            + self.signature_lookup_s
            + self.signature_audio_stat_s
            + self.signature_sidecar_stat_s
            + self.metadata_read_s
            + self.embedded_lyrics_read_s
            + self.sidecar_lookup_s
            + self.db_flush_s
        )
        logger.info(
            "Library scan timing totals are cumulative worker time across workers; wall time is %.3fs.",
            total_elapsed,
        )
        logger.info(
            "Library scan cumulative worker time: %.3fs (%.2fx wall time)",
            cumulative_worker_s,
            (cumulative_worker_s / total_elapsed) if total_elapsed > 0 else 0.0,
        )
        if total_elapsed > 0:
            logger.info(
                "Library scan average throughput: %.2f tracks/sec (%d tracks in %.2fs wall time)",
                scanned / total_elapsed,
                scanned,
                total_elapsed,
            )
        logger.debug("Library scan path discovery cumulative worker time: %.3fs", self.path_discovery_s)
        logger.debug(
            "Library scan audio-only fast path cumulative worker time: %.3fs (%d attempts, %d hits)",
            self.audio_fast_path_s,
            self.audio_fast_path_count,
            self.audio_fast_path_hit_count,
        )
        logger.debug(
            "Library scan signature check cumulative worker time: %.3fs (%d checks)",
            self.signature_check_s,
            self.signature_check_count,
        )
        logger.debug(
            "Library scan signature audio stat cumulative worker time: %.3fs",
            self.signature_audio_stat_s,
        )
        logger.debug(
            "Library scan signature sidecar stat cumulative worker time: %.3fs (%d candidates)",
            self.signature_sidecar_stat_s,
            self.signature_sidecar_candidate_count,
        )
        logger.debug(
            "Library scan metadata read cumulative worker time: %.3fs (%d reads)",
            self.metadata_read_s,
            self.metadata_read_count,
        )
        logger.debug(
            "Library scan embedded lyrics read cumulative worker time: %.3fs (%d reads)",
            self.embedded_lyrics_read_s,
            self.embedded_lyrics_read_count,
        )
        logger.debug(
            "Library scan signature lookup cumulative worker time: %.3fs",
            self.signature_lookup_s,
        )
        logger.debug(
            "Library scan sidecar lookup cumulative worker time: %.3fs (%d lookups)",
            self.sidecar_lookup_s,
            self.sidecar_lookup_count,
        )
        logger.debug(
            "Library scan DB flush cumulative worker time: %.3fs (%d flushes)",
            self.db_flush_s,
            self.db_flush_count,
        )
