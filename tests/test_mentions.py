import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg import config, controllers
from tg.models import Model
from tg.tdlib import add_mentions, escape_usernames


def member(user_id: int) -> dict[str, Any]:
    return {"member_id": {"@type": "messageSenderUser", "user_id": user_id}}


class AddMentionsTest(unittest.TestCase):
    def test_links_the_name_with_utf16_offsets(self) -> None:
        text: dict[str, Any] = {
            "@type": "formattedText",
            "text": "👍 hi Ann Lee",
            "entities": [],
        }
        add_mentions(text, {"Ann Lee": 6, "Bob": 5})
        self.assertEqual(
            text["entities"],
            [
                {
                    "@type": "textEntity",
                    "offset": 6,
                    "length": 7,
                    "type": {"@type": "textEntityTypeMentionName", "user_id": 6},
                }
            ],
        )

    def test_links_the_whole_word(self) -> None:
        text: dict[str, Any] = {"@type": "formattedText", "text": "Also ask Al"}
        add_mentions(text, {"Al": 5})
        self.assertEqual(text["entities"][0]["offset"], 9)

    def test_links_the_last_free_occurrence(self) -> None:
        text: dict[str, Any] = {
            "@type": "formattedText",
            "text": "Ann Lee and Ann, cc @Ann",
        }
        add_mentions(text, {"Ann": 5, "Ann Lee": 6})
        found = {e["type"]["user_id"]: e["offset"] for e in text["entities"]}
        self.assertEqual(found, {6: 0, 5: 12})

    def test_plain_text_without_entities(self) -> None:
        text: dict[str, Any] = {"@type": "formattedText", "text": "Bob"}
        add_mentions(text, {"Bob": 5})
        self.assertEqual(text["entities"][0]["length"], 3)


class EscapeUsernamesTest(unittest.TestCase):
    def test_escapes_underscores_only_in_usernames(self) -> None:
        self.assertEqual(escape_usernames("@a_b hi @c_d x_y"), "@a\\_b hi @c\\_d x_y")
        self.assertEqual(escape_usernames("_see @bob_"), "_see @bob_")


class ChatInfoMembersTest(unittest.TestCase):
    def test_lists_members_and_counts_the_rest(self) -> None:
        model = MagicMock()
        model.chats.chats = [{"type": {"@type": "chatTypeBasicGroup"}}]
        model.current_chat = 0
        model.get_chat_info.return_value = {"Group": "3 members"}
        model.group_members.return_value = list(range(2, 60))
        model.users.get_user.side_effect = lambda user_id: {
            "first_name": f"U{user_id}",
            "usernames": {"active_usernames": ["bob"] if user_id == 2 else []},
        }
        ctrl = make_controller(model=model)
        shown = MagicMock()
        with (
            patch.object(config, "AVATAR_CMD", None),
            patch.object(controllers, "suspend") as suspend,
        ):
            suspend.return_value.__enter__.return_value = shown
            ctrl.show_chat_info()
        text = shown.run_with_input.call_args[0][1]
        self.assertIn("Members:\n  U2 @bob\n  U3\n", text)
        self.assertTrue(text.endswith("  U51"))


class GroupMembersTest(unittest.TestCase):
    def model(self, update: dict[str, Any]) -> Model:
        model = Model.__new__(Model)
        self.tg = MagicMock()
        model.tg = self.tg
        result = MagicMock(update=update, error=False)
        self.tg.get_basic_group_full_info.return_value = result
        self.tg.get_supergroup_members.return_value = result
        model.is_me = lambda user_id: user_id == 1
        return model

    def test_basic_group_skips_me_and_chats(self) -> None:
        sender_chat = {"member_id": {"@type": "messageSenderChat", "chat_id": -9}}
        model = self.model({"members": [member(1), member(5), sender_chat]})
        chat = {"type": {"@type": "chatTypeBasicGroup", "basic_group_id": 3}}
        self.assertEqual(model.group_members(chat), [5])

    def test_supergroup(self) -> None:
        model = self.model({"members": [member(6)]})
        chat = {
            "type": {
                "@type": "chatTypeSupergroup",
                "supergroup_id": 4,
                "is_channel": False,
            }
        }
        self.assertEqual(model.group_members(chat), [6])
        self.tg.get_supergroup_members.assert_called_once_with(4)

    def test_timeout_gives_none(self) -> None:
        model = self.model({})
        self.tg.get_basic_group_full_info.return_value.wait.side_effect = TimeoutError
        chat = {"type": {"@type": "chatTypeBasicGroup", "basic_group_id": 3}}
        self.assertEqual(model.group_members(chat), [])

    def test_channel_and_private_have_none(self) -> None:
        model = self.model({"members": [member(6)]})
        channel = {
            "type": {
                "@type": "chatTypeSupergroup",
                "supergroup_id": 4,
                "is_channel": True,
            }
        }
        self.assertEqual(model.group_members(channel), [])
        self.assertEqual(
            model.group_members({"type": {"@type": "chatTypePrivate"}}), []
        )
