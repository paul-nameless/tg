import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import row_text, text_msg
from tg.images import Images
from tg.views import MsgView, read_point


def msgs(ids: list[int], mine: int = 0) -> list[tuple[int, dict[str, Any]]]:
    return [
        (i, {**text_msg(f"msg {m}"), "id": m, "is_outgoing": m == mine})
        for i, m in enumerate(sorted(ids, reverse=True))
    ]


def texts(
    label: str = "Unread", mark: int = 3, mine: int = 0, end: bool = True
) -> list[str]:
    view = MsgView.__new__(MsgView)
    view.h, view.w = 30, 40
    view.model = MagicMock()
    view.model.users.get_user_label.return_value = "Bro"
    view.model.is_me.return_value = False
    view.model.history_end = {1} if end else set()
    view._get_flags = lambda msg_proxy: ""
    view.images = Images(MagicMock(), {})
    view.read_mark = (1, mark)
    with patch("tg.config.UNREAD_LABEL", label):
        items = view._place_msgs(0, msgs([1, 2, 3, 4, 5], mine), 1)
    return [row_text(row).strip() for rows, *_ in items for row in rows]


def has_line(rows: list[str]) -> bool:
    return any("─" in r for r in rows)


class UnreadLineTest(unittest.TestCase):
    def test_label_sits_above_the_first_unread(self) -> None:
        rows = texts()
        sep = next(i for i, r in enumerate(rows) if "Unread" in r)
        self.assertTrue(rows[sep - 1].startswith("msg 3"))
        self.assertTrue(rows[sep + 1].startswith("msg 4"))
        self.assertEqual(len(rows[sep]), 39)

    def test_empty_label_is_a_plain_line(self) -> None:
        self.assertIn("─" * 39, texts(""))

    def test_no_line_when_read_or_replied(self) -> None:
        self.assertFalse(has_line(texts(mark=5)))
        self.assertFalse(has_line(texts(mine=5)))
        self.assertTrue(has_line(texts(mine=2)))
        rows = texts(mine=4)
        sep = next(i for i, r in enumerate(rows) if "Unread" in r)
        self.assertTrue(rows[sep - 1].startswith("msg 4"))
        self.assertTrue(rows[sep + 1].startswith("msg 5"))

    def test_all_unread_needs_the_start_of_history(self) -> None:
        rows = texts(mark=0)
        sep = next(i for i, r in enumerate(rows) if "Unread" in r)
        self.assertEqual(rows[sep + 1 : sep + 3][0], "Bro")
        self.assertFalse(has_line(texts(mark=0, end=False)))


class ReadPointTest(unittest.TestCase):
    def test_no_unread_count_means_all_read(self) -> None:
        chat = {"last_read_inbox_message_id": 3, "last_message": {"id": 9}}
        self.assertEqual(read_point({**chat, "unread_count": 2}), 3)
        self.assertEqual(read_point({**chat, "unread_count": 0}), 9)
