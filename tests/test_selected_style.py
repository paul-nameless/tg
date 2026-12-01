import curses
import unittest

from tg.colors import parse_bg, parse_style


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
