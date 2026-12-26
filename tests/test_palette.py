import unittest
from typing import Any

from tests.helpers import fake_fzf, make_controller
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
        controller = make_controller()

        handlers: dict[str, HandlerType] = HANDLERS
        with fake_fzf(picked) as fzf:
            result = controller.run_command(handlers, "msg")
        self.rows = fzf.rows
        return result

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
