import curses
import unittest

from tg.views import sgr


class SgrTest(unittest.TestCase):
    def test_italic_does_not_crash(self) -> None:
        self.assertTrue(sgr(curses.A_ITALIC | curses.A_BOLD).startswith("\x1b[0;1;3"))


if __name__ == "__main__":
    unittest.main()
