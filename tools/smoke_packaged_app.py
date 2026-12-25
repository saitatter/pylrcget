"""Start a packaged build and check that it opens its library and stays running.

Usage: python tools/smoke_packaged_app.py EXECUTABLE...

The app uses the real per-user data folder, so this only runs on disposable CI
machines.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DATABASE_NAME = "pylrcget.db.sqlite3"
START_TIMEOUT_S = 90
STAY_ALIVE_S = 8


def app_data_dir() -> Path:
    if sys.platform.startswith("win"):
        return Path(os.environ["APPDATA"]) / "PyLrcGet"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PyLrcGet"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "PyLrcGet"


def check(executable: Path) -> str | None:
    """Return a description of the failure, or None when the app starts."""
    database = app_data_dir() / DATABASE_NAME
    database.unlink(missing_ok=True)
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            [str(executable.resolve())],
            stdout=output,
            stderr=subprocess.STDOUT,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        )
        try:
            deadline = time.monotonic() + START_TIMEOUT_S
            while process.poll() is None and not database.exists() and time.monotonic() < deadline:
                time.sleep(0.5)
            started = database.exists()
            if started:
                try:
                    process.wait(STAY_ALIVE_S)
                except subprocess.TimeoutExpired:
                    return None
            reason = "exited" if process.poll() is not None else "did not open its library"
            output.seek(0)
            log = output.read().decode("utf-8", errors="replace").strip()
            return f"{reason} (exit code {process.returncode})\n{log}"
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()


def main(arguments: list[str]) -> int:
    if os.environ.get("CI") != "true":
        print("Refusing to run outside CI: this deletes the app database.", file=sys.stderr)
        return 2
    if not arguments:
        print(__doc__, file=sys.stderr)
        return 2
    failures = 0
    for argument in arguments:
        error = check(Path(argument))
        print(f"{argument}: {error or 'started'}")
        failures += error is not None
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
