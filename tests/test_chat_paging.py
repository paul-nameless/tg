import unittest
from typing import Any
from unittest.mock import MagicMock

from tg.models import ChatModel


def result(update: dict[str, Any], log: list[str], name: str) -> MagicMock:
    res = MagicMock()
    res.error = False
    res.update = update
    res.wait.side_effect = lambda *a, **k: log.append(f"wait {name}")
    return res


class ChatPagingTest(unittest.TestCase):
    def test_chats_are_requested_before_waiting(self) -> None:
        log: list[str] = []
        tg = MagicMock()
        tg.get_chats.return_value = result({"chat_ids": [1, 2, 3]}, log, "chats")

        def get_chat(chat_id: int) -> MagicMock:
            log.append(f"get {chat_id}")
            chat = {"id": chat_id, "title": str(chat_id), "positions": []}
            chat["order"] = str(10 - chat_id)
            return result(chat, log, str(chat_id))

        tg.get_chat.side_effect = get_chat
        model = ChatModel(tg)
        model.chat_ids.add(2)
        model._load_next_chats()
        self.assertEqual(log, ["wait chats", "get 1", "get 3", "wait 1", "wait 3"])
        self.assertEqual([c["id"] for c in model.chats], [1, 3])


if __name__ == "__main__":
    unittest.main()
