import unittest
from unittest import mock

from tg.controllers import Controller


class ForwardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = mock.Mock()
        self.model.chats.id_by_index.return_value = 7
        self.model.chats.title_of.return_value = "Arya"
        self.model.current_msg_id = 5
        self.model.selected = {7: []}
        self.model.msg_properties.return_value = {"can_be_forwarded": True}
        self.tg = mock.Mock()
        self.tg.forward_messages.return_value.error = False
        self.ctrl = Controller.__new__(Controller)
        self.ctrl.model = self.model
        self.ctrl.tg = self.tg
        self.ctrl.view = mock.Mock()
        self.ctrl.queue = mock.Mock()

    def forward(self, picked: int | None) -> None:
        with mock.patch.object(Controller, "pick_chat", return_value=picked):
            self.ctrl.forward_to_chat()

    def test_forwards_current_msg(self) -> None:
        self.forward(9)
        self.tg.forward_messages.assert_called_once_with(9, 7, [5])

    def test_forwards_selected_and_clears_them(self) -> None:
        self.model.selected = {7: [3, 4]}
        self.forward(9)
        self.tg.forward_messages.assert_called_once_with(9, 7, [3, 4])
        self.assertEqual(self.model.selected[7], [])

    def test_cancelled_pick_sends_nothing(self) -> None:
        self.forward(None)
        self.tg.forward_messages.assert_not_called()

    def test_unforwardable_msg_is_refused_before_picking(self) -> None:
        self.model.msg_properties.return_value = {"can_be_forwarded": False}
        with mock.patch.object(Controller, "pick_chat") as pick:
            self.ctrl.forward_to_chat()
        pick.assert_not_called()
        self.tg.forward_messages.assert_not_called()


if __name__ == "__main__":
    unittest.main()
