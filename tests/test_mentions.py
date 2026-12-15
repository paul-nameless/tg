import unittest
from typing import Any
from unittest.mock import MagicMock

from tg.models import Model
from tg.tdlib import add_mentions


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

    def test_plain_text_without_entities(self) -> None:
        text: dict[str, Any] = {"@type": "formattedText", "text": "Bob"}
        add_mentions(text, {"Bob": 5})
        self.assertEqual(text["entities"][0]["length"], 3)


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


if __name__ == "__main__":
    unittest.main()
