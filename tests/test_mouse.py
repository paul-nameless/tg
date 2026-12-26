import curses
import unittest
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg import config, utils, views
from tg.models import Model
from tg.views import ChatView, StatusView, View


def chat_view(h: int = 11, w: int = 30) -> ChatView:
    view = ChatView.__new__(ChatView)
    view.h, view.w = h, w
    return view


class FakeInput:
    """Keys for a mocked window; pushed back keys come out again like in curses"""

    def __init__(self, win: MagicMock, *chars: str | int) -> None:
        self.pending = list(chars)
        win.get_wch.side_effect = self.get_wch

    def get_wch(self, *_: int) -> str | int:
        if not self.pending:
            raise curses.error()
        return self.pending.pop(0)

    def unget(self, ch: str | int) -> None:
        self.pending.insert(0, ch)

    def __enter__(self) -> "FakeInput":  # noqa: PYI034
        self.patches = [
            patch.object(curses, name, side_effect=self.unget)
            for name in ("unget_wch", "ungetch")
        ]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *_: object) -> None:
        for p in self.patches:
            p.stop()


class MouseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.scheme_changes: list[None] = []
        self.backgrounds: list[bool] = []

    def test_slot_under_click(self) -> None:
        with patch.object(config, "CHAT_ROWS", 2):
            view = chat_view()
            self.assertEqual(view.slot_at(3, 1), 0)
            self.assertEqual(view.slot_at(3, 2), 0)
            self.assertEqual(view.slot_at(3, 5), 2)
            self.assertIsNone(view.slot_at(3, 0))
            self.assertIsNone(view.slot_at(29, 3))
            self.assertIsNone(view.slot_at(3, 11))

    def test_hidden_chat_list_ignores_clicks(self) -> None:
        self.assertIsNone(chat_view(w=0).slot_at(0, 1))

    def test_click_selects_chat_on_scrolled_page(self) -> None:
        model, view, render = MagicMock(), MagicMock(), MagicMock()
        model.current_chat = 12
        model.chats_top = 4
        view.mouse = (3, 4)
        view.chats.slot_at.return_value = 3
        view.chats.page_size.return_value = 10
        make_controller(model=model, view=view, render=render).click()
        model.set_current_chat.assert_called_once_with(4 + 3)
        render.assert_called_once()

    def test_chat_list_keeps_its_scroll_position(self) -> None:
        model = Model(MagicMock())
        model.chats.chats = [{"id": i} for i in range(40)]
        model.chats.have_full_chat_list = True
        model.current_chat = 15
        first = [c["id"] for c in model.get_chats(10, 2)]
        self.assertEqual(first[0], 7)
        model.current_chat = 9
        self.assertEqual([c["id"] for c in model.get_chats(10, 2)], first)
        model.current_chat = 5
        self.assertEqual(model.get_chats(10, 2)[0]["id"], 0)
        model.current_chat = 16
        self.assertEqual(model.get_chats(10, 2)[0]["id"], 8)
        model.current_chat = 12
        self.assertEqual(model.get_chats(10, 2)[0]["id"], 8)
        model.current_chat = 9
        self.assertEqual(model.get_chats(10, 2)[0]["id"], 8)
        model.current_chat = 7
        self.assertEqual(model.get_chats(10, 2)[0]["id"], 7)
        model.current_chat = 3
        self.assertEqual(model.get_chats(10, 2)[0]["id"], 0)

    def test_scroll_position_refills_the_page(self) -> None:
        model = Model(MagicMock())
        model.chats.chats = [{"id": i} for i in range(20)]
        model.chats.have_full_chat_list = True
        model.current_chat = 15
        model.get_chats(10, 2)
        self.assertEqual(model.chats_top, 7)
        self.assertEqual(model.get_chats(25, 2)[0]["id"], 0)
        model.current_chat = 3
        self.assertEqual(model.get_chats(10, 2)[0]["id"], 0)

    def keys(self, *chars: str | int) -> tuple[str, tuple[int, int]]:
        view = View.__new__(View)
        view.mouse = (-1, -1)
        view.on_scheme_change = lambda: self.scheme_changes.append(None)
        view.on_background = self.backgrounds.append
        view.keys = MagicMock()
        with FakeInput(view.keys, *chars) as fake:
            _, keys = view.get_keys()
        self.pending = fake.pending
        return keys, view.mouse

    def test_left_click_and_wheel(self) -> None:
        self.assertEqual(self.keys("\x1b", *"[<0;5;3M"), ("<Mouse>", (4, 2)))
        self.assertEqual(self.keys("\x1b", *"[<64;5;3M")[0], "<Up>")
        self.assertEqual(self.keys("\x1b", *"[<65;5;3M")[0], "<Down>")
        self.assertEqual(self.keys("\x1b", *"[<0;5;3m")[0], "UNKNOWN")
        self.assertEqual(self.keys("\x1b", *"[<2;5;3M")[0], "UNKNOWN")

    def test_terminfo_mouse_key_then_parameters(self) -> None:
        self.assertEqual(self.keys(curses.KEY_MOUSE, *"0;5;3M"), ("<Mouse>", (4, 2)))
        self.assertEqual(self.keys(curses.KEY_MOUSE, *"65;5;3M")[0], "<Down>")
        self.assertEqual(self.keys(curses.KEY_MOUSE)[0], "UNKNOWN")

    def test_theme_reports_are_consumed(self) -> None:
        self.assertEqual(self.keys("\x1b", *"[?997;2n", "j")[0], "j")
        self.assertEqual(len(self.scheme_changes), 1)
        osc = "]11;rgb:fafa/f4f4/eded\x1b\\"
        self.assertEqual(
            self.keys("\x1b", *osc, "\x1b", *"]11;rgb:00/00/00\x07", "k")[0], "k"
        )
        self.assertEqual(self.backgrounds, [True, False])

    def test_reports_leave_the_whole_key_budget(self) -> None:
        reports = ["\x1b", *"[?997;2n"] * 3
        self.assertEqual(self.keys(*reports, *"100", "j")[0], "j")

    def test_escape_followed_by_other_keys_is_kept(self) -> None:
        keys, _ = self.keys("\x1b", "j")
        self.assertEqual(keys, "^[")
        self.assertEqual(self.pending, ["j"])


class PromptMouseTest(unittest.TestCase):
    def test_prompt_skips_mouse_reports(self) -> None:
        status = StatusView.__new__(StatusView)
        status.w = 40
        status.win = MagicMock()
        status.keys = MagicMock()
        status._wipe = MagicMock()
        status.on_report = MagicMock()
        status.on_close = MagicMock()
        keys = FakeInput(
            status.keys,
            curses.KEY_MOUSE,
            *"0;5;3M",
            "\x1b",
            *"[<65;1;1M",
            "\x1b",
            *"[?997;1n",
            "h",
            "i",
            "\n",
        )
        with (
            keys,
            patch.object(curses, "curs_set"),
            patch.object(curses, "cbreak"),
            patch.object(curses, "noecho"),
            patch.object(utils, "mouse"),
            patch.object(views, "paste_mode"),
        ):
            self.assertEqual(status.get_input(), "hi")
        status.on_close.assert_called_once_with()
        status.on_report.assert_called_once_with(("[?997;", "1"))


if __name__ == "__main__":
    unittest.main()
