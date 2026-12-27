import unittest
from typing import Any
from unittest import mock

from tests.helpers import make_controller
from tg.tdlib import ChatType

CHANNEL = {"@type": ChatType.chatTypeSupergroup.name, "is_channel": True}
PRIVATE = {"@type": ChatType.chatTypePrivate.name}


def delete_chat(chat_type: dict[str, Any], *answers: str | None) -> mock.Mock:
    model, view, tg = mock.Mock(), mock.Mock(), mock.Mock()
    model.current_chat = 0
    model.chats.chats = [
        {"id": 1, "type": chat_type, "can_be_deleted_for_all_users": True}
    ]
    view.status.get_input.side_effect = list(answers)
    make_controller(model=model, view=view, tg=tg).delete_chat()
    return tg


def delete_private_chat(*answers: str | None) -> bool:
    tg = delete_chat(PRIVATE, *answers)
    return bool(tg.delete_chat_history.call_args.kwargs["revoke"])


class DeleteChatConfirmTest(unittest.TestCase):
    def test_anything_but_yes_keeps_the_chat(self) -> None:
        for chat_type in (PRIVATE, CHANNEL):
            for answer in (None, "", " ", "n", "N", "т", "no", "нет", "nn", "q"):
                with self.subTest(chat_type=chat_type, answer=answer):
                    tg = delete_chat(chat_type, answer, "")
                    tg.leave_chat.assert_not_called()
                    tg.delete_chat_history.assert_not_called()

    def test_yes_leaves_channel(self) -> None:
        for answer in ("y", "Y", " y", "н"):
            with self.subTest(answer=answer):
                tg = delete_chat(CHANNEL, answer)
                tg.leave_chat.assert_called_once_with(1)
                tg.delete_chat_history.assert_called_once()


class DeleteChatRevokeTest(unittest.TestCase):
    def test_default_and_no_keep_messages_for_others(self) -> None:
        self.assertFalse(delete_private_chat("y", ""))
        self.assertFalse(delete_private_chat("y", "n"))
        self.assertFalse(delete_private_chat("y", " "))

    def test_yes_deletes_for_all(self) -> None:
        self.assertTrue(delete_private_chat("y", "y"))
        self.assertTrue(delete_private_chat("y", "Y"))


if __name__ == "__main__":
    unittest.main()
