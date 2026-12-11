import unittest
from collections import defaultdict
from typing import Any
from unittest import mock

from tests.helpers import make_controller
from tg import controllers, views
from tg.controllers import Controller
from tg.models import Model


def model_with(pinned: dict[str, Any] | None) -> tuple[Model, mock.Mock]:
    model = Model.__new__(Model)
    model.pinned = {}
    model.pinned_gen = defaultdict(int)
    model.tg = mock.Mock()
    result = model.tg.get_chat_pinned_message.return_value
    result.error = pinned is None
    result.update = pinned
    loaded = mock.Mock()
    model.on_msgs_loaded = loaded
    return model, loaded


class PinnedModelTest(unittest.TestCase):
    def test_loads_once_and_redraws(self) -> None:
        model, loaded = model_with({"id": 5})
        with mock.patch("tg.models.Thread") as thread:
            self.assertIsNone(model.pinned_msg(7))
            self.assertIsNone(model.pinned_msg(7))
        thread.assert_called_once()
        model._load_pinned(7, 0)
        self.assertEqual(model.pinned_msg(7), {"id": 5})
        loaded.assert_called_once()

    def test_no_pinned_msg_stays_empty(self) -> None:
        model, loaded = model_with(None)
        model.pinned[7] = None
        model._load_pinned(7, 0)
        self.assertIsNone(model.pinned[7])
        loaded.assert_not_called()

    def test_forget_only_matching_msg(self) -> None:
        model, _ = model_with(None)
        model.pinned = {7: {"id": 5}}
        model.forget_pinned(7, 6)
        self.assertIn(7, model.pinned)
        model.forget_pinned(7, 5)
        self.assertNotIn(7, model.pinned)
        model.pinned = {7: None}
        model.forget_pinned(7)
        self.assertNotIn(7, model.pinned)


class PinPickTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = mock.Mock()
        self.model.chats.id_by_index.return_value = 7
        self.ctrl = make_controller(model=self.model)

    def press(
        self, pins: list[dict[str, Any]] | None, picked: int | None = None
    ) -> mock.Mock:
        self.model.fetch_pins.return_value = pins
        chosen = pins[picked] if pins and picked is not None else None
        pick = mock.Mock(return_value=chosen)
        with (
            mock.patch.object(Controller, "pick_pin", pick),
            mock.patch("tg.controllers.Thread") as thread,
        ):
            self.ctrl.jump_to_pinned_msg()
        self.pick = pick
        return thread

    def test_one_pin_jumps_without_picker(self) -> None:
        thread = self.press([{"id": 5}])
        self.pick.assert_not_called()
        self.assertEqual(thread.call_args.kwargs["args"][:2], (7, 5))

    def test_several_pins_open_the_picker(self) -> None:
        thread = self.press([{"id": 9}, {"id": 5}], picked=1)
        self.pick.assert_called_once()
        self.assertEqual(thread.call_args.kwargs["args"], (7, 5, "Pinned msg 2/2"))

    def test_cancelled_pick_does_nothing(self) -> None:
        thread = self.press([{"id": 9}, {"id": 5}])
        thread.assert_not_called()

    def test_no_pins_and_failed_load(self) -> None:
        with mock.patch.object(Controller, "present_info") as info:
            self.press([])
        info.assert_called_once_with("No pinned msg")
        with mock.patch.object(Controller, "present_error") as error:
            self.press(None)
        error.assert_called_once()


class NextPinTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = mock.Mock()
        self.model.chats.id_by_index.return_value = 7
        self.model.fetch_pins.return_value = [{"id": 9}, {"id": 5}, {"id": 2}]
        self.model.current_chat_id = 7
        self.model.jump_to_msg.return_value = True
        self.ctrl = make_controller(model=self.model)

    def run_next(self) -> int:
        self.model.current_chat_id = self.model.chats.id_by_index.return_value
        with mock.patch("tg.controllers.Thread") as thread:
            self.ctrl.next_pinned_msg()
        args = thread.call_args.kwargs["args"]
        self.ctrl._jump_to_pin(*args)
        return args[1]

    def test_failed_jump_retries_the_same_pin(self) -> None:
        self.run_next()
        self.model.jump_to_msg.return_value = False
        self.model.is_playing.return_value = False
        self.assertEqual(self.run_next(), 5)
        self.model.jump_to_msg.return_value = True
        self.assertEqual(self.run_next(), 5)

    def test_walks_from_newest_to_oldest_and_wraps(self) -> None:
        self.assertEqual([self.run_next() for _ in range(4)], [9, 5, 2, 9])

    def test_starts_over_in_another_chat(self) -> None:
        self.run_next()
        self.model.chats.id_by_index.return_value = 8
        self.assertEqual(self.run_next(), 9)


class MsgKeysTest(unittest.TestCase):
    def test_binds_a_palette_command_and_skips_clashes(self) -> None:
        handlers = dict(controllers.msg_handler)
        with mock.patch.dict(controllers.msg_handler, clear=False):
            controllers.bind_msg_keys(
                {
                    "tp": "next pinned msg",
                    "d": "next_pinned_msg",
                    "gp": "next_pinned_msg",
                    "x1": "nope",
                }
            )
            self.assertEqual(controllers.msg_handler["tp"].__name__, "next_pinned_msg")
            self.assertNotIn("gp", controllers.msg_handler)
            self.assertIs(controllers.msg_handler["dd"], handlers["dd"])
            self.assertNotIn("d", controllers.msg_handler)
            self.assertNotIn("x1", controllers.msg_handler)
            self.assertIn("tp", views.MULTICHAR_KEYBINDINGS)
            controllers.bind_msg_keys({"p": "forward_msgs"})
            self.assertEqual(controllers.msg_handler["p"].__name__, "forward_msgs")
            self.assertIn("next_pinned_msg", controllers.unbound_msg_commands)
        views.MULTICHAR_KEYBINDINGS.remove("tp")
        controllers.unbound_msg_commands.pop("next_pinned_msg")

    def test_bad_config_is_ignored(self) -> None:
        controllers.bind_msg_keys(None)  # ty: ignore[invalid-argument-type]
        controllers.bind_msg_keys({1: "forward_msgs"})  # ty: ignore[invalid-argument-type]


class PinMsgTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = mock.Mock()
        self.model.chats.id_by_index.return_value = 7
        self.tg = mock.Mock()
        self.ctrl = make_controller(model=self.model, tg=self.tg)
        self.info = mock.Mock()
        self.error = mock.Mock()
        self.ctrl.present_info = self.info
        self.ctrl.present_error = self.error
        thread = mock.patch.object(controllers, "Thread")
        self.thread = thread.start()
        self.addCleanup(thread.stop)

    def run_pin(self, msg: dict[str, Any], for_me: bool = False) -> None:
        self.model.current_msg = msg
        if for_me:
            self.ctrl.pin_msg_for_me()
        else:
            self.ctrl.pin_msg()
        kwargs = self.thread.call_args.kwargs
        kwargs["target"](*kwargs["args"])

    def test_pins_an_unpinned_msg(self) -> None:
        self.tg.pin_chat_message.return_value.error = False
        self.run_pin({"id": 5, "is_pinned": False})
        self.tg.pin_chat_message.assert_called_once_with(7, 5, False)
        self.tg.unpin_chat_message.assert_not_called()
        self.info.assert_called_once_with("Pinned msg")

    def test_pins_only_for_me(self) -> None:
        self.tg.pin_chat_message.return_value.error = False
        self.run_pin({"id": 5}, for_me=True)
        self.tg.pin_chat_message.assert_called_once_with(7, 5, True)
        self.info.assert_called_once_with("Pinned msg for you")

    def test_for_me_never_unpins(self) -> None:
        self.model.current_msg = {"id": 5, "is_pinned": True}
        self.ctrl.pin_msg_for_me()
        self.thread.assert_not_called()
        self.info.assert_called_once_with("Already pinned, unpin it with pin msg")

    def test_unpins_a_pinned_msg(self) -> None:
        self.tg.unpin_chat_message.return_value.error = False
        self.run_pin({"id": 5, "is_pinned": True})
        self.tg.unpin_chat_message.assert_called_once_with(7, 5)
        self.info.assert_called_once_with("Unpinned msg")

    def test_shows_the_tdlib_error(self) -> None:
        result = self.tg.pin_chat_message.return_value
        result.error = True
        result.error_info = {"message": "Not enough rights"}
        self.run_pin({"id": 5})
        self.error.assert_called_once_with("Can't pin msg: Not enough rights")

    def test_timeout_shows_an_error(self) -> None:
        self.tg.pin_chat_message.return_value.wait.side_effect = TimeoutError
        self.run_pin({"id": 5})
        self.error.assert_called_once_with("Can't pin msg: no answer")


if __name__ == "__main__":
    unittest.main()
