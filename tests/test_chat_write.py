import unittest
from unittest.mock import MagicMock, patch

from tg import controllers
from tg.controllers import Controller


class ChatWriteTest(unittest.TestCase):
    def test_i_and_a_open_the_chat_with_that_key(self) -> None:
        for key in ("i", "a"):
            ctrl = Controller.__new__(Controller)
            ctrl.model = MagicMock()
            ctrl.model.chats.chats = []
            ctrl.model.current_chat = 0
            with (
                patch.object(Controller, "handle", return_value="QUIT") as handle,
                patch.object(Controller, "msgs_chat_size", return_value=0.5),
            ):
                controllers.chat_handler[key](ctrl, 1)
            handle.assert_called_once_with(controllers.msg_handler, 0.5, key)

    def test_first_key_runs_before_the_loop(self) -> None:
        ctrl = Controller.__new__(Controller)
        view = ctrl.view = MagicMock()
        view.get_keys.side_effect = KeyboardInterrupt
        ctrl.queue = MagicMock()
        ctrl.queue.put.side_effect = lambda fun: fun()
        ran = MagicMock()
        with patch.object(Controller, "resize"), self.assertRaises(KeyboardInterrupt):
            ctrl.handle({"i": ran}, 0.5, "i")
        ran.assert_called_once_with(ctrl, 1)


if __name__ == "__main__":
    unittest.main()
