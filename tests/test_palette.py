import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tg.controllers import Controller, HandlerType


def tool(controller: Controller, _: int) -> str:
    """Do the thing"""
    return "DONE"


def other(controller: Controller, _: int) -> None:
    return None


HANDLERS: dict[str, Any] = {"t": tool, "x": tool, "o": other}


class PaletteTest(unittest.TestCase):
    rows = ""

    def pick(self, picked: str) -> str | None:
        controller = Controller.__new__(Controller)
        controller.view = MagicMock()

        def run(cmd: str) -> MagicMock:
            src, out = cmd.split(" < ", 1)[1].split(" > ")
            with open(src) as f:
                self.rows = f.read()
            with open(out, "w") as f:
                f.write(picked)
            return MagicMock(returncode=0 if picked else 130)

        handlers: dict[str, HandlerType] = HANDLERS
        with patch("tg.controllers.suspend") as suspend:
            suspend.return_value.__enter__.return_value.call.side_effect = run
            return controller.run_command(handlers, "msg")

    def test_rows_show_name_keys_and_doc(self) -> None:
        self.pick("")
        names = [row.split("\t")[0] for row in self.rows.split("\n")]
        self.assertEqual(names, ["other", "tool"])
        self.assertIn("t, x", self.rows)
        self.assertIn("Do the thing", self.rows)

    def test_runs_picked_command(self) -> None:
        self.assertEqual(self.pick("tool\ttool  t, x  Do the thing\n"), "DONE")

    def test_cancel_runs_nothing(self) -> None:
        self.assertIsNone(self.pick(""))


if __name__ == "__main__":
    unittest.main()
