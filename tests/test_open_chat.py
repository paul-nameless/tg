import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg.models import Model
from tg.update_handlers import update_delete_messages


def msg(msg_id: int, **fields: Any) -> dict[str, Any]:
    return {"id": msg_id, "chat_id": 5, **fields}


def answer(messages: list[Any], error: bool = False) -> MagicMock:
    res = MagicMock()
    res.error = error
    res.update = {"messages": messages}
    return res


def model_with_msgs(*ids: int) -> tuple[Model, MagicMock, MagicMock]:
    tg = MagicMock()
    model = Model(tg)
    model.msgs.replace(5, [msg(i) for i in ids], ids[0])
    loaded = MagicMock()
    model.on_msgs_loaded = loaded
    return model, tg, loaded


def run_threads(model: Model, chat_id: int) -> None:
    with patch("tg.models.Thread") as thread:
        model.open_chat(chat_id)
    for call in thread.call_args_list:
        call.kwargs["target"](*call.kwargs["args"])


class OpenChatTest(unittest.TestCase):
    def test_showing_another_chat_closes_the_open_one(self) -> None:
        tg = MagicMock()
        model = Model(tg)
        with patch("tg.models.Timer"):
            model.shown_chat = 5
            model.show_chat(5)
            model.open_chat(5)
            model.shown_chat = 7
            model.show_chat(7)
        tg.open_chat.assert_called_once_with(5)
        tg.close_chat.assert_called_once_with(5)
        self.assertIsNone(model.opened)

    def test_chat_left_before_the_delay_is_not_opened(self) -> None:
        tg = MagicMock()
        model = Model(tg)
        model.shown_chat = 7
        model.open_chat(5)
        tg.open_chat.assert_not_called()
        self.assertIsNone(model.opened)

    def test_late_open_closes_the_chat_left_open(self) -> None:
        tg = MagicMock()
        model = Model(tg)
        model.opened = 7
        model.shown_chat = 5
        model.open_chat(5)
        tg.close_chat.assert_called_once_with(7)
        self.assertEqual(model.opened, 5)

    def test_opening_twice_opens_once(self) -> None:
        tg = MagicMock()
        model = Model(tg)
        model.shown_chat = 5
        model.open_chat(5)
        model.open_chat(5)
        tg.open_chat.assert_called_once_with(5)


class StaleMsgsTest(unittest.TestCase):
    def test_unloaded_msg_is_refreshed_when_its_chat_opens(self) -> None:
        model, tg, loaded = model_with_msgs(3, 2, 1)
        old = model.msgs.msgs[5][2]
        model.on_unloaded(5, [2, 99])
        self.assertEqual(model.stale[5], {2})
        heart = {"reactions": [{"type": {"emoji": "❤"}}]}
        tg.get_messages.return_value = answer([msg(2, interaction_info=heart)])
        model.shown_chat = 5
        run_threads(model, 5)
        tg.get_messages.assert_called_once_with(5, [2])
        self.assertIs(model.msgs.msgs[5][2], old)
        self.assertEqual(old["interaction_info"], heart)
        self.assertEqual(model.msgs.msg_ids[5], [3, 2, 1])
        loaded.assert_called_once()
        self.assertNotIn(5, model.stale)

    def test_msg_gone_on_refresh_is_removed(self) -> None:
        model, tg, _loaded = model_with_msgs(3, 2, 1)
        model.on_unloaded(5, [1, 2])
        tg.get_messages.return_value = answer([None, msg(2)])
        model.shown_chat = 5
        run_threads(model, 5)
        self.assertEqual(model.msgs.msg_ids[5], [3, 2])

    def test_failed_refresh_stays_stale_and_retries(self) -> None:
        model, tg, _loaded = model_with_msgs(3, 2)
        model.on_unloaded(5, [2])
        tg.get_messages.return_value = answer([], error=True)
        model.shown_chat = 5
        with patch("tg.models.Timer") as timer:
            run_threads(model, 5)
        self.assertEqual(model.stale[5], {2})
        self.assertIn("id", model.msgs.msgs[5][2])
        tg.get_messages.return_value = answer([msg(2, edited=True)])
        with patch("tg.models.Thread") as thread:
            timer.call_args.args[1](*timer.call_args.kwargs["args"])
        call = thread.call_args
        call.kwargs["target"](*call.kwargs["args"])
        self.assertTrue(model.msgs.msgs[5][2]["edited"])
        self.assertNotIn(5, model.stale)

    def test_refresh_drops_fields_the_msg_lost(self) -> None:
        model, tg, _loaded = model_with_msgs(3, 2)
        model.msgs.msgs[5][2]["interaction_info"] = {"reactions": []}
        model.on_unloaded(5, [2])
        tg.get_messages.return_value = answer([msg(2)])
        model.shown_chat = 5
        run_threads(model, 5)
        self.assertEqual(model.msgs.msgs[5][2], msg(2))

    def test_reloaded_chat_ignores_the_old_refresh(self) -> None:
        model, tg, _loaded = model_with_msgs(3, 2)
        model.on_unloaded(5, [2])
        model.shown_chat = 5
        with patch("tg.models.Thread") as thread:
            model.open_chat(5)
        model.msgs.replace(5, [msg(3), msg(2, fresh=True)], 3)
        tg.get_messages.return_value = answer([msg(2)])
        call = thread.call_args
        call.kwargs["target"](*call.kwargs["args"])
        self.assertTrue(model.msgs.msgs[5][2]["fresh"])

    def test_unload_in_the_open_chat_refreshes_at_once(self) -> None:
        model, _tg, _loaded = model_with_msgs(3, 2)
        model.opened = 5
        with patch("tg.models.Thread") as thread:
            model.on_unloaded(5, [2])
        thread.assert_called_once()


class DeleteUpdateTest(unittest.TestCase):
    def test_unload_from_cache_keeps_the_msg(self) -> None:
        model = MagicMock()
        ctrl = make_controller(model=model)
        update = {
            "chat_id": 5,
            "message_ids": [2],
            "is_permanent": False,
            "from_cache": True,
        }
        update_delete_messages(ctrl, update)
        model.on_unloaded.assert_called_once_with(5, [2])
        model.msgs.remove_messages.assert_not_called()
