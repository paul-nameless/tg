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

    def jump(self) -> bool:
        if self.model.jump_to_loaded_unread(self.chat):
            return True
        return self.model.load_unread(self.chat)

    def selected(self) -> int:
        return self.model.msgs.msg_ids[7][self.model.msgs.current_msgs[7]]

    def test_loads_history_around_the_read_mark(self) -> None:
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 901)
        self.assertIn(7, self.model.detached)

    def test_loaded_history_is_a_plain_jump(self) -> None:
        self.chat["last_read_inbox_message_id"] = 998
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 999)
        self.history.assert_not_called()

    def test_deleted_last_read_msg(self) -> None:
        self.missing = {900, 901}
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 902)

    def test_never_read_chat_opens_at_its_start(self) -> None:
        self.chat["last_read_inbox_message_id"] = 0
        self.missing = set(range(1, 10))
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 10)

    def test_short_page_loads_older_down_to_the_mark(self) -> None:
        self.page = 11
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 901)

    def test_history_starting_after_the_mark(self) -> None:
        self.missing = set(range(1, 911))
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 911)

    def test_unreached_mark_keeps_the_newest(self) -> None:
        self.page = 3
        self.assertFalse(self.jump())
        self.assertEqual(self.selected(), 1000)

    def test_last_allowed_page_reaches_the_mark(self) -> None:
        first = [self.make(905)]
        older = [[self.make(i)] for i in range(904, 899, -1)]
        self.history.side_effect = [first, *older]
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 901)

    def test_page_without_older_msgs_is_not_the_start(self) -> None:
        first = [self.make(i) for i in range(925, 914, -1)]
        self.history.side_effect = [first, *[[self.make(915)]] * 9]
        self.assertFalse(self.jump())
        self.assertEqual(self.selected(), 1000)

    def test_failed_older_page_keeps_the_newest(self) -> None:
        first = [self.make(i) for i in range(925, 914, -1)]
        self.history.side_effect = [first, TimeoutError]
        self.assertFalse(self.jump())
        self.assertEqual(self.selected(), 1000)

    def test_skips_my_own_msgs(self) -> None:
        self.outgoing = {901}
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 902)

    def test_jump_itself_reads_nothing(self) -> None:
        self.jump()
        self.tg.view_messages.assert_not_called()

    def test_failed_load_keeps_the_newest(self) -> None:
        for error in (TimeoutError, RuntimeError):
            self.history.side_effect = error
            self.assertFalse(self.jump())
            self.assertEqual(self.selected(), 1000)

    def test_playing_chat_keeps_its_msgs(self) -> None:
        self.model.playing = (7, 999)
        self.assertFalse(self.jump())
        self.assertEqual(self.selected(), 1000)

    def test_unread_window_is_kept_until_reattached(self) -> None:
        self.assertTrue(self.jump())
        self.assertIn(7, self.model.unread_windows)
        self.model.shown_chat = 7
        self.model.chats.chats.append({"id": 8, "last_message": {"id": 1}})
        self.model.current_chat = 1
        self.model.history_end.add(8)
        self.model.fetch_msgs()
        self.assertIn(7, self.model.detached)
        self.model.reattach(7)
        self.assertNotIn(7, self.model.unread_windows)

    def test_bottom_of_an_unread_window_reads_the_chat(self) -> None:
        self.assertTrue(self.jump())
        self.model.jump_bottom()
        self.tg.view_messages.assert_called_once_with(7, [1000])

    def test_kept_window_holds_no_msgs_while_away(self) -> None:
        self.assertTrue(self.jump())
        self.model.shown_chat = 8
        self.model.add_new_msg(7, self.make(1001))
        self.assertNotIn(1001, self.model.held[7])

    def test_other_jumps_clear_the_unread_window(self) -> None:
        self.assertTrue(self.jump())
        self.assertTrue(self.model._show_window(7, [self.make(950)], 950))
        self.assertNotIn(7, self.model.unread_windows)

    def test_reading_with_r_goes_to_the_newest_msg(self) -> None:
        ctrl = make_controller(model=self.model, tg=self.tg)
        self.assertTrue(self.jump())
        with patch.object(Controller, "render"):
            ctrl.read_msgs()
        self.assertNotIn(7, self.model.detached)
        self.load([1000, 999, 998])
        self.model.msgs.current_msgs[7] = 2
        with patch.object(Controller, "render"):
            ctrl.read_msgs()
        self.assertEqual(self.model.msgs.current_msgs[7], 0)

    def test_only_the_newest_msg_jumps_again(self) -> None:
        self.assertFalse(self.model.scrolled_back(7))
        self.model.add_new_msg(7, self.make(1001))
        self.assertFalse(self.model.scrolled_back(7))
        self.model.msgs.current_msgs[7] = 2
        self.assertTrue(self.model.scrolled_back(7))
        self.model.msgs.current_msgs[7] = 0
        self.model.detached.add(7)
        self.assertTrue(self.model.scrolled_back(7))
        self.model.msgs.msg_ids[7] = []
        self.assertFalse(self.model.scrolled_back(7))

    def test_the_jumps_own_place_is_not_scrolled_back(self) -> None:
        self.load([1000, 999, 998, 901, 900])
        self.assertTrue(self.jump())
        self.assertEqual(self.selected(), 901)
        self.assertFalse(self.model.scrolled_back(7))
        self.model.add_new_msg(7, self.make(1001))
        self.assertFalse(self.model.scrolled_back(7))
        self.model.msgs.current_msgs[7] += 1
        self.assertTrue(self.model.scrolled_back(7))


class OpenChatTest(unittest.TestCase):
    def setUp(self) -> None:
        self.chat = {"id": 7, "unread_count": 3, "last_read_inbox_message_id": 900}
        self.model, self.view = MagicMock(), MagicMock()
        self.ctrl = make_controller(model=self.model, view=self.view)
        self.model.chats.chats = [self.chat]
        self.model.msgs.current_msgs = {7: 0}
        self.model.current_chat = 0
        self.model.current_chat_id = 7
        self.model.is_playing.return_value = False
        self.model.jump_to_loaded_unread.return_value = False
        self.model.scrolled_back.return_value = False
        thread = patch.object(controllers, "Thread")
        self.thread = thread.start()
        self.addCleanup(thread.stop)
        delay = patch.object(controllers, "UNREAD_DELAY", 0)
        delay.start()
        self.addCleanup(delay.stop)
        self.render = MagicMock()
        self.error = MagicMock()
        self.ctrl.render_msgs = self.render
        self.ctrl.present_error = self.error

    def open(self) -> None:
        with (
            patch.object(Controller, "handle"),
            patch.object(Controller, "msgs_chat_size", return_value=0.2),
        ):
            self.ctrl.handle_msgs()

    def run_load(self) -> None:
        kwargs = self.thread.call_args.kwargs
        kwargs["target"](*kwargs["args"])

    @patch("tg.config.OPEN_AT_UNREAD", False)
    def test_setting_off(self) -> None:
        self.open()
        self.model.jump_to_loaded_unread.assert_not_called()
        self.thread.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_scrolled_up_keeps_its_place(self) -> None:
        self.model.scrolled_back.return_value = True
        self.open()
        self.model.jump_to_loaded_unread.assert_not_called()
        self.thread.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_loaded_unread_jumps_at_once(self) -> None:
        self.model.jump_to_loaded_unread.return_value = True
        self.open()
        self.model.jump_to_loaded_unread.assert_called_once_with(self.chat)
        self.thread.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_loads_in_the_background(self) -> None:
        self.model.load_unread.return_value = True
        self.open()
        self.model.load_unread.assert_not_called()
        self.run_load()
        self.assertEqual(self.model.load_unread.call_args.args[0], self.chat)
        self.render.assert_called_once_with()
        self.assertEqual(self.ctrl.unread_loading, set())

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_one_load_per_chat_at_a_time(self) -> None:
        self.open()
        self.open()
        self.thread.assert_called_once()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_skips_a_chat_left_before_loading(self) -> None:
        self.open()
        self.model.current_chat_id = 8
        self.run_load()
        self.model.load_unread.assert_not_called()
        self.error.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_failed_load_is_reported(self) -> None:
        self.model.load_unread.return_value = False
        self.open()
        self.run_load()
        self.error.assert_called_once_with("Can't load the first unread msg")

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_read_chat_drops_its_kept_window(self) -> None:
        self.chat["unread_count"] = 0
        self.model.unread_windows = {7}
        self.open()
        self.model.reattach.assert_called_once_with(7)
        self.model.reattach.reset_mock()
        self.model.is_playing.return_value = True
        self.open()
        self.model.reattach.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_opening_during_a_browse_load_reports_errors(self) -> None:
        self.model.load_unread.return_value = False
        with patch.object(Controller, "render"):
            self.ctrl.show_chat()
        self.open()
        self.thread.assert_called_once()
        self.run_load()
        self.error.assert_called_once_with("Can't load the first unread msg")

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_browsing_hides_errors(self) -> None:
        self.model.load_unread.return_value = False
        self.ctrl.show_chat = Controller.show_chat.__get__(self.ctrl)
        with patch.object(Controller, "render"):
            self.ctrl.show_chat()
        self.run_load()
        self.error.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_load_is_dropped_after_the_user_moves_or_reads(self) -> None:
        self.open()
        unchanged = None

        def load(chat: dict[str, Any], check: Any) -> bool:
            nonlocal unchanged
            unchanged = check
            return False

        self.model.load_unread.side_effect = load
        self.run_load()
        assert unchanged is not None
        self.assertTrue(unchanged())
        self.model.msgs.current_msgs[7] = 3
        self.assertFalse(unchanged())
        self.model.msgs.current_msgs[7] = 0
        self.chat["last_read_inbox_message_id"] = 1000
        self.assertFalse(unchanged())

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_nothing_unread_or_playing(self) -> None:
        self.chat["unread_count"] = 0
        self.open()
        self.chat["unread_count"] = 3
        self.model.is_playing.return_value = True
        self.open()
        self.model.jump_to_loaded_unread.assert_not_called()
        self.thread.assert_not_called()

    @patch("tg.config.OPEN_AT_UNREAD", True)
    def test_every_chat_switch_jumps(self) -> None:
        self.model.chats_top = 0
        self.view.mouse = (0, 0)
        self.view.chats.slot_at.return_value = 1
        self.model.chats.next_found_chat.return_value = 7
        handlers = [
            (controllers.chat_handler, key) for key in ("j", "k", "g", "n", "N", "f")
        ] + [(controllers.msg_handler, key) for key in ("]", "[", "<Mouse>")]
        for handler, key in handlers:
            with (
                self.subTest(key),
                patch.object(Controller, "pick_chat", return_value=7),
                patch.object(Controller, "render"),
            ):
                self.model.jump_to_loaded_unread.reset_mock()
                self.ctrl.unread_loading.clear()
                handler[key](self.ctrl, 1)
                self.model.jump_to_loaded_unread.assert_called_once_with(self.chat)


if __name__ == "__main__":
    unittest.main()
