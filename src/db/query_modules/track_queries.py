from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import replace

from core.models import FsTrack
from core.utils import prepare_input
from db.models import Track
from db.query_modules.common import escape_like
from db.query_modules.config_queries import get_config
from db.query_modules.entity_queries import (
    add_album,
    add_artist,
    find_album,
    find_artist,
)
from library import scan_library
from lyrics.provenance import normalize_lyrics_source


def get_track_by_id(db: sqlite3.Connection, track_id: int) -> Track:
    row = db.execute(
        """
        SELECT
            tracks.id,
            file_path,
            file_name,
            title,
            artists.name AS artist_name,
            tracks.artist_id,
            albums.name AS album_name,
            albums.album_artist_name,
            album_id,
            duration,
            track_number,
            albums.image_path,
            txt_lyrics,
            lrc_lyrics,
            dirty_txt_lyrics,
            dirty_lrc_lyrics,
            dirty_lyrics_present,
            instrumental,
            isrc,
            txt_lyrics_source,
            lrc_lyrics_source
        FROM tracks
        JOIN albums ON tracks.album_id = albums.id
        JOIN artists ON tracks.artist_id = artists.id
        WHERE tracks.id = ?
        LIMIT 1
        """,
        (int(track_id),),
    ).fetchone()
    if row is None:
        raise KeyError(f"Track not found: {track_id}")
    return Track.from_row(row)


def get_tracks_for_bulk_download(
    db: sqlite3.Connection,
    track_ids: list[int],
    *,
    chunk_size: int = 500,
) -> dict[int, Track]:
    """Load all metadata needed by a bulk download in bounded SQL batches."""
    unique_ids = list(dict.fromkeys(int(track_id) for track_id in track_ids))
    if not unique_ids:
        return {}
    result: dict[int, Track] = {}
    for start in range(0, len(unique_ids), max(1, int(chunk_size))):
        chunk = unique_ids[start : start + max(1, int(chunk_size))]
        placeholders = ",".join("?" for _ in chunk)
        rows = db.execute(
            f"""
            SELECT
                tracks.id,
                file_path,
                file_name,
                title,
                artists.name AS artist_name,
                tracks.artist_id,
                albums.name AS album_name,
                albums.album_artist_name,
                album_id,
                duration,
                track_number,
                albums.image_path,
                txt_lyrics,
                lrc_lyrics,
                dirty_txt_lyrics,
                dirty_lrc_lyrics,
                dirty_lyrics_present,
                instrumental,
                isrc,
                txt_lyrics_source,
                lrc_lyrics_source
            FROM tracks
            JOIN albums ON tracks.album_id = albums.id
            JOIN artists ON tracks.artist_id = artists.id
            WHERE tracks.id IN ({placeholders})
            """,
            chunk,
        ).fetchall()
        result.update({int(row["id"]): Track.from_row(row) for row in rows})
    return result


def get_album_lyrics_samples(
    db: sqlite3.Connection,
    album_ids: list[int],
    *,
    per_album_limit: int = 4,
    chunk_size: int = 500,
) -> dict[int, list[tuple[int, str]]]:
    """Read a bounded set of existing lyrics for language hints per album."""
    unique_ids = list(dict.fromkeys(int(album_id) for album_id in album_ids if album_id is not None))
    if not unique_ids:
        return {}

    result: dict[int, list[tuple[int, str]]] = {}
    batch_size = max(1, int(chunk_size))
    sample_limit = max(1, int(per_album_limit))
    for start in range(0, len(unique_ids), batch_size):
        chunk = unique_ids[start : start + batch_size]
        placeholders = ",".join("?" for _ in chunk)
        rows = db.execute(
            f"""
            WITH ranked_lyrics AS (
                SELECT
                    album_id,
                    id AS track_id,
                    CASE
                        WHEN NULLIF(TRIM(txt_lyrics), '') IS NOT NULL
                            AND COALESCE(LOWER(TRIM(txt_lyrics_source)), '') NOT IN
                                ('ai', 'external', 'lrclib', 'musixmatch', 'tidal', 'unknown')
                            AND (
                                NULLIF(TRIM(lrc_lyrics), '') IS NULL
                                OR COALESCE(LOWER(TRIM(lrc_lyrics_source)), '') IN
                                    ('ai', 'external', 'lrclib', 'musixmatch', 'tidal', 'unknown')
                                OR LENGTH(TRIM(txt_lyrics)) >= LENGTH(TRIM(lrc_lyrics))
                            )
                        THEN SUBSTR(TRIM(txt_lyrics), 1, 5000)
                        WHEN NULLIF(TRIM(lrc_lyrics), '') IS NOT NULL
                            AND COALESCE(LOWER(TRIM(lrc_lyrics_source)), '') NOT IN
                                ('ai', 'external', 'lrclib', 'musixmatch', 'tidal', 'unknown')
                        THEN SUBSTR(TRIM(lrc_lyrics), 1, 5000)
                        ELSE NULL
                    END AS lyrics,
                    ROW_NUMBER() OVER (PARTITION BY album_id ORDER BY id) AS sample_number
                FROM tracks
                WHERE album_id IN ({placeholders})
                    AND COALESCE(instrumental, 0) = 0
                    AND (
                        (
                            NULLIF(TRIM(txt_lyrics), '') IS NOT NULL
                            AND COALESCE(LOWER(TRIM(txt_lyrics_source)), '') NOT IN
                                ('ai', 'external', 'lrclib', 'musixmatch', 'tidal', 'unknown')
                        )
                        OR (
                            NULLIF(TRIM(lrc_lyrics), '') IS NOT NULL
                            AND COALESCE(LOWER(TRIM(lrc_lyrics_source)), '') NOT IN
                                ('ai', 'external', 'lrclib', 'musixmatch', 'tidal', 'unknown')
                        )
                    )
            )
            SELECT album_id, track_id, lyrics
            FROM ranked_lyrics
            WHERE sample_number <= ?
            ORDER BY album_id, track_id
            """,
            (*chunk, sample_limit),
        ).fetchall()
        for row in rows:
            result.setdefault(int(row["album_id"]), []).append(
                (int(row["track_id"]), str(row["lyrics"] or ""))
            )
    return result


def add_track(db: sqlite3.Connection, track: FsTrack, *, commit: bool = True) -> None:
    try:
        artist_id = find_artist(db, track.artist)
    except ValueError:
        artist_id = add_artist(db, track.artist, commit=False)

    try:
        album_id = find_album(db, track.album, track.album_artist)
    except ValueError:
        album_id = add_album(db, track.album, track.album_artist, commit=False)

    is_instrumental = track.instrumental or bool(
        track.lrc_lyrics and re.search(r"\[au:\s*instrumental\]", track.lrc_lyrics)
    )

    db.execute(
        """
        INSERT INTO tracks (
            file_path, file_name, title, title_lower,
            album_id, artist_id, duration, track_number,
            txt_lyrics, lrc_lyrics, instrumental, modified_time, file_size, isrc,
            txt_lyrics_source, lrc_lyrics_source
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            track.file_path,
            track.file_name,
            track.title,
            prepare_input(track.title),
            album_id,
            artist_id,
            track.duration,
            track.track_number,
            track.txt_lyrics,
            track.lrc_lyrics,
            is_instrumental,
            track.modified_time,
            track.file_size,
            track.isrc,
            normalize_lyrics_source(track.txt_lyrics_source),
            normalize_lyrics_source(track.lrc_lyrics_source),
        ),
    )
    if commit:
        db.commit()


# Lyrics from these sources live in files (or may have), so files decide.
_FILE_LYRICS_SOURCES = {None, "embedded", "sidecar", "unknown"}


class TrackBatchInserter:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.artist_cache: dict[str, int] = {
            row[1]: row[0]
            for row in db.execute("SELECT id, name_lower FROM artists").fetchall()
        }
        self.album_cache: dict[tuple[str, str], int] = {
            (row[1], row[2]): row[0]
            for row in db.execute("SELECT id, name_lower, album_artist_name_lower FROM albums").fetchall()
        }

    def _track_values(self, track: FsTrack) -> tuple[object, ...]:
        artist_key = prepare_input(track.artist)
        artist_id = self.artist_cache.get(artist_key)
        if artist_id is None:
            artist_id = add_artist(self.db, track.artist, commit=False)
            self.artist_cache[artist_key] = artist_id

        album_key = (prepare_input(track.album), prepare_input(track.album_artist))
        album_id = self.album_cache.get(album_key)
        if album_id is None:
            album_id = add_album(self.db, track.album, track.album_artist, commit=False)
            self.album_cache[album_key] = album_id

        is_instrumental = track.instrumental or bool(
            track.lrc_lyrics and re.search(r"\[au:\s*instrumental\]", track.lrc_lyrics)
        )
        return (
            track.file_path,
            track.file_name,
            track.title,
            prepare_input(track.title),
            album_id,
            artist_id,
            track.duration,
            track.track_number,
            track.txt_lyrics,
            track.lrc_lyrics,
            is_instrumental,
            track.modified_time,
            track.file_size,
            track.isrc,
            normalize_lyrics_source(track.txt_lyrics_source),
            normalize_lyrics_source(track.lrc_lyrics_source),
        )

    def add_tracks(self, tracks: list[FsTrack]) -> None:
        rows = [self._track_values(track) for track in tracks]
        self.db.executemany(
            """
            INSERT OR IGNORE INTO tracks (
                file_path, file_name, title, title_lower,
                album_id, artist_id, duration, track_number,
                txt_lyrics, lrc_lyrics, instrumental, modified_time, file_size, isrc,
                txt_lyrics_source, lrc_lyrics_source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def replace_tracks(self, tracks: list[FsTrack]) -> None:
        """Update rescanned files in place, keeping track ids and unsaved drafts.

        Lyrics found in files win. When a file has none, lyrics that came from
        somewhere else (typed, downloaded, marked instrumental) are kept.
        """
        existing: dict[str, sqlite3.Row] = {}
        paths = [track.file_path for track in tracks]
        for start in range(0, len(paths), 500):
            chunk = paths[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            for row in self.db.execute(
                f"""
                SELECT file_path, txt_lyrics, lrc_lyrics, instrumental,
                       txt_lyrics_source, lrc_lyrics_source
                FROM tracks WHERE file_path IN ({placeholders})
                """,
                chunk,
            ):
                existing[row[0]] = row

        rows: list[tuple[object, ...]] = []
        for track in tracks:
            previous = existing.get(track.file_path)
            if previous is not None and not track.txt_lyrics and not track.lrc_lyrics:
                _path, txt, lrc, instrumental, txt_source, lrc_source = previous
                keep_txt = bool(txt) and txt_source not in _FILE_LYRICS_SOURCES
                keep_lrc = bool(lrc) and lrc_source not in _FILE_LYRICS_SOURCES
                track = replace(
                    track,
                    txt_lyrics=txt if keep_txt else None,
                    lrc_lyrics=lrc if keep_lrc else None,
                    instrumental=bool(instrumental) and (keep_lrc or not lrc),
                    txt_lyrics_source=txt_source if keep_txt else None,
                    lrc_lyrics_source=lrc_source if keep_lrc else None,
                )
            rows.append(self._track_values(track))
        self.db.executemany(
            """
            UPDATE tracks
            SET file_name = ?, title = ?, title_lower = ?,
                album_id = ?, artist_id = ?, duration = ?, track_number = ?,
                txt_lyrics = ?, lrc_lyrics = ?, instrumental = ?,
                modified_time = ?, file_size = ?, isrc = ?,
                txt_lyrics_source = ?, lrc_lyrics_source = ?
            WHERE file_path = ?
            """,
            [(*row[1:], row[0]) for row in rows],
        )


def get_existing_file_paths(db: sqlite3.Connection, paths: list[str]) -> set[str]:
    result: set[str] = set()
    chunk_size = 500
    for i in range(0, len(paths), chunk_size):
        chunk = paths[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        rows = db.execute(
            f"SELECT file_path FROM tracks WHERE file_path IN ({placeholders})",
            chunk,
        ).fetchall()
        result.update(row["file_path"] for row in rows)
    return result


def add_tracks(db: sqlite3.Connection, tracks: list[FsTrack], *, commit: bool = True) -> None:
    if not tracks:
        return

    if commit:
        with db:
            TrackBatchInserter(db).add_tracks(tracks)
    else:
        TrackBatchInserter(db).add_tracks(tracks)


def get_tracks(db: sqlite3.Connection) -> list[Track]:
    cursor = db.execute(
        """
        SELECT
            tracks.id, file_path, file_name, title,
            artists.name AS artist_name, tracks.artist_id,
            albums.name AS album_name, albums.album_artist_name,
            album_id, duration, track_number, modified_time, file_size,
            albums.image_path, txt_lyrics, lrc_lyrics, dirty_txt_lyrics, dirty_lrc_lyrics,
            dirty_lyrics_present, instrumental, isrc, txt_lyrics_source, lrc_lyrics_source
        FROM tracks
        JOIN albums ON tracks.album_id = albums.id
        JOIN artists ON tracks.artist_id = artists.id
        ORDER BY title_lower ASC
        """
    )
    return [Track.from_row(row) for row in cursor.fetchall()]


def get_track_rows(
    db: sqlite3.Connection,
    search_query: str,
    synced_lyrics_tracks: bool,
    plain_lyrics_tracks: bool,
    instrumental_tracks: bool,
    no_lyrics_tracks: bool,
    unsaved_draft_only: bool = False,
    limit: int | None = None,
    offset: int = 0,
    artist_id: int | None = None,
    album_id: int | None = None,
    artist_ids: list[int] | None = None,
    album_ids: list[int] | None = None,
    sort_column: int = 0,
    sort_order: str = "asc",
) -> list[sqlite3.Row]:
    conditions: list[str] = []
    params: list[object] = []

    q = prepare_input(search_query or "")
    if q:
        conditions.append(
            "(tracks.title_lower LIKE ? ESCAPE '\\' OR artists.name_lower LIKE ? ESCAPE '\\' OR albums.name_lower LIKE ? ESCAPE '\\' OR albums.album_artist_name_lower LIKE ? ESCAPE '\\')"
        )
        like = f"%{escape_like(q)}%"
        params.extend([like, like, like, like])

    if unsaved_draft_only:
        conditions.append("tracks.dirty_lyrics_present = 1")
    else:
        if not synced_lyrics_tracks:
            conditions.append("(tracks.lrc_lyrics IS NULL OR tracks.lrc_lyrics = '[au: instrumental]')")
        if not plain_lyrics_tracks:
            conditions.append("(tracks.txt_lyrics IS NULL OR tracks.lrc_lyrics IS NOT NULL)")
        if not instrumental_tracks:
            conditions.append("tracks.instrumental = 0")
        if not no_lyrics_tracks:
            conditions.append("(tracks.txt_lyrics IS NOT NULL OR tracks.lrc_lyrics IS NOT NULL OR tracks.instrumental = 1)")

    if artist_ids:
        placeholders = ", ".join("?" for _ in artist_ids)
        conditions.append(f"tracks.artist_id IN ({placeholders})")
        params.extend(int(v) for v in artist_ids)
    elif artist_id is not None:
        conditions.append("tracks.artist_id = ?")
        params.append(int(artist_id))

    if album_ids:
        placeholders = ", ".join("?" for _ in album_ids)
        conditions.append(f"tracks.album_id IN ({placeholders})")
        params.extend(int(v) for v in album_ids)
    elif album_id is not None:
        conditions.append("tracks.album_id = ?")
        params.append(int(album_id))

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    order = "DESC" if str(sort_order).lower() == "desc" else "ASC"
    order_map = {
        0: (
            f"tracks.track_number IS NULL ASC, tracks.track_number {order}, "
            f"tracks.title_lower {order}, tracks.id {order}"
        ),
        1: f"artists.name_lower {order}, tracks.title_lower {order}, tracks.id {order}",
        2: f"tracks.duration IS NULL ASC, tracks.duration {order}, tracks.id {order}",
        3: (
            "CASE "
            "WHEN tracks.lrc_lyrics IS NOT NULL AND tracks.lrc_lyrics != '[au: instrumental]' THEN 0 "
            "WHEN tracks.txt_lyrics IS NOT NULL THEN 1 "
            "WHEN tracks.instrumental = 1 THEN 2 "
            "ELSE 3 END "
            f"{order}, tracks.title_lower {order}, tracks.id {order}"
        ),
        4: f"tracks.title_lower {order}, tracks.id {order}",
    }
    col = int(sort_column) if int(sort_column) in order_map else 0
    order_clause = order_map[col]
    limit_clause = f"LIMIT {int(limit)} OFFSET {max(0, int(offset))}" if limit else ""

    query = f"""
        SELECT
            tracks.id,
            tracks.title,
            tracks.artist_id,
            tracks.album_id,
            artists.name AS artist_name,
            albums.name AS album_name,
            tracks.track_number,
            tracks.duration,
            tracks.txt_lyrics,
            tracks.lrc_lyrics,
            tracks.dirty_txt_lyrics,
            tracks.dirty_lrc_lyrics,
            tracks.dirty_lyrics_present,
            tracks.instrumental
        FROM tracks
        JOIN artists ON tracks.artist_id = artists.id
        JOIN albums ON tracks.album_id = albums.id
        {where_clause}
        ORDER BY {order_clause}
        {limit_clause}
    """
    return db.execute(query, params).fetchall()


def get_track_list_rows(
    db: sqlite3.Connection,
    search_query: str,
    synced_lyrics_tracks: bool,
    plain_lyrics_tracks: bool,
    instrumental_tracks: bool,
    no_lyrics_tracks: bool,
    unsaved_draft_only: bool = False,
    limit: int | None = None,
    offset: int = 0,
    artist_id: int | None = None,
    album_id: int | None = None,
    artist_ids: list[int] | None = None,
    album_ids: list[int] | None = None,
    sort_column: int = 0,
    sort_order: str = "asc",
    letter_prefix: str | None = None,
) -> list[sqlite3.Row]:
    conditions: list[str] = []
    params: list[object] = []

    q = prepare_input(search_query or "")
    if q:
        conditions.append(
            "(tracks.title_lower LIKE ? ESCAPE '\\' OR artists.name_lower LIKE ? ESCAPE '\\' OR albums.name_lower LIKE ? ESCAPE '\\' OR albums.album_artist_name_lower LIKE ? ESCAPE '\\')"
        )
        like = f"%{escape_like(q)}%"
        params.extend([like, like, like, like])

    if letter_prefix is not None:
        if letter_prefix == "#":
            conditions.append("UPPER(SUBSTR(tracks.title, 1, 1)) NOT GLOB '[A-Z]'")
        else:
            conditions.append("UPPER(SUBSTR(tracks.title, 1, 1)) = ?")
            params.append(letter_prefix.upper())

    if unsaved_draft_only:
        conditions.append("tracks.dirty_lyrics_present = 1")
    else:
        if not synced_lyrics_tracks:
            conditions.append("(tracks.lrc_lyrics IS NULL OR tracks.lrc_lyrics = '[au: instrumental]')")
        if not plain_lyrics_tracks:
            conditions.append("(tracks.txt_lyrics IS NULL OR tracks.lrc_lyrics IS NOT NULL)")
        if not instrumental_tracks:
            conditions.append("tracks.instrumental = 0")
        if not no_lyrics_tracks:
            conditions.append("(tracks.txt_lyrics IS NOT NULL OR tracks.lrc_lyrics IS NOT NULL OR tracks.instrumental = 1)")

    if artist_ids:
        placeholders = ", ".join("?" for _ in artist_ids)
        conditions.append(f"tracks.artist_id IN ({placeholders})")
        params.extend(int(v) for v in artist_ids)
    elif artist_id is not None:
        conditions.append("tracks.artist_id = ?")
        params.append(int(artist_id))

    if album_ids:
        placeholders = ", ".join("?" for _ in album_ids)
        conditions.append(f"tracks.album_id IN ({placeholders})")
        params.extend(int(v) for v in album_ids)
    elif album_id is not None:
        conditions.append("tracks.album_id = ?")
        params.append(int(album_id))

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    order = "DESC" if str(sort_order).lower() == "desc" else "ASC"
    order_map = {
        0: (
            f"tracks.track_number IS NULL ASC, tracks.track_number {order}, "
            f"tracks.title_lower {order}, tracks.id {order}"
        ),
        1: f"artists.name_lower {order}, tracks.title_lower {order}, tracks.id {order}",
        2: f"tracks.duration IS NULL ASC, tracks.duration {order}, tracks.id {order}",
        3: (
            "CASE "
            "WHEN tracks.lrc_lyrics IS NOT NULL AND tracks.lrc_lyrics != '[au: instrumental]' THEN 0 "
            "WHEN tracks.txt_lyrics IS NOT NULL THEN 1 "
            "WHEN tracks.instrumental = 1 THEN 2 "
            "ELSE 3 END "
            f"{order}, tracks.title_lower {order}, tracks.id {order}"
        ),
        4: f"tracks.title_lower {order}, tracks.id {order}",
    }
    col = int(sort_column) if int(sort_column) in order_map else 0
    order_clause = order_map[col]
    limit_clause = f"LIMIT {int(limit)} OFFSET {max(0, int(offset))}" if limit else ""

    query = f"""
        SELECT
            tracks.id,
            tracks.title,
            tracks.artist_id,
            tracks.album_id,
            artists.name AS artist_name,
            albums.name AS album_name,
            tracks.track_number,
            tracks.duration,
            tracks.instrumental,
            tracks.lrc_lyrics IS NOT NULL AS has_lrc_lyrics,
            tracks.txt_lyrics IS NOT NULL AS has_txt_lyrics,
            tracks.lrc_lyrics = '[au: instrumental]' AS has_instrumental_marker,
            tracks.dirty_txt_lyrics,
            tracks.dirty_lrc_lyrics,
            tracks.dirty_lyrics_present
        FROM tracks
        JOIN artists ON tracks.artist_id = artists.id
        JOIN albums ON tracks.album_id = albums.id
        {where_clause}
        ORDER BY {order_clause}
        {limit_clause}
    """
    return db.execute(query, params).fetchall()


def update_track_synced_lyrics(
    db: sqlite3.Connection,
    track_id: int,
    synced_lyrics: str,
    plain_lyrics: str,
    *,
    source: str | None = "manual",
) -> None:
    synced_lyrics = (synced_lyrics or "").strip() or None
    plain_lyrics = (plain_lyrics or "").strip() or None

    db.execute(
        """
        UPDATE tracks
        SET lrc_lyrics = ?, txt_lyrics = ?,
            lrc_lyrics_source = ?, txt_lyrics_source = ?,
            dirty_lrc_lyrics = NULL, dirty_txt_lyrics = NULL,
            dirty_lyrics_present = 0, instrumental = 0
        WHERE id = ?
        """,
        (synced_lyrics, plain_lyrics, normalize_lyrics_source(source), normalize_lyrics_source(source), int(track_id)),
    )
    db.commit()


def update_track_plain_lyrics(
    db: sqlite3.Connection,
    track_id: int,
    plain_lyrics: str,
    *,
    source: str | None = "manual",
) -> None:
    plain_lyrics = (plain_lyrics or "").strip() or None
    db.execute(
        """
        UPDATE tracks
        SET txt_lyrics = ?, lrc_lyrics = NULL,
            txt_lyrics_source = ?, lrc_lyrics_source = NULL,
            dirty_lrc_lyrics = NULL, dirty_txt_lyrics = NULL,
            dirty_lyrics_present = 0, instrumental = 0
        WHERE id = ?
        """,
        (plain_lyrics, normalize_lyrics_source(source), int(track_id)),
    )
    db.commit()


def update_track_null_lyrics(db: sqlite3.Connection, track_id: int) -> None:
    clear_tracks_lyrics(db, [int(track_id)])


def clear_tracks_lyrics(
    db: sqlite3.Connection,
    track_ids: list[int] | tuple[int, ...],
    *,
    commit: bool = True,
    clear_drafts: bool = True,
    clear_txt: bool = True,
    clear_lrc: bool = True,
) -> int:
    """Clear selected saved lyric types and their matching drafts."""
    unique_ids = list(dict.fromkeys(int(track_id) for track_id in track_ids))
    if not unique_ids:
        return 0
    try:
        assignments: list[str] = []
        if clear_txt:
            assignments.extend(("txt_lyrics = NULL", "txt_lyrics_source = NULL"))
        if clear_lrc:
            assignments.extend(("lrc_lyrics = NULL", "lrc_lyrics_source = NULL", "instrumental = 0"))

        if clear_drafts:
            if clear_txt:
                assignments.append("dirty_txt_lyrics = NULL")
            if clear_lrc:
                assignments.append("dirty_lrc_lyrics = NULL")
            if clear_txt or clear_lrc:
                if clear_txt and clear_lrc:
                    dirty_present = "0"
                elif clear_txt:
                    dirty_present = "CASE WHEN dirty_lrc_lyrics IS NOT NULL THEN 1 ELSE 0 END"
                else:
                    dirty_present = "CASE WHEN dirty_txt_lyrics IS NOT NULL THEN 1 ELSE 0 END"
                assignments.append(f"dirty_lyrics_present = {dirty_present}")
            else:
                assignments.extend(("dirty_lrc_lyrics = NULL", "dirty_txt_lyrics = NULL", "dirty_lyrics_present = 0"))

        if assignments:
            db.executemany(
                f"UPDATE tracks SET {', '.join(assignments)} WHERE id = ?",
                [(track_id,) for track_id in unique_ids],
            )
        if commit:
            db.commit()
        return len(unique_ids)
    except Exception:
        db.rollback()
        raise


def update_track_dirty_lyrics(db: sqlite3.Connection, track_id: int, synced_lyrics: str, plain_lyrics: str) -> None:
    synced_lyrics = (synced_lyrics or "").strip() or None
    plain_lyrics = (plain_lyrics or "").strip() or None
    db.execute(
        """
        UPDATE tracks
        SET dirty_lrc_lyrics = ?,
            dirty_txt_lyrics = ?,
            dirty_lyrics_present = 1
        WHERE id = ?
        """,
        (synced_lyrics, plain_lyrics, int(track_id)),
    )
    db.commit()


def clear_track_dirty_lyrics(db: sqlite3.Connection, track_id: int) -> None:
    db.execute(
        """
        UPDATE tracks
        SET dirty_lrc_lyrics = NULL,
            dirty_txt_lyrics = NULL,
            dirty_lyrics_present = 0
        WHERE id = ?
        """,
        (int(track_id),),
    )
    db.commit()


def update_track_instrumental(
    db: sqlite3.Connection,
    track_id: int,
    *,
    source: str | None = "manual",
) -> None:
    db.execute(
        """
        UPDATE tracks
        SET txt_lyrics = NULL, lrc_lyrics = '[au: instrumental]',
            txt_lyrics_source = NULL, lrc_lyrics_source = ?,
            dirty_lrc_lyrics = NULL, dirty_txt_lyrics = NULL,
            dirty_lyrics_present = 0, instrumental = 1
        WHERE id = ?
        """,
        (normalize_lyrics_source(source), int(track_id)),
    )
    db.commit()


def refresh_track_from_file(db: sqlite3.Connection, track_id: int) -> Track | None:
    row = db.execute(
        """
        SELECT id, file_path, file_name
        FROM tracks
        WHERE id = ?
        LIMIT 1
        """,
        (int(track_id),),
    ).fetchone()
    if row is None:
        raise KeyError(f"Track not found: {track_id}")

    stored_path = str(row["file_path"] or "").strip()
    file_name = str(row["file_name"] or "").strip()
    source_path = os.path.join(stored_path, file_name) if stored_path and os.path.isdir(stored_path) else stored_path
    source_path = os.path.abspath(source_path) if source_path else ""

    if not source_path or not os.path.isfile(source_path):
        db.execute("DELETE FROM tracks WHERE id = ?", (int(track_id),))
        prune_library(db)
        db.commit()
        return None

    config = get_config(db)
    refreshed = scan_library.new_fs_track_from_path(
        source_path,
        lyrics_lookup_subdir=config.lyrics_lookup_subdir,
        lyrics_file_pattern=config.lyrics_file_pattern,
        scan_lyrics_source_mode=getattr(config, "scan_lyrics_source_mode", "both"),
    )
    if refreshed is None:
        raise ValueError(f"Could not refresh track from file: {source_path}")

    try:
        artist_id = find_artist(db, refreshed.artist)
    except ValueError:
        artist_id = add_artist(db, refreshed.artist, commit=False)

    try:
        album_id = find_album(db, refreshed.album, refreshed.album_artist)
    except ValueError:
        album_id = add_album(db, refreshed.album, refreshed.album_artist, commit=False)

    is_instrumental = bool(refreshed.lrc_lyrics and re.search(r"\[au:\s*instrumental\]", refreshed.lrc_lyrics))

    db.execute(
        """
        UPDATE tracks
        SET file_path = ?,
            file_name = ?,
            title = ?,
            title_lower = ?,
            album_id = ?,
            artist_id = ?,
            duration = ?,
            track_number = ?,
            txt_lyrics = ?,
            lrc_lyrics = ?,
            dirty_txt_lyrics = NULL,
            dirty_lrc_lyrics = NULL,
            dirty_lyrics_present = 0,
            instrumental = ?,
            modified_time = ?,
            file_size = ?,
            isrc = ?,
            txt_lyrics_source = ?,
            lrc_lyrics_source = ?
        WHERE id = ?
        """,
        (
            refreshed.file_path,
            refreshed.file_name,
            refreshed.title,
            prepare_input(refreshed.title),
            album_id,
            artist_id,
            refreshed.duration,
            refreshed.track_number,
            refreshed.txt_lyrics,
            refreshed.lrc_lyrics,
            is_instrumental,
            refreshed.modified_time,
            refreshed.file_size,
            refreshed.isrc,
            normalize_lyrics_source(refreshed.txt_lyrics_source),
            normalize_lyrics_source(refreshed.lrc_lyrics_source),
            int(track_id),
        ),
    )
    prune_library(db)
    db.commit()
    return get_track_by_id(db, int(track_id))


def mark_tracks_instrumental(db: sqlite3.Connection, track_ids: list[int]) -> None:
    ids = [int(x) for x in track_ids if x is not None]
    if not ids:
        return

    db.execute("BEGIN")
    try:
        db.executemany(
            """
            UPDATE tracks
            SET txt_lyrics = NULL,
                lrc_lyrics = '[au: instrumental]',
                txt_lyrics_source = NULL,
                lrc_lyrics_source = 'manual',
                dirty_txt_lyrics = NULL,
                dirty_lrc_lyrics = NULL,
                dirty_lyrics_present = 0,
                instrumental = 1
            WHERE id = ?
            """,
            [(track_id,) for track_id in ids],
        )
        db.commit()
    except sqlite3.Error:
        db.rollback()
        raise


def unmark_tracks_instrumental(db: sqlite3.Connection, track_ids: list[int]) -> None:
    ids = [int(x) for x in track_ids if x is not None]
    if not ids:
        return

    db.execute("BEGIN")
    try:
        db.executemany(
            """
            UPDATE tracks
            SET instrumental = 0,
                lrc_lyrics = CASE
                    WHEN lrc_lyrics = '[au: instrumental]' THEN NULL
                    ELSE lrc_lyrics
                END,
                lrc_lyrics_source = CASE
                    WHEN lrc_lyrics = '[au: instrumental]' THEN NULL
                    ELSE lrc_lyrics_source
                END,
                dirty_txt_lyrics = NULL,
                dirty_lrc_lyrics = NULL,
                dirty_lyrics_present = 0
            WHERE id = ?
            """,
            [(track_id,) for track_id in ids],
        )
        db.commit()
    except sqlite3.Error:
        db.rollback()
        raise


def prune_library(db: sqlite3.Connection) -> None:
    db.execute("DELETE FROM albums WHERE NOT EXISTS (SELECT 1 FROM tracks WHERE tracks.album_id = albums.id)")
    db.execute("DELETE FROM artists WHERE NOT EXISTS (SELECT 1 FROM tracks WHERE tracks.artist_id = artists.id)")
    db.commit()


def get_track_letter_counts(
    db: sqlite3.Connection,
    search_query: str = "",
    synced_lyrics_tracks: bool = True,
    plain_lyrics_tracks: bool = True,
    instrumental_tracks: bool = True,
    no_lyrics_tracks: bool = True,
    unsaved_draft_only: bool = False,
    artist_id: int | None = None,
    album_id: int | None = None,
    artist_ids: list[int] | None = None,
    album_ids: list[int] | None = None,
) -> dict[str, int]:
    """Return {letter: count} for tracks, for building the alpha index bar."""
    conditions: list[str] = []
    params: list[object] = []

    q = prepare_input(search_query or "")
    if q:
        conditions.append(
            "(tracks.title_lower LIKE ? ESCAPE '\\' OR artists.name_lower LIKE ? ESCAPE '\\' OR albums.name_lower LIKE ? ESCAPE '\\' OR albums.album_artist_name_lower LIKE ? ESCAPE '\\')"
        )
        like = f"%{escape_like(q)}%"
        params.extend([like, like, like, like])

    if unsaved_draft_only:
        conditions.append("tracks.dirty_lyrics_present = 1")
    else:
        if not synced_lyrics_tracks:
            conditions.append("(tracks.lrc_lyrics IS NULL OR tracks.lrc_lyrics = '[au: instrumental]')")
        if not plain_lyrics_tracks:
            conditions.append("(tracks.txt_lyrics IS NULL OR tracks.lrc_lyrics IS NOT NULL)")
        if not instrumental_tracks:
            conditions.append("tracks.instrumental = 0")
        if not no_lyrics_tracks:
            conditions.append("(tracks.txt_lyrics IS NOT NULL OR tracks.lrc_lyrics IS NOT NULL OR tracks.instrumental = 1)")

    if artist_ids:
        placeholders = ", ".join("?" for _ in artist_ids)
        conditions.append(f"tracks.artist_id IN ({placeholders})")
        params.extend(int(v) for v in artist_ids)
    elif artist_id is not None:
        conditions.append("tracks.artist_id = ?")
        params.append(int(artist_id))

    if album_ids:
        placeholders = ", ".join("?" for _ in album_ids)
        conditions.append(f"tracks.album_id IN ({placeholders})")
        params.extend(int(v) for v in album_ids)
    elif album_id is not None:
        conditions.append("tracks.album_id = ?")
        params.append(int(album_id))

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    sql = f"""
    SELECT
        CASE
            WHEN UPPER(SUBSTR(tracks.title, 1, 1)) GLOB '[A-Z]'
                THEN UPPER(SUBSTR(tracks.title, 1, 1))
            ELSE '#'
        END AS letter,
        COUNT(DISTINCT tracks.id) AS cnt
    FROM tracks
    LEFT JOIN artists ON artists.id = tracks.artist_id
    LEFT JOIN albums ON albums.id = tracks.album_id
    {where_clause}
    GROUP BY letter
    ORDER BY letter
    """
    cur = db.execute(sql, params)
    return {row[0]: row[1] for row in cur.fetchall()}



def purge_all_tracks(db: sqlite3.Connection) -> None:
    db.execute("DELETE FROM tracks")
    prune_library(db)
    db.commit()
