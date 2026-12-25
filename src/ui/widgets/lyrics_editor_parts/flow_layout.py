from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QLayout

from ui.spacing import SPACE_2


class FlowLayout(QLayout):
    def __init__(self, parent=None, *, spacing: int = SPACE_2, justify_rows: bool = True, center_rows: bool = False):
        super().__init__(parent)
        self._items = []
        self._justify_rows = bool(justify_rows)
        self._center_rows = bool(center_rows)
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def minimumHeightForWidth(self, width: int) -> int:
        return self.heightForWidth(width)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        y = effective.y()
        spacing = self.spacing()
        rows = []
        row = []
        row_width = 0
        row_height = 0

        for item in self._items:
            widget = item.widget()
            if widget is not None and not widget.isVisible():
                continue
            item_size = item.sizeHint().expandedTo(item.minimumSize())
            maximum_size = widget.maximumSize() if widget is not None else item.maximumSize()
            item_size.setWidth(min(item_size.width(), maximum_size.width()))
            item_size.setHeight(min(item_size.height(), maximum_size.height()))
            next_width = row_width + (spacing if row else 0) + item_size.width()
            if row and next_width > effective.width():
                rows.append((row, row_width, row_height))
                row = []
                row_width = 0
                row_height = 0
                next_width = item_size.width()
            row.append((item, item_size))
            row_width = next_width
            row_height = max(row_height, item_size.height())

        if row:
            rows.append((row, row_width, row_height))

        for row_items, row_width, row_height in rows:
            extra = max(0, effective.width() - row_width)
            if self._center_rows and not self._justify_rows and not test_only:
                x = effective.x() + extra // 2
            else:
                x = effective.x()
            extra_each = extra // len(row_items) if self._justify_rows and row_items and not test_only else 0
            extra_remainder = extra % len(row_items) if self._justify_rows and row_items and not test_only else 0
            for index, (item, item_size) in enumerate(row_items):
                item_width = item_size.width() + extra_each + (1 if index < extra_remainder else 0)
                item_height = item_size.height()
                if not test_only:
                    geometry = QRect(x, y, item_width, item_height)
                    if item.widget() is not None:
                        item.widget().setGeometry(geometry)
                    else:
                        item.setGeometry(geometry)
                x += item_width + spacing
            y += row_height + spacing

        if rows:
            y -= spacing
        return y - rect.y() + margins.bottom()


class TitleFlowLayout(FlowLayout):
    """Title followed by controls.

    Everything shares one row while the title fits beside the controls.
    Otherwise the title takes the first row and the controls wrap below it.
    """

    def __init__(self, parent=None, *, spacing: int = SPACE_2):
        super().__init__(parent, spacing=spacing, justify_rows=False)

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        items = [item for item in self._items if item.widget() is None or not item.widget().isHidden()]
        if not items:
            return 0
        spacing = self.spacing()
        title, controls = items[0], items[1:]
        sizes = [item.sizeHint().expandedTo(item.minimumSize()) for item in controls]
        title_hint = title.sizeHint()
        controls_width = sum(size.width() + spacing for size in sizes)

        if title_hint.width() + controls_width <= rect.width():
            height = max([title_hint.height(), *(size.height() for size in sizes)])
            if not test_only:
                title.setGeometry(QRect(rect.x(), rect.y(), rect.width() - controls_width, height))
                x = rect.x() + rect.width() - controls_width + spacing
                for item, size in zip(controls, sizes, strict=True):
                    y = rect.y() + (height - size.height()) // 2
                    item.setGeometry(QRect(x, y, size.width(), size.height()))
                    x += size.width() + spacing
            return height

        if not test_only:
            title.setGeometry(QRect(rect.x(), rect.y(), rect.width(), title_hint.height()))
        x = rect.x()
        y = rect.y() + title_hint.height() + spacing
        row_height = 0
        for item, size in zip(controls, sizes, strict=True):
            if x > rect.x() and x + size.width() > rect.x() + rect.width():
                x = rect.x()
                y += row_height + spacing
                row_height = 0
            if not test_only:
                item.setGeometry(QRect(x, y, size.width(), size.height()))
            x += size.width() + spacing
            row_height = max(row_height, size.height())
        return y + row_height - rect.y()
