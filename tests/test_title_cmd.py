import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tg import config, utils
from tg.views import View


class TitleCmdTest(unittest.TestCase):
    def test_title_is_an_argument_not_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "title")
            cmd = 'printf %s "$1" > ' + out
            title = "2 unread • Bob: $(touch " + tmp + "/p) it's"
            utils.TitleCmd(cmd)._run(title)
            with open(out) as f:
                self.assertEqual(f.read(), title)
            self.assertFalse(os.path.exists(os.path.join(tmp, "p")))

    def test_runs_latest_title_in_order_and_clears_on_close(self) -> None:
        ran: list[str] = []
        with patch.object(utils.TitleCmd, "_run", side_effect=ran.append):
            title_cmd = utils.TitleCmd("x")
            title_cmd.set("1 unread")
            title_cmd.close()
            title_cmd.set("late")
        self.assertEqual(ran[-1], "")
        self.assertNotIn("late", ran)

    def test_failing_cmd_is_logged(self) -> None:
        with (
            patch("tg.utils.subprocess.run", side_effect=OSError),
            patch.object(utils.log, "exception") as log,
        ):
            utils.TitleCmd("x")._run("t")
        log.assert_called_once()

    def test_view_uses_cmd_instead_of_escape(self) -> None:
        view = View.__new__(View)
        view.title = ""
        view.title_cmd = MagicMock()
        with patch("tg.views.os.write") as write:
            view.set_title("2 unread")
            view.set_title("2 unread")
        view.title_cmd.set.assert_called_once_with("2 unread")
        write.assert_not_called()

    def test_escape_without_cmd(self) -> None:
        view = View.__new__(View)
        view.title = ""
        view.title_cmd = None
        with (
            patch.object(config, "TERMINAL_TITLE", "tg"),
            patch("tg.views.os.write") as write,
            patch("tg.views.sys.stdout", MagicMock(fileno=lambda: 1)),
        ):
            view.set_title("tg")
        write.assert_called_once_with(1, b"\x1b]2;tg\x07")


if __name__ == "__main__":
    unittest.main()
