import unittest
from unittest.mock import patch

from tg import config
from tg.controllers import Controller


def chat_size(width: object, shown: bool = True) -> float:
    controller = Controller.__new__(Controller)
    controller.chat_list_in_msgs = shown
    with patch.object(config, "CHAT_LIST_WIDTH", width):
        return controller.msgs_chat_size()


class ChatListWidthTest(unittest.TestCase):
    def test_percent_of_screen(self) -> None:
        self.assertEqual(chat_size(25), 0.25)

    def test_clamped_to_range(self) -> None:
        self.assertEqual(chat_size(-5), 0)
        self.assertEqual(chat_size(0), 0)
        self.assertEqual(chat_size(100), 0.8)

    def test_non_number_falls_back_to_default(self) -> None:
        with self.assertLogs("tg.controllers", "WARNING"):
            self.assertEqual(chat_size("30"), 0.25)

    def test_hidden_list(self) -> None:
        self.assertEqual(chat_size(25, shown=False), 0)


if __name__ == "__main__":
    unittest.main()
