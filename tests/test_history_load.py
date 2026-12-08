import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tg import models
from tg.controllers import Controller
from tg.models import Model


def msg(msg_id: int) -> dict[str, Any]:
    return {"id": msg_id, "chat_id": 5}


def result(messages: list[dict[str, Any]] | None, timeout: bool = False) -> MagicMock:
    res = MagicMock()
    res.error = False
    res.update = {"messages": messages or []}
    if timeout:
        res.wait.side_effect = TimeoutError
    return res


class FakeHistory:
    def __init__(self, local: list[int], server: list[int]) -> None:
        self.local = local
        self.server = server
        self.calls: list[dict[str, Any]] = []

    def __call__(self, chat_id: int, only_local: bool = False, **params: Any) -> Any:
        self.calls.append({"only_local": only_local, **params})
        ids = self.local if only_local else self.server
        start = params.get("from_message_id")
        ids = [i for i in ids if start is None or i < start]
        return result([msg(i) for i in ids[: params.get("limit", 10)]])


def model_with(history: FakeHistory) -> tuple[Model, MagicMock]:
    tg = MagicMock()
    tg.get_chat_history.side_effect = history
    model = Model(tg)
    model.chats.id_by_index = MagicMock(return_value=5)
    loaded = MagicMock()
    model.on_msgs_loaded = loaded
    return model, loaded


class HistoryLoadTest(unittest.TestCase):
    def test_draw_uses_local_and_loads_server_in_background(self) -> None:
        history = FakeHistory(local=[30, 29], server=list(range(28, 0, -1)))
        model, loaded = model_with(history)
        with patch("tg.models.Thread") as thread:
            msgs = model.fetch_msgs(0, page_size=10, msgs_left_scroll_threshold=2)
        self.assertEqual([m["id"] for _, m in msgs], [30, 29])
        self.assertTrue(all(call["only_local"] for call in history.calls))
        thread.assert_called_once()
        self.assertIn(5, model.loading)

        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(*thread.call_args.kwargs["args"])
        self.assertFalse(history.calls[-1]["only_local"])
        self.assertGreater(len(model.msgs.msg_ids[5]), 2)
        loaded.assert_called_once()
        self.assertNotIn(5, model.loading)

    def test_no_history_requests_while_loading(self) -> None:
        history = FakeHistory(local=[30], server=[])
        model, _loaded = model_with(history)
        model.loading.add(5)
        with patch("tg.models.Thread") as thread:
            model.fetch_msgs(current_position=0, page_size=10)
        self.assertEqual(history.calls, [])
        thread.assert_not_called()

    def test_skip_server_when_cursor_moved_on(self) -> None:
        history = FakeHistory(local=[], server=[3, 2, 1])
        model, _loaded = model_with(history)
        model.loading.add(5)
        model.chats.id_by_index = MagicMock(return_value=6)
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(5, 0, 10)
        self.assertEqual(history.calls, [])
        self.assertNotIn(5, model.loading)

    def test_nothing_new_redraws_only_at_the_end(self) -> None:
        history = FakeHistory(local=[], server=[])
        model, loaded = model_with(history)
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(5, 0, 10)
            model._load_from_server(5, 0, 10)
        loaded.assert_called_once()

    def test_timeout_gives_up_and_frees_the_chat(self) -> None:
        tg = MagicMock()
        tg.get_chat_history.return_value = result(None, timeout=True)
        model = Model(tg)
        model.chats.id_by_index = MagicMock(return_value=5)
        loaded = MagicMock()
        model.on_msgs_loaded = loaded
        model.loading.add(5)
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(5, 0, 10)
        self.assertNotIn(5, model.loading)
        loaded.assert_not_called()

    def test_chat_with_no_older_messages_stops_loading(self) -> None:
        history = FakeHistory(local=[3, 2, 1], server=[3, 2, 1])
        model, _ = model_with(history)
        model.msgs.fetch_msgs(5, offset=0, limit=10, only_local=True)
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(5, 0, 10)
        self.assertIn(5, model.history_end)
        with patch("tg.models.Thread") as thread:
            model.fetch_msgs(0, page_size=10, msgs_left_scroll_threshold=2)
        thread.assert_not_called()

    def test_render_skips_local_history_when_nothing_older(self) -> None:
        history = FakeHistory(local=[3, 2, 1], server=[])
        model, _ = model_with(history)
        model.retry_at[5] = float("inf")
        for _ in range(2):
            model.fetch_msgs(0, page_size=10, msgs_left_scroll_threshold=2)
        calls = len(history.calls)
        for _ in range(3):
            model.fetch_msgs(0, page_size=10, msgs_left_scroll_threshold=2)
        self.assertEqual(len(history.calls), calls)
        model.msgs.add_message(5, msg(4))
        model.fetch_msgs(0, page_size=10, msgs_left_scroll_threshold=2)
        self.assertGreater(len(history.calls), calls)

    def test_render_skips_local_history_at_end_of_history(self) -> None:
        history = FakeHistory(local=[3, 2, 1], server=[])
        model, _ = model_with(history)
        model.history_end.add(5)
        model.fetch_msgs(0, page_size=10, msgs_left_scroll_threshold=2)
        self.assertEqual(history.calls, [])

    def test_messages_arriving_during_wait_are_not_end_of_history(self) -> None:
        history = FakeHistory(local=[], server=[3, 2, 1])
        model, _ = model_with(history)
        for i in range(20, 30):
            model.msgs.add_message(5, msg(i))
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(5, 0, 10)
        self.assertEqual(history.calls, [])
        self.assertNotIn(5, model.history_end)

    def test_server_error_waits_before_retrying(self) -> None:
        tg = MagicMock()
        tg.get_chat_history.return_value = result(None)
        tg.get_chat_history.return_value.error = True
        model = Model(tg)
        model.chats.id_by_index = MagicMock(return_value=5)
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(5, 0, 10)
        self.assertNotIn(5, model.history_end)
        with patch("tg.models.Thread") as thread:
            model.fetch_msgs(0, page_size=10, msgs_left_scroll_threshold=2)
        thread.assert_not_called()

    def test_failed_load_redraws_after_retry_delay(self) -> None:
        tg = MagicMock()
        tg.get_chat_history.return_value = result(None, timeout=True)
        model = Model(tg)
        model.chats.id_by_index = MagicMock(return_value=5)
        with (
            patch.object(models, "SERVER_LOAD_DELAY", 0),
            patch("tg.models.Timer") as timer,
        ):
            model._load_from_server(5, 0, 10)
        timer.assert_called_once()
        self.assertEqual(timer.call_args.args[0], models.RETRY_DELAY)
        timer.return_value.start.assert_called_once()

    def test_timeout_is_not_end_of_history(self) -> None:
        tg = MagicMock()
        tg.get_chat_history.return_value = result(None, timeout=True)
        model = Model(tg)
        model.chats.id_by_index = MagicMock(return_value=5)
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(5, 0, 10)
        self.assertNotIn(5, model.history_end)

    def test_redraw_comes_after_loading_is_cleared(self) -> None:
        history = FakeHistory(local=[], server=[3, 2, 1])
        model, _ = model_with(history)
        model.loading.add(5)
        seen: list[bool] = []
        model.on_msgs_loaded = lambda: seen.append(5 in model.loading)
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(5, 0, 10)
        self.assertEqual(seen, [False])

    def test_reply_loads_in_background_once(self) -> None:
        tg = MagicMock()
        tg.get_message.return_value = result(None)
        tg.get_message.return_value.update = msg(7)
        model = Model(tg)
        loaded = MagicMock()
        model.on_msgs_loaded = loaded
        with patch("tg.models.Thread") as thread:
            self.assertIsNone(model.msgs.reply_message(5, 7))
            self.assertIsNone(model.msgs.reply_message(5, 7))
        thread.assert_called_once()
        model.msgs._fetch_reply(5, 7)
        loaded.assert_called_once()
        self.assertEqual(model.msgs.reply_message(5, 7), msg(7))
        self.assertEqual(tg.get_message.call_count, 1)

    def test_missing_reply_only_hides_that_chat(self) -> None:
        tg = MagicMock()
        tg.get_message.return_value = result(None)
        tg.get_message.return_value.error = True
        model = Model(tg)
        model.msgs._fetch_reply(5, 7)
        with patch("tg.models.Thread") as thread:
            self.assertIsNone(model.msgs.reply_message(5, 7))
            thread.assert_not_called()
            model.msgs.reply_message(6, 7)
            thread.assert_called_once()

    def test_reply_preview_follows_edits_and_deletes(self) -> None:
        model = Model(MagicMock())
        model.msgs.replies[(5, 7)] = msg(7)
        model.msgs.update_msg(5, 7, content={"edited": True})
        self.assertEqual(model.msgs.replies[(5, 7)]["content"], {"edited": True})
        model.msgs.remove_messages(5, [7])
        self.assertNotIn((5, 7), model.msgs.replies)

    def test_empty_reply_stops_retries(self) -> None:
        history = FakeHistory(local=[], server=[9])
        model, _loaded = model_with(history)
        model.msgs.fetch_msgs(5, offset=0, limit=10)
        self.assertEqual(len(history.calls), 2)

    def test_same_message_is_added_once(self) -> None:
        model, _loaded = model_with(FakeHistory(local=[], server=[]))
        model.msgs.add_message(5, msg(1))
        model.msgs.add_message(5, msg(1) | {"edited": True})
        self.assertEqual(model.msgs.msg_ids[5], [1])
        self.assertTrue(model.msgs.msgs[5][1]["edited"])


class PrevMsgTest(unittest.TestCase):
    def test_k_at_oldest_loaded_msg_still_redraws(self) -> None:
        controller = Controller.__new__(Controller)
        mocks = MagicMock()
        controller.model = mocks.model
        mocks.model.prev_msg.return_value = False
        with patch.object(Controller, "render_msgs") as render:
            controller.prev_msg()
        render.assert_called_once()


if __name__ == "__main__":
    unittest.main()
