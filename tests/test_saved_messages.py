import unittest
from unittest.mock import MagicMock, patch

from tg import config
from tg.models import Model
from tg.views import MsgView

ME = {"id": 7, "title": "Paul", "type": {"@type": "chatTypePrivate", "user_id": 7}}
ALICE = {"id": 1, "title": "Alice", "type": {"@type": "chatTypePrivate", "user_id": 1}}


def model() -> Model:
    m = Model.__new__(Model)
    m.users = MagicMock()
    m.users.get_me.return_value = {"id": 7}
    m.users.get_status.return_value = "online"
    m.users.get_user_action.return_value = (None, None)
    return m


class SavedMessagesTest(unittest.TestCase):
    def test_chat_title(self) -> None:
        m = model()
        with patch.object(config, "SAVED_MESSAGES", "Notes"):
            self.assertEqual(m.chat_title(ME), "Notes")
            self.assertEqual(m.chat_title(ALICE), "Alice")
        with patch.object(config, "SAVED_MESSAGES", ""):
            self.assertEqual(m.chat_title(ME), "Paul")

    def test_msg_header(self) -> None:
        view = MsgView.__new__(MsgView)
        view.model = model()
        view.w = 20
        with patch.object(config, "SAVED_MESSAGES", "Notes"):
            self.assertEqual(view._msg_title(ME).strip(), "Notes")
            self.assertEqual(view._msg_title(ALICE).strip(), "Alice: online")
