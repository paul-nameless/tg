import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tg import models, update_handlers
from tg.models import KEEP_MAX, KEEP_MSGS, KEEP_OLDER, Model

CHAT = 5
OTHER = 6


def msg(msg_id: int, chat_id: int = CHAT) -> dict[str, Any]:
    return {"id": msg_id, "chat_id": chat_id, "content": {"@type": "messageText"}}


def history(local: list[int]) -> Any:
    def get_chat_history(chat_id: int, only_local: bool = False, **params: Any) -> Any:
        start = params.get("from_message_id")
        ids = [i for i in local if start is None or i < start]
        res = MagicMock()
        res.error = False
        res.update = {"messages": [msg(i, chat_id) for i in ids[: params["limit"]]]}
        return res

    return get_chat_history


def model_on(chat_id: int, local: list[int] | None = None) -> Model:
    tg = MagicMock()
    tg.get_chat_history.side_effect = history(local or [])
    model = Model(tg)
    model.chats.id_by_index = MagicMock(return_value=chat_id)
    return model


def load(model: Model, chat_id: int, count: int) -> None:
    for msg_id in range(1, count + 1):
        model.msgs.add_message(chat_id, msg(msg_id, chat_id))


def show(model: Model, chat_id: int) -> list[tuple[int, dict[str, Any]]]:
    model.chats.id_by_index = MagicMock(return_value=chat_id)
    cursor = model.msgs.current_msgs[chat_id]
    with patch("tg.models.Thread"):
        return model.fetch_msgs(cursor, page_size=10, msgs_left_scroll_threshold=2)


class TrimTest(unittest.TestCase):
    def test_leaving_chat_keeps_newest(self) -> None:
        model = model_on(CHAT)
        load(model, CHAT, 300)
        show(model, CHAT)
        model.history_end.add(CHAT)
        model.local_end[CHAT] = 300
        show(model, OTHER)
        self.assertEqual(len(model.msgs.msg_ids[CHAT]), KEEP_MSGS)
        self.assertEqual(model.msgs.msg_ids[CHAT][0], 300)
        self.assertEqual(len(model.msgs.msgs[CHAT]), KEEP_MSGS)
        self.assertNotIn(CHAT, model.history_end)
        self.assertNotIn(CHAT, model.local_end)

    def test_cursor_far_back_stays_on_its_message(self) -> None:
        model = model_on(CHAT)
        load(model, CHAT, 300)
        show(model, CHAT)
        model.msgs.current_msgs[CHAT] = 204
        selected = model.msgs.msg_ids[CHAT][204]
        show(model, OTHER)
        self.assertEqual(len(model.msgs.msg_ids[CHAT]), 204 + KEEP_OLDER)
        msgs = show(model, CHAT)
        self.assertEqual(model.msgs.current_msgs[CHAT], 204)
        self.assertEqual(model.msgs.msg_ids[CHAT][204], selected)
        self.assertIn(204, [i for i, _ in msgs])

    def test_scrolling_back_past_cut_reloads_locally(self) -> None:
        model = model_on(CHAT, local=list(range(300, 0, -1)))
        load(model, CHAT, 300)
        show(model, CHAT)
        show(model, OTHER)
        model.msgs.current_msgs[CHAT] = KEEP_MSGS - 1
        msgs = show(model, CHAT)
        self.assertGreater(len(model.msgs.msg_ids[CHAT]), KEEP_MSGS)
        self.assertEqual(
            model.msgs.msg_ids[CHAT], sorted(model.msgs.msg_ids[CHAT], reverse=True)
        )
        self.assertEqual(
            len(set(model.msgs.msg_ids[CHAT])), len(model.msgs.msg_ids[CHAT])
        )
        self.assertIn(KEEP_MSGS - 1, [i for i, _ in msgs])

    def test_short_chat_keeps_history_end(self) -> None:
        model = model_on(CHAT)
        load(model, CHAT, 20)
        show(model, CHAT)
        model.history_end.add(CHAT)
        show(model, OTHER)
        self.assertEqual(len(model.msgs.msg_ids[CHAT]), 20)
        self.assertIn(CHAT, model.history_end)

    def test_skips_loading_and_playing_chats(self) -> None:
        for setup in (
            lambda m: m.loading.add(CHAT),
            lambda m: setattr(m, "playing", (CHAT, 1)),
            lambda m: setattr(m, "pending_play", (CHAT, 1)),
        ):
            model = model_on(CHAT)
            load(model, CHAT, 300)
            show(model, CHAT)
            setup(model)
            show(model, OTHER)
            self.assertEqual(len(model.msgs.msg_ids[CHAT]), 300)

    def test_load_finishing_after_leaving_trims(self) -> None:
        model = model_on(CHAT)
        load(model, CHAT, 300)
        show(model, CHAT)
        model.loading.add(CHAT)
        show(model, OTHER)
        self.assertEqual(len(model.msgs.msg_ids[CHAT]), 300)
        with patch.object(models, "SERVER_LOAD_DELAY", 0):
            model._load_from_server(CHAT, 0, 10)
        self.assertEqual(len(model.msgs.msg_ids[CHAT]), KEEP_MSGS)

    def test_leaving_drops_reply_previews(self) -> None:
        model = model_on(CHAT)
        load(model, CHAT, 300)
        model.msgs.replies[(CHAT, 1)] = msg(1)
        model.msgs.replies[(OTHER, 1)] = msg(1, OTHER)
        show(model, CHAT)
        show(model, OTHER)
        self.assertEqual(list(model.msgs.replies), [(OTHER, 1)])


class NewMessageTest(unittest.TestCase):
    def controller(self, model: Model) -> MagicMock:
        controller = MagicMock()
        controller.model = model
        return controller

    def new_message(self, model: Model, message: dict[str, Any]) -> None:
        with patch.object(update_handlers, "max_download_size", 0):
            update_handlers.update_new_message(
                self.controller(model), {"message": message}
            )

    def test_unopened_chat_does_not_store(self) -> None:
        model = model_on(OTHER)
        model.history_end.add(CHAT)
        model.local_end[CHAT] = 0
        self.new_message(model, msg(1))
        self.assertFalse(model.msgs.msg_ids.get(CHAT))
        self.assertFalse(model.msgs.msgs.get(CHAT))
        self.assertNotIn(CHAT, model.history_end)
        self.assertNotIn(CHAT, model.local_end)

    def test_loaded_chat_stores(self) -> None:
        model = model_on(OTHER)
        load(model, CHAT, 3)
        self.new_message(model, msg(4))
        self.assertEqual(model.msgs.msg_ids[CHAT][0], 4)

    def test_current_empty_chat_stores(self) -> None:
        model = model_on(CHAT)
        self.new_message(model, msg(1))
        self.assertEqual(model.msgs.msg_ids[CHAT], [1])

    def test_send_succeeded_in_unopened_chat_does_not_store(self) -> None:
        model = model_on(OTHER)
        update_handlers.update_message_send_succeeded(
            self.controller(model), {"message": msg(2), "old_message_id": 1}
        )
        self.assertFalse(model.msgs.msgs.get(CHAT))

    def test_finished_download_of_unstored_message_is_forgotten(self) -> None:
        model = model_on(OTHER)
        model.downloads[7] = (CHAT, 1)
        controller = self.controller(model)
        file = {"id": 7, "local": {"is_downloading_completed": False}}
        update_handlers.update_file(controller, {"file": file})
        self.assertIn(7, model.downloads)
        file["local"]["is_downloading_completed"] = True
        update_handlers.update_file(controller, {"file": file})
        self.assertNotIn(7, model.downloads)

    def test_new_messages_trim_chat_in_background(self) -> None:
        model = model_on(OTHER)
        load(model, CHAT, 50)
        for msg_id in range(51, 51 + 2 * KEEP_MSGS):
            self.new_message(model, msg(msg_id))
        self.assertLessEqual(len(model.msgs.msg_ids[CHAT]), 2 * KEEP_MSGS)
        self.assertEqual(model.msgs.msg_ids[CHAT][0], 50 + 2 * KEEP_MSGS)

    def test_cursor_drifting_in_background_is_dropped_past_cap(self) -> None:
        model = model_on(OTHER)
        load(model, CHAT, 300)
        model.msgs.current_msgs[CHAT] = 1
        first = 301
        for msg_id in range(first, first + KEEP_MAX):
            self.new_message(model, msg(msg_id))
        self.assertLessEqual(len(model.msgs.msg_ids[CHAT]), KEEP_MAX + 2 * KEEP_MSGS)
        self.assertLess(model.msgs.current_msgs[CHAT], len(model.msgs.msg_ids[CHAT]))

    def test_cursor_kept_until_cap(self) -> None:
        model = model_on(OTHER)
        load(model, CHAT, 300)
        model.msgs.current_msgs[CHAT] = 204
        selected = model.msgs.msg_ids[CHAT][204]
        for msg_id in range(301, 501):
            self.new_message(model, msg(msg_id))
        cursor = model.msgs.current_msgs[CHAT]
        self.assertEqual(model.msgs.msg_ids[CHAT][cursor], selected)

    def test_new_messages_trim_open_chat(self) -> None:
        model = model_on(CHAT)
        load(model, CHAT, 50)
        for msg_id in range(51, 51 + 2 * KEEP_MSGS):
            self.new_message(model, msg(msg_id))
        self.assertLessEqual(len(model.msgs.msg_ids[CHAT]), 2 * KEEP_MSGS)
        self.assertEqual(model.msgs.current_msgs[CHAT], 0)

    def test_loading_chat_stores(self) -> None:
        model = model_on(OTHER)
        model.loading.add(CHAT)
        self.new_message(model, msg(1))
        self.assertEqual(model.msgs.msg_ids[CHAT], [1])

    def test_open_chat_scrolled_back_is_not_trimmed(self) -> None:
        model = model_on(CHAT)
        load(model, CHAT, 300)
        model.msgs.current_msgs[CHAT] = KEEP_OLDER
        for msg_id in range(301, 301 + 2 * KEEP_MSGS):
            self.new_message(model, msg(msg_id))
        self.assertEqual(len(model.msgs.msg_ids[CHAT]), 300 + 2 * KEEP_MSGS)

    def test_new_message_keeps_reply_previews(self) -> None:
        model = model_on(CHAT)
        load(model, CHAT, 3)
        model.msgs.replies[(CHAT, 1)] = msg(1)
        self.new_message(model, msg(4))
        self.assertIn((CHAT, 1), model.msgs.replies)

    def test_local_load_blocks_trim(self) -> None:
        tg = MagicMock()
        model = Model(tg)
        seen = []

        def get_chat_history(*args: Any, **kwargs: Any) -> Any:
            seen.append(CHAT in model.loading)
            return history([])(*args, **kwargs)

        tg.get_chat_history.side_effect = get_chat_history
        show(model, CHAT)
        self.assertTrue(seen and all(seen))


if __name__ == "__main__":
    unittest.main()
