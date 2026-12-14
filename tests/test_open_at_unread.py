import unittest
from typing import Any
from unittest import mock
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg import controllers
from tg.controllers import Controller
from tg.models import Model


def msg(msg_id: int, **fields: Any) -> dict[str, Any]:
    return {"id": msg_id, "chat_id": 7, **fields}


class FirstUnreadTest(unittest.TestCase):
    def setUp(self) -> None:
        self.chat = {
            "id": 7,
            "last_message": {"id": 1000},
            "last_read_inbox_message_id": 900,
            "unread_count": 100,
        }
        self.tg = mock.Mock()
        self.model = Model(self.tg)
        self.model.chats.chats = [self.chat]
        self.missing: set[int] = set()
        self.outgoing: set[int] = set()
        self.page = 100
        self.history = mock.Mock(side_effect=self.fake_history)
        self.model.msgs._history = self.history
        self.load([1000, 999, 998])

    def load(self, ids: list[int]) -> None:
        self.model.msgs.msg_ids[7] = ids
        self.model.msgs.msgs[7] = {i: self.make(i) for i in ids}

    def make(self, msg_id: int) -> dict[str, Any]:
        return msg(msg_id, is_outgoing=msg_id in self.outgoing)

    def fake_history(self, chat_id: int, only_local: bool, **params: Any) -> list:
        newest = (params["from_message_id"] or 1000) - (params["offset"] or 1)
        ids = range(min(newest, 1000), max(newest - params["limit"], 0), -1)
        found = [self.make(i) for i in ids if i not in self.missing]
        return found[: self.page]

    def selected(self) -> int:
        return self.model.msgs.msg_ids[7][self.model.msgs.current_msgs[7]]

    def test_loads_history_around_the_read_mark(self) -> None:
        self.assertTrue(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 901)
        self.assertIn(7, self.model.detached)

    def test_loaded_history_is_a_plain_jump(self) -> None:
        self.chat["last_read_inbox_message_id"] = 998
        self.assertTrue(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 999)
        self.history.assert_not_called()

    def test_deleted_last_read_msg(self) -> None:
        self.missing = {900, 901}
        self.assertTrue(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 902)

    def test_never_read_chat_opens_at_its_start(self) -> None:
        self.chat["last_read_inbox_message_id"] = 0
        self.missing = set(range(1, 10))
        self.assertTrue(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 10)

    def test_short_page_loads_older_down_to_the_mark(self) -> None:
        self.page = 11
        self.assertTrue(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 901)

    def test_history_starting_after_the_mark(self) -> None:
        self.missing = set(range(1, 911))
        self.assertTrue(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 911)

    def test_unreached_mark_keeps_the_newest(self) -> None:
        self.page = 3
        self.assertFalse(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 1000)

    def test_last_allowed_page_reaches_the_mark(self) -> None:
        first = [self.make(905)]
        older = [[self.make(i)] for i in range(904, 899, -1)]
        self.history.side_effect = [first, *older]
        self.assertTrue(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 901)

    def test_page_without_older_msgs_is_not_the_start(self) -> None:
        first = [self.make(i) for i in range(925, 914, -1)]
        self.history.side_effect = [first, *[[self.make(915)]] * 9]
        self.assertFalse(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 1000)

    def test_failed_older_page_keeps_the_newest(self) -> None:
        first = [self.make(i) for i in range(925, 914, -1)]
        self.history.side_effect = [first, TimeoutError]
        self.assertFalse(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 1000)

    def test_skips_my_own_msgs(self) -> None:
        self.outgoing = {901}
        self.assertTrue(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 902)

    def test_jump_itself_reads_nothing(self) -> None:
        self.model.jump_to_unread(self.chat)
        self.tg.view_messages.assert_not_called()

    def test_failed_load_keeps_the_newest(self) -> None:
        for error in (TimeoutError, RuntimeError):
            self.history.side_effect = error
            self.assertFalse(self.model.jump_to_unread(self.chat))
            self.assertEqual(self.selected(), 1000)

    def test_playing_chat_keeps_its_msgs(self) -> None:
        self.model.playing = (7, 999)
        self.assertFalse(self.model.jump_to_unread(self.chat))
        self.assertEqual(self.selected(), 1000)


class OpenChatTest(unittest.TestCase):
    def setUp(self) -> None:
        self.chat = {"id": 7, "unread_count": 3, "last_read_inbox_message_id": 900}
        self.model, self.view = MagicMock(), MagicMock()
        self.ctrl = make_controller(model=self.model, view=self.view)
        self.model.chats.chats = [self.chat]
        self.model.current_chat = 0
        self.jump = self.model.jump_to_unread

    def open(self, keys: tuple[str, ...] = ()) -> None:
        def handle(*_: Any) -> str:
            self.jump.reset_mock()
            for key in keys:
                controllers.msg_handler[key](self.ctrl, 1)
            return "BACK"

        with (
            patch.object(Controller, "handle", side_effect=handle if keys else None),
            patch.object(Controller, "msgs_chat_size", return_value=0.2),
            patch.object(Controller, "pick_chat", return_value=7),
        ):
            self.ctrl.handle_msgs()

    @patch("tg.config.OPEN_AT_UNREAD", False)
    def test_setting_off(self) -> None:
        self.open()
        self.jump.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_opening_jumps_to_unread(self) -> None:
        self.open()
        self.jump.assert_called_once_with(self.chat)

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_nothing_unread(self) -> None:
        self.chat["unread_count"] = 0
        self.open()
        self.jump.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_never_read_chat_jumps_too(self) -> None:
        self.chat["last_read_inbox_message_id"] = 0
        self.open()
        self.jump.assert_called_once_with(self.chat)

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_failed_jump_is_reported(self) -> None:
        self.jump.return_value = False
        for playing, text in (
            (False, "Can't load the first unread msg"),
            (True, "Stop the player to jump to the first unread msg"),
        ):
            self.model.is_playing.return_value = playing
            with (
                self.subTest(playing=playing),
                patch.object(Controller, "present_error") as error,
            ):
                self.open()
                error.assert_called_once_with(text)

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_switching_chats_in_the_msgs_pane_jumps_too(self) -> None:
        self.model.chats_top = 0
        self.view.mouse = (0, 0)
        self.view.chats.slot_at.return_value = 1
        for key in ("]", "[", "f", "<Mouse>"):
            with self.subTest(key):
                self.open((key,))
                self.jump.assert_called_once_with(self.chat)

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_moving_in_the_chat_list_does_not_jump(self) -> None:
        self.open()
        self.jump.reset_mock()
        with patch.object(Controller, "pick_chat", return_value=7):
            for key in ("j", "k", "f"):
                controllers.chat_handler[key](self.ctrl, 1)
        self.jump.assert_not_called()


if __name__ == "__main__":
    unittest.main()
