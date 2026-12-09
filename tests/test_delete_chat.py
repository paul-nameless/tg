import unittest
from unittest import mock

from tests.helpers import make_controller
from tg.tdlib import ChatType


def delete_private_chat(*answers: str | None) -> bool:
    model, view, tg = mock.Mock(), mock.Mock(), mock.Mock()
    model.current_chat = 0
    model.chats.chats = [
        {
            "id": 1,
            "type": {"@type": ChatType.chatTypePrivate.name},
            "can_be_deleted_for_all_users": True,
        }
    ]
    view.status.get_input.side_effect = list(answers)
    make_controller(model=model, view=view, tg=tg).delete_chat()
    return bool(tg.delete_chat_history.call_args.kwargs["revoke"])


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
