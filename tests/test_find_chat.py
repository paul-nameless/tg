import unittest
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg import config
from tg.controllers import Controller
from tg.models import Model

CHATS = [
    {"id": 1, "title": "Alice"},
    {"id": -100, "title": "Dev\tTeam\n"},
    {"id": 7, "title": "Paul"},
]


class FindChatTest(unittest.TestCase):
    rows = ""

    def pick(self, picked: str, current: int = 1) -> tuple[Controller, MagicMock]:
        model = Model.__new__(Model)
        model.chats = MagicMock(chats=CHATS)
        model.users = MagicMock()
        model.users.get_me.return_value = {"id": 7}
        model.current_chat = current
        render = MagicMock()
        controller = make_controller(model=model, render=render)

        def run(cmd: str) -> MagicMock:
            src, out = cmd.split(" < ", 1)[1].split(" > ")
            with open(src) as f:
                self.rows = f.read()
            with open(out, "w") as f:
                f.write(picked)
            return MagicMock(returncode=0 if picked else 130)

        with (
            patch("tg.controllers.suspend") as suspend,
            patch("tg.config.OPEN_AT_UNREAD", False),
        ):
            suspend.return_value.__enter__.return_value.call.side_effect = run
            controller.find_chat()
        return controller, render

    def test_rows_are_id_and_clean_title(self) -> None:
        with patch.object(config, "SAVED_MESSAGES", "Notes"):
            self.pick("")
        self.assertEqual(self.rows, "1\tAlice\n-100\tDev Team\n7\tNotes")

    def test_goes_to_picked_chat(self) -> None:
        controller, render = self.pick("-100\tDev Team\n", current=0)
        self.assertEqual(controller.model.current_chat, 1)
        render.assert_called_once()

    def test_goes_to_top_chat(self) -> None:
        controller, render = self.pick("1\tAlice\n")
        self.assertEqual(controller.model.current_chat, 0)
        render.assert_called_once()

    def test_cancel_stays(self) -> None:
        controller, render = self.pick("")
        self.assertEqual(controller.model.current_chat, 1)
        render.assert_not_called()

    def test_chat_gone_stays(self) -> None:
        controller, render = self.pick("42\tGone\n")
        self.assertEqual(controller.model.current_chat, 1)
        render.assert_not_called()
