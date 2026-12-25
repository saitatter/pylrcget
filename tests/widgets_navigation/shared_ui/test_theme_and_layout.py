

from tests.widgets_navigation._shared import *
from ui.player_bar import PlayerBar
from ui.theme_colors import theme_color
from ui.theme_tokens import STYLE_TOKENS, THEMES, contrast_ratio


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
