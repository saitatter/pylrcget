from itertools import pairwise

from PySide6.QtWidgets import QLabel, QPushButton

from tests.widgets_navigation._shared import *
from ui.player_bar import PlayerBar
from ui.theme_colors import theme_color
from ui.theme_tokens import STYLE_TOKENS, THEMES, contrast_ratio
from ui.widgets.alpha_index_widget import AlphaIndexWidget
from ui.widgets.empty_state_widget import EmptyStateWidget
from ui.widgets.lyrics_editor_parts import TitleFlowLayout


@unittest.skipUnless(HAS_QT, "PySide6 is required for widget tests")
class ThemeAndLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def test_theme_color_parses_rgba_tokens(self):
        with patch.dict(STYLE_TOKENS, {"color-selection-bg": "rgba(10, 20, 30, 0.5)"}):
            color = theme_color("color-selection-bg", "#ffffff")
        self.assertEqual((color.red(), color.green(), color.blue()), (10, 20, 30))
        self.assertAlmostEqual(color.alphaF(), 0.5, places=1)

    def test_link_color_is_readable_in_every_theme(self):
        for name, tokens in THEMES.items():
            with self.subTest(theme=name):
                self.assertGreaterEqual(contrast_ratio(tokens["color-link"], tokens["color-bg-app"]), 4.5)

    def test_player_links_follow_the_theme(self):
        widget = PlayerBar(player=None)
        self.addCleanup(widget.deleteLater)
        widget._link_texts = ("Artist", "Album")
        with patch.dict(STYLE_TOKENS, {"color-link": "#123456"}):
            widget._apply_styles()
        self.assertIn("#123456", widget.lbl_artist.text())
        self.assertIn("#123456", widget.lbl_album.text())

    def test_empty_state_body_is_not_clipped(self):
        widget = EmptyStateWidget()
        self.addCleanup(widget.deleteLater)
        widget.configure(
            icon_name="search-x.svg",
            title="No lyrics yet",
            body="Search LRCLIB, import a lyrics file or write the words yourself to get started with this track. " * 2,
        )
        for width in (320, 480, 900):
            widget.resize(width, 600)
            widget.show()
            self.app.processEvents()
            body = widget.body
            self.assertGreaterEqual(body.height(), body.heightForWidth(body.width()), width)

    def test_header_controls_wrap_below_a_title_that_does_not_fit(self):
        host = QWidget()
        self.addCleanup(host.deleteLater)
        layout = TitleFlowLayout(host)
        title, button = QLabel("A fairly long track title"), QPushButton("Clear Timestamps")
        layout.addWidget(title)
        layout.addWidget(button)
        self.assertGreater(layout.heightForWidth(140), layout.heightForWidth(900))

    def test_alpha_index_letters_do_not_overlap(self):
        widget = AlphaIndexWidget()
        self.addCleanup(widget.deleteLater)
        widget.resize(520, widget.sizeHint().height())
        widget.show()
        self.app.processEvents()
        buttons = sorted((b for b in widget.findChildren(QPushButton) if b.isVisible()), key=lambda b: b.x())
        for left, right in pairwise(buttons):
            self.assertLessEqual(left.geometry().right(), right.x())
