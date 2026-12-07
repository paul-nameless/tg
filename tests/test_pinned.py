import unittest
from collections import defaultdict
from typing import Any
from unittest import mock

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


if __name__ == "__main__":
    unittest.main()
