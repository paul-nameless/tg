import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tg import config
from tg.utils import NAME_COLOR, get_color_by_str

ME = 100
NAMESAKE = 200
from tests.test_msg_render import text_msg
from tg.views import ChatView, MsgView, name_color


class NameColorTest(unittest.TestCase):
    def test_default_colors_by_name(self) -> None:
        with patch.object(config, "MY_COLOR", None):
            self.assertEqual(name_color("Paul", True), get_color_by_str("Paul"))

    def test_one_name_color_without_users_colors(self) -> None:
        get_color_by_str.cache_clear()
        with patch.object(config, "USERS_COLORS", None):
            self.assertEqual({get_color_by_str(n) for n in "abcdef"}, {NAME_COLOR})
        get_color_by_str.cache_clear()

    def test_my_color_for_me_only(self) -> None:
        with patch.object(config, "MY_COLOR", 28):
            self.assertEqual(name_color("Paul", True), 28)
            self.assertEqual(name_color("Paul", False), get_color_by_str("Paul"))

    def test_namesake_in_group_keeps_name_color(self) -> None:
        view = MsgView.__new__(MsgView)
        view.h, view.w = 20, 60
        view.model = MagicMock()
        view.model.is_me.side_effect = lambda user_id: user_id == ME
        view.model.users.get_user_label.return_value = "Paul"
        view._get_flags = lambda msg_proxy: ""
        msgs = []
        for i, sender in enumerate((ME, NAMESAKE)):
            msg = text_msg("hi").msg
            msg["id"] = i
            msg["sender_id"] = {"user_id": sender}
            msgs.append((i, msg))
        with patch.object(config, "MY_COLOR", 28):
            items = view._collect_msgs_to_draw(0, msgs, 0)
        colors = [color for rows, _, _, color in items if len(rows) > 1]
        self.assertEqual(sorted(colors), sorted([28, get_color_by_str("Paul")]))


class ChatTypeColorTest(unittest.TestCase):
    def color(
        self, chat_type: dict[str, Any], me: bool = False, bot: bool = False
    ) -> int:
        view = ChatView.__new__(ChatView)
        view.model = MagicMock()
        view.model.is_me.return_value = me
        view.model.users.is_bot.return_value = bot
        chat = {"id": 1, "type": chat_type, "is_marked_as_unread": False}
        chat["unread_count"] = 0
        with patch("tg.views.selected_color", lambda color, _: color):
            return view._title_attr(chat, "Title", False)

    def test_colors_by_chat_type(self) -> None:
        colors = {"group": 90, "channel": 130, "secret": 124, "private": 25}
        supergroup = {"@type": "chatTypeSupergroup", "is_channel": False}
        channel = {"@type": "chatTypeSupergroup", "is_channel": True}
        private = {"@type": "chatTypePrivate"}
        with (
            patch.object(config, "CHAT_TYPE_COLORS", colors),
            patch.object(config, "MY_COLOR", 28),
        ):
            self.assertEqual(self.color({"@type": "chatTypeBasicGroup"}), 90)
            self.assertEqual(self.color(supergroup), 90)
            self.assertEqual(self.color(channel), 130)
            self.assertEqual(self.color({"@type": "chatTypeSecret"}), 124)
            self.assertEqual(self.color(private), 25)
            self.assertEqual(self.color(private, me=True), 28)

    def test_bot_color(self) -> None:
        private = {"@type": "chatTypePrivate"}
        with patch.object(config, "CHAT_TYPE_COLORS", {"bot": 30}):
            self.assertEqual(self.color(private, bot=True), 30)

    def test_type_colors_none(self) -> None:
        with (
            patch.object(config, "CHAT_TYPE_COLORS", None),
            patch.object(config, "MY_COLOR", None),
        ):
            group = self.color({"@type": "chatTypeBasicGroup"})
        self.assertEqual(group, get_color_by_str("Title"))

    def test_no_type_colors_by_default(self) -> None:
        with (
            patch.object(config, "CHAT_TYPE_COLORS", {}),
            patch.object(config, "MY_COLOR", None),
        ):
            group = self.color({"@type": "chatTypeBasicGroup"})
        self.assertEqual(group, get_color_by_str("Title"))


if __name__ == "__main__":
    unittest.main()
