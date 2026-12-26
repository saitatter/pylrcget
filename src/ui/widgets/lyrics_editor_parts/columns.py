"""Columns and item data of the synced lyrics table."""

from PySide6.QtCore import Qt

TIMESTAMP_MS_ROLE = Qt.ItemDataRole.UserRole
TIMESTAMP_VALID_ROLE = Qt.ItemDataRole.UserRole + 1
LINE_NUMBER_COLUMN = 0
TIME_COLUMN = 1
TEXT_COLUMN = 2
LINE_NUMBER_HEADER_WIDTH = 42
