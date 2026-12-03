import unittest
from typing import Any
from unittest.mock import MagicMock

from tg.models import Model
from tg.update_handlers import handlers
from tg.views import ChatView

BOB = 5
CHAT = -100


def result(update: dict[str, Any]) -> MagicMock:
    res = MagicMock()
    res.error = False
    res.update = update
    return res


def user(first_name: str = "", usernames: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": BOB,
        "first_name": first_name,
        "last_name": "",
        "usernames": {"active_usernames": usernames or []},
        "phone_number": "",
        "type": {"@type": "userTypeRegular"},
        "status": {"@type": "userStatusEmpty"},
    }


def model(user_obj: dict[str, Any]) -> Model:
    tg = MagicMock()
    tg.get_user.return_value = result(user_obj)
    tg.get_user_full_info.return_value = result(
        {"bio": {"@type": "formattedText", "text": "Hello there", "entities": []}}
    )
    tg.get_supergroup_full_info.return_value = result(
        {
            "member_count": 42,
            "description": "About",
            "invite_link": {
                "@type": "chatInviteLink",
                "invite_link": "https://t.me/+abc",
            },
        }
    )
    return Model(tg)


class ChatActionTest(unittest.TestCase):
    def test_typing_from_update_chat_action(self) -> None:
        controller = MagicMock()
        controller.model = model(user("Bob"))
        update = {
            "@type": "updateChatAction",
            "chat_id": CHAT,
            "sender_id": {"@type": "messageSenderUser", "user_id": BOB},
            "action": {"@type": "chatActionTyping"},
        }
        handlers["updateChatAction"](controller, update)
        self.assertEqual(controller.model.users.get_user_action(CHAT), (BOB, "typing"))

        cancel = {**update, "action": {"@type": "chatActionCancel"}}
        handlers["updateChatAction"](controller, cancel)
        self.assertEqual(controller.model.users.get_user_action(CHAT), (None, None))


class InfoTest(unittest.TestCase):
    def test_username_label_when_no_name(self) -> None:
        m = model(user(usernames=["bob"]))
        self.assertEqual(m.users.get_user_label(BOB), "@bob")

    def test_private_chat_info(self) -> None:
        m = model(user("Bob", ["bob"]))
        info = m.get_private_chat_info({"id": BOB, "title": "Bob"})
        self.assertEqual(info["Username"], "bob")
        self.assertEqual(info["Bio"], "Hello there")

    def test_supergroup_info(self) -> None:
        m = model(user("Bob"))
        chat = {"id": CHAT, "title": "Group", "type": {"supergroup_id": 1}}
        info = m.get_supergroup_info(chat)
        self.assertEqual(info["Group"], "42 members")
        self.assertEqual(info["Share link"], "https://t.me/+abc")
        self.assertEqual(m.get_channel_info(chat)["Group"], "42 subscribers")


class UserCacheTest(unittest.TestCase):
    def test_update_user_merges_and_clears_not_found(self) -> None:
        m = model(user("Bob"))
        m.users.users[BOB] = {"full_info": {"bio": "x"}, "usernames": ["bob"]}
        m.users.not_found.add(BOB)
        renamed = user("Robert")
        del renamed["usernames"]
        m.users.update_user(renamed)
        self.assertEqual(m.users.get_user(BOB)["first_name"], "Robert")
        self.assertNotIn("usernames", m.users.users[BOB])
        self.assertEqual(m.users.users[BOB]["full_info"], {"bio": "x"})

    def test_status_of_unknown_user_does_not_fetch(self) -> None:
        m = model(user("Bob"))
        tg = MagicMock()
        m.users.tg = tg
        m.users.set_status(BOB, {"@type": "userStatusOnline"})
        tg.get_user.assert_not_called()
        self.assertNotIn(BOB, m.users.users)

    def test_status_of_known_user_is_stored(self) -> None:
        m = model(user("Bob"))
        m.users.update_user(user("Bob"))
        online = {"@type": "userStatusOnline", "expires": 1}
        m.users.set_status(BOB, online)
        self.assertEqual(m.users.users[BOB]["status"], online)

    def test_online_mark_only_for_private_chats(self) -> None:
        view = ChatView.__new__(ChatView)
        view.model = MagicMock()
        view.model.is_me.return_value = False
        group = {"id": CHAT, "type": {"@type": "chatTypeSupergroup"}}
        self.assertEqual(view._online_label(group), "")
        view.model.users.is_online.assert_not_called()


class ChatSenderTest(unittest.TestCase):
    def test_channel_post_sender_is_channel_title(self) -> None:
        m = model(user("Bob"))
        tg = MagicMock()
        m.users.tg = tg
        m.chats.chats = [{"id": CHAT, "title": "addmeto"}]
        self.assertEqual(m.users.get_user_label(CHAT), "addmeto")
        tg.get_user.assert_not_called()

    def test_sender_chat_outside_the_list_is_fetched_once(self) -> None:
        m = model(user("Bob"))
        tg = MagicMock()
        tg.get_chat.return_value = result({"id": -200, "title": "Linked"})
        m.chats.tg = tg
        self.assertEqual(m.users.get_user_label(-200), "Linked")
        self.assertEqual(m.users.get_user_label(-200), "Linked")
        tg.get_chat.assert_called_once_with(-200)

    def test_timed_out_sender_chat_is_not_asked_again(self) -> None:
        m = model(user("Bob"))
        tg = MagicMock()
        tg.get_chat.return_value.wait.side_effect = TimeoutError
        m.chats.tg = tg
        self.assertEqual(m.users.get_user_label(-300), "<Unknown>")
        self.assertEqual(m.users.get_user_label(-300), "<Unknown>")
        tg.get_chat.assert_called_once()
        m.chats.chats = [{"id": -300, "title": "Later"}]
        self.assertEqual(m.users.get_user_label(-300), "Later")

    def test_sender_without_id(self) -> None:
        self.assertEqual(model(user("Bob")).users.get_user_label(None), "")  # ty: ignore[invalid-argument-type]


if __name__ == "__main__":
    unittest.main()
