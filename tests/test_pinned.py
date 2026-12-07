import unittest
from collections import defaultdict
from typing import Any
from unittest import mock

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
        self.ctrl = Controller.__new__(Controller)
        self.ctrl.model = self.model
        self.ctrl.queue = mock.Mock()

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
        self.assertEqual(thread.call_args.kwargs["args"], (7, 5))

    def test_several_pins_open_the_picker(self) -> None:
        thread = self.press([{"id": 9}, {"id": 5}], picked=1)
        self.pick.assert_called_once()
        self.assertEqual(thread.call_args.kwargs["args"], (7, 5))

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


if __name__ == "__main__":
    unittest.main()
