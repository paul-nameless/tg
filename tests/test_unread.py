import unittest
from unittest.mock import MagicMock, patch

from tg import config
from tg.controllers import Controller
from tg.tdlib import Tdlib
from tg.update_handlers import update_unread_chat_count
from tg.views import View


def controller_with(mocks: MagicMock) -> Controller:
    controller = Controller.__new__(Controller)
    controller.model = mocks.model
    controller.view = mocks.view
    controller.tg = mocks.tg
    return controller


class UnreadCountTest(unittest.TestCase):
    def test_tdlib_remembers_main_list_count(self) -> None:
        tg = Tdlib.__new__(Tdlib)
        for chat_list, count in (("chatListMain", 7), ("chatListArchive", 47)):
            tg.remember_unread_chat_count(
                {"chat_list": {"@type": chat_list}, "unread_unmuted_count": count}
            )
        self.assertEqual(tg.unread_chat_count, 7)

    def test_main_list_update_redraws_chats(self) -> None:
        for chat_list, renders in (("chatListMain", 1), ("chatListArchive", 0)):
            controller = MagicMock()
            update_unread_chat_count(controller, {"chat_list": {"@type": chat_list}})
            self.assertEqual(controller.render_chats.call_count, renders)

    def render(self, unread: int, width: int = 40) -> MagicMock:
        mocks = MagicMock()
        mocks.view.chats.page_size.return_value = 9
        mocks.view.chats.w = width
        mocks.model.current_chat = 0
        mocks.model.chats.title = "Chats"
        mocks.tg.unread_chat_count = unread
        controller_with(mocks)._render_chats()
        return mocks

    def title(self, unread: int, width: int = 40) -> str:
        return self.render(unread, width).view.chats.draw.call_args.args[2]

    def test_title_shows_unread_chats(self) -> None:
        self.assertEqual(self.title(10), "Chats (10 unread)")
        self.assertEqual(self.title(0), "Chats")
        self.assertEqual(self.title(10, width=16), "Chats (10)")

    def test_terminal_title_shows_unread_chats(self) -> None:
        with (
            patch.object(config, "TERMINAL_TITLE", "tg"),
            patch.object(
                config, "TERMINAL_TITLE_UNREAD", "tg • {unread} • {last_event:.40}"
            ),
        ):
            for unread, title in ((3, "tg • 3"), (0, "tg")):
                self.render(unread).view.set_title.assert_called_once_with(title)


class TerminalTitleTest(unittest.TestCase):
    def test_writes_only_changed_title(self) -> None:
        view = View.__new__(View)
        view.title = ""
        with patch("tg.views.os.write") as write:
            for title in ("tg (2)", "tg (2)", "tg"):
                view.set_title(title)
        sent = [call.args[1] for call in write.call_args_list]
        self.assertEqual(sent, [b"\x1b]2;tg (2)\x07", b"\x1b]2;tg\x07"])

    def test_disabled_writes_nothing(self) -> None:
        view = View.__new__(View)
        view.title = ""
        with (
            patch("tg.views.config.TERMINAL_TITLE", None),
            patch("tg.views.os.write") as write,
        ):
            view.set_title("tg (2)")
        write.assert_not_called()


class OpenChatTest(unittest.TestCase):
    def open(self, chats: list[dict]) -> MagicMock:
        mocks = MagicMock()
        mocks.model.chats.chats = chats
        mocks.model.current_chat = 0
        controller = controller_with(mocks)
        with (
            patch.object(Controller, "handle", return_value="QUIT"),
            patch.object(Controller, "msgs_chat_size", return_value=0.2),
        ):
            controller.handle_msgs()
        return mocks

    def test_opening_clears_marked_as_unread(self) -> None:
        mocks = self.open([{"id": 5, "is_marked_as_unread": True}])
        mocks.tg.toggle_chat_is_marked_as_unread.assert_called_once_with(5, False)

    def test_opening_unmarked_chat_sends_nothing(self) -> None:
        mocks = self.open([{"id": 5, "is_marked_as_unread": False}])
        mocks.tg.toggle_chat_is_marked_as_unread.assert_not_called()

    def test_empty_chat_list(self) -> None:
        mocks = self.open([])
        mocks.tg.toggle_chat_is_marked_as_unread.assert_not_called()


if __name__ == "__main__":
    unittest.main()
