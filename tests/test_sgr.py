import curses
import unittest

from tg.views import sgr


class SgrTest(unittest.TestCase):
    def test_italic_does_not_crash(self) -> None:
        italic = getattr(curses, "A_ITALIC", 0)
        if not italic:
            self.skipTest("no italic in this curses")
        self.assertEqual(sgr(italic | curses.A_BOLD), "\x1b[0;1;3;39;49m")


if __name__ == "__main__":
    unittest.main()
