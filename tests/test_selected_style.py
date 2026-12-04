import curses
import unittest
from unittest.mock import patch

from tg import colors
from tg.colors import parse_bg, parse_style
from tg.utils import is_light


class ThemeTest(unittest.TestCase):
    def test_light_theme_turns_dark_backgrounds_light(self) -> None:
        with (
            patch.object(colors, "LIGHT", True),
            patch.object(curses, "COLORS", 256, create=True),
        ):
            self.assertEqual(colors.themed(236), 253)
            self.assertEqual(colors.themed(24), 153)
            self.assertEqual(colors.themed(-1), -1)
            self.assertEqual(colors.themed(4), 4)
            self.assertEqual(colors.themed(254), 254)
            self.assertEqual(colors.themed(153), 153)
            self.assertEqual(colors.themed(21), 105)
            self.assertEqual(colors.themed(16), 255)
            self.assertEqual(colors.themed(59), 251)
            self.assertEqual(colors.themed_fg(colors.white), -1)
            self.assertEqual(colors.themed_fg(colors.magenta), 90)
            self.assertEqual(colors.themed_fg(15), -1)
            self.assertEqual(colors.themed_fg(25), 25)
            self.assertEqual(colors.themed_fg(-1), -1)
        self.assertEqual(colors.themed_fg(colors.magenta), colors.magenta)
        self.assertEqual(colors.themed_fg(colors.white), colors.white)
        self.assertEqual(colors.themed(236), 236)

    def test_switching_theme_recolors_pairs_in_use(self) -> None:
        with (
            patch.object(colors, "LIGHT", False),
            patch.object(colors, "COLOR_PAIRS", {(7, -1): 0, (2, 236): 1}),
            patch.object(curses, "COLORS", 256, create=True),
            patch.object(curses, "init_pair") as init_pair,
        ):
            self.assertTrue(colors.set_light(True))
            init_pair.assert_called_once_with(1, 22, 253)
            self.assertFalse(colors.set_light(True))
            self.assertTrue(colors.set_light(False))
            init_pair.assert_called_with(1, 2, 236)

    def test_bright_colors_on_eight_color_terminal(self) -> None:
        with patch.object(curses, "COLORS", 8, create=True):
            self.assertEqual(colors.themed_fg(12), 4)
            self.assertEqual(colors.themed_fg(3), 3)
        with patch.object(curses, "COLORS", 256, create=True):
            self.assertEqual(colors.themed_fg(12), 12)

    def test_light_background_reply(self) -> None:
        self.assertTrue(is_light(b"\x1b]11;rgb:fafa/f4f4/eded\x1b\\"))
        self.assertFalse(is_light(b"\x1b]11;rgb:19/17/24\x07"))
        self.assertIsNone(is_light(b""))


class SelectedStyleTest(unittest.TestCase):
    def test_names_and_combinations(self) -> None:
        self.assertEqual(parse_style("reverse"), curses.A_REVERSE)
        self.assertEqual(parse_style("Bold"), curses.A_BOLD)
        self.assertEqual(
            parse_style("bold + underline"), curses.A_BOLD | curses.A_UNDERLINE
        )

    def test_unknown_falls_back_to_reverse(self) -> None:
        self.assertEqual(parse_style("blue"), curses.A_REVERSE)
        self.assertEqual(parse_style(""), curses.A_REVERSE)

    def test_background(self) -> None:
        self.assertEqual(parse_style("bg:236"), 0)
        self.assertEqual(parse_style("bg:236+bold"), curses.A_BOLD)
        self.assertEqual(parse_bg("bg:236+bold"), 236)
        self.assertIsNone(parse_bg("reverse"))
        self.assertIsNone(parse_bg("bg:grey"))


if __name__ == "__main__":
    unittest.main()
