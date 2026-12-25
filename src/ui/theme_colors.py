from __future__ import annotations

from PySide6.QtGui import QColor

from ui.theme_tokens import STYLE_TOKENS


def theme_color(key: str, fallback: str) -> QColor:
    """Return a theme token as a QColor.

    QColor cannot parse the CSS ``rgba(r, g, b, a)`` form used by translucent
    tokens; passing one directly yields an invalid color that paints black.
    """
    value = STYLE_TOKENS.get(key, fallback)
    if value.startswith("rgba(") and value.endswith(")"):
        parts = [part.strip() for part in value[5:-1].split(",")]
        if len(parts) == 4:
            color = QColor(int(parts[0]), int(parts[1]), int(parts[2]))
            alpha = float(parts[3])
            color.setAlphaF(alpha if alpha <= 1 else alpha / 255)
            return color
    color = QColor(value)
    return color if color.isValid() else QColor(fallback)
