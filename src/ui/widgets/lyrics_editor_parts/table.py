"""Widgets used only by the lyrics editor."""

from PySide6.QtWidgets import QTableWidget, QWidget


class _HeightForWidthWidget(QWidget):
    def hasHeightForWidth(self) -> bool:
        layout = self.layout()
        return bool(layout is not None and layout.hasHeightForWidth())

    def heightForWidth(self, width: int) -> int:
        layout = self.layout()
        if layout is None:
            return super().heightForWidth(width)
        return layout.totalHeightForWidth(width)

    def minimumSizeHint(self):
        layout = self.layout()
        if layout is None:
            return super().minimumSizeHint()
        return layout.minimumSize()


class _LyricsTableWidget(QTableWidget):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._suppress_auto_scroll = False

    def scrollTo(self, index, hint=QTableWidget.ScrollHint.EnsureVisible):
        if self._suppress_auto_scroll:
            return
        super().scrollTo(index, hint)
