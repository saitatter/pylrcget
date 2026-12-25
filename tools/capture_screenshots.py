"""Capture the README screenshots from the real application.

Everything runs against a generated demo library and a database in a temporary
directory. The user's library, settings and database are never opened, and HTTP
requests are blocked. Artists, titles, lyrics and covers are invented.

    python tools/capture_screenshots.py
    python tools/capture_screenshots.py --only tracks-dark --out some/folder
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

DEFAULT_OUTPUT = ROOT / "docs" / "screenshots"
SCALE = "1.5"

VERSES = [
    "Streetlights hum a quiet tune",
    "Paper boats beneath the moon",
    "Every window holds a spark",
    "Tiny lanterns in the dark",
    "Hold the line until the morning",
    "Let the river learn your name",
    "All the clocks forgot their warning",
    "Nothing here will stay the same",
    "Footsteps fading on the stairs",
    "Silver dust in evening air",
    "Write it down before it goes",
    "Only the harbour wind still knows",
    "Hold the line until the morning",
    "Let the river learn your name",
    "We were echoes, we were calling",
    "We were kindling for the flame",
    "Leave the radio on low",
    "There is one more mile to go",
]

# (artist, album, colours, [(title, seconds, lyrics)]) where lyrics is one of
# "synced", "plain", "both" or "none".
ALBUMS = [
    ("Amber Transit", "Night Bus Atlas", ("#f59e0b", "#7c2d12"), [
        ("Last Stop Lullaby", 214, "both"), ("Paper Lanterns", 187, "both"),
        ("Platform Nine Rain", 243, "synced"), ("Window Seat", 201, "plain"),
    ]),
    ("Cobalt Harbour", "Tidal Letters", ("#38bdf8", "#1e3a8a"), [
        ("Buoy Bells", 198, "synced"), ("Driftglass", 226, "both"),
        ("Letters to the Tide", 251, "none"), ("Saltwater Radio", 179, "plain"),
    ]),
    ("Juniper Static", "Greenhouse Signals", ("#4ade80", "#14532d"), [
        ("Chlorophyll Choir", 205, "both"), ("Fern Frequency", 192, "none"),
        ("Rooted", 233, "synced"),
    ]),
    ("Marlow & the Kites", "Kitchen Table Songs", ("#fb7185", "#881337"), [
        ("Borrowed Sugar", 174, "both"), ("Half a Porchlight", 219, "synced"),
        ("Tin Roof Waltz", 208, "none"),
    ]),
    ("Velvet Meridian", "Slow Orbit", ("#a78bfa", "#312e81"), [
        ("Apogee", 262, "synced"), ("Gravity Assist", 237, "both"),
        ("Moonrise Protocol", 224, "plain"),
    ]),
]


def synced_lyrics(seconds: int) -> str:
    step = (seconds - 24) / len(VERSES)
    lines = []
    for index, verse in enumerate(VERSES):
        at = 12 + index * step
        lines.append(f"[{int(at // 60):02d}:{at % 60:05.2f}] {verse}")
    end = seconds - 6
    lines.append(f"[{end // 60:02d}:{end % 60:05.2f}]")
    return "\n".join(lines)


def draw_cover(path: Path, colours: tuple[str, str], seed: int) -> None:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPen

    size = 400
    image = QImage(size, size, QImage.Format.Format_RGB32)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    gradient = QLinearGradient(0, 0, size, size)
    gradient.setColorAt(0, QColor(colours[0]))
    gradient.setColorAt(1, QColor(colours[1]))
    painter.fillRect(image.rect(), gradient)
    centre = QPointF(size * (0.3 + 0.1 * seed), size * (0.7 - 0.08 * seed))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for ring in range(1, 7):
        painter.setPen(QPen(QColor(255, 255, 255, 170 - ring * 22), 9))
        painter.drawEllipse(centre, ring * 38, ring * 38)
    painter.end()
    if not image.save(str(path)):
        raise RuntimeError(f"Could not write {path}")


def build_library(music_dir: Path) -> None:
    from mutagen.id3 import TALB, TIT2, TPE1, TPE2, TRCK
    from mutagen.wave import WAVE

    for seed, (artist, album, colours, tracks) in enumerate(ALBUMS):
        folder = music_dir / artist / album
        folder.mkdir(parents=True)
        draw_cover(folder / "cover.png", colours, seed)
        for number, (title, seconds, lyrics) in enumerate(tracks, start=1):
            path = folder / f"{number:02d} - {title}.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8000)
                audio.writeframes(bytes(2 * 8000 * seconds))
            tagged = WAVE(str(path))
            tagged.add_tags()
            for frame, value in (
                (TIT2, title), (TALB, album), (TPE1, artist), (TPE2, artist), (TRCK, str(number)),
            ):
                tagged.tags.add(frame(encoding=3, text=[value]))
            tagged.save()
            if lyrics in ("synced", "both"):
                path.with_suffix(".lrc").write_text(synced_lyrics(seconds), encoding="utf-8")
            if lyrics in ("plain", "both"):
                path.with_suffix(".txt").write_text("\n".join(VERSES), encoding="utf-8")


def block_network() -> None:
    import requests

    def refuse(*_args, **_kwargs):
        raise requests.ConnectionError("Network access is disabled while capturing screenshots")

    requests.Session.request = refuse


class Capture:
    def __init__(self, workdir: Path, output: Path, only: set[str]) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from db.queries import set_directories
        from main import init_app_state
        from ui.app_theme import apply_app_theme
        from ui.main_window import MainWindow

        self.qt = Qt
        self.app = QApplication.instance() or QApplication(sys.argv[:1])
        self.app.setApplicationName("PyLrcGet")
        self.output = output
        self.only = only
        music = workdir / "Music"
        build_library(music)
        data = workdir / "data"
        data.mkdir()
        self.state = init_app_state(str(data))
        set_directories(self.state.db, [str(music)])
        self.db = self.state.db
        apply_app_theme(self.app, "DarkTheme")
        self.window = MainWindow(self.state)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.window.show()
        self.window.initialize_player_backend()
        self.window.refresh_library()
        self.wait_until(lambda: self.window.scanner is None or self.window.scanner.isFinished())
        self.pump(0.5)
        self.window.scan_overlay.hide()
        self.ids = {
            title: track_id for track_id, title in self.db.execute("SELECT id, title FROM tracks")
        }
        expected = sum(len(album[3]) for album in ALBUMS)
        if len(self.ids) != expected:
            raise RuntimeError(f"Expected {expected} demo tracks, scanned {len(self.ids)}")

    def pump(self, seconds: float = 0.4) -> None:
        from PySide6.QtCore import QEvent

        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()
            # processEvents() alone never runs deleteLater() outside exec().
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            time.sleep(0.01)

    def wait_until(self, condition, timeout: float = 15) -> None:
        end = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > end:
                raise TimeoutError("The application did not reach the expected state")
            self.pump(0.05)

    def theme(self, name: str) -> None:
        self.window._apply_theme(name)
        self.pump()

    def select(self, title: str) -> None:
        track_id = self.ids[title]
        self.window.track_list.restore_selection({track_id})
        self.window._preview_track(track_id)
        self.pump()

    def play(self, title: str, at_ms: int) -> None:
        player = self.state.player
        if player is None:
            raise RuntimeError("No audio backend is available")
        self.window.on_play_track(self.ids[title])
        self.pump(1.5)
        player.seek_ms(at_ms)
        self.pump(1.0)
        player.toggle_play_pause()
        self.pump(0.5)

    def clear_hover(self) -> None:
        """Drop the highlight left where the user's mouse pointer happens to be."""
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QAbstractItemView

        for view in self.window.findChildren(QAbstractItemView):
            self.app.sendEvent(view.viewport(), QEvent(QEvent.Type.Leave))

    def hide_toasts(self) -> None:
        from ui.widgets.toast import ToastWidget

        for toast in self.window.findChildren(ToastWidget):
            toast.hide()

    def save(self, widget, name: str) -> None:
        if self.only and name not in self.only:
            return
        self.hide_toasts()
        self.pump(0.2)
        self.clear_hover()
        path = self.output / f"{name}.png"
        if not widget.grab().save(str(path)):
            raise RuntimeError(f"Could not write {path}")
        print(path)

    def dialog(self, dialog, name: str, size: tuple[int, int] | None = None) -> None:
        dialog.setAttribute(self.qt.WidgetAttribute.WA_DontShowOnScreen)
        if size:
            dialog.resize(*size)
        dialog.show()
        self.pump()
        self.save(dialog, name)
        dialog.close()
        dialog.deleteLater()
        self.pump(0.1)

    def run(self) -> None:
        from db.queries import get_config, get_track_by_id
        from ui.dialogs.lyrics_cleanup_dialog import LyricsCleanupDialog
        from ui.dialogs.music_folders_dialog import MusicFoldersDialog

        window = self.window
        window.resize(1360, 820)
        self.pump()
        self.theme("DarkTheme")
        self.select("Letters to the Tide")
        self.save(window, "missing-lyrics")

        window.resize(1640, 860)
        window.content_splitter.setSizes([880, 740])
        self.pump()

        self.select("Paper Lanterns")
        self.play("Paper Lanterns", 62_000)
        self.save(window, "tracks-dark")
        self.save(window.lyrics_view, "lyrics-editor")

        self.theme("LightTheme")
        self.select("Driftglass")
        self.save(window, "tracks-light")
        self.theme("DarkTheme")

        settings = MusicFoldersDialog(self.state, window)
        settings.tabs.setCurrentIndex(1)
        self.dialog(settings, "settings-providers", (760, 620))

        track = get_track_by_id(self.db, self.ids["Paper Lanterns"])
        self.dialog(LyricsCleanupDialog([track], get_config(self.db), window), "clear-lyrics")

    def close(self) -> None:
        if self.state.player is not None:
            self.state.player.stop()
            # Qt keeps the last file open until its source is cleared.
            self.state.player.media.setSource("")
        self.window.close()
        self.pump(0.3)
        self.db.close()
        # Release the log file so the temporary directory can be removed.
        for handler in list(logging.getLogger().handlers):
            if isinstance(handler, logging.FileHandler):
                logging.getLogger().removeHandler(handler)
                handler.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT, help="output directory")
    parser.add_argument("--only", action="append", default=[], help="capture only this name; repeatable")
    args = parser.parse_args()

    os.environ["QT_SCALE_FACTOR"] = SCALE
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
    args.out.mkdir(parents=True, exist_ok=True)
    block_network()
    with tempfile.TemporaryDirectory(prefix="pylrcget-shots-", ignore_cleanup_errors=True) as temp:
        capture = Capture(Path(temp), args.out.resolve(), set(args.only))
        try:
            capture.run()
        finally:
            capture.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
