import curses
import unittest
from unittest.mock import MagicMock, patch

from tg import config, utils
from tg.controllers import Controller
from tg.models import Model
from tg.views import ChatView, StatusView, View


def chat_view(h: int = 11, w: int = 30) -> ChatView:
    view = ChatView.__new__(ChatView)
    view.h, view.w = h, w
    return view


class MouseTest(unittest.TestCase):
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
        ctrl = Controller.__new__(Controller)
        ctrl.model = MagicMock()
        ctrl.model.current_chat = 12
        ctrl.model.chats_top = 4
        ctrl.view = MagicMock()
        ctrl.view.mouse = (3, 4)
        ctrl.view.chats.slot_at.return_value = 3
        ctrl.view.chats.page_size.return_value = 10
        ctrl.render = MagicMock()
        ctrl.click()
        ctrl.model.set_current_chat.assert_called_once_with(4 + 3)
        ctrl.render.assert_called_once()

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
        view.stdscr = MagicMock()
        view.stdscr.get_wch.side_effect = [*chars, curses.error()]
        with patch.object(curses, "unget_wch") as unget:
            _, keys = view.get_keys()
        self.ungot = [c.args[0] for c in unget.call_args_list]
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

    def test_escape_followed_by_other_keys_is_kept(self) -> None:
        keys, _ = self.keys("\x1b", "j")
        self.assertEqual(keys, "^[")
        self.assertEqual(self.ungot, ["j"])


class PromptMouseTest(unittest.TestCase):
    def test_prompt_skips_mouse_reports(self) -> None:
        status = StatusView.__new__(StatusView)
        status.w = 40
        status.win = MagicMock()
        status._wipe = MagicMock()
        status.win.get_wch.side_effect = [
            curses.KEY_MOUSE,
            *"0;5;3M",
            "\x1b",
            *"[<65;1;1M",
            "h",
            "i",
            "\n",
        ]
        with (
            patch.object(curses, "curs_set"),
            patch.object(curses, "cbreak"),
            patch.object(curses, "noecho"),
            patch.object(utils, "mouse"),
        ):
            self.assertEqual(status.get_input(), "hi")


if __name__ == "__main__":
    unittest.main()
