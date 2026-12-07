import unittest
from typing import Any
from unittest import mock

from tg.models import WINDOW, Model


def msg(msg_id: int) -> dict[str, Any]:
    return {"id": msg_id, "chat_id": 7, "content": {"@type": "messageText"}}


class WindowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = Model(mock.Mock())
        self.model.chats.chats = [{"id": 7, "last_message": {"id": 1000}}]
        self.model.current_chat = 0
        self.history: dict[int, list[int]] = {}
        self.history_mock = mock.Mock(side_effect=self.fake_history)
        self.model.msgs._history = self.history_mock
        self.model.msgs.msg_ids[7] = [1000, 999, 998]
        for msg_id in self.model.msgs.msg_ids[7]:
            self.model.msgs.msgs[7][msg_id] = msg(msg_id)

    def fake_history(self, chat_id: int, only_local: bool, **params: Any) -> list:
        start = params["from_message_id"]
        ids = range(
            start - params["offset"], start - params["offset"] - params["limit"], -1
        )
        return [msg(i) for i in ids if i <= 1000]

    def test_jump_loads_a_window_and_detaches(self) -> None:
        self.assertTrue(self.model.jump_to_msg(7, 100))
        ids = self.model.msgs.msg_ids[7]
        self.assertEqual(len(ids), WINDOW)
        self.assertEqual(ids[self.model.msgs.current_msgs[7]], 100)
        self.assertIn(7, self.model.detached)

    def test_loaded_msg_is_a_plain_jump(self) -> None:
        self.assertTrue(self.model.jump_to_msg(7, 999))
        self.history_mock.assert_not_called()
        self.assertEqual(self.model.msgs.current_msgs[7], 1)

    def test_new_msgs_wait_while_detached(self) -> None:
        self.model.jump_to_msg(7, 100)
        self.model.add_new_msg(7, msg(1001))
        self.assertNotIn(1001, self.model.msgs.msg_ids[7])

    def test_load_newer_keeps_cursor_and_reattaches_at_newest(self) -> None:
        self.model.jump_to_msg(7, 100)
        while 7 in self.model.detached:
            self.model._load_newer(7)
        ids = self.model.msgs.msg_ids[7]
        self.assertEqual(ids[0], 1000)
        self.assertEqual(ids[self.model.msgs.current_msgs[7]], 100)
        self.assertEqual(ids, sorted(ids, reverse=True))

    def test_bottom_drops_the_window(self) -> None:
        self.model.jump_to_msg(7, 100)
        self.assertTrue(self.model.jump_bottom())
        self.assertNotIn(7, self.model.detached)
        self.assertEqual(self.model.msgs.msg_ids[7], [])

    def test_stale_page_is_dropped_after_window_replace(self) -> None:
        def history(*_: Any, **__: Any) -> list:
            self.model.msgs.drop(7)
            return [msg(500)]

        self.history_mock.side_effect = history
        self.assertIsNone(self.model.msgs.load_more(7, 3, 10))
        self.assertEqual(self.model.msgs.msg_ids[7], [])

    def test_my_sent_msg_brings_back_the_newest(self) -> None:
        self.model.jump_to_msg(7, 100)
        self.model.add_new_msg(7, {**msg(1001), "is_outgoing": True})
        self.assertNotIn(7, self.model.detached)
        self.assertEqual(self.model.msgs.msg_ids[7], [1001])

    def test_held_msgs_join_when_caught_up(self) -> None:
        self.model.jump_to_msg(7, 100)
        self.model.add_new_msg(7, msg(1001))
        while 7 in self.model.detached:
            self.model._load_newer(7)
        self.assertEqual(self.model.msgs.msg_ids[7][:2], [1001, 1000])

    def test_newer_page_is_dropped_after_bottom(self) -> None:
        self.model.jump_to_msg(7, 100)

        def history(*_: Any, **__: Any) -> list:
            self.model.reattach(7)
            return [msg(200)]

        self.history_mock.side_effect = history
        self.model._load_newer(7)
        self.assertEqual(self.model.msgs.msg_ids[7], [])

    def test_no_window_while_playing_here(self) -> None:
        self.model.playing = (7, 999)
        self.assertFalse(self.model.jump_to_msg(7, 100))
        self.history_mock.assert_not_called()

    def test_window_for_a_chat_left_meanwhile_is_dropped(self) -> None:
        self.model.chats.chats.append({"id": 8})

        def history(*args: Any, **kwargs: Any) -> list:
            self.model.current_chat = 1
            return self.fake_history(*args, **kwargs)

        self.history_mock.side_effect = history
        self.assertFalse(self.model.jump_to_msg(7, 100))
        self.assertNotIn(7, self.model.detached)

    def test_bottom_works_while_a_voice_from_the_window_plays(self) -> None:
        self.model.jump_to_msg(7, 100)
        self.model.playing = (7, 100)
        self.assertTrue(self.model.jump_bottom())
        self.assertNotIn(7, self.model.detached)

    def test_held_copy_never_replaces_a_loaded_one(self) -> None:
        self.model.jump_to_msg(7, 100)
        self.model.add_new_msg(7, {**msg(990), "stale": True})
        while 7 in self.model.detached:
            self.model._load_newer(7)
        self.assertNotIn("stale", self.model.msgs.msgs[7][990])


if __name__ == "__main__":
    unittest.main()
