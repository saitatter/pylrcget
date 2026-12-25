from __future__ import annotations

import codecs
import locale
import os


def read_lyrics_text(path: str | os.PathLike[str]) -> str:
    """Read a lyrics file as UTF-8, UTF-16 with a BOM, or the system code page."""
    with open(path, "rb") as handle:
        data = handle.read()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            encoding = locale.getencoding()
            if codecs.lookup(encoding).name == "utf-8":
                encoding = "cp1252"
            text = data.decode(encoding, errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")
