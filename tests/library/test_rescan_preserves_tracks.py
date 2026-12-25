import locale
import os
import sqlite3
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from mutagen.id3 import TALB, TIT2
from mutagen.wave import WAVE

from core.text_files import read_lyrics_text
from db.database import initialize_database
from db.query_modules.entity_queries import (
    get_album_artist_letter_counts,
    get_album_artist_rows,
    get_album_rows_by_album_artist,
)
from db.query_modules.track_queries import (
    get_track_by_id,
    refresh_track_from_file,
    update_track_dirty_lyrics,
    update_track_synced_lyrics,
)
from ui.workers.library_scanner import LibraryScanner


class RescanPreservesTracksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.music = Path(tmp.name) / "Music"
        self.music.mkdir()
        self.audio = self.music / "song.wav"
        with wave.open(str(self.audio), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(8000)
            handle.writeframes(b"\0\0" * 8000)
        self.db = initialize_database(tmp.name)
        self.addCleanup(self.db.close)
        self.db_path = str(Path(tmp.name) / "pylrcget.db.sqlite3")
        self.scan()
        self.track_id = self.row()["id"]

    def scan(self):
        results = []
        scanner = LibraryScanner(self.db_path, [str(self.music)], scan_worker_count=1)
        scanner.finished_signal.connect(lambda ok, message: results.append((ok, message)))
        scanner.run()
        self.assertTrue(results and results[0][0], results)

    def row(self) -> sqlite3.Row:
        return self.db.execute("SELECT * FROM tracks").fetchone()

    def touch_audio(self):
        stat = self.audio.stat()
        os.utime(self.audio, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))

    def test_changed_audio_keeps_id_draft_and_database_only_lyrics(self):
        update_track_synced_lyrics(self.db, self.track_id, "[00:01.00]Saved", "Saved")
        update_track_dirty_lyrics(self.db, self.track_id, "[00:01.00]Draft", "Draft")
        self.touch_audio()
        self.scan()
        row = self.row()
        self.assertEqual(row["id"], self.track_id)
        self.assertEqual(row["lrc_lyrics"], "[00:01.00]Saved")
        self.assertEqual(row["dirty_lrc_lyrics"], "[00:01.00]Draft")
        self.assertEqual(row["dirty_lyrics_present"], 1)

    def test_new_sidecar_updates_saved_lyrics_but_keeps_the_draft(self):
        update_track_dirty_lyrics(self.db, self.track_id, "[00:01.00]Draft", "Draft")
        self.audio.with_suffix(".lrc").write_text("[00:02.00]Sidecar\n", encoding="utf-8")
        self.scan()
        row = self.row()
        self.assertEqual(row["id"], self.track_id)
        self.assertEqual(row["lrc_lyrics"], "[00:02.00]Sidecar")
        self.assertEqual(row["dirty_lrc_lyrics"], "[00:01.00]Draft")

    def test_unreadable_audio_keeps_the_track_and_is_retried(self):
        update_track_synced_lyrics(self.db, self.track_id, "[00:01.00]Saved", "Saved")
        self.touch_audio()
        with patch("ui.workers.library_scanner.read_audio_metadata_for_scan", side_effect=OSError("locked")):
            self.scan()
        self.assertEqual(self.row()["lrc_lyrics"], "[00:01.00]Saved")
        with patch(
            "ui.workers.library_scanner.read_audio_metadata_for_scan", side_effect=OSError("locked")
        ) as read:
            self.scan()
        read.assert_called()

    def test_album_artist_search_works_with_rows(self):
        self.db.execute("UPDATE albums SET album_artist_name = 'Cobalt Harbour'")
        self.db.commit()
        self.assertEqual(len(get_album_artist_rows(self.db, "cobalt")), 1)
        self.assertTrue(get_album_artist_letter_counts(self.db, "cobalt"))
        get_album_rows_by_album_artist(self.db, 1, "cobalt")

    def test_refresh_reads_native_id3_title_and_album(self):
        audio = WAVE(self.audio)
        audio.add_tags()
        audio.tags.add(TIT2(encoding=3, text="Real Title"))
        audio.tags.add(TALB(encoding=3, text="Real Album"))
        audio.save()
        track = refresh_track_from_file(self.db, self.track_id)
        self.assertEqual((track.title, track.album_name), ("Real Title", "Real Album"))

    def test_missing_track_raises_key_error(self):
        with self.assertRaises(KeyError):
            get_track_by_id(self.db, 9999)

    def test_lyrics_files_in_common_windows_encodings(self):
        path = self.music / "text.lrc"
        for encoding in ("utf-8", "utf-8-sig", "utf-16"):
            path.write_bytes("[00:01.00]Căutare\r\n".encode(encoding))
            self.assertEqual(read_lyrics_text(path), "[00:01.00]Căutare\n", encoding)
        path.write_bytes("Căutare".encode("cp1250"))
        with patch.object(locale, "getencoding", return_value="cp1250"):
            self.assertEqual(read_lyrics_text(path), "Căutare")
