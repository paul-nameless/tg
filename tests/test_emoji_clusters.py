import unittest
from unittest.mock import MagicMock, patch

from tg import utils
from tg.utils import clusters, string_len_dwc, truncate_to_len, wrap_spans
from tg.views import STAMPED_WINS, Win


class EmojiClustersTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.object(utils, "EMOJI_CLUSTERS", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_sequences_are_one_wide_cluster(self) -> None:
        for text in ["⚠️", "👍🏽", "👨‍👩‍👧", "🇺🇸", "1️⃣"]:
            self.assertEqual(clusters(text), [text])
            self.assertEqual(string_len_dwc(text), 2)
        self.assertEqual(string_len_dwc("❤︎"), 1)
        self.assertEqual(string_len_dwc("a⚠️b"), 4)
        self.assertEqual(clusters("ශ්‍රී"), list("ශ්‍රී"))

    def test_truncate_and_wrap_keep_clusters_whole(self) -> None:
        self.assertEqual(truncate_to_len("ab⚠️", 3), "ab")
        rows = wrap_spans([("abc⚠️d", 0)], 4)
        self.assertEqual(["".join(t for t, _ in r) for r in rows], ["abc", "⚠️d"])

    def test_off_counts_code_points(self) -> None:
        with patch.object(utils, "EMOJI_CLUSTERS", False):
            self.assertEqual(string_len_dwc("⚠️"), 1)
            self.assertEqual(string_len_dwc("👍🏽"), 2)
            self.assertEqual(clusters("👨‍👩"), list("👨‍👩"))


class StampTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.object(utils, "EMOJI_CLUSTERS", True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.curses_win = MagicMock()
        self.curses_win.getmaxyx.return_value = (10, 8)
        self.curses_win.getbegyx.return_value = (0, 0)
        self.screen = MagicMock()
        self.screen.getmaxyx.return_value = (24, 80)
        self.win = Win(self.curses_win, self.screen)
        self.addCleanup(STAMPED_WINS.remove, self.win)

    def test_curses_gets_blanks_and_emoji_is_stamped(self) -> None:
        self.win.addstr(1, 2, "a⚠️b👍🏽", 7)
        self.curses_win.addstr.assert_called_with(1, 2, "a  b  ", 7)
        self.assertEqual(self.win.stamps, {(1, 3): ("⚠️", 7), (1, 6): ("👍🏽", 7)})

    def test_overwrite_and_erase_drop_stamps(self) -> None:
        self.win.addstr(0, 0, "⚠️ ⚠️")
        self.win.addstr(0, 1, "x")
        self.assertEqual(list(self.win.stamps), [(0, 3)])
        self.curses_win.redrawln.assert_called_with(0, 1)
        self.curses_win.redrawln.reset_mock()
        self.win.erase()
        self.assertEqual(self.win.stamps, {})
        self.curses_win.redrawln.assert_called_once_with(0, 1)

    def test_no_repaint_when_window_starts_off_screen(self) -> None:
        self.win.addstr(0, 0, "⚠️")
        self.curses_win.getbegyx.return_value = (0, 50)
        self.screen.getmaxyx.return_value = (24, 49)
        self.win.erase()
        self.assertEqual(self.win.stamps, {})
        self.curses_win.redrawln.assert_not_called()

    def test_no_stamp_past_window_edge(self) -> None:
        self.win.addstr(0, 6, "a⚠️")
        self.win.addstr(10, 0, "⚠️")
        self.assertEqual(self.win.stamps, {})

    def test_text_sequences_are_not_emoji(self) -> None:
        self.win.addstr(0, 0, "ශ්‍රී?\ufe0f")
        self.assertEqual(self.win.stamps, {})

    def test_plain_window_is_untouched(self) -> None:
        curses_win = MagicMock()
        Win(curses_win).addstr(0, 0, "⚠️")
        curses_win.addstr.assert_called_with(0, 0, "⚠️", 0)


if __name__ == "__main__":
    unittest.main()
