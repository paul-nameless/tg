import unittest
from threading import Lock
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg.controllers import Controller
from tg.utils import suspend


class SuspendTest(unittest.TestCase):
    def setUp(self) -> None:
        self.locked: dict[str, bool] = {}
        self.lock = Lock()
        self.view = MagicMock(screen_lock=self.lock, title="")
        for name in ("curses", "mouse", "theme_reports"):
            patcher = patch(f"tg.utils.{name}")
            mocked = patcher.start()
            self.addCleanup(patcher.stop)
            if name == "curses":
                mocked.endwin.side_effect = lambda: self.note("suspend")
                mocked.doupdate.side_effect = lambda: self.note("resume")

    def note(self, name: str) -> None:
        self.locked[name] = self.lock.locked()

    def test_suspend_switches_the_terminal_under_the_lock(self) -> None:
        with suspend(self.view):
            self.assertFalse(self.lock.locked())
        self.assertFalse(self.lock.locked())
        self.assertEqual(self.locked, {"suspend": True, "resume": True})

    def test_resize_switches_the_terminal_under_the_lock(self) -> None:
        self.view.resize_handler.side_effect = lambda: self.note("resize")
        ctrl = make_controller(view=self.view)
        with patch.object(Controller, "_resize", lambda _: self.note("draw")):
            ctrl._resize_terminal()
        self.assertEqual(self.locked, {"resize": True, "draw": False})


if __name__ == "__main__":
    unittest.main()
