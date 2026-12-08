import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.test_msg_render import text_msg
from tg.views import MsgView


def msgs(ids: list[int]) -> list[tuple[int, dict[str, Any]]]:
    return [
        (i, {**text_msg(f"msg {m}").msg, "id": m})
        for i, m in enumerate(sorted(ids, reverse=True))
    ]


def selected_y(view: MsgView, ids: list[int], index: int) -> int:
    view.model.msgs.msgs = {1: {m: {} for m in ids}}
    items = view._place_msgs(index, msgs(ids), 1)
    return next(y for _, selected, y, _ in items if selected)


class DeleteKeepsRowTest(unittest.TestCase):
    def test_msg_below_takes_the_deleted_row(self) -> None:
        view = MsgView.__new__(MsgView)
        view.h, view.w = 30, 40
        view.model = MagicMock()
        view.model.users.get_user_label.return_value = "Bro"
        view._get_flags = lambda msg_proxy: ""
        ids = list(range(1, 81))
        with patch("tg.config.MSG_SCROLL", "smooth"):
            before = selected_y(view, ids, 40)
            ids.remove(40)
            after = selected_y(view, ids, 39)
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
