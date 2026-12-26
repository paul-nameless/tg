import unittest
from unittest.mock import MagicMock, patch

from tests.helpers import fake_fzf, make_controller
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

        with fake_fzf(picked) as fzf, patch("tg.config.OPEN_AT_UNREAD", False):
            controller.find_chat()
        self.rows = fzf.rows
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
